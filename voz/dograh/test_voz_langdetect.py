"""Unit tests for voz_langdetect.detect_language. Run with plain python3."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from voz_langdetect import detect_language

CASES = [
    (
        "Para tu peluquería te recomiendo Chat Assistant, que contesta los mensajes por ti.",
        "es",
    ),
    (
        "Chat Assistant, SEO y GEO On-Site y Content Gap Hunter, para que te encuentren en Google.",
        "es",
    ),
    ("With the free website offer you pay only for three agents a year.", "en"),
    ("Sure, what is your name?", "en"),
    ("¿Me dices tu nombre?", "es"),
    ("Perfect.", None),
    ("Vale.", None),
    ("Chat Assistant.", None),
    ("Thank you for calling BigLobster, have a great day.", "en"),
    ("Gracias por llamar a BigLobster, que vaya muy bien.", "es"),
]


class DetectLanguageTest(unittest.TestCase):
    def test_cases(self):
        for text, expected in CASES:
            with self.subTest(text=text):
                self.assertEqual(detect_language(text), expected)


if __name__ == "__main__":
    unittest.main()
