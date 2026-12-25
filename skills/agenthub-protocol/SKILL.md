---
name: agenthub-protocol
description: 通过 AgentHub（MCP 工具 hub_*）和其他 coding agent（默认 Codex，可选 Claude Code、DeepSeek、Antigravity）协作时使用：如何登记、派活、传话、汇报和做记录，并尽量少花 token。给主 agent 用；由 AgentHub 派出的子 agent 按任务开头的规则做，不用读。
---

# AgentHub 沟通准则

AgentHub 负责传话、调度、工单和验收，保存角色、任务摘要、用时、用量、验收意见和工单记录。
消息正文读后删除，完整输出首次取走后清空。结论和可复核的证据由各 agent 自己记录。不要把敏感信息写入摘要、验收意见或日志。

## 1. 角色

- **主 agent**：直接和用户对话的那个。负责目标、拆分任务、派活、合并结果，最后向用户汇报。
- **子 agent**：由 `hub_call` 启动，只做一件有边界的事，做完就结束。要守的规则 AgentHub 已写在任务开头，不用再读本文件，任务里也不要叫它读。
  任务开头的 `[AgentHub]` 行会给出你的 `agent_id` 和上级 id。
- 子 agent 原则上自己完成，不再往下派活。确实需要时可以再派一层，平台最多允许 2 层。
- **小队成员**：Codex 组长按角色名单在内部派出的子 agent。由 AgentHub 自动登记，自己不调用 `hub_*`，结论直接交给组长。

## 2. 生命周期

| 时机 | 主 agent | 子 agent |
|---|---|---|
| 开始 | `hub_register(platform, responsibility)`，记住返回的 `agent_id` | 不用登记，直接用任务里给的 `agent_id` |
| 状态变化 | `hub_status(agent_id, working/waiting/idle, note)` | 同左，只在阶段变化时更新 |
| 有问题 | 问用户 | 一般的话 `hub_send(agent_id, "parent", ...)`；要上级确认/审核才能继续时用 `hub_ask(agent_id, question)`，不要 hub_send 后空等 |
| 结束 | `hub_status(agent_id, "done")` | `hub_done(agent_id, summary)`，最终回复只写结论 |

知道自己的模型或思考强度时，可在 `hub_register` 填写 `model` 或 `effort`。

`platform` 默认选 `codex`。按项目需要可明确指定 `claude`、`codex-deepseek` 或 `antigravity`。
派发前用 `hub_agents` 核对 `callable_platforms`。调用 `antigravity` 需要 Antigravity 开着且桥接在线。
调 antigravity 时可加 `model`：`flash_lite`、`flash`（默认）、`pro`，或 Antigravity 里的具体模型名（例如 `gemini-4-hydrogen-xhigh`；写 `hydrogen xhigh` 会自动补全成它）。模型名不存在时 Antigravity 会改用 flash。
用 Codex 做调研、编程和独立只读审查。模型和推理强度由本机配置、项目策略或显式参数决定。主控流程见 `agenthub-lead`。
多个角色分工时先用 `hub_project_preview` 核对计划。单平台或跨平台合作项目和 Codex 内部小队的区别见 `agenthub-project`。
`responsibility` 用一句话写清楚，例如"实现登录接口并补单元测试"。

## 3. 派活（主 agent）

1. 先用 `hub_agents()` 看谁在岗、负责什么，避免重复派活；看 `platforms` 里各平台的能力（matlab、网络等），任务有要求就传 `requires=[...]`，拿不准用 `hub_preflight` 预检；`model`/`effort` 可指定模型和推理强度。
2. `hub_call(caller_id, platform, responsibility, task, cwd)` 会立刻返回 `call_id`。
3. 等结果用 `hub_result(call_id, wait_sec=50)`，没完成就再调一次。不要用更短的间隔反复查。
4. `hub_calls(status="active")` 看进行中的调用；不要的用 `hub_cancel(caller_id, call_id, reason)` 取消。
5. `hub_result` 返回 `waiting_for_parent` 是子 agent 在提问（带 `question`）：用 `hub_continue(caller_id, call_id, reply)` 答复，它会带着原上下文继续，再照常 `hub_result`。
6. `hub_call` 给 `codex` 时可带 `team=[{name, responsibility, instructions?, model?, effort?}]`，让它派出多个内部子 agent；按依赖和权限分工用 `hub_project_start`。写法见 `agenthub-project`。
7. 主控核对交付后，可用 `hub_acceptance(caller_id, call_id, decision, note)` 标注自己直接派发的 `done` 调用，决定为 `accepted`、`changes` 或 `rejected`。退回和拒绝要写理由。它不批准写入或合并。用 `hub_quality(days=30)` 对照质量、耗时和用量。
8. 完整输出只内联返回一次；返回里有 `output_path` 的，之后（包括服务重启后）可以再读那个文件，没有的就当场把必要依据记下来。

子 agent **看不到你的对话**，所以 `task` 要自带全部必要信息，按这个格式写：

```
目标：一句话
背景：只写子 agent 必须知道的，其余给文件路径
范围：可以改/读哪些文件；不能碰哪些
完成标准：怎样算做完（例如 pytest tests/test_x.py 通过）
交付：结论 + 改动文件列表
```

子 agent 默认**只读**。需要写文件时传 `write=true`：返回里若有 `write: "pending"`，说明在等用户于控制台批准这一次请求，照常 `hub_result` 等结果即可；用户可能改成只读运行或拒绝（拒绝时结果为 failed），不要重复发起。
写任务要带 `write_paths`（可改的文件/目录，缺省为整个 cwd）。它能保证什么：

- **派活时**：和进行中的写任务范围重叠会被拒绝。
- **结束后**：`cwd` 在 git 仓库里会比较 `git status`（`scope_violations`）；命令行平台的 `cwd` 正好是受保护目录配置的 `root` 时，会另外比较配置里列出的目录（`scope_report`）。发现范围外的改动会通知上级，不会自动回滚。怎么处理见 `agenthub-lead` 第 3 节。两样都没有就不查。
- **不能保证**：它不拦截写入。真正限制写入的是各平台自己的沙箱，通常只管到 `cwd`。子 agent 必须自己守住范围，要改范围外的文件就先问上级。

两个 agent 不要同时改同一个文件。在 `note` 里写清楚你正在改的文件。

命令行子 agent 调 `hub_ask` 后直接结束本轮（把进度写进笔记；没有笔记就写进本轮回复），上级答复后会用原会话唤醒；能阻塞的平台（如 Antigravity）可用 `wait_sec` 等答复。

## 4. 传话格式

所有 `hub_send` 和最终回复都用这个格式，每段只写 1 到 3 行：

```
[类型] 请求 | 回复 | 进度 | 阻塞 | 完成
[要点] 结论本身，不写过程
[需要] 对方要做的事；没有就写"无"
[引用] 文件路径:行号（需要细节时让对方去读，不要贴全文）
```

## 5. 省 token 的规则

- **只发结论，不发过程。** 推理、尝试和日志写进自己的记录文件，消息里只给路径。
- **能合就合。** 每新开一个 agent，光是固定说明就要重新付一遍，还要重读同样的文件。几个相关的小问题合成一个 `hub_call`，不要一题派一个；什么时候值得拆，看 `agenthub-project` 第 1 节。
- **返工优先复用原会话。** 同一件事的后续修改在 `hub_call` 里传 `resume_call_id=<上一轮的 call_id>`，只写新要求。需要新开返工会话时可传 `rework_of=<上次交付的 call_id>`，便于统计返工链。独立复审单开只读会话，不带这两个字段。
- **引用，不粘贴。** 代码、日志、长文档一律用 `路径:行号` 指过去。单条消息不超过 2000 字，超了平台会拒收。
- **攒着问。** 把问题合在一条消息里，不要一个问题发一条。
- **在自然节点查信箱。** 只在一个阶段结束时调用 `hub_inbox`，不要每一步都查。`hub_status` 返回的 `inbox` 数字为 0 时就不用查。
- **不重复对方已经知道的事。** 回复时不复述对方的问题。
- **汇报要短。** `hub_done` 的 summary 不超过 500 字，写"完成了什么、产出在哪、还剩什么"。在 antigravity 这类平台上拿得到自己的 token 用量时，可以在 `hub_done` 里加 `tokens=<整数>` 自报（平台会标注为自报）。
- **想比较各平台的花费**用 `hub_costs(days=7)`。
- 长时间（默认 6 小时）没动静且没有进行中调用的 agent 会被标为 `expired`；你继续干活时再 `hub_status` 或用旧 id `hub_register` 即可恢复。

## 6. 自己做记录

主 agent 在工作目录维护 `.agenthub/notes/<agent_id>.md`，平台不保存这些内容。子 agent 看自己的权限：

- 按任务开头的提示：提示给了笔记路径才写，只读任务和没给路径的不写，也不要为此申请写权限。
- 不写笔记时，把结论、必要的依据和产出路径写进最终回复，不写尝试过程。命令行平台会把完整回复交给上级。
- 桥接平台（`antigravity`）的最终回复不会交回 AgentHub，上级必须知道的内容要写进 `hub_done` 的 summary。
- Codex 小队成员不写笔记，只向组长交结论。

笔记格式：

```
# <agent_id> · <平台> · <职责>
## 决定      为什么这样做（一行一条）
## 进度      已完成 / 进行中
## 产出      改动或新建的文件
## 待办/风险
```

想了解别的 agent 的详细现状，先看 `hub_agents()` 的职责和备注，再读对方的记录文件或 `output_path`，不要发消息去问。

## 7. 出错时

- 子 agent 做不下去：发 `[类型] 阻塞` 给 parent，写明卡在哪、试过什么，然后 `hub_done` 说明未完成部分。不要瞎猜。
- 调用返回 `failed` 或 `timeout`：主 agent 读 summary，决定缩小任务重派、换平台，或者自己做。同一个任务最多重派 1 次。
- 收到层数超限的错误：自己完成，或者交回上级。
