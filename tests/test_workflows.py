import asyncio
import pytest
from agenthub.engineering import Engineering
from test_case_jobs import register
from test_engineering import idle

WRITE = """import json, pathlib
pathlib.Path("data.csv").write_text("12")
json.dump({"version":"1","metrics":{"y":3}},open("result.json","w"))
"""
READ = """import json, pathlib
v=int(pathlib.Path("received.csv").read_text()) + json.load(open("input.json"))["x"]
json.dump({"version":"1","metrics":{"y":v}},open("result.json","w"))
"""


def graph(hub, code=WRITE):
    register(hub, "source", code=code, artifacts=["data.csv"])
    register(hub, "sink", code=READ, inputs=["received.csv"])
    return [dict(name="b", case_id="sink", bind={"x":"a.y"},files={"received.csv":"a.data.csv"}),
            dict(name="a", case_id="source")]


def test_flow(hub):
    lab = hub.engineering
    async def scenario():
        flow = lab.batches.start("p", graph(hub))
        assert flow["nodes"][1]["status"] == "waiting"
        await idle(lab)
        end = lab.batches.detail(flow["id"])
        assert end["status"] == "done" and end["nodes"][1]["metrics"]["y"] == 15
        a,b = [lab.get(n["job_id"]) for n in end["nodes"]]
        assert a["ended_at"] <= b["started_at"] and b["transfers"]["received.csv"]["job"] == a["id"]
    asyncio.run(scenario())


@pytest.mark.parametrize("bad", [{"depends_on":["b"]}, {"bind":{"x":"a.z"}}, {"params":{"x":1}},
                                 {"files":{"../a":"a.data.csv"}},{"files":{"received.csv":"a.run.py"}},
                                 {"name":"a"}, {"case_id":"../a"}, {"depends_on":["unavailable"]}])
def test_bad_flow(hub,bad):
    nodes=graph(hub)
    nodes[0].update(bad)
    with pytest.raises((ValueError, OSError)):
        hub.engineering.batches.start("p",nodes)
    assert not hub.engineering.active()


def test_dependency_cycle_rejected_before_enqueue(hub):
    from graphlib import CycleError

    nodes = graph(hub)  # b reads both a.y and a.data.csv
    nodes[1]["depends_on"] = ["b"]
    lab = hub.engineering
    with pytest.raises(CycleError):
        lab.batches.start("p", nodes)
    assert not lab.active() and not lab.batches.ids("workflow")


def test_parallel_branches(hub):
    lab = hub.engineering
    nodes = graph(hub)
    nodes.append(dict(nodes[0], name="c"))

    async def scenario():
        lab.portfolio.configure("p", 5, 2, 0)
        flow = lab.batches.start("p", nodes)
        await idle(lab)
        end = lab.batches.detail(flow["id"])
        assert end["status"] == "done"
        jobs = {n["name"]: lab.get(n["job_id"]) for n in end["nodes"]}
        branches = [jobs["b"], jobs["c"]]
        assert all(j["metrics"]["y"] == 15 for j in branches)
        assert jobs["a"]["ended_at"] <= min(j["started_at"] for j in branches)
        assert max(j["started_at"] for j in branches) < min(j["ended_at"] for j in branches)

    asyncio.run(scenario())


def test_failure(hub):
    lab = hub.engineering
    async def scenario():
        flow = lab.batches.start("p", graph(hub, "raise SystemExit(2)"))
        await idle(lab)
        final = lab.batches.detail(flow["id"])
        assert final["status"] == "failed"
        assert final["nodes"][1]["status"] == "blocked"
        assert not lab.get(final["nodes"][1]["job_id"])["started_at"]
    asyncio.run(scenario())


def test_reverse_order_block_propagates_without_tick(hub, monkeypatch):
    lab = hub.engineering
    active = lab.active
    monkeypatch.setattr(lab, "active", lambda: list(reversed(active())))
    nodes = graph(hub, "raise SystemExit(2)")
    nodes.append(dict(name="c", case_id="source", depends_on=["b"]))
    async def scenario():
        flow = lab.batches.start("p", nodes)
        await idle(lab)
        assert not lab.active()
        assert [n["status"] for n in lab.batches.detail(flow["id"])["nodes"]] == ["failed","blocked","blocked"]
    asyncio.run(scenario())


def test_tampered_transfer(hub):
    lab = hub.engineering
    async def scenario():
        lab.portfolio.configure("p",5,1,0)
        nodes = graph(hub)
        nodes[0]["threads"] = 2
        flow = lab.batches.start("p",nodes)
        await idle(lab)
        (lab.root/flow["nodes"][0]["job_id"]/"data.csv").write_text("21")
        lab.portfolio.configure("p",5,2,0)
        await idle(lab)
        assert "上游产物" in lab.batches.detail(flow["id"])["nodes"][1]["error"]
    asyncio.run(scenario())


def test_cancellation_and_restart(hub):
    lab = hub.engineering
    async def scenario():
        nodes = graph(hub)
        flow = lab.batches.start("p",nodes)
        lab.batches.cancel(flow["id"])
        await idle(lab)
        assert lab.batches.detail(flow["id"])["status"]=="cancelled"
        lab.portfolio.configure("p",5,1,1)
        flow = lab.batches.start("p",nodes)
        after = Engineering(hub)
        assert after.batches.detail(flow["id"])["status"]=="interrupted"
        assert not after.active()
    asyncio.run(scenario())
