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
