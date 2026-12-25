---
name: agenthub-project
description: 决定一件事要不要拆给多个 agent、拆成什么时使用，也用于多个 agent 各担一职完成一件事（用户说"发起多 agent 项目"、"让 codex 派几个 agent 分别负责…"、"一个写一个审"、"/agenthub-project …"）：教你选合作项目（默认由 AgentHub 编排独立 Codex 会话，可选跨平台）还是 Codex 小队（Codex 内部多个子 agent），怎么划分职责、写角色名单、发起、跟进和验收。
---

# 多 agent 分工：合作项目与 Codex 小队

通用规则（登记、传话、省 token）照 `agenthub-protocol`。这里只讲怎么分职责、怎么发起。

## 1. 先走拆分流程

第 0 到 4 步按顺序选派法：定下不拆或续跑就到此为止；定下要拆，接着做第 5 到 7 步。默认不拆：拆开主要换来独立视角、分权和省时间，本次实测里拆开都更费 token。

0. **用户指定了派法吗**？先看它能不能满足权限、平台和验收要求：能就照做，不能就说明原因并给出替代做法。用户没指定时走下面几步。
1. **是同一件事的下一轮吗**（返工、补一点）？先按 `agenthub-lead` 第 3、4 节检查范围和返工次数，再选入口：
   - 子 agent 在等你答复（`waiting_for_parent`）：`hub_continue`。
   - 状态为 `done` 的普通调用：符合续跑条件时 `hub_call` 带 `resume_call_id=<上一轮 call_id>`。带 `team`、不符合条件或上一轮失败、超时的，按 `agenthub-lead` 第 4 节处理。 独立审查和重审应另开只读会话。
   - 合作项目：审查不通过时 AgentHub 会自动返工，见本节末尾和第 3 节。
2. **一个 agent 能一次做完吗**？同时满足就用一个普通 `hub_call`，把几个相关的小问题写进同一个 `task`：
   - 一个平台、一种读写权限就够；
   - 要读的材料一个会话装得下（大约几十个文件、几万行以内）；
   - 30 分钟内能做完，改动附带的测试也由它自己跑；
   - 除主 agent 的例行验收外，不需要另设独立的审查角色。
3. **只是太大吗**（同一平台、同一权限的实现或测试，超过一次的量，例如要两小时的大功能）？按能单独验收的阶段拆成几个普通 `hub_call`：有依赖的串行，互不依赖且 `write_paths` 不重叠的可以并行。只是想快一点的几个小任务，合并成一个。大块的只读工作看第 4 步 d。
4. **拆的理由是下面哪一条**？同时命中几条时，a、b、c 优先于 d。对不上任何一条就回到第 2 步，不拆：

| 理由 | 用什么 | 例子 |
|---|---|---|
| a. 产出要由没参与过的人审，或要换平台互审 | 合作项目，审查角色写 `review_of`。需要每轮都先核对写入范围再返工的，改用普通 `hub_call` 依次派编程和审查 | Codex 写，另一只读 Codex 会话审 |
| b. 角色要不同权限：有的只读，有的写不同的文件 | 合作项目（小队全员共用组长权限，分不了） | 只读调研 + 限定范围的编程 |
| c. 有先后依赖，各角色需要独立的会话或权限 | 合作项目，写 `depends_on` | 只读调研后再交写入角色实现 |
| d. 几份互不重叠的大块只读工作，各自都要细读，合在一个会话里放不下或会严重拖慢 | 几个独立 `hub_call` 并行，由你汇总；想让 Codex 去重合并、少占你的上下文时用 Codex 小队 | 分模块审一个大仓库、并行分析几份长日志 |

5. **拆成几份**：通常 2 到 4 份。为了 a、b、c 必须分开的角色不因花费取消；为了 d 或第 3 步拆的，每份的工作量明显小于它的固定开销（见下面的账），且合并后仍满足第 2 步的容量和时间条件，才合并。两个会写文件的角色，`write_paths` 不重叠，或用 `depends_on` 排先后。
6. **写下来再发起**：在自己的笔记里写一行"拆分理由：第 x 步（或第 4 步 a~d），因为 …"，然后按第 2 节写每个角色。说不出理由就不拆。
7. **事后对账**：收尾时把这件事所有 `call_id` 的 `tokens` 加起来（小队调用的 `tokens` 已含成员，不要再加成员；`hub_costs` 按时间汇总，会混进别的任务，不用它对账）。有调用缺数就不做比较。为 d 或第 3 步拆开的，花费超过一个 agent 估计值的两倍，结果和耗时又没有明显改善，下次同类任务默认合并；合并后仍要满足第 2 步的容量和时间条件，因为装不下才拆的只调整每份的大小。

### 账是怎么算的

2026-12-19 用 Codex（gpt-6.3-astra medium）对同样三个读代码的小问题各测一次，数字去掉了命中缓存的部分，答案没有差别：一个 agent 全做约 1.7 万 token，三个独立调用约 4.0 万，三人小队约 6.8 万。大任务、别的模型或缓存情况不同时，比例会变。本次观察到多出来的部分是：

- **固定说明**：每个新会话先付一遍。单人调用共约 2.1 万，其中约 1.1 万命中了上一个会话的缓存，算进上面总数的约 1.0 万；小队组长开着派人功能，约 2.3 万，本次一次也没命中。
- **每个成员的开场**：首轮约 0.6 万没命中，主要是 Codex 给子 agent 重新声明的工具清单和角色说明。成员还继承了组长到派出那一刻的全部对话，这部分命中缓存，但每一轮都要重发。
- **重读**：每个成员自己又读了一遍要用的文件，各约 0.3 万到 1 万。
- **组长的额外轮次**：派人、等人、汇总都要多跑几轮请求，每轮重发整个上下文。本次组长 11 轮，单人 6 轮。
- **接着原会话做**：同日另测一次复审，接着原会话约 0.5 万，新开约 1.6 万。
- 命中缓存的部分没算进上述三种派法的总用量，但仍按较低的价格消耗额度，轮数越多越多。

### 两种多 agent 方式的区别

| | 合作项目 `hub_project_start` | Codex 小队 `hub_call(team=[…])` |
|---|---|---|
| 谁在编排 | AgentHub 按依赖推进 | Codex 组长自己派、自己等、自己汇总 |
| 平台 | 每个角色可以不同 | 全是 Codex |
| 写权限 | 每个角色单独审批，范围各自独立 | 全队共用组长的权限和 `write_paths`，**不能让某个角色只读** |
| 审查 | `review_of` 不通过自动返工一轮 | 组长自己处理，没有强制返工 |

- 两者可以套用：合作项目里平台为 `codex` 的角色可以再带 `team`。
- 项目里审查不通过会马上自动返工，编程和审查角色各自接着原会话做，接不上就自动新开。不会停下来等范围检查。要求每次核对完范围才能继续的任务，用普通 `hub_call` 一次一次派。

## 2. 划分职责

每个角色先写清四件事，写不出来就说明这个角色不该存在：

1. **负责什么**：一句话，只有一个动词（查、写、测、审）。
2. **不负责什么**：容易越界的地方写明，例如"审查者只提意见，不改文件"。
3. **交付什么**：结论、文件路径或检查命令的结果。
4. **依赖谁**：需要谁的结论才能开工；不需要就并行。

常用角色：

| 角色 | 推荐平台 | 读写 | 交付 |
|---|---|---|---|
| 调研 / 读代码 | `codex` | 只读 | 相关文件清单、现状、风险 |
| 编程 | `codex` | 写，限定 `write_paths` | 改动文件和测试结果 |
| 审查 | `codex`（另开会话） | 只读 | 问题清单和 `VERDICT` |
| 总结 / 文档草稿 | `codex` | 只读 | 给用户看的说明 |

- 角色数 2 到 4 个最好。合作项目最多 8 个，小队最多 6 个。
- 两个会写文件的角色，要么 `write_paths` 不重叠，要么用 `depends_on` 排出先后。
- 其他平台可按需显式配置，先通过 `hub_agents` 确认可调用。`claude` 只读角色默认不能运行命令，只能读代码。要测试证据，就在编程角色的完成标准里写明要跑的命令；主 agent 验收时自己再跑一遍。
- 写代码的人不审自己的代码。一个角色最多配一个审查者。
- 依赖某个被审角色的其它角色，会自动等审查通过后才开工，不用自己写这层依赖。

## 3. 发起合作项目

先用 `hub_project_preview(cwd, template="build_review", policy={})` 预览，不启动任务。自定义角色时改传 `roles`。发起项目时使用与预览相同的配置。传 `policy={}` 默认用 `balanced`、`medium`、上限 3，通常并行两个独立角色。角色依赖、额度和全局上限可能降低并发。省略 `policy` 保留旧的角色设置。

用户要求开启逐节点审查时，预览和启动均传 `policy={"node_review":true}`，可叠加下列调度字段。单个任务也可以只传一个执行角色。每个执行角色交付后，独立只读 Codex 提高一档推理强度进行审查，已达 xhigh 时保持同档。已有审查者必须是独立的 Codex 角色。执行者逐条选择采纳或拒绝并给理由，审查者根据修订和理由决定是否放行。最多审查两轮。用 `hub_project` 查看 `review_history` 及 `review_block`，不要靠人工接受、重试或修改验收标签绕过审查。开关默认关闭。

可选字段为 `mode`（`economy` / `balanced` / `performance`）、`complexity`（`simple` / `medium` / `complex`）、`max_concurrent`（1–5）、`priority`（跨项目优先级 1–9，大值优先，默认 5）、`token_budget`（0 不限）和 `reuse_session`（返工是否尝试复用会话）。

```
hub_project_start(
  caller_id=<你的 agent_id>,
  title="登录接口",
  goal="给后端加登录接口，错误码和现有接口一致",
  cwd="D:\\proj",
  policy={"mode":"balanced", "complexity":"medium", "max_concurrent":3},
  roles=[
    {"name": "scout",  "platform": "codex", "responsibility": "查清现有接口的写法",
     "task": "列出现有接口的文件、错误码约定和测试写法，给 路径:行号。"},
    {"name": "coder",  "platform": "codex", "responsibility": "实现登录接口并补测试",
     "task": "按 scout 的结论实现。完成标准：pytest tests/test_login.py 通过。",
     "depends_on": ["scout"], "write": true, "write_paths": ["src/api", "tests/test_login.py"]},
    {"name": "critic", "platform": "codex", "responsibility": "审查登录接口的改动",
     "task": "看逻辑、边界情况和安全问题，只提必须改的。", "review_of": "coder"}
  ])
```

- 不想自己写名单就传 `template`：`build_review`（编程、审查）、`research_build_review`（调研、编程、审查、总结）、`codex_squad`（一个 Codex 小队）。`template` 和 `roles` 只传一个。
- 上游角色的结论由 AgentHub 自动附给下游，`task` 里不用重复。角色看不到你的对话，其余背景要写全。
- 角色字段还有 `model`、`effort`、`timeout_min`、`team`。
- 用户也可以自己在控制台「合作项目」页发起，不需要主 agent。

跟进：

1. `hub_project(project_id, wait_sec=50)`，有角色状态变化就返回。不要更短间隔轮询。每次看到写角色的新 `call_id` 就记下来：返工或重试后它会换成新的，旧的查不全。
2. 写文件的角色会等用户在控制台批准。告诉用户去「待你决定」，不要重复发起。
3. 角色状态是 `waiting_for_parent`：用它的 `call_id` 调 `hub_continue(caller_id, call_id, reply)`。
4. 项目 `need_human` 时先检查预算暂停和逐节点审查。预算暂停需要在控制台提高预算。逐节点审查未放行时汇报审查意见及执行者回应，停止推进。仅在这两种情况都不适用时，旧流程可由用户决定后续操作。
   - 按用户意见再改一轮：`hub_project_retry(caller_id, project_id, note="<用户的意见>")`。
   - 接受现状继续：只能由用户在控制台「合作项目」页点，agent 不能替用户接受。
5. 有角色 `failed`：先看原因和写角色的范围检查结果，问题排除后 `hub_project_retry(caller_id, project_id)`，只重跑没完成的角色。不要了就 `hub_project_cancel(caller_id, project_id)`。
6. v0.7 服务重启后，先调 `hub_project_handoff(project_id)` 核对中断项目。汇报 recovery.keep、rerun、issues 和用量。确认恢复范围后，以原发起者身份调用 `hub_project_recover(caller_id, project_id, action, revision)`。使用本次预览的 revision，只选允许的 resume 或 redispatch。前者保留完成且核实的交付，后者额外重派过期项及受影响下游。旧预览失效时重新核对，不要盲目重试。
7. 并行写文件时，结果里可能出现 `scope_check: shared(N)`：有 N 个改动落在别的角色的写入范围里，平台分不清是谁改的。看 diff 确认。

## 4. 发起 Codex 小队

```
hub_call(caller_id, platform="codex", responsibility="多角度审查支付模块", cwd="D:\\proj",
  timeout_min=30,
  task="审查 src/pay。三个角色并行，全部完成后按严重程度合并，去掉重复的问题。",
  team=[
    {"name": "security", "responsibility": "只查安全问题：注入、越权、泄露"},
    {"name": "bugs",     "responsibility": "只查逻辑错误和边界情况", "effort": "xhigh"},
    {"name": "tests",    "responsibility": "只查测试缺口，列出该补的用例", "effort": "low",
     "instructions": "每个缺口写明 文件:函数 和应有的断言。"}
  ])
```

- `name` 用小写英文、数字、下划线，不能是 `default`、`worker`、`explorer`。
- `task` 写给组长：怎么分、并行还是有先后、最后怎么合并。角色自己的规矩写在 `responsibility` 和 `instructions`。
- 不填 `model`/`effort` 就沿用组长的设置。简单的查找用低强度，难的推理用高强度。
- AgentHub 会生成角色文件并只用于这次调用，不改用户的 Codex 配置。只有 `codex` 平台支持。
- 要写文件时，`write_paths` 管的是全队。在 `task` 里给每个角色指定不重叠的文件。

`hub_result` 会返回 `team`：每个角色的状态、模型、token 和结论摘要。

- `not_spawned`：组长没派这个角色。它的职责没人单独做过，不要当作已完成。
- `tokens_partial: true`：有子 agent 的用量没读到，总数偏低。

## 5. 如果你就是组长或其中一个角色

- **组长**（任务里有角色名单）：每个角色按指定的 `agent_type` 各派一个，等全部结束再汇总。不要替他们干活，也不要跳过角色。派不出来就在结论里写明。最后由你 `hub_done`。
- **小队成员**：只做自己的职责，不再派子 agent，不调用 `hub_*`，最终回复只写结论和文件路径。
- **合作项目的角色**：按任务开头的规则做，结束前 `hub_done`。
- **审查角色**：最后单独一行写 `VERDICT: pass` 或 `VERDICT: changes`。不写结论会让项目停下来等用户。

## 6. 验收

全部角色 `done` 不等于目标达成。主 agent 收尾时：

1. 对照 `goal` 逐条核对，读改动，自己跑一遍完成标准里的命令。
2. 看有没有 `scope_violations`、`scope_report`、`encoding_issues`、`not_spawned`。项目摘要里没有范围信息，要用写角色的 `call_id` 调 `hub_result` 看，返工和重试前的那几次也要看，漏掉的标明未核实。处理办法见 `agenthub-lead` 第 3 节。
3. 向用户汇报：每个角色做了什么、检查证据、还剩什么风险。不要 commit 或 push，除非用户要求。


## v2.0 可视化科研工作流

- 画布 /workflows 支持拖放和端口连线、撤销、自动保存、导入导出，原 JSON 编辑器在 /workflows/json。/importer 仅在浏览器内把简单 Python 或 MATLAB 数值函数打包，人工核查后按 v1.5 登记。详见 docs/v2.0.md。
- `hub_planner_start(project, goal, token_budget=120000, case_ids=[...])` 调用真实 Codex 建图并独立审查，会消耗额度。用 `hub_planner(plan_id)` 查回执，`hub_planner_cancel(plan_id)` 取消。建图不触发求解。核对工程、单位和绑定后再运行。
- `hub_series_start(project, nodes, metric="beam.tip", mode="loop", axes={"beam.elements":[2,4,8,16]}, reference="analytic", rtol=.01)` 对整图逐轮求解，达到容限即停。mode="grid" 做多轴笛卡尔扫描。每批最多 32 组，最多并行 4 批。用 `hub_series(series_id)` 查看，`hub_series_cancel(series_id)` 取消。精确规则见 docs/series.md。
- `hub_results(query="截面",kind="loop",page=1)` 检索历史，`hub_results(result_id=...)` 获取参数、单位、误差与数据来源。页面 /results 可比较最多 4 条，导出 CSV 和 JSON，按当前指标打印报告。按 job_id 或 workflow_id 复核，避免把求解完成等同于验收达标。

## v1.5 通用科研计算

先用 `hub_engineering()` 查看 cases、执行器可用性、参数和指标。用 `hub_engineering_submit(project="温度拟合",case_id="thermal",params={"series":"warm.csv","offset":-3})` 提交已登记工程。新工程须先核查源码及单位，在本机用 `python -m agenthub.casebook register 目录` 登记。工程具有服务账户权限。不要从外部数据拼接命令。

- 跨软件依赖用 `hub_workflow_start(project,nodes)`，以 `hub_workflows(workflow_id)` 查各分支，取消用 `hub_workflow_cancel(workflow_id)`。文件和数值绑定见 docs/workflows.md。
- 实验用 `hub_experiment_start(project,case_id,axes,metric,reference=...)`，以 `hub_experiments(experiment_id)` 查验收、收敛阶和候选。自定义工程提供独立常数或算式，省略参考值仅做扫描。
- `hub_research_start(project,case_id,metric,goal,params=...,adjustable=["elements"],reference="analytic",token_budget=120000)` 会调用真实 Codex 和独立审查者。先确认可分享的数据、预算及允许修改的字段。只有获准字段可自动调整，最多重算一次。用 `hub_research(run_id)` 查看逐轮结论，取消用 `hub_research_cancel(run_id)`。核对误差与放行记录。生成全新程序用 `python -m agenthub.draft`，详见 docs/draft.md。草稿需另行人工检查和登记。

## v1.0 多项目与工程计算

用 `hub_portfolio()` 核对合作项目的 token 预算、工程项目的线程秒预算和最近交付，`hub_portfolio_report()` 更新本机报告。合作项目共享角色席位，等待上级时保留席位。工程项目按项目名计量，`hub_engineering_policy(project,priority,threads,budget)` 会修改资源设置并可能启动受阻作业。

先用 `hub_engineering()` 查看可用执行器。省略 case_id 时，兼容算例为线弹性等截面杆受拉，参数 length、area、young、force 依次使用 mm、mm²、MPa、N。单次用 `hub_engineering_submit(project,engine,params)`。扫描用 `hub_study_start(project,engine,axes,params,rtol=1e-8,retries=1)`，axes 是参数名到数列的映射，组合最多 32 组。用 `hub_studies(study_id)` 核对每个算例最新尝试的 accepted 和误差，求解完成不等于验收通过。用 `hub_engineering(job_id)` 读日志，`hub_engineering_cancel(job_id)` 取消。服务中断后先检查残留进程，按需 `hub_engineering_retry(job_id)`，每例含重试最多三次。

## v0.7 长期项目交接

- 在每个写角色的 artifacts 数组中声明验收文件。路径相对于工作目录，最多 10 个普通文件，每个不超过 16 MiB。write_paths 仍单独指定。未声明的写入成果无法在重启后直接复用。
- 用 `hub_handoffs(root, head)` 按仓库及提交筛选合作项目。核对 `hub_project_handoff(project_id)` 中的当前仓库、提交和文件状态，不能把 stale、missing 或 unverified 视为已证实的现状。
- 发起者可用 `hub_project_record(caller_id, project_id, kind, summary, reason, artifacts)` 追加 decision 或 handoff，决策须说明依据。只记录结论和可复核证据，不记录秘密或完整任务。主控的项目笔记仍按协议维护。
