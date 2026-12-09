"""hub_agents 参数容错、agent 过期与恢复、成本汇总、自报 token。"""
import asyncio
import json
import socket
import threading
import time
import urllib.request

import uvicorn
from starlette.testclient import TestClient

from agenthub.server import build_app, build_server


def _seed_agents(hub, n=65):
    st = ["working", "waiting", "idle", "done", "failed", "expired"]
    ids = []
    for i in range(n):
        a = hub.store.register("claude" if i % 2 else "codex-deepseek", f"职责{i}：写中文函数",
                               role="sub" if i % 3 else "main")
        hub.store.set_status(a["id"], st[i % 6], note=("备注" if i % 4 else ""))
        ids.append(a["id"])
    return ids


def test_hub_agents_active_only_variants(hub):
    _seed_agents(hub)
    for v in (False, "false", "False", "0", 0):
        r = hub.list_agents(v)
        assert 0 < len(r["agents"]) <= 50
        assert {a["status"] for a in r["agents"]} & {"done", "failed", "expired"}
        json.dumps(r, ensure_ascii=False)
    for v in (True, "true", None, "garbage"):
        assert {a["status"] for a in hub.list_agents(v)["agents"]} <= {"working", "waiting", "idle"}


def test_hub_agents_over_http_all_paths(hub):
    """MCP Client / 原始 JSON-RPC（false、"false"）/ stdio_proxy._post 都应 200 且不报错。"""
    from mcp.client.client import Client
    from agenthub import stdio_proxy
    _seed_agents(hub)
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    server = uvicorn.Server(uvicorn.Config(build_app(hub), host="127.0.0.1", port=port, log_level="error"))
    th = threading.Thread(target=server.run, daemon=True); th.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)

    def raw(v):
        body = {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                "params": {"name": "hub_agents", "arguments": {"active_only": v}}}
        r = urllib.request.Request(f"http://127.0.0.1:{port}/mcp", json.dumps(body).encode(),
                                   {"Content-Type": "application/json",
                                    "Accept": "application/json, text/event-stream"}, method="POST")
        resp = urllib.request.urlopen(r)
        assert resp.status == 200
        txt = resp.read().decode()
        assert '"isError":true' not in txt and "Error executing" not in txt
        return txt

    async def go():
        async with Client(f"http://127.0.0.1:{port}/mcp") as c:
            for args in ({"active_only": False}, {"active_only": "false"}, {}):
                res = await c.call_tool("hub_agents", args)
                assert not res.is_error
    try:
        asyncio.run(go())
        for v in (False, "false", "False"):
            raw(v)
        import contextlib, io
        stdio_proxy.URL = f"http://127.0.0.1:{port}/mcp"
        line = json.dumps({"jsonrpc": "2.0", "id": 9, "method": "tools/call",
                           "params": {"name": "hub_agents", "arguments": {"active_only": False}}})
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            stdio_proxy._post(json.loads(line), line, "")
        assert "error" not in json.loads(buf.getvalue())
    finally:
        server.should_exit = True
        th.join(5)


def _age(hub, agent_id, hours):
    hub.store._x("UPDATE agents SET last_seen=? WHERE id=?", (time.time() - hours * 3600, agent_id))


def test_expire_and_restore(hub):
    assert hub.s.stale_agent_hours == 6
    a = hub.register("claude", "主控")["agent_id"]
    b = hub.register("claude", "新的")["agent_id"]
    d = hub.register("claude", "已完成的")["agent_id"]
    hub.store.set_status(d, "done")
    _age(hub, a, 7); _age(hub, d, 7)
    assert hub.expire_stale() == 1
    ag = hub.store.agent(a)
    assert ag["status"] == "expired" and "超过 6 小时无活动，已标记过期" in ag["note"] and ag["ended_at"]
    assert hub.store.agent(b)["status"] == "working" and hub.store.agent(d)["status"] == "done"
    assert a not in [x["id"] for x in hub.store.agents(active_only=True)]
    assert a in [x["id"] for x in hub.list_agents(False)["agents"]]
    # 旧 id 再 register 恢复
    assert hub.register("claude", "回来了", agent_id=a)["agent_id"] == a
    ag = hub.store.agent(a)
    assert ag["status"] == "working" and ag["ended_at"] is None and ag["note"] == ""
    # hub_status 也能恢复
    _age(hub, a, 7); hub.expire_stale()
    assert hub.store.agent(a)["status"] == "expired"
    assert hub.status(a, "working", "继续")["ok"]
    assert hub.store.agent(a)["status"] == "working"


def test_no_expire_with_active_call(hub):
    main = hub.register("claude", "主控")["agent_id"]
    sub = hub.store.register("fake", "子", role="sub", parent_id=main)["id"]
    cid = hub.store.start_call(main, sub, "fake", "x")
    _age(hub, main, 10); _age(hub, sub, 10)
    assert hub.expire_stale() == 0
    hub.store.update_call(cid, status="waiting_for_parent")
    assert hub.expire_stale() == 0
    hub.store.finish_call(cid, "done", "ok", "ok")
    assert hub.expire_stale() == 2


def test_expire_on_startup(tmp_path, specs):
    from agenthub.config import Settings
    from agenthub.server import Hub
    from agenthub.store import Store
    from conftest import make_rules
    st = Store(tmp_path / "hub.db")
    a = st.register("claude", "旧")["id"]
    st._x("UPDATE agents SET last_seen=? WHERE id=?", (time.time() - 86400, a))
    h = Hub(Settings(home=tmp_path), store=st, agents=specs, rules=make_rules())
    assert h.store.agent(a)["status"] == "expired"


def _call(hub, platform, status, tokens, secs, model=None, source=None):
    cid = hub.store.start_call("c", "s", platform, "x")
    hub.store.finish_call(cid, status, "", "", tokens)
    fields = {**({"tokens_source": source} if source else {}), **({"model": model} if model else {})}
    if fields:
        hub.store.update_call(cid, **fields)
    now = time.time()
    hub.store._x("UPDATE calls SET started_at=?, ended_at=? WHERE id=?", (now - secs - 5, now - 5, cid))
    return cid


def test_costs_summary(hub):
    _call(hub, "claude", "done", 1000, 10, "opus")
    _call(hub, "claude", "done", 3000, 30, "opus")
    _call(hub, "claude", "failed", None, 20, "sonnet")
    _call(hub, "antigravity", "done", 500, 60, "flash", source="self_reported")
    _call(hub, "antigravity", "timeout", None, 40)
    running = hub.store.start_call("c", "s", "claude", "还在跑")    # 非终态不统计
    old = _call(hub, "claude", "done", 99999, 1)
    hub.store._x("UPDATE calls SET started_at=? WHERE id=?", (time.time() - 30 * 86400, old))
    r = hub.costs(7)
    p = {x["platform"]: x for x in r["by_platform"]}
    c = p["claude"]
    assert (c["calls"], c["ok"], c["failed"], c["tokens_total"], c["tokens_avg"], c["calls_without_tokens"]) == (3, 2, 1, 4000, 2000, 1)
    assert c["total_sec"] == 60 and c["avg_sec"] == 20
    a = p["antigravity"]
    assert (a["calls"], a["ok"], a["failed"], a["tokens_total"], a["calls_without_tokens"], a["self_reported_calls"]) == (2, 1, 1, 500, 1, 1)
    assert c["self_reported_calls"] == 0
    m = {(x["platform"], x["model"]): x for x in r["by_model"]}
    assert m[("claude", "opus")]["calls"] == 2 and m[("claude", "opus")]["tokens_total"] == 4000
    assert m[("antigravity", "(未知)")]["calls"] == 1
    assert hub.costs(60)["by_platform"][0]["calls"] >= 3
    # HTTP 接口和 MCP 工具
    cl = TestClient(build_app(hub))
    assert cl.get("/api/costs?days=7").json()["by_platform"][0]["platform"] == "claude"
    assert "hub_costs" in {t.name for t in asyncio.run(build_server(hub).list_tools())}


def test_self_reported_tokens(hub):
    main = hub.register("claude", "主控")["agent_id"]
    sub = hub.store.register("antigravity", "查资料", role="sub", parent_id=main)["id"]
    cid = hub.store.start_call(main, sub, "antigravity", "查资料")
    assert "error" in hub.done(sub, "完成", tokens=-5)
    assert hub.done(sub, "完成", tokens=1234)["ok"]
    c = hub.store.call(cid)
    assert c["tokens"] == 1234 and c["tokens_source"] == "self_reported"
    hub._finish_call(cid, "done", "完成", "完成", c["tokens"])
    c = hub.store.call(cid)
    assert c["tokens"] == 1234 and c["tokens_source"] == "self_reported"
    assert hub.costs(1)["by_platform"][0]["self_reported_calls"] == 1
    # 命令行解析的记为 parsed；正在跑的命令行子进程不接受自报
    cid2 = hub.store.start_call(main, sub, "fake", "x")
    hub.store.finish_call(cid2, "done", "", "", 77)
    assert hub.store.call(cid2)["tokens_source"] == "parsed"
    sub2 = hub.store.register("fake", "命令行", role="sub", parent_id=main)["id"]
    cid3 = hub.store.start_call(main, sub2, "fake", "y")
    hub.running_cli.add(cid3)
    hub.done(sub2, "完成", tokens=999)
    assert hub.store.call(cid3)["tokens"] is None
