import json
from pathlib import Path
import unittest


class StarterInputTest(unittest.TestCase):
    def test_published_fixture(self):
        fixture = json.loads(Path("fixture.json").read_text(encoding="utf-8"))
        cases = fixture["cases"]
        self.assertEqual([case["id"] for case in cases], ["reference", "boundary"])
        self.assertEqual(cases[0]["input"], REFERENCE_INPUT)
        self.assertEqual(cases[1]["input"], BOUNDARY_INPUT)
        self.assertNotEqual(cases[0]["input"], cases[1]["input"])
        self.assertTrue(Path("task/PROMPT.txt").read_bytes())

REFERENCE_INPUT = {'tracks': [['open', 'x'], ['use', 'x']], 'recovery': ['close'], 'budget': {'x': 1}}
BOUNDARY_INPUT = {'tracks': [['open', 'x'], ['use', 'y']], 'recovery': ['close'], 'budget': {'x': 1, 'y': 1}}
