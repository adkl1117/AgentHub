import asyncio
import json
import threading
import time

import pytest
from starlette.testclient import TestClient

from agenthub.config import REPO_ROOT
from agenthub.projects import Projects
from agenthub.runner import RunResult
from agenthub.server import build_app, build_server
from test_projects import role, finish
from test_continue import rspecs


FAST = {"mode": "performance", "complexity": "complex", "max_concurrent": 5}
HEAD = {"X-AgentHub": "1"}


def independent(n=5, **kw):
    return [role("job" + str(i), **kw) for i in range(n)]


@pytest.mark.parametrize("policy", [
    {"max_concurrent": n} for n in (False, 0, 6, 1.1, "1")
] + [{"reuse_session": 1}, {"token_budget": -1}, {"token_budget": 2**53},
     {"token_budget": True}, {"mode": []}, {"complexity": {}}, {"other": 1}, []])
def test_invalid_policy(hub, tmp_path, policy):
    assert "error" in hub.collab.preview(tmp_path, independent(), policy=policy)
    assert "error" in asyncio.run(hub.collab.start("t", "g", tmp_path, independent(), policy=policy))
    assert not hub.store.calls() and not hub.collab.list()


def test_policy_preview(hub, tmp_path, monkeypatch):
    hub.specs["codex"] = dict(hub.specs["fake"], models=["std", "lite"], default_model="std",
                              mode_models={"economy": "lite", "performance": "not_configured"})
    roles = independent(platform="codex")
    roles[0].update(model="custom", effort="high")
    preview = hub.collab.preview
    plan = preview(tmp_path, roles, policy={"mode": "economy", "complexity": "simple"})
    assert (plan["concurrency"], plan["model"], plan["effort"]) == (1, "lite", "low")
    assert plan["roles"][0]["model"] == "custom" and plan["roles"][0]["effort"] == "high"
    assert preview(tmp_path, roles, policy=FAST)["model"] == "std"
    assert preview(tmp_path, roles, policy=FAST)["concurrency"] == 5
    assert preview(tmp_path, roles, policy=FAST | {"token_budget": 24000})["concurrency"] == 2
    assert preview(tmp_path, roles, policy={})["concurrency"] == 2
    assert preview(tmp_path, roles, policy={"complexity": "complex"})["concurrency"] == 3
    limits = {"codex": {"seven_day": {"used": 90}}}
    monkeypatch.setattr(hub.limits, "get", lambda: limits)
    assert preview(tmp_path, roles, policy=FAST)["concurrency"] == 1
    assert preview(tmp_path, independent(), policy=FAST)["concurrency"] == 5
    limits["codex"]["seven_day"]["stale"] = True
    roles[-1]["depends_on"] = ["job0", "job1", "job2", "job3"]
    assert preview(tmp_path, roles, policy=FAST)["concurrency"] == 4
    assert preview(tmp_path, template="build_review", policy=FAST)["concurrency"] == 1
    assert not hub.collab.list() and not hub.store.calls()


@pytest.mark.parametrize("n", range(1, 6))
def test_actual_parallelism(hub, tmp_path, monkeypatch, n):
    running = peak = 0
    lock, filled = threading.Lock(), threading.Event()

    def run(*args, **kw):
        nonlocal running, peak
        with lock:
            running += 1
            peak = max(peak, running)
            if running == n:
                filled.set()
        assert filled.wait(5)
        time.sleep(.025)
        with lock:
            running -= 1
        return RunResult("done", "ok", tokens=3)

    monkeypatch.setattr("agenthub.server.run_agent", run)

    async def go():
        p = await hub.collab.start("t", "g", tmp_path, independent(), policy=FAST | {"max_concurrent": n})
        p = await finish(hub.collab, p)
        assert p["status"] == "done" and peak == n
        assert p["plan"]["tokens_used"] == 15
    asyncio.run(go())


@pytest.mark.parametrize("tokens", [None, 7])
def test_budget_pause_retry_restore(hub, tmp_path, monkeypatch, tokens):
    monkeypatch.setattr("agenthub.server.run_agent", lambda *a, **k: RunResult("done", "ok", tokens=tokens))

    async def go():
        eng = hub.collab
        p = await eng.start("t", "g", tmp_path, independent(2), policy={"token_budget": 7})
        p = await finish(eng, p)
        pid = p["project_id"]
        assert p["status"] == "need_human" and p["plan"]["budget_blocked"]
        assert p["plan"]["missing_tokens"] == int(tokens is None)
        assert [x["status"] for x in p["roles"]] == ["done", "pending"]
        assert len(hub.store.calls()) == 1
        eng = Projects(hub, REPO_ROOT / "config" / "teams.json")
        assert "error" in await eng.retry(pid, "again")
        for value in (0, 7, True, 2**53, 8.5):
            assert "error" in await eng.increase_budget(pid, value)
        p = await finish(eng, await eng.increase_budget(pid, 20))
        assert p["status"] == "done" and not p["plan"]["budget_blocked"]
        assert p["plan"]["tokens_used"] == 2*(tokens or 0)
        assert p["plan"]["missing_tokens"] == 2*int(tokens is None)
        assert "error" in await eng.increase_budget(pid, 21)
        assert len(hub.store.calls()) == 2
    asyncio.run(go())


@pytest.mark.parametrize("reuse", [True, False])
def test_review_rework_budget_and_history(hub, tmp_path, monkeypatch, reuse):
    hub.specs.update(rspecs())
    sessions = []

    def run(spec, prompt, *args, **kw):
        sessions.append(kw.get("resume_session_id"))
        verdict = "changes" if len(sessions) == 2 else "pass"
        return RunResult("done", "VERDICT: " + verdict, tokens=4,
                         session_id="review" if "只读审查" in prompt else "author")

    monkeypatch.setattr("agenthub.server.run_agent", run)

    async def go():
        engine = hub.collab
        roles = [role(), role("b", review_of="a")]
        p = await engine.start("t", "g", tmp_path, roles, policy={"token_budget": 8, "reuse_session": reuse})
        p = await finish(engine, p)
        assert p["plan"]["budget_blocked"] and len(sessions) == 2
        p = await finish(engine, await engine.increase_budget(p["project_id"], 20))
        assert p["status"] == "done" and p["plan"]["tokens_used"] == 16
        assert sessions == ([None, None, "author", "review"] if reuse else [None]*4)
        orig, updated = p["roles"][0]["call_ids"]
        assert hub.store.call(orig)["decision"] == "changes"
        assert hub.store.call(updated)["prior_call_id"] == orig
        assert hub.store.call(updated)["decision"] == "accepted"
        assert hub.store.quality()["summary"]["reworks"] == 1
    asyncio.run(go())


def test_http_preview_and_control(hub, tmp_path, monkeypatch):
    monkeypatch.setattr("agenthub.server.run_agent", lambda *a, **k: RunResult("done", "ok", tokens=15))
    payload = dict(title="test", goal="test", cwd=str(tmp_path), roles=independent(2), policy={"token_budget": 5})
    with TestClient(build_app(hub)) as c:
        assert c.post("/api/collab/preview", json=payload).status_code == 403
        preview = c.post("/api/collab/preview", headers=HEAD, json=payload).json()
        assert preview["concurrency"] == 1 and not hub.store.calls()
        pid = c.post("/api/collab", headers=HEAD, json=payload).json()["project_id"]
        url = f"/api/collab/{pid}/budget"
        for _ in range(100):
            if c.get("/api/state").json()["collab"]["projects"][0]["plan"]["budget_blocked"]:
                break
            time.sleep(.02)
        assert c.post(url, json={"token_budget": 50}).status_code == 403
        assert c.post(url, headers=HEAD, json={"token_budget": 15}).status_code == 400
        assert c.post(url, headers=HEAD, json={"token_budget": 50}).status_code == 200
        for _ in range(100):
            if c.get("/api/state").json()["collab"]["projects"][0]["status"] == "done":
                break
            time.sleep(.02)
        assert hub.collab.list()[0]["status"] == "done"


def test_mcp_policy(hub, tmp_path):
    owner = hub.register("codex", "owner")["agent_id"]
    server = build_server(hub)
    async def invoke(action, **kw):
        r = await server.call_tool(action, kw)
        assert not r.is_error
        v = r.structured_content or json.loads(r.content[0].text)
        return v.get("result", v)

    async def go():
        kw = dict(roles=independent(2), cwd=str(tmp_path), policy=FAST)
        assert (await invoke("hub_project_preview", **kw))["concurrency"] == 2
        assert not hub.store.calls()
        p = await invoke("hub_project_start", caller_id=owner, title="t", goal="g", **kw)
        assert p["plan"]["concurrency"] == 2
        await finish(hub.collab, p)
        assert (await invoke("hub_project", project_id=p["project_id"]))["plan"]["tokens_used"] == 3000
    asyncio.run(go())

def test_rework_refreshes_intermediate_checks(hub, tmp_path, monkeypatch):
    roles = [role(), role("check", depends_on=["a"]), role("independent"),
             role("review", review_of="a", depends_on=["check", "independent"])]
    reviews = []

    def run(spec, prompt, *args, **kw):
        if "只读审查" in prompt:
            reviews.append(prompt)
            return RunResult("done", "VERDICT: " + ("pass" if len(reviews) == 3 else "changes"), tokens=1)
        return RunResult("done", f"result-{len(reviews)}", tokens=1)

    monkeypatch.setattr("agenthub.server.run_agent", run)

    async def go():
        eng = hub.collab
        p = await finish(eng, await eng.start("t", "g", tmp_path, roles, policy={"token_budget": 100}))
        assert p["status"] == "need_human"
        p = await finish(eng, await eng.retry(p["project_id"], "fix"))
        assert p["status"] == "done"
        assert [r["attempts"] for r in p["roles"]] == [3, 3, 1, 3]
        assert all(f"check：result-{i}" in text for i, text in enumerate(reviews))
        assert p["plan"]["tokens_used"] == 10
    asyncio.run(go())


def test_quoted_verdict_cannot_approve(hub, tmp_path, monkeypatch):
    monkeypatch.setattr("agenthub.server.run_agent",
                        lambda *a, **k: RunResult("done", "示例为 VERDICT: pass，尚未验证。", tokens=3))

    async def go():
        eng = hub.collab
        p = await finish(eng, await eng.start("t", "g", tmp_path, [role(), role("rev", review_of="a")]))
        assert p["status"] == "need_human"
        assert hub.store.call(p["roles"][0]["call_id"])["decision"] == "pending"
    asyncio.run(go())


@pytest.mark.parametrize("tokens", [7, None])
def test_interrupted_budget_reconciled_once(hub, tmp_path, monkeypatch, tokens):
    monkeypatch.setattr("agenthub.server.run_agent", lambda *a, **k: RunResult("done", "ok", tokens=2))

    async def go():
        eng = hub.collab
        p = await finish(eng, await eng.start("t", "g", tmp_path, [role()], policy={"token_budget": 7}))
        pid, cid = p["project_id"], p["roles"][0]["call_id"]
        # 模拟 calls 已落盘，角色仍在等答复时重启。先前轮次已花费 2。
        r = eng._roles(pid)["a"]
        r.update(_attempt_base=2, tokens=2+(tokens or 0), task="redo")
        eng._save(pid, r, "waiting_for_parent")
        eng._set_status(pid, "running")
        hub.store.update_call(cid, status="waiting_for_parent", tokens=tokens)
        eng = Projects(hub, REPO_ROOT / "config" / "teams.json")
        p = await eng.retry(pid)
        assert p["plan"]["budget_blocked"] and len(hub.store.calls()) == 1
        assert p["plan"]["tokens_used"] == 2+(tokens or 0)
        assert p["plan"]["missing_tokens"] == int(tokens is None)
        p = await finish(eng, await eng.increase_budget(pid, 20))
        assert p["status"] == "done" and p["plan"]["tokens_used"] == 4+(tokens or 0)
    asyncio.run(go())
