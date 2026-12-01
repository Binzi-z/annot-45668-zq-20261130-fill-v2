"""Required property 1: different resource combinations are incomparable.

Also runs the brute-force enumeration cross-check over every small scenario
plan and checks the headline plan's structural invariants.
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from capcheck.model import Combo, load_plan  # noqa: E402
from capcheck.analyze import analyze_minimal  # noqa: E402
from capcheck.enumerate import crosscheck, enumerate_minimal  # noqa: E402

PLANS = ROOT / "plans"


class IncomparableCombinationsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.plan = load_plan(PLANS / "scenario_incomparable.json")
        cls.result = analyze_minimal(cls.plan)

    def test_two_minimal_combos_form_an_antichain(self) -> None:
        mins = self.result.minimal_path_combos
        self.assertEqual(len(mins), 2)
        c_fast = next(c for c in mins if c.once_count("big") == 2)
        c_full = next(c for c in mins if c.once_count("big") == 0)
        # Neither combination is a weaker (subset-wise) grant of the other.
        self.assertFalse(c_fast.le(c_full), "fast combo must not be <= full")
        self.assertFalse(c_full.le(c_fast), "full combo must not be <= fast")
        # Exact shapes.
        self.assertEqual(
            c_fast,
            Combo.create(
                scopes=[("snapshot", "edge1")],
                roles=["R_AUD"],
                once={"big": 2},
            ),
        )
        self.assertEqual(
            c_full,
            Combo.create(scopes=[("maint", "db1")], roles=["R_OP"]),
        )

    def test_universal_combo_is_the_lub_and_declared(self) -> None:
        expected_universal = Combo.create(
            scopes=[("snapshot", "edge1"), ("maint", "db1")],
            roles=["R_AUD", "R_OP"],
            once={"big": 2},
        )
        self.assertEqual(self.result.universal_combo, expected_universal)
        self.assertEqual(self.plan.declared, expected_universal)
        self.assertTrue(self.result.universal_verified)
        # The universal combo is strictly stronger than either antichain member.
        for c in self.result.minimal_path_combos:
            self.assertTrue(c.le(self.result.universal_combo))
            self.assertNotEqual(c, self.result.universal_combo)

    def test_brute_force_enumeration_agrees(self) -> None:
        _result, enum, mismatches = crosscheck(self.plan)
        self.assertEqual(mismatches, [])
        self.assertTrue(enum.matches_analyzer_any)
        self.assertTrue(enum.matches_analyzer_all)
        self.assertEqual(set(enum.minimal_any), set(self.result.minimal_path_combos))
        self.assertEqual(enum.minimal_all, [self.result.universal_combo])
        # Grid is tiny: 2 scope atoms * 2 role atoms * big count 0..2 = 48.
        self.assertEqual(enum.combos_tested, 48)


class AllSmallPlansEnumerationCrosscheckTest(unittest.TestCase):
    def test_every_scenario_plan_matches_brute_force(self) -> None:
        for path in sorted(PLANS.glob("scenario_*.json")):
            with self.subTest(plan=path.name):
                plan = load_plan(path)
                _result, enum, mismatches = crosscheck(plan, max_combos=300_000)
                self.assertFalse(enum.truncated, f"{path.name} enumeration truncated")
                self.assertEqual(mismatches, [], f"{path.name}: {mismatches}")
                self.assertTrue(enum.matches_analyzer_any, f"{path.name} any-world mismatch")
                self.assertTrue(enum.matches_analyzer_all, f"{path.name} all-world mismatch")


class HeadlinePlanTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.plan = load_plan(PLANS / "maintenance_plan.json")
        cls.result = analyze_minimal(cls.plan)

    def test_declared_equals_universal_minimal_and_verifies(self) -> None:
        self.assertEqual(self.result.universal_combo, self.plan.declared)
        self.assertTrue(self.result.universal_verified)
        self.assertEqual(len(self.result.minimal_path_combos), 2)
        self.assertEqual(len(self.result.verified_minimal), 2)

    def test_unreachable_gold_arm_is_pruned_from_all_combos(self) -> None:
        gold_arms = [u for u in self.result.unreachable_arms if u.arm == "then" and "seq[2]" in u.cond_nid]
        self.assertGreaterEqual(len(gold_arms), 1)
        for combo in self.result.path_combos:
            self.assertNotIn(("audit", "gold"), combo.scopes)
            self.assertNotIn("R_GOLD", combo.roles)
            self.assertEqual(combo.once_count("gold-token"), 0)

    def test_parameterized_scope_reuse_collects_both_objects(self) -> None:
        full_path = next(p for p in self.result.paths if any(d.get("arm") == "else" for d in p.decisions)
                         and p.ctx.get("mode") == "full")
        self.assertIn(("maint", "db1"), full_path.combo.scopes)
        self.assertIn(("maint", "db2"), full_path.combo.scopes)

    def test_full_enumeration_runs_and_matches(self) -> None:
        # The headline box is ~147k combos; run the oracle exhaustively and
        # compare against the symbolic analysis (not a capped sample).
        _result, enum, mismatches = crosscheck(self.plan, max_combos=300_000)
        self.assertFalse(enum.truncated)
        self.assertEqual(enum.combos_tested, 147_456)
        self.assertEqual(mismatches, [])
        self.assertTrue(enum.matches_analyzer_any)
        self.assertTrue(enum.matches_analyzer_all)


if __name__ == "__main__":
    unittest.main()
