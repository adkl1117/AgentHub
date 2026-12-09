# AgentHub：多 coding agent 互通平台

让 **Claude Code、Codex（可切 DeepSeek）、Antigravity** 在同一台 Windows 电脑上互相传话、互相派活。

- 平台**只负责传话**和**代为启动子 agent**。
- 平台只存三样东西：**谁担任什么职责**、**完成了什么**、**什么时候沟通**。消息正文被读走后立即删除，子 agent 的完整输出取走一次后清空。
- 各 agent 怎么沟通、怎么省 token、怎么自己做记录，写在 skill [`skills/agenthub-protocol/SKILL.md`](skills/agenthub-protocol/SKILL.md) 里。
- 自带网页控制台，实时显示在岗 agent、职责、沟通时间线和历史调用。

```
Claude Code ─┐                       ┌─> claude -p ...
Codex ───────┼─ MCP (HTTP) ─> AgentHub ─┼─> codex exec ...（可用 DeepSeek 配置档）
Antigravity ─┘   127.0.0.1:8765      └─> Antigravity：桥接 sidecar 开新对话（见下文）
                    │
                    ├─ %AGENTHUB_HOME%\data\hub.db（职责 / 成果 / 时间，默认 D:\AgentHub）
                    └─ http://127.0.0.1:8765/ 控制台
```

## 安装

代码目录放哪都行（例如 `D:\Code\AgentHub`）；数据目录是 `AGENTHUB_HOME`，默认 `D:\AgentHub`，里面放 `data\`、`logs\`、`work\`（工单的 worktree）和本机的配置覆盖 `config\agents.json`、`config\rules.json`。

```powershell
git clone https://github.com/adkl1117/Cross_Platform_Organizer.git D:\Code\AgentHub
cd D:\Code\AgentHub
powershell -ExecutionPolicy Bypass -File scripts\install.ps1
```

`install.ps1` 会做这些事：

- 自动找一个能用的 Python 3.10+（会跳过微软商店的 `python` 占位程序，也会找 Anaconda），在代码目录的 `.venv` 建虚拟环境并安装依赖。找不到时用 `-Python <python.exe 完整路径>` 指定。
- 在数据目录建好 `data\` 和 `logs\`，pip 缓存放在数据目录的 `.cache\`。数据目录不想用默认值时，先设环境变量 `AGENTHUB_HOME` 或加 `-DataHome <路径>`。
- 把 skill 复制到三个工具各自的 skills 目录。
- 检查 `claude`、`codex`、`agy` 三个命令能不能用。只装了桌面版、没有独立命令行时，`bin\claude.cmd` 和 `bin\codex.cmd` 会去调用桌面版自带的 CLI，`start.bat` 会把 `bin\` 加到 PATH 末尾。
- 第一次用 Claude 子 agent 前，要在终端里运行一次 `claude` 并输入 `/login`。桌面版的登录不会自动带给命令行。

它**不会**改动三个工具的配置文件。

## 启动

双击代码目录里的 `start.bat`：它用代码目录的 `.venv` 启动服务，数据写到 `AGENTHUB_HOME`（默认 `D:\AgentHub`），几秒后浏览器会自动打开 <http://127.0.0.1:8765/>。服务已经在运行时，再双击只会打开控制台，不会起第二个。

### 只允许一个实例

服务启动时会在数据目录（`AGENTHUB_HOME\data`）里对 `agenthub.lock` 加独占锁，并把 pid、python、代码目录、端口写进 `agenthub.pid.json`；第二个实例会直接退出并告诉你谁在运行。端口也用独占方式监听，避免 Windows 上两个进程绑同一端口、请求随机落到不同实例。

想确认连的是哪个实例：访问 <http://127.0.0.1:8765/api/health>（控制台标题旁也显示 pid 和代码目录），或看 `hub_agents` 返回里的 `hub` 字段。旧的 `D:\AgentHub\start.bat` 是旧版本，应停用，只用代码目录里的 `start.bat`。

## 把 AgentHub 接进三个工具

| 工具 | 说明 |
|---|---|
| Claude Code | [`config/snippets/claude-code.md`](config/snippets/claude-code.md)：一条 `claude mcp add` 命令 |
| Codex + DeepSeek | 把 [`config/snippets/codex-config.toml`](config/snippets/codex-config.toml) 追加到 `%USERPROFILE%\.codex\config.toml`（已有 `[model_providers.deepseek]` 就跳过那一段），把 [`codex-deepseek.config.toml`](config/snippets/codex-deepseek.config.toml) 存成 `%USERPROFILE%\.codex\deepseek.config.toml`，并设置环境变量 `DEEPSEEK_API_KEY` |
| Antigravity | [`config/snippets/antigravity.md`](config/snippets/antigravity.md)：合并进 `%USERPROFILE%\.gemini\config\mcp_config.json`。Windows 版没有 `agy` 命令行，别的 agent 要调它得装“AgentHub 桥接” sidecar 并在 Automations 面板启用，同一文件里有步骤 |
| Claude 桌面版的聊天 | 聊天只认 stdio，用转接程序 `agenthub.stdio_proxy`：把 [`config/snippets/claude-desktop.json`](config/snippets/claude-desktop.json) 的 `mcpServers` 合并进 `claude_desktop_config.json`（商店版在 `%LOCALAPPDATA%\Claude-Data\claude_<id>\`），完全退出桌面版再打开。网页版 claude.ai 和云端会话连不到本机，用不了 |

这些配置文件本身在 C 盘用户目录里，因为它们属于各个工具，我们只往里加几行。

## 固定流程：Claude 规划审核，Codex 编程

skill [`skills/agenthub-lead/SKILL.md`](skills/agenthub-lead/SKILL.md) 把分工固定下来：

- **Claude（主 agent，建议 Opus）**：拆任务、写任务单、审核、汇报，不自己写代码。
- **Codex（子 agent）**：写代码和测试。默认模型 `gpt-6.2-sol`、推理强度 `high`，写在 `config/agents.json` 的 `default_model` / `default_effort`，`hub_call` 不传 model/effort 时就用它们（传了就以传的为准）。
- Codex 交回后 Claude 读 diff、自己跑测试，不通过就带意见返工，同一任务最多返工 1 次，再不过就交给你决定。
- 查资料、写文档这类文本活仍可派 `antigravity` 或 `codex-deepseek`。

用法：重新运行一次 `scripts\install.ps1`（把新 skill 复制到 `%USERPROFILE%\.claude\skills`），然后在 Claude Code 里用 Opus 说：

```
/agenthub-lead 给 <仓库路径> 做 <一句话目标>
```

注意：如果 `D:\AgentHub\config\agents.json` 存在，它会**整份**覆盖代码目录里的 `config/agents.json`。改了代码目录的配置后，要么删掉那份覆盖，要么同步过去。`hub_agents` 返回的 `hub.agents_file` 显示实际生效的是哪一份。

## 控制台能看到什么

- **指挥关系**：用嵌套的圈表示，外圈包含内圈，就是外圈在调用内圈。
- **沟通**：按聊天的样子显示。▼ 表示上级下达，▲ 表示下级汇报，可以按团队筛选。消息正文读后就删了，这里只显示职责和结果摘要。
- **token**：从各家输出里读出每次调用花的 token，汇总成今日用量，已完成的调用也会逐条显示。Claude 读 JSON 里的 `usage`；Codex 读结尾的 `tokens used`。经桥接调用的 Antigravity 不记 token。
- **额度**：
  - DeepSeek 余额：用官方的 `/user/balance` 接口查，需要先设置 `DEEPSEEK_API_KEY`。
  - Claude 的 5 小时和每周限额：来自官方状态栏，运行一次 `.venv\Scripts\python scripts\install_claude_statusline.py` 配置，Claude Code 开着时每分钟推送一次，见 `config/snippets/claude-code.md`。
  - Codex 的 5 小时和每周限额：每分钟从本机 `~/.codex/sessions` 会话记录里读最新的一条。
  - DeepSeek 余额每分钟查一次。
  - Antigravity：官方没有提供查询接口，请在 Antigravity 里查看。

各家的登录令牌一律不读取，也不调用非公开接口。

## MCP 工具一览

| 工具 | 作用 |
|---|---|
| `hub_register` | 主 agent 登记自己，拿到 `agent_id` |
| `hub_status` | 更新状态和一句话备注，顺便返回未读消息数 |
| `hub_agents` | 看谁在岗、负责什么，以及可以调用哪些平台；`active_only` 可传 true/false（也认 "true"/"false"），传 false 时最多返回最近 50 条，含已完成、失败和已过期的 |
| `hub_send` / `hub_inbox` | 传话和收信。单条不超过 2000 字，读后删除 |
| `hub_call` | 派一个子 agent（`claude` / `codex` / `codex-deepseek` / `antigravity`），立刻返回 `call_id` |
| `hub_result` | 查结果，可以等最多 `wait_sec` 秒 |
| `hub_done` | 子 agent 交差，写"完成了什么"（不超过 500 字）；自动化工单还要传 `outcome`；可选 `tokens`（整数）自报用量，只对拿不到用量的桥接平台（antigravity）生效，成本统计里单独标为自报 |
| `hub_costs` | 近 `days` 天（默认 7）终态调用的成本：按平台、平台+模型汇总调用数、成败、tokens 总和/平均、平均/总耗时，拿不到 tokens 的调用单独计数；控制台有同样的"成本对比"表，接口 `GET /api/costs?days=7` |
| `hub_event` | 向自动化中台报告一个要处理的问题，中台去重、排队、派单 |

登记过的 agent 如果状态是 working/waiting/idle，却超过 6 小时（`Settings.stale_agent_hours`，环境变量 `AGENTHUB_STALE_HOURS` 可改）没有任何动静、也没有进行中的调用，会在服务启动时和之后的列表/刷新时被标为 `expired`（控制台显示"已过期"，不再算在岗）。用旧 id 再 `hub_register` 或 `hub_status` 会恢复为 working。

## 自动化工单

控制台顶部可以提交意见、报错或改代码请求，AgentHub 会按 `config/rules.json` 去重、排队、派给合适的 agent，需要改代码时在独立的 git worktree 里改、跑检查、换另一个 agent 审查，最后停在控制台的「待你决定」。你点「批准合并」后合进本地主分支并复检，之后可以一键打 tag 发布，连点两次「推送到云端」才会推到 GitHub。<http://127.0.0.1:8765/flow> 是蓝色调的「工作串」视图，每张工单一条流水线，显示内容、进度和每一步的处理人。详见 [docs/automation.md](docs/automation.md)。

## 安全默认值

- **只监听本机**：服务只绑定 `127.0.0.1`。设置环境变量 `AGENTHUB_TOKEN` 后，`/mcp` 需要带 `Authorization: Bearer` 头。
- **子 agent 默认只读，写权限逐个请求授权**：主 agent 用 `write=true` 调用时，请求会出现在控制台「待你决定」，显示谁要派谁、职责、任务和工作目录，你对这一次选「允许写入」「只读运行」或「拒绝」；30 分钟没人决定会自动取消。想省掉逐个确认，可在启动前设置 `AGENTHUB_ALLOW_WRITE=1` 作为全局默认。自动化工单的写权限仍按 rules.json 自动授予。
  - **按授权自动放行**：在请求卡片上选「允许并授权」（1/4/8/24 小时，目录可选请求目录或它的上两级），或在控制台「手动授权」，之后该平台在该目录下的写入不再询问（`write_decision` 为 `grant:<id>`）；可随时撤销、到期自动失效。只有控制台能创建授权，agent 没有这样的工具。
  - **写入范围**：`hub_call` 的 `write_paths` 写明可改的文件/目录（缺省整个 `cwd`）。进行中调用的范围不能重叠，重叠会被拒绝；结束时若 `cwd` 是 git 仓库，会对比 `git status`，范围外的新改动记为 `scope_violations`、在摘要里标注并通知上级，不会自动回滚；非 git 目录跳过检测（`scope_check` 为 skipped）。
- **防止互相调用失控**：调用最多 2 层，同时最多运行 2 个子 agent，每次调用默认 10 分钟超时，超时会结束整个进程树。
- **常用设置项**：上面这些限制在 `agenthub/config.py` 的 `Settings` 里修改。另外 `AGENTHUB_HOME` 是数据目录，默认 `D:\AgentHub`；`AGENTHUB_PORT` 是端口，默认 8765。

## 命令参数需要核对的地方

每个平台怎么启动写在 [`config/agents.json`](config/agents.json) 里。参数不对时只改这个文件，不用动代码。

Codex 的 `--sandbox`、`--output-last-message` 和用 `-` 从标准输入读任务这几个参数已经用 codex-cli 0.171 的 `codex exec --help` 核对过。注意 `%LOCALAPPDATA%\OpenAI\Codex\bin` 里可能留着旧版 codex.exe，它读新版桌面端写的 config.toml 会报错，别把它放进 PATH。

## 开发

```bash
pip install -e ".[test]"
pytest -q
```

测试用 `tests/fake_agent.py` 模拟子 agent，不需要真的装三个工具。

## 界面

打开 <http://127.0.0.1:8765/>：左边栏切换「待你决定」「工作串」「工单与提交」「agent 与沟通」「发布与推送」，配置了 `play` 的演示项目也会出现在左边栏里，点开就能玩。

## 跨 agent 协作演示：星港快递

`demo/star-courier` 是一个原创小游戏的骨架（能玩但很简陋），接口写在它的 `CONTRACT.md`。运行

```powershell
.venv\Scripts\python scripts\demo_collab.py
```

会把它复制成数据目录下的 `demo\star-courier` 仓库（默认 `D:\AgentHub\demo\star-courier`），往本机规则里加上这个项目，然后提交 4 张工单：引擎给 Claude Code，美术和界面给 Codex，关卡给 Codex·DeepSeek。每张都在自己的分支里写，跑检查，换另一个 agent 审查，通过后自动合并。4 张都完成后，再交给 Claude 做整合打磨。过程在「工作串」里看，做完在左边栏「演示项目」里玩。没配 DeepSeek 时加 `--assign levels=codex`。
