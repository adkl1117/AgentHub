"""v0.7 项目交接与恢复。使用真实临时 Git 仓库、SQLite 和模拟 CLI。"""
import asyncio
import json
import subprocess
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from agenthub.config import Settings
from agenthub.runner import RunResult
from agenthub.server import Hub, build_app, build_server
from test_projects import role, finish

HEAD = {"X-AgentHub": "1"}


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), "-c", "user.name=Demo",
                                    "-c", "user.email=t@example.org", *args], text=True).strip()


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    git(root, "init", "-q")
    git(root, "commit", "--allow-empty", "-qm", "base")
    (root / "out.txt").write_text("abc")
    return root


def setup(tmp_path, specs):
    h = Hub(Settings(home=tmp_path / "isolated"), agents=specs, rules={})
    h.allow_write = True
    return h


def simulate(monkeypatch, calls):
    def run(spec, prompt, *args, **kw):
        name = prompt.split("职责：")[1].splitlines()[0]
        calls.append(name)
        review = "只读审查" in prompt or "节点审查 " in prompt
        return RunResult("done", "VERDICT: pass" if review else "交付 " + name, tokens=10)
    monkeypatch.setattr("agenthub.server.run_agent", run)


async def interrupted(h, repo, roles=None, **kw):
    """模拟已完成上游并已调度下一项，但在其真正派发前进程退出。"""
    eng = h.collab
    advance = eng._advance
    def pause(pid):
        if not any(r["status"] == "done" for r in eng._roles(pid).values()):
            advance(pid)
    eng._advance = pause
    roles = roles or [role("build", write=True, artifacts=["out.txt"]),
                      role("next", depends_on=["build"])]
    p = await eng.start("test", "do not archive this goal", repo, roles, **kw)
    assert "error" not in p, p
    pid = p["project_id"]
    async def wait_done():
        while not any(r["status"] == "done" for r in eng._roles(pid).values()):
            await asyncio.sleep(.02)
    await asyncio.wait_for(wait_done(), 8)
    assert eng._project(pid)["status"] == "running"
    eng._advance = advance
    return pid


@pytest.mark.parametrize("change", ["same", "rewrite", "delete", "head", "receipt", "unverified"])
def test_restart_selective(tmp_path, repo, specs, monkeypatch, change):
    h = setup(tmp_path, specs)
    calls = []
    simulate(monkeypatch, calls)
    async def go():
        roles = [role("build", write=True, artifacts=[] if change=="unverified" else ["out.txt"]),
                 role("next", depends_on=["build"])]
        pid = await interrupted(h, repo, roles, policy={})
        original = h.collab._roles(pid)["build"]
        eng = setup(tmp_path, specs).collab
        assert calls == ["build"] and not eng.tasks
        old = eng.handoff(pid)["recovery"]
        assert "error" in await eng.retry(pid)
        if change == "rewrite":
            (repo/"out.txt").write_text("xyz")
        if change == "delete":
            (repo/"out.txt").unlink()
        if change == "head":
            git(repo,"commit","--allow-empty","-qm","next")
        if change == "receipt":
            Path(original["output_path"]).write_text("tampered")
        data = eng.handoff(pid)
        assert "do not archive" not in str(data)
        check = data["recovery"]
        assert data["status"] == "interrupted" and check["tokens_used"] == 10
        assert check["can_resume"] == (change=="same")
        assert check["can_redispatch"] == (change!="same")
        assert check["keep"] == (["build"] if change=="same" else [])
        assert check["rerun"] == (["next"] if change=="same" else ["build","next"])
        assert "error" in await eng.recover(pid, "resume", old["revision"], "stranger")
        if change not in ("same", "unverified"):
            assert "error" in await eng.recover(pid, "resume", old["revision"])
        action = "resume" if change=="same" else "redispatch"
        assert "error" in await eng.recover(pid, "redispatch" if action=="resume" else "resume", check["revision"])
        p = await eng.recover(pid, action, check["revision"])
        assert "error" in await eng.recover(pid, action, check["revision"])
        p = await finish(eng,p)
        assert p["status"]=="done"
        assert calls == (["build","next"] if change=="same" else ["build","build","next"])
        assert p["plan"]["tokens_used"] == 10*len(calls)
        assert {"start","delivery","interruption","recovery","handoff"} <= {
            e["kind"] for e in eng.handoff(pid)["entries"]}
    asyncio.run(go())


def test_budget_pause_on_restart(tmp_path, repo, specs, monkeypatch):
    h = setup(tmp_path, specs)
    calls = []
    simulate(monkeypatch, calls)
    async def go():
        pid = await interrupted(h,repo,policy={"token_budget":11})
        eng = setup(tmp_path,specs).collab
        check = eng.handoff(pid)["recovery"]
        assert check["issues"] and check["can_resume"]
        p = await eng.recover(pid, "resume", check["revision"])
        assert p["plan"]["budget_blocked"] and calls == ["build"]
        assert "error" in await eng.retry(pid)
        p = await finish(eng, await eng.increase_budget(pid,20000))
        assert p["status"] == "done" and calls == ["build","next"]
    asyncio.run(go())


def test_handoff_records_and_filters(tmp_path, repo, specs, monkeypatch):
    hub = setup(tmp_path,specs)
    simulate(monkeypatch, [])
    eng = hub.collab
    async def go():
        p = await finish(eng, await eng.start("t","g",repo,[role(),role("rev",review_of="a")]))
        pid = p["project_id"]
        assert "error" in eng.add_handoff(pid,"decision","选择 A")
        assert "error" in eng.add_handoff(pid,"decision","选择 A","复算一致",caller_id="other")
        for bad in (["../data"], ["nope"], "a", ["x"]*11):
            assert "error" in eng.add_handoff(pid,"handoff","note",artifacts=bad)
        assert eng.add_handoff(pid,"decision","选择 A","复算一致",["out.txt"],p["caller_id"])["ok"]
        assert eng.add_handoff(pid,"handoff","交给下一班")["ok"]
        out = setup(tmp_path,specs).collab.handoff(pid)
        assert out["summary"] == "交给下一班"
        assert [x["kind"] for x in out["entries"]] == ["handoff","decision","handoff","review","delivery","start"]
        assert all(x["state"] == "current" for x in out["entries"])
        assert len(eng.journal.index(str(repo.resolve()),git(repo,"rev-parse","HEAD"))["projects"]) == 1
        assert not eng.journal.index(str(repo.parent))["projects"]
        assert not eng.journal.index(head="12345")["projects"]
        (repo/"out.txt").write_text("xyz")
        assert eng.handoff(pid)["entries"][1]["state"]=="stale"
    asyncio.run(go())


def test_http_mcp(tmp_path, repo, specs, monkeypatch):
    h = setup(tmp_path,specs)
    calls = []
    simulate(monkeypatch, calls)
    pid = asyncio.run(interrupted(h,repo))
    h = setup(tmp_path,specs)
    owner = h.collab._project(pid)["caller_id"]
    endpoint=f"/api/collab/{pid}/"
    with TestClient(build_app(h)) as c:
        assert c.get("/handoff").status_code == 200
        assert c.get("/api/handoffs").json()["projects"][0]["project_id"]==pid
        assert c.post(endpoint+"recover",json={}).status_code==403
        assert c.post(endpoint+"handoff",json={}).status_code==403
        assert c.post(endpoint+"handoff",headers=HEAD,json={"kind":"decision","summary":"a"}).status_code==400
        check=c.get(endpoint+"handoff").json()["recovery"]
        assert c.post(endpoint+"handoff",headers=HEAD,json={"kind":"handoff","summary":"A"}).json()["ok"]
        assert c.post(endpoint+"recover",headers=HEAD,json={"action":"resume","revision":check["revision"]}).status_code==400
    mcp = build_server(h)
    async def invoke(name, **kw):
        r=await mcp.call_tool("hub_"+name,kw)
        value=r.structured_content or json.loads(r.content[0].text)
        return value.get("result",value)
    async def go():
        assert (await invoke("handoffs"))["projects"]
        kw = dict(kind="decision",summary="b",reason="a", project_id=pid)
        assert "error" in await invoke("project_record",caller_id="stranger",**kw)
        assert (await invoke("project_record",caller_id=owner,**kw))["ok"]
        p=await invoke("project_handoff",project_id=pid)
        response=await invoke("project_recover",caller_id=owner,project_id=pid,action="resume",
                              revision=p["recovery"]["revision"])
        assert (await finish(h.collab,response))["status"]=="done"
    asyncio.run(go())


def test_stale_downstream_and_recheck(tmp_path, repo, specs, monkeypatch):
    h = setup(tmp_path,specs)
    calls = []
    simulate(monkeypatch, calls)
    async def go():
        eng = h.collab
        advance = eng._advance
        def pause(pid):
            if eng._roles(pid)["verify"]["status"] != "done":
                advance(pid)
        eng._advance = pause
        roles = [role("build", write=True, artifacts=["out.txt"]), role("verify", depends_on=["build"]),
                 role("release", depends_on=["verify"])]
        p = await eng.start("test", "g", repo, roles)
        pid = p["project_id"]
        async def wait_done():
            while eng._roles(pid)["verify"]["status"] != "done":
                await asyncio.sleep(.02)
        await asyncio.wait_for(wait_done(), 8)
        eng = setup(tmp_path, specs).collab
        (repo/"out.txt").write_text("aaa")
        check = eng.handoff(pid)["recovery"]
        assert check["rerun"] == ["build","verify","release"]
        (repo/"out.txt").write_text("bbb")
        assert "error" in await eng.recover(pid,"redispatch",check["revision"])
        assert calls == ["build","verify"]
        (repo/"out.txt").write_text("abc")
        eng.db.record_acceptance(eng._roles(pid)["build"]["call_id"],"rejected","wrong")
        assert eng.handoff(pid)["recovery"]["keep"] == []
    asyncio.run(go())


def test_node_gate_restored(tmp_path, repo, specs, monkeypatch):
    specs["codex"] = dict(specs["fake"], effort_args=["--effort","{effort}"])
    h = setup(tmp_path,specs)
    calls = []
    simulate(monkeypatch, calls)
    async def go():
        pid = await interrupted(h,repo,[role("build",platform="codex",artifacts=["out.txt"])],
                                policy={"node_review":True})
        eng = setup(tmp_path,specs).collab
        check=eng.handoff(pid)["recovery"]
        assert check["keep"]==["build"] and check["rerun"]==["review_build"]
        assert "error" in await eng.accept(pid,"review_build")
        p = await finish(eng, await eng.recover(pid,"resume",check["revision"]))
        assert p["status"]=="done" and p["roles"][1]["verdict"]=="pass"
        assert len(calls)==2
    asyncio.run(go())
