"""合作项目只跑临时目录中的假平台。"""
import asyncio
import json
import sys
from pathlib import Path

import pytest

from agenthub.projects import Projects, _prompt

FILE = Path(__file__).resolve().parents[1] / "config" / "teams.json"


def test_reviewer_rework_prompt():
    reviewer = dict(task="审查", review_of="A", depends_on=["A"], feedback="C 要求补核边界")
    text = _prompt(dict(goal="目标"), reviewer, {"A": dict(summary="改动", output_path="a.md")}, resume=True)
    assert all(s in text for s in (reviewer["feedback"], "重新读", "逐条", "只读审查 A", "VERDICT: <结论>"))


@pytest.fixture
def projects(hub):
    return Projects(hub, FILE)


def role(name="a", **kw):
    return dict(name=name, platform="fake", responsibility=name, task="任务 " + name) | kw


async def finish(engine, project):
    async def wait():
        p = project
        while p["status"] == "running":
            if any(r["status"] == "waiting_for_parent" for r in p["roles"]):
                await asyncio.sleep(.05)
            p = await engine.get(p["project_id"], 5)
        return p
    return await asyncio.wait_for(wait(), 20)


@pytest.mark.parametrize("roles", [
    [], [role("a" + str(i)) for i in range(9)], [role(), role()], [role("A")],
    [role("a" * 33)], [role(extra=True)], [role(write=1)], [role(platform="missing")],
    [role(depends_on=["b"])], [role(review_of="a")],
    [role(depends_on=["b"]), role("b", review_of="a")],
    [role(), role("b", review_of="a", write=True)],
    [role(), role("b", review_of="a"), role("c", review_of="a")],
    [role(task="x" * 8001)], [role(responsibility="x" * 201)],
    [role(), role("b"), role("c", review_of="a", depends_on=["b"]),
     role("d", review_of="b", depends_on=["a"])],
    [role(write=True), role("b", write=True, write_paths=["dir"])],
    [role(write=True, write_paths=["dir"]), role("b", write=True, write_paths=["x/../dir/y"])],
])
def test_invalid(projects, tmp_path, roles):
    assert "error" in asyncio.run(projects.start("t", "g", tmp_path, roles))
    assert not projects.list() and not projects.db._all("SELECT * FROM agents")


def test_start_checks(projects, hub, tmp_path):
    hub.specs["off"] = {"mode": "bridge"}
    for cwd, args in [(tmp_path / "missing", dict(roles=[role()])), (tmp_path, {}),
                      (tmp_path, dict(template="bad")), (tmp_path, dict(roles=[role(platform="off")])),
                      (tmp_path, dict(roles=[role()], template="build_review")),
                      (tmp_path, dict(roles=[role()], caller_id="bad"))]:
        assert "error" in asyncio.run(projects.start("t", "g", cwd, **args))
    assert not projects.list()


def test_templates(projects, hub, tmp_path, monkeypatch):
    templates = projects.templates()
    assert set(templates) == {"build_review", "research_build_review", "codex_squad"}
    for spec in templates.values():
        for r in spec["roles"]:
            assert "{goal}" in r["task"] and "model" not in r and "effort" not in r
    hub.specs["codex"] = dict(hub.specs["fake"], team=True)
    seen = []

    async def call(**kw):
        seen.append(kw)
        return {"error": "停止"}

    monkeypatch.setattr(hub, "call", call)

    async def run():
        await finish(projects, await projects.start("t", "目标", tmp_path, template="codex_squad"))
        assert [x["name"] for x in seen[0]["team"]] == ["code_mapper", "implementer", "tester", "reviewer"]
        assert seen[0]["write"] and "目标" in seen[0]["task"] and "grant_write" not in seen[0]
        hub.s.data_dir.mkdir(exist_ok=True)
        local = {"local": {"roles": [role(team=[])]}}
        (hub.s.data_dir / "teams.json").write_text(json.dumps(local), encoding="utf-8")
        assert projects.templates() == templates
        path = hub.s.home / "config" / "teams.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text("{", encoding="utf-8")
        assert projects.templates() == templates
        error = (await projects.start("t", "g", tmp_path, template="codex_squad"))["error"]
        assert "teams.json" in error and "line 1" in error
        path.write_text(json.dumps(local), encoding="utf-8")
        assert projects.templates() == local
        await finish(projects, await projects.start("t", "g", tmp_path, template="local"))
        assert "team" not in seen[1] and seen[1]["timeout_min"] == 30
    asyncio.run(run())


def test_parallel_denial_retry(projects, hub, tmp_path):
    hub.allow_write = False

    async def run():
        roles = [role(write=True), role("b", depends_on=["a"]), role("c", write=True, depends_on=["b"]),
                 role("d")]
        p = await projects.start("t", "目标", tmp_path, roles)
        pid = p["project_id"]
        p = await projects.get(pid, 3)
        a, b, c, d = p["roles"]
        assert a["call_id"] in hub.write_requests and d["call_id"]
        assert b["status"] == c["status"] == "pending"
        hub.decide_write(a["call_id"], "deny")
        p = await finish(projects, p)
        assert p["status"] == "failed" and p["goal"]
        assert hub.store.agent(p["caller_id"])["status"] == "failed"
        assert [r["status"] for r in p["roles"]] == ["failed", "blocked", "blocked", "done"]
        hub.allow_write = True
        p = await projects.retry(pid)
        assert hub.store.agent(p["caller_id"])["status"] == "working"
        p = await finish(projects, p)
        assert hub.store.agent(p["caller_id"])["status"] == "done"
        assert p["status"] == "done" and not p["goal"]
        assert [r["attempts"] for r in p["roles"]] == [2, 1, 1, 1]
        assert all(not r["task"] and r["summary"] for r in p["roles"])
        assert "error" in await projects.retry(pid)
    asyncio.run(run())


@pytest.mark.parametrize("mode,status,count", [("once", "done", 2), ("always", "need_human", 2),
                                               ("missing", "need_human", 1), ("pass", "done", 1)])
def test_review(projects, hub, tmp_path, mode, status, count):
    script = tmp_path / "review.py"
    script.write_text("""
import sys, json
from pathlib import Path
prompt = sys.stdin.read()
review = "只读审查" in prompt
f = Path("review" if review else "build")
again = f.exists()
f.write_text(prompt, encoding="utf-8")
answer = "已实现"
if review:
    assert "已实现" in prompt and "output_path：" in prompt
    mode = sys.argv[1]
    verdict = "changes" if mode == "always" or (mode == "once" and not again) else "pass"
    answer = "缺少测试" if mode == "missing" else "补测试\\nVERDICT: " + verdict
print(json.dumps({"result": answer}))
""", encoding="utf-8")
    hub.specs["fake"]["cmd"] = [sys.executable, str(script), mode]

    async def run():
        p = await projects.start("t", "g", tmp_path, [role(), role("b", review_of="a")])
        p = await finish(projects, p)
        a, b = p["roles"]
        assert p["status"] == status and a["attempts"] == b["attempts"] == count
        assert b["depends_on"] == ["a"] and a["output_path"] in (tmp_path / "review").read_text("utf-8")
        if count == 2:
            assert "补测试" in (tmp_path / "build").read_text("utf-8")
        if status == "done":
            assert not a["feedback"]
    asyncio.run(run())


@pytest.mark.parametrize("external", [False, True])
def test_question(projects, hub, tmp_path, external):
    async def run():
        caller = hub.register("fake", "上级")["agent_id"] if external else ""
        p = await projects.start("t", "g", tmp_path, [role(task="ASK_PARENT")], caller_id=caller)
        pid = p["project_id"]
        r = (await projects.get(pid, 3))["roles"][0]
        assert hub.store.agent(r["sub_agent_id"])["parent_id"] == (caller or p["caller_id"])
        ask = asyncio.create_task(hub.ask(r["sub_agent_id"], "确认？", 10))
        p = await projects.get(pid, 3)
        assert p["roles"][0]["question"] == "确认？"
        assert await asyncio.wait_for(projects.get(pid, 50), .5) == p
        if external:
            assert "error" in await projects.answer(pid, "a", "好")
            await hub.continue_call(caller, r["call_id"], "好")
        else:
            assert "error" not in await projects.answer(pid, "a", "好")
        assert (await ask)["reply"] == "好"
        assert (await finish(projects, p))["status"] == "done"
        if external:
            assert hub.store.agent(caller)["status"] == "working"
    asyncio.run(run())


def test_cancel(projects, hub, tmp_path):
    hub.allow_write = False

    async def run():
        p = await projects.start("t", "g", tmp_path, [role(write=True), role("b", depends_on=["a"])])
        pid = p["project_id"]
        p = await projects.get(pid, 3)
        assert "error" in projects.cancel(pid, "bad")
        p = projects.cancel(pid, p["caller_id"])
        assert hub.store.agent(p["caller_id"])["status"] == "done"
        assert not p["goal"] and all(r["status"] == "cancelled" and not r["task"] for r in p["roles"])
        assert hub.store.call(p["roles"][0]["call_id"])["status"] == "cancelled"
        await asyncio.gather(*hub.tasks)
    asyncio.run(run())


def test_restart(projects, hub, tmp_path):
    async def run():
        p = await projects.start("t", "g", tmp_path, [role()])
        for task in projects.tasks.values():
            task.cancel()
        restored = Projects(hub, FILE)
        assert restored.list(1)[0]["status"] == "interrupted" and not restored.tasks
        assert (await finish(restored, await restored.retry(p["project_id"])))["status"] == "done"
    asyncio.run(run())

@pytest.mark.parametrize("status", ["timeout", "failed"])
def test_failed_branch(projects, hub, tmp_path, monkeypatch, status):
    async def result(call_id, wait_sec):
        assert wait_sec == 50
        hub.cancel(None, call_id)
        return {"status": status, "summary": status}

    hub.allow_write = False
    monkeypatch.setattr(hub, "result", result)

    async def run():
        p = await projects.start("t", "g", tmp_path, [role(write=True), role("b", review_of="a")])
        p = await finish(projects, p)
        assert [r["status"] for r in p["roles"]] == ["failed", "blocked"]
        assert p["roles"][0]["summary"] == status
    asyncio.run(run())


def test_hub_done_outcome(projects, hub, tmp_path, monkeypatch):
    original = hub.call

    async def call(**kw):
        result = await original(**kw)
        if kw["responsibility"] == "b":
            hub.done(result["sub_agent_id"], "已审查", outcome="pass")
        return result

    monkeypatch.setattr(hub, "call", call)

    async def run():
        p = await projects.start("t", "g", tmp_path, [role(), role("b", review_of="a")])
        p = await finish(projects, p)
        assert p["status"] == "done" and p["roles"][1]["verdict"] == "pass"
    asyncio.run(run())


def test_limits_and_views(projects, hub, tmp_path):
    hub.specs["fake"]["team"] = True
    async def run():
        title, goal = "标" * 200, "目" * 8000
        roles = [role(task="任" * 8000, responsibility="责" * 200,
                      team=[dict(name="mapper", responsibility="定位", instructions="private")])]
        for t, g in [(title + "x", goal), (title, goal + "x")]:
            assert "error" in await projects.start(t, g, tmp_path, roles)
        assert not projects.list()
        p = await projects.start(title, goal, tmp_path, roles)
        pid = p["project_id"]
        brief = await projects.brief(pid, 0)
        assert set(brief) == {"project_id", "title", "status", "roles"}
        r = brief["roles"][0]
        assert set(r) == set("name platform responsibility status call_id question summary "
                             "output_path model effort tokens verdict attempts team".split())
        assert r["team"] == [{"name": "mapper", "responsibility": "定位"}]
        snapshot = projects.snapshot()
        assert set(snapshot) == {"projects"}
        assert not {"task", "feedback"} & snapshot["projects"][0]["roles"][0].keys()
        assert (await projects.get(pid))["roles"][0]["team"][0]["instructions"] == "private"
        projects.cancel(pid)
    asyncio.run(run())


def test_review_upstream_exception(projects, tmp_path):
    async def run():
        p = await projects.start("t", "g", tmp_path, [
            role(), role("check", depends_on=["a"]),
            role("review", review_of="a", depends_on=["check"]),
            role("publish", depends_on=["check"])])
        assert p["roles"][1]["depends_on"] == ["a"]
        assert "review" in p["roles"][3]["depends_on"]
        projects.cancel(p["project_id"])
    asyncio.run(run())


@pytest.mark.parametrize("action", ["accept", "retry", "note"])
def test_review_resolution(projects, hub, tmp_path, monkeypatch, action):
    calls = []

    async def call(**kw):
        name = kw["responsibility"]
        calls.append((name, kw["task"]))
        return dict(call_id=name, sub_agent_id=name)

    async def result(call_id, wait_sec):
        count = sum(name == call_id for name, _ in calls)
        if call_id == "review":
            if count == 1:
                return dict(status="done", outcome="pass", output="**VERDICT: changes**",
                            summary="补测试 VERDICT: pass")
            if count == 2:
                return dict(status="done", outcome="ok", output="VERDICT: pass",
                            summary="补文档 **VERDICT:** changes")
            return dict(status="done", outcome="ok", output="**VERDICT：PASS**")
        return dict(status="done", summary=f"{call_id}-{count}")

    monkeypatch.setattr(hub, "call", call)
    monkeypatch.setattr(hub, "result", result)

    async def run():
        roles = [role(write=True), role("publish", write=True, depends_on=["a"]),
                 role("review", review_of="a"), role("end", depends_on=["publish"])]
        p = await finish(projects, await projects.start("t", "g", tmp_path, roles))
        pid = p["project_id"]
        assert p["status"] == "need_human" and hub.store.agent(p["caller_id"])["status"] == "failed"
        assert [name for name, _ in calls] == ["a", "review", "a", "review"]
        assert [r["status"] for r in p["roles"]] == ["done", "blocked", "need_human", "blocked"]
        assert "error" in await projects.accept(pid, "a")
        if action == "accept":
            p = await projects.accept(pid, "review")
            assert "error" in await projects.accept(pid, "review")
        else:
            p = await projects.retry(pid, "补示例" if action == "note" else "")
        p = await finish(projects, p)
        assert p["status"] == "done"
        a, publish, review, end = p["roles"]
        assert review["verdict"] == ("accepted" if action == "accept" else "pass")
        assert a["attempts"] == (3 if action == "note" else 2)
        assert publish["attempts"] == end["attempts"] == 1
        assert calls[-2][0] == "publish" and a["summary"] in calls[-2][1]
        if action == "note":
            assert "补文档" in calls[4][1] and "补示例" in calls[4][1]
    asyncio.run(run())


@pytest.mark.parametrize("mode", ["pass", "changes", "fallback", "failed"])
def test_review_resume(projects, hub, tmp_path, monkeypatch, mode):
    from agenthub.runner import RunResult
    from test_continue import rspecs

    hub.specs.update(rspecs())
    seen, attempts = [], []
    original = hub.call

    async def record(**kw):
        ans = await original(**kw)
        attempts.append((kw, ans))
        return ans

    def agent(spec, prompt, *args, **kw):
        review = "只读审查" in prompt
        sid = "review" if review else "build"
        seen.append((sid, kw.get("resume_session_id")))
        if mode == "failed" and len(seen) == 3:
            return RunResult("failed", "启动后失败", tokens=3, session_id=sid)
        verdict = "changes" if len(seen) == 2 or (mode == "changes" and len(seen) == 4) else "pass"
        output = "补测试\nVERDICT: " + verdict if review else f"已实现{len(seen)}"
        return RunResult("done", output, tokens=len(seen), session_id=None if mode == "fallback" else sid)

    monkeypatch.setattr(hub, "call", record)
    monkeypatch.setattr("agenthub.server.run_agent", agent)

    async def run():
        p = await finish(projects, await projects.start("t", "项目目标文本", tmp_path,
                                                        [role(), role("b", review_of="a")]))
        assert p["status"] == {"changes": "need_human", "failed": "failed"}.get(mode, "done")
        a, b = p["roles"]
        assert a["tokens"] == 4 and b["tokens"] == (2 if mode == "failed" else 6)
        resumes = [kw for kw, ans in attempts if "resume_call_id" in kw]
        assert [x["resume_call_id"] for x in resumes] == [ans["call_id"] for _, ans in attempts[:len(resumes)]]
        assert "补测试" in resumes[0]["task"] and "重跑原来的验证" in resumes[0]["task"]
        assert all("项目目标文本" not in x["task"] for x in resumes)
        if mode != "failed":
            assert len(resumes) == 2
            assert all(x in resumes[1]["task"] for x in ("已实现3", a["output_path"], "逐条", "新问题", "VERDICT"))
        if mode == "fallback":
            assert len(attempts) == 6 and all("项目目标文本" in kw["task"] for kw, ans in attempts if "error" not in ans)
            assert all(not sid for _, sid in seen)
        else:
            assert seen[2:] == ([("build", "build")] if mode == "failed" else [("build", "build"), ("review", "review")])
        if mode in ("changes", "failed"):
            start = len(attempts)
            p = await finish(projects, await projects.retry(p["project_id"], "人工意见"))
            assert p["status"] == "done" and len(attempts) == start + 2
            assert all("resume_call_id" not in kw for kw, _ in attempts[start:])
            assert p["roles"][0]["tokens"] == 4 + start + 1
    asyncio.run(run())
