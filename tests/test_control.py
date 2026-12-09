"""控制和可见性：hub_cancel、hub_calls、进度字段、写权限审批通知。"""
import asyncio
import json
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request

import uvicorn

from agenthub import runner
from agenthub.config import Settings
from agenthub.server import Hub, build_app
from agenthub.store import Store
from conftest import make_rules


def new_hub(tmp_path, specs) -> Hub:
    return Hub(Settings(home=tmp_path), store=Store(tmp_path / "hub.db"), agents=specs,
               rules=make_rules())


async def wait_for(cond, secs=10):
    for _ in range(int(secs * 20)):
        if cond():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("条件没有在时限内成立")


def test_cancel_running_process(hub, tmp_path):
    async def go():
        main = hub.register("claude", "主控")["agent_id"]
        r = await hub.call(main, "fake", "长任务", "SLEEP", str(tmp_path))
        sub = r["sub_agent_id"]
        await wait_for(lambda: sub in hub.procs)
        t0 = time.monotonic()
        assert hub.cancel(main, r["call_id"], "不要了")["status"] == "cancelled"
        res = await hub.result(r["call_id"])
        assert res["status"] == "cancelled" and "不要了" in res["summary"] and "上级" in res["summary"]
        await wait_for(lambda: sub not in hub.procs, 3)       # 进程被杀并清掉
        await asyncio.sleep(0.3)
        assert time.monotonic() - t0 < 5
        assert hub.store.call(r["call_id"])["status"] == "cancelled"   # _run 收尾没有覆盖
        a = hub.store.agent(sub)
        assert a["status"] == "failed" and a["note"] == "已取消"
        assert hub.store.agent(main)["status"] == "working"
        assert "error" in hub.cancel(main, r["call_id"])               # 终态再取消
    asyncio.run(go())


def test_cancel_validation(hub, tmp_path):
    async def go():
        main = hub.register("claude", "主控")["agent_id"]
        other = hub.register("claude", "别人")["agent_id"]
        r = await hub.call(main, "fake", "x", "SLEEP", str(tmp_path))
        assert "error" in hub.cancel(other, r["call_id"])
        assert "error" in hub.cancel(main, "nope")
        hub.cancel(main, r["call_id"])
    asyncio.run(go())


def test_cancel_pending_write_request(hub, tmp_path):
    async def go():
        main = hub.register("claude", "主控")["agent_id"]
        r = await hub.call(main, "fake", "要写", "x", str(tmp_path), write=True)
        assert r["write"] == "pending" and r["call_id"] in hub.write_requests
        assert hub.cancel(main, r["call_id"])["ok"]
        assert hub.write_requests == {} and hub.write_pending() == []
        await asyncio.sleep(0.3)
        assert hub.store.call(r["call_id"])["status"] == "cancelled"
        assert "error" in hub.decide_write(r["call_id"], "allow")
        assert r["sub_agent_id"] not in hub.procs
    asyncio.run(go())


def test_cancel_wakes_blocked_ask(hub, tmp_path):
    async def go():
        main = hub.register("claude", "主控")["agent_id"]
        r = await hub.call(main, "fake", "审核", "SLEEP", str(tmp_path))
        asker = asyncio.create_task(hub.ask(r["sub_agent_id"], "行吗", wait_sec=20))
        await asyncio.sleep(0.3)
        assert hub.store.call(r["call_id"])["status"] == "waiting_for_parent"
        assert hub.cancel(main, r["call_id"], "算了")["ok"]
        assert await asker == {"reply": None, "cancelled": True}
    asyncio.run(go())


def test_http_cancel(hub, tmp_path):
    port = socket.socket(); port.bind(("127.0.0.1", 0)); p = port.getsockname()[1]; port.close()
    server = uvicorn.Server(uvicorn.Config(build_app(hub), host="127.0.0.1", port=p, log_level="error"))
    th = threading.Thread(target=server.run, daemon=True); th.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    main = hub.register("claude", "主控")["agent_id"]
    cid = hub.store.start_call(main, hub.store.register("fake", "x", role="sub", parent_id=main)["id"],
                               "fake", "x")

    def post(call_id):
        req = urllib.request.Request(f"http://127.0.0.1:{p}/api/calls/{call_id}/cancel",
                                     data='{"reason":"手动"}'.encode(), method="POST",
                                     headers={"Content-Type": "application/json", "X-AgentHub": "1"})
        try:
            return json.loads(urllib.request.urlopen(req).read())
        except urllib.error.HTTPError as e:
            return json.loads(e.read())
    try:
        assert post(cid)["status"] == "cancelled"
        assert "控制台" in hub.store.call(cid)["summary"]
        assert "error" in post(cid)
    finally:
        server.should_exit = True
        th.join(5)


def test_hub_calls_and_progress(hub, tmp_path):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "new.txt").write_text("x", encoding="utf-8")

    async def go():
        main = hub.register("claude", "主控")["agent_id"]
        r1 = await hub.call(main, "fake", "跑着", "SLEEP", str(tmp_path))
        r2 = await hub.call(main, "fake", "很快", "hi", str(tmp_path))
        await hub.result(r2["call_id"], wait_sec=20)
        hub.store.set_status(r1["sub_agent_id"], "working", note="读代码中")
        res = await hub.result(r1["call_id"])
        assert res["status"] == "running" and res["note"] == "读代码中"
        assert res["heartbeat_sec"] <= 2 and "new.txt" in res["changed_files"]
        lst = hub.calls_brief()["calls"]
        assert len(lst) == 2 and {"call_id", "status", "sub_agent_id", "started_at", "tokens"} <= set(lst[0])
        act = hub.calls_brief(status="active")["calls"]
        assert [c["call_id"] for c in act] == [r1["call_id"]] and "elapsed_sec" in act[0]
        assert [c["call_id"] for c in hub.calls_brief(status="done")["calls"]] == [r2["call_id"]]
        assert "duration_sec" in hub.calls_brief(status="done")["calls"][0]
        assert hub.calls_brief(caller_id="nobody")["calls"] == []
        await hub.ask(r1["sub_agent_id"], "x" * 150)
        w = hub.calls_brief(status="waiting_for_parent")["calls"][0]
        assert len(w["question"]) == 100
        hub.cancel(main, r1["call_id"])
    asyncio.run(go())


def test_write_decision_notifies_caller(hub, tmp_path):
    async def go():
        main = hub.register("claude", "主控")["agent_id"]
        r = await hub.call(main, "fake", "写", "x", str(tmp_path), write=True)
        assert hub.calls_brief()["calls"][0]["write"] == "pending"
        assert hub.decide_write(r["call_id"], "allow")["ok"]
        res = await hub.result(r["call_id"], wait_sec=20)
        assert res["status"] == "done" and res["write_decision"] == "allow"
        msgs = hub.inbox(main)["messages"]
        assert msgs[0]["from"] == "agenthub" and r["call_id"] in msgs[0]["text"] and "已允许写入" in msgs[0]["text"]
        r2 = await hub.call(main, "fake", "写2", "x", str(tmp_path), write=True)
        hub.decide_write(r2["call_id"], "deny")
        res = await hub.result(r2["call_id"], wait_sec=20)
        assert res["status"] == "failed" and res["write_decision"] == "deny"
        assert "被拒绝" in hub.inbox(main)["messages"][0]["text"]
        assert hub.calls_brief(status="failed")["calls"][0]["write_decision"] == "deny"
        assert hub.snapshot()["comms"]   # 系统发件人不影响控制台数据
    asyncio.run(go())
