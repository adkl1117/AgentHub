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

Claude Code 会把限额信息传给状态栏脚本（官方功能，仅 Pro/Max 订阅）。在 `%USERPROFILE%\.claude\settings.json` 里加：

```json
"statusLine": {
  "type": "command",
  "command": "D:\\AgentHub\\.venv\\Scripts\\python.exe D:\\AgentHub\\scripts\\claude_statusline.py"
}
```

之后 Claude Code 底部会显示 `模型 · 5h xx% · 周 xx%`，同时把数字推给 AgentHub 控制台。
