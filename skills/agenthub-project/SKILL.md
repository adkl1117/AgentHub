---
name: agenthub-project
description: 需要多个 agent 各担一职完成一件事时使用（用户说"发起多 agent 项目"、"让 codex 派几个 agent 分别负责…"、"一个写一个审"、"/agenthub-project …"）：教你选合作项目（跨平台，AgentHub 编排）还是 Codex 小队（Codex 内部多个子 agent），怎么划分职责、写角色名单、发起、跟进和验收。
---

# 多 agent 分工：合作项目与 Codex 小队

通用规则（登记、传话、省 token）照 `agenthub-protocol`。这里只讲怎么分职责、怎么发起。

## 1. 先选方式

| | 合作项目 `hub_project_start` | Codex 小队 `hub_call(team=[…])` |
|---|---|---|
| 谁在编排 | AgentHub 按依赖推进 | Codex 组长自己派、自己等、自己汇总 |
| 平台 | 每个角色可以不同 | 全是 Codex |
| 写权限 | 每个角色单独审批，范围各自独立 | 全队共用组长的权限和 `write_paths`，**不能让某个角色只读** |
| 审查 | `review_of` 不通过自动返工一轮 | 组长自己处理，没有强制返工 |
| 适合 | 要换平台互审、有先后依赖、写文件要分权 | 并行读代码、多角度审查、跑测试、分析日志 |

- 只有一件事、一个人能做完：用普通 `hub_call`，不要组队。
- 多派一个 agent 就多付一遍开销。同样三个读代码的小问题，2026-12-19 实测（Codex，去掉缓存命中）：一个 agent 全做约 1.7 万 token，拆成三个独立调用约 4.0 万，三人小队约 6.8 万，答案没有差别。
- 钱花在哪：每个新会话要先付约 1.1 万的固定说明；小队组长因为带着派人功能，这部分约 2.3 万且用不上缓存，每个成员再加约 1.2 万起；各自还要重读同样的文件，组长派人、等人、汇总也各算一次请求。
- 值得拆的情况：各部分要读的内容多且互不重叠、需要没参与过的人来审、需要换平台，或者用户明确要求。只是想快一点，小任务不值得。
- 两者可以套用：合作项目里平台为 `codex` 的角色可以再带 `team`。
- 项目里审查不通过会马上自动返工，编程和审查角色各自接着原会话做，接不上就自动新开。不会停下来等范围检查。要求每次核对完范围才能继续的任务，用普通 `hub_call` 一次一次派。
- 用户说"让 codex 发起多个 agent"就用 Codex 小队；说"几个工具一起做"就用合作项目。

## 2. 划分职责

每个角色先写清四件事，写不出来就说明这个角色不该存在：

1. **负责什么**：一句话，只有一个动词（查、写、测、审）。
2. **不负责什么**：容易越界的地方写明，例如"审查者只提意见，不改文件"。
3. **交付什么**：结论、文件路径或检查命令的结果。
4. **依赖谁**：需要谁的结论才能开工；不需要就并行。

常用角色：

| 角色 | 推荐平台 | 读写 | 交付 |
|---|---|---|---|
| 调研 / 读代码 | `codex-deepseek`，`antigravity` 在线时也可以 | 只读 | 相关文件清单、现状、风险 |
| 编程 | `codex` | 写，限定 `write_paths` | 改动文件和测试结果 |
| 审查 | `claude`（和写代码的不同平台） | 只读 | 问题清单和 `VERDICT` |
| 总结 / 文档草稿 | `codex-deepseek` | 只读 | 给用户看的说明 |

- 角色数 2 到 4 个最好。合作项目最多 8 个，小队最多 6 个。
- 两个会写文件的角色，要么 `write_paths` 不重叠，要么用 `depends_on` 排出先后。
- `claude` 只读角色默认不能运行命令，只能读代码。要测试证据，就在编程角色的完成标准里写明要跑的命令；主 agent 验收时自己再跑一遍。
- 写代码的人不审自己的代码。一个角色最多配一个审查者。
- 依赖某个被审角色的其它角色，会自动等审查通过后才开工，不用自己写这层依赖。

## 3. 发起合作项目

```
hub_project_start(
  caller_id=<你的 agent_id>,
  title="登录接口",
  goal="给后端加登录接口，错误码和现有接口一致",
  cwd="D:\\proj",
  roles=[
    {"name": "scout",  "platform": "codex-deepseek", "responsibility": "查清现有接口的写法",
     "task": "列出现有接口的文件、错误码约定和测试写法，给 路径:行号。"},
    {"name": "coder",  "platform": "codex", "responsibility": "实现登录接口并补测试",
     "task": "按 scout 的结论实现。完成标准：pytest tests/test_login.py 通过。",
     "depends_on": ["scout"], "write": true, "write_paths": ["src/api", "tests/test_login.py"]},
    {"name": "critic", "platform": "claude", "responsibility": "审查登录接口的改动",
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
4. 项目 `need_human`：审查返工一轮后仍不通过，或审查者没给结论。把意见汇报给用户，由用户决定：
   - 按用户意见再改一轮：`hub_project_retry(caller_id, project_id, note="<用户的意见>")`。
   - 接受现状继续：只能由用户在控制台「合作项目」页点，agent 不能替用户接受。
5. 有角色 `failed`：先看原因和写角色的范围检查结果，问题排除后 `hub_project_retry(caller_id, project_id)`，只重跑没完成的角色。不要了就 `hub_project_cancel(caller_id, project_id)`。
6. 服务重启后项目会变成 `interrupted`，不会自动重跑，需要 `hub_project_retry`。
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
