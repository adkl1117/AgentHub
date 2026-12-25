"""Exercise whole-workflow loops and scans with real, isolated Python jobs."""
import asyncio
import time

import pytest
from starlette.testclient import TestClient

from agenthub.series import Series
from agenthub.server import build_app
from test_case_jobs import register
from test_engineering import HEAD, idle


BEAM = """import json
x = json.load(open("input.json"))["x"]
json.dump({"version":"1","metrics":{"y":1-1/x**2}},open("result.json","w"))
"""
SPEC = dict(project="mesh", nodes=[{"name":"n", "case_id":"case"}], metric="n.y",
            mode="loop", axes={"n.x":[2,4,8,16]}, reference=1, rtol=.02)


@pytest.fixture
def service(hub):
    return hub.series


async def result(service, **args):
    key = service.start(**{**SPEC, **args})["id"]
    await asyncio.wait_for(service.tasks[key][0], 30)
    return service.get(key)


def test_loop_early_stop_and_restart(hub, service):
    register(hub, code=BEAM)
    d = asyncio.run(result(service))
    assert d["status"] == "done" and d["unit"] == "s"
    assert d["total"] == 4 and d["completed"] == 3 and d["passed"] == 1
    assert [r["accepted"] for r in d["rows"]] == [False,False,True]
    assert [r["order"] for r in d["rows"]] == [None,2,2]
    assert d["rows"][-1]["rel_error"] == pytest.approx(1/64)
    assert Series(hub).get(d["id"]) == d
    assert service.index()["series"][0]["id"] == d["id"]
    assert len(service.lab.batches.ids("workflow")) == 3


def test_loop_decreasing_step_exhausted(hub, service):
    register(hub)
    d = asyncio.run(result(service, axes={"n.x":[.5,.25,.125]}, reference=0, atol=.001))
    assert d["status"] == "failed" and d["completed"] == 3 and "上限" in d["error"]
    assert d["rows"][-1]["order"] == pytest.approx(2)
    assert all(r["rel_error"] is None for r in d["rows"])


def test_grid_all_nodes_and_bound_reference(hub, service):
    register(hub)
    register(hub, key="sink", parameters=dict(x={"type":"number","default":1},
                                              y={"type":"number","default":1}),
             code="""import json
p=json.load(open("input.json"))
json.dump({"version":"1","metrics":{"y":p["x"]+p["y"]}}, open("result.json","w"))
""")
    nodes = [dict(name="n",case_id="sink",bind={"x":"a.y"}), dict(name="a",case_id="case")]
    d = asyncio.run(result(service, nodes=nodes, axes={"a.x":[2,3], "n.y":[4,5]},
                           mode="grid", reference={"formula":"x+y"}))
    assert d["status"] == "done" and d["total"] == d["passed"] == 4
    assert [r["value"] for r in d["rows"]] == [8,9,13,14]
    assert all(r["abs_error"] == 0 for r in d["rows"])
    flows = [service.lab.batches.detail(r["workflow_id"]) for r in d["rows"]]
    assert all(f["series_id"] == d["id"] and f["status"] == "done" for f in flows)
    assert len({n["job_id"] for f in flows for n in f["nodes"]}) == 8


def test_modal_reference_uses_actual_csv(hub, service):
    # Use the same input convention as the MATLAB example, emulated by Python.
    register(hub, key="geo", artifacts=["section.csv"], code="""import json
x=json.load(open("input.json"))["x"]
open("section.csv","w").write(f"{x},400")
json.dump({"version":"1","metrics":{"y":x}},open("result.json","w"))
""")
    params = {k:dict(type="number",default=v) for k,v in
              dict(length=100,area=200,density=1000).items()}
    register(hub, key="modal", parameters=params, inputs=["section.csv"], metrics={"mass":{}},
             code="""import json
x,y=map(float,open("section.csv").read().split(","))
json.dump({"version":"1","metrics":{"mass":x*y*1e-6}},open("result.json","w"))
""")
    nodes = [dict(name="a",case_id="geo"),
             dict(name="n",case_id="modal",files={"section.csv":"a.section.csv"})]
    with pytest.raises(ValueError,match="绑定"):
        service.start(**{**SPEC,"nodes":nodes, "metric":"n.mass","axes":{"n.length":[100,200]}})
    d = asyncio.run(result(service,nodes=nodes,metric="n.mass",axes={"a.x":[500,1000]},
                           mode="grid",reference="analytic"))
    assert d["passed"] == d["total"] == 2
    assert [r["reference"] for r in d["rows"]] == pytest.approx([.2,.4])


def test_scan_failure_isolation_and_loop_failure(hub, service):
    register(hub, code=BEAM)
    d = asyncio.run(result(service, mode="grid", axes={"n.x":[1,0,2]}, reference=None))
    assert d["status"] == "failed" and d["passed"] == 2
    assert [r["status"] for r in d["rows"]] == ["done","failed","done"]
    assert d["rows"][1]["error"]
    assert all(r["accepted"] is None for r in d["rows"])
    register(hub, "broken", code="raise SystemExit(2)")
    failed = asyncio.run(result(service, nodes=[dict(name="n",case_id="broken")]))
    assert failed["status"] == "failed" and len(failed["rows"]) == 1


def test_grid_completes_after_first_pass(hub, service):
    register(hub)
    d = asyncio.run(result(service, mode="grid", axes={"n.x":[2,1,3]}, reference=4))
    assert d["status"] == "failed" and d["completed"] == 3 and d["passed"] == 1
    assert [r["accepted"] for r in d["rows"]] == [True,False,False]
    assert all(r["order"] is None for r in d["rows"])


def test_concurrent_batches_bounded_and_close(hub, service):
    register(hub)
    async def scenario():
        ids = [service.start(**SPEC)["id"] for _ in range(4)]
        with pytest.raises(ValueError):
            service.start(**SPEC)
        await service.close()
        assert all(service.get(k)["status"] == "interrupted" for k in ids)
        assert not service.lab.active()
        with pytest.raises(ValueError):
            service.start(**SPEC)
    asyncio.run(scenario())


def test_bound_axis_rejected_before_enqueue(hub, service):
    register(hub)
    nodes = [dict(name="a",case_id="case"),dict(name="n",case_id="case", bind={"x":"a.y"})]
    with pytest.raises(ValueError, match="绑定"):
        service.start(**{**SPEC,"nodes":nodes})
    assert service.index() == {"series":[]}
    assert not service.lab.active()


@pytest.mark.parametrize("bad", [
    dict(mode="anything"), dict(metric="x"), dict(metric="n.other"), dict(metric="n.y.z"),
    dict(axes={}), dict(axes={"n.x":[]}), dict(axes={"n.x":[1,2,2]}), dict(axes={"n.x":[1,3,2]}),
    dict(axes={"n.x":[1]}), dict(axes={"n.x":[0,1]}), dict(axes={"n.x":[1,True]}),
    dict(axes={"n.x":[1,"3"]}), dict(axes={"n.x":[1,1e200]}), dict(axes={"n.x":[1,2.5]}),
    dict(axes={"n.x":[1,99]}), dict(axes={"m.x":[1,2]}), dict(axes={"n.bad":[1,2]}),
    dict(axes={"n.file":[1,2]}), dict(axes={"n.x":[1,2],"n.z":[1]}),
    dict(axes={"n.x":[1,2],"n.z":list(range(17))}, mode="grid"),
    dict(axes={"n.x":list(range(33))}, mode="grid"), dict(reference=None),
    dict(reference={"formula":"1/(x-16)"}), dict(reference="analytic"),
    dict(rtol=-1), dict(atol=True), dict(nodes=[]), dict(nodes=[dict(name="n",case_id="case",
                                                                   depends_on=["n"])]),
])
def test_bad_request_is_atomic(service, hub, bad):
    register(hub,parameters={"x":dict(type="integer", default=1,max=20),
                             "z":dict(type="number",default=0),
                             "file":dict(type="choice",choices=["a"],default="a")})
    with pytest.raises(ValueError):
        service.start(**{**SPEC, **bad})
    assert not service.lab.active() and not service.index()["series"]


def test_frozen_submission(service, hub):
    register(hub)
    nodes = [dict(name="n",case_id="case",params={"x":7})]
    axes = {"n.x":[2,3]}
    ref = {"formula":"x**2"}

    async def scenario():
        response = service.start("scope",nodes,"n.y","grid",axes,ref)
        nodes[0]["case_id"] = "other"
        axes["n.x"].append(42)
        ref["formula"] = "0"
        response["axes"]["n.x"].clear()
        await asyncio.wait_for(service.tasks[response["id"]][0], 20)
        run = service.get(response["id"])
        assert run["passed"] == run["total"] == 2
        assert [r["value"] for r in run["rows"]] == [4,9]
    asyncio.run(scenario())


def test_changed_digest_aborts_before_enqueue(service, hub, monkeypatch):
    register(hub)
    prepare = service.lab.batches.prepare

    async def scenario():
        response = service.start(**SPEC)
        def altered(*args):
            jobs = prepare(*args)
            jobs[0]["digest"] = "different"
            return jobs
        monkeypatch.setattr(service.lab.batches, "prepare", altered)
        await service.tasks[response["id"]][0]
        run = service.get(response["id"])
        assert run["status"] == "failed" and "摘要" in run["error"]
        assert not run["rows"] and not service.lab.active()
    asyncio.run(scenario())


@pytest.mark.parametrize("op", ["cancel","close","child","immediate"])
def test_stop(service, hub, op):
    register(hub,code="import time; time.sleep(60)")

    async def scenario():
        key = service.start(**SPEC)["id"]
        task = service.tasks[key][0]
        if op != "immediate":
            await asyncio.sleep(.05)
            row = service.get(key)["rows"][0]
            assert row["status"] == "running"
        if op == "close":
            await service.close()
        elif op == "child":
            service.lab.batches.cancel(row["workflow_id"])
        else:
            service.cancel(key)
        await idle(service.lab)
        await asyncio.wait_for(asyncio.gather(task,return_exceptions=True),10)
        run = service.get(key)
        assert run["status"] == ("interrupted" if op=="close" else "cancelled")
        assert len(run["rows"]) == (0 if op=="immediate" else 1)
        assert not service.lab.active()
        with pytest.raises(ValueError):
            service.cancel(key)
    asyncio.run(scenario())


def test_restart_does_not_resume(service, hub):
    register(hub)
    async def scenario():
        key = service.start(**SPEC)["id"]
        task = service.tasks[key][0]
        task.cancel()  # force an abrupt service exit before dispatch
        await asyncio.gather(task,return_exceptions=True)
        restored = Series(hub)
        assert restored.get(key)["status"] == "interrupted"
        assert not restored.tasks and not service.lab.active()
    asyncio.run(scenario())


def test_series_http(hub):
    register(hub)
    with TestClient(build_app(hub)) as c:
        url = "/api/series"
        assert c.post(url,json=SPEC).status_code == 403
        assert c.post(url,headers=HEAD,json={**SPEC,"metric":"bad"}).status_code == 400
        assert c.get(url+"/missing").status_code == 400
        run = c.post(url,headers=HEAD,json={**SPEC,"reference":4}).json()
        path = url+"/"+run["id"]
        for _ in range(150):
            run = c.get(path).json()
            if run["status"] != "running":
                break
            time.sleep(.05)
        assert run["status"] == "done" and run["completed"] == 1
        assert c.get(url).json()["series"][0]["id"] == run["id"]
        assert c.post(path+"/cancel",json={}).status_code == 403
        assert c.post(path+"/cancel",headers=HEAD,json={}).status_code == 400
