# Claude Code 接入 AgentHub

在命令行运行一次（user 范围，所有项目都能用）：

```powershell
claude mcp add --transport http --scope user agenthub http://127.0.0.1:8765/mcp
```

如果设了 `AGENTHUB_TOKEN`，加上请求头：

```powershell
claude mcp add --transport http --scope user agenthub http://127.0.0.1:8765/mcp --header "Authorization: Bearer <你的令牌>"
```

Skill 位置：`%USERPROFILE%\.claude\skills\agenthub-protocol\SKILL.md`（install.ps1 会复制过去）。

## 在控制台显示 Claude 的 5 小时 / 每周限额（可选）

Claude Code 会把限额信息传给状态栏脚本（官方功能，仅 Pro/Max 订阅）。在 AgentHub 代码目录里运行一次：

```powershell
.venv\Scripts\python scripts\install_claude_statusline.py
```

它会把 `statusLine` 写进 `%USERPROFILE%\.claude\settings.json`（原文件备份为 settings.json.bak），并设 `refreshInterval: 60`。之后只要有一个 Claude Code 窗口开着，状态栏每分钟重跑一次，底部显示 `模型 · 5h xx% · 周 xx%`，同时把数字推给控制台。Claude Code 全部关掉时，控制台保留最后一次的数字并标「数据较旧」。

Codex 优先通过本机 CLI 的官方接口读取限额，读取失败时回退到本机会话记录。DeepSeek 余额单独查询。
