"""Required property 3: recovery scope.

A failed branch's recovery may only restore capabilities consumed inside its
own try scope.  In particular it must NEVER refund a one-time token consumed
by a successful concurrent sibling branch (the prompt's core safety rule).

The tests use the dedicated ``scenario_recovery_trap`` plan and a
``restore_policy="global"`` negative control that implements the unsafe
unconditional restoration.
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from capcheck.model import Combo, load_plan  # noqa: E402
from capcheck.analyze import analyze_minimal  # noqa: E402
from capcheck.machine import can_succeed, run_script, state_snapshot  # noqa: E402
from capcheck.traces import build_trace_documents, replay_trace_dict  # noqa: E402

PLAN = load_plan(ROOT / "plans" / "scenario_recovery_trap.json")

# Canonical scripted decisions (choice keys are stable location keys).
NOOP_DECISIONS = [
    "0/act:S1@root#b0",   # successful sibling consumes q first
    "1/act:F1@root#b1",   # failing branch's own consume is rejected (q exhausted)
    "1/act:RQ@root#b1",   # scoped recovery tries to restore q
]
OWN_REFUND_DECISIONS = [
    "0/act:S1@root#b0",   # sibling consumes one q
    "1/act:F1@root#b1",   # failing branch consumes its own q
    "1/act:F2@root#b1",   # then fails on missing scope lock:f -> triggers recover
    "1/act:RQ@root#b1",   # restores exactly the F-try's own q
    "1/act:RC@root#b1",   # recovery tail
    "0/act:S2@root#b0",   # sibling tail
]


def _action_events(script):
    return {e["aid"]: e for e in script.events if e.get("kind") == "action"}


def _pool_owners(snapshot):
    return {(p["owner"], p["resource"]): p["count"] for p in snapshot["refundable_pools"]}


class RecoveryScopeTest(unittest.TestCase):
    def test_scoped_restore_refunds_zero_when_failed_scope_consumed_nothing(self) -> None:
        combo = Combo.create(once={"q": 1})
        script = run_script(PLAN, combo, NOOP_DECISIONS, mode="resilient", restore_policy="scoped")
        actions = _action_events(script)

        self.assertTrue(actions["S1"]["ok"])
        self.assertFalse(actions["F1"]["ok"])
        self.assertEqual(actions["F1"]["reason"], "once-exhausted")
        # The recovery handler ran but its own scope pool has no q -> 0 refund.
        self.assertEqual(actions["RQ"]["detail"]["restored"], {"q": 0})

        snap = state_snapshot(script.final_state)
        # The successful sibling's consumption remains outstanding.
        self.assertEqual(snap["tokens"]["q"], 0)
        owners = _pool_owners(snap)
        self.assertEqual(owners.get(("branch:root#b0", "q")), 1)
        self.assertNotIn(("root.par[1]", "q"), owners)

    def test_global_unconditional_restore_is_the_unsafe_negative_control(self) -> None:
        combo = Combo.create(once={"q": 1})
        scoped = run_script(PLAN, combo, NOOP_DECISIONS, mode="resilient", restore_policy="scoped")
        globaled = run_script(PLAN, combo, NOOP_DECISIONS, mode="resilient", restore_policy="global")

        rq_scoped = _action_events(scoped)["RQ"]
        rq_global = _action_events(globaled)["RQ"]
        self.assertEqual(rq_scoped["detail"]["restored"], {"q": 0})
        # The unsafe policy steals the sibling's pooled consumption and refunds it.
        self.assertEqual(rq_global["detail"]["restored"], {"q": 1})
        self.assertEqual(state_snapshot(scoped.final_state)["tokens"]["q"], 0)
        self.assertEqual(state_snapshot(globaled.final_state)["tokens"]["q"], 1)

    def test_scoped_restore_refunds_only_the_failed_try_own_consumption(self) -> None:
        combo = Combo.create(once={"q": 2})  # enough for S1 and F1
        script = run_script(PLAN, combo, OWN_REFUND_DECISIONS, mode="resilient", restore_policy="scoped")
        self.assertEqual(script.status, "completed")
        actions = _action_events(script)

        self.assertTrue(actions["S1"]["ok"])
        self.assertTrue(actions["F1"]["ok"])
        self.assertFalse(actions["F2"]["ok"])
        self.assertEqual(actions["F2"]["reason"], "missing-scope")
        self.assertEqual(actions["RQ"]["detail"]["restored"], {"q": 1})

        snap = state_snapshot(script.final_state)
        # start 2 - S1(1) - F1(1) + scoped refund of F's own (1) = 1
        self.assertEqual(snap["tokens"]["q"], 1)
        owners = _pool_owners(snap)
        # Sibling S's consumed token is still tracked and was NOT refunded.
        self.assertEqual(owners.get(("branch:root#b0", "q")), 1)
        # F-try pool was fully refunded and removed.
        self.assertNotIn(("root.par[1]", "q"), owners)

    def test_nominal_minimum_is_unaffected_by_recovery(self) -> None:
        result = analyze_minimal(PLAN)
        # Two concurrent q consumers + the F2 scope requirement; recovery
        # nodes are not part of the fault-free proof path and cannot lower it.
        self.assertEqual(
            result.minimal_path_combos,
            [Combo.create(scopes=[("lock", "f")], once={"q": 2})],
        )
        self.assertFalse(can_succeed(PLAN, Combo.create(once={"q": 2})))  # missing lock:f
        self.assertTrue(
            can_succeed(PLAN, Combo.create(scopes=[("lock", "f")], once={"q": 2}))
        )

    def test_recovery_traces_in_evidence_bundle_replay(self) -> None:
        docs = build_trace_documents()
        recovery_docs = [d for d in docs if d["trace_id"].startswith("recovery-trap")]
        self.assertGreaterEqual(len(recovery_docs), 3)
        for doc in recovery_docs:
            outcome = replay_trace_dict(doc)
            self.assertTrue(outcome.ok, f"{doc['trace_id']}: {outcome.mismatches} {outcome.error}")


if __name__ == "__main__":
    unittest.main()
