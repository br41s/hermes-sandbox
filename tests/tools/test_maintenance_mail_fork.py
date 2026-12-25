"""Website Maintenance's own SMTP sender (tools/maintenance_mail.py), against a fake SMTP server.

What these pin: one Spanish message (text, plus the same text as HTML) to the customer only, the operator in the
envelope and never in a header, a BigLobster sender, settings from the service env only, and
a send that never raises and never echoes the password.
"""

import errno
from email import message_from_string
from email.policy import default

import pytest

from tests.tools.fake_smtp import NoTlsSMTP, running
from tools import maintenance_mail as mail

SENDER = "BigLobster <mantenimiento@biglobster.example>"


def conf(port, **extra):
    return {"host": "127.0.0.1", "port": port, "security": "starttls", "user": "", "password": "",
            "sender": SENDER, "operator": "", **extra}


@pytest.fixture
def smtp():
    with running() as server:
        yield server


def parsed(message):
    return message_from_string(message["data"], policy=default)


def test_a_plain_text_spanish_message_reaches_the_customer_only(smtp):
    result = mail.send("cliente@tienda.example", "Revisión diaria de tu web — tienda.example",
                       "Hola,\n\nTodo lo crítico funciona: formulario, carrito y botones.\n",
                       conf=conf(smtp.port), smtp_factory=NoTlsSMTP)
    assert result == {"sent": True, "channel": "smtp", "to": "c***@tienda.example", "operator_copied": False,
                      "error": None, "detail": None}
    [message] = smtp.messages
    assert message["from"] == "mantenimiento@biglobster.example"
    assert message["to"] == ["cliente@tienda.example"]
    msg = parsed(message)
    assert msg["From"] == SENDER and msg["To"] == "cliente@tienda.example"
    assert msg["Subject"] == "Revisión diaria de tu web — tienda.example"
    assert msg["Auto-Submitted"] == "auto-generated"
    assert msg.get_content_type() == "multipart/alternative"
    text = msg.get_body(("plain",))
    assert text.get_content_charset() == "utf-8"
    assert "formulario, carrito y botones" in text.get_content()


def test_the_text_also_goes_as_html_so_the_relay_keeps_the_text_part(smtp):
    """Brevo makes a text-only message HTML-only with a tracking pixel, which Gmail files as
    spam (2026-12-21). Both parts, same text: the HTML escaped, links clickable."""
    mail.send("cliente@tienda.example", "Tu web está lista",
              "Hola, <Tienda> & Cía:\nPanel: https://s-x.sites.biglobster.top/panel.\n",
              conf=conf(smtp.port), smtp_factory=NoTlsSMTP)
    msg = parsed(smtp.messages[0])
    assert [p.get_content_type() for p in msg.iter_parts()] == ["text/plain", "text/html"]
    html = msg.get_body(("html",)).get_content()
    assert "Hola, &lt;Tienda&gt; &amp; Cía:<br>" in html
    assert ('<a href="https://s-x.sites.biglobster.top/panel">'
            'https://s-x.sites.biglobster.top/panel</a>.') in html
    assert "<Tienda>" not in html


def test_the_operator_copy_is_blind(smtp):
    result = mail.send("cliente@tienda.example", "Asunto", "Cuerpo",
                       conf=conf(smtp.port, operator="ops@biglobster.example"), smtp_factory=NoTlsSMTP)
    assert result["sent"] and result["operator_copied"]
    [message] = smtp.messages
    assert message["to"] == ["cliente@tienda.example", "ops@biglobster.example"]
    msg = parsed(message)
    assert "ops@biglobster.example" not in str(msg["To"]) and msg["Bcc"] is None and msg["Cc"] is None


def test_it_signs_in_and_never_returns_the_password(smtp):
    smtp.refuse = "cliente@tienda.example"
    result = mail.send("cliente@tienda.example", "Asunto", "Cuerpo",
                       conf=conf(smtp.port, user="mailer", password="s3cret-pw"), smtp_factory=NoTlsSMTP)
    assert smtp.logins == [("mailer", "s3cret-pw")]
    assert result["sent"] is False and result["error"] == "smtp_error"
    assert "s3cret-pw" not in str(result) and "mailer" not in str(result)


def test_a_subject_cannot_add_headers(smtp):
    mail.send("cliente@tienda.example", "Hola\r\nBcc: victima@otro.example", "Cuerpo",
              conf=conf(smtp.port), smtp_factory=NoTlsSMTP)
    msg = parsed(smtp.messages[0])
    assert msg["Bcc"] is None and msg["Subject"] == "Hola Bcc: victima@otro.example"


@pytest.mark.parametrize(("to", "error"), [(None, "no_recipient"), ("", "no_recipient"),
                                           ("a@b.example, c@d.example", "invalid_recipient"),
                                           ("no es un correo", "invalid_recipient")])
def test_no_usable_recipient_sends_nothing(smtp, to, error):
    result = mail.send(to, "Asunto", "Cuerpo", conf=conf(smtp.port), smtp_factory=NoTlsSMTP)
    assert result["sent"] is False and result["error"] == error
    assert smtp.messages == []


@pytest.mark.parametrize("missing", [{"host": ""}, {"sender": ""}, {"sender": "sin arroba"}])
def test_an_unconfigured_account_sends_nothing(smtp, missing):
    result = mail.send("cliente@tienda.example", "Asunto", "Cuerpo", conf=conf(smtp.port, **missing),
                       smtp_factory=NoTlsSMTP)
    assert result["error"] == "smtp_not_configured" and smtp.messages == []


@pytest.fixture
def pauses(monkeypatch):
    slept = []
    monkeypatch.setattr(mail.time, "sleep", slept.append)
    return slept


def flaky(errors):
    """An SMTP factory that raises each of ``errors`` in turn, then connects."""
    left = list(errors)

    def connect(*args, **kwargs):
        if left:
            raise left.pop(0)
        return NoTlsSMTP(*args, **kwargs)
    return connect


def test_a_connection_cut_for_seconds_still_sends_once(smtp, pauses):
    cut = OSError(errno.EHOSTUNREACH, "No route to host")
    result = mail.send("cliente@tienda.example", "Asunto", "Cuerpo", conf=conf(smtp.port),
                       smtp_factory=flaky([cut, cut]))
    assert result["sent"] is True and len(smtp.messages) == 1
    assert pauses == [1, 4]


def test_a_timeout_is_not_tried_again(smtp, pauses):
    result = mail.send("cliente@tienda.example", "Asunto", "Cuerpo", conf=conf(smtp.port),
                       smtp_factory=flaky([TimeoutError("timed out")]))
    assert result["error"] == "smtp_error" and pauses == [] and smtp.messages == []


def test_a_failure_after_connecting_is_not_tried_again(smtp, pauses):
    """The server may already have the message: a retry could send it twice."""
    opened = []

    class CutWhileSending(NoTlsSMTP):
        def __init__(self, *args, **kwargs):
            opened.append(1)
            super().__init__(*args, **kwargs)

        def send_message(self, *args, **kwargs):
            super().send_message(*args, **kwargs)
            raise ConnectionResetError("cut")

    result = mail.send("cliente@tienda.example", "Asunto", "Cuerpo", conf=conf(smtp.port),
                       smtp_factory=CutWhileSending)
    assert result["error"] == "smtp_error" and pauses == []
    assert len(opened) == 1 and len(smtp.messages) == 1


def test_a_server_that_does_not_answer_is_reported_not_raised(pauses):
    with running() as server:
        port = server.port
    result = mail.send("cliente@tienda.example", "Asunto", "Cuerpo", conf=conf(port, password="pw-123"),
                       smtp_factory=NoTlsSMTP)
    assert result["sent"] is False and result["error"] == "smtp_error"
    assert result["detail"] and "pw-123" not in result["detail"]
    assert pauses == [1, 4]


def test_settings_come_from_the_service_env_only():
    env = {"MAINT_SMTP_HOST": "smtp.example", "MAINT_SMTP_PORT": "465", "MAINT_SMTP_USER": "u",
           "MAINT_SMTP_PASSWORD": "p", "MAINT_SMTP_FROM": SENDER, "OPERATOR_EMAIL": "ops@biglobster.example"}
    found = mail.settings(env)
    assert found == {"host": "smtp.example", "port": 465, "security": "ssl", "user": "u", "password": "p",
                     "sender": SENDER, "operator": "ops@biglobster.example"}
    assert mail.settings({"MAINT_SMTP_HOST": "h"})["port"] == 587
    assert mail.settings({"MAINT_SMTP_HOST": "h"})["security"] == "starttls"
    assert mail.settings({"OPERATOR_EMAIL": "no-valida"})["operator"] == ""


def test_the_sender_reads_os_environ_not_the_profile_scope(monkeypatch):
    """A tenant may edit its own .env; the SMTP account must not follow it."""
    monkeypatch.setattr("hermes_cli.config.get_env_value", lambda key: pytest.fail(f"scope read {key}"))
    monkeypatch.setenv("MAINT_SMTP_HOST", "smtp.service.example")
    assert mail.settings()["host"] == "smtp.service.example"
