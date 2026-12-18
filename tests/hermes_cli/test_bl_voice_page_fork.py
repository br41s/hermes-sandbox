"""The connect page's phone receptionist: ``voice_page.page_html`` and the routes that call ``voice``.

``voice.py`` is written in parallel by another session: this file installs a fake module in
``sys.modules`` before the package is imported (its ``__init__`` loads ``routes``, which imports
``voice``), so only the page and the routes are under test here. Nothing reaches the network.
"""

import asyncio
import re
import sys
import time
import types
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


class _Voice:
    """The fake ``voice`` module: its interface, with the state the tests set."""

    KEY = "ai-receptionist"
    NUMBER_KINDS = ("forward", "twilio", "sip")
    SIP_HOST = "62.83.91.62"

    def __init__(self) -> None:
        self.info = None
        self.number_error = None
        self.test_error = None
        self.calls = []
        self.requested = []

    def split(self, order):
        agents, manual = list(order.get("agents") or []), order.get("manual")
        wanted = self.KEY in agents or (isinstance(manual, list) and self.KEY in manual)
        if not wanted:
            return order, False
        out = {**order, "agents": [a for a in agents if a != self.KEY]}
        if isinstance(manual, list):
            out["manual"] = [m for m in manual if m != self.KEY]
        return out, True

    async def request(self, order, openrouter_key=None, now=None):
        self.requested.append((order["order_id"], openrouter_key))

    def facts(self, order_id):
        return self.info

    async def set_number(self, order_id, kind, number):
        self.calls.append(("set_number", order_id, kind, number))
        return self.number_error

    async def request_test(self, order_id):
        self.calls.append(("request_test", order_id))
        return self.test_error


_FAKE = _Voice()
_fake_module = types.ModuleType("hermes_cli.bl_connect.voice")
for _name in ("KEY", "NUMBER_KINDS", "SIP_HOST", "split", "request", "facts", "set_number", "request_test"):
    setattr(_fake_module, _name, getattr(_FAKE, _name))
sys.modules["hermes_cli.bl_connect.voice"] = _fake_module

from hermes_cli import bl_rental_webhook as rental
from hermes_cli.bl_connect import chat, flow, order_link, pages, sessions, voice_page
from hermes_cli.bl_connect import routes

LINK_SECRET = "test-webhook-secret"


@pytest.fixture
def voice():
    _FAKE.info = None
    _FAKE.number_error = None
    _FAKE.test_error = None
    _FAKE.calls = []
    _FAKE.requested = []
    return _FAKE


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv(order_link.SECRET_ENV_VAR, LINK_SECRET)
    monkeypatch.setenv(flow.BASE_URL_ENV, "https://hermes.test")
    state = {"ceo": []}
    monkeypatch.setattr(rental, "_notify_ceo", state["ceo"].append)
    return state


@pytest.fixture
def client(env):
    app = FastAPI()
    app.include_router(routes.router)
    return TestClient(app, base_url="https://testserver", follow_redirects=False)


def _info(status, **overrides):
    return {"status": status, "number": "", "number_kind": "", "number_error": "", "test_checked_at": 0,
            "test_pending": False, "test_seen": False, **overrides}


def _order(**overrides):
    return {"order_id": "ord_v", "slug": "bl-tienda", "client_name": "Tienda Ejemplo", "email": "ana@tienda.example",
            "agents": ["ai-receptionist"], "runs_per_week": 2, "exp": int(time.time()) + 3600, **overrides}


def _provisioned(order_id="ord_v"):
    rental._save_state(rental.ORDERS_FILENAME, {order_id: {
        "status": "provisioned", "result": {
            "site_url": "https://tienda.example", "publish_mode": "draft", "runs_per_week": 2,
            "platform": "wordpress"}}})


def _session(client):
    return sessions.load(client.cookies.get(sessions.COOKIE))


def _open(client, **order):
    response = client.get("/conectar", params={"o": order_link.mint(_order(**order))})
    assert response.status_code == 303


# ── page_html ───────────────────────────────────────────────────────────────

def test_no_info_renders_nothing():
    assert voice_page.page_html(None, "es", "tok") == ""


@pytest.mark.parametrize(("lang", "title", "text"), [
    ("es", "Recepcionista telefónica", "Tu recepcionista ya atiende las llamadas del +34986123456."),
    ("en", "Phone receptionist", "Your receptionist now answers calls to +34986123456."),
])
def test_a_live_receptionist_names_its_number(lang, title, text):
    html = voice_page.page_html(_info("live", number="+34986123456"), lang, "tok")
    assert html.startswith(f'<div class="voice"><h3>{title}</h3>') and text in html


@pytest.mark.parametrize(("lang", "text"), [
    ("es", "Tu recepcionista se prepara en cuanto terminemos lo de arriba."),
    ("en", "Your receptionist is set up as soon as we finish the above."),
])
def test_a_pending_order_waits_for_the_order(lang, text):
    html = voice_page.page_html(_info("needs_number"), lang, "tok", pending=True)
    assert text in html and "<form" not in html


@pytest.mark.parametrize("status", ["waiting_order", "requested", "creating_flow", "creating_inbox",
                                    "waiting_chat"])
@pytest.mark.parametrize(("lang", "text"), [
    ("es", "Estamos preparando tu recepcionista."),
    ("en", "We're preparing your receptionist."),
])
def test_every_preparing_status_says_so(status, lang, text):
    assert text in voice_page.page_html(_info(status), lang, "tok")


@pytest.mark.parametrize(("lang", "text"), [
    ("es", "Algo ha fallado al preparar tu recepcionista."),
    ("en", "Something failed while preparing your receptionist."),
])
def test_a_blocked_receptionist_is_told_plainly(lang, text):
    assert text in voice_page.page_html(_info("blocked"), lang, "tok")


@pytest.mark.parametrize(("lang", "intro", "save"), [
    ("es", "Elige cómo llegan las llamadas a tu recepcionista.", "Guardar el número"),
    ("en", "Choose how calls reach your receptionist.", "Save the number"),
])
def test_the_number_form_offers_three_kinds_and_the_csrf(lang, intro, save):
    html = voice_page.page_html(_info("needs_number"), lang, "csrf-token")
    assert intro in html and save in html
    assert 'name="csrf" value="csrf-token"' in html and 'name="action" value="voice_number"' in html
    assert html.count('name="number_kind"') == 3 and html.count(" checked") == 1
    for kind in ("forward", "twilio", "sip"):
        assert f'name="number_kind" value="{kind}"' in html
    assert 'name="number_kind" value="forward" checked' in html
    assert 'name="number" type="tel" required maxlength="20"' in html


@pytest.mark.parametrize(("lang", "text"), [
    ("es", "Ese número ya lo usa otra recepcionista. Escribe otro."),
    ("en", "That number is already used by another receptionist. Enter another one."),
])
def test_a_taken_number_asks_for_another(lang, text):
    html = voice_page.page_html(_info("needs_number", number_error="number_taken"), lang, "tok")
    assert f'<p class="notice">{text}</p>' in html


@pytest.mark.parametrize(("lang", "text"), [
    ("es", "Estamos conectando el +34986123456. Vuelve a abrir este enlace en unos minutos."),
    ("en", "We're connecting +34986123456. Open this link again in a few minutes."),
])
def test_adding_number_names_it(lang, text):
    assert text in voice_page.page_html(_info("adding_number", number="+34986123456"), lang, "tok")


@pytest.mark.parametrize("lang", ["es", "en"])
def test_the_twilio_test_call_shows_the_twiml(lang):
    html = voice_page.page_html(_info("testing", number="+34986123456", number_kind="twilio"), lang, "tok")
    assert "sip:34986123456@62.83.91.62:5060;transport=udp;edge=frankfurt" in html
    assert "&lt;Response&gt;&lt;Dial answerOnBridge=&quot;true&quot;&gt;" in html


def test_the_forward_test_call_gives_the_dial_code_and_twiml():
    html = voice_page.page_html(_info("testing", number="+34986123456", number_kind="forward"), "es", "tok")
    assert "**21*+34986123456#" in html and "sip:34986123456@62.83.91.62:5060" in html


def test_the_sip_test_call_has_no_twiml():
    html = voice_page.page_html(_info("testing", number="+34986123456", number_kind="sip"), "es", "tok")
    assert "Te enviamos por correo el servidor" in html and "<pre" not in html


@pytest.mark.parametrize(("lang", "text"), [
    ("es", "Comprobando tu llamada de prueba…"),
    ("en", "Checking your test call…"),
])
def test_a_pending_check_shows_no_button(lang, text):
    html = voice_page.page_html(_info("testing", number="+34986123456", number_kind="twilio", test_pending=True),
                                lang, "tok")
    assert text in html and 'value="voice_test"' not in html


@pytest.mark.parametrize(("lang", "no_call", "button"), [
    ("es", "Todavía no vemos ninguna llamada de prueba. Llama otra vez y pulsa el botón.",
     "Ya he hecho la llamada de prueba"),
    ("en", "We don't see a test call yet. Call again and press the button.", "I've made the test call"),
])
def test_a_finished_check_without_a_call_asks_for_another(lang, no_call, button):
    html = voice_page.page_html(_info("testing", number="+34986123456", number_kind="twilio",
                                      test_checked_at=1700000000), lang, "tok")
    assert f'<p class="notice">{no_call}</p>' in html and button in html and 'value="voice_test"' in html


def test_a_seen_test_call_just_offers_the_button():
    html = voice_page.page_html(_info("testing", number="+34986123456", number_kind="twilio", test_checked_at=1,
                                      test_seen=True), "es", "tok")
    assert "Todavía no vemos" not in html and "Ya he hecho la llamada de prueba" in html


def test_every_shown_value_is_escaped():
    evil = "<script>alert(1)</script>"
    for status, kind in (("live", ""), ("adding_number", ""), ("needs_number", ""), ("testing", "twilio"),
                         ("testing", "forward"), ("testing", "sip")):
        assert "<script>" not in voice_page.page_html(_info(status, number=evil, number_kind=kind), "es", "tok")
    html = voice_page.page_html(_info("testing", number=evil, number_kind="twilio"), "es", "<script>csrf</script>")
    assert "<script>" not in html and "&lt;script&gt;csrf&lt;/script&gt;" in html


def test_an_unknown_status_renders_nothing():
    assert voice_page.page_html(_info("something_else"), "es", "tok") == ""


# ── routes ──────────────────────────────────────────────────────────────────

def test_a_signed_link_with_the_receptionist_marks_the_session(client, env, voice):
    _open(client)
    session = _session(client)
    assert session["voice"] and not session.get("chat") and "ai-receptionist" not in session["order"]["agents"]


def test_chat_and_receptionist_sections_both_show_on_the_done_page(client, env, voice):
    _provisioned()
    rental._save_state(chat.CHAT_FILENAME, {"chats": {"ord_v": {"status": "live", "platform": "bl-site"}}})
    voice.info = _info("needs_number")
    _open(client, agents=["chat-assistant", "ai-receptionist"])
    session = _session(client)
    assert session["chat"] and session["voice"] and session["step"] == "done"
    page = client.get("/conectar").text
    assert "Tu chat ya aparece en tu web." in page and "Elige cómo llegan las llamadas" in page


def test_a_pending_order_shows_the_receptionist_waiting_too(client, env, voice):
    rental._save_state(rental.ORDERS_FILENAME, {"ord_v": {"status": "in_flight", "pending": True}})
    voice.info = _info("needs_number")
    _open(client)
    session = _session(client)
    assert session["step"] == "pending" and session["voice"]
    assert "Tu recepcionista se prepara en cuanto terminemos lo de arriba." in client.get("/conectar").text


def test_a_receptionist_only_order_says_so_on_the_done_page(env, voice):
    session = {"order": _order(), "site": {"url": "https://tienda.example", "platform": "wordpress",
                                           "add_to": "bl-vieja"}, "voice": True, "csrf": "t"}
    assert asyncio.run(routes._chat_alone(session)) is None
    assert session["done"]["voice_only"] and session["done"]["chat_only"]
    assert "Tu recepcionista telefónica se está preparando para https://tienda.example." in pages.render(session)
    both = {"order": _order(agents=["chat-assistant", "ai-receptionist"]), "chat": True, "voice": True, "csrf": "t",
            "site": {"url": "https://tienda.example", "platform": "wordpress", "add_to": "bl-vieja"}}
    assert asyncio.run(routes._chat_alone(both)) is None
    assert "voice_only" not in both["done"] and both["done"]["chat_only"]


def test_the_voice_number_form_posts_the_csrf_and_the_typed_number(client, env, voice):
    _provisioned()
    _open(client)
    voice.info = _info("needs_number")
    page = client.get("/conectar").text
    csrf = re.search(r'name="csrf" value="([^"]+)"', page).group(1)
    assert csrf == _session(client)["csrf"] and 'name="action" value="voice_number"' in page

    voice.number_error = "bad_number"
    response = client.post("/conectar", data={"csrf": csrf, "action": "voice_number", "number_kind": "forward",
                                              "number": "+34 986 123 456"})
    assert response.status_code == 303
    assert voice.calls == [("set_number", "ord_v", "forward", "+34 986 123 456")]
    next_page = client.get("/conectar").text
    assert "Ese número no parece válido" in next_page


def test_the_voice_test_form_asks_for_the_test_call(client, env, voice):
    _provisioned()
    _open(client)
    voice.test_error = "not_ready"
    response = client.post("/conectar", data={"csrf": _session(client)["csrf"], "action": "voice_test"})
    assert response.status_code == 303
    assert voice.calls == [("request_test", "ord_v")]
    assert "Tu recepcionista aún no está lista para eso." in client.get("/conectar").text


def test_a_bad_csrf_is_refused_and_voice_is_never_called(client, env, voice):
    _provisioned()
    _open(client)
    for form in ({"action": "voice_number", "number_kind": "twilio", "number": "+34986123456"},
                 {"action": "voice_test"}):
        response = client.post("/conectar", data={"csrf": "wrong", **form})
        assert response.status_code == 400
    assert not voice.calls and not voice.requested


# ── the hand-made link ──────────────────────────────────────────────────────

def test_the_hand_made_link_accepts_the_receptionist(env):
    from scripts.bl_connect_link import build_link

    url = build_link("o1", "bl-x", "X", ["ai-receptionist"], 2, 14)
    payload = order_link.verify(parse_qs(urlparse(url).query)["o"][0])
    assert payload["agents"] == ["ai-receptionist"]
