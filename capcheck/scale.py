"""Scale sample: reuse one plan segment and measure analysis-space growth.

The reusable segment is a two-action checklist fragment parameterized by
``$obj``:

* ``SEG_OPEN`` needs the parameterized scope ``(segopen, $obj)`` and consumes
  one unit of the shared single-use resource ``slot``;
* ``SEG_ROLE`` needs scope ``(segrole, $obj)`` and the mutex role ``R_SEG``
  (implicit per-action lease).

Two reuse modes are measured:

* ``each`` — the segment is reused sequentially over ``k`` objects; the
  control state is linear and there is no interleaving explosion;
* ``par``  — ``k`` copies run concurrently (each wrapped in a ``bind``), so
  the interpreter explores interleavings; the reachable configuration space
  grows combinatorially.

For every ``k`` we record AST size, symbolic path count / minimal combo
demand, brute-force grid size and (for small k) enumeration time, plus the
exhaustively explored machine configuration/transition counts.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, asdict
from typing import Any

from .model import Combo, build_plan
from .machine import State, Frame, Config, reduce_stack, collect_choices, apply_action, pop_act, initial_state
from .analyze import analyze_minimal, enumerate_paths
from .enumerate import enumerate_minimal, crosscheck

SEGMENT_ACTIONS: dict[str, dict[str, Any]] = {
    "SEG_OPEN": {
        "title": "复用段：在参数对象上打开并占用单次 slot",
        "requires": [
            {"k": "scope", "verb": "segopen", "obj": "$obj"},
            {"k": "once", "res": "slot", "n": 1},
        ],
    },
    "SEG_ROLE": {
        "title": "复用段：在参数对象上以互斥角色 R_SEG 执行",
        "requires": [
            {"k": "scope", "verb": "segrole", "obj": "$obj"},
            {"k": "role", "role": "R_SEG"},
        ],
    },
}

SEGMENT_BODY: dict[str, Any] = {
    "seq": [{"do": "SEG_OPEN"}, {"do": "SEG_ROLE"}],
}


def build_scale_plan(k: int, mode: str = "par") -> dict[str, Any]:
    objects = [f"obj{i:02d}" for i in range(k)]
    actions = {aid: dict(defn) for aid, defn in SEGMENT_ACTIONS.items()}
    if mode == "each":
        root = {"each": {"var": "obj", "over": objects, "body": SEGMENT_BODY}}
    elif mode == "par":
        branches = [
            {"bind": {"obj": obj}, "node": SEGMENT_BODY} for obj in objects
        ]
        root = {"par": branches}
    else:
        raise ValueError(f"unknown scale mode {mode!r}")
    return {
        "schema": "capcheck-plan/1",
        "id": f"scale-reuse-{mode}-k{k}",
        "title": f"规模样本：复用同一段计划 {k} 次（{mode}）",
        "actions": actions,
        "root": root,
        "initial_ctx": {},
        "context_domains": {},
        "mutex_groups": [["R_SEG", "R_OTHER"]],
        "declared": {
            "scopes": [["segopen", o] for o in objects] + [["segrole", o] for o in objects],
            "roles": ["R_SEG"],
            "once": {"slot": k},
        },
    }


def count_nodes(raw: dict[str, Any]) -> int:
    count = 0

    def walk(node: Any) -> None:
        nonlocal count
        if isinstance(node, dict):
            if any(k in node for k in ("do", "seq", "par", "cond", "try", "each", "bind")):
                count += 1
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(raw.get("root"))
    return count


def exhaustive_space(plan, combo: Combo, *, max_configs: int = 1_500_000) -> dict[str, int]:
    """Exhaustively count reachable machine configs and action transitions."""
    st0 = initial_state(combo, {})
    cfg0 = Config((Frame("enter", nid=plan.root_id, scope="root", bindings=()),))
    seen: set[tuple[tuple[Frame, ...], State]] = {(cfg0.stack, st0)}
    stack: list[tuple[Config, State]] = [(cfg0, st0)]
    transitions = 0
    cap_hit = False
    while stack:
        cfg, st = stack.pop()
        rs = reduce_stack(cfg.stack, st, plan)
        if not rs:
            continue
        choices = collect_choices(rs, st, plan)
        for ch in choices:
            transitions += 1
            nst, _ev, denial = apply_action(ch, st, combo, plan)
            if denial is not None:
                # Nominal semantics: denied edges are terminal; count them but
                # do not expand (the minimal combo should not deny anyway).
                continue
            ncfg = Config(pop_act(rs, ch.path))
            key = (ncfg.stack, nst)
            if key not in seen:
                seen.add(key)
                if len(seen) > max_configs:
                    cap_hit = True
                    return {"configs": len(seen), "transitions": transitions, "cap_hit": 1}
                stack.append((ncfg, nst))
    return {"configs": len(seen), "transitions": transitions, "cap_hit": 1 if cap_hit else 0}


def measure_k(k: int, mode: str, *, run_enum: bool = True) -> dict[str, Any]:
    raw = build_scale_plan(k, mode)
    plan = build_plan(raw, source=f"scale:{mode}:k{k}")
    declared = Combo.from_dict(raw["declared"])

    t0 = time.perf_counter()
    analysis = analyze_minimal(plan, verify=True, max_configs=400_000)
    analyze_ms = (time.perf_counter() - t0) * 1000

    paths, _unreach = enumerate_paths(plan)
    space = exhaustive_space(plan, declared)

    enum_info: dict[str, Any] = {}
    if run_enum:
        t1 = time.perf_counter()
        _result, enum, enum_mismatches = crosscheck(plan, analysis=analysis, max_combos=200_000)
        enum_ms = (time.perf_counter() - t1) * 1000
        enum_info = {
            "combos_tested": enum.combos_tested,
            "grid_sizes": enum.grid_sizes,
            "truncated": enum.truncated,
            "enum_ms": round(enum_ms, 2),
            "minimal_any": [c.to_dict() for c in enum.minimal_any],
            "matches": enum.matches_analyzer_any,
            "mismatches": enum_mismatches,
        }

    return {
        "k": k,
        "mode": mode,
        "plan_nodes": count_nodes(raw),
        "action_occurrences": 2 * k,
        "distinct_scope_atoms": 2 * k,
        "symbolic_paths": len(paths),
        "minimal_combos": [c.to_dict() for c in analysis.minimal_path_combos],
        "universal_combo": analysis.universal_combo.to_dict(),
        "universal_verified": analysis.universal_verified,
        "analyze_ms": round(analyze_ms, 2),
        "machine_space": space,
        "enumeration": enum_info,
    }


def run_scale_experiment(k_max: int = 8, enum_k_max: int = 5) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    for k in range(1, k_max + 1):
        rows.append(measure_k(k, "each", run_enum=(k <= enum_k_max)))
    for k in range(1, k_max + 1):
        rows.append(measure_k(k, "par", run_enum=(k <= enum_k_max)))
    return {
        "experiment": "segment-reuse-space-growth",
        "segment": SEGMENT_BODY,
        "k_max": k_max,
        "enum_k_max": enum_k_max,
        "rows": rows,
        "interpretation": (
            "each(顺序复用) 的机器配置空间随 k 近似线性；par(并发复用) 因分支交错"
            "呈组合增长。枚举网格 = 2^(2k+1) 个 scope/role 在场组合 × (k+1) 个 "
            "slot 计数，随 k 指数膨胀，因此交叉枚举只在小 k 运行。"
        ),
    }
