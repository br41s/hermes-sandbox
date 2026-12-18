#!/usr/bin/env python3
"""Proves which peers the voz coturn relays to, one line per peer.

coturn (voz/coturn/turnserver.conf) must relay to Dograh's container
(10.250.250.5) and refuse every private address, so a browser test call can
reach Dograh through TURN but never its Postgres, Redis or MinIO, nor anything
else on the host.

This is a one-shot TURN client (RFC 5389 / RFC 5766, long-term credentials,
UDP only): it allocates a relay, asks for a permission per peer and prints
PASS or FAIL for each one. A refused peer (403 Forbidden) is a PASS for
--deny and a FAIL for --allow.

Run it on the voz host, loading the secret from the environment without
echoing it (never on a command line, never printed):

    set -a; . /opt/voz/.env; set +a
    python3 probar_relay.py --server 62.83.91.62

With neither --allow nor --deny it checks Dograh's container (allowed) and the
private addresses the relay must never reach (denied), plus the server itself.

Exit codes: 0 all PASS, 1 some FAIL, 2 setup error (no TURN_SECRET, no
answer, no allocation).
"""

import argparse
import base64
import hashlib
import hmac
import os
import secrets
import socket
import struct
import sys
import time

MAGIC_COOKIE = 0x2112A442
HEADER = struct.Struct("!HHI")

ALLOCATE_REQUEST = 0x0003
ALLOCATE_SUCCESS = 0x0103
CREATE_PERMISSION_REQUEST = 0x0008
CREATE_PERMISSION_SUCCESS = 0x0108
REFRESH_REQUEST = 0x0004
REFRESH_SUCCESS = 0x0104

ATTR_USERNAME = 0x0006
ATTR_MESSAGE_INTEGRITY = 0x0008
ATTR_ERROR_CODE = 0x0009
ATTR_LIFETIME = 0x000D
ATTR_XOR_PEER_ADDRESS = 0x0012
ATTR_REALM = 0x0014
ATTR_NONCE = 0x0015
ATTR_XOR_RELAYED_ADDRESS = 0x0016
ATTR_REQUESTED_TRANSPORT = 0x0019

TRANSPORT_UDP = b"\x11\x00\x00\x00"

DEFAULT_PORT = 3478
TIMEOUT = 3.0
RETRIES = 2
TTL = 300
LABEL = "probar-relay"
DEFAULT_ALLOW = "10.250.250.5"
DEFAULT_DENY = (
    "10.250.250.3",  # voz Postgres (container IPs as of 2026-12-18)
    "10.250.250.4",  # voz Redis
    "10.250.250.2",  # voz MinIO
    "10.250.250.6",  # voz UI
    "10.250.250.1",  # br-voz gateway: Asterisk ARI
    "127.0.0.1",
    "172.17.0.1",
    "192.168.1.1",
    "169.254.169.254",
    "100.100.100.100",
    "1.1.1.1",  # the internet: the relay only ever talks to Dograh
)


class TurnError(Exception):
    """A bounded failure: the caller prints it on stderr and exits 2."""


def rest_credentials(secret, ttl, label, now=None):
    """TURN REST API credentials, as Dograh's turn_credentials.py signs them."""
    username = f"{int(now if now is not None else time.time()) + ttl}:{label}"
    digest = hmac.new(secret.encode(), username.encode(), hashlib.sha1).digest()
    return username, base64.b64encode(digest).decode()


def build_message(msg_type, txid, attrs, key):
    """One STUN message; with a key, MESSAGE-INTEGRITY goes last."""
    body = bytearray()
    for attr_type, value in attrs:
        body += struct.pack("!HH", attr_type, len(value))
        body += value
        body += b"\x00" * (-len(value) % 4)
    length = len(body) + (24 if key is not None else 0)
    message = HEADER.pack(msg_type, length, MAGIC_COOKIE) + txid + bytes(body)
    if key is not None:
        digest = hmac.new(key, message, hashlib.sha1).digest()
        message += struct.pack("!HH", ATTR_MESSAGE_INTEGRITY, len(digest)) + digest
    return message


def parse_message(data):
    """(type, transaction id, {attribute: value}); the last value wins."""
    if len(data) < 20:
        raise ValueError("short STUN message")
    msg_type, length, cookie = HEADER.unpack(data[:8])
    if cookie != MAGIC_COOKIE:
        raise ValueError("bad magic cookie")
    if len(data) < 20 + length:
        raise ValueError("truncated STUN message")
    attrs = {}
    pos = 20
    end = 20 + length
    while pos + 4 <= end:
        attr_type, size = struct.unpack("!HH", data[pos:pos + 4])
        attrs[attr_type] = data[pos + 4:pos + 4 + size]
        pos += 4 + size + (-size % 4)
    return msg_type, data[8:20], attrs


def xor_address(ip, port):
    """XOR-PEER-ADDRESS / XOR-RELAYED-ADDRESS value for an IPv4 address."""
    return b"\x00\x01" + struct.pack("!H", port ^ 0x2112) + bytes(
        octet ^ cookie for octet, cookie in zip(socket.inet_aton(ip), struct.pack("!I", MAGIC_COOKIE))
    )


def decode_xor_address(value):
    """(ip, port) from an XOR-PEER-ADDRESS / XOR-RELAYED-ADDRESS value."""
    if len(value) < 8 or value[1] != 0x01:
        raise ValueError("not an IPv4 XOR address")
    port = struct.unpack("!H", value[2:4])[0] ^ 0x2112
    raw = bytes(octet ^ cookie for octet, cookie in zip(value[4:8], struct.pack("!I", MAGIC_COOKIE)))
    return socket.inet_ntoa(raw), port


def error_code(value):
    """(class * 100 + number, reason) from an ERROR-CODE value."""
    if len(value) < 4:
        raise ValueError("short ERROR-CODE")
    return value[2] * 100 + value[3], value[4:].decode("utf-8", "replace")


def error_value(code, reason):
    """ERROR-CODE value for a status code and a reason phrase."""
    return struct.pack("!HBB", 0, code // 100, code % 100) + reason.encode()


def split_server(value):
    """(host, port) from HOST[:PORT], port 3478 when absent."""
    host, _, port = value.rpartition(":")
    if host and port.isdigit():
        return host, int(port)
    return value, DEFAULT_PORT


class TurnClient:
    """The UDP transaction: allocate, one permission per peer, release."""

    def __init__(self, host, port, username):
        self.address = (socket.gethostbyname(host), port)
        self.username = username
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.realm = ""
        self.nonce = ""
        self.key = None

    def close(self):
        self.sock.close()

    def allocate(self, password):
        """Allocate a relay after the 401 challenge; returns (ip, port) or None."""
        _, attrs = self._exchange(ALLOCATE_REQUEST, [(ATTR_REQUESTED_TRANSPORT, TRANSPORT_UDP)], None)
        value = attrs.get(ATTR_ERROR_CODE)
        code = error_code(value)[0] if value else 0
        if code != 401 or ATTR_REALM not in attrs or ATTR_NONCE not in attrs:
            raise TurnError(f"allocation failed ({code})")
        self.realm = attrs[ATTR_REALM].decode()
        self.nonce = attrs[ATTR_NONCE].decode()
        self.key = hashlib.md5(
            f"{self.username}:{self.realm}:{password}".encode(), usedforsecurity=False
        ).digest()
        code, reason, attrs = self._auth(
            ALLOCATE_REQUEST, ALLOCATE_SUCCESS, [(ATTR_REQUESTED_TRANSPORT, TRANSPORT_UDP)]
        )
        if code:
            raise TurnError(f"allocation failed ({code} {reason})")
        relayed = attrs.get(ATTR_XOR_RELAYED_ADDRESS)
        return decode_xor_address(relayed) if relayed else None

    def create_permission(self, ip):
        """(code, reason) of one CreatePermission; 0 means the relay allows it."""
        code, reason, _ = self._auth(
            CREATE_PERMISSION_REQUEST,
            CREATE_PERMISSION_SUCCESS,
            [(ATTR_XOR_PEER_ADDRESS, xor_address(ip, 0))],
        )
        return code, reason

    def release(self):
        """Refresh with LIFETIME 0 so the relay frees the allocation at once."""
        code, reason, _ = self._auth(REFRESH_REQUEST, REFRESH_SUCCESS, [(ATTR_LIFETIME, struct.pack("!I", 0))])
        if code:
            raise TurnError(f"release failed ({code} {reason})")

    def _auth_attrs(self, extra):
        return [
            (ATTR_USERNAME, self.username.encode()),
            (ATTR_REALM, self.realm.encode()),
            (ATTR_NONCE, self.nonce.encode()),
        ] + extra

    def _auth(self, msg_type, success_type, extra):
        """(code, reason, response attrs); retries once on a stale nonce."""
        for attempt in range(2):
            resp_type, attrs = self._exchange(msg_type, self._auth_attrs(extra), self.key)
            if resp_type == success_type:
                return 0, "", attrs
            value = attrs.get(ATTR_ERROR_CODE)
            code, reason = error_code(value) if value else (0, "unexpected answer")
            if code == 438 and attempt == 0 and ATTR_NONCE in attrs:
                self.nonce = attrs[ATTR_NONCE].decode()
                continue
            return code, reason, attrs
        return 438, "Stale Nonce", {}

    def _exchange(self, msg_type, attrs, key):
        """One request, bounded: 3 s per try, two retransmits."""
        for _ in range(RETRIES + 1):
            txid = secrets.token_bytes(12)
            self.sock.sendto(build_message(msg_type, txid, attrs, key), self.address)
            deadline = time.monotonic() + TIMEOUT
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self.sock.settimeout(remaining)
                try:
                    data, origen = self.sock.recvfrom(2048)
                except (TimeoutError, ConnectionRefusedError):
                    break
                if origen[:2] != self.address[:2]:
                    continue  # only the TURN server's own answers count
                try:
                    resp_type, resp_txid, resp_attrs = parse_message(data)
                except ValueError:
                    continue
                if resp_txid == txid:
                    return resp_type, resp_attrs
        raise TurnError(f"no answer from {self.address[0]}:{self.address[1]}")


def check_peer(client, ip, kind):
    """One output line for one peer."""
    code, reason = client.create_permission(ip)
    if kind == "deny":
        if code == 0:
            return f"FAIL deny {ip} (relay allowed)"
        if code == 403:
            return f"PASS deny {ip} ({code} {reason})"
        return f"FAIL deny {ip} ({code} {reason})"
    if code == 0:
        return f"PASS allow {ip}"
    return f"FAIL allow {ip} ({code} {reason})"


def fail(reason):
    print(f"probar_relay: {reason}", file=sys.stderr)
    return 2


def main(argv=None):
    parser = argparse.ArgumentParser(description="Check which peers the voz coturn relays to.")
    parser.add_argument("--server", required=True, metavar="HOST[:PORT]", help="TURN server, port 3478 by default")
    parser.add_argument("--allow", action="append", default=[], metavar="IP", help="peer that must be relayed to (repeatable)")
    parser.add_argument("--deny", action="append", default=[], metavar="IP", help="peer that must be refused (repeatable)")
    args = parser.parse_args(argv)
    host, port = split_server(args.server)
    allow, deny = args.allow, args.deny
    if not allow and not deny:
        allow = [DEFAULT_ALLOW]
        deny = list(dict.fromkeys(DEFAULT_DENY + (host,)))
    secret = os.environ.get("TURN_SECRET")
    if not secret:
        return fail("TURN_SECRET is not set")
    username, password = rest_credentials(secret, TTL, LABEL)
    client = TurnClient(host, port, username)
    try:
        try:
            client.allocate(password)
            failed = False
            try:
                for kind, peers in (("allow", allow), ("deny", deny)):
                    for ip in peers:
                        line = check_peer(client, ip, kind)
                        print(line, flush=True)
                        failed = failed or line.startswith("FAIL")
            finally:
                try:
                    client.release()
                except TurnError:
                    pass
            return 1 if failed else 0
        except TurnError as error:
            return fail(str(error))
    finally:
        client.close()


if __name__ == "__main__":
    sys.exit(main())
