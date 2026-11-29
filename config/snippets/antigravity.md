# Antigravity 接入 AgentHub

把 `antigravity-mcp_config.json` 里的 `agenthub` 一项合并进全局配置
`%USERPROFILE%\.gemini\config\mcp_config.json`（Antigravity 内置 skill `agy-customizations` 里的说明）。
文件里不能写注释。`url` 和旧写法 `serverUrl` 都认。设了令牌时加 `"headers": {"Authorization": "Bearer <令牌>"}`。

Skill 位置：全局 `%USERPROFILE%\.gemini\config\skills\agenthub-protocol\SKILL.md`（install.ps1 会复制过去），
或者放到项目里的 `.agents\skills\agenthub-protocol\SKILL.md`。

## 让别的 agent 调用 Antigravity（桥接）

Windows 版 Antigravity 没有 `agy` 命令行，`agentapi.bat` 和它内部的 ConversationService 只在
Antigravity 自己启动的进程里才拿得到地址和令牌（`ANTIGRAVITY_LS_ADDRESS`、`ANTIGRAVITY_CSRF_TOKEN`）。
所以 AgentHub 用一个常驻 sidecar 做桥接（`agenthub/antigravity_bridge.py`）：

1. `hub_call(platform="antigravity", ...)` 不起进程，只把任务放进队列；
2. 桥接每 3 秒取一次任务，在 Antigravity 里新开对话。模型用 `hub_call` 的 `model` 参数（`flash_lite`/`flash`/`pro` 或具体模型 id，如 `gemini-4-hydrogen-xhigh`；`hydrogen xhigh` 这类简写会自动补成 `gemini-4-hydrogen-xhigh`），不填时用 `config/agents.json` 里的默认值 flash；模型名不存在时 Antigravity 会改用 flash；
3. 子 agent 在对话里按 skill 做完，调用 `hub_done` 交回结论，`hub_result` 就能拿到；
4. 对话停下 20 秒后还没有 `hub_done`，这次调用记为失败，并附上对话的自动摘要。

安装：在代码目录运行 `pwsh -File scripts\enable-bridge.ps1`。它把 `antigravity-bridge.sidecar.json` 里的 `{CODE}`、`{HOME}` 换成本机路径，
写到 `%USERPROFILE%\.gemini\config\sidecars\agenthub-bridge\sidecar.json`（顺带配置 Claude 桌面版聊天并重启 AgentHub，原文件先备份），
然后在 Antigravity 的 **Automations** 面板里启用“AgentHub 桥接”（Antigravity 规定只能由用户手动启用）。
桥接日志：`<数据目录>\logs\antigravity-bridge.log`。控制台的 Antigravity 卡片会显示桥接在线/离线。

注意：Antigravity 没开、或桥接 60 秒内没来取过任务时，`hub_call` 会直接返回“桥接不在线”；
`hub_agents` 的 `callable_platforms` 里也不会出现 antigravity。子 agent 的对话会出现在 Antigravity 的对话列表里，
带 `agenthub` 标签，可以点进去看过程。
