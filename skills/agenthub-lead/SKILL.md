---
name: agenthub-lead
description: 以 AgentHub 名义启动或推进一个项目时使用（用户说"用 AgentHub 做…"、"/agenthub-lead …"）：Claude 当主 agent 只做规划和审核，不自己写代码；编程派给 Codex 子 agent（默认 gpt-6.3-astra、编程用推理 medium），结果回到 Claude 审核，不过就带意见返工。
---

# AgentHub 主 agent：规划 + 审核，Codex 编程

固定分工：

| 角色 | 谁 | 做什么 |
|---|---|---|
| 主 agent | Claude（你，建议 Opus） | 理解目标、拆任务、写任务单、审核、向用户汇报。**不自己改代码**，只读代码和跑检查。 |
| 编程子 agent | `codex` | 写代码、补测试、跑测试。默认模型 `gpt-6.3-astra`；编程用推理 `medium`，派它做规划、调研、审查等只读思考工作时用 `high`（agents.json 的 default_model/default_effort/default_effort_readonly，不用传）。 |
| 文本子 agent | `antigravity`（便宜）或 `codex-deepseek` | 查资料、读代码列清单、写文档草稿。只读。 |

通用规则（登记、传话格式、省 token、记录）照 `agenthub-protocol`，这里只写流程。

## 1. 开工

1. `hub_register("claude", "主控：<项目一句话>")`，记住 `agent_id`。
2. `hub_agents()`：确认 `callable_platforms` 里有 `codex`，`platforms.codex` 显示 `default_model: gpt-6.3-astra`。没有就告诉用户先启动 AgentHub。
3. 用户只给了少量信息时，先读仓库（README、目录、相关文件）补背景；真正影响结果的问题**攒成一条**问用户，其余自己定并写进计划。
4. 在 `.agenthub/notes/<agent_id>.md` 写计划：目标、拆分出的任务（每个任务一行：目标 / 文件范围 / 完成标准）、依赖顺序。

选择派法（角色名单的写法见 `agenthub-project` skill）：

- 一个任务一个 Codex：照下面第 2 节派，由你逐个审核。这是默认做法。几个相关的小任务或问题合成一个任务派，不要一条派一个。
- 一个任务里有几份能并行的读代码、测试或审查工作：在 `hub_call` 里加 `team`，让 Codex 自己派多个子 agent。
- 角色固定、依赖清楚、要换平台互审：用 `hub_project_start` 交给 AgentHub 推进。你仍要做第 3 节的审核，项目里的审查角色不能代替你。

拆分原则：每个任务一个 Codex 能在 10~30 分钟内做完的边界；能并行的任务 `write_paths` 不重叠；有依赖的按顺序派。

## 2. 派活给 Codex

```
hub_call(caller_id, platform="codex", responsibility="<一句话>",
         task=<任务单>, cwd=<仓库根目录>, write=true,
         write_paths=[<只给这个任务要改的文件/目录>], timeout_min=30)
```

- 不传 `model`/`effort`，用默认的 gpt-6.3-astra + medium。只有用户要求或任务特别难时才改（如 `effort="xhigh"`）。
- `write_paths` 写到最小的文件或目录，不要写整个 `cwd`，也不要加公共的 `.agenthub/notes`（并行任务会因范围重叠被拒绝）。子 agent 没有笔记权限时会把依据写进最终回复。
- 写任务运行期间，你自己不要改同一个 `cwd` 里的文件，笔记等它结束再更新，免得被算成它的越界改动。
- 返回 `write: "pending"` 是在等用户在控制台批准写入，照常等结果，不要重复派。
- 任务单格式（子 agent 看不到你的对话，必须自带全部信息）：

```
目标：一句话
背景：只写必须知道的，其余给 路径:行号
范围：可改 <文件>；只读 <文件>；不能碰 <文件>
完成标准：<可执行的检查，例如 .venv\Scripts\python -m pytest tests\test_x.py -q 通过>
要求：改完自己跑完成标准里的命令；涉及网页前端要说明改了哪些页面
交付：hub_done 写 结论 + 改动文件列表 + 测试命令和结果
```

等结果：`hub_result(call_id, wait_sec=50)`，没完成就再调，不要更短间隔轮询。中途 `waiting_for_parent` 就用 `hub_continue` 答复；写任务答复前先看这一轮有没有范围告警，有就先按第 3 节处理。

## 3. 审核（每个 Codex 结果都要过）

拿到结果后，你自己逐条核对，不要只信 summary：

0. **小队**：派活时带了 `team` 的，看返回的 `team` 里每个角色是否真的派出并完成。有 `not_spawned` 的，那份职责算没做。
1. **范围**：看 `scope_violations`、`scope_report` 和实际改动，按下面「范围检查」处理。
2. **读 diff**：`git diff`（或读改动文件）看逻辑是否对、有没有漏边界情况、有没有删测试或跳过测试。
3. **跑检查**：自己跑一遍完成标准里的命令（以及相关的已有测试），以你跑出的结果为准。
4. **前端**：改了控制台页面的，要在浏览器里逐页打开看过（或让用户看），不能只看代码。
5. **编码**：结果有 `encoding_issues` → 不通过。

### 范围检查（`scope_violations` 和 `scope_report`）

**每个写任务结束后都先看，`failed`、`timeout`、`cancelled`、`interrupted` 也要看**，看完再决定要不要重派。用 `hub_result` 取，`hub_calls` 里的不带示例。

- `scope_violations`：`cwd` 在 git 仓库里时，范围外新出现的改动。
- `scope_report`：受保护目录的前后对比。命令行平台实际拿到写权限，且 `cwd` 和 `<AGENTHUB_HOME>\config\scope.json` 的 `root` 相同时才查；这个配置文件坏了，也会返回一份 `complete: false`。没有这个字段只说明没查。

两项各查各的，都要看。

| 看到什么 | 意思 | 你要做的 |
|---|---|---|
| 有 `scope_violations`，或 `outside` 大于 0 | 有改动不在 `write_paths` 里 | 查清是谁改的 |
| `shared` 大于 0 | 改动落在同期另一个写任务的范围里 | 对照那个任务的改动清单，对不上就按 `outside` 处理 |
| `complete` 为 false | 有目录没查完，或没做成结束检查，原因在 `errors` | 用别的证据补查（例如 git 仓库看 `git status` 和最近提交） |
| `wide_scope` 为 true | 获准改整个 `cwd`，分不出哪些是多改的 | 把 `allowed` 的改动和任务单对一遍 |

查完按证据定：

- **有证据说明不是这个任务改的**（用户确认、别的程序生成、另一个任务的改动清单里有）：写下依据，继续审核。
- **确认越界，或查不清**：不通过。先停下，不返工、不重派，也不再往这个目录派写任务；把文件清单和你的建议告诉用户，等用户决定。**不要自己还原或删除。**这条优先于第 4 节。

看数字时注意：`examples` 每类最多 5 个。续跑过的调用（`rounds` 大于 1）是各轮累加，同一文件可能算多次，前一轮没查完的也会一直显示没查完。只改了修改时间的文件也算改动。误报多就建议用户调整 `scope.json`，不要自己改。

结论只有两种，写进自己的记录：

- **通过**：记一行"任务 X 通过：<证据，例如 pytest 52 passed>"，派下一个任务。
- **不通过**（范围检查没问题，其他项不过）：写具体修改意见（哪个文件哪一行、错在哪、期望怎样、用什么命令验证），然后返工。

## 4. 返工

只有第 3 节的范围检查没问题才返工或重派；越界或查不清的，停下等用户决定。

- Codex 的调用还能续（同一 call 处于 `waiting_for_parent`）就 `hub_continue(caller_id, call_id, 意见)`。
- 已经 `done` 的：`hub_call` 加 `resume_call_id=<上一轮 call_id>`，`write`、`write_paths`、`model`、`effort` 和上一轮保持一致，`task` 只写审核意见和验证命令。子 agent 还记得上一轮，只需重读改动过的部分，省掉重新熟悉代码的开销。复审同一份东西也这样接着原审查者做，`task` 里要求它重新读当前改动，别凭记忆下结论。
- 接不上（返回 `error`，例如隔太久、范围变了），或上一轮是 `failed`/`timeout`：新开 `hub_call` 重派，task 开头写"上一轮 <call_id> 审核不通过，意见：…"，范围不变，附上次改动文件列表。
- **同一任务最多返工 1 次。** 第二次还不过：停下，把问题、两轮意见和现状汇报给用户，让用户决定（换方案 / 换平台 / 你来改）。
- `failed`/`timeout`：先看 summary 和 output_path，缩小任务后重派一次，也算这 1 次。

## 5. 收尾

全部任务通过后：

1. 自己跑一遍整体测试。
2. 向用户汇报（不超过 10 行）：做了什么、每个任务谁做的、审核证据、还剩什么风险、需要用户做什么（比如本地验证、提交）。
3. **不要 git commit / push**，除非用户明确要求。
4. `hub_status(agent_id, "done")`。

## 不要做的事

- 不要自己动手改代码"顺手修一下"——写成意见交回 Codex。只有用户明确说"你直接改"才例外。
- 不要把整段代码或日志贴进 task / 消息，用 `路径:行号`。
- 不要并行派写入范围重叠的任务。
