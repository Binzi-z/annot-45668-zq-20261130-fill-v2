"""capcheck — symbolic minimal-capability checking for abstract maintenance plans.

The plans are small checklist-language programs whose leaves are abstract,
numbered actions.  Nothing here maps to a real system command: the three
capability shapes are abstract authorization/token/lease objects only.

See ``task/PROMPT.txt`` for the exercise and ``reports/summary.md`` for the
computed results.  Entry points:

* ``python -m capcheck.cli all``   — run the whole analysis + evidence pipeline
* ``python -m capcheck.cli analyze plans/maintenance_plan.json``
* ``python -m capcheck.cli enumerate plans/scenario_incomparable.json``
* ``python -m capcheck.cli replay traces/<trace>.json``
* ``python -m capcheck.cli scale``
"""

from __future__ import annotations

from .model import (
    SCHEMA,
    Combo,
    Demand,
    Plan,
    PlanError,
    antichain_minimal,
    build_plan,
    load_plan,
    plan_from_fixture_case,
    subst,
)
from .machine import (
    Config,
    State,
    ReplayError,
    apply_action,
    bfs_shortest_failure,
    can_succeed,
    collect_choices,
    find_success_trace,
    find_witness,
    initial_state,
    reduce_stack,
    run_script,
)
from .analyze import AnalysisResult, UnreachableArm, analyze_minimal, enumerate_paths, all_worlds
from .enumerate import EnumerationReport, enumerate_minimal, crosscheck
from .traces import (
    ReplayOutcome,
    build_trace_documents,
    make_trace_doc,
    replay_trace_dict,
    write_trace_files,
)
from .scale import build_scale_plan, measure_k, run_scale_experiment

__all__ = [
    "SCHEMA", "Combo", "Demand", "Plan", "PlanError", "antichain_minimal",
    "build_plan", "load_plan", "plan_from_fixture_case", "subst",
    "Config", "State", "ReplayError", "apply_action", "bfs_shortest_failure",
    "can_succeed", "collect_choices", "find_success_trace", "find_witness",
    "initial_state", "reduce_stack", "run_script",
    "AnalysisResult", "UnreachableArm", "analyze_minimal", "enumerate_paths",
    "all_worlds",
    "EnumerationReport", "enumerate_minimal", "crosscheck",
    "ReplayOutcome", "build_trace_documents", "make_trace_doc",
    "replay_trace_dict", "write_trace_files",
    "build_scale_plan", "measure_k", "run_scale_experiment",
]

__version__ = "1.0.0"
