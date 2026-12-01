"""End-to-end evidence pipeline: analyze every plan, cross-check by brute
force where the range is small, build + replay traces, run the scale
experiment, and write ``reports/analysis.json`` + ``reports/summary.md``.
"""

from __future__ import annotations

import json
import platform
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .model import Combo, load_plan, plan_from_fixture_case
from .analyze import analyze_minimal
from .enumerate import crosscheck, enumerate_minimal
from .traces import (
    REPO_ROOT,
    REPORTS_DIR,
    TRACES_DIR,
    build_trace_documents,
    replay_trace_dict,
    write_trace_files,
)
from .scale import run_scale_experiment


PLANS_DIR = REPO_ROOT / "plans"
FIXTURE_PATH = REPO_ROOT / "fixture.json"


def _combo_lines(c: Combo) -> str:
    return "`" + c.display().replace("Combo(", "").rstrip(")") + "`"


def _dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2, default=str)


def run_pipeline(*, k_max: int = 8, enum_k_max: int = 4, full_main_enum: bool = True) -> dict[str, Any]:
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    pipeline: dict[str, Any] = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "python": sys.version.split()[0],
        "python_executable": sys.executable,
        "platform": platform.platform(),
        "commands": {
            "analyze": "python -m capcheck.cli analyze plans/maintenance_plan.json",
            "enumerate": "python -m capcheck.cli enumerate plans/scenario_incomparable.json",
            "replay": "python -m capcheck.cli replay traces/<trace-id>.json",
            "tests": "python -m unittest discover -s tests -v",
            "scale": "python -m capcheck.cli scale --k-max 8 --enum-k-max 4",
        },
        "fixture": [],
        "plans": [],
        "traces": [],
        "scale": None,
        "invariants": {},
    }
    mismatches: list[str] = []

    # ---- seeded fixture cases -------------------------------------------
    fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    for case in fixture["cases"]:
        plan, declared = plan_from_fixture_case(case)
        result, enum, mm = crosscheck(plan, max_combos=300_000)
        mismatches.extend(f"fixture:{case['id']}: {m}" for m in mm)
        pipeline["fixture"].append(
            {
                "case_id": case["id"],
                "exercise": fixture.get("exercise"),
                "declared_budget": declared.to_dict(),
                "analysis": result.to_dict(),
                "enumeration": enum.to_dict(),
                "mismatches": mm,
            }
        )

    # ---- authored scenario + headline plans -----------------------------
    plan_files = sorted(PLANS_DIR.glob("*.json"))
    for path in plan_files:
        plan = load_plan(path)
        result = analyze_minimal(plan)
        entry: dict[str, Any] = {
            "file": str(path.relative_to(REPO_ROOT)),
            "plan_id": plan.plan_id,
            "title": plan.title,
            "analysis": result.to_dict(),
        }
        if plan.plan_id == "maint-synth-01" and not full_main_enum:
            entry["enumeration"] = {"skipped": True, "reason": "headline plan grid is large; covered by machine verification + small-plan crosscheck"}
        elif plan.plan_id == "maint-synth-01":
            # Full honest Cartesian box (reachable + unreachable arms included);
            # this is the "small-range enumeration" scaled to the headline plan.
            t0 = time.perf_counter()
            _r2, enum, mm = crosscheck(plan, analysis=result, max_combos=300_000)
            entry["enumeration"] = enum.to_dict()
            entry["mismatches"] = mm
            entry["enumeration_elapsed_ms"] = round((time.perf_counter() - t0) * 1000, 1)
            mismatches.extend(f"{plan.plan_id}: {m}" for m in mm)
        else:
            _result2, enum, mm = crosscheck(plan, analysis=result, max_combos=300_000)
            entry["enumeration"] = enum.to_dict()
            entry["mismatches"] = mm
            mismatches.extend(f"{plan.plan_id}: {m}" for m in mm)
        pipeline["plans"].append(entry)

    # ---- traces + replay -------------------------------------------------
    docs = build_trace_documents()
    trace_records = []
    all_replay_ok = True
    for doc in docs:
        outcome = replay_trace_dict(doc)
        all_replay_ok = all_replay_ok and outcome.ok
        trace_records.append(
            {
                "trace_id": doc["trace_id"],
                "kind": doc["kind"],
                "summary": doc["summary"],
                "file": f"traces/{doc['trace_id']}.json",
                "length_actions": doc["length_actions"],
                "expected_status": doc["expected"]["status"],
                "expected_reason": doc["expected"].get("reason"),
                "replay": outcome.to_dict(),
            }
        )
    written = write_trace_files(docs)
    pipeline["traces"] = trace_records
    pipeline["trace_files_written"] = [str(p.relative_to(REPO_ROOT)) for p in written]

    # ---- scale experiment -------------------------------------------------
    scale = run_scale_experiment(k_max=k_max, enum_k_max=enum_k_max)
    pipeline["scale"] = scale
    (REPORTS_DIR / "scale_results.json").write_text(_dumps(scale) + "\n", encoding="utf-8")

    pipeline["invariants"] = {
        "all_traces_replay": all_replay_ok,
        "crosscheck_mismatches": mismatches,
        "pipeline_ok": all_replay_ok and not mismatches,
        "elapsed_s": round(time.perf_counter() - started, 2),
    }
    (REPORTS_DIR / "analysis.json").write_text(_dumps(pipeline) + "\n", encoding="utf-8")
    summary_md = render_summary(pipeline)
    (REPORTS_DIR / "summary.md").write_text(summary_md, encoding="utf-8")
    return pipeline


# ---------------------------------------------------------------------------
# Markdown rendering
# ---------------------------------------------------------------------------


def _fmt_combo_dict(d: dict[str, Any]) -> str:
    c = Combo.from_dict(d)
    return c.display().replace("Combo(", "").rstrip(")")


def render_summary(p: dict[str, Any]) -> str:
    lines: list[str] = []
    inv = p["invariants"]
    lines.append("# 合成维护计划的符号化最小能力核验报告")
    lines.append("")
    lines.append(f"- 生成时间(UTC)：{p['generated_at']}")
    lines.append(f"- 运行环境：Windows + Python {p['python']}（`{p['python_executable']}`）")
    lines.append(f"- 流水线耗时：{inv['elapsed_s']}s")
    lines.append(f"- 总体不变量：**{'全部通过 ✅' if inv['pipeline_ok'] else '存在失败 ❌'}** "
                 f"（{len(p['traces'])} 条痕迹全部可重放={inv['all_traces_replay']}；"
                 f"枚举复核不一致数={len(inv['crosscheck_mismatches'])}）")
    lines.append("")
    lines.append("题面要求：发布前安全组证明一份**合成**维护计划能在声明的最小能力下跑完。"
                 "动作是小型清单语言中的抽象编号，能力只有三类——参数化对象范围 `scope(verb,object)`、"
                 "单次资源 `once(resource,count)`、互斥角色 `role`（含 mutex group）；"
                 "不映射任何真实系统命令。计划含条件分支、并行片段与失败回收；"
                 "成功分支可能已消费能力，失败分支的回收不得无条件恢复它。")
    lines.append("")

    # Headline conclusion
    main = next((e for e in p["plans"] if e["plan_id"] == "maint-synth-01"), None)
    lines.append("## 1. 主计划结论（plans/maintenance_plan.json）")
    lines.append("")
    if main:
        a = main["analysis"]
        lines.append("主计划在 `mode∈{full,fast}` 两个可达上下文世界、`tier=silver` 固定下：")
        lines.append("")
        lines.append(f"- 可达控制路径数：{len(a['paths'])}；静态不可达条件臂："
                     f"{len(a['unreachable_arms'])} 个（`tier==gold` 的 then 臂，"
                     f"其 `audit:gold / R_GOLD / gold-token×3` 组合被剪除）。")
        lines.append("- **路径最小能力组合（反链，成员两两不可比较）**：")
        for c in a["minimal_path_combos"]:
            lines.append(f"  - `{_fmt_combo_dict(c)}`")
        lines.append(f"- **覆盖所有条件世界的唯一通用最小组合（声明值）**：`{_fmt_combo_dict(a['universal_combo'])}`")
        lines.append(f"- 声明组合 `declared` 与通用最小组合"
                     f"{'一致 ✅' if Combo.from_dict(main['analysis']['universal_combo']) == Combo.from_dict(_declared_main(main)) else '不一致'}；"
                     f"机器在所有世界名义执行验证：`universal_verified={a['universal_verified']}`。")
        lines.append("- 两个反链成员分别在各自世界通过解释器调度验证："
                     f"verified_minimal={len(a['verified_minimal'])}。")
        en = main.get("enumeration", {})
        if en and not en.get("skipped"):
            lines.append(f"- 全量小范围枚举复核：网格 {en['combos_tested']} 个组合"
                         f"（grid={en['grid_sizes']}），any-world 一致={en['matches_analyzer_any']}，"
                         f"all-world 一致={en['matches_analyzer_all']}，耗时 {main.get('enumeration_elapsed_ms')} ms。")
    lines.append("")

    # Fixture
    lines.append("## 2. 种子 fixture 复核（fixture.json）")
    lines.append("")
    lines.append("`tracks` 是并发 track，每条 `[verb, object]` 是一个抽象动作；对象名即单次资源，`budget` 是声明授予量；`recovery` 动词合成为 try/recover。")
    lines.append("")
    lines.append("| case | 声明 budget | 分析得到的最小 once | 声明是否充分 | 枚举复核 | 最短不足路径 |")
    lines.append("|---|---|---|---|---|---|")
    for f in p["fixture"]:
        a = f["analysis"]
        declared = Combo.from_dict(f["declared_budget"])
        uni = Combo.from_dict(a["universal_combo"])
        # The computed minimal requirement must be covered by the declared
        # grant vector (requirement <= declaration), and machine verification
        # has certified the minimal combo itself.
        sufficient = uni.le(declared) and a["universal_verified"] is True
        tr = next((t for t in p["traces"] if t["trace_id"].startswith(f"fixture-{f['case_id']}")), None)
        path_desc = f"{tr['expected_reason']} @ {tr['length_actions']} 动作" if tr and tr["expected_status"] == "failed" else "成功完成"
        en = f["enumeration"]
        match = en.get("matches_analyzer_any")
        lines.append(
            f"| {f['case_id']} | `{f['declared_budget'].get('once')}` | `{uni.once_map}` | "
            f"{'是 ✅' if sufficient else '否 ❌'} | any={match} | {path_desc} |"
        )
    lines.append("")
    lines.append("reference：两条并发 track `open x`、`use x` 都消费单次资源 x，`budget.x=1` → 最小需要 `x=2`，"
                 "最短不足路径在第 2 个 x 消费处 `once-exhausted`（2 个动作）。"
                 "boundary：`open x` 与 `use y` 是两项独立资源，`{x:1,y:1}` 恰好充分。"
                 "这正对应 fixture 的 exercise 标注。")
    lines.append("")

    # Scenario plans table
    lines.append("## 3. 四个必测场景 + 互斥角色专项")
    lines.append("")
    lines.append("| 计划 | 最小能力组合（反链/通用） | 机器验证 | 枚举复核 | 对应测试 |")
    lines.append("|---|---|---|---|---|")
    test_map = {
        "scenario-incomparable": "tests/test_incomparable.py",
        "scenario-concurrent-once": "tests/test_concurrent_once.py",
        "scenario-recovery-trap": "tests/test_recovery_scope.py",
        "scenario-unreachable": "tests/test_unreachable_cond.py",
        "scenario-mutex": "tests/test_mutex_roles.py",
        "scenario-mutex-deadlock": "tests/test_mutex_roles.py",
        "maint-synth-01": "tests/test_minimal_combos.py + 全部",
    }
    for e in p["plans"]:
        a = e["analysis"]
        mins = "<br>".join(f"`{_fmt_combo_dict(c)}`" for c in a["minimal_path_combos"]) or "（无可行组合）"
        uv = a["universal_verified"]
        blocked = [b["reason"] for b in a["blocked_candidates"]]
        ver = f"universal={uv}" + (f"；blocked={blocked}" if blocked else "")
        en = e.get("enumeration", {})
        if en.get("skipped"):
            em = "（跳过）"
        else:
            em = f"any={en.get('matches_analyzer_any')}, all={en.get('matches_analyzer_all')}"
        lines.append(f"| {e['plan_id']}<br>`{e['file']}` | {mins} | {ver} | {em} | {test_map.get(e['plan_id'], '')} |")
    lines.append("")
    lines.append("要点：")
    lines.append("- **不可比较组合**：`scenario-incomparable` 的 fast/full 两条可达条件路径分别需要 "
                 "`{once big×2, scope snapshot:edge1, role R_AUD}` 与 `{scope maint:db1, role R_OP}`，"
                 "二者互不包含（反链）；任何只授予其中一个组合的声明都会在另一个世界产生最短不足路径。")
    lines.append("- **并发重复消费**：`scenario-concurrent-once` 与 fixture reference、主计划 win 片段一致："
                 "同一单次资源被两个并发分支各消费一次，授予数必须 ≥2；BFS 给出长度 2 的最短拒绝轨迹。")
    lines.append("- **回收作用域**：`scenario-recovery-trap` 中回收动作的 `restore` 按 try 作用域记账。"
                 "见证轨迹 `recovery-trap__scoped-restore-noop-witness` 显示：兄弟分支 S 先消费 q、"
                 "F 自身消费被拒后，F 的回收归还 **0**（不会恢复 S 的消费）；"
                 "`recovery-trap__own-scope-refund-witness` 显示 F 自己先消费后失败时只归还本作用域的 1。"
                 "测试还以 `restore_policy=\"global\"` 作为不安全对照，证明无条件归还是错误的。")
    lines.append("- **条件路径不可达**：`scenario-unreachable` 与主计划的 tier 条件都因上下文固定矛盾而剪除 then 臂；"
                 "暴力枚举在同一具体世界下独立得到相同最小组合。")
    lines.append("- **互斥角色**：`scenario-mutex` 证明同组互斥角色在动作级租约下可通过交错串行化，一个凭据 each 即充分；"
                 "`scenario-mutex-deadlock` 证明长租约跨越并行片段时任何组合都不可调度（`role-busy`/`role-mutex`），"
                 "分析器将该候选标为 blocked 并产出冲突轨迹——这是计划结构缺陷而非能力不足。")
    lines.append("")

    # Traces
    lines.append("## 4. 可独立重放的最短不足路径（traces/）")
    lines.append("")
    lines.append("每个 trace JSON 自嵌计划、组合、上下文、决策键序列与期望事件；重放命令：")
    lines.append("")
    lines.append("```powershell")
    lines.append("python -m capcheck.cli replay traces/fixture-reference__budget-x1-double-consume.json")
    lines.append("```")
    lines.append("")
    lines.append("| trace | 类型 | 动作数 | 终止/见证 | 重放 |")
    lines.append("|---|---|---|---|---|")
    for t in p["traces"]:
        rep = "✅" if t["replay"]["ok"] else "❌"
        term = t["expected_status"] + (f"/{t['expected_reason']}" if t["expected_reason"] else "")
        lines.append(f"| [`{t['trace_id']}.json`]({t['file']}) | {t['kind']} | {t['length_actions']} | {term} | {rep} |")
    lines.append("")

    # Enumeration crosscheck detail
    lines.append("## 5. 小范围枚举组合复核")
    lines.append("")
    lines.append("枚举器对能力原子取笛卡尔网格（scope/role 在场 0/1；once 计数 0..全树静态上界），"
                 "逐组合用解释器做存在性调度判定，再取包含极小集，与符号分析的反链/通用组合比对。")
    lines.append("")
    lines.append("| 对象 | 网格组合数 | 截断 | 分析反链数 | 枚举极小(any) | 一致 |")
    lines.append("|---|---|---|---|---|---|")
    for f in p["fixture"]:
        en = f["enumeration"]
        a = f["analysis"]
        lines.append(f"| fixture:{f['case_id']} | {en['combos_tested']} | {en['truncated']} | "
                     f"{len(a['minimal_path_combos'])} | {len(en['minimal_any'])} | {en['matches_analyzer_any']} |")
    for e in p["plans"]:
        en = e.get("enumeration", {})
        if en.get("skipped"):
            continue
        a = e["analysis"]
        lines.append(f"| {e['plan_id']} | {en.get('combos_tested')} | {en.get('truncated')} | "
                     f"{len(a['minimal_path_combos'])} | {len(en.get('minimal_any', []))} | "
                     f"{en.get('matches_analyzer_any')} |")
    lines.append("")
    if inv["crosscheck_mismatches"]:
        lines.append("**不一致项**：")
        for m in inv["crosscheck_mismatches"]:
            lines.append(f"- {m}")
        lines.append("")

    # Scale
    lines.append("## 6. 规模样本：复用一段计划后的分析空间变化")
    lines.append("")
    sc = p.get("scale") or {}
    lines.append(f"复用段 `SEGMENT_BODY`（两个抽象动作：`SEG_OPEN` 需参数范围 `segopen:$obj` + 单次资源 `slot`，"
                 f"`SEG_ROLE` 需范围 `segrole:$obj` + 互斥角色 `R_SEG`），k=1..{sc.get('k_max')}，"
                 f"分别以顺序 `each` 与并发 `par` 复用；枚举复核只跑 k≤{sc.get('enum_k_max')}。")
    lines.append("")
    lines.append("| 复用方式 | k | 计划节点 | 路径数 | 最小 slot 需求 | 机器可达配置 | 动作转移 | 枚举组合数 | 枚举ms | 枚举一致 |")
    lines.append("|---|---|---|---|---|---|---|---|---|---|")
    for row in sc.get("rows", []):
        ms = row["machine_space"]
        en = row.get("enumeration") or {}
        slot = row["universal_combo"]["once"].get("slot", "-")
        lines.append(
            f"| {row['mode']} | {row['k']} | {row['plan_nodes']} | {row['symbolic_paths']} | {slot} | "
            f"{ms['configs']}{' (cap)' if ms.get('cap_hit') else ''} | {ms['transitions']} | "
            f"{en.get('combos_tested', '—')} | {en.get('enum_ms', '—')} | {en.get('matches', '—')} |"
        )
    lines.append("")
    lines.append(sc.get("interpretation", ""))
    lines.append("")

    # Reproduce
    lines.append("## 7. 独立重放与复现实验")
    lines.append("")
    lines.append("```powershell")
    lines.append("# 运行全部分析、生成 reports/ 与 traces/（Python 3.12，仅标准库）")
    lines.append("python run_demo.py")
    lines.append("")
    lines.append("# 或分步：")
    lines.append("python -m capcheck.cli all")
    lines.append("python -m capcheck.cli analyze plans/maintenance_plan.json")
    lines.append("python -m capcheck.cli enumerate plans/scenario_incomparable.json")
    lines.append("python -m capcheck.cli replay traces/recovery-trap__scoped-restore-noop-witness.json")
    lines.append("python -m capcheck.cli scale --k-max 8 --enum-k-max 4")
    lines.append("")
    lines.append("# 测试套件（含四个必测场景、枚举复核、重放、规模增长）")
    lines.append("python -m unittest discover -s tests -v")
    lines.append("```")
    lines.append("")
    lines.append("## 8. 语义边界")
    lines.append("")
    lines.append("- 所有动作/能力均为抽象编号与符号对象，不调用、不映射任何真实系统命令。")
    lines.append("- 上下文域与对象域是有限枚举；分析是对有限状态/路径空间的完备搜索（BFS/DFS 带 memo 与状态上限，"
                 "触顶会显式标记 `cap_hit`/`truncated`，不会静默当作充分）。")
    lines.append("- 充分性采用**存在调度**语义：并行片段只要存在一种合法交错使全部动作成功，组合即充分；"
                 "最短不足路径是 BFS 按动作深度找到的首个终端拒绝，决策键序列可逐键重放。")
    lines.append("- 标称最小组合按“所有声明动作首次执行即成功、不触发回收”计算（安全声明基准）；"
                 "回收语义在韧性模式与专门见证/测试中验证，且归还是作用域记账的。")
    lines.append("")
    return "\n".join(lines) + "\n"


def _declared_main(p: dict[str, Any]) -> dict[str, Any]:
    raw = load_plan(REPO_ROOT / "plans" / "maintenance_plan.json")
    return raw.declared.to_dict() if raw.declared else {}
