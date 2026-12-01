"""Tests for the seeded fixture.json adapter and the reference/boundary contrast."""

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from capcheck.model import Combo, plan_from_fixture_case  # noqa: E402
from capcheck.analyze import analyze_minimal  # noqa: E402
from capcheck.machine import bfs_shortest_failure, can_succeed, find_success_trace, run_script  # noqa: E402
from capcheck.enumerate import crosscheck  # noqa: E402


class FixtureAdapterTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.fixture = json.loads((ROOT / "fixture.json").read_text(encoding="utf-8"))

    def test_fixture_case_ids_pinned(self) -> None:
        self.assertEqual([c["id"] for c in self.fixture["cases"]], ["reference", "boundary"])

    def test_reference_concurrent_single_resource_needs_two(self) -> None:
        case = self.fixture["cases"][0]
        plan, declared = plan_from_fixture_case(case)
        self.assertEqual(declared.once_map, {"x": 1})

        result = analyze_minimal(plan)
        self.assertEqual(result.minimal_path_combos, [Combo.create(once={"x": 2})])
        self.assertTrue(result.universal_verified)

        # The declared budget {x:1} is insufficient; BFS finds the shortest
        # failure (two action attempts; the second x consumer is denied).
        trace = bfs_shortest_failure(plan, declared)
        self.assertEqual(trace.status, "failed")
        self.assertEqual(trace.reason, "once-exhausted")
        self.assertEqual(len(trace.decision_keys), 2)

        replay = run_script(plan, declared, trace.decision_keys)
        self.assertEqual(replay.status, "failed")
        self.assertEqual(replay.reason, "once-exhausted")

    def test_boundary_two_independent_resources_is_sufficient(self) -> None:
        case = self.fixture["cases"][1]
        plan, declared = plan_from_fixture_case(case)
        self.assertEqual(declared.once_map, {"x": 1, "y": 1})

        result = analyze_minimal(plan)
        self.assertEqual(result.universal_combo, Combo.create(once={"x": 1, "y": 1}))
        self.assertTrue(can_succeed(plan, declared))

        trace = find_success_trace(plan, declared)
        self.assertEqual(trace.status, "completed")
        self.assertEqual(len(trace.decision_keys), 2)

    def test_enumeration_crosscheck_matches_both_cases(self) -> None:
        for case in self.fixture["cases"]:
            plan, _declared = plan_from_fixture_case(case)
            _result, enum, mismatches = crosscheck(plan)
            self.assertEqual(mismatches, [], f"{case['id']}: {mismatches}")
            self.assertTrue(enum.matches_analyzer_any, case["id"])
            self.assertTrue(enum.matches_analyzer_all, case["id"])

    def test_scope_dimension_can_be_included(self) -> None:
        plan, _ = plan_from_fixture_case(self.fixture["cases"][0], include_scopes=True)
        specs = [s for aid in ("F00", "F01") for s in plan.actions[aid]["requires"]]
        scopes = {(s["verb"], s["obj"]) for s in specs if s["k"] == "scope"}
        self.assertIn(("open", "x"), scopes)
        self.assertIn(("use", "x"), scopes)


if __name__ == "__main__":
    unittest.main()
