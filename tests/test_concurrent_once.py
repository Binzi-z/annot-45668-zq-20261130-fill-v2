"""Required property 2: a one-time capability consumed by two concurrent
branches is consumed twice; one grant cannot cover both.
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from capcheck.model import Combo, load_plan  # noqa: E402
from capcheck.analyze import analyze_minimal  # noqa: E402
from capcheck.machine import bfs_shortest_failure, can_succeed, find_success_trace, run_script  # noqa: E402
from capcheck.enumerate import enumerate_minimal  # noqa: E402

PLAN = load_plan(ROOT / "plans" / "scenario_concurrent_once.json")


class ConcurrentOnceConsumptionTest(unittest.TestCase):
    def test_symbolic_minimum_is_two_tokens(self) -> None:
        result = analyze_minimal(PLAN)
        self.assertEqual(result.minimal_path_combos, [Combo.create(once={"q": 2})])
        self.assertEqual(result.universal_combo, Combo.create(once={"q": 2}))
        self.assertTrue(result.universal_verified)

    def test_declared_one_token_yields_shortest_double_consume_path(self) -> None:
        weak = Combo.create(once={"q": 1})
        trace = bfs_shortest_failure(PLAN, weak)
        self.assertEqual(trace.status, "failed")
        self.assertEqual(trace.reason, "once-exhausted")
        # Two actions: the first consumer succeeds, the second is rejected.
        self.assertEqual(len(trace.decision_keys), 2)
        ok_events = [e for e in trace.events if e.get("kind") == "action"]
        self.assertTrue(ok_events[0]["ok"])
        self.assertFalse(ok_events[1]["ok"])
        self.assertEqual(ok_events[1]["reason"], "once-exhausted")
        # The recorded path is independently replayable.
        replay = run_script(PLAN, weak, trace.decision_keys)
        self.assertEqual(replay.status, "failed")
        self.assertEqual(replay.reason, "once-exhausted")

    def test_two_tokens_complete(self) -> None:
        self.assertTrue(can_succeed(PLAN, Combo.create(once={"q": 2})))
        trace = find_success_trace(PLAN, Combo.create(once={"q": 2}))
        self.assertEqual(trace.status, "completed")

    def test_brute_force_grid_confirms(self) -> None:
        enum = enumerate_minimal(PLAN)
        # Only one resource, ceiling 2 -> counts 0,1,2 = 3 combos.
        self.assertEqual(enum.combos_tested, 3)
        self.assertEqual(enum.minimal_any, [Combo.create(once={"q": 2})])
        self.assertEqual(enum.minimal_all, [Combo.create(once={"q": 2})])


if __name__ == "__main__":
    unittest.main()
