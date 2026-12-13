"""A minimal SMTP server on localhost for the maintenance e-mail tests (fork).

It speaks just enough of RFC 5321 for ``smtplib``: EHLO/HELO, AUTH PLAIN, MAIL, RCPT, DATA,
RSET, NOOP, QUIT, and records every message it accepts. ``refuse`` makes it answer 550 to
RCPT for one address. STARTTLS is not spoken: tests connect with :class:`NoTlsSMTP`, which
skips the upgrade, so the real ``smtplib`` dialogue is exercised end to end over a socket.
"""

from __future__ import annotations

import base64
import smtplib
import socketserver
import threading
from contextlib import contextmanager
from typing import Iterator


class _Handler(socketserver.StreamRequestHandler):
    def _say(self, line: str) -> None:
        self.wfile.write((line + "\r\n").encode())

    def handle(self) -> None:
        self.owner: FakeSMTP = self.server.owner  # type: ignore[attr-defined]
        self.envelope = {"from": None, "to": []}
        self._say("220 fake.smtp ESMTP")
        verbs = {"EHLO": self._ehlo, "HELO": self._ehlo, "AUTH": self._auth, "MAIL": self._mail,
                 "RCPT": self._rcpt, "DATA": self._data}
        while raw := self.rfile.readline():
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            verb = line.split(" ", 1)[0].upper()
            if verb == "QUIT":
                self._say("221 bye")
                return
            verbs.get(verb, lambda _line: self._say("250 ok"))(line)  # RSET, NOOP, …

    def _ehlo(self, _line: str) -> None:
        self.wfile.write(b"250-fake.smtp\r\n250-AUTH PLAIN\r\n250 8BITMIME\r\n")

    def _auth(self, line: str) -> None:
        parts = base64.b64decode(line.split(" ")[2]).split(b"\0")[1:]
        self.owner.logins.append(tuple(part.decode() for part in parts))
        self._say("235 ok")

    def _mail(self, line: str) -> None:
        self.envelope["from"] = line.split(":", 1)[1].strip().strip("<>").split(">")[0]
        self._say("250 ok")

    def _rcpt(self, line: str) -> None:
        address = line.split(":", 1)[1].strip().strip("<>")
        if address == self.owner.refuse:
            self._say("550 no such user")
            return
        self.envelope["to"].append(address)
        self._say("250 ok")

    def _data(self, _line: str) -> None:
        self._say("354 go ahead")
        body = []
        while (chunk := self.rfile.readline()) not in (b".\r\n", b""):
            body.append(chunk)
        self.owner.messages.append({"from": self.envelope["from"], "to": list(self.envelope["to"]),
                                    "data": b"".join(body).decode("utf-8", "replace")})
        self.envelope["to"] = []
        self._say("250 queued")


class FakeSMTP:
    def __init__(self) -> None:
        self.messages: list[dict] = []
        self.logins: list[tuple] = []
        self.refuse: str | None = None
        self._server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), _Handler)
        self._server.daemon_threads = True
        self._server.owner = self  # type: ignore[attr-defined]
        self.port = self._server.server_address[1]

    def start(self) -> None:
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()


class NoTlsSMTP(smtplib.SMTP):
    """``smtplib.SMTP`` without the STARTTLS upgrade, for the plain-text fake server."""

    def starttls(self, *args, **kwargs):
        return (220, b"skipped in tests")


@contextmanager
def running() -> Iterator[FakeSMTP]:
    server = FakeSMTP()
    server.start()
    try:
        yield server
    finally:
        server.stop()
