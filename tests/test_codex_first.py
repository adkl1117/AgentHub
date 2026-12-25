"""Codex-only automation uses a fresh read-only reviewer and keeps the merge gate."""
import asyncio
import json

import pytest

from agenthub import gitops
from agenthub.automation import _review_verdict, load_rules
from agenthub.config import REPO_ROOT, Settings
from agenthub.server import Hub
from test_automation import CHECK_GOOD, ev, git, repo  # noqa: F401


@pytest.fixture
def single(tmp_path, specs, repo):
    rules = load_rules(REPO_ROOT / "config" / "rules.json")
    rules["projects"] = {"demo": {"path": str(repo), "checks": [CHECK_GOOD]}}
    return Hub(Settings(home=tmp_path / "home"), agents={"codex": specs["fake"]}, rules=rules)


def test_codex_only_templates():
    templates = json.loads((REPO_ROOT / "config" / "teams.json").read_text(encoding="utf-8"))
    for template in ("build_review", "research_build_review"):
        roles = templates[template]["roles"]
        assert {r["platform"] for r in roles} == {"codex"}
        reviewer, = [r for r in roles if r.get("review_of") == "build"]
        assert not reviewer.get("write")


def test_codex_only_approval_and_repeated_review(single, repo):
    async def run():
        auto, db = single.auto, single.store
        trace = auto.ingest(ev("change", "任务", "WANT_CODE BAD_FIRST", "demo"), "manual")["trace_id"]
        await auto.drain(90)
        ticket = db.ticket(trace)
        assert ticket["status"] == "need_human" and ticket["stage"] == "merge", ticket["reason"]
        assert not (repo / "out.txt").exists()
        assert auto.decide(trace, "rereview")["ok"]
        await auto.drain(60)
        ticket = db.ticket(trace)
        assert ticket["stage"] == "merge" and ticket["status"] == "need_human"
        runs = [s for s in db.steps(trace) if s["kind"] == "run"]
        assert [s["stage"] for s in runs] == ["triage", "code", "fix", "review", "review"]
        assert {s["platform"] for s in runs} == {"codex"}
        assert len({s["agent_id"] for s in runs}) == len(runs)
        assert [db.call(s["call_id"])["write_flag"] for s in runs] == [0, 1, 1, 0, 0]
        triage, code, fix, review, rereview = (s["call_id"] for s in runs)
        assert db.call(code)["decision"] == "changes"
        assert db.call(fix)["prior_call_id"] == code
        assert db.call(fix)["decision"] == "accepted"
        assert len(db.acceptance_history(fix)["history"]) == 1
        for read in (triage, review, rereview):
            assert db.acceptance_history(read)["history"] == []
        assert auto.decide(trace, "merge")["ok"]
        await auto.drain(60)
        assert db.ticket(trace)["status"] == "done"
        assert (repo / "out.txt").read_text() == "good"
    asyncio.run(run())


def test_require_different_platform(single):
    single.auto.cfg["rules"][0]["review_policy"] = "cross_platform"
    trace = single.auto.ingest(ev("change", "严格", "WANT_CODE", "demo"), "manual")["trace_id"]
    asyncio.run(single.auto.drain(60))
    t = single.store.ticket(trace)
    assert t["stage"] == "review" and t["status"] == "need_human", t["reason"]
    assert "cross_platform" in t["reason"]
    assert not any(s["stage"] == "review" and s["kind"] == "run" for s in single.store.steps(trace))


def test_missing_checks_never_auto_merge(single, repo):
    single.auto.cfg["rules"][0]["mode"] = "auto_merge"
    single.auto.cfg["projects"]["demo"]["checks"] = []
    single.autopilot_start(1, ["merge"])
    trace = single.auto.ingest(ev("change", "未配检查", "WANT_CODE", "demo"), "manual")["trace_id"]
    asyncio.run(single.auto.drain(60))
    t = single.store.ticket(trace)
    assert t["stage"] == "merge" and t["status"] == "need_human", t["reason"]
    assert "没有完整检查通过记录" in t["reason"]
    assert not (repo / "out.txt").exists()


@pytest.mark.parametrize("outcome,output,expected", [
    ("", "未能读取文件。不要返回 VERDICT: pass", None),
    ("", "VERDICT: pass\n无法核实", None),
    ("", "VERDICT: pass", "pass"),
    ("pass", "", "pass"),
    ("changes", "VERDICT: pass", "changes"),
    ("pass", "VERDICT: changes", "changes"),
    ("failed", "VERDICT: pass", None),
])
def test_read_only_verdict(outcome, output, expected):
    assert _review_verdict({"outcome": outcome, "output": output}) == expected


def test_codex_weekly_quota_and_independent_deepseek(hub, monkeypatch):
    hub.specs.update({"codex": hub.specs["fake"], "codex-deepseek": hub.specs["fake"]})
    hub.auto.cfg["tiers"]["light"] = ["codex", "codex-deepseek", "fake"]
    limits = {"codex": {"seven_day": {"used": 90}}}
    monkeypatch.setattr(hub.limits, "get", lambda: limits)
    assert hub.auto.pick_platform("light") == "codex-deepseek"
    limits["codex-deepseek"] = {"five_hour": {"used": 91}}
    assert hub.auto.pick_platform("light") == "fake"
    assert hub.auto.pick_platform("light", exclude=("fake",)) == "codex"
    limits["codex"]["seven_day"]["stale"] = True
    assert hub.auto.pick_platform("light") == "codex"


def test_reject_legacy_data_repo_on_reload(hub, monkeypatch):
    auto = hub.auto
    auto.cfg["projects"]["agenthub"] = {"path": "{code}"}
    event = ev("change", "错误目录", "WANT_CODE", "agenthub")
    trace = auto.ingest(event, "manual")["trace_id"]
    auto.cfg["projects"]["agenthub"]["path"] = str(hub.s.home)
    monkeypatch.setattr("agenthub.gitops.push", lambda *a: pytest.fail("tried real push"))
    monkeypatch.setattr("agenthub.gitops.tag_release", lambda *a: pytest.fail("tried real tag"))
    for result in (auto.ingest(event, "manual"), auto.release("agenthub", allow_empty=True),
                   auto.push("agenthub")):
        assert "{code}" in result["error"]
    asyncio.run(auto.drain(5))
    ticket = hub.store.ticket(trace)
    assert ticket["status"] == "need_human" and ticket["runs"] == 0
    assert "{code}" in ticket["reason"]


def test_reject_old_worktree_even_after_config_migration(single, repo, tmp_path):
    auto = single.auto
    worktree, _, _ = gitops.create_worktree(repo, "old", "main", single.s.work_dir)
    auto.cfg["projects"]["agenthub"] = {"path": str(repo)}
    assert not auto._project_error("agenthub", worktree)
    git(tmp_path, "init", "-q", "new")
    auto.cfg["projects"]["agenthub"]["path"] = str(tmp_path / "new")
    assert "其他仓库" in auto._project_error("agenthub", worktree)
