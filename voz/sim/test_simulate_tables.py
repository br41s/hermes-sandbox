"""Unit tests for the simulated-report tables. Run with plain python3."""

import asyncio
import json
import os
import sys
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.modules.setdefault("httpx", types.ModuleType("httpx"))  # simulate imports it at module level

import simulate


def finding(level):
    return {"check": "x", "level": level, "turn": 0, "detail": ""}


def result(scenario_id, run, score, findings=(), cumple=(), expectations=2):
    return {
        "id": scenario_id,
        "run": run,
        "score": score,
        "judge": {"cumple": list(cumple)},
        "findings": list(findings),
        "expectations": ["expectativa"] * expectations,
        "error": None,
    }


class AveragesTest(unittest.TestCase):
    def test_mean_min_max_and_totals(self):
        results = [
            result("uno", 1, 6, findings=[finding("fail"), finding("warn")], cumple=[1]),
            result("uno", 2, 9, findings=[finding("fail")], cumple=[1, 2]),
            result("dos", 1, 8, cumple=[1, 2]),
        ]
        averages = simulate.averages_of(results)
        self.assertEqual([average["id"] for average in averages], ["uno", "dos"])
        first = averages[0]
        self.assertEqual(first["score"], 7.5)
        self.assertEqual((first["min"], first["max"]), (6, 9))
        self.assertEqual((first["fail"], first["warn"]), (2, 1))
        self.assertEqual((first["cumple"], first["expectations"]), (3, 4))
        self.assertEqual(averages[1]["score"], 8.0)
        self.assertIn("| uno | 7.5 (6–9) | 2 | 1 | 3/4 |", simulate.average_rows(averages))

    def test_runs_without_score_stay_empty(self):
        results = [result("uno", 1, None), result("uno", 2, None)]
        averages = simulate.averages_of(results)
        self.assertIsNone(averages[0]["score"])
        self.assertEqual((averages[0]["min"], averages[0]["max"]), (None, None))
        self.assertIn("| uno | — | 0 | 0 | 0/4 |", simulate.average_rows(averages))


class FillContextTest(unittest.TestCase):
    def test_hechos_comes_from_the_argument(self):
        self.assertEqual(
            simulate.fill_context("datos: {{initial_context.hechos}}", {}, "Grupos:\n- G1"),
            "datos: Grupos:\n- G1",
        )

    def test_scenario_hechos_overrides_the_argument(self):
        self.assertEqual(
            simulate.fill_context("{{initial_context.hechos}}", {"hechos": "del escenario"}, "del fichero"),
            "del escenario",
        )

    def test_without_hechos_the_variable_is_empty(self):
        self.assertEqual(simulate.fill_context("a{{initial_context.hechos}}b", {}), "ab")

    def test_saludo_and_memoria_behave_as_before(self):
        text = "Hola{{initial_context.saludo}}.{{initial_context.memoria}}"
        self.assertEqual(
            simulate.fill_context(text, {"saludo": " de nuevo", "memoria": " Llamó ayer"}),
            "Hola de nuevo. Llamó ayer",
        )
        self.assertEqual(simulate.fill_context(text, {}), "Hola.")


class ToolResultTest(unittest.TestCase):
    def test_consultar_web_without_scenario_answer_is_sin_resultado(self):
        self.assertEqual(
            simulate.tool_result("consultar_web", {"q": "x"}, {}), simulate.NO_WEB_RESULT
        )

    def test_consultar_web_returns_the_scenario_answer(self):
        answer = {"ok": True, "resultados": [{"fuente": "faq", "titulo": "T", "texto": "X", "url": None}]}
        self.assertEqual(
            simulate.tool_result("consultar_web", {"q": "x"}, {"consultar_web": answer}), answer
        )

    def test_buscar_producto_without_scenario_answer_is_empty(self):
        self.assertEqual(
            simulate.tool_result("buscar_producto", {"q": "x"}, {}),
            {"ok": True, "resultados": []},
        )

    def test_buscar_producto_returns_the_scenario_answer(self):
        answer = {"ok": True, "resultados": [{"nombre": "Yerba", "precio": 9.9, "disponible": True, "url": "https://x"}]}
        self.assertEqual(
            simulate.tool_result("buscar_producto", {"q": "x"}, {"buscar_producto": answer}), answer
        )

    def test_registrar_pedido_counts_the_lines(self):
        self.assertEqual(
            simulate.tool_result("registrar_pedido", {"lineas": [1, 2]}, {}),
            {"ok": True, "lineas": 2, "no_verificadas": []},
        )


class CompanyTest(unittest.TestCase):
    def test_spanish_greeting_uses_the_company(self):
        self.assertIn("de Shoroban", simulate.spanish_greeting("Shoroban"))
        self.assertIn("de BigLobster", simulate.SPANISH_GREETING)

    def test_other_speaker_re_uses_the_company(self):
        regex = simulate.other_speaker_re("Shoroban")
        self.assertTrue(regex.match("Shoroban: hola"))
        self.assertIsNone(regex.match("BigLobster: hola"))

    def test_default_other_speaker_is_unchanged(self):
        self.assertTrue(simulate.OTHER_SPEAKER.match("BigLobster: hola"))


class ToolSelectionTest(unittest.TestCase):
    def test_default_tools(self):
        self.assertEqual(
            simulate.select_tools(),
            [simulate.ORDER_TOOL, simulate.WEB_TOOL, simulate.FAREWELL_TOOL],
        )

    def test_tools_follow_the_given_order_and_end_with_farewell(self):
        self.assertEqual(
            simulate.select_tools("buscar_producto,registrar_pedido"),
            [simulate.CATALOG_TOOL, simulate.ORDER_TOOL, simulate.FAREWELL_TOOL],
        )

    def test_unknown_tool_raises(self):
        with self.assertRaises(ValueError):
            simulate.select_tools("registrar_pedido,desconocida")


class OrderedTextTest(unittest.TestCase):
    def test_call_placed_where_it_happened(self):
        turn = {"text": "Un momento. Cuesta 27,90 euros.",
                "tool_calls": [{"name": "buscar_producto", "arguments": {"q": "x"}, "at": 11}]}
        self.assertEqual(simulate.ordered_text(turn),
                         'Un momento. [buscar_producto {"q": "x"}] Cuesta 27,90 euros.')

    def test_call_before_any_words(self):
        turn = {"text": "Cuesta 27,90.", "tool_calls": [{"name": "buscar_producto", "arguments": {}, "at": 0}]}
        self.assertEqual(simulate.ordered_text(turn), "[buscar_producto] Cuesta 27,90.")

    def test_without_at_keeps_the_end(self):
        turn = {"text": "Hecho.", "tool_calls": [{"name": "registrar_pedido", "arguments": {}}]}
        self.assertEqual(simulate.ordered_text(turn), "Hecho. [registrar_pedido]")


class ScenariosTest(unittest.TestCase):
    def test_scenarios_load_with_unique_ids_and_the_required_fields(self):
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "scenarios.json")
        with open(path, encoding="utf-8") as handle:
            scenarios = json.load(handle)
        self.assertTrue(scenarios)
        ids = [scenario["id"] for scenario in scenarios]
        self.assertEqual(len(ids), len(set(ids)))
        for scenario in scenarios:
            for key in ("id", "language", "persona", "expectations"):
                self.assertIn(key, scenario, scenario.get("id"))


class GreetingTest(unittest.TestCase):
    def test_english_greeting_names_the_company(self):
        for company in ("BigLobster", "Shoroban"):
            greeting = simulate.greeting_for("Eres Ali", "en", company)
            self.assertIn(f"{company}'s AI assistant", greeting)


class VoiceBudgetTest(unittest.TestCase):
    def check(self, scenarios, **args):
        args = types.SimpleNamespace(**{"ali": "gemini", "only": ["x"], "runs": 1, **args})
        simulate.check_voice_budget(args, [{}] * scenarios)

    def test_the_real_voice_takes_a_few_named_calls(self):
        limit = simulate.MAX_VOICE_CALLS
        self.check(limit)
        self.check(22, ali="cascade", only=[])
        for scenarios, args in ((limit + 1, {}), (1, {"only": []}), (limit, {"runs": 2})):
            with self.assertRaises(SystemExit):
                self.check(scenarios, **args)

    def test_a_refusal_for_money_stops_the_run(self):
        refused = "RuntimeError: gemini: APIError: 1011 None. rate-limited ... monthly spending cap"
        self.assertTrue(simulate.out_of_budget({"error": refused}))
        self.assertFalse(simulate.out_of_budget({"error": "RuntimeError: gemini turn timeout"}))
        self.assertFalse(simulate.out_of_budget({"error": None}))


class FixedCallerTest(unittest.TestCase):
    def test_the_fixed_lines_are_said_without_a_model_and_then_it_hangs_up(self):
        async def say(content):
            return content, f"eco: {content}", [], False

        scenario = {"max_turns": 6, "caller_lines": ["uno", "dos"]}
        turns = asyncio.run(simulate._call_turns(None, scenario, "m", [], "Hola", say))
        self.assertEqual([t["text"] for t in turns if t["role"] == "caller"], ["uno", "dos"])


class PartialReportTest(unittest.TestCase):
    def test_a_run_that_dies_keeps_the_calls_it_finished(self):
        async def resolve(_org):
            llm = types.SimpleNamespace(model="m")
            return types.SimpleNamespace(effective=types.SimpleNamespace(llm=llm))

        async def close():
            return None

        async def run_one(_llm, scenario, *_rest):
            if scenario["id"] == "dos":
                raise ImportError("boom")
            return result(scenario["id"], 1, 8)

        name = "api.services.configuration.model_connections"
        stored = types.SimpleNamespace(resolve_model_configuration=resolve)
        saved = []
        args = types.SimpleNamespace(ali="cascade", caller_model=None, judge_model=None, runs=1)
        client = types.SimpleNamespace(close=close)
        with (
            mock.patch.dict(sys.modules, {name: stored}),
            mock.patch.object(simulate, "LlmClient", lambda _config: client),
            mock.patch.object(simulate, "run_one", run_one),
            self.assertRaises(ImportError),
        ):
            asyncio.run(
                simulate.simulate(
                    args,
                    [{"id": "uno"}, {"id": "dos"}],
                    "",
                    "",
                    save=lambda results, _backend: saved.append([r["id"] for r in results]),
                )
            )
        self.assertEqual(saved, [["uno"]])


if __name__ == "__main__":
    unittest.main()
