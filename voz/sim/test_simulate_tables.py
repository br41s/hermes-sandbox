"""Unit tests for the simulated-report tables. Run with plain python3."""

import os
import sys
import types
import unittest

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


if __name__ == "__main__":
    unittest.main()
