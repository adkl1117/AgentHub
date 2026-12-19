"""按请求授权写权限：write=True 的调用先挂在控制台，用户逐个决定。"""
import asyncio
import json
import socket
import threading
import time
import urllib.error
import urllib.request

import uvicorn

from agenthub import server as srv
from agenthub.runner import RunResult


def _spy(monkeypatch):
    seen = []

    def fake_run(spec, prompt, cwd, write, timeout_s, env):
        seen.append({"write": write, "prompt": prompt})
        return RunResult("done", "ok")
    monkeypatch.setattr(srv, "run_agent", fake_run)
    return seen


async def _pending(hub, main, cwd):
    r = await hub.call(main, "fake", "改 README", "把标题改成 X", cwd, write=True)
    assert r["write"] == "pending"
    await asyncio.sleep(0.05)
    assert (await hub.result(r["call_id"]))["write"] == "pending"
    reqs = hub.snapshot()["write_requests"]
    assert [q["call_id"] for q in reqs] == [r["call_id"]]
    assert reqs[0]["task"] == "把标题改成 X" and reqs[0]["caller_platform"] == "claude"
    assert hub.store.agent(r["sub_agent_id"])["note"] == "等待你授权写权限"
    return r


def test_allow_runs_with_write(hub, tmp_path, monkeypatch):
    seen = _spy(monkeypatch)

    async def go():
        main = hub.register("claude", "主控")["agent_id"]
        r = await _pending(hub, main, str(tmp_path))
        assert seen == []                      # 没批准前不启动
        assert hub.decide_write(r["call_id"], "allow")["ok"]
        assert "error" in hub.decide_write(r["call_id"], "deny")   # 只能决定一次
        res = await hub.result(r["call_id"], wait_sec=10)
        assert res["status"] == "done"
        assert seen[0]["write"] is True
        assert hub.snapshot()["write_requests"] == []
    asyncio.run(go())


def test_readonly_runs_without_write(hub, tmp_path, monkeypatch):
    seen = _spy(monkeypatch)

    async def go():
        main = hub.register("claude", "主控")["agent_id"]
        r = await _pending(hub, main, str(tmp_path))
        hub.decide_write(r["call_id"], "readonly")
        res = await hub.result(r["call_id"], wait_sec=10)
        assert res["status"] == "done"
        assert seen[0]["write"] is False and "只读运行" in seen[0]["prompt"]
        assert "只读任务：不写任何文件，包括笔记" in seen[0]["prompt"]
        assert ".agenthub/notes/" not in seen[0]["prompt"]
    asyncio.run(go())


def test_deny_and_timeout(hub, tmp_path, monkeypatch):
    seen = _spy(monkeypatch)

    async def go():
        main = hub.register("claude", "主控")["agent_id"]
        r = await _pending(hub, main, str(tmp_path))
        assert "error" in hub.decide_write(r["call_id"], "maybe")
        hub.decide_write(r["call_id"], "deny")
        res = await hub.result(r["call_id"], wait_sec=10)
        assert res["status"] == "failed" and "拒绝" in res["summary"]
        assert hub.store.agent(main)["status"] == "working"
        hub.WRITE_ASK_SEC = 0.2
        r2 = await hub.call(main, "fake", "x", "y", str(tmp_path), write=True)
        res2 = await hub.result(r2["call_id"], wait_sec=10)
        assert res2["status"] == "failed" and "没人授权" in res2["summary"]
        assert seen == []
    asyncio.run(go())


def test_global_switch_skips_asking(hub, tmp_path, monkeypatch):
    seen = _spy(monkeypatch)
    hub.allow_write = True

    async def go():
        main = hub.register("claude", "主控")["agent_id"]
        r = await hub.call(main, "fake", "x", "y", str(tmp_path), write=True)
        assert "write" not in r
        await hub.result(r["call_id"], wait_sec=10)
        assert seen[0]["write"] is True and hub.snapshot()["write_default"] == "allow"
    asyncio.run(go())


def test_http_decision(hub, tmp_path, monkeypatch):
    seen = _spy(monkeypatch)
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    server = uvicorn.Server(uvicorn.Config(srv.build_app(hub), host="127.0.0.1", port=port,
                                           log_level="error"))

    def post(path, body, header=True):
        h = {"Content-Type": "application/json"}
        if header:
            h["X-AgentHub"] = "1"
        req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", json.dumps(body).encode(), h)
        try:
            return json.loads(urllib.request.urlopen(req).read())
        except urllib.error.HTTPError as e:
            return {"status": e.code, **json.loads(e.read())}

    def get_state():
        return json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state").read())

    async def go():
        task = asyncio.create_task(server.serve())   # 服务和调用在同一个事件循环里，和真实运行一致
        while not server.started:
            await asyncio.sleep(0.05)
        try:
            main = hub.register("claude", "主控")["agent_id"]
            r = await hub.call(main, "fake", "改 README", "t", str(tmp_path), write=True)
            st = await asyncio.to_thread(get_state)
            assert st["write_requests"][0]["call_id"] == r["call_id"] and st["write_default"] == "ask"
            url = f"/api/calls/{r['call_id']}/write"
            assert (await asyncio.to_thread(post, url, {"action": "allow"}, False))["status"] == 403
            assert (await asyncio.to_thread(post, url, {"action": "allow"}))["ok"]
            assert (await hub.result(r["call_id"], wait_sec=10))["status"] == "done"
            assert seen[0]["write"] is True
        finally:
            server.should_exit = True
            await task
    asyncio.run(go())

def test_note_prompt_by_effective_paths(hub, tmp_path, monkeypatch):
    seen = _spy(monkeypatch)
    hub.allow_write = True

    async def go():
        main = hub.register("claude", "主控")["agent_id"]
        for paths in (None, ["src"], [".agenthub/notes"]):
            r = await hub.call(main, "fake", "测试", "x", str(tmp_path), write=bool(paths), write_paths=paths)
            assert (await hub.result(r["call_id"], 10))["status"] == "done"
            prompt = seen[-1]["prompt"]
            assert "写结论、依据和产出文件路径" in prompt
            if paths is None:
                assert "只读任务：不写任何文件，包括笔记；结论和依据写在最终回复里" in prompt
            elif paths == ["src"]:
                assert "不写笔记文件" in prompt and ".agenthub/notes/" not in prompt
            else:
                assert f".agenthub/notes/{r['sub_agent_id']}.md" in prompt

    asyncio.run(go())
