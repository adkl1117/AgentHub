# Antigravity 接入 AgentHub

把 `antigravity-mcp_config.json` 里的 `agenthub` 一项合并进全局配置
`%USERPROFILE%\.gemini\config\mcp_config.json`（IDE 和 `agy` 命令行共用，官方文档）。
文件里不能写注释。设了令牌时加 `"headers": {"Authorization": "Bearer <令牌>"}`。

Skill 位置【猜测】：`%USERPROFILE%\.gemini\antigravity\skills\agenthub-protocol\SKILL.md`，
或者放到项目里的 `.agents\skills\agenthub-protocol\SKILL.md`。
