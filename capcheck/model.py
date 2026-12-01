"""Domain model: capability combinations, the checklist plan AST, and loaders.

The checklist language is JSON with these node kinds::

    {"do": "<action-id>"}                         # abstract numbered action
    {"seq": [node, ...]}                         # ordered sequence
    {"par": [node, ...]}                          # concurrent branches (fork/join)
    {"cond": {"if": pred, "then": node, "else": node}}
    {"try": {"body": node, "recover": node}}      # failure + scoped recovery
    {"each": {"var": "target", "over": [v, ...], "body": node}}  # parameter reuse
    {"bind": {"obj": "db1"}, "node": node}        # bind parameters to a segment

Predicates are ``{"eq": [var, value]}``, ``{"ne": [var, value]}`` or
``{"in": [var, [values...]]}`` over a finite context.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

SCHEMA = "capcheck-plan/1"


class PlanError(ValueError):
    """Raised when a plan document is malformed."""


# ---------------------------------------------------------------------------
# Capability combinations
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Combo:
    """A capability grant vector.

    ``scopes`` holds ``(verb, object)`` pairs; ``(verb, "*")`` is a wildcard
    object range.  ``roles`` holds role ids.  ``once`` holds
    ``(resource, granted_count)`` pairs (sorted, so Combo is hashable).
    """

    scopes: tuple[tuple[str, str], ...] = ()
    roles: tuple[str, ...] = ()
    once: tuple[tuple[str, int], ...] = ()

    @classmethod
    def empty(cls) -> "Combo":
        return cls()

    @classmethod
    def create(
        cls,
        scopes: Iterable[tuple[str, str]] = (),
        roles: Iterable[str] = (),
        once: dict[str, int] | Iterable[tuple[str, int]] | None = None,
    ) -> "Combo":
        scope_t = tuple(sorted((str(v), str(o)) for v, o in scopes))
        role_t = tuple(sorted(str(r) for r in roles))
        if once is None:
            once_t: tuple[tuple[str, int], ...] = ()
        elif isinstance(once, dict):
            once_t = tuple(sorted((str(k), int(n)) for k, n in once.items() if int(n) != 0))
        else:
            once_t = tuple(sorted((str(k), int(n)) for k, n in once if int(n) != 0))
        return cls(scopes=scope_t, roles=role_t, once=once_t)

    @property
    def once_map(self) -> dict[str, int]:
        return dict(self.once)

    @property
    def scope_set(self) -> frozenset[tuple[str, str]]:
        return frozenset(self.scopes)

    @property
    def role_set(self) -> frozenset[str]:
        return frozenset(self.roles)

    def once_count(self, res: str) -> int:
        return dict(self.once).get(str(res), 0)

    def covers_scope(self, verb: str, obj: str) -> bool:
        """Whether this grant covers a parameterized scope requirement."""
        verb, obj = str(verb), str(obj)
        scope_set = self.scope_set
        return (verb, obj) in scope_set or (verb, "*") in scope_set

    def covers_spec(self, spec: dict[str, Any]) -> bool:
        kind = spec.get("k")
        if kind == "scope":
            return self.covers_scope(spec["verb"], spec["obj"])
        if kind == "role":
            return str(spec["role"]) in self.role_set
        if kind == "once":
            return self.once_count(spec["res"]) >= int(spec.get("n", 1))
        raise PlanError(f"unknown capability kind: {kind!r}")

    def le(self, other: "Combo") -> bool:
        """Partial order: ``self <= other`` iff every grant in self is covered
        by ``other`` (self is a no-stronger combination)."""
        for verb, obj in self.scopes:
            if not other.covers_scope(verb, obj):
                return False
        for role in self.roles:
            if role not in other.role_set:
                return False
        other_once = other.once_map
        for res, n in self.once:
            if other_once.get(res, 0) < n:
                return False
        return True

    def __le__(self, other: object) -> bool:
        if not isinstance(other, Combo):
            return NotImplemented
        return self.le(other)

    def merged_sum(self, other: "Combo") -> "Combo":
        """Merge simultaneous demands (parallel branches / sequence): once
        counts add; scopes and roles union."""
        once: dict[str, int] = {}
        for res, n in self.once:
            once[res] = once.get(res, 0) + n
        for res, n in other.once:
            once[res] = once.get(res, 0) + n
        return Combo.create(
            scopes=set(self.scopes) | set(other.scopes),
            roles=set(self.roles) | set(other.roles),
            once=once,
        )

    def lub(self, other: "Combo") -> "Combo":
        """Least upper bound over ALTERNATIVE paths: once counts take the max
        (paths are mutually exclusive runtime worlds)."""
        once: dict[str, int] = {}
        for res, n in self.once:
            once[res] = max(once.get(res, 0), n)
        for res, n in other.once:
            once[res] = max(once.get(res, 0), n)
        return Combo.create(
            scopes=set(self.scopes) | set(other.scopes),
            roles=set(self.roles) | set(other.roles),
            once=once,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "scopes": [[v, o] for v, o in self.scopes],
            "roles": list(self.roles),
            "once": {r: n for r, n in self.once},
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Combo":
        return cls.create(
            scopes=[tuple(pair) for pair in data.get("scopes", [])],
            roles=data.get("roles", []),
            once=data.get("once", {}),
        )

    def display(self) -> str:
        parts: list[str] = []
        if self.scopes:
            parts.append("scope{" + ",".join(f"{v}:{o}" for v, o in self.scopes) + "}")
        if self.roles:
            parts.append("role{" + ",".join(self.roles) + "}")
        if self.once:
            parts.append("once{" + ",".join(f"{r}={n}" for r, n in self.once) + "}")
        return "Combo(" + " ".join(parts) + ")" if parts else "Combo(empty)"


def combo_sort_key(c: "Combo") -> tuple:
    return (sum(n for _, n in c.once), len(c.scopes), len(c.roles), c.scopes, c.roles, c.once)


def antichain_minimal(combos: Iterable[Combo]) -> list[Combo]:
    """Return the inclusion-minimal elements (an antichain under ``<=``)."""
    unique = sorted(set(combos), key=combo_sort_key)
    minimal: list[Combo] = []
    for c in unique:
        if any(m.le(c) and m != c for m in minimal):
            continue
        # drop any kept element dominated by c (cannot happen given sorted
        # order, but keep the invariant explicit)
        minimal = [m for m in minimal if not (c.le(m) and c != m)]
        minimal.append(c)
    return sorted(minimal, key=combo_sort_key)


# ---------------------------------------------------------------------------
# Demand accumulator used by path analysis
# ---------------------------------------------------------------------------


class Demand:
    """Mutable accumulation of the capability requirements of one path."""

    def __init__(self) -> None:
        self.scopes: set[tuple[str, str]] = set()
        self.roles: set[str] = set()
        self.once: dict[str, int] = {}

    def add_spec(self, spec: dict[str, Any], bindings: tuple[tuple[str, str], ...] = ()) -> None:
        s = subst(spec, dict(bindings))
        kind = s.get("k")
        if kind == "scope":
            self.scopes.add((str(s["verb"]), str(s["obj"])))
        elif kind == "role":
            self.roles.add(str(s["role"]))
        elif kind == "once":
            res = str(s["res"])
            self.once[res] = self.once.get(res, 0) + int(s.get("n", 1))
        else:
            raise PlanError(f"unknown capability kind in requirement: {kind!r}")

    def add_action(self, action: dict[str, Any], bindings: tuple[tuple[str, str], ...] = ()) -> None:
        for spec in action.get("requires", []):
            self.add_spec(spec, bindings)

    def merge_sum(self, other: "Demand") -> None:
        self.scopes |= other.scopes
        self.roles |= other.roles
        for res, n in other.once.items():
            self.once[res] = self.once.get(res, 0) + n

    def clone(self) -> "Demand":
        d = Demand()
        d.scopes = set(self.scopes)
        d.roles = set(self.roles)
        d.once = dict(self.once)
        return d

    def combo(self) -> Combo:
        return Combo.create(scopes=self.scopes, roles=self.roles, once=self.once)


# ---------------------------------------------------------------------------
# Parameter substitution
# ---------------------------------------------------------------------------


def subst(value: Any, bindings: dict[str, str]) -> Any:
    """Replace exact ``"$name"`` strings with bound values (recursive)."""
    if isinstance(value, str):
        if value.startswith("$") and value[1:] in bindings:
            return bindings[value[1:]]
        return value
    if isinstance(value, dict):
        return {k: subst(v, bindings) for k, v in value.items()}
    if isinstance(value, list):
        return [subst(v, bindings) for v in value]
    if isinstance(value, tuple):
        return tuple(subst(v, bindings) for v in value)
    return value


# ---------------------------------------------------------------------------
# Plan
# ---------------------------------------------------------------------------

_NODE_KEYS = ("do", "seq", "par", "cond", "try", "each", "bind")


@dataclass
class Plan:
    plan_id: str
    title: str
    raw: dict[str, Any]
    actions: dict[str, dict[str, Any]]
    nodes: dict[str, dict[str, Any]]
    children: dict[str, list[str]]
    root_id: str
    mutex_groups: tuple[tuple[str, ...], ...]
    fixed_ctx: dict[str, str]
    domains: dict[str, list[str]]
    source: str = ""
    declared: Combo | None = None

    def mutex_partners(self, role: str) -> frozenset[str]:
        partners: set[str] = set()
        for group in self.mutex_groups:
            if role in group:
                partners.update(r for r in group if r != role)
        return frozenset(partners)

    def context_vars(self) -> frozenset[str]:
        return frozenset(set(self.fixed_ctx) | set(self.domains))

    def action(self, aid: str) -> dict[str, Any]:
        if aid not in self.actions:
            raise PlanError(f"action {aid!r} is not declared in the plan catalog")
        return self.actions[aid]


def build_plan(raw: dict[str, Any], source: str = "<dict>") -> Plan:
    if not isinstance(raw, dict):
        raise PlanError(f"{source}: plan document must be a JSON object")
    plan_id = str(raw.get("id", "unnamed"))
    title = str(raw.get("title", plan_id))
    actions = raw.get("actions", {})
    if not isinstance(actions, dict):
        raise PlanError(f"{source}: 'actions' must be an object")

    nodes: dict[str, dict[str, Any]] = {}
    children: dict[str, list[str]] = {}

    def register(node: Any, path: str) -> str:
        if not isinstance(node, dict):
            raise PlanError(f"{source}: node at {path} must be an object")
        kind = next((k for k in _NODE_KEYS if k in node), None)
        if kind is None:
            raise PlanError(f"{source}: node at {path} has no recognized kind {_NODE_KEYS}")
        nid = path
        if nid in nodes:
            raise PlanError(f"{source}: duplicate node id {nid}")
        nodes[nid] = node
        kids: list[str] = []
        if kind == "do":
            aid = node["do"]
            if aid not in actions:
                raise PlanError(f"{source}: node {path} references undeclared action {aid!r}")
            if "bind" in node and not isinstance(node["bind"], dict):
                raise PlanError(f"{source}: do-node {path} 'bind' must be an object")
        elif kind in ("seq", "par"):
            items = node[kind]
            if not isinstance(items, list):
                raise PlanError(f"{source}: {kind} at {path} must be a list")
            for i, child in enumerate(items):
                kids.append(register(child, f"{path}.{kind}[{i}]"))
        elif kind == "cond":
            c = node["cond"]
            if not isinstance(c, dict) or "if" not in c or "then" not in c or "else" not in c:
                raise PlanError(f"{source}: cond at {path} needs {{if, then, else}}")
            kids.append(register(c["then"], f"{path}.cond.then"))
            kids.append(register(c["else"], f"{path}.cond.else"))
        elif kind == "try":
            t = node["try"]
            if not isinstance(t, dict) or "body" not in t or "recover" not in t:
                raise PlanError(f"{source}: try at {path} needs {{body, recover}}")
            kids.append(register(t["body"], f"{path}.try.body"))
            kids.append(register(t["recover"], f"{path}.try.recover"))
        elif kind == "each":
            e = node["each"]
            if not isinstance(e, dict) or "var" not in e or "over" not in e or "body" not in e:
                raise PlanError(f"{source}: each at {path} needs {{var, over, body}}")
            if not isinstance(e["over"], list) or not e["over"]:
                raise PlanError(f"{source}: each at {path} 'over' must be a non-empty list")
            kids.append(register(e["body"], f"{path}.each.body"))
        elif kind == "bind":
            if "node" not in node or not isinstance(node.get("bind"), dict):
                raise PlanError(f"{source}: bind at {path} needs {{bind: {{...}}, node}}")
            kids.append(register(node["node"], f"{path}.bind.node"))
        children[nid] = kids
        return nid

    root_raw = raw.get("root")
    if root_raw is None:
        raise PlanError(f"{source}: plan has no 'root' node")
    root_id = register(root_raw, "root")

    mutex_groups = tuple(
        tuple(str(r) for r in group) for group in raw.get("mutex_groups", [])
    )
    fixed_ctx = {str(k): str(v) for k, v in raw.get("initial_ctx", {}).items()}
    domains = {str(k): [str(v) for v in vals] for k, vals in raw.get("context_domains", {}).items()}

    # Validate predicate variable names up front.
    def check_pred(node: dict[str, Any], path: str) -> None:
        kind = next((k for k in _NODE_KEYS if k in node), None)
        if kind == "cond":
            pred = node["cond"]["if"]
            if "eq" in pred:
                var = pred["eq"][0]
            elif "ne" in pred:
                var = pred["ne"][0]
            elif "in" in pred:
                var = pred["in"][0]
            else:
                raise PlanError(f"{source}: predicate at {path} has no eq/ne/in")
            if str(var) not in set(fixed_ctx) | set(domains):
                raise PlanError(f"{source}: predicate at {path} references undeclared context var {var!r}")
        for kid in children.get(path, []):
            check_pred(nodes[kid], kid)

    check_pred(nodes[root_id], root_id)

    declared = None
    if "declared" in raw and raw["declared"] is not None:
        declared = Combo.from_dict(raw["declared"])

    return Plan(
        plan_id=plan_id,
        title=title,
        raw=raw,
        actions=actions,
        nodes=nodes,
        children=children,
        root_id=root_id,
        mutex_groups=mutex_groups,
        fixed_ctx=fixed_ctx,
        domains=domains,
        source=source,
        declared=declared,
    )


def load_plan(path: str | Path) -> Plan:
    p = Path(path)
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise PlanError(f"plan file not found: {p}") from exc
    except json.JSONDecodeError as exc:
        raise PlanError(f"{p}: invalid JSON: {exc}") from exc
    return build_plan(raw, source=str(p))


# ---------------------------------------------------------------------------
# Seeded fixture adapter (fixture.json)
# ---------------------------------------------------------------------------


def plan_from_fixture_case(
    case: dict[str, Any], *, include_scopes: bool = False
) -> tuple[Plan, Combo]:
    """Adapt one ``fixture.json`` case to the checklist language.

    Fixture semantics (documented in README/task): each entry of ``tracks`` is
    a concurrent branch holding one abstract ``[verb, object]`` action; the
    object names a single-use resource whose granted count is ``budget``; the
    ``recovery`` verbs become abstract recovery actions wrapped around the
    parallel fragment.  With ``include_scopes=False`` (the headline resource
    analysis) each step requires one ``once`` token named after its object.
    With ``include_scopes=True`` it additionally requires the parameterized
    scope ``(verb, object)``.
    """
    case_id = str(case.get("id", "fixture-case"))
    inp = case.get("input", {})
    tracks = inp.get("tracks", [])
    budget = inp.get("budget", {}) or {}
    recovery = inp.get("recovery", []) or []

    actions: dict[str, Any] = {}
    branch_nodes: list[dict[str, Any]] = []
    for ti, step in enumerate(tracks):
        if not isinstance(step, list) or len(step) != 2:
            raise PlanError(f"fixture case {case_id}: track {ti} must be [verb, object]")
        verb, obj = step[0], step[1]
        aid = f"F{ti:02d}"
        requires: list[dict[str, Any]] = []
        if include_scopes:
            requires.append({"k": "scope", "verb": str(verb), "obj": str(obj)})
        requires.append({"k": "once", "res": str(obj), "n": 1})
        actions[aid] = {
            "title": f"track {ti}: {verb} {obj}",
            "requires": requires,
            "fixture_verb": str(verb),
            "fixture_object": str(obj),
        }
        branch_nodes.append({"do": aid})

    recover_nodes: list[dict[str, Any]] = []
    for ri, verb in enumerate(recovery):
        rid = f"REC{ri:02d}"
        actions[rid] = {
            "title": f"abstract recovery action: {verb}",
            "requires": [],
            "fixture_recovery_verb": str(verb),
        }
        recover_nodes.append({"do": rid})

    if recover_nodes:
        root: dict[str, Any] = {
            "try": {"body": {"par": branch_nodes}, "recover": {"seq": recover_nodes}}
        }
    else:
        root = {"par": branch_nodes}

    raw = {
        "schema": SCHEMA,
        "id": f"fixture:{case_id}",
        "title": f"fixture adapter — {case_id}",
        "source_fixture": "fixture.json",
        "actions": actions,
        "root": root,
        "initial_ctx": {},
        "context_domains": {},
        "mutex_groups": [],
    }
    plan = build_plan(raw, source=f"fixture.json#{case_id}")
    declared = Combo.create(once={str(k): int(v) for k, v in budget.items()})
    return plan, declared
