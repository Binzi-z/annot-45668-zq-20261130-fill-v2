"""Abstract-stack interpreter for the checklist language.

The machine is a pure transition system over immutable configurations so that
BFS can find the *shortest* insufficiency path and traces can be replayed by
following recorded choice keys.

Execution model
---------------
* Every edge of the search graph is one abstract action attempt (control
  frames — seq/cond/each/bind/try/par bookkeeping — are reduced automatically).
* ``par`` is a choice point: every runnable branch action is a possible next
  step; the search explores all interleavings (existential schedulability).
* Capability checks are atomic preconditions.  ``once`` requirements consume
  tokens and tag each consumed unit with its owning try-scope (or branch).
* ``restore`` effects refund only pools owned by the current try scope under
  ``restore_policy="scoped"`` (the default).  ``"global"`` is the deliberately
  unsafe semantics used as a negative control in tests: it refunds every
  outstanding consumption of the resource, including units consumed by a
  concurrent sibling branch.
* Roles are exclusive leases; roles in a ``mutex_groups`` entry are mutually
  exclusive.  Role requirements take an implicit lease for the action's
  duration; ``effects.acquire_role/release_role`` span longer sections.
* In ``mode="nominal"`` any denied action terminates the run (recovery never
  masks a shortage — this is the proof criterion for the declared minimal
  combination).  In ``mode="resilient"`` a denial is caught by the nearest
  enclosing ``try`` and its ``recover`` node runs.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from collections import deque
from typing import Any, Callable

from .model import Combo, Plan, PlanError, subst


# ---------------------------------------------------------------------------
# Configuration / state
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Frame:
    tag: str
    nid: str = ""
    aid: str = ""
    scope: str = ""
    i: int = 0
    tsid: str = ""
    bindings: tuple[tuple[str, str], ...] = ()
    branches: tuple[tuple[str, tuple["Frame", ...]], ...] = ()


@dataclass(frozen=True)
class Config:
    stack: tuple[Frame, ...] = ()


@dataclass(frozen=True)
class State:
    tokens: tuple[tuple[str, int], ...] = ()
    held: tuple[tuple[str, str], ...] = ()          # role -> owner
    ctx: tuple[tuple[str, str], ...] = ()
    pools: tuple[tuple[str, str, int], ...] = ()   # (owner, resource, refundable)


@dataclass(frozen=True)
class Choice:
    key: str
    path: tuple[int, ...]
    full: tuple[Frame, ...]
    aid: str
    scope: str
    bindings: tuple[tuple[str, str], ...]
    owner_tsid: str | None


class ReplayError(RuntimeError):
    pass


class TraceResult:
    def __init__(
        self,
        status: str,
        events: list[dict[str, Any]],
        reason: str | None = None,
        final_state: State | None = None,
        stats: dict[str, int] | None = None,
    ) -> None:
        self.status = status  # completed | failed | witness | cap | stalled
        self.events = events
        self.reason = reason
        self.final_state = final_state
        self.stats = stats or {}

    @property
    def decision_keys(self) -> list[str]:
        return [e["choice_key"] for e in self.events if e.get("kind") == "action"]


class ScriptResult:
    def __init__(
        self,
        status: str,
        events: list[dict[str, Any]],
        reason: str | None,
        final_state: State,
    ) -> None:
        self.status = status
        self.events = events
        self.reason = reason
        self.final_state = final_state


# ---------------------------------------------------------------------------
# State helpers
# ---------------------------------------------------------------------------


def initial_state(combo: Combo, ctx: dict[str, str] | None = None) -> State:
    return State(
        tokens=tuple(sorted((str(r), int(n)) for r, n in combo.once)),
        ctx=tuple(sorted((str(k), str(v)) for k, v in (ctx or {}).items())),
    )


def state_snapshot(st: State) -> dict[str, Any]:
    return {
        "tokens": dict(st.tokens),
        "held_roles": dict(st.held),
        "ctx": dict(st.ctx),
        "refundable_pools": [
            {"owner": o, "resource": r, "count": n} for o, r, n in sorted(st.pools)
        ],
    }


def _tok_get(st: State, res: str) -> int:
    return dict(st.tokens).get(res, 0)


def _ctx_get(st: State, var: str) -> str | None:
    return dict(st.ctx).get(var)


def _held_get(st: State, role: str) -> str | None:
    return dict(st.held).get(role)


def _set_tokens(st: State, values: dict[str, int]) -> State:
    return replace(st, tokens=tuple(sorted((str(k), int(v)) for k, v in values.items())))


def _set_ctx(st: State, values: dict[str, str]) -> State:
    merged = dict(st.ctx)
    merged.update({str(k): str(v) for k, v in values.items()})
    return replace(st, ctx=tuple(sorted(merged.items())))


def _set_held(st: State, values: dict[str, str | None]) -> State:
    merged = dict(st.held)
    for role, owner in values.items():
        if owner is None:
            merged.pop(role, None)
        else:
            merged[role] = owner
    return replace(st, held=tuple(sorted(merged.items())))


def _add_pool(st: State, owner: str, res: str, count: int) -> State:
    pools: dict[tuple[str, str], int] = {(o, r): n for o, r, n in st.pools}
    key = (owner, res)
    pools[key] = pools.get(key, 0) + count
    return replace(
        st,
        pools=tuple(sorted((o, r, n) for (o, r), n in pools.items() if n > 0)),
    )


def _consume_pool(st: State, owner: str, res: str, amount: int) -> tuple[State, int]:
    """Remove up to ``amount`` refundable units from one owner's pool."""
    pools: dict[tuple[str, str], int] = {(o, r): n for o, r, n in st.pools}
    key = (owner, res)
    have = pools.get(key, 0)
    refunded = min(amount, have)
    if refunded:
        pools[key] = have - refunded
    new_pools = tuple(sorted((o, r, n) for (o, r), n in pools.items() if n > 0))
    return replace(st, pools=new_pools), refunded


def _consume_pool_all(st: State, res: str, amount: int) -> tuple[State, int]:
    """Remove up to ``amount`` refundable units from ANY owner (unsafe global)."""
    pools: dict[tuple[str, str], int] = {(o, r): n for o, r, n in st.pools}
    remaining = amount
    refunded = 0
    for key in sorted(pools):
        if key[1] != res or remaining <= 0:
            continue
        take = min(remaining, pools[key])
        pools[key] -= take
        remaining -= take
        refunded += take
    new_pools = tuple(sorted((o, r, n) for (o, r), n in pools.items() if n > 0))
    return replace(st, pools=new_pools), refunded


def eval_pred(pred: dict[str, Any], st: State) -> bool:
    if "eq" in pred:
        var, val = pred["eq"]
        return _ctx_get(st, str(var)) == str(val)
    if "ne" in pred:
        var, val = pred["ne"]
        return _ctx_get(st, str(var)) != str(val)
    if "in" in pred:
        var, vals = pred["in"]
        return _ctx_get(st, str(var)) in {str(v) for v in vals}
    raise PlanError(f"unsupported predicate: {pred!r}")


def acquire_conflict(st: State, role: str, owner: str, plan: Plan) -> str | None:
    """Return a denial reason if ``owner`` cannot take the role lease."""
    current = _held_get(st, role)
    if current is not None and current != owner:
        return "role-busy"
    for partner in plan.mutex_partners(role):
        holder = _held_get(st, partner)
        if holder is not None and holder != owner:
            return "role-mutex"
    return None


# ---------------------------------------------------------------------------
# Frame expansion / stack reduction
# ---------------------------------------------------------------------------


def _tsid(nid: str, bindings: tuple[tuple[str, str], ...]) -> str:
    if not bindings:
        return nid
    return nid + "|" + ",".join(f"{k}={v}" for k, v in bindings)


def expand_node(
    nid: str, scope: str, bindings: tuple[tuple[str, str], ...], plan: Plan
) -> tuple[Frame, ...]:
    node = plan.nodes[nid]
    if "do" in node:
        b = tuple(bindings)
        if node.get("bind"):
            b = b + tuple((str(k), str(v)) for k, v in node["bind"].items())
        return (Frame("act", aid=node["do"], scope=scope, bindings=b),)
    if "seq" in node:
        return (Frame("seq", nid=nid, scope=scope, i=0, bindings=tuple(bindings)),)
    if "par" in node:
        branches = tuple(
            (
                f"{scope}#b{j}",
                (Frame("enter", nid=child, scope=f"{scope}#b{j}", bindings=tuple(bindings)),),
            )
            for j, child in enumerate(plan.children[nid])
        )
        return (Frame("par", nid=nid, scope=scope, branches=branches),)
    if "cond" in node:
        return (Frame("cond", nid=nid, scope=scope, bindings=tuple(bindings)),)
    if "try" in node:
        body_nid = plan.children[nid][0]
        return (
            Frame(
                "try",
                nid=nid,
                scope=scope,
                tsid=_tsid(nid, tuple(bindings)),
                bindings=tuple(bindings),
            ),
            Frame("enter", nid=body_nid, scope=scope, bindings=tuple(bindings)),
        )
    if "each" in node:
        return (Frame("each", nid=nid, scope=scope, i=0, bindings=tuple(bindings)),)
    if "bind" in node:
        return (Frame("bind", nid=nid, scope=scope, bindings=tuple(bindings)),)
    raise PlanError(f"cannot expand node {nid}")


def reduce_stack(stack: tuple[Frame, ...] | list[Frame], st: State, plan: Plan) -> tuple[Frame, ...]:
    """Resolve all deterministic control frames at the top of ``stack``.

    Returns a stack whose top is an ``act`` frame, a ``par`` frame (choice
    point), or which is empty.  Par branches are themselves reduced.
    """
    stack = tuple(stack)
    guard = 0
    while stack:
        guard += 1
        if guard > 10_000_000:
            raise PlanError("stack reduction did not converge")
        f = stack[-1]
        if f.tag == "enter":
            stack = stack[:-1] + expand_node(f.nid, f.scope, f.bindings, plan)
            continue
        if f.tag == "seq":
            kids = plan.children[f.nid]
            if f.i < len(kids):
                stack = stack[:-1] + (
                    Frame("seq", nid=f.nid, scope=f.scope, i=f.i + 1, bindings=f.bindings),
                    Frame("enter", nid=kids[f.i], scope=f.scope, bindings=f.bindings),
                )
                continue
            stack = stack[:-1]
            continue
        if f.tag == "each":
            values = [str(v) for v in plan.nodes[f.nid]["each"]["over"]]
            body_nid = plan.children[f.nid][0]
            if f.i < len(values):
                value = values[f.i]
                next_bindings = f.bindings + ((plan.nodes[f.nid]["each"]["var"], value),)
                stack = stack[:-1] + (
                    Frame("each", nid=f.nid, scope=f.scope, i=f.i + 1, bindings=f.bindings),
                    Frame(
                        "enter",
                        nid=body_nid,
                        scope=f.scope,
                        bindings=next_bindings,
                    ),
                )
                continue
            stack = stack[:-1]
            continue
        if f.tag == "bind":
            extra = tuple((str(k), str(v)) for k, v in plan.nodes[f.nid]["bind"].items())
            child = plan.children[f.nid][0]
            stack = stack[:-1] + (
                Frame("enter", nid=child, scope=f.scope, bindings=f.bindings + extra),
            )
            continue
        if f.tag == "cond":
            pred = plan.nodes[f.nid]["cond"]["if"]
            arm_index = 0 if eval_pred(pred, st) else 1
            arm_nid = plan.children[f.nid][arm_index]
            stack = stack[:-1] + (
                Frame("enter", nid=arm_nid, scope=f.scope, bindings=f.bindings),
            )
            continue
        if f.tag == "try":
            # The body above this frame completed successfully.
            stack = stack[:-1]
            continue
        if f.tag == "par":
            reduced_branches: list[tuple[str, tuple[Frame, ...]]] = []
            all_done = True
            for bscope, bstack in f.branches:
                rbs = reduce_stack(bstack, st, plan)
                if rbs:
                    all_done = False
                reduced_branches.append((bscope, rbs))
            if all_done:
                stack = stack[:-1]
                continue
            stack = stack[:-1] + (replace(f, branches=tuple(reduced_branches)),)
            return stack
        # act
        return stack
    return stack


def _find_try_index(stack: tuple[Frame, ...]) -> int | None:
    for idx in range(len(stack) - 1, -1, -1):
        if stack[idx].tag == "try":
            return idx
    return None


def _collect(stack: tuple[Frame, ...], path: tuple[int, ...], full: tuple[Frame, ...]) -> list[Choice]:
    if not stack:
        return []
    f = stack[-1]
    if f.tag == "act":
        try_idx = _find_try_index(stack)
        owner_tsid = stack[try_idx].tsid if try_idx is not None else None
        key = "/".join([*(str(p) for p in path), f"act:{f.aid}@{f.scope}"])
        return [
            Choice(
                key=key,
                path=path,
                full=full,
                aid=f.aid,
                scope=f.scope,
                bindings=f.bindings,
                owner_tsid=owner_tsid,
            )
        ]
    if f.tag == "par":
        choices: list[Choice] = []
        for j, (_bscope, bstack) in enumerate(f.branches):
            choices.extend(_collect(bstack, path + (j,), full))
        return choices
    return []


def collect_choices(cfg_stack: tuple[Frame, ...], st: State, plan: Plan) -> list[Choice]:
    reduced = reduce_stack(cfg_stack, st, plan)
    if not reduced:
        return []
    return sorted(_collect(reduced, (), reduced), key=lambda c: c.key)


def pop_act(stack: tuple[Frame, ...], path: tuple[int, ...]) -> tuple[Frame, ...]:
    """Remove the chosen act frame at ``path`` (branch indices through pars)."""
    if not path:
        if not stack or stack[-1].tag != "act":
            raise ReplayError("pop_act: expected act at top")
        return stack[:-1]
    j = path[0]
    par = stack[-1]
    if par.tag != "par":
        raise ReplayError(f"pop_act: expected par at level, got {par.tag}")
    bscope, bstack = par.branches[j]
    new_bstack = pop_act(bstack, path[1:])
    branches = list(par.branches)
    branches[j] = (bscope, new_bstack)
    return stack[:-1] + (replace(par, branches=tuple(branches)),)


def catch_rebuild(
    stack: tuple[Frame, ...], path: tuple[int, ...], plan: Plan
) -> tuple[tuple[Frame, ...], bool, dict[str, Any]]:
    """Build the configuration after a denial is caught by a try.

    Searches the act's own stack first; if the failing action sits inside a
    par branch with no try there, the whole par fails and the search ascends
    to the enclosing stack.  Returns ``(new_stack, caught, info)``.
    """
    if not path:
        idx = _find_try_index(stack)
        if idx is None:
            return stack, False, {}
        tf = stack[idx]
        recover_nid = plan.children[tf.nid][1]  # try children: [body, recover]
        # Keep a try-scope marker under the recovery frames so that restore
        # effects inside the handler refund exactly the failed try's own
        # consumption pools (never a sibling branch's).
        marker = Frame(
            "try", nid=tf.nid, scope=tf.scope, tsid=tf.tsid, bindings=tf.bindings
        )
        new_stack = stack[:idx] + (
            marker,
            Frame("enter", nid=recover_nid, scope=tf.scope, bindings=tf.bindings),
        )
        return new_stack, True, {"try_nid": tf.nid, "tsid": tf.tsid, "recover_nid": recover_nid, "level": "stack"}

    j = path[0]
    par = stack[-1]
    bscope, bstack = par.branches[j]
    new_bstack, caught, info = catch_rebuild(bstack, path[1:], plan)
    if caught:
        branches = list(par.branches)
        branches[j] = (bscope, new_bstack)
        new_stack = stack[:-1] + (replace(par, branches=tuple(branches)),)
        return new_stack, True, info

    # No try inside the failing branch: the par as a whole fails; look for a
    # try in THIS stack (the one containing the par frame).
    idx = _find_try_index(stack)
    if idx is None:
        return stack, False, {}
    tf = stack[idx]
    recover_nid = plan.children[tf.nid][1]  # try children: [body, recover]
    marker = Frame("try", nid=tf.nid, scope=tf.scope, tsid=tf.tsid, bindings=tf.bindings)
    new_stack = stack[:idx] + (
        marker,
        Frame("enter", nid=recover_nid, scope=tf.scope, bindings=tf.bindings),
    )
    info = {"try_nid": tf.nid, "tsid": tf.tsid, "recover_nid": recover_nid, "level": "par"}
    return new_stack, True, info


# ---------------------------------------------------------------------------
# Action application
# ---------------------------------------------------------------------------


def _resolve_spec(spec: dict[str, Any], bindings: tuple[tuple[str, str], ...]) -> dict[str, Any]:
    return subst(spec, dict(bindings))


def apply_action(
    choice: Choice,
    st: State,
    combo: Combo,
    plan: Plan,
    restore_policy: str = "scoped",
) -> tuple[State, dict[str, Any], str | None]:
    """Apply one action attempt.  Returns ``(new_state, event, denial_reason)``.

    A denial leaves ``st`` untouched (atomic precondition failure).
    """
    if restore_policy not in ("scoped", "global"):
        raise PlanError(f"unknown restore_policy {restore_policy!r}")
    action = plan.action(choice.aid)
    bindings = choice.bindings
    event: dict[str, Any] = {
        "kind": "action",
        "choice_key": choice.key,
        "aid": choice.aid,
        "title": action.get("title", ""),
        "scope": choice.scope,
        "path": list(choice.path),
        "bindings": dict(bindings),
        "ok": True,
        "reason": None,
        "detail": {},
    }

    requires = action.get("requires", [])
    effects = action.get("effects", {}) or {}

    # ---- validation phase (no state mutation) ---------------------------
    resolved_reqs = [_resolve_spec(s, bindings) for s in requires]
    for spec in resolved_reqs:
        if not combo.covers_spec(spec):
            if spec["k"] == "scope":
                reason = "missing-scope"
            elif spec["k"] == "role":
                reason = "missing-role"
            else:
                reason = "once-exhausted" if _tok_get(st, spec["res"]) < int(spec.get("n", 1)) else "not-granted"
            event["ok"] = False
            event["reason"] = reason
            event["failed_spec"] = spec
            event["state"] = state_snapshot(st)
            return st, event, reason

    consume_need: dict[str, int] = {}
    for spec in resolved_reqs:
        if spec["k"] == "once":
            consume_need[str(spec["res"])] = consume_need.get(str(spec["res"]), 0) + int(spec.get("n", 1))
    for spec in effects.get("consume", []):
        rs = _resolve_spec(spec, bindings)
        consume_need[str(rs["res"])] = consume_need.get(str(rs["res"]), 0) + int(rs.get("n", 1))
    for res, n in consume_need.items():
        if _tok_get(st, res) < n:
            event["ok"] = False
            event["reason"] = "once-exhausted"
            event["failed_spec"] = {"k": "once", "res": res, "n": n}
            event["state"] = state_snapshot(st)
            return st, event, "once-exhausted"

    role_reqs = [str(s["role"]) for s in resolved_reqs if s["k"] == "role"]
    implicit_owner = f"implicit:{choice.key}"
    for role in dict.fromkeys(role_reqs):
        conflict = acquire_conflict(st, role, implicit_owner, plan)
        if conflict is not None:
            event["ok"] = False
            event["reason"] = conflict
            event["failed_role"] = role
            event["state"] = state_snapshot(st)
            return st, event, conflict

    explicit_acquires = [str(r) for r in effects.get("acquire_role", [])]
    for role in explicit_acquires:
        conflict = acquire_conflict(st, role, choice.scope, plan)
        if conflict is not None:
            event["ok"] = False
            event["reason"] = conflict
            event["failed_role"] = role
            event["state"] = state_snapshot(st)
            return st, event, conflict

    # ---- apply phase -----------------------------------------------------
    nst = st
    detail: dict[str, Any] = {"consumed": {}, "restored": {}, "acquired": [], "released": [], "ctx_set": {}}

    # tokens + ownership pools
    token_values = dict(nst.tokens)
    owner_key = choice.owner_tsid if choice.owner_tsid is not None else f"branch:{choice.scope}"
    for res, n in consume_need.items():
        token_values[res] = token_values.get(res, 0) - n
        nst = _set_tokens(nst, token_values)
        nst = _add_pool(nst, owner_key, res, n)
        detail["consumed"][res] = detail["consumed"].get(res, 0) + n

    # implicit role leases (released at action end)
    held_updates: dict[str, str | None] = {}
    for role in dict.fromkeys(role_reqs):
        held_updates[role] = implicit_owner
        detail["acquired"].append({"role": role, "owner": implicit_owner, "kind": "implicit"})
    if held_updates:
        nst = _set_held(nst, held_updates)

    # context assignments
    if effects.get("set_ctx"):
        ctx_updates = {str(k): str(v) for k, v in effects["set_ctx"].items()}
        nst = _set_ctx(nst, ctx_updates)
        detail["ctx_set"] = ctx_updates

    # explicit long-lived role leases
    for role in explicit_acquires:
        nst = _set_held(nst, {role: choice.scope})
        detail["acquired"].append({"role": role, "owner": choice.scope, "kind": "explicit"})

    for role in effects.get("release_role", []):
        role = str(role)
        if _held_get(nst, role) == choice.scope:
            nst = _set_held(nst, {role: None})
            detail["released"].append(role)

    # scoped / global restoration of single-use tokens
    for spec in effects.get("restore", []):
        rs = _resolve_spec(spec, bindings)
        res = str(rs["res"])
        n = int(rs.get("n", 1))
        if restore_policy == "scoped":
            if choice.owner_tsid is None:
                refunded = 0
                nst, _ = _consume_pool(nst, f"branch:{choice.scope}", res, 0)  # no-op
            else:
                nst, refunded = _consume_pool(nst, choice.owner_tsid, res, n)
        else:
            nst, refunded = _consume_pool_all(nst, res, n)
        token_values = dict(nst.tokens)
        token_values[res] = token_values.get(res, 0) + refunded
        nst = _set_tokens(nst, token_values)
        detail["restored"][res] = detail["restored"].get(res, 0) + refunded

    # release implicit leases
    if role_reqs:
        releases = {r: None for r in dict.fromkeys(role_reqs) if _held_get(nst, r) == implicit_owner}
        if releases:
            nst = _set_held(nst, releases)

    event["detail"] = detail
    event["state_after"] = state_snapshot(nst)
    return nst, event, None


# ---------------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------------


def _root_config(plan: Plan) -> Config:
    return Config((Frame("enter", nid=plan.root_id, scope="root", bindings=()),))


def bfs_search(
    plan: Plan,
    combo: Combo,
    ctx: dict[str, str] | None = None,
    mode: str = "nominal",
    restore_policy: str = "scoped",
    max_states: int = 400_000,
    goal: Callable[[list[dict[str, Any]]], bool] | None = None,
    stop_on_failure: bool = True,
) -> TraceResult:
    """Breadth-first search over action edges.

    ``stop_on_failure=True`` (shortest-insufficiency search): the first
    terminal denial is the answer because BFS orders edges by action depth.
    ``stop_on_failure=False`` (success/witness search): terminal failures prune
    only that interleaving and the search continues over the others.

    With ``goal=None`` and ``stop_on_failure=False`` the first completed run
    returned is the shortest successful trace.  With a goal predicate, returns
    the shortest trace whose event list satisfies it (witness search).
    """
    if mode not in ("nominal", "resilient"):
        raise PlanError(f"unknown mode {mode!r}")
    st0 = initial_state(combo, ctx)
    cfg0 = _root_config(plan)
    queue: deque[tuple[Config, State, list[dict[str, Any]]]] = deque()
    queue.append((cfg0, st0, []))
    seen: set[tuple[tuple[Frame, ...], State]] = {(cfg0.stack, st0)}
    transitions = 0
    popped = 0

    while queue:
        cfg, st, events = queue.popleft()
        popped += 1
        if popped > max_states:
            return TraceResult("cap", events, "state-cap", st, {"popped": popped, "transitions": transitions})
        rs = reduce_stack(cfg.stack, st, plan)
        if not rs:
            if goal is None:
                return TraceResult("completed", events, None, st, {"popped": popped, "transitions": transitions})
            continue
        choices = collect_choices(rs, st, plan)
        if not choices:
            return TraceResult("stalled", events, "no-choices", st, {"popped": popped, "transitions": transitions})
        for ch in choices:
            transitions += 1
            nst, ev, denial = apply_action(ch, st, combo, plan, restore_policy)
            ev["seq"] = len(events) + 1
            new_events = events + [ev]
            if goal is not None and goal(new_events):
                return TraceResult("witness", new_events, None, nst, {"popped": popped, "transitions": transitions})
            if denial is not None:
                if mode == "nominal":
                    if stop_on_failure:
                        return TraceResult(
                            "failed", new_events, denial, st,
                            {"popped": popped, "transitions": transitions},
                        )
                    continue
                new_stack, caught, info = catch_rebuild(rs, ch.path, plan)
                if not caught:
                    if stop_on_failure:
                        return TraceResult(
                            "failed", new_events, denial, st,
                            {"popped": popped, "transitions": transitions},
                        )
                    continue
                catch_event = {
                    "kind": "catch",
                    "seq": len(new_events) + 1,
                    "choice_key": ch.key,
                    "reason": denial,
                    "catch": info,
                    "ok": True,
                }
                queued_events = new_events + [catch_event]
                ncfg = Config(new_stack)
                key = (ncfg.stack, nst)
                if key not in seen:
                    seen.add(key)
                    queue.append((ncfg, nst, queued_events))
                continue
            new_stack = pop_act(rs, ch.path)
            ncfg = Config(new_stack)
            key = (ncfg.stack, nst)
            if key in seen:
                continue
            seen.add(key)
            queue.append((ncfg, nst, new_events))

    return TraceResult("exhausted", events, None, st0, {"popped": popped, "transitions": transitions})


def bfs_shortest_failure(
    plan: Plan,
    combo: Combo,
    ctx: dict[str, str] | None = None,
    mode: str = "nominal",
    restore_policy: str = "scoped",
    max_states: int = 400_000,
) -> TraceResult:
    return bfs_search(
        plan, combo, ctx=ctx, mode=mode, restore_policy=restore_policy, max_states=max_states, goal=None
    )


def find_witness(
    plan: Plan,
    combo: Combo,
    goal: Callable[[list[dict[str, Any]]], bool],
    ctx: dict[str, str] | None = None,
    mode: str = "resilient",
    restore_policy: str = "scoped",
    max_states: int = 400_000,
) -> TraceResult:
    return bfs_search(
        plan, combo, ctx=ctx, mode=mode, restore_policy=restore_policy,
        max_states=max_states, goal=goal, stop_on_failure=False,
    )


def find_success_trace(
    plan: Plan,
    combo: Combo,
    ctx: dict[str, str] | None = None,
    mode: str = "nominal",
    restore_policy: str = "scoped",
    max_states: int = 400_000,
) -> TraceResult:
    return bfs_search(
        plan, combo, ctx=ctx, mode=mode, restore_policy=restore_policy,
        max_states=max_states, stop_on_failure=False,
    )


def can_succeed(
    plan: Plan,
    combo: Combo,
    ctx: dict[str, str] | None = None,
    mode: str = "nominal",
    restore_policy: str = "scoped",
    max_configs: int = 600_000,
) -> bool | None:
    """Existential schedulability check (DFS with memo).  ``None`` = cap hit."""
    st0 = initial_state(combo, ctx)
    cfg0 = _root_config(plan)
    seen: set[tuple[tuple[Frame, ...], State]] = {(cfg0.stack, st0)}
    stack: list[tuple[Config, State]] = [(cfg0, st0)]
    visited = 0
    while stack:
        cfg, st = stack.pop()
        visited += 1
        if visited > max_configs:
            return None
        rs = reduce_stack(cfg.stack, st, plan)
        if not rs:
            return True
        choices = collect_choices(rs, st, plan)
        for ch in reversed(choices):  # deterministic DFS order
            nst, ev, denial = apply_action(ch, st, combo, plan, restore_policy)
            if denial is not None:
                if mode == "nominal":
                    continue
                new_stack, caught, _info = catch_rebuild(rs, ch.path, plan)
                if not caught:
                    continue
                ncfg = Config(new_stack)
                key = (ncfg.stack, nst)
                if key not in seen:
                    seen.add(key)
                    stack.append((ncfg, nst))
                continue
            ncfg = Config(pop_act(rs, ch.path))
            key = (ncfg.stack, nst)
            if key not in seen:
                seen.add(key)
                stack.append((ncfg, nst))
    return False


# ---------------------------------------------------------------------------
# Deterministic replay of a recorded decision sequence
# ---------------------------------------------------------------------------


def run_script(
    plan: Plan,
    combo: Combo,
    decisions: list[str],
    ctx: dict[str, str] | None = None,
    mode: str = "nominal",
    restore_policy: str = "scoped",
) -> ScriptResult:
    st = initial_state(combo, ctx)
    cfg = _root_config(plan)
    events: list[dict[str, Any]] = []
    for key in decisions:
        rs = reduce_stack(cfg.stack, st, plan)
        choices = collect_choices(rs, st, plan)
        by_key = {c.key: c for c in choices}
        if key not in by_key:
            available = [c.key for c in choices]
            raise ReplayError(f"decision {key!r} not available at step {len(events) + 1}; available={available}")
        ch = by_key[key]
        nst, ev, denial = apply_action(ch, st, combo, plan, restore_policy)
        ev["seq"] = len(events) + 1
        events.append(ev)
        if denial is not None:
            if mode == "nominal":
                return ScriptResult("failed", events, denial, st)
            new_stack, caught, info = catch_rebuild(rs, ch.path, plan)
            if not caught:
                return ScriptResult("failed", events, denial, st)
            events.append(
                {
                    "kind": "catch",
                    "seq": len(events) + 1,
                    "choice_key": key,
                    "reason": denial,
                    "catch": info,
                    "ok": True,
                }
            )
            cfg = Config(new_stack)
            st = nst
            continue
        cfg = Config(pop_act(rs, ch.path))
        st = nst
    rs = reduce_stack(cfg.stack, st, plan)
    status = "completed" if not rs else "stalled"
    return ScriptResult(status, events, None, st)
