"""Symbolic minimal-capability analysis.

The analyzer enumerates every *feasible control path* of the plan over finite
context value sets.  A conditional arm whose guard is unsatisfiable against
the current context sets is recorded as unreachable and never contributes a
combination.  Parallel fragments contribute the SUM of branch demands (every
branch runs); conditional arms contribute ALTERNATIVE path demands.

For every feasible path we derive its exact least supporting ``Combo`` (scope
and role grants unioned; single-use counts summed).  The answer set is the
inclusion-minimal antichain of those combos — distinct members are
incomparable resource combinations (different runtime paths).  The component
wise least upper bound over ALL paths is the single combination that suffices
for every conditional world (the safe declaration).

Each candidate minimal combo is additionally executed by the interpreter as
an independent schedulability check (this catches structural role-lock
deadlocks that pure demand accumulation cannot see).
"""

from __future__ import annotations

import itertools
import json
from dataclasses import dataclass, field
from typing import Any

from .model import Combo, Demand, Plan, antichain_minimal, subst
from .machine import can_succeed


@dataclass
class PathDemand:
    pid: int
    ctx: dict[str, str]
    value_sets: dict[str, tuple[str, ...]]
    combo: Combo
    decisions: list[dict[str, Any]]
    label: str


@dataclass
class UnreachableArm:
    cond_nid: str
    arm: str
    predicate: dict[str, Any]
    reason: str


@dataclass
class AnalysisResult:
    plan_id: str
    title: str
    worlds: list[dict[str, str]]
    paths: list[PathDemand]
    unreachable_arms: list[UnreachableArm]
    path_combos: list[Combo]
    minimal_path_combos: list[Combo]
    universal_combo: Combo
    verification: dict[str, dict[str, Any]] = field(default_factory=dict)
    verified_minimal: list[Combo] = field(default_factory=list)
    blocked_candidates: list[dict[str, Any]] = field(default_factory=list)
    universal_verified: bool | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "plan_id": self.plan_id,
            "title": self.title,
            "worlds": self.worlds,
            "unreachable_arms": [
                {"cond_nid": u.cond_nid, "arm": u.arm, "predicate": u.predicate, "reason": u.reason}
                for u in self.unreachable_arms
            ],
            "paths": [
                {
                    "pid": p.pid,
                    "label": p.label,
                    "ctx": p.ctx,
                    "decisions": p.decisions,
                    "combo": p.combo.to_dict(),
                }
                for p in self.paths
            ],
            "path_combos": [c.to_dict() for c in self.path_combos],
            "minimal_path_combos": [c.to_dict() for c in self.minimal_path_combos],
            "universal_combo": self.universal_combo.to_dict(),
            "verification": self.verification,
            "verified_minimal": [c.to_dict() for c in self.verified_minimal],
            "blocked_candidates": self.blocked_candidates,
            "universal_verified": self.universal_verified,
        }


@dataclass
class _Out:
    sets: dict[str, set[str]]
    acc: Demand
    decs: list[dict[str, Any]]
    writes: dict[str, str]


def _initial_sets(plan: Plan) -> dict[str, set[str]]:
    sets: dict[str, set[str]] = {k: {v} for k, v in plan.fixed_ctx.items()}
    for k, vals in plan.domains.items():
        sets.setdefault(k, set()).update(str(v) for v in vals)
    return sets


def all_worlds(plan: Plan) -> list[dict[str, str]]:
    """Concrete context assignments covered by the declared domains."""
    worlds: list[dict[str, str]] = [dict(plan.fixed_ctx)]
    for key, vals in plan.domains.items():
        expanded: list[dict[str, str]] = []
        for w in worlds:
            for v in vals:
                ww = dict(w)
                ww[key] = str(v)
                expanded.append(ww)
        worlds = expanded
    return worlds


def _arm_sets(pred: dict[str, Any], sets: dict[str, set[str]]) -> tuple[dict[str, set[str]] | None, dict[str, set[str]] | None]:
    """Return (then-sets when predicate holds, else-sets when it fails)."""
    if "eq" in pred:
        var, val = pred["eq"]
        k, v = str(var), str(val)
        cur = sets.get(k, set())
        then = {**sets, k: cur & {v}} if cur & {v} else None
        els = {**sets, k: cur - {v}} if cur - {v} else None
        return then, els
    if "ne" in pred:
        var, val = pred["ne"]
        k, v = str(var), str(val)
        cur = sets.get(k, set())
        then = {**sets, k: cur - {v}} if cur - {v} else None
        els = {**sets, k: cur & {v}} if cur & {v} else None
        return then, els
    if "in" in pred:
        var, vals = pred["in"]
        k = str(var)
        allowed = {str(x) for x in vals}
        cur = sets.get(k, set())
        then = {**sets, k: cur & allowed} if cur & allowed else None
        els = {**sets, k: cur - allowed} if cur - allowed else None
        return then, els
    raise ValueError(f"unsupported predicate {pred!r}")


def enumerate_paths(plan: Plan) -> tuple[list[PathDemand], list[UnreachableArm]]:
    unreachable: list[UnreachableArm] = []
    outcomes: list[_Out] = []

    def walk(
        nid: str,
        sets: dict[str, set[str]],
        bindings: tuple[tuple[str, str], ...],
        acc: Demand,
        decs: list[dict[str, Any]],
        writes: dict[str, str],
    ) -> list[_Out]:
        node = plan.nodes[nid]

        if "do" in node:
            action = plan.action(node["do"])
            node_bindings = tuple(bindings)
            if node.get("bind"):
                node_bindings = node_bindings + tuple((str(k), str(v)) for k, v in node["bind"].items())
            acc.add_action(action, node_bindings)
            new_writes = dict(writes)
            effects = action.get("effects", {}) or {}
            for k, v in (effects.get("set_ctx") or {}).items():
                new_writes[str(k)] = str(v)
            new_sets = {k: set(v) for k, v in sets.items()}
            for k, v in new_writes.items():
                new_sets[k] = {v}
            return [_Out(new_sets, acc, decs, new_writes)]

        if "bind" in node:
            extra = tuple((str(k), str(v)) for k, v in node["bind"].items())
            return walk(plan.children[nid][0], sets, bindings + extra, acc, decs, writes)

        if "seq" in node:
            current = [_Out(dict(sets), acc, decs, dict(writes))]
            for child in plan.children[nid]:
                nxt: list[_Out] = []
                for out in current:
                    nxt.extend(walk(child, out.sets, bindings, out.acc, out.decs, out.writes))
                current = nxt
            return current

        if "each" in node:
            spec = node["each"]
            var = str(spec["var"])
            body_nid = plan.children[nid][0]
            current = [_Out(dict(sets), acc, decs, dict(writes))]
            for raw_val in spec["over"]:
                val = str(raw_val)
                iter_bindings = bindings + ((var, val),)
                nxt: list[_Out] = []
                for out in current:
                    nxt.extend(walk(body_nid, out.sets, iter_bindings, out.acc, out.decs, out.writes))
                current = nxt
            return current

        if "try" in node:
            # Nominal proof path: the body is fully executed; the recovery
            # node is only reachable through a failure (handled by machine).
            return walk(plan.children[nid][0], sets, bindings, acc, decs, writes)

        if "cond" in node:
            cond = node["cond"]
            pred = cond["if"]
            then_sets, else_sets = _arm_sets(pred, sets)
            results: list[_Out] = []
            if then_sets is not None:
                decision = {"cond_nid": nid, "arm": "then", "predicate": pred,
                            "ctx_after": {k: sorted(v) for k, v in then_sets.items()}}
                results.extend(
                    walk(plan.children[nid][0], then_sets, bindings, acc.clone(), decs + [decision], dict(writes))
                )
            else:
                unreachable.append(UnreachableArm(nid, "then", pred, "guard unsatisfiable for all context values"))
            if else_sets is not None:
                decision = {"cond_nid": nid, "arm": "else", "predicate": pred,
                            "ctx_after": {k: sorted(v) for k, v in else_sets.items()}}
                results.extend(
                    walk(plan.children[nid][1], else_sets, bindings, acc.clone(), decs + [decision], dict(writes))
                )
            else:
                unreachable.append(UnreachableArm(nid, "else", pred, "guard complement empty for all context values"))
            return results

        if "par" in node:
            # Enumerate each branch's internal paths independently, then take
            # the Cartesian product (all branches execute; their demands sum).
            branch_lists: list[list[_Out]] = []
            for j, child in enumerate(plan.children[nid]):
                branch_acc = Demand()
                branch_decs = decs + [{"par_nid": nid, "branch_index": j}]
                branch_lists.append(
                    walk(child, dict(sets), bindings, branch_acc, branch_decs, dict(writes))
                )
            results = []
            prefix_len = len(decs)

            def combine(i: int, merged_acc: Demand, merged_sets: dict[str, set[str]],
                        merged_decs: list[dict[str, Any]], merged_writes: dict[str, str]) -> None:
                if i == len(branch_lists):
                    results.append(_Out(merged_sets, merged_acc, merged_decs, merged_writes))
                    return
                for bout in branch_lists[i]:
                    macc = merged_acc.clone()
                    macc.merge_sum(bout.acc)
                    mw = dict(merged_writes)
                    decs2 = list(merged_decs)
                    # Each branch outcome starts from the par-entry decisions;
                    # keep only this branch's suffix (marker + inner choices).
                    decs2.extend(bout.decs[prefix_len:])
                    for k, v in bout.writes.items():
                        if k in mw and mw[k] != v:
                            # Deterministic assignment conflict across parallel
                            # branches; recorded for audit.
                            decs2.append({"parallel_ctx_conflict": k, "values": [mw[k], v]})
                        mw[k] = v
                    msets = {k: set(v) for k, v in merged_sets.items()}
                    for k, v in mw.items():
                        msets[k] = {v}
                    combine(i + 1, macc, msets, decs2, mw)

            combine(0, acc.clone(), dict(sets), list(decs), dict(writes))
            return results

        raise ValueError(f"unsupported node at {nid}")

    outs = walk(plan.root_id, _initial_sets(plan), (), Demand(), [], {})
    # The same unreachable arm can be reported once per reachable path prefix
    # that reaches its cond; deduplicate the finding for the answer set.
    seen_unreach: set[tuple[str, str, str, str]] = set()
    dedup_unreach: list[UnreachableArm] = []
    for u in unreachable:
        key = (u.cond_nid, u.arm, u.reason, json.dumps(u.predicate, sort_keys=True, ensure_ascii=False))
        if key in seen_unreach:
            continue
        seen_unreach.add(key)
        dedup_unreach.append(u)
    paths: list[PathDemand] = []
    for pid, out in enumerate(outs):
        ctx_assignment = {k: sorted(v)[0] for k, v in sorted(out.sets.items())}
        label = f"path-{pid:02d}"
        tags: list[str] = []
        for d in out.decs:
            if "arm" in d:
                tags.append(f"{d.get('cond_nid', 'cond').split('.')[-1]}={d['arm']}")
            elif "branch_index" in d:
                tags.append(f"par{d['branch_index']}")
        if tags:
            label += "[" + ",".join(tags) + "]"
        paths.append(
            PathDemand(
                pid=pid,
                ctx=ctx_assignment,
                value_sets={k: tuple(sorted(v)) for k, v in out.sets.items()},
                combo=out.acc.combo(),
                decisions=out.decs,
                label=label,
            )
        )
    return paths, dedup_unreach


def analyze_minimal(
    plan: Plan,
    *,
    verify: bool = True,
    max_configs: int = 600_000,
) -> AnalysisResult:
    paths, unreachable = enumerate_paths(plan)
    path_combos = sorted({p.combo for p in paths}, key=lambda c: (c.scopes, c.roles, c.once))
    minimal = antichain_minimal(path_combos)

    universal = Combo.create()
    for c in path_combos:
        universal = universal.lub(c)

    worlds = all_worlds(plan)
    result = AnalysisResult(
        plan_id=plan.plan_id,
        title=plan.title,
        worlds=worlds,
        paths=paths,
        unreachable_arms=unreachable,
        path_combos=path_combos,
        minimal_path_combos=minimal,
        universal_combo=universal,
    )

    if not verify:
        return result

    # Verify the universal combo in every concrete context world.
    uni_checks: dict[str, bool | None] = {}
    uni_all: list[bool] = []
    for w in worlds:
        ok = can_succeed(plan, universal, ctx=w, mode="nominal", max_configs=max_configs)
        uni_checks[",".join(f"{k}={v}" for k, v in sorted(w.items())) or "<empty>"] = ok
        if ok is not None:
            uni_all.append(ok)
    result.verification["universal"] = {
        "combo": universal.to_dict(),
        "worlds": uni_checks,
        "verified": all(uni_all) if uni_all else None,
    }
    result.universal_verified = all(uni_all) if len(uni_all) == len(worlds) else None

    # Verify each antichain member under the concrete world of its own path.
    verified: list[Combo] = []
    for c in minimal:
        witness_path = next((p for p in paths if p.combo == c), None)
        ctx = witness_path.ctx if witness_path is not None else (worlds[0] if worlds else {})
        ok = can_succeed(plan, c, ctx=ctx, mode="nominal", max_configs=max_configs)
        key = c.display()
        result.verification[key] = {
            "combo": c.to_dict(),
            "ctx": ctx,
            "verified": ok,
        }
        if ok is True:
            verified.append(c)
        elif ok is False:
            from .machine import bfs_shortest_failure

            tr = bfs_shortest_failure(plan, c, ctx=ctx, mode="nominal", max_states=max_configs)
            result.blocked_candidates.append(
                {
                    "combo": c.to_dict(),
                    "ctx": ctx,
                    "reason": tr.reason,
                    "first_failure_events": len(tr.events),
                    "stats": tr.stats,
                }
            )
    result.verified_minimal = antichain_minimal(verified)
    return result
