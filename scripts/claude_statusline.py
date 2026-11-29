"""Claude Code 状态栏脚本：把官方传来的 5 小时 / 每周限额推送给 AgentHub，并显示一行状态。

配置方法：在代码目录运行一次 scripts/install_claude_statusline.py（写入 ~/.claude/settings.json 的 statusLine）。
"""
import json
import os
import sys
import urllib.request

PORT = os.environ.get("AGENTHUB_PORT", "8765")


def main() -> None:
    try:
        data = json.loads(sys.stdin.buffer.read().decode("utf-8") or "{}")
    except ValueError:
        data = {}
    rl = data.get("rate_limits") or {}
    if rl:
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{PORT}/api/limits/claude", data=json.dumps(rl).encode(),
                headers={"Content-Type": "application/json"}, method="POST")
            urllib.request.urlopen(req, timeout=0.5).read()
        except Exception:
            pass  # AgentHub 没开也不影响 Claude Code
    parts = [(data.get("model") or {}).get("display_name", "Claude")]
    for key, label in (("five_hour", "5h"), ("seven_day", "周")):
        w = rl.get(key) or {}
        if isinstance(w.get("used_percentage"), (int, float)):
            parts.append(f"{label} {w['used_percentage']:.0f}%")
    # Windows 下默认按 GBK 输出，Claude Code 按 UTF-8 读，会显示成乱码，所以直接写 UTF-8 字节
    sys.stdout.buffer.write(" · ".join(parts).encode("utf-8"))
    sys.stdout.flush()


if __name__ == "__main__":
    main()
