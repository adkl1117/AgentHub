"""自动化中台：去重、规则、排队、重派上限、只读/改代码、检查、换人审查、退回修改、定时。"""
import asyncio
import subprocess
import sys
import time

import pytest

from agenthub.config import Settings
from agenthub.server import Hub
from agenthub.store import Store
from conftest import make_rules

CHECK_GOOD = f'"{sys.executable}" -c "import pathlib,sys; sys.exit(0 if pathlib.Path(\'out.txt\').read_text()==\'good\' else 1)"'


def run(coro):
    return asyncio.run(coro)


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True).stdout


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "demo"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    (r / "README.md").write_text("demo\n")
    git(r, "add", ".")
    git(r, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "init")
    return r


@pytest.fixture
def pr_hub(tmp_path, specs2, repo):
    s = Settings(home=tmp_path / "home")
    return Hub(s, store=Store(tmp_path / "hub.db"), agents=specs2,
               rules=make_rules(str(repo), [CHECK_GOOD]))


def ev(kind="issue", title="登录按钮没反应", body="", project=""):
    return {"kind": kind, "title": title, "body": body, "project": project}


def test_readonly_ticket_done(hub):
    r = hub.auto.ingest(ev(body="点了没反应"), "manual")
    assert r["status"] == "queued" and r["rule"] == "issue"
    run(hub.auto.drain(30))
    t = hub.store.ticket(r["trace_id"])
    assert t["status"] == "done" and "不是问题" in t["summary"]
    assert t["payload"] is None            # 正文用完即删
    assert t["runs"] == 1 and t["tokens"] == 1500
    kinds = [s["kind"] for s in hub.store.steps(r["trace_id"])]
    assert kinds[0] == "event" and "run" in kinds and kinds[-1] == "state"


def test_dedupe(hub):
    ids = {hub.auto.ingest(ev(title="  登录按钮 没反应 "), "manual")["trace_id"] for _ in range(1)}
    for _ in range(4):
        r = hub.auto.ingest(ev(title="登录按钮 没反应"), "manual")
        assert r["deduped"]
        ids.add(r["trace_id"])
    assert len(ids) == 1
    run(hub.auto.drain(30))
    t = hub.store.ticket(ids.pop())
    assert t["dup_count"] == 5 and t["runs"] == 1


def test_retry_limit_then_human(hub):
    r = hub.auto.ingest(ev(body="TRIAGE_FAIL"), "manual")
    run(hub.auto.drain(60))
    t = hub.store.ticket(r["trace_id"])
    assert t["status"] == "need_human" and t["runs"] == 3   # 1 次 + 重派 2 次
    assert "重派 2 次" in t["reason"]


def test_no_rule_goes_to_human(hub):
    r = hub.auto.ingest(ev(kind="weird"), "manual")
    assert r["status"] == "need_human"
    assert hub.store.ticket(r["trace_id"])["runs"] == 0


def test_readonly_rule_blocks_code(hub):
    r = hub.auto.ingest(ev(body="WANT_CODE"), "manual")
    run(hub.auto.drain(30))
    t = hub.store.ticket(r["trace_id"])
    assert t["status"] == "need_human" and "只允许只读" in t["reason"]


def test_token_budget(hub):
    hub.auto.cfg["rules"][1]["token_budget"] = 1000
    r = hub.auto.ingest(ev(), "manual")
    hub.store.update_ticket(r["trace_id"], tokens=1200)   # 假装之前已经花掉了
    run(hub.auto.drain(30))
    t = hub.store.ticket(r["trace_id"])
    assert t["status"] == "need_human" and "预算" in t["reason"] and t["runs"] == 0


def test_validation(hub):
    assert "error" in hub.auto.ingest({"kind": "issue"}, "manual")
    assert "error" in hub.auto.ingest(ev(project="nope"), "manual")
    assert "error" in hub.auto.ingest(ev(body="x" * 9000), "manual")


def test_pr_flow_check_fail_fix_review_pass(pr_hub, repo):
    r = pr_hub.auto.ingest(ev("change", "把 out.txt 写成 good", "WANT_CODE BAD_FIRST", "demo"), "manual")
    run(pr_hub.auto.drain(90))
    t = pr_hub.store.ticket(r["trace_id"])
    assert t["status"] == "need_human" and t["stage"] == "merge", t["reason"]
    assert "等你决定是否合并" in t["reason"]
    assert t["author_platform"] == "fake" and t["fix_rounds"] == 1
    steps = pr_hub.store.steps(r["trace_id"])
    checks = [s["status"] for s in steps if s["kind"] == "check"]
    assert checks == ["fail", "pass"]
    review = [s for s in steps if s["kind"] == "review"]
    assert review[0]["platform"] == "fake2"        # 审查换人
    # 主分支没动；改动在工单分支上；笔记没进提交
    assert not (repo / "out.txt").exists()
    assert git(repo, "rev-parse", "--abbrev-ref", "HEAD").strip() == "main"
    files = git(repo, "diff", "--name-only", f"main..{t['branch']}").split()
    assert files == ["out.txt"]
    assert "good" in pr_hub.auto.diff(r["trace_id"])
    assert pr_hub.auto.detail(r["trace_id"])["diff_stat"]


def test_pr_flow_review_keeps_failing(pr_hub):
    r = pr_hub.auto.ingest(ev("change", "REVIEW_CHANGES 改 out", "WANT_CODE", "demo"), "manual")
    run(pr_hub.auto.drain(90))
    t = pr_hub.store.ticket(r["trace_id"])
    assert t["status"] == "need_human" and t["fix_rounds"] == 2
    assert "退回修改 2 轮" in t["reason"]
    steps = pr_hub.store.steps(r["trace_id"])
    calls = [pr_hub.store.call(s["call_id"]) for s in steps
             if s["kind"] == "run" and s["stage"] in ("code", "fix")]
    assert [c["decision"] for c in calls] == ["changes"] * 3
    assert [c["prior_call_id"] for c in calls[1:]] == [c["id"] for c in calls[:-1]]


def test_write_grant(hub, tmp_path):
    async def go():
        main = hub.register("claude", "主控")["agent_id"]
        r = await hub.call(main, "fake", "x", "y", str(tmp_path), write=True, grant_write=True)
        assert "call_id" in r and "write" not in r and not hub.write_requests
        await hub.result(r["call_id"], wait_sec=20)
    run(go())


def test_schedules(hub):
    hub.auto.cfg["schedules"] = [
        {"id": "p", "every_min": 60, "event": {"kind": "patrol", "title": "巡检"}},
        {"id": "off", "enabled": False, "every_min": 1, "event": {"kind": "patrol", "title": "x"}},
    ]
    now = time.time()
    assert len(hub.auto.check_schedules(now)) == 1
    assert hub.auto.check_schedules(now + 60) == []
    assert len(hub.auto.check_schedules(now + 3601)) == 1
    t = hub.store.tickets()[0]
    assert t["source"] == "schedule" and t["rule_id"] == "patrol"


def test_event_chain_limit(hub):
    r = hub.auto.ingest(ev(), "manual")
    hub.store.update_ticket(r["trace_id"], status="done")
    hub.store.add_step(r["trace_id"], "run", agent_id="sub-1")
    with hub.store._lock:
        hub.store._db.execute("UPDATE tickets SET chain=2 WHERE trace_id=?", (r["trace_id"],))
        hub.store._db.commit()
    assert "error" in hub.auto.ingest(ev(title="另一个问题"), "agent", reporter_id="sub-1")
    ok = hub.auto.ingest(ev(title="另一个问题"), "agent", reporter_id="someone-else")
    assert ok["status"] == "queued"


def test_requeue_after_restart(hub):
    r = hub.auto.ingest(ev(), "manual")
    hub.store.update_ticket(r["trace_id"], status="running")
    assert hub.store.requeue_running() == 1
    assert hub.store.ticket(r["trace_id"])["status"] == "queued"


def test_hub_done_outcome(hub):
    a = hub.register("claude", "x")["agent_id"]
    assert "error" in hub.done(a, "s", "maybe")
    assert hub.done(a, "s", "need_code") == {"ok": True}
    assert hub.store.agent(a)["outcome"] == "need_code"
