"""端到端：真起一个 HTTP 服务，用 MCP 客户端调工具，再检查前端接口。"""
import asyncio
import http.client
import json
import socket
import threading
import time
import urllib.request

import pytest
import uvicorn

from agenthub.server import build_app


def _free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


@pytest.fixture
def http_address(hub):
    hub.s.token = "secret"
    server = uvicorn.Server(uvicorn.Config(build_app(hub), host="127.0.0.1", port=0,
                                           log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        for _ in range(100):
            if server.started:
                break
            time.sleep(0.05)
        assert server.started
        yield server.servers[0].sockets[0].getsockname()
    finally:
        server.should_exit = True
        thread.join(5)


def _raw_request(address, path, body=None, *, length=None, headers="", timeout=3):
    method = "GET" if body is None else "POST"
    if body is not None:
        headers += f"Content-Length: {len(body) if length is None else length}\r\n"
    with socket.create_connection(address, timeout=timeout) as sock:
        sock.sendall((f"{method} {path} HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                      f"Connection: close\r\n{headers}\r\n").encode())
        if body:
            time.sleep(0.01)
            sock.sendall(body)
        with http.client.HTTPResponse(sock) as response:
            response.begin()
            return response.status, json.loads(response.read())


@pytest.mark.parametrize("path,status,error", [
    ("/api/events", 403, "forbidden"),
    ("/mcp", 401, "unauthorized"),
])
def test_split_rejection(http_address, path, status, error):
    for _ in range(50):
        assert _raw_request(http_address, path, b"{}") == (status, {"error": error})


def test_rejection_timeout(http_address, monkeypatch):
    monkeypatch.setattr("agenthub.server._DRAIN_TIMEOUT", 0.1)
    start = time.monotonic()
    assert _raw_request(http_address, "/api/events", b"", length=10, timeout=0.8) == (
        403, {"error": "forbidden"})
    assert time.monotonic() - start >= 0.09


def test_rejection_size_limit(http_address, monkeypatch):
    monkeypatch.setattr("agenthub.server._DRAIN_LIMIT", 4)
    monkeypatch.setattr("agenthub.server._DRAIN_TIMEOUT", 5)
    assert _raw_request(http_address, "/api/events", b"12345", length=10, timeout=1) == (
        403, {"error": "forbidden"})


def test_raw_get_and_post(http_address):
    assert _raw_request(http_address, "/mcp", timeout=0.8) == (401, {"error": "unauthorized"})
    status, state = _raw_request(http_address, "/api/state")
    assert status == 200 and "calls" in state
    status, result = _raw_request(http_address, "/api/events", b'{"kind":"issue","title":"test"}',
                                  headers="X-AgentHub: 1\r\nContent-Type: application/json\r\n")
    assert status == 200 and result["trace_id"]


def test_mcp_over_http(hub, tmp_path):
    from mcp.client.client import Client

    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(build_app(hub), host="127.0.0.1", port=port,
                                           log_level="error"))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)

    def data(res):
        if res.structured_content is not None:
            sc = res.structured_content
            return sc.get("result", sc) if isinstance(sc, dict) and set(sc) == {"result"} else sc
        return json.loads(res.content[0].text)

    async def go():
        async with Client(f"http://127.0.0.1:{port}/mcp") as c:
            names = {t.name for t in (await c.list_tools()).tools}
            assert {"hub_register", "hub_send", "hub_inbox", "hub_call", "hub_result",
                    "hub_done", "hub_status", "hub_agents"} <= names
            me = data(await c.call_tool("hub_register", {"platform": "claude", "responsibility": "主控"}))
            aid = me["agent_id"]
            r = data(await c.call_tool("hub_call", {"caller_id": aid, "platform": "fake",
                                                    "responsibility": "写函数", "task": "做 X",
                                                    "cwd": str(tmp_path)}))
            res = data(await c.call_tool("hub_result", {"call_id": r["call_id"], "wait_sec": 20}))
            assert res["status"] == "done"
            data(await c.call_tool("hub_send", {"from_id": aid, "to_id": aid, "text": "hi"}))
            box = data(await c.call_tool("hub_inbox", {"agent_id": aid}))
            assert box["messages"][0]["text"] == "hi"
    try:
        asyncio.run(go())
        st = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state").read())
        assert len(st["calls"]) == 1 and st["calls"][0]["status"] == "done"
        assert "output" not in st["calls"][0]
        html = urllib.request.urlopen(f"http://127.0.0.1:{port}/console").read().decode()
        assert "AgentHub 控制台" in html
    finally:
        server.should_exit = True
        th.join(5)


def test_token_guard(hub):
    import urllib.error
    hub.s.token = "secret"
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(build_app(hub), host="127.0.0.1", port=port, log_level="error"))
    th = threading.Thread(target=server.run, daemon=True); th.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{port}/mcp", data=b"{}", method="POST",
                                     headers={"Content-Type": "application/json"})
        try:
            urllib.request.urlopen(req)
            assert False, "should be 401"
        except urllib.error.HTTPError as e:
            assert e.code == 401
        assert urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state").status == 200
    finally:
        server.should_exit = True; th.join(5)


def test_events_api_and_auto_dispatch(hub):
    import urllib.error
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(build_app(hub), host="127.0.0.1", port=port, log_level="error"))
    th = threading.Thread(target=server.run, daemon=True); th.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)

    def post(body, headers):
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/events", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json", **headers}, method="POST")
        return json.loads(urllib.request.urlopen(req).read())

    try:
        ev = {"kind": "issue", "title": "页面报错", "body": "点保存就 500"}
        try:
            post(ev, {})
            assert False, "没带 X-AgentHub 头应被拒绝"
        except urllib.error.HTTPError as e:
            assert e.code == 403
        try:
            post({**ev, "source": "agent"}, {"X-AgentHub": "1"})
            assert False
        except urllib.error.HTTPError as e:
            assert e.code == 400
        r = post(ev, {"X-AgentHub": "1"})
        tid = r["trace_id"]
        # 服务启动时已经起了调度循环，工单会被自动派出去
        for _ in range(200):
            d = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/tickets/{tid}").read())
            if d["status"] == "done":
                break
            time.sleep(0.05)
        assert d["status"] == "done" and d["steps"] and "payload" not in d
        st = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state").read())
        assert st["tickets"][0]["trace_id"] == tid and "demo" in st["projects"]
    finally:
        server.should_exit = True
        th.join(5)


def test_decision_api_requires_header(hub):
    import urllib.error
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(build_app(hub), host="127.0.0.1", port=port, log_level="error"))
    th = threading.Thread(target=server.run, daemon=True); th.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)

    def post(path, body, headers):
        req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json", **headers}, method="POST")
        try:
            return 200, json.loads(urllib.request.urlopen(req).read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    try:
        r = hub.auto.ingest({"kind": "weird", "title": "没有规则"}, "manual")
        tid = r["trace_id"]
        assert post(f"/api/tickets/{tid}/decision", {"action": "close"}, {})[0] == 403
        assert post(f"/api/projects/demo/push", {}, {})[0] == 403
        code, d = post(f"/api/tickets/{tid}/decision", {"action": "merge"}, {"X-AgentHub": "1"})
        assert code == 400
        st = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state").read())
        assert [o["action"] for o in st["decisions"][0]["options"]] == ["close"]
        code, d = post(f"/api/tickets/{tid}/decision", {"action": "close", "note": "不用管"}, {"X-AgentHub": "1"})
        assert code == 200 and hub.store.ticket(tid)["status"] == "closed"
    finally:
        server.should_exit = True
        th.join(5)
