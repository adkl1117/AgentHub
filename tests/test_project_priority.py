"""Cooperative project admission, independently of the CLI process semaphore."""
import asyncio

import pytest

from agenthub.projects import Projects
from agenthub.runner import RunResult
from test_projects import finish, role


@pytest.fixture
def order(hub, monkeypatch):
    hub.s.max_concurrent = 1
    dispatched = []
    original = hub.call

    async def record(**kwargs):
        dispatched.append(kwargs["responsibility"])
        return await original(**kwargs)

    monkeypatch.setattr(hub, "call", record)
    monkeypatch.setattr("agenthub.server.run_agent", lambda *a, **k: RunResult("done", "ok", tokens=3))
    return dispatched


def test_priority_validation(hub, tmp_path):
    preview = hub.collab.preview
    assert preview(tmp_path, [role()])["priority"] == 5
    for bad in (True, False, None, 0, 10, "7", 1.5):
        assert "error" in preview(tmp_path, [role()], policy={"priority": bad})
    assert not hub.store.calls()


def test_nonpreemptive_priority_and_round_robin(hub, tmp_path, order):
    eng = hub.collab

    async def go():
        # All starts happen in one event-loop tick. The first call holds the sole seat.
        first = await eng.start("first", "g", tmp_path, [role("first")], policy={"priority": 1})
        low = await eng.start("low", "g", tmp_path, [role("low")], policy={"priority": 2})
        a = await eng.start("a", "g", tmp_path, [role("a1"), role("a2")])
        b = await eng.start("b", "g", tmp_path, [role("b1"), role("b2")], policy={})
        high = await eng.start("high", "g", tmp_path, [role("high")], policy={"priority": 9})
        assert first["roles"][0]["status"] == "running"
        assert "plan" not in a and b["plan"]["priority"] == 5
        for project in (low, a, b, high):
            assert project["status"] == "running"
            for r in project["roles"]:
                assert r["status"] == "pending" and r["attempts"] == 0 and not r["call_id"]
        ended = await asyncio.gather(*(finish(eng, p) for p in (first, low, a, b, high)))
        assert all(p["status"] == "done" for p in ended)
        assert order == ["first", "high", "a1", "b1", "a2", "b2", "low"]
        assert not eng.tasks

    asyncio.run(go())


def test_release_two_seats_and_cancel_queued(hub, tmp_path, order):
    hub.s.max_concurrent = 2
    eng = hub.collab

    async def go():
        first = await eng.start("t", "g", tmp_path, [role("busy"), role("busy2")])
        gone = await eng.start("t", "g", tmp_path, [role("gone")], policy={"priority": 9})
        a = await eng.start("a", "g", tmp_path, [role("a1"), role("a2")], policy={"max_concurrent": 1})
        b = await eng.start("b", "g", tmp_path, [role("b")], policy={"priority": 1})
        assert eng.cancel(gone["project_id"])["roles"][0]["attempts"] == 0
        assert len(eng.tasks) == 2 and not order
        eng.cancel(first["project_id"])
        assert set(eng.tasks) == {(a["project_id"], "a1"), (b["project_id"], "b")}
        assert all(p["status"] == "done" for p in await asyncio.gather(finish(eng, a), finish(eng, b)))
        assert order == ["a1", "b", "a2"]

    asyncio.run(go())


def test_waiting_role_keeps_seat_until_cancelled(hub, tmp_path, monkeypatch, order):
    eng = hub.collab
    original = hub.result
    pause = True

    async def waiting(*args, **kwargs):
        if pause:
            return {"status": "waiting_for_parent", "question": "continue?"}
        return await original(*args, **kwargs)

    monkeypatch.setattr(hub, "result", waiting)

    async def go():
        nonlocal pause
        first = await eng.start("w", "g", tmp_path, [role("waiting")])
        pid = first["project_id"]
        assert (await eng.get(pid, 3))["roles"][0]["status"] == "waiting_for_parent"
        p = await eng.start("new", "g", tmp_path, [role("next")], policy={"priority": 9})
        assert p["roles"][0]["status"] == "pending"
        pause = False
        assert eng.cancel(pid)["status"] == "cancelled"
        assert (await finish(eng, p))["status"] == "done"
        assert order == ["waiting", "next"]

    asyncio.run(go())


def test_budget_pause_and_review_do_not_block_other_projects(hub, tmp_path, order):
    eng = hub.collab
    hub.specs["codex"] = dict(hub.specs["fake"], effort_args=["--effort", "{effort}"])

    async def go():
        first = await eng.start("first", "g", tmp_path, [role("first")])
        low = await eng.start("other", "g", tmp_path, [role("other")])
        high = await eng.start("gated", "g", tmp_path, [role("build"), role("release", depends_on=["build"])],
                               policy={"priority": 9, "node_review": True, "token_budget": 3})
        await finish(eng, first)
        high = await finish(eng, high)
        assert high["plan"]["budget_blocked"] and high["plan"]["tokens_used"] == 3
        assert (await finish(eng, low))["status"] == "done"
        assert order == ["first", "build", "other"]
        high = await finish(eng, await eng.increase_budget(high["project_id"], 100))
        # The fake review provides no verdict. Priority cannot bypass the gate.
        assert high["status"] == "need_human" and high["roles"][1]["status"] == "blocked"
        assert order[-1] == "独立审查 build" and "release" not in order
        assert high["plan"]["priority"] == 9

    asyncio.run(go())


def test_recover_legacy_plan_waits_for_admission(hub, tmp_path, order):
    async def go():
        engine = hub.collab
        old = await engine.start("t", "g", tmp_path, [role("old")], policy={})
        pid = old["project_id"]
        old["plan"].pop("priority")
        engine._save_plan(pid, old["plan"])
        for task in engine.tasks.values():
            task.cancel()
        eng = Projects(hub, engine.file)
        assert (await eng.get(pid))["status"] == "interrupted"
        first = await eng.start("t", "g", tmp_path, [role("busy")])
        resumed = await eng.retry(pid)
        assert resumed["plan"]["priority"] == 5 and resumed["roles"][0]["status"] == "pending"
        high = await eng.start("t", "g", tmp_path, [role("high")], policy={"priority": 8})
        for p in (first, resumed, high):
            assert (await finish(eng, p))["status"] == "done"
        assert order == ["busy", "high", "old"]

    asyncio.run(go())
