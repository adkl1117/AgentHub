"""服务重启后：结果可查、中断的调用可收尾、旧 agent_id 可继续用、HTTP 旧会话不 404。"""
import asyncio
import io
import json
import socket
import sys
import threading
import time
import urllib.error
import urllib.request

import uvicorn

from agenthub import stdio_proxy
from agenthub.config import Settings
from agenthub.server import Hub, build_app
from agenthub.store import Store
from conftest import make_rules


def new_hub(tmp_path, specs) -> Hub:
    """同一个 db、同一个 home 新建 Hub，模拟服务重启。"""
    return Hub(Settings(home=tmp_path), store=Store(tmp_path / "hub.db"), agents=specs,
               rules=make_rules())


def _free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


def test_result_after_restart(tmp_path, specs):
    a = new_hub(tmp_path, specs)

    async def run_a():
        main = a.register("claude", "主控")["agent_id"]
        r = await a.call(main, "fake", "写函数", "实现中文输出：你好，世界", str(tmp_path))
        await asyncio.wait_for(a.events[r["call_id"]].wait(), 20)
        return r
    r = asyncio.run(run_a())
    b = new_hub(tmp_path, specs)
    res = asyncio.run(b.result(r["call_id"]))
    assert res["status"] == "done"
    assert "你好，世界" in res["output"]
    assert res["tokens"] == 1500 and isinstance(res["duration_sec"], int)
    text = open(res["output_path"], encoding="utf-8").read()
    assert r["call_id"] in text and "你好，世界" in text and "fake" in text
    # 第二次不再内联完整输出，但路径仍在
    again = asyncio.run(b.result(r["call_id"]))
    assert again["output"].startswith("(已取过") and again["output_path"] == res["output_path"]


def test_interrupted_then_late_done(tmp_path, specs):
    a = new_hub(tmp_path, specs)
    main = a.register("claude", "主控")["agent_id"]
    sub = a.store.register("fake", "干活", role="sub", parent_id=main, status="working")
    cid = a.store.start_call(main, sub["id"], "fake", "干活")
    a.store.update_call(cid, session_id="unfinished")
    b = new_hub(tmp_path, specs)
    c = b.store.call(cid)
    assert c["status"] == "interrupted" and "服务重启" in c["summary"]
    s = b.store.agent(sub["id"])
    assert s["status"] == "failed" and s["note"] == "服务重启中断"
    r = asyncio.run(b.result(cid))
    assert r["status"] == "interrupted" and "elapsed_sec" not in r
    # 同一实例再次初始化不应误伤已完成的调用；迟到的 hub_done 把它改成 done
    assert b.done(sub["id"], "迟到的结论：已完成") == {"ok": True}
    c = b.store.call(cid)
    assert c["status"] == "done" and c["summary"] == "迟到的结论：已完成"
    assert c["session_id"] is None
    r = asyncio.run(b.result(cid))
    assert r["status"] == "done" and r["output"] == "迟到的结论：已完成"
    assert "迟到的结论" in open(r["output_path"], encoding="utf-8").read()


def test_running_has_elapsed(hub, tmp_path):
    main = hub.register("claude", "主控")["agent_id"]
    sub = hub.store.register("fake", "x", role="sub", parent_id=main)
    cid = hub.store.start_call(main, sub["id"], "fake", "x")
    r = asyncio.run(hub.result(cid))
    assert r["status"] == "running" and r["elapsed_sec"] >= 0


def test_register_old_and_custom_id(tmp_path, specs):
    a = new_hub(tmp_path, specs)
    old = a.register("claude", "主控")["agent_id"]
    a.status(old, "done")
    b = new_hub(tmp_path, specs)
    assert b.register("claude", "继续干", agent_id=old)["agent_id"] == old
    ag = b.store.agent(old)
    assert ag["status"] == "working" and ag["ended_at"] is None
    assert b.register("claude", "新人", agent_id="my-custom-id")["agent_id"] == "my-custom-id"
    assert b.store.agent("my-custom-id")["responsibility"] == "新人"

    async def go():
        r = await b.call("my-custom-id", "fake", "写函数", "x", str(tmp_path))
        return await b.result(r["call_id"], wait_sec=20)
    assert asyncio.run(go())["status"] == "done"


def test_stateless_http_old_session_id(hub, tmp_path):
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(build_app(hub), host="127.0.0.1", port=port,
                                           log_level="error"))
    th = threading.Thread(target=server.run, daemon=True); th.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)

    def post(body):
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/mcp", data=json.dumps(body).encode(), method="POST",
            headers={"Content-Type": "application/json", "Mcp-Session-Id": "stale-session-123",
                     "Accept": "application/json, text/event-stream"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8")
        for ln in raw.splitlines():
            if ln.startswith("data:"):
                return json.loads(ln[5:])
        return json.loads(raw)
    try:
        # 无状态模式下不需要先 initialize，带着过期会话 ID 直接 tools/call 也能成功
        out = post({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                    "params": {"name": "hub_register",
                               "arguments": {"platform": "claude", "responsibility": "旧客户端"}}})
        assert "error" not in out and not out["result"].get("isError")
        assert json.loads(out["result"]["content"][0]["text"])["agent_id"]
        # 长等待在无状态模式下也正常（未知 call_id 立即返回错误，不会挂住）
        out = post({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                    "params": {"name": "hub_result", "arguments": {"call_id": "nope", "wait_sec": 5}}})
        assert "error" in json.loads(out["result"]["content"][0]["text"])
    finally:
        server.should_exit = True
        th.join(5)


def test_stdio_proxy_retries_on_404(monkeypatch):
    from http.server import BaseHTTPRequestHandler, HTTPServer
    seen = []

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            seen.append(self.headers.get("Mcp-Session-Id"))
            if self.headers.get("Mcp-Session-Id"):
                self.send_response(404); self.end_headers(); return
            body = json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"ok": "好"}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers(); self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setattr(stdio_proxy, "URL", f"http://127.0.0.1:{srv.server_port}/mcp")
    written = []
    monkeypatch.setattr(stdio_proxy, "_write", written.append)
    try:
        line = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        sess = stdio_proxy._post(json.loads(line), line, "old-session")
    finally:
        srv.shutdown()
    assert seen == ["old-session", None]
    assert written == [{"jsonrpc": "2.0", "id": 1, "result": {"ok": "好"}}]
    assert sess == ""
