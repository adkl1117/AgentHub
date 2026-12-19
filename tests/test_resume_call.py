"""跨调用续跑：用假 CLI 验证命令和提示，用固定用量验证记账。"""
import asyncio
import time

import pytest

from agenthub.runner import RunResult, parse_session
from agenthub.server import RESUME_SEP
from test_continue import new_hub, wait_session


def setup_call(tmp_path):
    hub = new_hub(tmp_path)
    main = hub.register("fake", "主控")["agent_id"]
    return hub, dict(caller_id=main, platform="fake", responsibility="检查", task="任务", cwd=str(tmp_path))


async def done(hub, **kw):
    call = await hub.call(**kw)
    result = await hub.result(call["call_id"], wait_sec=10)
    assert result["status"] == "done"
    return call, result


def test_restart_and_race(tmp_path):
    async def run():
        hub, args = setup_call(tmp_path)
        first, _ = await done(hub, **args, model="m", effort="high")
        hub.store._x("ALTER TABLE calls DROP COLUMN resumed_from")
        hub = new_hub(tmp_path)
        args.update(resume_call_id=first["call_id"], cwd=str(tmp_path) + "/.")
        calls = await asyncio.gather(hub.call(**args), hub.call(**args))
        second, = [c for c in calls if "error" not in c]
        assert second["resumed_from"] == first["call_id"]
        assert all(first[k] != second[k] for k in ("call_id", "sub_agent_id"))
        result = await hub.result(second["call_id"], wait_sec=10)
        output = result["output"]
        assert "resumed sess-fake" in output and "作废" in output and "重新读" in output
        assert second["sub_agent_id"] in output and RESUME_SEP not in output
        row = hub.store.call(second["call_id"])
        assert row["model_req"] == "m" and row["effort"] == "high"
        assert "error" in await hub.call(**args)
    asyncio.run(run())


@pytest.mark.parametrize("reason", [
    "missing", "caller", "platform", "cwd", "status", "session_id", "bridge", "unsupported",
    "team", "old_team", "write", "paths", "model", "effort", "expired", "custom", "usage",
    "failed", "cancelled", "running", "waiting_for_parent",
])
def test_refuse(tmp_path, reason):
    async def run():
        hub, args = setup_call(tmp_path)
        first, _ = await done(hub, **args)
        cid = first["call_id"]
        args.update(resume_call_id=cid)
        spec = hub.specs["fake"]
        if reason == "missing":
            args["resume_call_id"] = "missing"
        elif reason == "caller":
            args["caller_id"] = hub.register("fake", "另一个")["agent_id"]
        elif reason == "platform":
            hub.specs["other"] = spec
            args["platform"] = "other"
        elif reason == "cwd":
            args["cwd"] = str(tmp_path.parent)
        elif reason == "status":
            hub.store.update_call(cid, status="failed")
        elif reason == "session_id":
            hub.store.update_call(cid, session_id=None)
        elif reason == "bridge":
            spec.update(mode="bridge")
            hub.bridge_seen["fake"] = time.time()
        elif reason == "unsupported":
            spec.pop("resume")
        elif reason == "team":
            spec.update(team=True)
            args.update(team=[dict(name="tester", responsibility="测试")])
        elif reason == "old_team":
            hub.store.update_call(cid, team="[{}]")
        elif reason == "write":
            args.update(write=True)
        elif reason == "paths":
            hub.store.update_call(cid, write_flag=1, write_paths='["a"]')
            args.update(write=True, write_paths=["b"])
        elif reason in ("model", "effort"):
            args[reason] = "different"
        elif reason in ("expired", "custom"):
            if reason == "custom":
                spec["resume_within_min"] = 1
            age = 120 if reason == "custom" else 1201
            hub.store._x("UPDATE calls SET ended_at=? WHERE id=?", (time.time() - age, cid))
        elif reason == "usage":
            spec.update(tokens_cumulative=True)
        else:
            other = hub.store.start_call(args["caller_id"], "other", "fake", "检查")
            hub.store.update_call(other, status=reason, session_id="sess-fake")
        before = hub.store.agents(False), hub.store.calls()
        assert "error" in await hub.call(**args)
        assert before == (hub.store.agents(False), hub.store.calls())
    asyncio.run(run())


def test_bridge_update_rejects_cli(tmp_path):
    hub, args = setup_call(tmp_path)
    first, _ = asyncio.run(done(hub, **args))
    cid = first["call_id"]
    assert "error" in hub.bridge_update(cid, "started", "对话 deadbeef")
    assert hub.store.call(cid)["session_id"] == "sess-fake" and cid not in hub.bridge_events


@pytest.mark.parametrize("decision", ["deny", "timeout"])
def test_unstarted_resume_releases_session(tmp_path, decision):
    async def run():
        hub, args = setup_call(tmp_path)
        args.update(write=True, write_paths=["a"])
        first, _ = await done(hub, **args, grant_write=True)
        hub.allow_write = False
        args.update(resume_call_id=first["call_id"])
        if decision == "timeout":
            hub.WRITE_ASK_SEC = 0
        call = await hub.call(**args)
        cid = call["call_id"]
        assert call["write"] == "pending"
        if decision == "deny":
            hub.decide_write(cid, "deny")
        assert (await hub.result(cid, wait_sec=10))["status"] == "failed"
        row = hub.store.call(cid)
        assert row["write_decision"] == decision and row["resumed_from"] is row["session_id"] is None
        await done(hub, **args, grant_write=True)
    asyncio.run(run())


def test_pending_readonly(tmp_path):
    async def run():
        hub, args = setup_call(tmp_path)
        first, _ = await done(hub, **args, write=True, grant_write=True, write_paths=["a", "b"])
        hub.allow_write = False
        args.update(write=True, write_paths=["b", "./a"], resume_call_id=first["call_id"])
        call = await hub.call(**args)
        cid = call["call_id"]
        assert call["write"] == "pending" and hub.store.call(cid)["session_id"] == "sess-fake"
        assert not hub.store.session_available(hub.store.call(first["call_id"]))
        hub.decide_write(cid, "readonly")
        result = await hub.result(cid, wait_sec=10)
        assert "这次只读运行" in result["output"] and "resumed sess-fake" in result["output"]
        assert hub.store.call(cid)["write_flag"] == 0
    asyncio.run(run())


def test_chain_and_question(tmp_path, monkeypatch):
    usage = iter([1000, 1200, 1500, 1600, 1800, 2000])
    def agent(*a, **kw):
        n = next(usage)
        return RunResult("done", str(n), tokens=n, session_id="s" if n < 2000 else "other")
    monkeypatch.setattr("agenthub.server.run_agent", agent)

    async def run():
        hub, args = setup_call(tmp_path)
        hub.specs["fake"]["tokens_cumulative"] = True
        total = 0
        for expected in [1000, 200, 300]:
            call, result = await done(hub, **args)
            args.update(resume_call_id=call["call_id"])
            assert hub.store.call(call["call_id"])["session_tokens_base"] == total
            assert result["tokens"] == expected
            total += result["tokens"]
        assert total == 1500
        call = await hub.call(**args)
        cid = call["call_id"]
        assert (await hub.ask(call["sub_agent_id"], "继续？"))["ok"]
        await wait_session(hub, cid)
        assert hub.store.call(cid)["tokens"] == 100
        assert (await hub.continue_call(args["caller_id"], cid, "好"))["mode"] == "resume"
        assert (await hub.result(cid, wait_sec=10))["tokens"] == 300
        args.update(resume_call_id=cid)
        last, result = await done(hub, **args)
        row = hub.store.call(last["call_id"])
        assert row["session_id"] == "other" and row["session_tokens"] is result["tokens"] is None
        assert "error" in await hub.call(**args)
    asyncio.run(run())


def test_session_header():
    spec = {"session_from": r"regex:session id: (\w+)"}
    body = "session id: fake\nsession id: last"
    assert parse_session(spec, body, "session id: real\n" + body) == "real"
    assert parse_session(spec, body, "") == "last"
