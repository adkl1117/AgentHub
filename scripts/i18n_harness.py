"""给 scripts/check_i18n.js 用：起一个真实的 AgentHub（假 agent），外加仅测试用的控制路由 /__test/*。
用法：python scripts/i18n_harness.py [端口，默认 8791]"""
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import uvicorn  # noqa: E402
from starlette.responses import JSONResponse  # noqa: E402

from agenthub.config import Settings  # noqa: E402
from agenthub.server import Hub, build_app  # noqa: E402
from agenthub.store import Store  # noqa: E402
from conftest import FAKE, make_rules  # noqa: E402

port = int(sys.argv[1]) if len(sys.argv) > 1 else 8791
home = Path(tempfile.mkdtemp())
(home / "proj" / "src").mkdir(parents=True)
spec = {"cmd": [sys.executable, FAKE], "prompt_via": "stdin", "parse": "json:result"}
s = Settings(home=home)
s.port = port
hub = Hub(s, store=Store(s.db_path), agents={"fake": spec, "codex": dict(spec)}, rules=make_rules())
app = build_app(hub)
MAIN: dict = {}


async def ctl(scope, receive, send):
    body = b""
    while True:
        m = await receive()
        body += m.get("body", b"")
        if not m.get("more_body"):
            break
    d = json.loads(body or b"{}")
    path = scope["path"]
    if path == "/__test/main":
        if "id" not in MAIN:
            MAIN["id"] = hub.register("claude", d.get("resp", "Lead: i18n check"))["agent_id"]
        r = MAIN
    elif path == "/__test/call":
        r = await hub.call(MAIN["id"], d.get("platform", "fake"), d.get("resp", "Test job"), d.get("task", "Do X"),
                           str(home / d.get("cwd", "proj")), write=d.get("write", False), write_paths=d.get("write_paths", []))
    elif path == "/__test/ticket":
        r = hub.auto.ingest({"kind": "alert", "title": d.get("title", "Alert needing a decision"), "body": "x", "project": ""}, "manual")
    elif path == "/__test/home":
        r = {"home": str(home)}
    else:
        r = {"error": "?"}
    await JSONResponse(r)(scope, receive, send)


async def root(scope, receive, send):
    if scope["type"] == "http" and scope["path"].startswith("/__test"):
        return await ctl(scope, receive, send)
    return await app(scope, receive, send)


uvicorn.run(root, host="127.0.0.1", port=port, log_level="error")
