"""Small-range brute-force enumeration oracle.

For a plan whose capability universe is small, enumerate the full Cartesian
product of grant choices (scope/role presence 0/1; single-use counts
0..static-ceiling), execute every combination with the interpreter, and derive
the inclusion-minimal sufficient combinations.  This is an independent
algorithm from the symbolic path demand analyzer and is used to cross-check
it (the prompt's "用小范围枚举组合复核").
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass, field
from typing import Any

from .model import Combo, Plan, antichain_minimal, subst, combo_sort_key
from .machine import can_succeed
from .analyze import AnalysisResult, all_worlds, analyze_minimal


@dataclass
class EnumerationReport:
    plan_id: str
    scope_atoms: list[list[str]]
    role_atoms: list[str]
    once_resources: list[str]
    grid_sizes: list[int]
    combos_tested: int
    truncated: bool
    sufficient_any_world: list[Combo]
    sufficient_all_worlds: list[Combo]
    minimal_any: list[Combo]
    minimal_all: list[Combo]
    matches_analyzer_any: bool | None = None
    matches_analyzer_all: bool | None = None
    mismatches: list[str] = field(default_factory=list)
    cap_hits: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "plan_id": self.plan_id,
            "scope_atoms": self.scope_atoms,
            "role_atoms": self.role_atoms,
            "once_resources": self.once_resources,
            "grid_sizes": self.grid_sizes,
            "combos_tested": self.combos_tested,
            "truncated": self.truncated,
            "minimal_any": [c.to_dict() for c in self.minimal_any],
            "minimal_all": [c.to_dict() for c in self.minimal_all],
            "matches_analyzer_any": self.matches_analyzer_any,
            "matches_analyzer_all": self.matches_analyzer_all,
            "mismatches": self.mismatches,
            "cap_hits": self.cap_hits,
        }


def _collect_atoms_and_ceiling(plan: Plan) -> tuple[list[tuple[str, str]], list[str], dict[str, int]]:
    """Collect concrete scope/role atoms and an over-approx once ceiling by
    walking the whole tree with parameter bindings expanded."""
    scopes: set[tuple[str, str]] = set()
    roles: set[str] = set()
    ceiling: dict[str, int] = {}

    def walk(nid: str, bindings: tuple[tuple[str, str], ...]) -> None:
        node = plan.nodes[nid]
        if "do" in node:
            b = tuple(bindings)
            if node.get("bind"):
                b = b + tuple((str(k), str(v)) for k, v in node["bind"].items())
            action = plan.action(node["do"])
            specs = list(action.get("requires", []))
            for spec in (action.get("effects", {}) or {}).get("consume", []):
                specs.append(spec)
            for raw in specs:
                s = subst(raw, dict(b))
                k = s.get("k")
                if k == "scope":
                    scopes.add((str(s["verb"]), str(s["obj"])))
                elif k == "role":
                    roles.add(str(s["role"]))
                elif k == "once":
                    res = str(s["res"])
                    ceiling[res] = ceiling.get(res, 0) + int(s.get("n", 1))
            for eff in (action.get("effects", {}) or {}).get("restore", []):
                # restore does not add demand; nothing to collect
                _ = eff
            return
        if "each" in node:
            spec = node["each"]
            var = str(spec["var"])
            body_nid = plan.children[nid][0]
            for raw_val in spec["over"]:
                walk(body_nid, bindings + ((var, str(raw_val)),))
            return
        if "bind" in node:
            extra = tuple((str(k), str(v)) for k, v in node["bind"].items())
            for child in plan.children[nid]:
                walk(child, bindings + extra)
            return
        for child in plan.children[nid]:
            walk(child, bindings)

    walk(plan.root_id, ())
    return tuple(sorted(scopes)), sorted(roles), ceiling


def enumerate_minimal(
    plan: Plan,
    *,
    max_combos: int = 300_000,
    max_configs: int = 200_000,
) -> EnumerationReport:
    scope_atoms, role_atoms, ceiling = _collect_atoms_and_ceiling(plan)
    once_resources = sorted(ceiling)

    # Grid per atom: scope/role presence {0,1}; once counts 0..ceiling.
    ranges: list[range] = [range(0, 2) for _ in scope_atoms]
    ranges += [range(0, 2) for _ in role_atoms]
    ranges += [range(0, ceiling[r] + 1) for r in once_resources]
    grid_sizes = [len(r) for r in ranges]
    total = 1
    for g in grid_sizes:
        total *= g

    report = EnumerationReport(
        plan_id=plan.plan_id,
        scope_atoms=[[v, o] for v, o in scope_atoms],
        role_atoms=list(role_atoms),
        once_resources=once_resources,
        grid_sizes=grid_sizes,
        combos_tested=0,
        truncated=total > max_combos,
        sufficient_any_world=[],
        sufficient_all_worlds=[],
        minimal_any=[],
        minimal_all=[],
    )
    if total > max_combos:
        return report

    worlds = all_worlds(plan)
    suf_any: set[Combo] = set()
    suf_all: set[Combo] = set()
    cap_hits = 0

    for values in itertools.product(*ranges):
        report.combos_tested += 1
        si = 0
        chosen_scopes = [scope_atoms[i] for i in range(len(scope_atoms)) if values[si + i]]
        si += len(scope_atoms)
        chosen_roles = [role_atoms[i] for i in range(len(role_atoms)) if values[si + i]]
        si += len(role_atoms)
        chosen_once = {
            once_resources[i]: values[si + i] for i in range(len(once_resources)) if values[si + i] > 0
        }
        combo = Combo.create(scopes=chosen_scopes, roles=chosen_roles, once=chosen_once)

        world_results: list[bool] = []
        for w in worlds:
            ok = can_succeed(plan, combo, ctx=w, mode="nominal", max_configs=max_configs)
            if ok is None:
                cap_hits += 1
                world_results.append(False)  # conservative: cannot certify
            else:
                world_results.append(ok)
        if any(world_results):
            suf_any.add(combo)
        if all(world_results):
            suf_all.add(combo)

    report.cap_hits = cap_hits
    report.sufficient_any_world = sorted(suf_any, key=combo_sort_key)
    report.sufficient_all_worlds = sorted(suf_all, key=combo_sort_key)
    report.minimal_any = antichain_minimal(suf_any)
    report.minimal_all = antichain_minimal(suf_all)
    return report


def _combo_set(dicts: list[dict[str, Any]]) -> set[Combo]:
    return {Combo.from_dict(d) for d in dicts}


def crosscheck(
    plan: Plan,
    analysis: AnalysisResult | None = None,
    *,
    max_combos: int = 300_000,
) -> tuple[AnalysisResult, EnumerationReport, list[str]]:
    """Run symbolic analysis and brute-force enumeration and compare."""
    result = analysis or analyze_minimal(plan, verify=True)
    enum = enumerate_minimal(plan, max_combos=max_combos)
    mismatches: list[str] = []

    if not enum.truncated:
        # When machine verification ran, the analyzer's answer is the set of
        # demand candidates that are also schedulable; structurally deadlocked
        # candidates are correctly absent from both sides.
        expected_any = set(result.verified_minimal if result.verification else result.minimal_path_combos)
        got_any = set(enum.minimal_any)
        enum.matches_analyzer_any = expected_any == got_any
        if not enum.matches_analyzer_any:
            missing = [c.display() for c in expected_any - got_any]
            extra = [c.display() for c in got_any - expected_any]
            mismatches.append(f"any-world minimal mismatch: missing={missing} extra={extra}")

        universal_ok = result.universal_verified is True
        expected_all = {result.universal_combo} if universal_ok else set()
        got_all = set(enum.minimal_all)
        enum.matches_analyzer_all = expected_all == got_all
        if not enum.matches_analyzer_all:
            mismatches.append(
                f"all-world minimal mismatch: expected={[c.display() for c in expected_all]} "
                f"got={[c.display() for c in got_all]}"
            )
    else:
        enum.matches_analyzer_any = None
        enum.matches_analyzer_all = None
        mismatches.append(f"enumeration truncated at {enum.combos_tested} combos")

    return result, enum, mismatches
