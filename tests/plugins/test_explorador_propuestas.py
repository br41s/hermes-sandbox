"""Who decides each of the Explorador's proposals: the code, the reviewer or the owner."""
from __future__ import annotations

import json
import time

import pytest

from hermes_cli import kanban_db as kb
from hermes_cli.kanban_db_connect import connect_closing
from plugins.explorador import decisiones, propuestas, revisor, tablero, textos
from scripts import explorador_decisiones as cli

OWNER = "42"
FREE = {"titulo": "Unirse a un foro", "que": "Crear el perfil de BigLobster en el foro", "porque": "Hay pymes",
        "url": "https://foro.example/alta", "coste": "gratis, sin tarjeta", "paga": False,
        "contacta_personas": False, "datos_de_brais": False, "compromete": False}


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_KANBAN_HOME", str(tmp_path))
    monkeypatch.setenv("TELEGRAM_ALLOWED_USERS", f"7, {OWNER}")
    kb.create_board(tablero.BOARD, name="Explorador")
    propuestas.ledger_path().parent.mkdir(parents=True)
    propuestas.ledger_path().write_text('{"propuestas": []}')
    return tmp_path


@pytest.fixture
def reviewer(monkeypatch):
    answers = {"next": ("aprobar", "bien"), "asked": []}

    def review(proposal, rules, client=None):
        answers["asked"].append(proposal["titulo"])
        return answers["next"]

    monkeypatch.setattr(revisor, "review", review)
    monkeypatch.setattr(textos, "check", lambda text, sources, rules: [])
    return answers


def call(**args):
    return json.loads(propuestas.handle(args))


def send(**changes):
    return call(action="enviar", **{**FREE, **changes})


def card(ref):
    with connect_closing(board=tablero.BOARD) as conn:
        return kb.get_task(conn, ref)


def say(text, user=OWNER, platform="telegram"):
    return decisiones.on_message(platform=platform, source={"user_id": user}, text=text)


def ask_one(reviewer, **changes):
    row = send(**{"compromete": True, **changes})
    assert row["id"] in decisiones.daily()
    return row


# --- routing ---------------------------------------------------------------

@pytest.mark.parametrize("decision, state, status", [
    ("aprobar", "aprobada", "ready"), ("descartar", "descartada", "archived"), ("brais", "espera", "review")])
def test_the_reviewer_decides_what_is_not_delicate(home, reviewer, decision, state, status):
    reviewer["next"] = (decision, "motivo")
    row = send()
    assert row["estado"] == state
    assert card(row["tarjeta"]).status == status


@pytest.mark.parametrize("changes", [
    {"contacta_personas": True}, {"datos_de_brais": True}, {"compromete": True},
    {"que": "Pagar el plan anual"}, {"que": "Mandar un mensaje privado al administrador"},
    {"que": "Enviar un email a la directora"}, {"que": "Rellenar con nombre y teléfono de Brais"},
    {"que": "Firmar el acuerdo de socio"}, {"que": "Eliminar la ficha antigua"},
    {"que": "Dar la tarjeta para el alta escrita en el foro"}, {"que": "Entrar sin presentarse y escribir a los socios"},
])
def test_a_delicate_one_never_reaches_the_reviewer(home, reviewer, changes):
    assert send(**{"texto": "Un texto.", **changes})["estado"] == "espera"
    assert reviewer["asked"] == []


@pytest.mark.parametrize("changes", [{"paga": True}, {"coste": "19 USD/mes"}, {"coste": "499€ al año"},
                                     {"coste": "$5"}, {"coste": "10 euros"}])
def test_what_costs_money_is_discarded_without_asking(home, reviewer, changes):
    assert send(**changes)["estado"] == "descartada"
    assert reviewer["asked"] == [] and decisiones.daily() == ""


@pytest.mark.parametrize("coste", ["gratis", "gratis, no pide tarjeta", "0 €", "sin ningún pago", "$0"])
def test_saying_it_is_free_is_not_delicate(home, reviewer, coste):
    assert send(coste=coste)["estado"] == "aprobada"


@pytest.mark.parametrize("que", ["Publicar el texto escrito en la tarjeta", "Seguir la tarjeta t_0b7ed11b",
                                 "Unirse solo para leer, sin presentarse ni escribir"])
def test_a_board_card_or_only_reading_is_not_delicate(home, reviewer, que):
    assert send(que=que, texto="Un texto.")["estado"] == "aprobada"


def test_without_a_reviewer_nothing_is_approved_and_the_next_run_asks_again(home, reviewer):
    reviewer["next"] = None
    row = send()
    assert row["estado"] == "sin_revisar"
    assert call(action="hecha", id=row["id"], resultado="x")["success"] is False
    reviewer["next"] = ("aprobar", "ok")
    assert [p["id"] for p in call(action="lista")["aprobadas"]] == [row["id"]]


def test_a_missing_flag_is_refused(home, reviewer):
    args = {k: v for k, v in FREE.items() if k != "paga"}
    assert "paga" in call(action="enviar", **args)["error"]


def test_a_refused_one_is_not_asked_twice(home, reviewer):
    reviewer["next"] = ("descartar", "aporta poco")
    first = send()
    reviewer["next"] = ("aprobar", "ok")
    again = send()
    assert again["repetida"] and again["id"] == first["id"] and again["estado"] == "descartada"


def test_an_approved_one_is_closed_with_its_result(home, reviewer):
    row = send()
    assert call(action="hecha", id=row["id"], resultado="https://foro.example/biglobster")["estado"] == "hecha"
    assert card(row["tarjeta"]).status == "done"


def test_a_board_that_fails_does_not_stop_the_decision(home, reviewer, monkeypatch):
    monkeypatch.setattr(kb, "create_task", lambda *a, **k: 1 / 0)
    assert send()["estado"] == "aprobada"


def review_step(tool, board):
    return decisiones.review_step_middleware(tool, {"board": board}, lambda: "ran")


def test_off_until_the_setup_script_creates_the_record(home, reviewer):
    propuestas.ledger_path().unlink()
    assert send()["success"] is False
    assert not propuestas.active() and decisiones.daily() == "" and say("sí D1") is None
    assert review_step("kanban_request_review", "explorador") == "ran"


# --- the owner's answer ----------------------------------------------------

@pytest.mark.parametrize("text, expected", [
    ("sí D7", [("D7", True, "")]), ("Si d7.", [("D7", True, "")]), ("ok D 7", [("D7", True, "")]),
    ("no D4: ya estamos ahí", [("D4", False, "ya estamos ahí")]),
    ("sí D3, no D4", [("D3", True, ""), ("D4", False, "")]),
    ("sí D3 y D5 y no D4", [("D3", True, ""), ("D5", True, ""), ("D4", False, "")]),
    ("sí D7 pero sin pagar", []), ("sí D7 no", []), ("sí D7 no D7", []), ("sí D3, no D4 porque D5", []),
    ("d3, mis datos no se dan nunca. D5 nunca pagamos", []), ("D7", []), ("D7?", None),
    ("sí", None), ("no me gusta D7", None), ("qué es D7", None), ("sí, D-7 grados", None), ("", None),
])
def test_only_a_clear_answer_counts(text, expected):
    assert decisiones.parse(text) == expected


def test_a_yes_approves_and_moves_the_card(home, reviewer):
    row = ask_one(reviewer)
    assert "aprobada" in say(f"sí {row['id']}")["reply"]
    assert [p["id"] for p in call(action="lista")["aprobadas"]] == [row["id"]]
    assert card(row["tarjeta"]).status == "ready"


def test_a_no_discards_with_its_reason(home, reviewer):
    row = ask_one(reviewer)
    say(f"no {row['id']} es caro")
    assert call(action="lista")["descartadas"] == [{"titulo": FREE["titulo"], "motivo": "es caro"}]


def test_a_condition_changes_nothing_and_says_so(home, reviewer):
    row = ask_one(reviewer)
    assert "No he apuntado nada" in say(f"sí {row['id']} pero más barato")["reply"]
    assert call(action="lista")["aprobadas"] == []


@pytest.mark.parametrize("user, platform", [("99", "telegram"), ("", "telegram"), (OWNER, "webhook")])
def test_only_the_owner_in_telegram_is_heard(home, reviewer, user, platform):
    row = ask_one(reviewer)
    assert say(f"sí {row['id']}", user=user, platform=platform) is None
    assert call(action="lista")["aprobadas"] == []


def test_an_answer_after_the_deadline_approves_nothing(home, reviewer):
    row = ask_one(reviewer)
    decisiones.daily(now=time.time() + 8 * propuestas.DAY)
    assert "ya estaba caducada" in say(f"sí {row['id']}")["reply"]


def test_the_last_yes_queues_one_run_a_day(home, reviewer, monkeypatch):
    runs = []
    monkeypatch.setattr(decisiones, "_run_now", lambda: runs.append(1) or True)
    for n in range(3):
        send(compromete=True, titulo=f"Propuesta {n}", url="")
    decisiones.daily()
    say("sí D1")
    assert runs == []  # two questions are still open
    say("sí D2, no D3")
    assert runs == [1]
    send(compromete=True, titulo="Otra", url="")
    say("sí D4")
    assert runs == [1]


def test_a_no_in_the_end_does_not_lose_the_run_of_the_yes_before(home, reviewer, monkeypatch):
    runs = []
    monkeypatch.setattr(decisiones, "_run_now", lambda: runs.append(1) or True)
    for n in range(2):
        send(compromete=True, titulo=f"Propuesta {n}", url="")
    decisiones.daily()
    say("sí D1")
    assert "no existe" in say("no D9")["reply"] and runs == []
    assert "se pone ahora" in say("no D2")["reply"] and runs == [1]


def test_an_answer_counts_before_the_question(home, reviewer):
    reviewer["next"] = None
    assert send()["estado"] == "sin_revisar"
    assert "D1: aprobada" in say("sí D1")["reply"]
    assert "D1: descartada" in say("no D1")["reply"]  # his no also stops what is approved and not done
    assert "ya estaba descartada" in say("sí D1")["reply"]


def test_a_yes_to_a_text_he_has_not_seen_shows_it_first(home, reviewer):
    send(contacta_personas=True, que="Publicar una respuesta", texto="Hola a todos.")
    assert "«Hola a todos.»" in say("sí D1")["reply"]
    assert call(action="lista")["aprobadas"] == []
    assert "D1: aprobada" in say("sí D1")["reply"]


# --- the daily message -----------------------------------------------------

def test_three_questions_a_day_and_the_rest_wait(home, reviewer):
    for n in range(5):
        send(compromete=True, titulo=f"Propuesta {n}", url="")
    now = time.time()
    first = decisiones.daily(now=now)
    assert [f"D{n} ·" in first for n in range(1, 6)] == [True, True, True, False, False]
    assert decisiones.daily(now=now) == ""
    assert "D4 ·" in decisiones.daily(now=now + propuestas.DAY)


def test_silence_reminds_once_and_then_discards(home, reviewer):
    row = ask_one(reviewer)
    start = time.time()
    assert "Siguen sin respuesta" in decisiones.daily(now=start + 5 * propuestas.DAY + 60)
    assert decisiones.daily(now=start + 6 * propuestas.DAY) == ""
    assert "Descartadas" in decisiones.daily(now=start + 7 * propuestas.DAY + 60)
    assert card(row["tarjeta"]).status == "archived"
    assert call(action="lista")["aprobadas"] == []


def test_old_captcha_cards_are_archived_and_other_blocks_are_not(home):
    with connect_closing(board=tablero.BOARD) as conn:
        captcha, phone = (kb.create_task(conn, title=t, assignee="explorador", board=tablero.BOARD) for t in "ab")
        kb.block_task(conn, captcha, reason="captcha: Turnstile", kind="needs_input")
        kb.block_task(conn, phone, reason="móvil sin conexión", kind="needs_input")
        titled = kb.create_task(conn, title="Foro (captcha)", assignee="explorador", board=tablero.BOARD)
        kb.block_task(conn, titled, reason="no puedo seguir", kind="needs_input")
    decisiones.daily(now=time.time() + 13 * propuestas.DAY)
    assert card(captcha).status == "blocked"
    decisiones.daily(now=time.time() + 15 * propuestas.DAY)
    assert [card(c).status for c in (captcha, titled, phone)] == ["archived", "archived", "blocked"]


def test_the_question_shows_the_text_it_would_publish(home, reviewer):
    send(contacta_personas=True, que="Publicar una respuesta", texto="Hola a todos.", fuentes=["https://f.example/a"])
    assert "«Hola a todos.»\nFuente: https://f.example/a" in decisiones.daily()


def test_an_old_question_shows_the_text_kept_in_the_card(home, reviewer):
    with connect_closing(board=tablero.BOARD) as conn:
        ref = kb.create_task(conn, title="Foro", body="Hola, soy " + "x" * 4000, assignee="explorador",
                             board=tablero.BOARD)
    send(contacta_personas=True, que="Usar lo escrito en la tarjeta", tarjeta=ref)
    text = decisiones.daily()
    assert "Hola, soy" in text and f"sigue en la tarjeta {ref}" in text and len(text) < 3500


def test_a_reason_that_was_a_false_alarm_is_corrected_before_asking(home, reviewer):
    free, still = send(datos_de_brais=True), send(datos_de_brais=True, titulo="Otra", url="", contacta_personas=True)
    data = json.loads(propuestas.ledger_path().read_text())
    for row in data["propuestas"]:
        row["datos_de_brais"] = False
    propuestas.ledger_path().write_text(json.dumps(data))
    text = decisiones.daily()
    assert f"{still['id']} ·" in text and f"{free['id']} ·" not in text and "datos personales" not in text
    assert free["id"] in [p["id"] for p in call(action="lista")["aprobadas"]]  # by the reviewer, not by the rule


def test_a_full_board_never_hides_the_pending_work(home, reviewer, monkeypatch):
    with connect_closing(board=tablero.BOARD) as conn:
        for n in range(70):
            kb.complete_task(conn, kb.create_task(conn, title=f"Hecha {n}", assignee="explorador",
                                                  board=tablero.BOARD), summary="ok", force=True)
        ref = kb.create_task(conn, title="Completar la ficha", body="https://d.example", assignee="explorador",
                             board=tablero.BOARD)
    assert call(action="lista")["listas"] == [
        {"tarjeta": ref, "titulo": "Completar la ficha", "texto": "https://d.example"}]
    monkeypatch.setattr(kb, "list_tasks", lambda *a, **k: 1 / 0)
    assert "no se ha podido leer" in call(action="lista")["listas"]


# --- trends, hook, clean-up ------------------------------------------------

def test_a_trend_is_stored_once_for_the_scriptwriter(home):
    trend = {"action": "tendencia", "titulo": "Gancho", "que": "Empieza por el resultado", "url": "https://v.example/1"}
    assert call(**trend)["guardada"] and call(**trend)["repetida"]
    assert propuestas.recent_trends() == [{k: trend[k] for k in ("titulo", "que", "url")}]
    propuestas.add_trend("Vieja", "x", "", at=int(time.time()) - 30 * propuestas.DAY)
    assert len(propuestas.recent_trends()) == 1


def test_a_long_trend_is_cut_and_a_long_proposal_says_by_how_much(home, reviewer):
    assert call(action="tendencia", titulo="palabra " * 30, que="frase " * 300, url="https://v.example/2")["guardada"]
    [trend] = propuestas.recent_trends()
    assert len(trend["titulo"]) <= 120 and len(trend["que"]) <= 600 and trend["que"].endswith("frase…")
    assert "700 characters and 600" in send(que="x" * 700)["error"]


def test_the_boards_own_review_is_refused_only_on_this_board(home):
    assert "explorador_propuesta" in json.loads(review_step("kanban_request_review", "explorador"))["error"]
    assert review_step("kanban_request_review", "default") == "ran"
    assert review_step("kanban_complete", "explorador") == "ran"


@pytest.mark.parametrize("tool, args, board", [
    ("kanban_create", {"assignee": "explorador"}, "explorador"),
    ("kanban_create", {"assignee": "explorador", "board": None}, "explorador"),
    ("kanban_create", {"assignee": "explorador", "board": "default"}, "default"),
    ("kanban_create", {"assignee": "team"}, None),
    ("kanban_list", {"assignee": "explorador"}, None),
])
def test_its_card_without_a_board_goes_to_its_own(home, tool, args, board):
    given = dict(args)
    assert decisiones.own_board_middleware(tool, args, lambda new=None: new or args).get("board") == board
    assert args == given


def test_cleaning_archives_and_can_be_undone(home, reviewer, capsys, tmp_path):
    with connect_closing(board=tablero.BOARD) as conn:
        trend, case = (kb.create_task(conn, title=t, body="Mira https://v.example/9.", assignee="explorador",
                                      board=tablero.BOARD) for t in ("Tendencia", "Caso"))
        kb.request_review(conn, case, summary="s", force=True)
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps({"tendencias": [trend], "archivar": {"explorador": [case, "t_nope"]},
                                "proponer": [FREE]}))
    assert cli.main(["limpiar", str(plan)]) == 0
    assert "MISSING" in capsys.readouterr().out and card(case).status == "review"
    assert cli.main(["limpiar", str(plan), "--apply"]) == 0
    assert (card(trend).status, card(case).status) == ("archived", "archived")
    assert propuestas.recent_trends()[0]["url"] == "https://v.example/9"
    assert len(call(action="lista")["aprobadas"]) == 1
    # A second run in the same second must not write over the only way back.
    assert cli.main(["limpiar", str(plan), "--apply"]) == 0
    [copy] = propuestas.ledger_path().parent.glob("limpieza-*.json")
    assert cli.main(["deshacer", str(copy)]) == 0
    assert (card(trend).status, card(case).status) == ("ready", "review")


# --- the reviewer ----------------------------------------------------------

class _Client:
    def __init__(self, content, status=200):
        self.content, self.status_code, self.text = content, status, "x"

    def post(self, url, headers, json):
        self.body = json
        return self

    def json(self):
        return {"choices": [{"message": {"content": self.content}}]}


@pytest.mark.parametrize("content, status, expected", [
    ('{"decision": "aprobar", "motivo": "bien"}', 200, ("aprobar", "bien")),
    ('{"decision": "yes"}', 200, None), ("no sé", 200, None), ('{"decision": "aprobar"}', 402, None)])
def test_the_reviewer_fails_closed(home, monkeypatch, content, status, expected):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test")
    client = _Client(content, status)
    assert revisor.review(FREE, "Nada de foros raros", client=client) == expected
    assert client.body["provider"] == {"data_collection": "deny"}
    assert "Nada de foros raros" in client.body["messages"][0]["content"]


def test_without_a_key_there_is_no_verdict(home, monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    assert revisor.review(FREE, "") is None


# --- through the real gateway pipeline -------------------------------------

@pytest.mark.asyncio
async def test_the_gateway_answers_without_a_model_turn(home, reviewer):
    from gateway.config import Platform
    from gateway.platforms.event import MessageEvent
    from gateway.session import SessionSource
    from tests.gateway.test_post_gateway_admission import _register, _runner

    _register(decisiones.on_message)
    row = ask_one(reviewer)
    runner = _runner()

    def event(text, user):
        return MessageEvent(text=text, message_id=text, source=SessionSource(
            platform=Platform.TELEGRAM, user_id=user, chat_id="-100", user_name="x", chat_type="group"))

    assert await runner._handle_message(event(f"sí {row['id']}", "99")) == "agent-ok"
    assert call(action="lista")["aprobadas"] == []
    assert "aprobada" in await runner._handle_message(event(f"sí {row['id']}", OWNER))
    assert await runner._handle_message(event("buenos días", OWNER)) == "agent-ok"
    assert [p["id"] for p in call(action="lista")["aprobadas"]] == [row["id"]]
