"""Unit tests for the voz_language helpers.

pipecat and the Azure Speech SDK are not installed locally (they live in the
image), so these tests are skipped outside the Docker build.
"""

import importlib.util
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

_PIPECAT_INSTALLED = importlib.util.find_spec("pipecat") is not None

if _PIPECAT_INSTALLED:
    from voz_language import language_switch_voices, parse_language_list


@unittest.skipUnless(_PIPECAT_INSTALLED, "pipecat is not installed")
class ParseLanguageListTest(unittest.TestCase):
    def test_comma_list(self):
        self.assertEqual(parse_language_list("es-ES, en-US"), ["es-ES", "en-US"])

    def test_trims_and_drops_empty_parts(self):
        self.assertEqual(parse_language_list(" es-ES , , en-US "), ["es-ES", "en-US"])

    def test_keeps_order_and_deduplicates(self):
        self.assertEqual(
            parse_language_list("en-US,es-ES,en-US,en-GB"), ["en-US", "es-ES", "en-GB"]
        )

    def test_single_language_returns_empty(self):
        self.assertEqual(parse_language_list("es-ES"), [])

    def test_non_list_values_return_empty(self):
        self.assertEqual(parse_language_list(None), [])
        self.assertEqual(parse_language_list(""), [])


@unittest.skipUnless(_PIPECAT_INSTALLED, "pipecat is not installed")
class LanguageSwitchVoicesTest(unittest.TestCase):
    def test_chirp_voice_builds_one_voice_per_language(self):
        self.assertEqual(
            language_switch_voices(["es-ES", "en-US"], "es-ES-Chirp3-HD-Aoede"),
            {
                "es": ("es-ES", "es-ES-Chirp3-HD-Aoede"),
                "en": ("en-US", "en-US-Chirp3-HD-Aoede"),
            },
        )

    def test_non_chirp_voice_returns_none(self):
        self.assertIsNone(language_switch_voices(["es-ES", "en-US"], "es-ES-Standard-A"))

    def test_single_language_returns_none(self):
        self.assertIsNone(language_switch_voices(["es-ES"], "es-ES-Chirp3-HD-Aoede"))


if __name__ == "__main__":
    unittest.main()
