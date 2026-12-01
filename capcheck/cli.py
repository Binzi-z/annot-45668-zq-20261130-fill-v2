"""Command line entry point: ``python -m capcheck.cli <command>``."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

from .model import Combo, load_plan
from .analyze import analyze_minimal
from .enumerate import enumerate_minimal, crosscheck
from .traces import replay_trace_dict
from .scale import run_scale_experiment
from .report import run_pipeline


def _print_json(obj: object) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2, default=str))


def cmd_all(args: argparse.Namespace) -> int:
    pipeline = run_pipeline(k_max=args.k_max, enum_k_max=args.enum_k_max,
                            full_main_enum=not args.skip_main_enum)
    inv = pipeline["invariants"]
    print("=" * 72)
    print(f"pipeline ok: {inv['pipeline_ok']}  (elapsed {inv['elapsed_s']}s)")
    print(f"traces: {len(pipeline['traces'])} built, all replayable={inv['all_traces_replay']}")
    print(f"crosscheck mismatches: {len(inv['crosscheck_mismatches'])}")
    for m in inv["crosscheck_mismatches"]:
        print("  MISMATCH:", m)
    print("artifacts: reports/analysis.json, reports/summary.md, reports/scale_results.json")
    print("traces: traces/*.json")
    return 0 if inv["pipeline_ok"] else 1


def cmd_analyze(args: argparse.Namespace) -> int:
    plan = load_plan(args.plan)
    result = analyze_minimal(plan)
    _print_json(result.to_dict())
    return 0


def cmd_enumerate(args: argparse.Namespace) -> int:
    plan = load_plan(args.plan)
    if args.crosscheck:
        _result, enum, mismatches = crosscheck(plan, max_combos=args.max_combos)
        _print_json({"enumeration": enum.to_dict(), "mismatches": mismatches})
        return 0 if not mismatches else 1
    enum = enumerate_minimal(plan, max_combos=args.max_combos)
    _print_json(enum.to_dict())
    return 0


def cmd_replay(args: argparse.Namespace) -> int:
    path = Path(args.trace)
    doc = json.loads(path.read_text(encoding="utf-8"))
    outcome = replay_trace_dict(doc)
    _print_json(outcome.to_dict())
    return 0 if outcome.ok else 1


def cmd_scale(args: argparse.Namespace) -> int:
    scale = run_scale_experiment(k_max=args.k_max, enum_k_max=args.enum_k_max)
    _print_json(scale)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="capcheck",
        description="符号化最小能力核验：抽象维护计划的最小能力组合与最短不足路径",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_all = sub.add_parser("all", help="运行完整流水线并生成 reports/ 与 traces/")
    p_all.add_argument("--k-max", type=int, default=8)
    p_all.add_argument("--enum-k-max", type=int, default=4)
    p_all.add_argument("--skip-main-enum", action="store_true",
                       help="跳过主计划的全量枚举（默认运行约 15 万网格）")
    p_all.set_defaults(func=cmd_all)

    p_an = sub.add_parser("analyze", help="计算一个计划的所有最小能力组合")
    p_an.add_argument("plan")
    p_an.set_defaults(func=cmd_analyze)

    p_en = sub.add_parser("enumerate", help="小范围笛卡尔枚举复核")
    p_en.add_argument("plan")
    p_en.add_argument("--max-combos", type=int, default=300_000)
    p_en.add_argument("--crosscheck", action="store_true", help="同时运行符号分析并比对")
    p_en.set_defaults(func=cmd_enumerate)

    p_re = sub.add_parser("replay", help="独立重放一条 trace JSON")
    p_re.add_argument("trace")
    p_re.set_defaults(func=cmd_replay)

    p_sc = sub.add_parser("scale", help="复用段规模实验")
    p_sc.add_argument("--k-max", type=int, default=8)
    p_sc.add_argument("--enum-k-max", type=int, default=4)
    p_sc.set_defaults(func=cmd_scale)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
