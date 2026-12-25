"""Tests for the weekly voice-learning extractor.

Nothing here touches Docker or Postgres: `main()` takes the SQL runner as a
parameter and the pure functions receive synthetic Dograh rows.
"""

import hashlib
import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "voz" / "learning"))

import extraer_semana as mod

HASTA = datetime(2026, 12, 14, 0, 0, 0, tzinfo=UTC)
DESDE = datetime(2026, 12, 7, 0, 0, 0, tzinfo=UTC)


def _raw_run(**overrides):
    raw = {
        "id": 7,
        "created_at": "2026-12-10T10:00:00+00:00",
        "definition_id": 12,
        "version_number": 12,
        "logs": {
            "conversation": [
                {"role": "user", "content": "Hola, me llamo Ana y mi teléfono es 654321098"},
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{
                        "id": "call-1",
                        "function": {
                            "name": "registrar_pedido",
                            "arguments": '{"telefono": "654321098"}',
                        },
                    }],
                },
                {"role": "tool", "content": '{"ok": true}', "tool_call_id": "call-1"},
                {"role": "assistant", "content": "Perfecto, Ana."},
            ],
            "realtime_feedback_events": [
                {"type": "rtf-latency-measured", "payload": {"latency_seconds": 0.8}},
                {"type": "rtf-ttfb-metric", "payload": {"kind": "stt", "ttfb_seconds": 0.2}},
                {"type": "rtf-ttfb-metric", "payload": {"kind": "llm", "ttfb_seconds": 0.4}},
                {
                    "type": "rtf-bot-text",
                    "payload": {"text": "Hola Ana", "interrupted": True, "played_ms": 1200},
                },
                {
                    "type": "rtf-pipeline-error",
                    "payload": {
                        "processor": "tts",
                        "fatal": False,
                        "message": "fallo al llamar a 654321098",
                    },
                },
            ],
            "final_extraction": {"nombre": "Ana", "motivo": "información", "vacia": ""},
        },
        "gathered_context": {"call_disposition": "answered", "nodes_visited": ["startCall", "endCall"]},
        "initial_context": {"caller_number": "+34654321098"},
        "usage_info": {"call_duration_seconds": 42.5},
        "annotations": {
            "qa_3": {
                "node_results": [
                    {"otro": True},
                    {"raw_response": json.dumps({"nombre": "Ana"})},
                ]
            }
        },
    }
    raw.update(overrides)
    return raw


def _data(runs=None, prompt="Prompt de Ali", saludo="Hola"):
    return {
        "def": {
            "workflow_id": 2,
            "definition_id": 12,
            "version_number": 12,
            "workflow_json": {
                "nodes": [
                    {"id": 1, "type": "startCall", "data": {"prompt": prompt, "greeting": saludo}},
                    {"id": 2, "type": "endCall", "data": {"name": "endCall"}},
                ]
            },
        },
        "runs": runs or [],
    }


def _runner_returning(data):
    def runner(sql, compose_dir):
        assert "READ ONLY" in sql
        return json.dumps(data)
    return runner


class TestMask:
    def test_phone_with_commas_and_slashes_mask(self):
        for texto in ("654,321,098", "654/321/098", "654\u00a0321\u00a0098"):
            assert mod.mask_text(texto, set(), "", True)[0] == "[TEL]", texto

    def test_spaced_phone_mask(self):
        texto, counts = mod.mask_text("6 5 4 3 2 1 0 9 8", set(), "", False)
        assert texto == "[TEL]"
        assert counts["tel"] == 1

    def test_international_phone_mask(self):
        texto, counts = mod.mask_text("+34 654-321-098", set(), "", False)
        assert texto == "[TEL]"
        assert counts["tel"] == 1

    def test_caller_tail_mask(self):
        texto, counts = mod.mask_text("mi número es 654 321 098", set(), "34654321098", False)
        assert "[TEL]" in texto
        assert "098" not in texto
        assert counts["tel"] == 1

    def test_spelled_spanish_phone_mask(self):
        texto, counts = mod.mask_text("seis cinco cuatro tres dos uno", set(), "", False)
        assert texto == "[TEL]"
        assert counts["tel"] == 1

    def test_spelled_english_phone_mask(self):
        texto, counts = mod.mask_text("six five four three", set(), "", False)
        assert texto == "[TEL]"
        assert counts["tel"] == 1

    def test_price_is_not_masked(self):
        original = "veintinueve con noventa y ocho euros"
        texto, counts = mod.mask_text(original, set(), "", False)
        assert texto == original
        assert counts["tel"] == 0

    def test_short_numbers_are_not_masked(self):
        assert mod.mask_text("499 euros", set(), "", False)[0] == "499 euros"
        assert mod.mask_text("en 2026", set(), "", False)[0] == "en 2026"

    def test_spoken_email_mask(self):
        texto, counts = mod.mask_text("pepe arroba gmail punto com", set(), "", False)
        assert texto == "[EMAIL]"
        assert counts["email"] == 1

    def test_written_email_mask(self):
        texto, counts = mod.mask_text("pepe@gmail.com", set(), "", False)
        assert texto == "[EMAIL]"
        assert counts["email"] == 1

    def test_own_address_stays(self):
        original = "hola arroba biglobster punto top"
        texto, counts = mod.mask_text(original, set(), "", False)
        assert texto == original
        assert counts["email"] == 0

    def test_known_name_masked_everywhere(self):
        texto, counts = mod.mask_text("Ana llamó, dijo García", {"Ana García"}, "", False)
        assert texto == "[NOMBRE] llamó, dijo [NOMBRE]"
        assert counts["nombre"] == 2

    def test_user_introduces_full_name(self):
        texto, counts = mod.mask_text("me llamo Ana García", set(), "", True)
        assert texto == "me llamo [NOMBRE]"
        assert counts["nombre"] == 1

    def test_user_lowercase_after_soy_is_untouched(self):
        original = "soy peluquera en Vigo"
        texto, counts = mod.mask_text(original, set(), "", True)
        assert texto == original
        assert counts["nombre"] == 0

    def test_assistant_named_ali_is_untouched(self):
        original = "Soy Ali"
        texto, counts = mod.mask_text(original, set(), "", False)
        assert texto == original
        assert counts["nombre"] == 0

    def test_counts_are_returned_per_kind(self):
        texto, counts = mod.mask_text(
            "pepe@gmail.com y 654321098, soy Ana", {"Ana"}, "", True)
        assert texto == "[EMAIL] y [TEL], soy [NOMBRE]"
        assert counts["email"] == 1
        assert counts["tel"] == 1
        assert counts["nombre"] == 1


class TestCollectNames:
    def test_nested_structures(self):
        final = {
            "nombre": "Ana",
            "datos": {"nombre_cliente": "Luis", "otro": 5},
            "lista": [{"name": "Marta"}],
        }
        assert mod.collect_names(final, None) == {"Ana", "Luis", "Marta"}

    def test_qa_raw_response(self):
        raw = json.dumps({"nombre": "Pepe", "nota": {"nombre_completo": "Pepe Ruiz"}})
        assert mod.collect_names({}, raw) == {"Pepe", "Pepe Ruiz"}

    def test_malformed_json_is_ignored(self):
        assert mod.collect_names({"nombre": "Ana"}, "{esto no es json") == {"Ana"}

    def test_non_dict_and_missing_values_never_fail(self):
        assert mod.collect_names(None, None) == set()
        assert mod.collect_names({"nombre": ""}, 42) == set()


class TestBuildRun:
    def test_metadata_and_qa_note_keys(self):
        raw = _raw_run(
            logs={"final_extraction": {"version": 2, "trace_parent": {"id": "x"},
                                       "disposition": {"code": "hangup"}, "requests": []}},
            annotations={"qa_3": {"node_results": [{}, {"raw_response": '{"quiere_que_le_llamen": true, "pedido": "", "nombre": "Ana"}'}]}},
        )
        run = mod.build_run(raw, set())
        assert run["extraccion_campos"] == []
        assert run["nota_qa_campos"] == ["nombre", "quiere_que_le_llamen"]
        assert "Ana" not in json.dumps(run)

    def test_qa_note_as_object_keyed_one(self):
        raw = _raw_run(annotations={"qa_3": {"node_results": {"1": {"raw_response": '{"pedido": "2 sacos"}'}}}})
        assert mod.build_run(raw, set())["nota_qa_campos"] == ["pedido"]

    def test_full_run(self):
        run = mod.build_run(_raw_run(), {"endCall"})
        assert run["run_id"] == 7
        assert run["creado"] == "2026-12-10T10:00:00+00:00"
        assert run["definition_id"] == 12
        assert run["version_number"] == 12
        assert run["duracion_s"] == 42.5
        assert run["disposition"] == "answered"
        assert run["nodos"] == ["startCall", "endCall"]
        assert run["end_call"] is True
        assert run["extraccion_campos"] == ["motivo", "nombre"]
        assert run["herramientas"] == ["registrar_pedido"]

        assert run["turnos"][0]["rol"] == "user"
        assert "[NOMBRE]" in run["turnos"][0]["texto"]
        assert "[TEL]" in run["turnos"][0]["texto"]
        assert run["turnos"][1] == {"rol": "assistant", "texto": "[llama a registrar_pedido]"}
        assert run["turnos"][2] == {"rol": "tool", "texto": "[resultado de herramienta]"}
        assert run["turnos"][3] == {"rol": "assistant", "texto": "Perfecto, [NOMBRE]."}

        assert run["bot_textos"] == [
            {"texto": "Hola [NOMBRE]", "interrumpida": True, "ms_sonados": 1200}
        ]
        assert run["latencias_s"] == [0.8]
        assert run["ttfb"] == [{"pieza": "stt", "s": 0.2}, {"pieza": "llm", "s": 0.4}]
        assert run["errores"] == [{"procesador": "tts", "fatal": False}]
        assert run["pii"] == {"tel": 1, "nombre": 3, "email": 0}

        dumped = json.dumps(run, ensure_ascii=False)
        assert "654321098" not in dumped
        assert "Ana" not in dumped
        assert "información" not in dumped

    def test_end_call_false(self):
        raw = _raw_run(gathered_context={"call_disposition": "hangup", "nodes_visited": ["startCall"]})
        assert mod.build_run(raw, {"endCall"})["end_call"] is False

    def test_missing_fields_give_empty_values(self):
        run = mod.build_run({}, set())
        assert run["run_id"] == 0
        assert run["creado"] is None
        assert run["duracion_s"] is None
        assert run["disposition"] is None
        assert run["nodos"] == []
        assert run["end_call"] is False
        assert run["extraccion_campos"] == []
        assert run["herramientas"] == []
        assert run["turnos"] == []
        assert run["bot_textos"] == []
        assert run["latencias_s"] == []
        assert run["ttfb"] == []
        assert run["errores"] == []
        assert run["pii"] == {"tel": 0, "nombre": 0, "email": 0}


class TestBuildSql:
    def test_rejects_non_int_workflow(self):
        for valor in ("1", True, 1.0):
            try:
                mod.build_sql(valor, DESDE, HASTA)
            except ValueError:
                continue
            raise AssertionError(f"{valor!r} debía rechazarse")

    def test_rejects_naive_datetimes(self):
        naive = datetime(2026, 12, 7)
        for desde, hasta in ((naive, HASTA), (DESDE, naive)):
            try:
                mod.build_sql(1, desde, hasta)
            except ValueError:
                continue
            raise AssertionError("un datetime sin zona debía rechazarse")

    def test_contains_read_only_and_ari_filter(self):
        sql = mod.build_sql(1, DESDE, HASTA)
        assert "READ ONLY" in sql
        assert "mode = 'ari'" in sql
        assert "COMMIT;" in sql


    def test_default_flow_is_the_one_on_biglobsters_number(self):
        sql = mod.build_sql(None, DESDE, HASTA)
        lookup = f"(SELECT inbound_workflow_id FROM telephony_phone_numbers\n      WHERE ltrim(address, '+') = '{mod.NUMERO_BIGLOBSTER}'"
        assert sql.count(lookup) == 2  # the published prompt and the calls come from the same flow
        assert "telephony_phone_numbers" not in mod.build_sql(1, DESDE, HASTA)


class TestOutput:
    def test_the_flow_read_is_the_one_reported(self):
        assert mod.build_output(_data(), DESDE, HASTA)["workflow_id"] == 2

    def test_no_flow_on_the_number_is_an_error_not_an_empty_week(self, tmp_path):
        salida = tmp_path / "salida"
        rc = mod.main(["--salida", str(salida)], runner=_runner_returning({"def": None, "runs": []}))
        assert rc == 1 and not salida.exists()

    def test_semana_label(self):
        output = mod.build_output(_data(), DESDE, HASTA)
        assert output["semana"] == "2026-W50"

    def test_prompt_sha256(self):
        prompt = "  Prompt de Ali  \n"
        output = mod.build_output(_data(prompt=prompt, saludo="Hola, soy Ali"), DESDE, HASTA)
        publicada = output["version_publicada"]
        assert publicada["prompt"] == prompt
        assert publicada["saludo"] == "Hola, soy Ali"
        assert publicada["prompt_sha256"] == hashlib.sha256(b"Prompt de Ali").hexdigest()

    def test_main_writes_file_and_prints_one_masked_line(self, tmp_path, capsys):
        data = _data(runs=[_raw_run()])
        rc = mod.main(
            ["--salida", str(tmp_path), "--hasta", "2026-12-14T00:00:00+00:00"],
            runner=_runner_returning(data),
        )
        assert rc == 0
        destino = tmp_path / "2026-W50.json"
        assert destino.exists()
        contenido = json.loads(destino.read_text(encoding="utf-8"))
        assert contenido["semana"] == "2026-W50"
        assert len(contenido["runs"]) == 1
        assert list(tmp_path.glob("*.tmp")) == []

        salida = capsys.readouterr().out.strip().splitlines()
        assert len(salida) == 1
        assert salida[0].startswith("voz-learning: 1 llamadas,")
        assert "enmascarado tel=1 nombre=3 email=0" in salida[0]
        assert "654321098" not in salida[0]
        assert "Ana" not in salida[0]

    def test_retention_prunes_old_weeks_only(self, tmp_path):
        (tmp_path / "2026-W30.json").write_text("{}", encoding="utf-8")
        (tmp_path / "2026-W49.json").write_text("{}", encoding="utf-8")
        (tmp_path / "notas.txt").write_text("no tocar", encoding="utf-8")

        rc = mod.main(
            ["--salida", str(tmp_path), "--hasta", "2026-12-14T00:00:00+00:00"],
            runner=_runner_returning(_data()),
        )
        assert rc == 0
        assert not (tmp_path / "2026-W30.json").exists()
        assert (tmp_path / "2026-W49.json").exists()
        assert (tmp_path / "notas.txt").exists()
        assert (tmp_path / "2026-W50.json").exists()

    def test_runner_failure_exits_one_without_file(self, tmp_path, capsys):
        def runner(sql, compose_dir):
            raise subprocess.CalledProcessError(1, ["psql"], stderr="ERROR: conexión rechazada\n")

        rc = mod.main(
            ["--salida", str(tmp_path), "--hasta", "2026-12-14T00:00:00+00:00"],
            runner=runner,
        )
        assert rc == 1
        assert list(tmp_path.glob("*.json")) == []
        error = capsys.readouterr().err
        assert "código 1" in error
        assert "conexión rechazada" in error
