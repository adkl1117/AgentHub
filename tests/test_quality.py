"""交付验收与成本统计。所有数据均在临时库中生成。"""
import asyncio
import json
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from starlette.testclient import TestClient

from agenthub.runner import RunResult
from agenthub.server import build_app, build_server
from agenthub.store import Store


@pytest.fixture
def db():
    return Store(":memory:")


def delivery(db, *, status="done", tokens=30, platform="codex", model="m", effort="medium",
             caller="main", elapsed=10):
    cid = db.start_call(caller, "worker", platform, "测试任务")
    db.update_call(cid, model=model, effort=effort)
    if status in db.TERMINAL_CALLS:
        db.finish_call(cid, status, "摘要", "完整结果", tokens)
        db._x("UPDATE calls SET started_at=ended_at-? WHERE id=?", (elapsed, cid))
    else:
        db.update_call(cid, status=status)
    return cid


def test_upgrade_preserves_calls_and_does_not_infer_review(tmp_path):
    path = tmp_path / "hub.db"
    conn = sqlite3.connect(path)
    conn.execute("""CREATE TABLE calls(id TEXT PRIMARY KEY, caller_id TEXT, callee_id TEXT,
        platform TEXT, responsibility TEXT, status TEXT, summary TEXT, output TEXT,
        started_at REAL, ended_at REAL)""")
    now = time.time()
    conn.execute("""INSERT INTO calls VALUES ('legacy','m','s','fake','原任务','done',
                    '已完成','结果',?,?)""", (now-1, now))
    conn.commit()
    conn.close()
    db = Store(path)
    assert db.quality()["summary"]["pending"] == 1
    assert db.acceptance_history("legacy")["history"] == []
    assert db.record_acceptance("legacy", "changes", "未通过检查")["ok"]
    new = delivery(db, caller="m")
    assert db.link_rework(new, "legacy")["ok"]
    again = Store(path)
    assert again.call(new)["prior_call_id"] == "legacy"
    assert again.call("legacy")["decision"] == "changes"
    assert again.take_output("legacy") == "结果"
    assert again.take_output("legacy") is None


@pytest.mark.parametrize("status", ["running", "waiting_for_parent", "failed", "cancelled",
                                    "timeout", "interrupted"])
def test_only_done_can_be_reviewed(db, status):
    cid = delivery(db, status=status)
    assert "error" in db.record_acceptance(cid, "accepted")
    assert "error" in db.link_rework(delivery(db), cid)
    assert db.acceptance_history(cid)["history"] == []
    s = db.quality()["summary"]
    assert s["calls"] == 1 + (status in db.TERMINAL_CALLS)
    assert s["pending"] == 1 and not s["accepted"]


def test_invalid(db):
    cid = delivery(db)
    for args in [("changes", ""), ("rejected", " \n "), ("accepted", "a" * 1001),
                 ("unknown", "why"), ("accepted", "", "  "), (None, "x"), ("changes", []),
                 ("changes", "y", "x" * 201)]:
        assert "error" in db.record_acceptance(cid, *args)
    assert "error" in db.record_acceptance("absent", "accepted")
    assert "error" in db.record_acceptance([], "accepted")
    assert "error" in db.acceptance_history("absent")
    for days in [-1, 0, "0", 3651, "bad", None, True, float("inf"), float("nan")]:
        assert "error" in db.quality(days)
    assert db.acceptance_history(cid)["history"] == []
    assert db.quality("30")["summary"]["pending"] == 1


def test_idempotent_concurrent_reviews_and_revision(tmp_path):
    path = tmp_path / "quality.db"
    db = Store(path)
    second = Store(path)
    cid = delivery(db)
    with ThreadPoolExecutor(4) as pool:
        replies = list(pool.map(lambda s: s.record_acceptance(cid, "changes", "需修正"), [db, second]*8))
    assert all(r == replies[0] and r["ok"] for r in replies)
    assert db.record_acceptance(cid, "accepted", " 已补证据 ", "main")["ok"]
    history = db.acceptance_history(cid)["history"]
    assert [(r["decision"], r["note"], r["by"]) for r in history] == [
        ("changes", "需修正", "console"), ("accepted", "已补证据", "main")]
    for row in (db.call(cid), db.calls_list()[0]):
        assert row["decision"] == "accepted"
        assert row["acceptance_note"] == "已补证据"
        assert row["acceptance_by"] == "main"
        assert row["accepted_at"] == history[1]["at"]
    out = db.quality()
    assert out["summary"]["accepted"] == 1 and out["summary"]["changes"] == 0
    assert out["summary"]["tokens"] == 30
    assert out["summary"]["first_pass_rate"] == 0
    assert out["recent"][0]["note"] == history[1]["note"]


def test_rework_chain(db):
    early, first, second, third = [delivery(db) for _ in range(4)]
    assert db.record_acceptance(first, "changes", "缺验证")["ok"]
    assert db.link_rework(second, first)["reworks"] == 1
    assert db.link_rework(second, first)["reworks"] == 1
    assert db.record_acceptance(second, "changes", "用例失败")["ok"]
    assert db.link_rework(third, second)["reworks"] == 2
    assert db.record_acceptance(third, "accepted")["ok"]
    assert db.call(third)["reworks"] == 2
    for a, b in [(first, first), (first, third), (first, early), (third, first),
                 (delivery(db, caller="other", status="running"), third), ("bad", first),
                 (second, None)]:
        assert "error" in db.link_rework(a, b)
    totals = db.quality()["summary"]
    assert totals["calls"] == 4 and totals["changes"] == 2
    assert totals["reworks"] == 2 and totals["first_reviewed"] == 1
    assert totals["first_pass_rate"] == 0 and totals["tokens_per_accepted"] == 120
    # 仅从旧会话恢复，不自动视为返工。
    continued = delivery(db)
    db.update_call(continued, resumed_from=third)
    assert db.call(continued)["reworks"] == 0


def test_quality_window_counts_pending_and_missing_tokens(db):
    empty = db.quality()["summary"]
    assert empty["calls"] == 0 and empty["tokens_per_accepted"] is None
    assert empty["first_pass_rate"] is None and empty["avg_seconds"] is None
    assert db.record_acceptance(delivery(db, tokens=0), "accepted")["ok"]
    assert db.quality()["summary"]["tokens_per_accepted"] == 0
    assert db.record_acceptance(delivery(db, tokens=70, elapsed=20), "rejected", "未满足需求")["ok"]
    assert db.record_acceptance(delivery(db, tokens=None, effort="high"), "accepted")["ok"]
    delivery(db, status="timeout", tokens=10, model="other")
    pending = delivery(db, platform="fake", tokens=30)
    db.update_call(pending, tokens_source="self_reported")
    delivery(db, status="running")
    delivery(db, status="waiting_for_parent")
    old = delivery(db, tokens=1000)
    db._x("UPDATE calls SET started_at=started_at-?, ended_at=ended_at-? WHERE id=?", (35*86400,35*86400,old))
    r = db.quality(30)
    s = r["summary"]
    assert (s["calls"], s["done"], s["accepted"], s["pending"], s["rejected"]) == (5,4,2,1,1)
    assert (s["tokens"], s["missing_tokens"], s["self_reported"]) == (110,1,1)
    assert s["tokens_per_accepted"] is None and s["first_pass_rate"] == pytest.approx(2/3)
    assert s["avg_seconds"] == 12
    assert db.quality(60)["summary"]["tokens"] == 1110
    assert len(r["groups"]) == 4
    main = r["groups"][0]
    assert (main["platform"],main["model"],main["effort"]) == ("codex","m","medium")
    assert main["first_pass_rate"] == .5 and main["tokens_per_accepted"] == 70
    assert main["avg_seconds"] == 15
    assert {row["status"] for row in r["recent"]} == {"done", "timeout"}


def test_recent_limited_without_truncating_stats_or_returning_raw_output(db):
    for _ in range(105):
        cid = delivery(db)
    db._x("UPDATE calls SET summary=? WHERE id=?", ("中"*800, cid))
    r = db.quality()
    assert r["summary"]["calls"] == 105 and len(r["recent"]) == 100
    latest = r["recent"][0]
    assert latest["call_id"] == cid and latest["summary"] == "中"*500
    assert "output" not in latest and "session_id" not in latest
    assert db.take_output(cid) == "完整结果"


@pytest.mark.parametrize("missing", ["leader", "member", None])
def test_partial_team_usage_is_a_lower_bound(db, missing):
    leader = db.register("codex", "领队", role="sub", parent_id="main")["id"]
    member = db.register("codex", "组员", role="sub", parent_id=leader)["id"]
    db._x("UPDATE agents SET thread_id='sub-thread',tokens=? WHERE id=?",
          (None if missing == "member" else 10, member))
    db._x("UPDATE agents SET tokens=? WHERE id=?", (None if missing == "leader" else 10, leader))
    cid = db.start_call("main", leader, "codex", "小队任务")
    db.update_call(cid, team='[{"name":"a"}]')
    db.finish_call(cid, "done", "", "", 10 if missing else 20)
    db.record_acceptance(cid, "accepted")
    r = db.quality()
    assert r["summary"]["missing_tokens"] == int(bool(missing))
    assert r["recent"][0]["tokens_partial"] == int(bool(missing))
    assert r["summary"]["tokens_per_accepted"] == (None if missing else 20)


def test_http_acceptance_permissions_and_history(hub):
    cid = delivery(hub.store)
    app = build_app(hub)
    url = f"/api/calls/{cid}/acceptance"
    headers = {"X-AgentHub": "1"}
    body = {"decision": "changes", "note": "验证不足", "by": "fake-author"}
    remote = TestClient(app, client=("192.0.2.1", 1234))
    assert remote.post(url, headers=headers, json=body).status_code == 403
    with TestClient(app) as c:
        assert c.get("/api/quality?days=NaN").status_code == 400
        assert c.post(url, json=body).status_code == 403
        assert c.post(url, headers=headers, json={"decision":"rejected"}).status_code == 400
        assert c.get(url).json()["history"] == []
        assert c.post(url, headers=headers, json=body).json()["by"] == "console"
        assert c.post(url, headers=headers, json={"decision":"accepted"}).json()["ok"]
        rows = c.get(url).json()["history"]
        assert [x["decision"] for x in rows] == ["changes", "accepted"]
        data = c.get("/api/quality?days=7").json()
        assert data["summary"]["accepted"] == 1 and data["summary"]["first_pass_rate"] == 0
        assert data["recent"][0]["decision"] == "accepted"
        assert hub.store.take_output(cid) == "完整结果"


def test_mcp_owner_and_rework_summary(hub, tmp_path, monkeypatch):
    mcp = build_server(hub)
    owner = hub.register("fake", "owner")["agent_id"]
    other = hub.register("fake", "other")["agent_id"]
    cid = delivery(hub.store, caller=owner)
    monkeypatch.setattr("agenthub.server.run_agent", lambda *a, **kw: RunResult("done", "新结果", tokens=20))

    async def call(tool, **kw):
        response = await mcp.call_tool(tool, kw)
        obj = response.structured_content or json.loads(response.content[0].text)
        return obj.get("result", obj)

    async def run():
        args = dict(call_id=cid, decision="changes", note="边界条件")
        for outsider in (other, "", "worker"):
            assert "error" in await call("hub_acceptance", caller_id=outsider, **args)
        assert (await call("hub_acceptance", caller_id=owner, **args))["ok"]
        args = dict(rework_of=cid, platform="fake", responsibility="返工", task="补充检查", cwd=str(tmp_path))
        assert "error" in await call("hub_call", caller_id=other, **args)
        child = (await call("hub_call", caller_id=owner, **args))["call_id"]
        result = await call("hub_result", call_id=child, wait_sec=10)
        assert result["status"] == "done" and result["prior_call_id"] == cid and result["reworks"] == 1
        assert (await call("hub_acceptance", caller_id=owner, call_id=child, decision="accepted"))["ok"]
        calls = (await call("hub_calls", caller_id=owner))["calls"]
        assert {x["call_id"]: x["decision"] for x in calls} == {cid:"changes", child:"accepted"}
        stats = await call("hub_quality")
        assert "recent" not in stats
        assert stats["summary"]["tokens_per_accepted"] == 50
        assert stats["summary"]["reworks"] == 1 and stats["summary"]["first_pass_rate"] == 0

    asyncio.run(run())
