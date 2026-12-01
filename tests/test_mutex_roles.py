"""Mutex-role tests: schedulable parallel role use vs. structural deadlock
when a long role lease spans a parallel fragment.
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from capcheck.model import Combo, load_plan  # noqa: E402
from capcheck.analyze import analyze_minimal  # noqa: E402
from capcheck.enumerate import crosscheck  # noqa: E402
from capcheck.machine import bfs_shortest_failure, can_succeed  # noqa: E402

MUTEX = load_plan(ROOT / "plans" / "scenario_mutex.json")
DEADLOCK = load_plan(ROOT / "plans" / "scenario_mutex_deadlock.json")


class MutexRoleSchedulingTest(unittest.TestCase):
    def test_parallel_mutex_roles_serialize_with_one_credential_each(self) -> None:
        result = analyze_minimal(MUTEX)
        full = Combo.create(
            scopes=[("use", "a"), ("use", "b")],
            roles=["R_OP", "R_AUD"],
        )
        self.assertEqual(result.universal_combo, full)
        self.assertTrue(result.universal_verified)
        self.assertTrue(can_succeed(MUTEX, full))

    def test_missing_role_is_shortest_insufficiency(self) -> None:
        missing_op = Combo.create(
            scopes=[("use", "a"), ("use", "b")],
            roles=["R_AUD"],
        )
        trace = bfs_shortest_failure(MUTEX, missing_op)
        self.assertEqual(trace.status, "failed")
        self.assertEqual(trace.reason, "missing-role")
        self.assertEqual(len(trace.decision_keys), 1)

    def test_enumeration_confirms(self) -> None:
        _result, enum, mismatches = crosscheck(MUTEX)
        self.assertEqual(mismatches, [])
        self.assertTrue(enum.matches_analyzer_any)
        self.assertTrue(enum.matches_analyzer_all)
        self.assertEqual(enum.minimal_any, [
            Combo.create(scopes=[("use", "a"), ("use", "b")], roles=["R_OP", "R_AUD"])
        ])


class MutexDeadlockTest(unittest.TestCase):
    def test_long_lease_across_parallel_fragment_is_unschedulable(self) -> None:
        result = analyze_minimal(DEADLOCK)
        # Demand accumulation sees {R_OP, R_AUD}, but machine verification
        # rejects it: the outer R_OP lease is held across the par fragment.
        self.assertFalse(result.universal_verified)
        self.assertEqual(result.verified_minimal, [])
        self.assertTrue(result.blocked_candidates)
        self.assertIn(result.blocked_candidates[0]["reason"], {"role-busy", "role-mutex"})

        full = result.universal_combo
        self.assertFalse(can_succeed(DEADLOCK, full))

        trace = bfs_shortest_failure(DEADLOCK, full)
        self.assertEqual(trace.status, "failed")
        self.assertIn(trace.reason, {"role-busy", "role-mutex"})
        # D_LOCK succeeds (1 action), then the first conflicting branch action.
        self.assertEqual(len(trace.decision_keys), 2)
        self.assertEqual(trace.events[0]["aid"], "D_LOCK")
        self.assertTrue(trace.events[0]["ok"])

    def test_enumeration_finds_no_sufficient_combo(self) -> None:
        _result, enum, mismatches = crosscheck(DEADLOCK)
        self.assertEqual(mismatches, [])
        self.assertEqual(enum.minimal_any, [])
        self.assertEqual(enum.minimal_all, [])
        self.assertTrue(enum.matches_analyzer_any)
        self.assertTrue(enum.matches_analyzer_all)
        self.assertEqual(enum.combos_tested, 4)  # R_OP/R_AUD presence grid


if __name__ == "__main__":
    unittest.main()
