"""逐节点审查的流程、轮次上限、拒绝理由及放行权。"""
import asyncio
import json

import pytest

from agenthub.node_review import parse_review, parse_responses
from agenthub.runner import RunResult
from agenthub.projects import Projects
from test_projects import role, finish

POLICY = {"node_review": True}
CHANGES = "S1: 添加空列表用例\nS2: 修改接口\nVERDICT: changes"
RESPONSE = "补充空输入验证。\nR1: accept | 已验证空列表\nR2: reject | 接口由用户固定"
PASS = "已核对改动和拒绝理由\nVERDICT: pass"


@pytest.fixture
def engine(hub):
    hub.specs["codex"] = dict(hub.specs["fake"], effort_args=["--effort", "{effort}"],
                              default_model="test", session_from="json:session_id",
                              resume=["--resume", "{session_id}"])
    return hub.collab


def work(name="a", **kw):
    return role(name, platform="codex", **kw)


def simulate(monkeypatch, outputs):
    seen = []

    def run(spec, prompt, cwd, write, *args, **kw):
        seen.append((prompt, write, kw))
        item = outputs[len(seen)-1]
        if isinstance(item, RunResult):
            return item
        return RunResult("done", item, tokens=10, session_id=kw.get("resume_session_id") or str(len(seen)))
    monkeypatch.setattr("agenthub.server.run_agent", run)
    return seen


@pytest.mark.parametrize("effort,expected", [("low", "medium"), ("medium", "high"),
                                              ("high", "xhigh"), ("xhigh", "xhigh")])
def test_expand_and_preview(engine, hub, tmp_path, effort, expected):
    roles = [work(effort=effort), work("review_a", depends_on=["a"])]
    p = engine.preview(tmp_path, roles, policy=POLICY)
    assert p["concurrency"] == 1 and len(p["roles"]) == 4
    assert next(r for r in p["roles"] if r["review_of"] == "a")["effort"] == expected
    assert len({r["name"] for r in p["roles"]}) == 4
    assert len(engine.preview(tmp_path, roles, policy={})["roles"]) == 2
    assert len(engine.preview(tmp_path, template="build_review", policy=POLICY)["roles"]) == 2
    assert len(engine.preview(tmp_path, template="research_build_review", policy=POLICY)["roles"]) == 6
    assert not hub.store.calls()


def test_validation(engine, hub, tmp_path):
    for roles in ([work(effort="unknown")], [work(), work("b", review_of="a"), work("c", review_of="b")],
                  [work(), role("b", review_of="a")], [work(), work("b", depends_on=["a"]),
                                                       work("c", depends_on=["b"], review_of="a")]):
        assert "error" in engine.preview(tmp_path, roles, policy=POLICY)
    assert "error" in engine.preview(tmp_path, [work()], policy={"node_review": 1})
    del hub.specs["codex"]
    assert "error" in engine.preview(tmp_path, [role()], policy=POLICY)


@pytest.mark.parametrize("reuse", [True, False])
def test_reasoned_disagreement(engine, hub, tmp_path, monkeypatch, reuse):
    hub.allow_write = True
    seen = simulate(monkeypatch, ["initial", CHANGES, RESPONSE, PASS, "next", PASS])

    async def go():
        p = await engine.start("t", "g", tmp_path, [work(write=True), work("publish", depends_on=["a"])],
                               policy=dict(POLICY, reuse_session=reuse))
        p = await finish(engine, p)
        assert p["status"] == "done", p
        author, downstream, reviewer, final = p["roles"]
        assert reviewer["name"] in downstream["depends_on"]
        assert [x[1] for x in seen] == [True, False, True, False, False, False]
        assert [x[2]["effort"] for x in seen] == ["medium", "high"]*3
        assert [x[2].get("resume_session_id") for x in seen[:4]] == [None, None, "1" if reuse else None, "2" if reuse else None]
        assert "添加空列表用例" in seen[2][0] and "initial" in seen[2][0]
        assert "接口由用户固定" in seen[3][0] and "节点审查 2/2" in seen[3][0]
        assert "任务 publish" in seen[4][0]
        assert p["plan"]["tokens_used"] == 60 and len(final["review_history"]) == 1
        assert "_delivery" not in str(p)
        first, second = reviewer["review_history"]
        assert (first["verdict"], second["verdict"]) == ("changes", "pass")
        assert [a["decision"] for a in first["responses"]] == ["accept", "reject"]
        assert first["response_call_id"] == second["target_call_id"] == author["call_id"]
        assert hub.store.call(first["target_call_id"])["decision"] == "changes"
        assert hub.store.call(author["call_id"])["decision"] == "accepted"
        assert "pass" in hub.inbox(author["sub_agent_id"])["messages"][-1]["text"]
        brief = await engine.brief(p["project_id"])
        assert brief["roles"][2]["review_history"] == reviewer["review_history"]
    asyncio.run(go())


@pytest.mark.parametrize("outputs,count", [
    (["built", CHANGES, RESPONSE, CHANGES], 4),
    (["built", CHANGES, "R1: accept | fixed"], 3),
    (["built", CHANGES, "R1: reject | \nR2: accept | ok"], 3),
    (["built", "quoted VERDICT: pass"], 2),
    (["built", RunResult("done", PASS, effort="low", tokens=3)], 2),
    (["built", CHANGES, RESPONSE, RunResult("failed", "error", tokens=1)], 4),
])
def test_no_bypass(engine, hub, tmp_path, monkeypatch, outputs, count):
    seen = simulate(monkeypatch, outputs)

    async def go():
        p = await engine.start("t", "g", tmp_path, [work(), work("rev", review_of="a"),
                               work("release", depends_on=["a"])], policy=POLICY)
        p = await finish(engine, p)
        pid = p["project_id"]
        assert p["status"] == "need_human" and p["roles"][2]["status"] == "blocked"
        assert any(r.get("review_block") for r in p["roles"])
        assert "error" in await engine.accept(pid, "rev")
        assert "error" in await engine.retry(pid, "强制通过")
        assert "error" in await engine.increase_budget(pid, 100)
        reopened = Projects(hub, engine.file)
        assert "error" in await reopened.retry(pid)
        assert len(seen) == count
        assert reopened.cancel(pid)["status"] == "cancelled"
    asyncio.run(go())


def test_node_budget_and_restart(engine, hub, tmp_path, monkeypatch):
    seen = simulate(monkeypatch, ["built", CHANGES, RESPONSE, PASS])

    async def go():
        p = await finish(engine, await engine.start("t", "g", tmp_path, [work()],
                                                    policy=dict(POLICY, token_budget=20)))
        assert p["plan"]["budget_blocked"] and len(seen) == 2
        restored = Projects(hub, engine.file)
        p = await finish(restored, await restored.increase_budget(p["project_id"], 50))
        assert p["status"] == "done" and p["plan"]["tokens_used"] == 40
        assert "拒绝" in seen[-1][0] and len(seen) == 4
    asyncio.run(go())


def test_invalid_messages():
    for text in ("", "VERDICT: changes", "S2: oops\nVERDICT: changes",
                 PASS+"\nVERDICT: changes", "S1: fix\nVERDICT: pass"):
        with pytest.raises(ValueError):
            parse_review(text, "", "")
    with pytest.raises(ValueError):
        parse_review(PASS, "failed", "")
    with pytest.raises(ValueError):
        parse_responses("R1: accept | a\nR1: reject | b", 2)


def test_mcp_review_and_reported_effort(engine, hub, tmp_path, monkeypatch):
    from agenthub.server import build_server
    owner = hub.register("codex", "owner")["agent_id"]
    server = build_server(hub)
    seen = simulate(monkeypatch, [RunResult("done", "built", tokens=3, effort="high"), PASS])

    async def invoke(action, **kw):
        r = await server.call_tool(action, kw)
        assert not r.is_error
        v = r.structured_content or json.loads(r.content[0].text)
        return v.get("result", v)

    async def go():
        kw = dict(roles=[work(effort="medium")], cwd=str(tmp_path), policy=POLICY)
        preview = await invoke("hub_project_preview", **kw)
        assert preview["roles"][1]["effort"] == "high"
        p = await invoke("hub_project_start", caller_id=owner, title="t", goal="g", **kw)
        await finish(engine, p)
        brief = await invoke("hub_project", project_id=p["project_id"])
        assert brief["status"] == "done"
        assert brief["roles"][1]["review_of"] == "a"
        assert seen[1][2]["effort"] == brief["roles"][1]["review_history"][0]["effort"] == "xhigh"
        assert len(seen) == 2
    asyncio.run(go())


def test_retry_limit_includes_failed_review(engine, hub, tmp_path, monkeypatch):
    seen = simulate(monkeypatch, ["built", RunResult("failed", "error", tokens=1), CHANGES])

    async def go():
        p = await finish(engine, await engine.start("t", "g", tmp_path, [work()], policy=POLICY))
        pid = p["project_id"]
        assert p["status"] == "failed"
        p = await finish(engine, await engine.retry(pid))
        assert p["status"] == "need_human"
        assert "error" in await engine.retry(pid)
        assert len(seen) == 3
    asyncio.run(go())
