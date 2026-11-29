# 星港快递（Star Courier）

AgentHub 跨 agent 协作演示用的原创小游戏。你驾驶一艘小货船，在小行星带里拾取包裹，送到对应颜色的空间站。时间用完或撞毁三次就失败，送完所有包裹进入下一关。

- 打开 `index.html` 就能玩（不需要服务器，也可以从 AgentHub 侧边栏「演示项目」打开）。
- 操作：方向键或 WASD 推进和转向，空格开始 / 继续。

## 分工（每个模块一个文件，接口见 CONTRACT.md）

| 模块 | 文件 | 负责的 agent |
|---|---|---|
| 美术（全部用 canvas 矢量绘制，不用图片） | `js/art.js` | Codex |
| 关卡数据 | `js/levels.js` | Codex · DeepSeek |
| 界面（HUD、标题、过关、失败画面） | `js/ui.js` | Codex |
| 引擎（循环、操控、碰撞、状态机） | `js/engine.js` | Claude Code |
| 整合与打磨（以上合并后） | 全部 | Claude Code |

每个模块合并前由另一个 agent 审查，并通过 `checks/check_game.py` 的检查。
