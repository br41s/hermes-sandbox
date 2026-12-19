"""Tests de probar_relay.py sin coturn: python3 voz/coturn/test_probar_relay.py"""

import base64
import contextlib
import hashlib
import hmac
import io
import os
import socket
import struct
import sys
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import probar_relay


def integrity_offset(data):
    pos = 20
    end = 20 + struct.unpack("!H", data[2:4])[0]
    while pos + 4 <= end:
        attr_type, size = struct.unpack("!HH", data[pos:pos + 4])
        if attr_type == probar_relay.ATTR_MESSAGE_INTEGRITY:
            return pos
        pos += 4 + size + (-size % 4)
    return None


class FakeTurn:
    """Un coturn de mentira en 127.0.0.1 que responde lo justo para main()."""

    def __init__(self, secret, refuse_deny=True):
        self.secret = secret
        self.refuse_deny = refuse_deny
        self.refreshed = False
        self.errors = []
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.socket.bind(("127.0.0.1", 0))
        self.socket.settimeout(0.2)
        self.address = self.socket.getsockname()
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def close(self):
        self.socket.close()
        self.thread.join(timeout=2)

    def run(self):
        try:
            while not self.refreshed:
                try:
                    data, addr = self.socket.recvfrom(2048)
                except TimeoutError:
                    continue
                except OSError:
                    return
                self.handle(data, addr)
        except Exception as error:  # health: allow BLE001 -- the fake server's thread boundary: the test re-raises it
            self.errors.append(error)

    def handle(self, data, addr):
        msg_type, txid, attrs = probar_relay.parse_message(data)
        if msg_type == probar_relay.ALLOCATE_REQUEST:
            if probar_relay.ATTR_MESSAGE_INTEGRITY in attrs and self.integrity_ok(data, attrs):
                reply = probar_relay.ALLOCATE_SUCCESS
                answer = [
                    (probar_relay.ATTR_XOR_RELAYED_ADDRESS, probar_relay.xor_address("127.0.0.1", 49152)),
                    (probar_relay.ATTR_LIFETIME, struct.pack("!I", 600)),
                ]
            else:
                reply = 0x0113
                answer = [
                    (probar_relay.ATTR_ERROR_CODE, probar_relay.error_value(401, "Unauthorized")),
                    (probar_relay.ATTR_REALM, b"r"),
                    (probar_relay.ATTR_NONCE, b"n"),
                ]
        elif msg_type == probar_relay.CREATE_PERMISSION_REQUEST:
            ip, _ = probar_relay.decode_xor_address(attrs[probar_relay.ATTR_XOR_PEER_ADDRESS])
            if ip == "10.250.250.2" and self.refuse_deny:
                reply = 0x0118
                answer = [(probar_relay.ATTR_ERROR_CODE, probar_relay.error_value(403, "Forbidden"))]
            else:
                reply = probar_relay.CREATE_PERMISSION_SUCCESS
                answer = []
        elif msg_type == probar_relay.REFRESH_REQUEST:
            self.refreshed = True
            reply = probar_relay.REFRESH_SUCCESS
            answer = [(probar_relay.ATTR_LIFETIME, struct.pack("!I", 0))]
        else:
            return
        self.socket.sendto(probar_relay.build_message(reply, txid, answer, None), addr)

    def integrity_ok(self, data, attrs):
        username = attrs.get(probar_relay.ATTR_USERNAME)
        offset = integrity_offset(data)
        if username is None or offset is None:
            return False
        password = base64.b64encode(hmac.new(self.secret.encode(), username, hashlib.sha1).digest()).decode()
        key = hashlib.md5(f"{username.decode()}:r:{password}".encode(), usedforsecurity=False).digest()
        return hmac.new(key, data[:offset], hashlib.sha1).digest() == attrs[probar_relay.ATTR_MESSAGE_INTEGRITY]


class TestRestCredentials(unittest.TestCase):
    def test_matches_hmac_base64_computed_here(self):
        usuario, clave = probar_relay.rest_credentials("s3cr3t", 300, "probar-relay", now=1000)
        self.assertEqual(usuario, "1300:probar-relay")
        esperada = base64.b64encode(hmac.new(b"s3cr3t", usuario.encode(), hashlib.sha1).digest()).decode()
        self.assertEqual(clave, esperada)


class TestBuildMessage(unittest.TestCase):
    def test_with_a_key_round_trips_and_carries_the_integrity(self):
        key = hashlib.md5(b"user:realm:pass", usedforsecurity=False).digest()
        txid = bytes(range(12))
        data = probar_relay.build_message(
            probar_relay.ALLOCATE_REQUEST, txid, [(probar_relay.ATTR_USERNAME, b"alice")], key
        )
        tipo, devuelto, attrs = probar_relay.parse_message(data)
        self.assertEqual((tipo, devuelto), (probar_relay.ALLOCATE_REQUEST, txid))
        self.assertEqual(attrs[probar_relay.ATTR_USERNAME], b"alice")
        self.assertEqual(struct.unpack("!H", data[2:4])[0], len(data) - 20)
        offset = integrity_offset(data)
        self.assertIsNotNone(offset)
        self.assertEqual(data[offset + 4:offset + 24], hmac.new(key, data[:offset], hashlib.sha1).digest())

    def test_without_a_key_has_no_integrity(self):
        data = probar_relay.build_message(probar_relay.REFRESH_REQUEST, b"\x01" * 12, [], None)
        _, _, attrs = probar_relay.parse_message(data)
        self.assertNotIn(probar_relay.ATTR_MESSAGE_INTEGRITY, attrs)
        self.assertEqual(struct.unpack("!H", data[2:4])[0], 0)


class TestXorAddress(unittest.TestCase):
    def test_decodes_back_to_the_same_ip(self):
        valor = probar_relay.xor_address("10.250.250.2", 0)
        self.assertEqual(valor[:2], b"\x00\x01")
        puerto = struct.unpack("!H", valor[2:4])[0] ^ 0x2112
        ip = socket.inet_ntoa(
            bytes(a ^ b for a, b in zip(valor[4:8], struct.pack("!I", probar_relay.MAGIC_COOKIE)))
        )
        self.assertEqual((ip, puerto), ("10.250.250.2", 0))
        self.assertEqual(probar_relay.decode_xor_address(valor), ("10.250.250.2", 0))


class TestErrorCode(unittest.TestCase):
    def test_parses_class_and_number(self):
        self.assertEqual(probar_relay.error_code(b"\x00\x00\x04\x03Forbidden"), (403, "Forbidden"))


class TestEndToEnd(unittest.TestCase):
    def setUp(self):
        self.secret = "s3cr3t"
        self.previa = os.environ.get("TURN_SECRET")
        os.environ["TURN_SECRET"] = self.secret
        self.addCleanup(self.restaurar)

    def restaurar(self):
        if self.previa is None:
            os.environ.pop("TURN_SECRET", None)
        else:
            os.environ["TURN_SECRET"] = self.previa

    def correr(self, *argv):
        salida, error = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(salida), contextlib.redirect_stderr(error):
            codigo = probar_relay.main(list(argv))
        return codigo, salida.getvalue(), error.getvalue()

    def servidor(self, **kwargs):
        servidor = FakeTurn(self.secret, **kwargs)
        self.addCleanup(servidor.close)
        return servidor

    def test_the_denied_peer_is_refused_and_the_allowed_one_relayed(self):
        servidor = self.servidor()
        codigo, salida, error = self.correr(
            "--server", f"127.0.0.1:{servidor.address[1]}", "--allow", "10.250.250.5", "--deny", "10.250.250.2"
        )
        self.assertEqual(codigo, 0, error)
        self.assertIn("PASS allow 10.250.250.5", salida)
        self.assertIn("PASS deny 10.250.250.2 (403 Forbidden)", salida)
        self.assertTrue(servidor.refreshed)
        self.assertEqual(servidor.errors, [])
        self.assertEqual(error, "")

    def test_a_relayed_denied_peer_fails(self):
        servidor = self.servidor(refuse_deny=False)
        codigo, salida, _ = self.correr(
            "--server", f"127.0.0.1:{servidor.address[1]}", "--allow", "10.250.250.5", "--deny", "10.250.250.2"
        )
        self.assertEqual(codigo, 1)
        self.assertIn("FAIL deny 10.250.250.2 (relay allowed)", salida)
        self.assertTrue(servidor.refreshed)


class TestMissingSecret(unittest.TestCase):
    def test_returns_2_without_touching_the_network(self):
        previa = os.environ.pop("TURN_SECRET", None)
        self.addCleanup(self.restaurar, previa)
        salida, error = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(salida), contextlib.redirect_stderr(error):
            codigo = probar_relay.main(["--server", "127.0.0.1:9", "--allow", "10.250.250.5"])
        self.assertEqual(codigo, 2)
        self.assertIn("TURN_SECRET", error.getvalue())
        self.assertEqual(salida.getvalue(), "")

    def restaurar(self, previa):
        if previa is not None:
            os.environ["TURN_SECRET"] = previa


if __name__ == "__main__":
    unittest.main()
