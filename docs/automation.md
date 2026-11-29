# 自动化工单使用说明（第 0~2 期）

对应计划见 [automation-plan.md](automation-plan.md)。这一版做到「检查和审查都通过，等你决定是否合并」为止，**合并和推送都由你自己在本地做**，AgentHub 不会动你的主分支，也不会 push。

## 一张工单怎么走

```
提交（控制台表单 / 脚本 POST / agent 的 hub_event / 定时）
  → 去重（同一指纹在窗口内只计数）→ 匹配规则（没匹配到 = 待你决定）→ 排队（按优先级）
  → 核实 triage（只读）
      ├ ok          → 已完成
      ├ need_human  → 待你决定
      └ need_code   → 规则是 readonly：待你决定
                      规则是 pr：在 D:\AgentHub\work\<trace_id> 建 worktree，分支 agent/<trace_id>
                        → 改代码 code（写权限只给这个目录）→ AgentHub 替它提交
                        → 完整检查 check（跑项目的检查命令）
                             └ 没过 → 退回修改 fix（原作者平台，带失败输出）→ 再检查
                        → 换人审查 review（和作者不同的平台）
                             └ changes → 退回修改 fix → 再检查 → 再审查
                        → 待你决定：是否合并
```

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

想在本机改，复制到 `D:\AgentHub\config\rules.json`，那份优先，改完重启。

- `tiers`：按难度分档的平台顺序。`light` 用来核实和巡检，`code` 用来写代码，`review` 用来审查。审查会自动跳过写代码的那个平台；5 小时限额用到 90% 的平台会排到后面。
- `projects`：能改代码的项目。`path` 是本机仓库，`base` 是从哪个分支开工，`checks` 是完整检查命令。
- `rules`：按 `match`（`source` / `kind` / `project`）从上往下匹配第一条。`mode` 只有 `readonly` 和 `pr` 两种。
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

## 合并（目前手工）

工单停在「待你决定 · 待合并」时，在控制台点开工单可以看到分支名和改动。确认没问题后：

```powershell
cd D:\AgentHub          # 或者项目的 path
git merge --no-ff agent/<trace_id>
git worktree remove work\<trace_id>
git branch -d agent/<trace_id>
```

第 3 期会把这一步做成控制台上的按钮（批准合并、退回修改、重派、结案），并把你的决定作为新事件送回入口。

## 记录放在哪里

- `hub.db` 的 `tickets`：每张工单一行，只有元数据和一句话结论。事件正文和退回意见用完就删。
- `hub.db` 的 `trace_steps`：每一步一行（事件、派单、提交、检查、审查、状态变化），用 `trace_id` 串起来。
- 检查的完整输出：`D:\AgentHub\logs\<trace_id>\check-N.log`。
- agent 自己的过程笔记：仍在各自工作目录的 `.agenthub/notes/`，不会被提交进分支。

## 先在你电脑上核对的地方

- `config/agents.json` 里 Codex 的 `_GUESS` 参数（`--sandbox workspace-write` 能否在 worktree 里写文件、`--output-last-message`、末尾的 `-`）。自动化的改代码阶段依赖它。
- `projects.agenthub.checks` 里 Python 的路径，默认是 `D:\AgentHub\.venv\Scripts\python.exe`。
- `git` 要在 PATH 里。
