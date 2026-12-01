# 合成维护计划的符号化最小能力核验报告

- 生成时间(UTC)：2026-12-01T17:06:06.359184+00:00
- 运行环境：Windows + Python 3.12.1（`D:\python\python3.12.0\python.exe`）
- 流水线耗时：22.3s
- 总体不变量：**全部通过 ✅** （12 条痕迹全部可重放=True；枚举复核不一致数=0）

题面要求：发布前安全组证明一份**合成**维护计划能在声明的最小能力下跑完。动作是小型清单语言中的抽象编号，能力只有三类——参数化对象范围 `scope(verb,object)`、单次资源 `once(resource,count)`、互斥角色 `role`（含 mutex group）；不映射任何真实系统命令。计划含条件分支、并行片段与失败回收；成功分支可能已消费能力，失败分支的回收不得无条件恢复它。

## 1. 主计划结论（plans/maintenance_plan.json）

主计划在 `mode∈{full,fast}` 两个可达上下文世界、`tier=silver` 固定下：

- 可达控制路径数：2；静态不可达条件臂：1 个（`tier==gold` 的 then 臂，其 `audit:gold / R_GOLD / gold-token×3` 组合被剪除）。
- **路径最小能力组合（反链，成员两两不可比较）**：
  - `scope{close:db1,close:db2,close:x,maint:db1,maint:db2,open:x} role{R_LOCK,R_OP} once{win=2}`
  - `scope{close:db1,close:db2,close:x,maint:db1,open:x,snapshot:edge1} role{R_AUD,R_LOCK,R_OP} once{big=2,win=2}`
- **覆盖所有条件世界的唯一通用最小组合（声明值）**：`scope{close:db1,close:db2,close:x,maint:db1,maint:db2,open:x,snapshot:edge1} role{R_AUD,R_LOCK,R_OP} once{big=2,win=2}`
- 声明组合 `declared` 与通用最小组合一致 ✅；机器在所有世界名义执行验证：`universal_verified=True`。
- 两个反链成员分别在各自世界通过解释器调度验证：verified_minimal=2。
- 全量小范围枚举复核：网格 147456 个组合（grid=[2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 3, 4, 3]），any-world 一致=True，all-world 一致=True，耗时 13323.9 ms。

## 2. 种子 fixture 复核（fixture.json）

`tracks` 是并发 track，每条 `[verb, object]` 是一个抽象动作；对象名即单次资源，`budget` 是声明授予量；`recovery` 动词合成为 try/recover。

| case | 声明 budget | 分析得到的最小 once | 声明是否充分 | 枚举复核 | 最短不足路径 |
|---|---|---|---|---|---|
| reference | `{'x': 1}` | `{'x': 2}` | 否 ❌ | any=True | once-exhausted @ 2 动作 |
| boundary | `{'x': 1, 'y': 1}` | `{'x': 1, 'y': 1}` | 是 ✅ | any=True | 成功完成 |

reference：两条并发 track `open x`、`use x` 都消费单次资源 x，`budget.x=1` → 最小需要 `x=2`，最短不足路径在第 2 个 x 消费处 `once-exhausted`（2 个动作）。boundary：`open x` 与 `use y` 是两项独立资源，`{x:1,y:1}` 恰好充分。这正对应 fixture 的 exercise 标注。

## 3. 四个必测场景 + 互斥角色专项

| 计划 | 最小能力组合（反链/通用） | 机器验证 | 枚举复核 | 对应测试 |
|---|---|---|---|---|
| maint-synth-01<br>`plans\maintenance_plan.json` | `scope{close:db1,close:db2,close:x,maint:db1,maint:db2,open:x} role{R_LOCK,R_OP} once{win=2}`<br>`scope{close:db1,close:db2,close:x,maint:db1,open:x,snapshot:edge1} role{R_AUD,R_LOCK,R_OP} once{big=2,win=2}` | universal=True | any=True, all=True | tests/test_minimal_combos.py + 全部 |
| scenario-concurrent-once<br>`plans\scenario_concurrent_once.json` | `once{q=2}` | universal=True | any=True, all=True | tests/test_concurrent_once.py |
| scenario-incomparable<br>`plans\scenario_incomparable.json` | `scope{maint:db1} role{R_OP}`<br>`scope{snapshot:edge1} role{R_AUD} once{big=2}` | universal=True | any=True, all=True | tests/test_incomparable.py |
| scenario-mutex<br>`plans\scenario_mutex.json` | `scope{use:a,use:b} role{R_AUD,R_OP}` | universal=True | any=True, all=True | tests/test_mutex_roles.py |
| scenario-mutex-deadlock<br>`plans\scenario_mutex_deadlock.json` | `role{R_AUD,R_OP}` | universal=False；blocked=['role-busy'] | any=True, all=True | tests/test_mutex_roles.py |
| scenario-recovery-trap<br>`plans\scenario_recovery_trap.json` | `scope{lock:f} once{q=2}` | universal=True | any=True, all=True | tests/test_recovery_scope.py |
| scenario-unreachable<br>`plans\scenario_unreachable.json` | `scope{close:silver,maint:silver}` | universal=True | any=True, all=True | tests/test_unreachable_cond.py |

要点：
- **不可比较组合**：`scenario-incomparable` 的 fast/full 两条可达条件路径分别需要 `{once big×2, scope snapshot:edge1, role R_AUD}` 与 `{scope maint:db1, role R_OP}`，二者互不包含（反链）；任何只授予其中一个组合的声明都会在另一个世界产生最短不足路径。
- **并发重复消费**：`scenario-concurrent-once` 与 fixture reference、主计划 win 片段一致：同一单次资源被两个并发分支各消费一次，授予数必须 ≥2；BFS 给出长度 2 的最短拒绝轨迹。
- **回收作用域**：`scenario-recovery-trap` 中回收动作的 `restore` 按 try 作用域记账。见证轨迹 `recovery-trap__scoped-restore-noop-witness` 显示：兄弟分支 S 先消费 q、F 自身消费被拒后，F 的回收归还 **0**（不会恢复 S 的消费）；`recovery-trap__own-scope-refund-witness` 显示 F 自己先消费后失败时只归还本作用域的 1。测试还以 `restore_policy="global"` 作为不安全对照，证明无条件归还是错误的。
- **条件路径不可达**：`scenario-unreachable` 与主计划的 tier 条件都因上下文固定矛盾而剪除 then 臂；暴力枚举在同一具体世界下独立得到相同最小组合。
- **互斥角色**：`scenario-mutex` 证明同组互斥角色在动作级租约下可通过交错串行化，一个凭据 each 即充分；`scenario-mutex-deadlock` 证明长租约跨越并行片段时任何组合都不可调度（`role-busy`/`role-mutex`），分析器将该候选标为 blocked 并产出冲突轨迹——这是计划结构缺陷而非能力不足。

## 4. 可独立重放的最短不足路径（traces/）

每个 trace JSON 自嵌计划、组合、上下文、决策键序列与期望事件；重放命令：

```powershell
python -m capcheck.cli replay traces/fixture-reference__budget-x1-double-consume.json
```

| trace | 类型 | 动作数 | 终止/见证 | 重放 |
|---|---|---|---|---|
| [`fixture-reference__budget-x1-double-consume.json`](traces/fixture-reference__budget-x1-double-consume.json) | shortest-failure | 2 | failed/once-exhausted | ✅ |
| [`fixture-boundary__budget-x1-y1-success.json`](traces/fixture-boundary__budget-x1-y1-success.json) | success | 2 | completed | ✅ |
| [`main-declared__full-world-success.json`](traces/main-declared__full-world-success.json) | success | 13 | completed | ✅ |
| [`main-win1__concurrent-double-consume.json`](traces/main-win1__concurrent-double-consume.json) | shortest-failure | 6 | failed/once-exhausted | ✅ |
| [`main-empty__missing-scope.json`](traces/main-empty__missing-scope.json) | shortest-failure | 1 | failed/missing-scope | ✅ |
| [`incomparable__fast-combo-under-full-world.json`](traces/incomparable__fast-combo-under-full-world.json) | shortest-failure | 1 | failed/missing-scope | ✅ |
| [`recovery-trap__nominal-shortest.json`](traces/recovery-trap__nominal-shortest.json) | shortest-failure | 2 | failed/once-exhausted | ✅ |
| [`recovery-trap__scoped-restore-noop-witness.json`](traces/recovery-trap__scoped-restore-noop-witness.json) | witness | 3 | witness | ✅ |
| [`recovery-trap__own-scope-refund-witness.json`](traces/recovery-trap__own-scope-refund-witness.json) | witness | 3 | witness | ✅ |
| [`unreachable-cond__empty-combo-shortest.json`](traces/unreachable-cond__empty-combo-shortest.json) | shortest-failure | 1 | failed/missing-scope | ✅ |
| [`mutex__missing-role-shortest.json`](traces/mutex__missing-role-shortest.json) | shortest-failure | 1 | failed/missing-role | ✅ |
| [`mutex-deadlock__role-conflict-path.json`](traces/mutex-deadlock__role-conflict-path.json) | shortest-failure | 2 | failed/role-busy | ✅ |

## 5. 小范围枚举组合复核

枚举器对能力原子取笛卡尔网格（scope/role 在场 0/1；once 计数 0..全树静态上界），逐组合用解释器做存在性调度判定，再取包含极小集，与符号分析的反链/通用组合比对。

| 对象 | 网格组合数 | 截断 | 分析反链数 | 枚举极小(any) | 一致 |
|---|---|---|---|---|---|
| fixture:reference | 3 | False | 1 | 1 | True |
| fixture:boundary | 4 | False | 1 | 1 | True |
| maint-synth-01 | 147456 | False | 2 | 2 | True |
| scenario-concurrent-once | 3 | False | 1 | 1 | True |
| scenario-incomparable | 48 | False | 2 | 2 | True |
| scenario-mutex | 16 | False | 1 | 1 | True |
| scenario-mutex-deadlock | 4 | False | 1 | 0 | True |
| scenario-recovery-trap | 6 | False | 1 | 1 | True |
| scenario-unreachable | 64 | False | 1 | 1 | True |

## 6. 规模样本：复用一段计划后的分析空间变化

复用段 `SEGMENT_BODY`（两个抽象动作：`SEG_OPEN` 需参数范围 `segopen:$obj` + 单次资源 `slot`，`SEG_ROLE` 需范围 `segrole:$obj` + 互斥角色 `R_SEG`），k=1..8，分别以顺序 `each` 与并发 `par` 复用；枚举复核只跑 k≤4。

| 复用方式 | k | 计划节点 | 路径数 | 最小 slot 需求 | 机器可达配置 | 动作转移 | 枚举组合数 | 枚举ms | 枚举一致 |
|---|---|---|---|---|---|---|---|---|---|
| each | 1 | 4 | 1 | 1 | 3 | 2 | 16 | 0.6 | True |
| each | 2 | 4 | 1 | 2 | 5 | 4 | 96 | 3.19 | True |
| each | 3 | 4 | 1 | 3 | 7 | 6 | 512 | 18.49 | True |
| each | 4 | 4 | 1 | 4 | 9 | 8 | 2560 | 100.02 | True |
| each | 5 | 4 | 1 | 5 | 11 | 10 | — | — | — |
| each | 6 | 4 | 1 | 6 | 13 | 12 | — | — | — |
| each | 7 | 4 | 1 | 7 | 15 | 14 | — | — | — |
| each | 8 | 4 | 1 | 8 | 17 | 16 | — | — | — |
| par | 1 | 5 | 1 | 1 | 3 | 2 | 16 | 0.65 | True |
| par | 2 | 9 | 1 | 2 | 13 | 16 | 96 | 8.87 | True |
| par | 3 | 13 | 1 | 3 | 55 | 102 | 512 | 100.52 | True |
| par | 4 | 17 | 1 | 4 | 217 | 544 | 2560 | 1254.74 | True |
| par | 5 | 21 | 1 | 5 | 811 | 2570 | — | — | — |
| par | 6 | 25 | 1 | 6 | 2917 | 11184 | — | — | — |
| par | 7 | 29 | 1 | 7 | 10207 | 45934 | — | — | — |
| par | 8 | 33 | 1 | 8 | 34993 | 180800 | — | — | — |

each(顺序复用) 的机器配置空间随 k 近似线性；par(并发复用) 因分支交错呈组合增长。枚举网格 = 2^(2k+1) 个 scope/role 在场组合 × (k+1) 个 slot 计数，随 k 指数膨胀，因此交叉枚举只在小 k 运行。

## 7. 独立重放与复现实验

```powershell
# 运行全部分析、生成 reports/ 与 traces/（Python 3.12，仅标准库）
python run_demo.py

# 或分步：
python -m capcheck.cli all
python -m capcheck.cli analyze plans/maintenance_plan.json
python -m capcheck.cli enumerate plans/scenario_incomparable.json
python -m capcheck.cli replay traces/recovery-trap__scoped-restore-noop-witness.json
python -m capcheck.cli scale --k-max 8 --enum-k-max 4

# 测试套件（含四个必测场景、枚举复核、重放、规模增长）
python -m unittest discover -s tests -v
```

## 8. 语义边界

- 所有动作/能力均为抽象编号与符号对象，不调用、不映射任何真实系统命令。
- 上下文域与对象域是有限枚举；分析是对有限状态/路径空间的完备搜索（BFS/DFS 带 memo 与状态上限，触顶会显式标记 `cap_hit`/`truncated`，不会静默当作充分）。
- 充分性采用**存在调度**语义：并行片段只要存在一种合法交错使全部动作成功，组合即充分；最短不足路径是 BFS 按动作深度找到的首个终端拒绝，决策键序列可逐键重放。
- 标称最小组合按“所有声明动作首次执行即成功、不触发回收”计算（安全声明基准）；回收语义在韧性模式与专门见证/测试中验证，且归还是作用域记账的。

