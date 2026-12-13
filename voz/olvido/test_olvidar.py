"""Tests sin base de datos de olvidar.py: python3 voz/olvido/test_olvidar.py"""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import olvidar


def anotaciones(nota, envoltorio=""):
    crudo = nota if isinstance(nota, str) else json.dumps(nota)
    if envoltorio:
        crudo = f"{envoltorio}json\n{crudo}\n{envoltorio}"
    return {"qa_3": {"node_results": {"1": {"raw_response": crudo}}}}


class LeerNotaTest(unittest.TestCase):
    def test_reads_the_qa_json(self):
        nota = olvidar.leer_nota(anotaciones({"summary": "x", "olvidar_datos": True}))
        self.assertTrue(olvidar.pide_olvido(nota))

    def test_reads_fenced_json_and_string_annotations(self):
        crudo = json.dumps(anotaciones({"olvidar_datos": True}, envoltorio="```"))
        self.assertTrue(olvidar.pide_olvido(olvidar.leer_nota(crudo)))

    def test_false_missing_or_broken_is_no(self):
        self.assertFalse(olvidar.pide_olvido(olvidar.leer_nota(anotaciones({"olvidar_datos": False}))))
        self.assertFalse(olvidar.pide_olvido(olvidar.leer_nota(anotaciones({"summary": "x"}))))
        self.assertFalse(olvidar.pide_olvido(olvidar.leer_nota(anotaciones("no es json"))))
        self.assertFalse(olvidar.pide_olvido(olvidar.leer_nota({})))
        self.assertFalse(olvidar.pide_olvido(None))

    def test_only_a_json_true_counts(self):
        for valor in ("true", "sí", "yes", 1):
            self.assertFalse(olvidar.pide_olvido({"olvidar_datos": valor}), valor)

    def test_a_mention_in_the_summary_is_not_a_request(self):
        nota = {"summary": "Preguntó qué es olvidar_datos", "olvidar_datos": False}
        self.assertFalse(olvidar.pide_olvido(olvidar.leer_nota(anotaciones(nota))))


class NumeroTest(unittest.TestCase):
    def test_hidden_or_test_numbers_are_not_usable(self):
        for numero in (None, "", "anonymous", "unknown", "12345"):
            self.assertFalse(olvidar.numero_utilizable(numero), numero)
        self.assertTrue(olvidar.numero_utilizable("+34 600 000 000"))


class LineaTest(unittest.TestCase):
    def test_line_from_context(self):
        self.assertEqual(olvidar.linea_de({"telephony_configuration_id": 2}), "2")
        self.assertEqual(olvidar.linea_de({"caller_number": "+34600000000"}), "")
        self.assertEqual(olvidar.linea_de(None), "")


class VaciarTest(unittest.TestCase):
    def test_context_keeps_only_non_identifying_keys(self):
        contexto = {
            "caller_number": "+34600000000",
            "called_number": "+15550000000",
            "call_id": "CA123",
            "direction": "inbound",
            "provider": "ari",
            "workflow_run_id": 7,
        }
        self.assertEqual(
            olvidar.contexto_vaciado(contexto),
            {"direction": "inbound", "provider": "ari", "workflow_run_id": 7, "caller_number": "olvidado"},
        )

    def test_name_loses_the_number_in_either_form(self):
        self.assertEqual(olvidar.nombre_vaciado("ARI Inbound +34600000000", "+34600000000"), "ARI Inbound olvidado")
        self.assertEqual(olvidar.nombre_vaciado("ARI Inbound 34600000000", "+34 600 000 000"), "ARI Inbound olvidado")
        self.assertEqual(olvidar.nombre_vaciado("ARI Inbound +34600000999", "+34 600 000 999"), "ARI Inbound olvidado")
        self.assertEqual(olvidar.nombre_vaciado("ARI Inbound +34 600-000-999", "34600000999"), "ARI Inbound olvidado")

    def test_name_untouched_without_a_usable_number(self):
        self.assertEqual(olvidar.nombre_vaciado("Prueba web", ""), "Prueba web")

    def test_objects_skip_missing_urls(self):
        fila = {"recording_url": "recordings/1.wav", "transcript_url": None}
        self.assertEqual(olvidar.objetos_de(fila), ["recordings/1.wav"])


if __name__ == "__main__":
    unittest.main()
