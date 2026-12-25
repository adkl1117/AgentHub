"""续跑缺数与写权限审批的成本核算，仅使用临时数据库和假平台。"""
import asyncio

import pytest

from agenthub.runner import RunResult
from agenthub.store import Store
from test_continue import rspecs, start_and_ask, wait_session
from test_projects import finish, role


@pytest.mark.parametrize("cumulative,rounds,known,partial", [
    (True, [(100, "s"), (None, "s")], 100, True),
    (True, [(100, "s"), (90, "s")], 100, True),
    (True, [(100, "s"), (150, "other"), (160, "other")], 100, True),
    (True, [(100, "s"), (None, "s"), (160, "s")], 160, False),
    (False, [(None, "s"), (60, "s")], 60, True),
    (False, [(100, "s"), (None, "s"), (60, "s")], 160, True),
    (False, [(100, "s"), (60, "s")], 160, False),
])
def test_partial_continuations(hub, tmp_path, monkeypatch, cumulative, rounds, known, partial):
    hub.specs.update(rspecs())
    hub.specs["fake"]["tokens_cumulative"] = cumulative
    results = iter(RunResult("done", "ok", tokens=n, session_id=s) for n, s in rounds)
    monkeypatch.setattr("agenthub.server.run_agent", lambda *a, **k: next(results))

    async def go():
        main, call = await start_and_ask(hub, tmp_path)
        cid = call["call_id"]
        for i in range(1, len(rounds)):
            await wait_session(hub, cid)
            assert (await hub.continue_call(main, cid, "ok"))["mode"] == "resume"
            if i + 1 < len(rounds):
                await asyncio.sleep(0)
                assert (await hub.ask(call["sub_agent_id"], "再问"))["ok"]
        result = await hub.result(cid, wait_sec=10)
        assert result["status"] == "done" and result["tokens"] == known
        assert result.get("tokens_partial", False) is partial
        assert hub.calls_brief()["calls"][0].get("tokens_partial", False) is partial
        hub.store.record_acceptance(cid, "accepted")
        db = Store(tmp_path / "hub.db")
        assert db.call(cid)["tokens_partial"] == partial
        report = db.quality()
        assert report["recent"][0]["tokens_partial"] == partial
        assert report["summary"]["missing_tokens"] == int(partial)
        assert report["groups"][0]["tokens_per_accepted"] == (None if partial else known)
        cost = db.costs()["by_platform"][0]
        assert cost["tokens_total"] == known and cost["partial_calls"] == int(partial)
        assert cost["tokens_avg"] == (None if partial else known)
    asyncio.run(go())


def test_partial_blocks_project_dispatch(hub, tmp_path, monkeypatch):
    hub.specs.update(rspecs())
    hub.specs["fake"]["tokens_cumulative"] = True
    usage = iter([100, None, 25])
    monkeypatch.setattr("agenthub.server.run_agent", lambda *a, **k:
                        RunResult("done", "ok", tokens=next(usage), session_id="s"))

    async def go():
        eng = hub.collab
        p = await eng.start("t", "g", tmp_path, [role(), role("b", depends_on=["a"])],
                            policy={"token_budget": 500})
        await asyncio.sleep(0)
        call = hub.store.calls()[0]
        assert (await hub.ask(call["callee_id"], "问题"))["ok"]
        await wait_session(hub, call["id"])
        assert (await hub.continue_call(call["caller_id"], call["id"], "好"))["mode"] == "resume"
        p = await finish(eng, p)
        assert len(hub.store.calls()) == 1 and p["plan"]["budget_blocked"]
        assert p["plan"]["tokens_used"] == 100 and p["plan"]["missing_tokens"] == 1
        p = await finish(eng, await eng.increase_budget(p["project_id"], 600))
        assert p["status"] == "done" and p["plan"]["tokens_used"] == 125
        assert hub.store.costs()["by_platform"][0]["tokens_avg"] == 25
    asyncio.run(go())


@pytest.mark.parametrize("team", [[], [dict(name="audit", responsibility="检查")]])
@pytest.mark.parametrize("decision", ["deny", "timeout"])
def test_unstarted_has_zero_cost_and_can_retry(hub, tmp_path, monkeypatch, team, decision):
    hub.specs["fake"]["team"] = True
    hub.allow_write = False
    if decision == "timeout":
        hub.WRITE_ASK_SEC = 0
    runs = []

    def run(*a, **k):
        runs.append(1)
        return RunResult("done", "ok", tokens=10)

    monkeypatch.setattr("agenthub.server.run_agent", run)

    async def go():
        eng = hub.collab
        p = await eng.start("t", "g", tmp_path, [role(write=True, team=team)],
                            policy={"token_budget": 100})
        await asyncio.sleep(0)
        cid = hub.store.calls()[0]["id"]
        if decision == "deny":
            assert hub.decide_write(cid, "deny")["ok"]
        p = await finish(eng, p)
        assert not runs and p["status"] == "failed"
        assert p["plan"]["tokens_used"] == p["plan"]["missing_tokens"] == 0
        assert hub.store.call(cid)["tokens_source"] == "not_started"
        for row in (await hub.result(cid), hub.calls_brief()["calls"][0], hub.store.quality()["recent"][0]):
            assert row["tokens"] == 0 and not row.get("tokens_partial")
        hub.allow_write = True
        p = await finish(eng, await eng.retry(p["project_id"]))
        assert runs == [1] and p["status"] == "done" and p["plan"]["tokens_used"] == 10
        assert hub.store.quality()["summary"]["missing_tokens"] == 0
    asyncio.run(go())


def test_migrate_only_unstarted_denials(tmp_path):
    path = tmp_path / "old.db"
    db = Store(path)
    for decision in ("deny", "timeout", "allow"):
        cid = db.start_call("caller", "worker", "fake", decision)
        db.update_call(cid, write_decision=decision)
        db.finish_call(cid, "failed", "", "")
    db._x("ALTER TABLE calls DROP COLUMN tokens_partial")
    db = Store(path)
    assert {r["responsibility"]: r["tokens"] for r in db.calls()} == {"deny": 0, "timeout": 0, "allow": None}
    assert db.quality()["summary"]["missing_tokens"] == 1
