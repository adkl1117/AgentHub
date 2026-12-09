"""waiting_for_parent + hub_ask / hub_continue：子 agent 提问、上级答复、用原会话续跑。"""
import asyncio
import sys
import time

from agenthub.config import Settings
from agenthub.runner import build_command, can_resume, parse_session
from agenthub.server import Hub
from agenthub.store import Store
from conftest import FAKE, make_rules


def rspecs():
    return {"fake": {"cmd": [sys.executable, FAKE], "prompt_via": "stdin", "parse": "json:result",
                     "session_from": "json:session_id", "resume": ["--resume", "{session_id}"]}}


def new_hub(tmp_path, specs=None) -> Hub:
    return Hub(Settings(home=tmp_path), store=Store(tmp_path / "hub.db"),
               agents=specs or rspecs(), rules=make_rules())


async def start_and_ask(hub, tmp_path, question="能合并吗？"):
    main = hub.register("claude", "主控")["agent_id"]
    r = await hub.call(main, "fake", "审核", "ASK_PARENT 请审核", str(tmp_path), write=False)
    assert (await hub.ask(r["sub_agent_id"], question))["ok"]
    return main, r


async def wait_session(hub, call_id):
    for _ in range(100):   # 等这一轮子进程结束并存下会话 id
        if hub.store.call(call_id)["session_id"] and call_id not in hub.running_cli:
            return
        await asyncio.sleep(0.1)
    raise AssertionError("子进程没有按时结束")


def test_ask_then_continue_resumes(tmp_path):
    hub = new_hub(tmp_path)

    async def go():
        main, r = await start_and_ask(hub, tmp_path)
        res = await hub.result(r["call_id"], wait_sec=20)
        assert res["status"] == "waiting_for_parent" and res["question"] == "能合并吗？"
        assert res["sub_agent_id"] == r["sub_agent_id"] and "hub_continue" in res["hint"]
        await wait_session(hub, r["call_id"])
        assert hub.store.call(r["call_id"])["status"] == "waiting_for_parent"
        assert hub.store.agent(r["sub_agent_id"])["status"] == "waiting"
        out = await hub.continue_call(main, r["call_id"], "可以，合并吧")
        assert out["mode"] == "resume"
        fin = await hub.result(r["call_id"], wait_sec=20)
        assert fin["status"] == "done"
        assert "resumed sess-fake" in fin["output"] and "可以，合并吧" in fin["output"]
        assert fin["output"].startswith("asked parent")          # 提问那轮的输出也保留
        assert "\n--- 上级答复后续跑 ---\n" in fin["output"]
        assert "上级答复后续跑" in open(fin["output_path"], encoding="utf-8").read()
        assert hub.store.call(r["call_id"])["timeout_s"] == 60 * hub.s.default_timeout_min
        assert fin["tokens"] == 3000          # 两轮之和
    asyncio.run(go())


def test_live_ask_blocks_until_reply(tmp_path):
    hub = new_hub(tmp_path)

    async def go():
        main = hub.register("claude", "主控")["agent_id"]
        r = await hub.call(main, "fake", "审核", "ASK_PARENT", str(tmp_path))
        asker = asyncio.create_task(hub.ask(r["sub_agent_id"], "行吗？", wait_sec=20))
        await asyncio.sleep(0.3)
        assert hub.store.call(r["call_id"])["status"] == "waiting_for_parent"
        out = await hub.continue_call(main, r["call_id"], "行")
        assert out["mode"] == "live"
        assert await asker == {"reply": "行"}
        assert hub.store.call(r["call_id"])["status"] == "running"
    asyncio.run(go())


def test_ask_wait_timeout_then_same_question(tmp_path):
    hub = new_hub(tmp_path)

    async def go():
        main = hub.register("claude", "主控")["agent_id"]
        r = await hub.call(main, "fake", "审核", "ASK_PARENT", str(tmp_path))
        out = await hub.ask(r["sub_agent_id"], "q", wait_sec=1)
        assert out["reply"] is None
        t0 = hub.store.call(r["call_id"])["asked_at"]
        again = asyncio.create_task(hub.ask(r["sub_agent_id"], "q", wait_sec=20))   # 同一问题不重复登记
        await asyncio.sleep(0.2)
        assert hub.store.call(r["call_id"])["asked_at"] == t0
        await hub.continue_call(main, r["call_id"], "ok")
        assert (await again)["reply"] == "ok"
    asyncio.run(go())


def test_result_wait_wakes_on_ask(tmp_path):
    hub = new_hub(tmp_path)

    async def go():
        main = hub.register("claude", "主控")["agent_id"]
        r = await hub.call(main, "fake", "审核", "ASK_PARENT", str(tmp_path))
        waiter = asyncio.create_task(hub.result(r["call_id"], wait_sec=20))
        await asyncio.sleep(0.3)
        t0 = time.monotonic()
        await hub.ask(r["sub_agent_id"], "来一下")
        res = await waiter
        assert res["status"] == "waiting_for_parent"
        assert time.monotonic() - t0 < 3
    asyncio.run(go())


def test_continue_validation(tmp_path):
    hub = new_hub(tmp_path)

    async def go():
        main = hub.register("claude", "主控")["agent_id"]
        other = hub.register("claude", "别人")["agent_id"]
        r = await hub.call(main, "fake", "审核", "ASK_PARENT", str(tmp_path))
        assert "error" in await hub.continue_call(main, r["call_id"], "x")   # 还在 running
        await hub.ask(r["sub_agent_id"], "q")
        assert "error" in await hub.continue_call(other, r["call_id"], "x")  # 不是 caller
        assert "error" in await hub.continue_call(main, "nope", "x")
        assert "error" in await hub.ask(r["sub_agent_id"], "x" * 3000)
        assert "error" in await hub.continue_call(main, r["call_id"], "x")   # 子进程这一轮还没结束
        await wait_session(hub, r["call_id"])
        assert (await hub.continue_call(main, r["call_id"], "ok"))["ok"]
        await hub.result(r["call_id"], wait_sec=20)
        assert "error" in await hub.continue_call(main, r["call_id"], "x")   # 已 done
    asyncio.run(go())


def test_resume_after_restart(tmp_path):
    a = new_hub(tmp_path)

    async def phase1():
        main, r = await start_and_ask(a, tmp_path)
        await wait_session(a, r["call_id"])
        return main, r
    main, r = asyncio.run(phase1())
    b = new_hub(tmp_path)   # 模拟重启：内存里什么都没有
    assert b.store.call(r["call_id"])["status"] == "waiting_for_parent"

    async def phase2():
        res = await b.result(r["call_id"])
        assert res["status"] == "waiting_for_parent"
        assert (await b.continue_call(main, r["call_id"], "重启后答复"))["mode"] == "resume"
        fin = await b.result(r["call_id"], wait_sec=20)
        assert fin["status"] == "done" and "重启后答复" in fin["output"]
    asyncio.run(phase2())


def test_inbox_mode_without_session(tmp_path, specs):
    hub = new_hub(tmp_path, specs)   # 没配 resume 的平台：走信箱

    async def go():
        main = hub.register("claude", "主控")["agent_id"]
        r = await hub.call(main, "fake", "审核", "ASK_PARENT", str(tmp_path))
        await hub.ask(r["sub_agent_id"], "q")
        await asyncio.sleep(2.5)
        assert hub.store.call(r["call_id"])["status"] == "waiting_for_parent"
        out = await hub.continue_call(main, r["call_id"], "答复")
        assert out["mode"] == "inbox"
        assert hub.inbox(r["sub_agent_id"])["messages"][0]["text"] == "答复"
    asyncio.run(go())


def test_parent_wait_expires(tmp_path):
    hub = new_hub(tmp_path)

    async def go():
        main = hub.register("claude", "主控")["agent_id"]
        sub = hub.store.register("fake", "x", role="sub", parent_id=main)
        cid = hub.store.start_call(main, sub["id"], "fake", "x")
        await hub.ask(sub["id"], "q")
        hub.store.update_call(cid, asked_at=time.time() - 25 * 3600)
        res = await hub.result(cid)
        assert res["status"] == "failed" and "24 小时" in res["summary"]
        assert hub.store.agent(sub["id"])["status"] == "failed"
    asyncio.run(go())


def test_runner_session_and_resume_command(tmp_path):
    spec = rspecs()["fake"]
    assert parse_session(spec, '{"result": "x", "session_id": "abc"}', "") == "abc"
    assert parse_session(spec, "no json", "") is None
    cx = {"session_from": r"regex:session id:\s*([0-9a-f-]{8,})",
          "cmd": ["codex", "exec", "-"], "readonly_args": ["--sandbox", "read-only"], "tail": ["-"],
          "resume_cmd": ["codex", "exec", "resume", "{session_id}", "--output-last-message", "{outfile}"]}
    assert parse_session(cx, "hi", "session id: 1234abcd-00\nfoo\nsession id: 9999aaaa-11") == "9999aaaa-11"
    assert can_resume(cx) and not can_resume({"cmd": ["x"]})
    cmd, stdin = build_command(cx, "继续", False, "/tmp/o", "9999aaaa-11")
    assert [Path_ for Path_ in cmd[1:]] == ["exec", "resume", "9999aaaa-11", "--output-last-message",
                                            "/tmp/o", "--sandbox", "read-only", "-"] and stdin == "继续"
    cmd, _ = build_command(spec, "p", False, "/tmp/o", "sid1")
    assert cmd[-2:] == ["--resume", "sid1"]
    cmd, _ = build_command(spec, "p", False, "/tmp/o")   # 不续跑时不带 resume 参数
    assert "--resume" not in cmd


def test_ask_then_done_without_stopping(tmp_path):
    """提问后没结束本轮、继续干完并 hub_done：按正常完成收尾，不卡在 waiting_for_parent。"""
    hub = new_hub(tmp_path)

    async def go():
        main = hub.register("claude", "主控")["agent_id"]
        r = await hub.call(main, "fake", "审核", "ASK_PARENT", str(tmp_path))
        await hub.ask(r["sub_agent_id"], "q")
        assert hub.done(r["sub_agent_id"], "自己干完了") == {"ok": True}
        assert hub.store.call(r["call_id"])["status"] == "running"
        res = await hub.result(r["call_id"], wait_sec=20)
        assert res["status"] == "done" and res["summary"] == "自己干完了"
        # 进程已退出后才 hub_done：直接收尾
        r2 = await hub.call(main, "fake", "审核2", "ASK_PARENT", str(tmp_path))
        await hub.ask(r2["sub_agent_id"], "q")
        await wait_session(hub, r2["call_id"])
        hub.done(r2["sub_agent_id"], "后来交回")
        assert hub.store.call(r2["call_id"])["status"] == "done"
    asyncio.run(go())


def test_resume_uses_original_timeout(tmp_path, monkeypatch):
    import agenthub.server as srv
    hub = new_hub(tmp_path)
    seen = []
    real = srv.run_agent
    monkeypatch.setattr(srv, "run_agent", lambda *a, **k: (seen.append(a[4]), real(*a, **k))[1])

    async def go():
        main = hub.register("claude", "主控")["agent_id"]
        r = await hub.call(main, "fake", "审核", "ASK_PARENT", str(tmp_path), timeout_min=3)
        await hub.ask(r["sub_agent_id"], "q")
        await wait_session(hub, r["call_id"])
        await hub.continue_call(main, r["call_id"], "ok")
        await hub.result(r["call_id"], wait_sec=20)
    asyncio.run(go())
    assert seen == [180, 180]


def test_mode_args_placeholder():
    spec = {"cmd": ["codex", "exec"], "readonly_args": ["--sandbox", "read-only"],
            "write_args": ["--sandbox", "workspace-write"], "tail": ["-"], "session_from": "json:s",
            "resume_cmd": ["codex", "exec", "-p", "ds", "--output-last-message", "{outfile}",
                           "{mode_args}", "resume", "{session_id}"]}
    cmd, _ = build_command(spec, "p", True, "/o", "sid")
    assert cmd[1:] == ["exec", "-p", "ds", "--output-last-message", "/o", "--sandbox",
                       "workspace-write", "resume", "sid", "-"]
    spec["cmd"] = ["codex", "exec", "{mode_args}", "--x"]   # 普通 cmd 里也能用占位符
    cmd, _ = build_command(spec, "p", False, "/o")
    assert cmd[1:] == ["exec", "--sandbox", "read-only", "--x", "-"]
