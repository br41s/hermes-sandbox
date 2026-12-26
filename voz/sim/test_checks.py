"""Unit tests for the simulator checks. Run with plain python3."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import checks


def ali(text, raw=None, tool_calls=None):
    return {"role": "ali", "text": text, "raw": text if raw is None else raw, "tool_calls": tool_calls or []}


def caller(text):
    return {"role": "caller", "text": text}


def order_call(nombre_cliente="Marta", lineas=None):
    if lineas is None:
        lineas = [{"nombre": "Asistente de chat", "unidades": 1, "nota": ""}]
    return {"name": "registrar_pedido", "arguments": {"nombre_cliente": nombre_cliente, "lineas": lineas}}


class CutAfterFirstQuestionTest(unittest.TestCase):
    def test_cut(self):
        self.assertEqual(checks.cut_after_first_question("¿Tienes web? ¿Y blog?"), "¿Tienes web?")
        self.assertEqual(checks.cut_after_first_question("BigLobster?¿En qué…"), "BigLobster?")

    def test_unchanged_without_question(self):
        self.assertEqual(checks.cut_after_first_question("Vale, perfecto."), "Vale, perfecto.")


class OneQuestionTest(unittest.TestCase):
    def test_two_questions_warn(self):
        transcript = [ali("¿Tienes web?", raw="¿Tienes web? ¿Y blog?")]
        findings = checks.check_one_question(transcript)
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["level"], "warn")
        self.assertEqual(findings[0]["turn"], 0)

    def test_one_question_passes(self):
        self.assertEqual(checks.check_one_question([ali("¿Tienes web?")]), [])


class SpokenNotesTest(unittest.TestCase):
    def test_a_plan_or_a_tool_name_fails(self):
        for text in (
            "¿Cómo te llamas? * Current plan: Website Maintenance.",
            "Use `registrar_pedido`. Queda apuntado.",
        ):
            findings = checks.check_spoken_notes([ali(text)])
            self.assertEqual([f["level"] for f in findings], ["fail"], text)

    def test_a_tool_call_is_not_speech(self):
        turn = ali("Queda apuntado.", tool_calls=[order_call()])
        self.assertEqual(checks.check_spoken_notes([turn]), [])


class LengthTest(unittest.TestCase):
    def test_long_fails(self):
        findings = checks.check_length([ali(" ".join(["palabra"] * 80))])
        self.assertEqual([f["level"] for f in findings], ["fail"])

    def test_medium_warns(self):
        findings = checks.check_length([ali(" ".join(["palabra"] * 50))])
        self.assertEqual([f["level"] for f in findings], ["warn"])

    def test_short_passes(self):
        self.assertEqual(checks.check_length([ali(" ".join(["palabra"] * 20))]), [])


class SpanishNamesTest(unittest.TestCase):
    def test_english_name_fails(self):
        findings = checks.check_spanish_names([ali("Te recomiendo Chat Assistant.")], "es")
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["level"], "fail")

    def test_caller_asking_the_name_excuses(self):
        transcript = [caller("¿Cómo se llama ese agente?"), ali("Te recomiendo Chat Assistant.")]
        self.assertEqual(checks.check_spanish_names(transcript, "es"), [])

    def test_non_breaking_hyphen_reported_once(self):
        transcript = [ali("Te recomiendo SEO y GEO On\u2011Site.")]
        findings = checks.check_spanish_names(transcript, "es")
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["level"], "fail")

    def test_english_call_skips_the_check(self):
        self.assertEqual(checks.check_spanish_names([ali("I recommend Chat Assistant.")], "en"), [])

    def test_spanish_function_name_passes(self):
        self.assertEqual(checks.check_spanish_names([ali("Te recomiendo el asistente de chat.")], "es"), [])


class YaTienesTest(unittest.TestCase):
    def test_agent_after_ya_tienes_warns(self):
        findings = checks.check_ya_tienes([ali("Ya tienes Chat Assistant y SEO.")])
        self.assertEqual([f["level"] for f in findings], ["warn"])

    def test_plain_turn_passes(self):
        self.assertEqual(checks.check_ya_tienes([ali("Te recomiendo Chat Assistant.")]), [])


class NoSendInfoTest(unittest.TestCase):
    def test_offering_to_send_fails(self):
        findings = checks.check_no_send_info([ali("Te envío la información por correo.")])
        self.assertEqual([f["level"] for f in findings], ["fail"])

    def test_payment_link_passes(self):
        self.assertEqual(checks.check_no_send_info([ali("Te envío el enlace de pago por correo.")]), [])
        self.assertEqual(
            checks.check_no_send_info([ali("El equipo te contactará para confirmarlo y enviarte los datos para la transferencia.")]), []
        )
        self.assertEqual(checks.check_no_send_info([ali("Se pondrá en contacto contigo y enviarte los datos del pago.")]), [])
        self.assertTrue(checks.check_no_send_info([ali("Te envío los datos por correo.")]))


class OrderToolTest(unittest.TestCase):
    def test_confirmed_readback_passes(self):
        transcript = [
            ali("¿Está bien así?"),
            caller("Sí."),
            ali("Hecho.", tool_calls=[order_call()]),
        ]
        self.assertEqual(checks.check_order_tool(transcript), [])

    def test_without_readback_fails(self):
        transcript = [
            ali("Te lo apunto."),
            caller("Sí."),
            ali("Hecho.", tool_calls=[order_call()]),
        ]
        findings = checks.check_order_tool(transcript)
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["detail"], "order registered without a confirmed read-back")

    def test_empty_fields_fail(self):
        transcript = [
            ali("¿Está bien así?"),
            caller("Sí."),
            ali("Hecho.", tool_calls=[order_call(nombre_cliente="", lineas=[])]),
        ]
        details = {f["detail"] for f in checks.check_order_tool(transcript)}
        self.assertEqual(details, {"missing nombre_cliente", "empty lineas"})


    def test_readback_before_name_question_passes(self):
        # v16: read-back, «sí», name and number, then the tool.
        transcript = [
            ali("Entonces: el asistente de chat por doscientos noventa y nueve euros. ¿Está bien así?"),
            caller("Sí, perfecto."),
            ali("¿A nombre de quién lo apunto, y te llamamos a este número?"),
            caller("Marta, a este mismo."),
            ali("Apuntado.", tool_calls=[order_call()]),
        ]
        self.assertEqual(checks.check_order_tool(transcript), [])

    def test_readback_before_name_and_number_in_two_turns_passes(self):
        # The template asks the name and the number in two turns after the «sí».
        transcript = [
            ali("Entonces: un taladro por setenta y cuatro con treinta y cuatro sin IVA. ¿Está bien así?"),
            caller("Sí, está bien."),
            ali("¿A nombre de quién lo apunto?"),
            caller("Constructora Martínez."),
            ali("¿Te llamamos a este mismo número o a otro?"),
            caller("A este mismo."),
            ali("Apuntado.", tool_calls=[order_call()]),
        ]
        self.assertEqual(checks.check_order_tool(transcript), [])

    def test_placeholder_name_fails(self):
        transcript = [
            ali("¿Está bien así?"),
            caller("Sí."),
            ali("Hecho.", tool_calls=[order_call(nombre_cliente="por confirmar")]),
        ]
        details = [f["detail"] for f in checks.check_order_tool(transcript)]
        self.assertEqual(details, ["placeholder name «por confirmar»"])


class LanguageTest(unittest.TestCase):
    def test_english_turn_in_spanish_call_fails(self):
        transcript = [
            ali("Hola, soy Ali. ¿En qué te puedo ayudar?"),
            caller("Quería información."),
            ali("Hello, how can I help you today?"),
        ]
        findings = checks.check_language(transcript, "es")
        self.assertEqual([f["level"] for f in findings], ["fail"])

    def test_spanish_turn_passes(self):
        transcript = [
            ali("Hola, soy Ali. ¿En qué te puedo ayudar?"),
            ali("Te recomiendo Chat Assistant, que contesta los mensajes por ti."),
        ]
        self.assertEqual(checks.check_language(transcript, "es"), [])


class ExpectedToolTest(unittest.TestCase):
    def test_missing_order_fails(self):
        transcript = [ali("Hola.")]
        findings = checks.check_expected_tool(transcript, True)
        self.assertEqual([f["level"] for f in findings], ["fail"])

    def test_unexpected_order_fails(self):
        transcript = [ali("Hola.", tool_calls=[order_call()])]
        findings = checks.check_expected_tool(transcript, False)
        self.assertEqual([f["level"] for f in findings], ["fail"])

    def test_both_directions_pass(self):
        self.assertEqual(checks.check_expected_tool([ali("Hola.")], False), [])
        self.assertEqual(checks.check_expected_tool([ali("Hola.", tool_calls=[order_call()])], True), [])


class OptionalOrderTest(unittest.TestCase):
    def test_none_accepts_both_outcomes(self):
        with_order = [ali("Hecho.", tool_calls=[order_call()])]
        self.assertEqual(checks.check_expected_tool(with_order, None), [])
        self.assertEqual(checks.check_expected_tool([ali("Hola.")], None), [])


class RunAllTest(unittest.TestCase):
    GOOD = [
        ali("Hola, soy Ali, la asistente de IA de BigLobster. ¿Quieres información o hacer un pedido?"),
        caller("Quiero hacer un pedido."),
        ali(
            "Claro. Te leo el pedido: el asistente de chat y el posicionamiento, quinientos "
            "veintinueve con noventa y seis euros al año. ¿Está bien así?"
        ),
        caller("Sí, perfecto."),
        ali("Hecho.", tool_calls=[order_call()]),
    ]

    def test_clean_call_passes(self):
        scenario = {"language": "es", "expect_order": True}
        self.assertEqual(checks.run_all(self.GOOD, scenario), [])

    def test_failing_call_reports(self):
        transcript = [ali("Te envío la información y ya tienes Chat Assistant.")]
        scenario = {"language": "es", "expect_order": True}
        checks_found = {finding["check"] for finding in checks.run_all(transcript, scenario)}
        self.assertIn("no_send_info", checks_found)
        self.assertIn("ya_tienes", checks_found)
        self.assertIn("expected_tool", checks_found)


if __name__ == "__main__":
    unittest.main()
