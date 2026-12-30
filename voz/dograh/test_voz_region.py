"""Unit tests for voz_region. Run with plain python3."""

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "agents")]

from build_prompt import raiz_guiones, repo_root
from voz_region import caller_speaks_spanish, english_greeting, region_greeting_vars

# The greetings are in the private repo: this test needs it beside this one (or HERMES_PRIVATE_DIR).
AGENTS = raiz_guiones(repo_root()) / "voz" / "agents"


def flow(greeting):
    return {"nodes": [{"type": "endCall", "data": {}}, {"type": "startCall", "data": {"greeting": greeting}}]}


def published_greeting(agent):
    with open(os.path.join(AGENTS, agent, "prompt.md"), encoding="utf-8") as f:
        block = f.read().split("## Saludo\n", 1)[1].strip()
    return block.split("\n\n", 1)[0]

CASES = [
    ("+34612345678", True),
    ("0034612345678", True),
    ("+525512345678", True),
    ("+17875551234", True),
    ("+18095551234", True),
    ("+447700900123", False),
    ("+15055551234", False),
    ("+4915112345678", False),
    (None, True),
    ("", True),
    ("anonymous", True),
    ("+123", True),
]


class CallerSpeaksSpanishTest(unittest.TestCase):
    def test_cases(self):
        for caller_number, expected in CASES:
            with self.subTest(caller_number=caller_number):
                self.assertEqual(caller_speaks_spanish(caller_number), expected)


class EnglishGreetingTest(unittest.TestCase):
    def test_each_customer_is_greeted_with_its_own_name(self):
        self.assertIn("I'm Ali, Shoroban's AI assistant.", english_greeting(flow(published_greeting("shoroban"))))
        template = published_greeting("plantilla")
        for company in ("Panadería Ana", "Pérez e Hijos S.L.", "Bar 24.7"):
            with self.subTest(company=company):
                text = english_greeting(flow(template.replace("__EMPRESA__", company)))
                self.assertIn(f"I'm Ali, {company}'s AI assistant.", text)
                self.assertNotIn("BigLobster", text)

    def test_a_greeting_without_a_company_names_nobody(self):
        for workflow_json in (None, {}, {"nodes": None}, flow(None), flow("Hola, ¿en qué te ayudo?")):
            with self.subTest(workflow_json=workflow_json):
                self.assertIn("I'm Ali, an AI assistant.", english_greeting(workflow_json))


class RegionGreetingVarsTest(unittest.TestCase):
    def test_english_country_inbound_gets_english_greeting(self):
        self.assertEqual(
            region_greeting_vars(
                {"direction": "inbound", "caller_number": "+447700900123"}, flow(published_greeting("biglobster"))
            ),
            {
                "greeting_override": {
                    "type": "text",
                    "text": "Hi, I'm Ali, BigLobster's AI assistant. Your call and your number may be recorded "
                    "to give you better service. How can I help you?",
                }
            },
        )

    def test_spanish_country_inbound_keeps_default_greeting(self):
        self.assertEqual(
            region_greeting_vars({"direction": "inbound", "caller_number": "+34612345678"}),
            {},
        )

    def test_outbound_keeps_default_greeting(self):
        self.assertEqual(
            region_greeting_vars({"direction": "outbound", "caller_number": "+447700900123"}),
            {},
        )

    def test_existing_greeting_override_is_never_replaced(self):
        call_vars = {
            "direction": "inbound",
            "caller_number": "+447700900123",
            "greeting_override": {"type": "text", "text": "Hello from the campaign."},
        }
        self.assertEqual(region_greeting_vars(call_vars), {})

    def test_does_not_mutate_call_vars(self):
        call_vars = {"direction": "inbound", "caller_number": "+447700900123"}
        region_greeting_vars(call_vars)
        self.assertEqual(call_vars, {"direction": "inbound", "caller_number": "+447700900123"})


if __name__ == "__main__":
    unittest.main()
