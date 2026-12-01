"""Self-contained shortest-insufficiency traces and deterministic replay.

A trace document embeds the plan document, the tested combination, the concrete
context, the search mode/policy, and the recorded ordered decision keys (one
per action attempt).  Replay rebuilds the plan from the embedded JSON and
follows the decisions through the same machine — it does not consult the
original search.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .model import Combo, Plan, build_plan, load_plan, plan_from_fixture_case
from .machine import (
    TraceResult,
    ReplayError,
    bfs_shortest_failure,
    find_success_trace,
    find_witness,
    run_script,
    state_snapshot,
)
from .analyze import analyze_minimal

REPO_ROOT = Path(__file__).resolve().parents[1]
PLANS_DIR = REPO_ROOT / "plans"
FIXTURE_PATH = REPO_ROOT / "fixture.json"
TRACES_DIR = REPO_ROOT / "traces"
REPORTS_DIR = REPO_ROOT / "reports"

TRACE_FORMAT = "capcheck-trace/1"


@dataclass
class ReplayOutcome:
    trace_id: str
    ok: bool
    status: str | None = None
    reason: str | None = None
    mismatches: list[str] = field(default_factory=list)
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "trace_id": self.trace_id,
            "ok": self.ok,
            "status": self.status,
            "reason": self.reason,
            "mismatches": self.mismatches,
            "error": self.error,
        }


def project_action(e: dict[str, Any]) -> dict[str, Any]:
    detail = e.get("detail") or {}
    return {
        "kind": "action",
        "aid": e.get("aid"),
        "ok": e.get("ok"),
        "reason": e.get("reason"),
        "consumed": detail.get("consumed", {}),
        "restored": detail.get("restored", {}),
        "acquired": [a.get("role") for a in detail.get("acquired", [])],
        "released": detail.get("released", []),
    }


def project_catch(e: dict[str, Any]) -> dict[str, Any]:
    return {"kind": "catch", "reason": e.get("reason"), "catch": e.get("catch")}


def project_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for e in events:
        if e.get("kind") == "catch":
            out.append(project_catch(e))
        else:
            out.append(project_action(e))
    return out


def make_trace_doc(
    *,
    trace_id: str,
    kind: str,
    summary: str,
    plan: Plan,
    combo: Combo,
    ctx: dict[str, str],
    mode: str,
    result: TraceResult,
    restore_policy: str = "scoped",
    stop_after_goal: bool = False,
) -> dict[str, Any]:
    expected: dict[str, Any] = {
        "status": result.status,
        "reason": result.reason,
        "events": project_events(result.events),
    }
    if result.final_state is not None:
        expected["final_state"] = state_snapshot(result.final_state)
    return {
        "format": TRACE_FORMAT,
        "trace_id": trace_id,
        "kind": kind,
        "summary": summary,
        "stop_after_goal": stop_after_goal,
        "plan_id": plan.plan_id,
        "plan": plan.raw,
        "combo": combo.to_dict(),
        "ctx": ctx,
        "mode": mode,
        "restore_policy": restore_policy,
        "decisions": result.decision_keys,
        "length_actions": len(result.decision_keys),
        "search_stats": result.stats,
        "expected": expected,
        "replay": "python -m capcheck.cli replay <this-file>",
    }


def replay_trace_dict(doc: dict[str, Any]) -> ReplayOutcome:
    tid = str(doc.get("trace_id", "?"))
    try:
        plan = build_plan(doc["plan"], source=f"trace:{tid}")
        combo = Combo.from_dict(doc["combo"])
        decisions = list(doc.get("decisions", []))
        ctx = doc.get("ctx") or {}
        mode = doc.get("mode", "nominal")
        policy = doc.get("restore_policy", "scoped")
        script = run_script(plan, combo, decisions, ctx=ctx, mode=mode, restore_policy=policy)
    except (KeyError, ReplayError, Exception) as exc:  # noqa: BLE001 - replay must report any failure
        return ReplayOutcome(tid, ok=False, error=f"{type(exc).__name__}: {exc}")

    expected = doc.get("expected", {})
    mismatches: list[str] = []

    if not doc.get("stop_after_goal"):
        exp_status = expected.get("status")
        # BFS status "completed" maps to script "completed"; "failed" maps too.
        if script.status != exp_status:
            mismatches.append(f"status replay={script.status} expected={exp_status}")
        if (script.reason or None) != (expected.get("reason") or None):
            mismatches.append(f"reason replay={script.reason!r} expected={expected.get('reason')!r}")

    got_events = project_events(script.events)
    exp_events = expected.get("events", [])
    if len(got_events) != len(exp_events):
        mismatches.append(f"event count replay={len(got_events)} expected={len(exp_events)}")
    for i, (g, e) in enumerate(zip(got_events, exp_events)):
        if g != e:
            mismatches.append(f"event[{i}] mismatch: replay={g} expected={e}")

    exp_state = expected.get("final_state")
    if exp_state is not None and not doc.get("stop_after_goal"):
        got_state = state_snapshot(script.final_state)
        for key in ("tokens", "held_roles", "ctx"):
            if got_state.get(key) != exp_state.get(key):
                mismatches.append(f"final_state.{key} replay={got_state.get(key)} expected={exp_state.get(key)}")

    return ReplayOutcome(
        tid,
        ok=not mismatches,
        status=script.status,
        reason=script.reason,
        mismatches=mismatches,
    )


def write_trace_files(docs: list[dict[str, Any]], traces_dir: Path = TRACES_DIR) -> list[Path]:
    traces_dir.mkdir(parents=True, exist_ok=True)
    paths: list[Path] = []
    for doc in docs:
        p = traces_dir / f"{doc['trace_id']}.json"
        p.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        paths.append(p)
    return paths


def build_trace_documents() -> list[dict[str, Any]]:
    """Build the canonical evidence trace set for the whole exercise."""
    docs: list[dict[str, Any]] = []

    # ---- seeded fixture cases -------------------------------------------
    fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    for case in fixture["cases"]:
        plan, declared = plan_from_fixture_case(case)
        if case["id"] == "reference":
            tr = bfs_shortest_failure(plan, declared, ctx={}, mode="nominal")
            docs.append(
                make_trace_doc(
                    trace_id="fixture-reference__budget-x1-double-consume",
                    kind="shortest-failure",
                    summary="reference: 两条并发 track 都消费单次资源 x，声明 budget.x=1；最短不足路径为两次消费中的第二次被拒（once-exhausted）。",
                    plan=plan, combo=declared, ctx={}, mode="nominal", result=tr,
                )
            )
        else:
            tr = find_success_trace(plan, declared, ctx={}, mode="nominal")
            docs.append(
                make_trace_doc(
                    trace_id="fixture-boundary__budget-x1-y1-success",
                    kind="success",
                    summary="boundary: open x 与 use y 是两项独立单次资源，budget {x:1,y:1} 恰好覆盖；存在成功交错。",
                    plan=plan, combo=declared, ctx={}, mode="nominal", result=tr,
                )
            )

    # ---- headline synthetic maintenance plan ----------------------------
    main = load_plan(PLANS_DIR / "maintenance_plan.json")
    ctx_full = {"mode": "full", "tier": "silver"}
    tr = find_success_trace(main, main.declared, ctx=ctx_full, mode="nominal")
    docs.append(
        make_trace_doc(
            trace_id="main-declared__full-world-success",
            kind="success",
            summary="主计划在声明的通用最小组合下、mode=full 世界存在无故障成功交错（并行分支的同资源 win 各消费一次，共需 2）。",
            plan=main, combo=main.declared, ctx=ctx_full, mode="nominal", result=tr,
        )
    )
    weak_win = Combo.create(
        scopes=main.declared.scopes,
        roles=main.declared.roles,
        once={**dict(main.declared.once), "win": 1},
    )
    tr = bfs_shortest_failure(main, weak_win, ctx=ctx_full, mode="nominal")
    docs.append(
        make_trace_doc(
            trace_id="main-win1__concurrent-double-consume",
            kind="shortest-failure",
            summary="把声明的单次资源 win 从 2 砍到 1：两个并发分支各需消费一次，BFS 最短不足路径在第二个 win 消费处 once-exhausted。",
            plan=main, combo=weak_win, ctx=ctx_full, mode="nominal", result=tr,
        )
    )
    tr = bfs_shortest_failure(main, Combo.empty(), ctx=ctx_full, mode="nominal")
    docs.append(
        make_trace_doc(
            trace_id="main-empty__missing-scope",
            kind="shortest-failure",
            summary="空组合下第一个动作 A01(open x) 即因缺少参数化范围 (open,x) 被拒；最短不足路径长度 1。",
            plan=main, combo=Combo.empty(), ctx=ctx_full, mode="nominal", result=tr,
        )
    )

    # ---- incomparable resource combinations ------------------------------
    inc = load_plan(PLANS_DIR / "scenario_incomparable.json")
    inc_result = analyze_minimal(inc)
    c_fast = next((c for c in inc_result.minimal_path_combos if c.once_count("big") > 0), None)
    if c_fast is None:
        raise RuntimeError("incomparable scenario: fast combo not found")
    tr = bfs_shortest_failure(inc, c_fast, ctx={"mode": "full"}, mode="nominal")
    docs.append(
        make_trace_doc(
            trace_id="incomparable__fast-combo-under-full-world",
            kind="shortest-failure",
            summary="fast 臂的最小组合 {once:big} 与 full 臂的最小组合 {scope/role...} 互不包含；只授予 fast 组合时，full 世界在首个 full 臂动作处不足。",
            plan=inc, combo=c_fast, ctx={"mode": "full"}, mode="nominal", result=tr,
        )
    )

    # ---- recovery scope trap ---------------------------------------------
    rt = load_plan(PLANS_DIR / "scenario_recovery_trap.json")
    q1 = Combo.create(once={"q": 1})
    tr = bfs_shortest_failure(rt, q1, ctx={}, mode="nominal")
    docs.append(
        make_trace_doc(
            trace_id="recovery-trap__nominal-shortest",
            kind="shortest-failure",
            summary="回收陷阱计划在 {q:1} 下的标称（全动作）最短不足路径：两个并发消费者竞争同一个单次令牌。",
            plan=rt, combo=q1, ctx={}, mode="nominal", result=tr,
        )
    )
    tr = find_witness(
        rt,
        q1,
        goal=lambda evs: any(
            e.get("kind") == "action"
            and (e.get("detail") or {}).get("restored", {}).get("q") == 0
            for e in evs
        ),
        mode="resilient",
        restore_policy="scoped",
    )
    docs.append(
        make_trace_doc(
            trace_id="recovery-trap__scoped-restore-noop-witness",
            kind="witness",
            summary="S 分支先消费 q，F 分支消费 q 被拒后进入回收；F 自己的作用域没有任何已消费 q，作用域回收归还 0 —— 失败分支不能恢复成功兄弟分支已消费的令牌。",
            plan=rt, combo=q1, ctx={}, mode="resilient", result=tr,
            restore_policy="scoped", stop_after_goal=True,
        )
    )
    tr = find_witness(
        rt,
        Combo.create(once={"q": 2}),
        goal=lambda evs: any(
            e.get("kind") == "action"
            and (e.get("detail") or {}).get("restored", {}).get("q") == 1
            for e in evs
        ),
        mode="resilient",
        restore_policy="scoped",
    )
    docs.append(
        make_trace_doc(
            trace_id="recovery-trap__own-scope-refund-witness",
            kind="witness",
            summary="F 分支自己先成功消费 q，随后 F2 因缺少 lock:f 范围失败；回收只归还 F 作用域内的 1 个 q，兄弟 S 的消费池不受影响。",
            plan=rt, combo=Combo.create(once={"q": 2}), ctx={}, mode="resilient", result=tr,
            restore_policy="scoped", stop_after_goal=True,
        )
    )

    # ---- unreachable conditional arm -------------------------------------
    ur = load_plan(PLANS_DIR / "scenario_unreachable.json")
    tr = bfs_shortest_failure(ur, Combo.empty(), ctx={"tier": "silver"}, mode="nominal")
    docs.append(
        make_trace_doc(
            trace_id="unreachable-cond__empty-combo-shortest",
            kind="shortest-failure",
            summary="tier 固定 silver，tier==gold 条件臂不可达（其重型组合被分析器剪除）；空组合在可达的 silver 首动作处即不足。",
            plan=ur, combo=Combo.empty(), ctx={"tier": "silver"}, mode="nominal", result=tr,
        )
    )

    # ---- mutex roles ------------------------------------------------------
    mx = load_plan(PLANS_DIR / "scenario_mutex.json")
    mx_result = analyze_minimal(mx)
    c_mx = mx_result.universal_combo
    c_no_op = Combo.create(
        scopes=c_mx.scopes,
        roles=tuple(r for r in c_mx.roles if r != "R_OP"),
        once=c_mx.once,
    )
    tr = bfs_shortest_failure(mx, c_no_op, ctx={}, mode="nominal")
    docs.append(
        make_trace_doc(
            trace_id="mutex__missing-role-shortest",
            kind="shortest-failure",
            summary="互斥角色场景：两个并行分支分别使用 R_OP 与 R_AUD（同组互斥），缺少 R_OP 凭据时最短不足路径在 R_OP 动作处 missing-role。",
            plan=mx, combo=c_no_op, ctx={}, mode="nominal", result=tr,
        )
    )

    dl = load_plan(PLANS_DIR / "scenario_mutex_deadlock.json")
    dl_result = analyze_minimal(dl)
    c_all = dl_result.universal_combo
    tr = bfs_shortest_failure(dl, c_all, ctx={}, mode="nominal")
    docs.append(
        make_trace_doc(
            trace_id="mutex-deadlock__role-conflict-path",
            kind="shortest-failure",
            summary="外层显式持有 R_OP 跨越并行片段，两个分支的角色动作必然 role-busy/role-mutex；即使授予全部能力也无解——这是计划结构缺陷，不是组合不足。",
            plan=dl, combo=c_all, ctx={}, mode="nominal", result=tr,
        )
    )

    return docs
