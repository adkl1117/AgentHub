"""Static plan validation and the real collab state machine with fake CLI responses."""
import asyncio
import json
from pathlib import Path
import time

import pytest
from starlette.testclient import TestClient

from agenthub.planner import Planner, _nodes
from agenthub.runner import RunResult
from agenthub.server import build_app
from test_case_jobs import register
from test_engineering import HEAD
from test_node_review import PASS, simulate
from test_projects import finish


NODES = [{"name": "a", "case_id": "square", "params": {"x": 4}},
         {"name": "b", "case_id": "square", "bind": {"x": "a.y"}}]
ANSWER = json.dumps(NODES)
START = dict(project="probe", goal="Square twice", case_ids=["square"])
CHANGES = "S1: 核对单位\nVERDICT: changes"
REVISED = ANSWER + "\nR1: accept | 已核对单位"


@pytest.fixture
def planner(hub):
    hub.specs["codex"] = dict(hub.specs["fake"], effort_args=["--effort", "{effort}"],
                              default_model="test", session_from="json:session_id",
                              resume=["--resume", "{session_id}"])
    register(hub, key="square")
    register(hub, key="private")
    return Planner(hub)


def settled(planner, **kw):
    async def scenario():
        current = await planner.start(**{**START, **kw})
        assert current["status"] == "running" and current["nodes"] == []
        await finish(planner.hub.collab, await planner.hub.collab.get(current["id"]))
        return await planner.get(current["id"])
    return asyncio.run(scenario())


@pytest.mark.parametrize("outputs", [[ANSWER, PASS], ["[]", CHANGES, REVISED, PASS]])
def test_only_approved_nodes_without_submitting_work(planner, hub, monkeypatch, outputs):
    seen = simulate(monkeypatch, outputs)
    result = settled(planner)
    assert result["status"] == "done", result
    assert result["nodes"] == NODES
    assert result["tokens_used"] == 10 * len(outputs)
    review = result["review"]
    assert review["effort"] == "high" and review["rounds"] == len(outputs) // 2
    assert review["verdict"] == "pass" and review["reviewer_call"] != review["author_call"]
    assert result["id"] == result["project_id"]
    assert "Square twice" in seen[0][0] and "private" not in seen[0][0]
    assert [call[2]["effort"] for call in seen] == ["medium", "high"] * (len(outputs) // 2)
    assert not any(call[1] for call in seen)
    assert not hub.engineering.batches.ids("workflow") and not hub.engineering.state()["jobs"]
    assert asyncio.run(Planner(hub).get(result["id"])) == result


@pytest.mark.parametrize("outputs,budget", [
    ([ANSWER, CHANGES, REVISED, CHANGES], 1000),
    ([ANSWER], 10),
    ([RunResult("done", ANSWER, tokens=None)], 1000),
    ([ANSWER, "OK"], 1000),
    ([ANSWER.replace("square", "private"), PASS], 1000),
    ([ANSWER.replace("a.y", "b.y"), PASS], 1000),
])
def test_rejection(planner, hub, monkeypatch, outputs, budget):
    calls = simulate(monkeypatch, outputs)
    result = settled(planner, token_budget=budget)
    assert len(calls) == len(outputs)
    assert result["status"] == "rejected" and not result["nodes"] and result["error"]
    assert not hub.engineering.state()["jobs"]


@pytest.mark.parametrize("invalid", [
    {"project": " "}, {"goal": ""}, {"goal": "x"*801}, {"token_budget": 0}, {"token_budget": True},
    {"case_ids": []}, {"case_ids": ["unknown"]}, {"case_ids": ["square", "square"]}, {"case_ids": [1]},
])
def test_invalid_no_dispatch(planner, hub, invalid):
    with pytest.raises(ValueError):
        asyncio.run(planner.start(**{**START, **invalid}))
    assert not hub.store.calls()


@pytest.mark.parametrize("text", [
    ANSWER + "\nextra", ANSWER + ANSWER, "json\n" + ANSWER, "[]",
    '[{"name":"a","case_id":"square","params":{"x":NaN}}]',
    '[{"name":"a","case_id":"square","params":{"x":1,"x":2}}]',
    '[{"name":"a","case_id":"square","params":{"x":1,"unknown":3}}]',
    '[{"name":"a","case_id":"square","entry":"file.py"}]',
    '[{"name":"a","case_id":"square","files":{"../a":"a.data.csv"}}]',
    '[{"name":"a","case_id":"square","priority":9}]',
    '[{"name":"a","case_id":"square","params":null}]',
    '[{"name":"a","case_id":"private"}]',
    '[{"name":"a","case_id":"square","depends_on":["b"]}]',
])
def test_invalid_graph(planner, text):
    from agenthub import casebook
    digest = casebook.get(planner.lab.home, "square")["digest"]
    with pytest.raises(ValueError):
        _nodes(text, dict(project="test", digests={"square": digest}), planner.lab)


def test_tampered_output_or_registration_is_not_previewed(planner, hub, monkeypatch):
    simulate(monkeypatch, [ANSWER, PASS])
    result = settled(planner)
    pid = result["id"]
    role = hub.collab._roles(pid)["author"]
    path = Path(role["output_path"])
    content = path.read_bytes()
    path.write_bytes(content.replace(b'"x": 4', b'"x": 5'))
    assert asyncio.run(planner.get(pid))["status"] == "rejected"
    path.write_bytes(content)
    (hub.s.home / "config/cases/square/run.py").write_text("print('new')")
    assert asyncio.run(planner.get(pid))["status"] == "rejected"
    assert not hub.engineering.state()["jobs"]


def test_cancel_is_limited_to_planner_projects(planner, hub, monkeypatch):
    simulate(monkeypatch, [ANSWER, PASS])

    async def go():
        with pytest.raises(ValueError):
            await planner.cancel("project-unrelated")
        request = await planner.start(**START)
        result = await planner.cancel(request["id"])
        assert result["status"] == "cancelled" and not result["nodes"]
        assert not hub.engineering.state()["jobs"]
    asyncio.run(go())


def test_planner_http(planner, hub, monkeypatch):
    simulate(monkeypatch, [ANSWER, PASS])
    url = "/api/planner"
    with TestClient(build_app(hub)) as client:
        assert client.post(url, json=START).status_code == 403
        assert client.post(url, json=dict(START, cwd="new"), headers=HEAD).status_code == 400
        assert client.post(url, json={}, headers=HEAD).status_code == 400
        assert client.get(url+"/unknown").status_code == 400
        request = client.post(url, json=START, headers=HEAD).json()
        endpoint = url + "/" + request["id"]
        assert client.post(endpoint+"/cancel", json={}).status_code == 403
        for _ in range(120):
            result = client.get(endpoint).json()
            if result["status"] != "running":
                break
            time.sleep(.04)
        assert result["nodes"] == NODES and result["status"] == "done"
        assert not hub.engineering.state()["jobs"]
