# 自动化工单使用说明（第 0~4 期）

对应计划见 [automation-plan.md](automation-plan.md)。全流程都在你电脑上的 git 仓库里完成：改代码在独立分支，合并要你在「待你决定」里点「批准合并」，推送要你在「发布与推送」里连点两次「推送到云端」。除此之外 AgentHub 不会动你的主分支，也不会 push。

## 一张工单怎么走

```
提交（控制台表单 / 脚本 POST / agent 的 hub_event / 定时）
  → 去重（同一指纹在窗口内只计数）→ 匹配规则（没匹配到 = 待你决定）→ 排队（按优先级）
  → 核实 triage（只读）
      ├ ok          → 已完成
      ├ need_human  → 待你决定
      └ need_code   → 规则是 readonly：待你决定
                      规则是 pr：在 <数据目录>\work\<trace_id> 建 worktree，分支 agent/<trace_id>
                        → 改代码 code（写权限只给这个目录）→ AgentHub 替它提交
                        → 完整检查 check（跑项目的检查命令）
                             └ 没过 → 退回修改 fix（原作者平台，带失败输出）→ 再检查
                        → 换人审查 review（和作者不同的平台）
                             └ changes → 退回修改 fix → 再检查 → 再审查
                        → 待你决定：批准合并 / 退回修改 / 换人重审 / 结案
                             （规则 mode=auto_merge 时跳过这一步）
                        → 合并 merge：git merge --no-ff 进本地主分支，删掉工单分支和 worktree
                        → 合并后复检 verify：在临时目录里对合并提交再跑一遍检查
                             └ 没过 → 待你决定：撤销合并（git revert -m 1）/ 保留并结案
                        → 已完成
```

你点的每个决定都会作为一步（「你的决定」）记进工单，然后把单子送回队列，从相应阶段继续，对应图里「决定 → 回到事件入口」那条橙线。

先检查、后审查：检查是本地命令，不花 token，没过就直接退回，省下一次审查。

失败（报错、超时、没给出结论）会在同一阶段重派，超过上限就停下转给你。

## 防失控的上限（都在 rules.json 的每条规则里）

| 字段 | 默认 | 作用 |
|---|---|---|
| `max_retries` | 2 | 同一阶段失败后最多重派几次 |
| `max_fix_rounds` | 2 | 最多退回修改几轮 |
| `max_runs` | 8 | 一张工单一共最多派几次 agent |
| `token_budget` | 0（不限） | 这张工单累计 token 超过就停 |
| `timeout_min` | 15 | 单次 agent 运行超时 |
| `check_timeout_min` | 10 | 每条检查命令超时 |
| `dedupe_window_min` | 60 | 去重窗口 |

另外，agent 用 `hub_event` 上报的事件最多再引出 2 层新工单（`Settings.max_event_chain`），防止巡检 → 报错 → 再巡检的循环。

## 配置 `config/rules.json`

想在本机改，复制到数据目录（`AGENTHUB_HOME`，默认 `D:\AgentHub`）的 `config\rules.json`，那份优先，改完重启。

- `tiers`：按难度分档的平台顺序。`light` 用来核实和巡检，`code` 用来写代码，`review` 用来审查。审查会自动跳过写代码的那个平台；5 小时限额用到 90% 的平台会排到后面。
- `projects`：能改代码的项目。`path` 是本机仓库，`base` 是从哪个分支开工，`checks` 是完整检查命令。
- `rules`：按 `match`（`source` / `kind` / `project`）从上往下匹配第一条。`mode` 有 `readonly`、`pr`、`auto_merge` 三种。
- `schedules`：`every_min`（每隔几分钟）或 `daily_at`（每天几点，"HH:MM"）。默认的每日巡检是关闭的。

默认规则：

| 规则 | 匹配 | 模式 |
|---|---|---|
| `change-request` | 控制台提交的「改代码请求」 | pr |
| `issue` | 意见、报错、告警（手工、脚本、agent 上报） | readonly |
| `patrol` | 定时巡检 | readonly |

## 提交事件的三种方式

1. **控制台**：<http://127.0.0.1:8765/> 顶部「自动化工单」表单。
2. **脚本**：
   ```powershell
   $body = @{ source="script"; kind="bug"; title="夜间任务失败"; body="日志见 D:\logs\x.log"; project="agenthub" } | ConvertTo-Json
   Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8765/api/events -ContentType "application/json; charset=utf-8" `
     -Headers @{ "X-AgentHub"="1" } -Body ([Text.Encoding]::UTF8.GetBytes($body))
   ```
   设置了 `AGENTHUB_TOKEN` 时，脚本还要带 `Authorization: Bearer <token>`。请求必须带 `X-AgentHub: 1`，用来挡住别的网页往本机发请求。
3. **agent 上报**：MCP 工具 `hub_event(agent_id, kind, title, body, project)`。

## 工作串视图

<http://127.0.0.1:8765/flow>（控制台右上角「工作串视图 →」）。蓝色调，每张工单一条流水线：

- **内容**：左边是标题、来源、类型、项目、工单号和分支。
- **进度**：中间的节点从「事件」走到「结案」。实心蓝色打勾表示已完成，蓝色圆环表示正在处理（处理中会闪），黄色「!」表示待你决定，红色「×」表示失败，虚线表示跳过。只读的单子只有「事件 → 核实 → 结案」三个节点。右边的进度条和百分比是同一个进度。
- **处理人**：每个节点下面写着这一步由谁处理（Claude Code、Codex、Codex·DeepSeek、AgentHub 自动检查），「×N」表示派了几次，「↺ 退回 N 轮」表示退回修改的轮数。右边写着现在是谁在处理、已经处理了多久。
- 点一行可以展开时间轴，看每一步是谁、从几点到几点；鼠标停在节点或时间条上会显示详情。
- 顶部是概况数字、各处理人的派单次数，以及未结案的工作串停在哪个阶段。页面最下面有表格视图。

## 待你决定

控制台最上面一栏。每张卡片写着要你决定什么、背景、派了几次、花了多少 token，底下是能点的选项。可以在输入框里写一句意见，「退回修改」必须写。

| 卡片出现的原因 | 可选操作 |
|---|---|
| 检查和审查都通过了 | 批准合并、退回修改、换人重审、结案 |
| 合并后复检没通过 | 撤销合并、保留合并并结案 |
| 重派到上限、超预算、agent 说要你决定 | 重试（额外放宽 4 次派单和一份预算）、换个 agent 重试、退回修改（已经有分支时）、结案 |
| 只读规则下 agent 说要改代码 | 上面几项，再加「转为改代码」（相当于你授权这张单子改代码） |
| 没有匹配的规则 | 结案 |

- **合并失败**（仓库不在主分支、有没提交的改动、冲突）：卡片会写原因，你收拾好以后再点一次「批准合并」。
- **桌面提醒**：点「开启桌面提醒」并允许浏览器通知。之后有新卡片时会弹系统通知，浏览器标签页标题也会显示待办数量。
- **最近结案**：卡片下面的一排小卡，只用来告诉你结果，不需要你操作。
- 事件正文在等你决定的期间会保留（方便你点「重试」），结案后就删掉。

## 发布与推送

「发布与推送」一栏，每个项目一行：

- **发布新版本**：在本地主分支上打一个带说明的 tag（`v0.1.0`、`v0.1.1`……按最新的 tag 自动加一），说明里列出上次发布以来合并的工单标题。上次发布以来没有新合并的工单时会拒绝。
- **推送到云端**：`git push origin <主分支> --follow-tags`，把主分支和 tag 推到 GitHub。要连点两次（5 秒内）才会执行，结果记在下面的列表里。

## 自动合并白名单

把某条规则的 `mode` 改成 `auto_merge`，这条规则的单子在检查和审查都通过后会直接合并，不再等你点（工单里会记一笔「自动合并」）。默认没有任何规则是 auto_merge，建议只给你非常放心的小任务开。复检没过时仍然会停下来等你决定。

## 记录放在哪里

- `hub.db` 的 `tickets`：每张工单一行，只有元数据和一句话结论。事件正文和退回意见用完就删。
- `hub.db` 的 `trace_steps`：每一步一行（事件、派单、提交、检查、审查、你的决定、合并、状态变化），用 `trace_id` 串起来。
- `hub.db` 的 `ops`：发布和推送记录。
- 检查的完整输出：`<数据目录>\logs\<trace_id>\check-N.log`，合并后复检是 `verify.log`。
- agent 自己的过程笔记：仍在各自工作目录的 `.agenthub/notes/`，不会被提交进分支。

## 先在你电脑上核对的地方

- `config/agents.json` 里 Codex 的参数已用 codex-cli 0.171 核对（`--sandbox workspace-write`、`--output-last-message`、末尾的 `-`）。换了版本时再核对一次，自动化的改代码阶段依赖它。
- `projects.agenthub` 的 `path` 和 `checks` 默认用 `{code}`（代码目录）和 `{python}`（运行 AgentHub 的 Python），一般不用改。
- `git` 要在 PATH 里。
