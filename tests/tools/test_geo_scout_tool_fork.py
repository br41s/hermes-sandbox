"""The rented Off-Site GEO Scout's tool: its memory, its refusals and its e-mail (fork).

The e-mail leaves from BigLobster's SMTP account (a fake server here) to the profile's
``MAINT_REPORT_EMAIL`` with ``OPERATOR_EMAIL`` blind, at most once per local day, and the
target is refused when it is excluded, cooling down, repeated or on the customer's own site.
"""

import json
from datetime import datetime, timedelta
from email import message_from_string
from email.policy import default
from zoneinfo import ZoneInfo

import pytest

from tests.tools.fake_smtp import NoTlsSMTP, running
from tools import geo_scout_tool as geo
from tools import maintenance_mail

MADRID = ZoneInfo("Europe/Madrid")
DEC_14 = datetime(2026, 12, 14, 4, 10, tzinfo=MADRID)

BRIEF = {
    "action": "send_brief", "status": "opportunity",
    "query": "¿Qué toldo elegir para una terraza con mucho viento?",
    "why_it_matters": "Es la pregunta que los buscadores con IA responden citando foros.",
    "platform": "Foro de Bricolaje", "url": "https://www.forobricolaje.example/t/toldos-viento/123",
    "last_activity": "2026-12-09", "account": "Crea una cuenta gratuita con el nombre del negocio.",
    "how_to_post": "1. Entra en el enlace.\n2. Pulsa Responder.\n3. Pega el texto.",
    "asset": "Llevo 20 años instalando toldos en Vigo: con viento, un toldo de brazos invisibles...",
    "rules": "El foro permite decir a qué te dedicas si la respuesta ayuda; un solo enlace.",
    "why_ai_cites": "Los buscadores con IA citan respuestas concretas de foros con actividad.",
}


@pytest.fixture
def smtp(monkeypatch):
    with running() as server:
        monkeypatch.setenv("MAINT_SMTP_HOST", "127.0.0.1")
        monkeypatch.setenv("MAINT_SMTP_PORT", str(server.port))
        monkeypatch.setenv("MAINT_SMTP_FROM", "BigLobster <informes@biglobster.example>")
        monkeypatch.setenv("OPERATOR_EMAIL", "ops@biglobster.example")
        monkeypatch.setattr(maintenance_mail.smtplib, "SMTP", NoTlsSMTP)
        yield server


@pytest.fixture
def profile(tmp_path, monkeypatch):
    values = {"BL_SITE_URL": "https://toldosgarcia.example", "CUSTOMER_NAME": "Toldos García",
              "MAINT_REPORT_EMAIL": "dueno@toldosgarcia.example", "MAINT_TZ": "Europe/Madrid"}
    monkeypatch.setattr("hermes_cli.config.get_env_value", lambda key: values.get(key))
    monkeypatch.setattr(geo, "get_hermes_home", lambda: tmp_path)
    clock = {"now": DEC_14}
    monkeypatch.setattr(geo, "_local_now", lambda: (clock["now"], "Europe/Madrid"))
    values["clock"] = clock
    return values


def call(**args):
    return json.loads(geo.geo_scout(args))


def brief(**changes):
    return call(**{**BRIEF, **changes})


def test_context_names_the_customer_and_hides_the_address(profile):
    ctx = call(action="context")
    assert ctx["customer"] == {"name": "Toldos García", "site_url": "https://toldosgarcia.example",
                               "site_host": "toldosgarcia.example", "language": "es"}
    assert ctx["today"] == "2026-12-14" and ctx["recipient"] == "d***@toldosgarcia.example"
    assert ctx["community_due"] is True and ctx["already_sent_today"] is False
    assert "reddit.com" in ctx["built_in_exclusions"]


def test_the_brief_reaches_the_customer_once_in_plain_spanish(profile, smtp):
    result = brief()
    assert result["sent"] is True and result["to"] == "d***@toldosgarcia.example" and result["operator_copied"]
    [message] = smtp.messages
    assert message["to"] == ["dueno@toldosgarcia.example", "ops@biglobster.example"]
    msg = message_from_string(message["data"], policy=default)
    assert msg["Subject"] == "Toldos García: dónde conseguir que te mencionen esta semana"
    assert msg["Auto-Submitted"] == "auto-generated"
    body = msg.get_body(("plain",)).get_content().replace("\r\n", "\n")
    assert "DÓNDE RESPONDER\nForo de Bricolaje: https://www.forobricolaje.example/t/toldos-viento/123" in body
    assert f"-----\n{BRIEF['asset']}\n-----" in body
    assert "lo publicas tú" in body
    for internal in ("exclusiones", "LEDGER", "geo_scout", "send_brief"):
        assert internal not in body
    # A retried run the same day never mails twice.
    again = brief(url="https://otro.example/t/1")
    assert again["sent"] is False and again["already_sent_today"] is True
    assert call(action="context")["already_sent_today"] is True
    assert len(smtp.messages) == 1


def test_the_pitch_is_remembered_and_its_platform_cools_down(profile, smtp):
    brief()
    profile["clock"]["now"] = DEC_14 + timedelta(days=7)
    ctx = call(action="context")
    assert ctx["already_pitched"][-1]["url"] == BRIEF["url"]
    assert ctx["cooling_down"] == ["forobricolaje.example"]
    refused = brief(url="https://forobricolaje.example/t/otro/9")
    assert "last 21 days" in refused["error"]
    assert "already sent" in brief()["error"]
    profile["clock"]["now"] = DEC_14 + timedelta(days=22)
    assert brief(url="https://forobricolaje.example/t/otro/9")["sent"] is True


@pytest.mark.parametrize(("url", "why"), [
    ("https://www.reddit.com/r/toldos/comments/1", "never a target"),
    ("https://toldosgarcia.example/blog/viento", "own site"),
    ("https://blog.toldosgarcia.example/x", "own site"),
    ("ftp://forobricolaje.example/t/1", "full http(s) address"),
])
def test_a_target_that_may_never_be_pitched_is_refused_and_nothing_is_sent(profile, smtp, url, why):
    assert why in brief(url=url)["error"]
    assert smtp.messages == []
    assert call(action="context")["already_pitched"] == []


def test_the_operators_exclusion_list_is_honoured(profile, smtp, tmp_path):
    (tmp_path / "geo_scout").mkdir()
    (tmp_path / "geo_scout" / "exclusiones.md").write_text(
        "# Exclusiones de Toldos García\n"
        "- forobricolaje.example | excluido | - | el cliente lo pidió\n"
        "- Quora | restringido | - | solo preguntas\n"
        "- foroviejo.example | pausa | 2026-12-01 | ya pasó\n"
        "- foronuevo.example | pausa | hasta nuevo aviso | -\n", encoding="utf-8")
    assert "exclusion list (excluido)" in brief()["error"]
    assert "exclusion list (restringido)" in brief(url="https://es.quora.com/q/1")["error"]
    assert "exclusion list (pausa)" in brief(url="https://foronuevo.example/t/1")["error"]
    assert [row["site"] for row in call(action="context")["exclusions"]] == [
        "forobricolaje.example", "quora", "foronuevo.example"]
    assert brief(url="https://foroviejo.example/t/1")["sent"] is True


def test_a_week_with_nothing_worth_it_says_so_honestly(profile, smtp):
    result = call(action="send_brief", status="nothing", reason="Los hilos abiertos eran de 2019.")
    assert result["sent"] is True
    msg = message_from_string(smtp.messages[0]["data"], policy=default)
    assert msg["Subject"] == "Toldos García: esta semana no hay una oportunidad que merezca la pena"
    assert "Por qué: Los hilos abiertos eran de 2019." in msg.get_body(("plain",)).get_content()
    assert call(action="context")["already_pitched"][-1]["platform"] == "-"


def test_the_community_section_is_monthly(profile, smtp):
    community = {"name": "Comunidad de Toldistas", "url": "https://toldistas.example/", "who": "Instaladores",
                 "why": "Los buscadores la citan.", "rules": "Se permite firmar con la empresa.",
                 "how_to_join": "Registro con correo."}
    assert brief(community=community)["sent"] is True
    body = message_from_string(smtp.messages[0]["data"], policy=default).get_body(("plain",)).get_content()
    assert "UNA COMUNIDAD EN LA QUE MERECE LA PENA ESTAR" in body and "Quién está: Instaladores" in body
    profile["clock"]["now"] = DEC_14 + timedelta(days=7)
    assert call(action="context")["community_due"] is False
    assert "No community section is due" in brief(url="https://otro.example/t/1", community=community)["error"]


def test_english_customers_get_english_headings(profile, smtp):
    profile["CUSTOMER_LANG"] = "en-GB"
    assert brief()["sent"] is True
    msg = message_from_string(smtp.messages[0]["data"], policy=default)
    assert msg["Subject"] == "Toldos García: where to get mentioned this week"
    assert "TEXT TO PASTE" in msg.get_body(("plain",)).get_content()


def test_without_an_address_nothing_is_sent_and_the_pitch_stays_available(profile, smtp):
    profile.pop("MAINT_REPORT_EMAIL")
    result = brief()
    assert result["sent"] is False and result["error"] == "no_recipient"
    assert smtp.messages == []
    ctx = call(action="context")
    assert ctx["already_pitched"] == [] and ctx["already_sent_today"] is False and ctx["recipient"] is None


def test_a_missing_field_is_refused_before_anything_is_sent(profile, smtp):
    assert "'asset' is required" in brief(asset="  ")["error"]
    assert "'status' must be" in brief(status="maybe")["error"]
    assert smtp.messages == []


def test_a_broken_ledger_is_never_read_as_empty(profile, tmp_path):
    (tmp_path / "geo_scout").mkdir()
    (tmp_path / "geo_scout" / "ledger.json").write_text("{nope", encoding="utf-8")
    assert "does not parse" in call(action="context")["error"]


def test_a_refused_send_counts_as_attempted_so_a_retry_never_mails_twice(profile, smtp):
    smtp.refuse = "dueno@toldosgarcia.example"
    result = brief()
    assert result["sent"] is False and result["error"] == "smtp_error"
    ctx = call(action="context")
    assert ctx["already_sent_today"] is True, "the week is spent rather than risk a second copy"
    assert ctx["already_pitched"][-1]["url"] == BRIEF["url"]
    assert brief(url="https://otro.example/t/1")["already_sent_today"] is True
