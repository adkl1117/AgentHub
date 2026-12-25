"""Use real case jobs and collaboration review, replacing only the Codex process."""
import asyncio
import json
import time
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from agenthub.runner import RunResult
from agenthub.server import build_app
from test_case_jobs import register
from test_engineering import HEAD, idle
from test_node_review import PASS, simulate


START = dict(project="validation", case_id="case", metric="y", goal="Find x for y = 4",
             params={"x": 1}, reference=4, adjustable=["x"])
FIX = "SCRIPT: solve(x=2)\nANALYSIS: x=2 predicts y=4"
STOP = "SCRIPT: stop()\nANALYSIS: y=4 meets the target"
CHANGES = "S1: Explain the proposed value\nVERDICT: changes"


@pytest.fixture
def research(hub):
    hub.specs["codex"] = dict(hub.specs["fake"], effort_args=["--effort", "{effort}"],
                              default_model="test", session_from="json:session_id",
                              resume=["--resume", "{session_id}"])
    register(hub)
    return hub.research


async def settled(research, rid):
    async def wait():
        while research.tasks:
            await asyncio.sleep(.05)
    await asyncio.wait_for(wait(), 20)
    return research.get(rid)


def run(research, **kw):
    async def scenario():
        initial = research.start(**{**START, **kw})
        return await settled(research, initial["id"])
    return asyncio.run(scenario())


def test_fix_then_pass_under_independent_review(research, hub, monkeypatch):
    calls = simulate(monkeypatch, [FIX, PASS, STOP, PASS])
    result = run(research)
    assert result["status"] == "done", result
    a, b = result["rounds"]
    assert a["project_id"] != b["project_id"] and a["job_id"] != b["job_id"]
    assert [r["value"] for r in (a, b)] == [1, 4]
    assert a["accepted"] is False and b["accepted"] is True
    assert a["abs_error"] == 3 and a["rel_error"] == .75 and b["abs_error"] == 0
    assert a["params"] == {"x": 1} and b["params"] == {"x": 2}
    assert a["script"] == "solve(x=2)" and b["script"] == "stop()"
    assert all(r["verdict"] == "pass" and r["analysis"] for r in (a, b))
    assert len(calls) == 4 and not any(call[1] for call in calls)
    assert [call[2]["effort"] for call in calls] == ["medium", "high"] * 2
    for r in (a, b):
        project = hub.collab._project(r["project_id"])
        assert project["status"] == "done" and project["plan"]["node_review"]
        assert project["plan"]["tokens_used"] == 20
    assert result["tokens_used"] == 40 and all(r["tokens"] == 20 for r in (a, b))
    assert a["job_id"] in result["report"] and b["job_id"] in result["report"]
    report = Path(result["report_path"])
    assert report.is_absolute() and report.is_relative_to(hub.s.home)
    archived = json.loads(report.read_text(encoding="utf-8"))
    assert archived["id"] == result["id"] and archived["status"] == "done"
    assert archived["rounds"][-1]["job_id"] == b["job_id"]


def test_two_negative_verdicts_block_the_new_job(research, hub, monkeypatch):
    revised = FIX + "\nR1: accept | squaring 2 independently gives 4"
    calls = simulate(monkeypatch, [FIX, CHANGES, revised, CHANGES])
    result = run(research)
    assert result["status"] == "rejected", result
    assert len(calls) == 4 and "Explain the proposed value" in calls[2][0]
    assert "squaring 2 independently gives 4" in calls[3][0]
    assert len(result["rounds"]) == len(hub.engineering.state()["jobs"]) == 1
    pid = result["rounds"][0]["project_id"]
    assert hub.collab._project(pid)["status"] == "need_human"


def test_only_reviewed_revision_is_executed(research, monkeypatch):
    proposed = "SCRIPT: solve(x=3)\nANALYSIS: initial proposal"
    revised = FIX + "\nR1: accept | squaring 2 independently gives 4"
    calls = simulate(monkeypatch, [proposed, CHANGES, revised, PASS, STOP, PASS])
    result = run(research)
    assert result["status"] == "done", result
    assert len(calls) == 6 and result["tokens_used"] == 60
    a, b = result["rounds"]
    assert a["tokens"] == 40 and b["tokens"] == 20
    assert a["script"] == "solve(x=2)" and b["value"] == 4


def test_changed_author_output_cannot_trigger_recalculation(research, hub, monkeypatch):
    from agenthub import research as implementation

    original = implementation.approved_text

    def replace_before_use(root, project):
        author = next(r for r in project["roles"] if r["name"] == "analyst")
        path = root / (author["call_id"] + ".md")
        source = path.read_text(encoding="utf-8")
        path.write_text(source.replace("solve(x=2)", "solve(x=3)"), encoding="utf-8")
        return original(root, project)

    monkeypatch.setattr(implementation, "approved_text", replace_before_use)
    calls = simulate(monkeypatch, [FIX, PASS])
    result = run(research)
    assert result["status"] == "rejected" and len(calls) == 2
    assert len(hub.engineering.state()["jobs"]) == 1


@pytest.mark.parametrize("reply", [
    "SCRIPT: solve(force=2)\nANALYSIS: wrong parameter",
    "SCRIPT: solve(x=2)\nSCRIPT: solve(x=1)\nANALYSIS: ambiguous",
    "SCRIPT: solve(x=3**9)\nANALYSIS: exponent outside the job language",
    "SCRIPT: solve(x=2);stop()\nANALYSIS: unexpected extra statement",
    "SCRIPT: solve(x=2)",
])
def test_pass_does_not_authorize_invalid_script(research, hub, monkeypatch, reply):
    simulate(monkeypatch, [reply, PASS])
    result = run(research)
    assert result["status"] in ("failed", "rejected"), result
    assert len(hub.engineering.state()["jobs"]) == 1


def test_only_authorized_parameters_can_change(hub, research, monkeypatch):
    spec = {"type": "number", "default": 1}
    register(hub, key="two", parameters={"x": spec, "fixed": spec})
    simulate(monkeypatch, ["SCRIPT: solve(x=2, fixed=3)\nANALYSIS: change both", PASS])
    result = run(research, case_id="two")
    assert result["status"] in ("failed", "rejected"), result
    assert len(hub.engineering.state()["jobs"]) == 1


def test_stopping_with_wrong_answer_is_not_success(research, hub, monkeypatch):
    simulate(monkeypatch, [STOP, PASS])
    result = run(research)
    assert result["status"] == "failed"
    assert result["rounds"][0]["verdict"] == "pass"
    assert result["rounds"][0]["accepted"] is False
    assert len(hub.engineering.state()["jobs"]) == 1


@pytest.mark.parametrize("bad", [
    {"goal":" "}, {"reference":None}, {"metric":"missing"}, {"adjustable":["x","x"]},
    {"adjustable":["unknown"]}, {"token_budget":False}, {"token_budget":0}, {"rtol":-1},
    {"params":{"x":"bad"}}, {"reference":{"formula":"x / 0"}},
])
def test_invalid_plan_submits_nothing(research, hub, bad):
    with pytest.raises(ValueError):
        research.start(**{**START, **bad})
    assert not research.index()["runs"] and not research.tasks
    assert not hub.engineering.state()["jobs"] and not hub.store.calls()


def test_passed_calculation_cannot_be_replaced(research, hub, monkeypatch):
    simulate(monkeypatch, ["SCRIPT: solve(x=1)\nANALYSIS: try again", PASS])
    result = run(research, params={"x": 2})
    assert result["status"] in ("failed", "rejected"), result
    assert len(hub.engineering.state()["jobs"]) == 1


def test_second_attempt_ends_the_search(research, hub, monkeypatch):
    calls = simulate(monkeypatch, ["SCRIPT: solve(x=3)\nANALYSIS: test", PASS, FIX, PASS])
    result = run(research)
    assert result["status"] in ("failed", "rejected"), result
    assert len(calls) == 4
    assert len(result["rounds"]) == len(hub.engineering.state()["jobs"]) == 2


def test_authority_frozen_at_submission(research, hub, monkeypatch):
    simulate(monkeypatch, [FIX, PASS])
    async def scenario():
        allowed = []
        baseline = {"formula":"4"}
        start = research.start(**{**START, "adjustable":allowed, "reference":baseline})
        allowed.append("x")
        baseline["formula"] = "1"
        start["adjustable"].append("x")
        result = await settled(research, start["id"])
        assert result["adjustable"] == [] and result["reference"] == {"formula":"4"}
        assert result["rounds"][0]["reference"] == 4
        assert result["status"] == "rejected" and len(result["rounds"]) == 1
    asyncio.run(scenario())


@pytest.mark.parametrize("outputs", [
    [RunResult("done", FIX, tokens=None), PASS],
    [FIX, RunResult("done", PASS, tokens=None)],
])
def test_unknown_usage_blocks_redispatch(research, hub, monkeypatch, outputs):
    calls = simulate(monkeypatch, outputs)
    result = run(research)
    assert result["status"] in ("failed", "rejected"), result
    assert len(calls) <= 2 and len(hub.engineering.state()["jobs"]) == 1


@pytest.mark.parametrize("outputs, count", [
    ([RunResult("done", FIX, tokens=120000), PASS], 1),
    ([FIX, RunResult("done", PASS, tokens=119990)], 2),
])
def test_budget_does_not_start_a_second_calculation(research, hub, monkeypatch, outputs, count):
    calls = simulate(monkeypatch, outputs)
    result = run(research)
    assert result["status"] in ("failed", "rejected"), result
    assert len(calls) == count and len(hub.engineering.state()["jobs"]) == 1


def test_cancel_before_solver_start(research, hub, monkeypatch):
    calls = simulate(monkeypatch, [])
    lab = hub.engineering
    lab.portfolio.configure("validation", 5, 1, 1)

    async def scenario():
        run_id = research.start(**START)["id"]
        for _ in range(100):
            if lab.active():
                break
            await asyncio.sleep(.02)
        assert lab.active()[0]["status"] == "queued"
        research.cancel(run_id)
        result = await settled(research, run_id)
        await idle(lab)
        assert result["status"] == "cancelled" and not lab.active() and not calls
    asyncio.run(scenario())


def test_research_http(research, hub, monkeypatch):
    calls = simulate(monkeypatch, [STOP, PASS])
    api = "/api/research-agent"
    with TestClient(build_app(hub)) as c:
        assert c.post(api, json=START).status_code == 403
        assert c.post(api, headers=HEAD, json=dict(START, entry="bad.py")).status_code == 400
        start = c.post(api, headers=HEAD, json=dict(START, params={"x": 2})).json()
        url = api + "/" + start["id"]
        assert c.post(url + "/cancel", json={}).status_code == 403
        for _ in range(300):
            data = c.get(url).json()
            if data["status"] not in ("planning", "running", "reviewing"):
                break
            time.sleep(.05)
        assert data["status"] == "done", data
        assert start["id"] in c.get(api).text
        assert len(calls) == 2 and len(data["rounds"]) == 1
        assert c.get(api + "/missing").status_code == 400
