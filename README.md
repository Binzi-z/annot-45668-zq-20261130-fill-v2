# 低权限运行说明的符号化最小能力核验（capcheck）

题面见 [`task/PROMPT.txt`](task/PROMPT.txt)，种子数据与输入检查见 [`fixture.json`](fixture.json)
与 [`tests/test_fixture.py`](tests/test_fixture.py)（原样保留，未改动）。

本仓库用 **Windows Python 3.12（仅标准库）** 实现了一套符号化最小能力核验工具：
对一份小型清单语言中的**合成维护计划**（动作均为抽象编号，不映射任何真实系统命令），
计算解释/跑完计划所需的**所有最小能力组合**，并用 BFS 给出**最短不足路径**，
每条路径都导出为**自嵌计划、可独立重放**的 trace JSON。

## 一句话结论

- 主计划 [`plans/maintenance_plan.json`](plans/maintenance_plan.json) 的声明组合
  与其**覆盖所有条件世界的唯一通用最小组合**完全一致，并经解释器在 `mode=full/fast`
  两个世界验证可跑完：
  `scope{open:x, maint:db1, maint:db2, snapshot:edge1, close:db1, close:db2, close:x}`
  `role{R_OP, R_AUD, R_LOCK}` `once{win=2, big=2}`。
- 两条可达条件路径各自的最小组合构成**不可比较反链**
  （full 臂多 `maint:db2`/`R_OP` 路径；fast 臂多 `snapshot:edge1`/`R_AUD`/`big×2`）。
- `tier==gold` 条件臂因上下文固定为 `silver` **静态不可达**，其
  `audit:gold / R_GOLD / gold-token×3` 组合被正确剪除。
- 种子 `fixture.json` 的 `reference`（两并发 track 共用单次资源 `x`，预算 `x:1`）
  最小需要 `x=2`，最短不足路径 2 个动作、`once-exhausted`；
  `boundary`（`x`、`y` 两项独立资源，预算 `{x:1,y:1}`）充分。
- 12 条 trace 全部重放成功；6 个场景计划 + 2 个 fixture 用例 + 主计划 147,456 个
  组合的笛卡尔枚举复核与符号分析**全部一致、0 不一致**。

完整数字与表格见 [`reports/summary.md`](reports/summary.md) 与
[`reports/analysis.json`](reports/analysis.json)；规模实验见
[`reports/scale_results.json`](reports/scale_results.json)。

## 能力模型（三类抽象能力）

| 能力 | 形式 | 语义 |
|---|---|---|
| 参数化对象范围 | `scope(verb, object)`，`(verb,"*")` 为通配 | 可复用授权；动作要求的 `$param` 由 `each`/`bind` 绑定到有限对象域 |
| 单次资源 | `once(resource, n)` | 消耗型令牌；动作执行时扣减并按 try 作用域记账；回收只能归还本作用域未归还的消费 |
| 互斥角色 | `role(id)` + `mutex_groups` | 凭据 + 运行时排他租约；同组角色不可同时持有；动作级隐式租约可被调度串行化，显式长租约可跨越并行片段（可造成结构性死锁） |

组合偏序 `C ≤ D`：`C` 的每个 scope/role 都被 `D` 覆盖、每个 once 计数不超过 `D`。
最小充分组合即该偏序下的包含极小反链；跨**替代路径**取最小上界（once 取 max），
跨**并行/顺序同时需求**取和。

## 计划语言（JSON 节点）

`do`（抽象动作，目录在 `actions`，声明 `requires` 与 `effects`）、
`seq`、`par`（并发分支，搜索所有交错）、
`cond{if,then,else}`（谓词 `eq/ne/in`，上下文为有限值域）、
`try{body,recover}`（失败回收，作用域记账）、
`each{var,over,body}`（参数化复用）、
`bind{bind,node}`（给复用段绑定参数）。

## 目录结构

```
capcheck/            # 核验包（纯 stdlib）
  model.py           # Combo 偏序、Demand、Plan 装载/校验、fixture 适配器
  machine.py         # 不可变栈式解释器、作用域回收、互斥锁、BFS 最短路径、脚本重放
  analyze.py         # 符号上下文值集路径枚举 + 不可达臂剪除 + 最小反链/通用组合 + 机器验证
  enumerate.py      # 小范围笛卡尔枚举 oracle + 与符号分析交叉复核
  traces.py          # trace 文档生成与独立重放
  scale.py           # 复用一段计划的规模/空间增长实验
  report.py          # 流水线：analysis.json + summary.md
  cli.py             # all / analyze / enumerate / replay / scale
plans/               # 主计划 + 6 个专项场景计划
tests/               # 39 个 unittest（含原样保留的 test_fixture.py）
traces/              # 12 条自嵌计划的最短不足/见证/成功 trace（可重放）
reports/             # summary.md / analysis.json / scale_results.json（生成产物）
run_demo.py          # 一键流水线入口
scripts/run_checks.ps1  # Windows PowerShell：流水线 + 全部测试（自动定位 Python）
```

## 运行方式（Windows Python 3.12）

```powershell
# 一键：生成 reports/ 与 traces/，重放全部 trace（约 25s，含主计划 14.7 万组合枚举）
python run_demo.py

# 或者用 PowerShell 脚本（流水线 + 测试）
./scripts/run_checks.ps1

# 分步命令
python -m capcheck.cli all
python -m capcheck.cli analyze plans/maintenance_plan.json
python -m capcheck.cli enumerate plans/scenario_incomparable.json --crosscheck
python -m capcheck.cli replay traces/fixture-reference__budget-x1-double-consume.json
python -m capcheck.cli scale --k-max 8 --enum-k-max 4

# 测试套件（39 个用例）
python -m unittest discover -s tests -v
```

本机实测解释器：`D:\python\python3.12.0\python.exe`（Python 3.12.1）。
仅使用 Python 标准库，无需安装任何依赖。

## 测试与题面四个要求的对应

| 题面要求 | 测试 | 关键证据 |
|---|---|---|
| 不同资源组合不可比较 | `tests/test_minimal_combos.py::IncomparableCombinationsTest` | fast/full 两反链成员互不为 `≤`；枚举 48 网格一致 |
| 一次性能力在两个并发分支重复消费 | `tests/test_concurrent_once.py`、`tests/test_fixture_adapter.py` | `q=1` → BFS 2 动作 `once-exhausted`；最小 `q=2`；fixture reference 同构 |
| 回收作用域 | `tests/test_recovery_scope.py` | 兄弟已消费时本分支回收归还 0；只归还本 try 自有消费；`global` 不安全对照会错误归还兄弟令牌 |
| 条件路径不可达 | `tests/test_unreachable_cond.py`、主计划测试 | 矛盾 guard 臂被记录并剪除；枚举独立得到相同组合 |
| 互斥角色（附加专项） | `tests/test_mutex_roles.py` | 可串行化场景 1 凭据 each 充分；长租约跨并行的死锁计划任何组合都不可调度 |
| 可独立重放 | `tests/test_replay.py` | 12 条 trace 全部重放一致；CLI 子进程重放；篡改决策键报错 |
| 小范围枚举复核 | `tests/test_minimal_combos.py` 等 | 全部 `scenario_*.json` + fixture + 主计划全网格与符号分析一致 |
| 规模空间变化 | `tests/test_scale.py` | 顺序复用配置空间线性（k=8 时 17）；并发复用组合增长（k=8 时 34,993 配置 / 180,800 转移）；枚举网格 `2^(2k+1)*(k+1)` |

## 语义边界

- 所有动作/能力均为抽象符号，不调用、不映射真实系统命令。
- 上下文与对象域有限；搜索是带 memo 与状态上限的完备有限搜索，触顶显式标记
  `cap_hit`/`truncated`，不会把超限当作充分。
- 充分性为**存在调度**语义：并行片段只要存在一种合法交错即可跑完；最短不足路径是
  BFS 按动作深度找到的首个终端拒绝，trace 记录完整决策键序列供逐键重放。
- 标称最小组合以“所有声明动作首次成功、不触发回收”为证明基准；回收的作用域记账
  在韧性模式与专门见证/测试中单独验证。
