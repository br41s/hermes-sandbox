"""What the Explorador tells the owner is compared with what it did."""
from __future__ import annotations

import json
import threading

import pytest

from plugins.explorador import informe, propuestas, revisor

TEXT = "BigLobster rents AI agents that look after your small business website."
REPORT = "HECHO\n- Rellené la descripción de la ficha.\n- 4 casos nuevos."


@pytest.fixture
def model(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_CRON_SESSION", "1")
    propuestas.ledger_path().parent.mkdir(parents=True)
    propuestas.ledger_path().write_text('{"propuestas": []}')
    informe._runs.clear()
    state = {"answer": {"errores": []}, "asked": []}

    def ask(system, facts, **_):
        state["asked"].append(facts)
        return state["answer"]() if callable(state["answer"]) else state["answer"]

    monkeypatch.setattr(revisor, "ask", ask)
    return state


def ran(tool, result='{"success": true}', turn="t1", **args):
    informe.record(tool_name=tool, args=args, result=result, turn_id=turn, status="ok", session_id="s")


def check_text(turn="t1"):
    ran("explorador_propuesta", '{"success": true, "aprobado": true}', turn, action="texto", texto=TEXT)


def report(text=REPORT, turn="t1"):
    return informe.compare(response_text=text, turn_id=turn, session_id="s", platform="cron")


def test_a_claim_the_run_does_not_back_goes_on_top(model):
    check_text()
    ran("phone_exec", code="tap(1, 2)")
    model["answer"] = {"errores": [
        {"tipo": "no_escrito", "prueba": TEXT[:30], "frase": "Rellené la descripción de la ficha.",
         "realidad": "Solo mandó el texto a comprobar."},
        {"tipo": "no_escrito", "prueba": TEXT, "frase": "Esto no lo dice el informe", "realidad": "x"}]}
    out = report()
    assert out.startswith("OJO") and "Solo mandó" not in out and "no llegó a escribirlo" in out and out.endswith(REPORT) and "no lo dice" not in out
    assert model["asked"][0]["comprobados_y_no_escritos"] == [TEXT]


@pytest.mark.parametrize("tipo, prueba, frase, shown", [
    ("no_escrito", TEXT[:30], "Rellené la descripción", True), ("no_escrito", "otro texto", "Rellené la descripción", False),
    ("no_escrito", "", "Rellené la descripción", False),
    ("no_escrito", TEXT, "Falta la descripción", False), ("no_escrito", TEXT, "No he escrito la descripción", False),
    ("no_escrito", TEXT, "La descripción no la he escrito", False), ("no_escrito", TEXT, "descripción; faltaban las fotos", True),
    ("recuento", "", "4 casos nuevos", True), ("recuento", "", "1 caso nuevo", False),
    ("recuento", "casos", "Subí el logo", False), ("recuento", "", "varios casos", False), ("recuento", "", "Faltan 3 campos", False),
    ("fallo", "2", "Subí el logo", False), (None, None, "Subí el logo", False)])
def test_a_claim_is_only_denied_with_evidence_that_exists(model, tipo, prueba, frase, shown):
    check_text()
    ran("phone_exec", '{"success": false, "error": "blocked"}', code="shell('x')")
    ran("explorador_registro", '{"success": true, "added": "CE-01"}', action="caso_add")
    ran("explorador_registro", '{"success": false, "error": "already"}', action="caso_add")
    model["answer"] = {"errores": [{"tipo": tipo, "prueba": prueba, "frase": frase, "realidad": "No fue así."}]}
    assert (report(f"HECHO: {frase}.") is not None) is shown
    assert model["asked"][0]["recuento"] == {"altas": 0, "casos": 1, "tendencias": 0}


def test_a_quote_may_leave_words_out_but_not_change_them(model):
    said = "- Formulario: rellenados nombre, lema («AI agents»), logo (el icono) y descripción; faltaban las fotos.\n- Guardé 1 caso."
    for quote, shown in (("rellenados nombre, lema, logo y descripción", True), ("rellenados descripción y nombre", False),
                         ("rellenados nombre y 1 caso", False),
                         ("y", False), (["descripción"], False)):
        check_text(str(quote))
        model["answer"] = {"errores": [{"tipo": "no_escrito", "prueba": TEXT, "frase": quote, "realidad": "No."}]}
        assert (report(said, str(quote)) is not None) is shown


def test_the_count_is_told_by_the_code(model):
    ran("explorador_registro", '{"success": true, "added": "CE-01"}', action="caso_add")
    model["answer"] = {"errores": [{"tipo": "recuento", "frase": "4 casos nuevos", "realidad": "Guardó 9."}]}
    assert "En realidad: el recuento de casos en esa ejecución es 1." in report("Hoy: 4 casos nuevos.")


def test_a_passage_is_corrected_once(model):
    check_text()
    row = {"tipo": "no_escrito", "prueba": TEXT, "realidad": "No se escribió."}
    model["answer"] = {"errores": [{**row, "frase": "Rellené la descripción"}, {**row, "frase": "la descripción de la ficha"},
                                   {**row, "frase": "Rellené la descripción de la ficha"}]}
    assert report().count("En realidad") == 2  # the third repeats the first


def test_a_text_the_phone_wrote_is_not_listed_and_a_true_report_is_left_alone(model):
    check_text()
    ran("phone_exec", code=f"type_text({TEXT!r})")
    assert report() is None
    assert model["asked"][0]["comprobados_y_no_escritos"] == []


def test_a_cut_answer_is_asked_again(model, monkeypatch):
    answers = [None, {"errores": []}]
    monkeypatch.setattr(informe.revisor, "ask", lambda *a, **k: answers.pop(0))
    check_text()
    assert report() is None and not answers


@pytest.mark.parametrize("answer", [None, {}, {"errores": "ninguno"}, lambda: 1 / 0])
def test_without_an_answer_the_report_says_nobody_checked_it(model, answer):
    check_text()
    model["answer"] = answer
    assert report() == f"{REPORT}\n\n{informe.UNCHECKED}"


def test_a_slow_answer_does_not_hold_the_report(model, monkeypatch):
    monkeypatch.setattr(informe, "WAIT_S", 0.05)
    hung = threading.Event()
    model["answer"] = lambda: hung.wait(timeout=10)
    check_text()
    assert informe.UNCHECKED in report()
    hung.set()


def test_other_jobs_chats_and_silence_are_not_read(model, monkeypatch):
    ran("web_search", query="x")
    assert report() is None  # no explorador tool: not its run
    check_text("t2")
    assert report("[SILENT]", "t2") is None
    monkeypatch.setenv("HERMES_CRON_SESSION", "")
    check_text("t3")
    assert report(turn="t3") is None
    assert model["asked"] == []


def test_a_long_run_fits_and_keeps_its_own_calls(model):
    check_text()
    for _ in range(90):
        ran("phone_exec", "pantalla " * 500, code="tap(1, 2)\n" * 400)
    report()
    rows = model["asked"][0]["registro"]
    assert len(json.dumps(rows)) < 110_000 and TEXT in rows[0]["pide"] and len(rows) == 91
