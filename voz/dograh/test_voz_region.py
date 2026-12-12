"""Unit tests for voz_region. Run with plain python3."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from voz_region import ENGLISH_GREETING, caller_speaks_spanish, region_greeting_vars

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


class RegionGreetingVarsTest(unittest.TestCase):
    def test_english_country_inbound_gets_english_greeting(self):
        self.assertEqual(
            region_greeting_vars({"direction": "inbound", "caller_number": "+447700900123"}),
            {"greeting_override": {"type": "text", "text": ENGLISH_GREETING}},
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
