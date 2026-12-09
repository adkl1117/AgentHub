"""stdio <-> Streamable HTTP 转接，给只支持 stdio MCP 的客户端用（例如 Claude 桌面版的聊天）。

claude_desktop_config.json 里写：
  "agenthub": {"command": "D:\\AgentHub\\.venv\\Scripts\\python.exe",
               "args": ["-m", "agenthub.stdio_proxy"]}
只用标准库；AgentHub 服务需要先用 start.bat 启动。
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request

URL = os.environ.get("AGENTHUB_MCP_URL", "http://127.0.0.1:8765/mcp")
TOKEN = os.environ.get("AGENTHUB_TOKEN", "")


def _write(msg: dict) -> None:
    sys.stdout.write(json.dumps(msg, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _error(req: dict, text: str) -> None:
    if "id" in req:
        _write({"jsonrpc": "2.0", "id": req["id"],
                "error": {"code": -32000, "message": text}})


def _post(req: dict, line: str, session: str) -> str:
    """发一个请求并把响应写到 stdout，返回最新的 session。

    收到 404（服务重启后会话失效）时清掉 session，同一请求不带 Mcp-Session-Id 重试一次。"""
    for attempt in (0, 1):
        headers = {"Content-Type": "application/json",
                   "Accept": "application/json, text/event-stream"}
        if session:
            headers["Mcp-Session-Id"] = session
        if TOKEN:
            headers["Authorization"] = f"Bearer {TOKEN}"
        r = urllib.request.Request(URL, data=line.encode("utf-8"), headers=headers, method="POST")
        try:
            with urllib.request.urlopen(r, timeout=600) as resp:
                session = resp.headers.get("Mcp-Session-Id") or session
                ctype = resp.headers.get("Content-Type", "")
                if "text/event-stream" in ctype:
                    for raw in resp:
                        s = raw.decode("utf-8").rstrip("\r\n")
                        if s.startswith("data:"):
                            data = s[5:].strip()
                            if data:
                                _write(json.loads(data))
                else:
                    body = resp.read().decode("utf-8").strip()
                    if body:
                        _write(json.loads(body))
            return session
        except urllib.error.HTTPError as e:
            if e.code == 404 and session and attempt == 0:
                session = ""
                continue
            raise
    return session


def main() -> None:
    # MCP stdio 规定 UTF-8；Windows 默认是 GBK，必须改
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    session = ""
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue
        try:
            session = _post(req, line, session)
        except urllib.error.HTTPError as e:
            _error(req, f"AgentHub 返回 HTTP {e.code}")
        except (urllib.error.URLError, OSError) as e:
            _error(req, f"连不上 AgentHub（{e}）：请先启动 AgentHub（代码目录里的 start.bat）")


if __name__ == "__main__":
    main()
