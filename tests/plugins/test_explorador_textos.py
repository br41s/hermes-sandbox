"""Nothing the Explorador writes for others leaves without being checked against its sources."""
from __future__ import annotations

import json

import pytest

from plugins.explorador import propuestas, revisor, textos

SOURCE = "https://news.example/caso"
CLAIM = "Una distribuidora recuperó 15 horas a la semana leyendo los pedidos con IA, según contó ella misma."
RANKIA = ("Coincido con lo que dices. En los proyectos que llevamos lo que antes se paga solo son tres cosas: "
          "pedidos por WhatsApp, facturas y presupuestos.")


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_KANBAN_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_CRON_SESSION", "1")
    propuestas.ledger_path().parent.mkdir(parents=True)
    propuestas.ledger_path().write_text('{"propuestas": []}')
    return tmp_path


@pytest.fixture
def web(home, monkeypatch):
    state = {"pages": {textos.SITE: "BigLobster alquila agentes de IA a pymes.",
                       SOURCE: "La distribuidora dice que ahorra 15 horas cada semana."},
             "answer": {"correcto": True, "problemas": []}, "asked": []}

    def page(url):
        if url not in state["pages"]:
            raise ValueError("404")
        return state["pages"][url]

    def ask(system, facts, **_):
        state["asked"].append((system, facts))
        return state["answer"]

    monkeypatch.setattr(textos, "_page", page)
    monkeypatch.setattr(revisor, "ask", ask)
    return state


def call(**args):
    return json.loads(propuestas.handle(args))


def phone(code, tool="phone_exec"):
    return textos.unchecked_text_middleware(tool_name=tool, args={"code": code}, next_call=lambda: "ran")


@pytest.mark.parametrize("text", [
    RANKIA, "Nuestros clientes ahorran mucho", "Hemos ayudado a varias pymes", "Un cliente nuestro lo hizo",
    "En nuestra experiencia funciona", "We've helped several shops", "Our clients save time",
    "The companies we have automated", "Mis clientes lo piden"])
def test_claims_about_our_own_clients_are_refused_without_a_model(web, text):
    assert textos.check(text, [], "") and web["asked"] == []


@pytest.mark.parametrize("text", ["Alquilamos agentes de IA a pymes.", "Primero ordena el proceso y luego automatiza.",
                                  "Sus clientes notan la diferencia.", "We rent AI agents to small companies."])
def test_ordinary_sentences_pass(web, text):
    assert textos.check(text, [], "") == []


def test_a_figure_must_be_on_a_page_given_as_source(web):
    assert "15" in textos.check(CLAIM, [], "")[0]
    assert textos.check(CLAIM, [SOURCE], "") == []
    assert "91" in textos.check(CLAIM + " El 91% ya no se teclea.", [SOURCE], "")[0]
    assert "no se puede leer" in textos.check(CLAIM, ["https://gone.example/"], "")[0]


@pytest.mark.parametrize("answer", [None, {}, {"correcto": "true"}, {"correcto": False, "problemas": []},
                                    {"correcto": True, "problemas": ["exagera"]}])
def test_only_a_clear_yes_from_the_second_model_counts(web, answer):
    web["answer"] = answer
    assert textos.check(CLAIM, [SOURCE], "Nada de foros raros")


def test_the_second_model_sees_the_rules_and_the_passage_of_a_long_page(web):
    web["pages"][SOURCE] = "x " * 9000 + "ahorra 15 horas cada semana"
    textos.check(CLAIM, [SOURCE], "Nada de foros raros")
    system, facts = web["asked"][0]
    assert "Nada de foros raros" in system and "ahorra 15 horas" in facts["fuentes"][SOURCE]


def test_the_phone_writes_only_a_checked_text_word_for_word(web):
    write = f"tap_text('Responder')\ntype_text({CLAIM!r})"
    assert "explorador_propuesta" in json.loads(phone(write))["error"]
    assert call(action="texto", texto=CLAIM, fuentes=[SOURCE])["aprobado"] is True
    assert phone(write) == "ran"
    assert "error" in json.loads(phone(write.replace("15 horas", "50 horas")))


def test_a_rejected_text_stays_out(web):
    answer = call(action="texto", texto=RANKIA)
    assert answer["aprobado"] is False and answer["problemas"]
    assert "error" in json.loads(phone(f"type_text({RANKIA!r})"))


@pytest.mark.parametrize("code", [
    "print('he pulsado el botón de enviar y ahora leo la pantalla otra vez')",
    "if 'este texto tan largo es lo que se ve en la pantalla' in screen():\n    tap(1, 2)",
    "open_url('https://google.com/search?q=directorio+de+agencias+de+ia+para+pymes+en+todo+el+mundo')",
    "tap_text('Continue with Google')\ntype_text('BigLobster')", "esto no es python"])
def test_driving_the_phone_is_not_writing(web, code):
    assert phone(code) == "ran"


@pytest.mark.parametrize("code", [
    "for p in ['Hola a todos, somos BigLobster', 'ahorramos horas a muchas pymes', 'escribidnos cuando queráis']:\n    type_text(p)",
    "open_url('https://wa.me/?text=Hola+somos+BigLobster+y+ahorramos+horas+a+muchas+pymes+cada+semana')",
    "open_url('mailto:a@b.example?body=Hola%20somos%20BigLobster%20y%20ahorramos%20horas%20a%20muchas%20pymes')",
    "type_text(f'Hola {name}, somos BigLobster y ahorramos horas a muchas pymes')"])
def test_a_text_in_pieces_or_in_a_link_is_still_a_text(web, code):
    assert "error" in json.loads(phone(code))


def test_someone_at_the_keyboard_and_other_tools_are_not_checked(web, monkeypatch):
    assert phone(f"type_text({CLAIM!r})", tool="terminal") == "ran"
    monkeypatch.setenv("HERMES_CRON_SESSION", "")
    assert phone(f"type_text({CLAIM!r})") == "ran"


def test_a_record_that_cannot_be_read_stops_the_phone(web):
    textos.path().write_text("{")
    assert "error" in json.loads(phone(f"type_text({CLAIM!r})"))


FREE = {"action": "enviar", "titulo": "Foro", "que": "Publicar una respuesta en el foro", "coste": "gratis",
        "paga": False, "contacta_personas": True, "datos_de_brais": False, "compromete": False}


PROMISE = "Pick only the agents you need. Undo any change in one click."


@pytest.mark.parametrize("rows, passes", [
    (None, False), ([], False),
    ([{"palabra": "any", "tipo": "hecho", "cita": "undo any change our agents make"}], False),  # not on the page
    ([{"palabra": "any", "tipo": "hecho", "cita": "undo"}, {"palabra": "one click", "tipo": "consejo"}], False),
    ([{"palabra": "any", "tipo": "hecho", "cita": "Undo any blog edit, in one click"},
      {"palabra": "one click", "tipo": "hecho", "cita": "undo any blog edit in one click"}], True),
    ([{"palabra": "any", "tipo": "consejo"}, {"palabra": "one click", "tipo": "consejo"}], True)])
def test_a_promise_of_everything_needs_the_passage_that_makes_it(web, rows, passes):
    web["pages"][textos.SITE] = "BigLobster rents AI agents. Undo any blog edit in one click."
    web["answer"] = {"correcto": True, "problemas": [], "absolutas": rows}
    assert (textos.check(PROMISE, [], "") == []) is passes
    assert web["asked"][0][1]["absolutas"] == ["any", "one click"]


def test_a_text_approved_by_an_older_check_has_to_pass_again(web):
    assert call(action="texto", texto=CLAIM, fuentes=[SOURCE])["aprobado"] is True
    data = json.loads(textos.path().read_text())
    del data["textos"][0]["control"]
    textos.path().write_text(json.dumps(data))
    assert "error" in json.loads(phone(f"type_text({CLAIM!r})"))


def test_a_proposal_that_publishes_carries_its_text_and_waits_with_it(web):
    assert "texto" in call(**FREE)["error"]
    assert call(**FREE, texto=RANKIA)["estado"] == "rechazado"
    row = call(**FREE, texto=CLAIM, fuentes=[SOURCE])
    assert row["estado"] == "espera"
    assert call(action="texto", texto=CLAIM, fuentes=[SOURCE])["aprobado"] is False  # not a way around the owner
    write = f"type_text({CLAIM!r})"
    assert "error" in json.loads(phone(write))
    with propuestas.ledger() as data:
        propuestas.move(propuestas.find(data, row["id"]), "aprobada", "brais")
    assert phone(write) == "ran"
