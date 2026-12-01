"""Every emitted trace must replay deterministically from its embedded plan
and decision keys, and the CLI replay command must work on a trace file.
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from capcheck.model import plan_from_fixture_case  # noqa: E402
from capcheck.machine import ReplayError, bfs_shortest_failure, run_script  # noqa: E402
from capcheck.traces import build_trace_documents, project_events, replay_trace_dict  # noqa: E402


class TraceReplayTest(unittest.TestCase):
    def test_all_built_traces_replay(self) -> None:
        docs = build_trace_documents()
        self.assertGreaterEqual(len(docs), 12)
        for doc in docs:
            outcome = replay_trace_dict(doc)
            self.assertTrue(
                outcome.ok,
                f"{doc['trace_id']}: ok={outcome.ok} mismatches={outcome.mismatches} error={outcome.error}",
            )

    def test_replay_is_deterministic(self) -> None:
        fixture = json.loads((ROOT / "fixture.json").read_text(encoding="utf-8"))
        plan, declared = plan_from_fixture_case(fixture["cases"][0])
        trace = bfs_shortest_failure(plan, declared)
        first = run_script(plan, declared, trace.decision_keys)
        second = run_script(plan, declared, trace.decision_keys)
        self.assertEqual(project_events(first.events), project_events(second.events))
        self.assertEqual(first.reason, second.reason)

    def test_unknown_decision_key_is_rejected(self) -> None:
        fixture = json.loads((ROOT / "fixture.json").read_text(encoding="utf-8"))
        plan, declared = plan_from_fixture_case(fixture["cases"][1])
        with self.assertRaises(ReplayError):
            run_script(plan, declared, ["0/act:DOES_NOT_EXIST@root#b0"])

    def test_cli_replay_subprocess_on_written_trace(self) -> None:
        docs = build_trace_documents()
        doc = next(d for d in docs if d["trace_id"] == "fixture-reference__budget-x1-double-consume")
        with tempfile.TemporaryDirectory() as td:
            trace_path = Path(td) / "trace.json"
            trace_path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
            env = dict(os.environ)
            env["PYTHONPATH"] = str(ROOT)
            env["PYTHONIOENCODING"] = "utf-8"
            proc = subprocess.run(
                [sys.executable, "-m", "capcheck.cli", "replay", str(trace_path)],
                cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=120,
            )
            self.assertEqual(proc.returncode, 0, f"stdout={proc.stdout}\nstderr={proc.stderr}")
            self.assertIn('"ok": true', proc.stdout)


if __name__ == "__main__":
    unittest.main()
