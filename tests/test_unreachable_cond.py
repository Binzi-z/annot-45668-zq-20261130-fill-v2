"""Required property 4: a conditional path contradicted by the fixed context is
unreachable and its heavy capability combination must not enter the answer.
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from capcheck.model import Combo, load_plan  # noqa: E402
from capcheck.analyze import analyze_minimal  # noqa: E402
from capcheck.enumerate import enumerate_minimal, crosscheck  # noqa: E402
from capcheck.machine import bfs_shortest_failure  # noqa: E402

PLAN = load_plan(ROOT / "plans" / "scenario_unreachable.json")


class UnreachableConditionalPathTest(unittest.TestCase):
    def test_gold_then_arm_is_recorded_unreachable(self) -> None:
        result = analyze_minimal(PLAN)
        gold = [u for u in result.unreachable_arms if u.arm == "then"]
        self.assertEqual(len(gold), 1)
        self.assertIn("seq[1]", gold[0].cond_nid)
        self.assertEqual(gold[0].predicate, {"eq": ["tier", "gold"]})

    def test_minimal_combo_excludes_gold_capabilities(self) -> None:
        result = analyze_minimal(PLAN)
        expected = Combo.create(scopes=[("maint", "silver"), ("close", "silver")])
        self.assertEqual(result.minimal_path_combos, [expected])
        self.assertEqual(result.universal_combo, expected)
        self.assertTrue(result.universal_verified)
        for combo in result.path_combos:
            self.assertNotIn(("audit", "gold"), combo.scopes)
            self.assertNotIn("R_GOLD", combo.roles)
            self.assertEqual(combo.once_count("gold-token"), 0)

    def test_brute_force_enumeration_prunes_the_same_arm(self) -> None:
        enum = enumerate_minimal(PLAN)
        # Gold atoms ARE part of the enumerated universe...
        self.assertIn(["audit", "gold"], enum.scope_atoms)
        self.assertIn("R_GOLD", enum.role_atoms)
        self.assertIn("gold-token", enum.once_resources)
        # ...but no minimal sufficient combo includes them.
        expected = Combo.create(scopes=[("maint", "silver"), ("close", "silver")])
        self.assertEqual(enum.minimal_any, [expected])
        self.assertEqual(enum.minimal_all, [expected])
        _result, _cross, mismatches = crosscheck(PLAN)
        self.assertEqual(mismatches, [])

    def test_empty_combo_shortest_path_hits_reachable_first_action(self) -> None:
        trace = bfs_shortest_failure(PLAN, Combo.empty(), ctx={"tier": "silver"})
        self.assertEqual(trace.status, "failed")
        self.assertEqual(trace.reason, "missing-scope")
        self.assertEqual(len(trace.decision_keys), 1)
        self.assertEqual(trace.events[0]["aid"], "U_OK")


if __name__ == "__main__":
    unittest.main()
