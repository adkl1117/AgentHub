"""Cross-version workflow editor, outer-loop recovery and result indexing."""
import asyncio
import shutil
import subprocess
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from agenthub import results
from agenthub.server import build_app
from test_case_jobs import register
from test_engineering import idle
from test_series import BEAM, SPEC, result


def test_graph_editing():
    if not shutil.which("node"):
        pytest.skip("Node is required")
    root = Path(__file__).resolve().parents[1]
    js = """
const assert=require("node:assert/strict"),g=require("./agenthub/web/graph.js");
const spec={available:true,parameters:{x:{type:"integer",min:1,unit:"m"}},metrics:{y:{unit:"m"},temp:{unit:"K"}},inputs:["i.csv"],artifacts:["data.csv"]};
const catalog={beam:spec};
const graph=[{name:"a",case_id:"beam"},{name:"b",case_id:"beam",params:{x:1}}];
const bind=(from,to,a,b,type="bind")=>g.connect(graph,{side:"in",name:to,key:b,type},{side:"out",name:from,key:a,type});
assert.deepEqual(g.check(graph,catalog),[["a","b"]]);
bind("a","b","y","x");
bind("a","b","data.csv","i.csv","files");
assert.deepEqual(graph[1].params,{});
assert.deepEqual(g.check(graph,catalog),[["a"],["b"]]);
g.rename(graph,"a","constructor");
assert.equal(graph[1].files["i.csv"],"constructor.data.csv");
assert.equal(graph[1].bind.x,"constructor.y");
bind("b","constructor","y","x");
assert.throws(()=>g.check(graph,catalog));
g.unlink(graph,g.edges(graph)[0]);
g.check(graph,catalog);
bind("constructor","b","temp","x");
assert.throws(()=>g.check(graph,catalog));
g.remove(graph,"constructor");assert.equal(g.edges(graph).length,0);
for (const x of [0,2.1,9007199254740992,"1",null]) {
  graph[0].params={x};assert.throws(()=>g.check(graph,catalog));
}
assert.throws(()=>g.check([{name:"a",case_id:"constructor"}],catalog));
"""
    subprocess.run(["node", "-e", js], cwd=root, check=True, timeout=15)


def test_preview_is_not_a_job(hub):
    register(hub)
    lab = hub.engineering
    jobs = lab.batches.prepare("preview", SPEC["nodes"])
    assert len(jobs) == 1 and not lab.active() and not lab.batches.ids("workflow")


def test_abort_failure_is_visible(hub, monkeypatch):
    register(hub, code=BEAM)
    service = hub.series

    async def scenario():
        def fail(key):
            raise OSError("unavailable")
        monkeypatch.setattr(hub.engineering.batches, "cancel", fail)
        key = service.start(**SPEC)["id"]
        await asyncio.sleep(0)
        data = service.cancel(key)
        assert data["status"] == "interrupted" and "unavailable" in data["error"]
        await idle(hub.engineering)
        assert not service.tasks
    asyncio.run(scenario())


def test_result_archive(hub):
    register(hub, code=BEAM)
    lab = hub.engineering
    batch = asyncio.run(result(hub.series))
    archive = results.detail(lab, hub.series, batch["id"])
    assert archive["axis"] == "n.x" and archive["rows"][2]["order"] == 2
    assert archive["rows"][1]["unit"] == "s" and archive["rows"][1]["digest"]
    assert results.index(lab, "mesh", "loop")["items"][0]["id"] == batch["id"]
    assert len(results.index(lab, kind="workflow")["items"]) == 3
    assert not results.index(lab, kind="job")["items"]
    with TestClient(build_app(hub)) as client:
        for query in ("page=-1","page=nan","id=bad","kind=bogus","id=job-"+"a"*32):
            assert client.get("/api/results?"+query).status_code == 400
        for route in ("/workflows","/importer","/results","/workflows/json","/static/studio/studio.js"):
            assert client.get(route).status_code == 200
        assert client.get("/static/studio/no.js").status_code == 404
        for row in archive["rows"]:
            response = client.get("/api/results?id="+row["workflow_id"]).json()
            assert response["rows"][0]["value"] == row["value"]


def test_results_previous_formats(hub):
    register(hub)
    lab = hub.engineering
    async def scenario():
        s = lab.studies.start(project="p", engine="python", axes={"area":[50,100]})
        e = lab.experiments.start(project="p",case_id="case",axes={"x":[1,2]},metric="y",reference=1)
        j = lab.submit(project="p",case_id="case")
        await idle(lab)
        return s["id"], e["id"], j["id"]
    old,exp,job = asyncio.run(scenario())
    assert len(results.index(lab)["items"]) == 3
    get = lambda key: results.detail(lab, hub.series, key)
    assert get(old)["rows"][0]["unit"] == "mm"
    assert get(exp)["rows"][1]["accepted"] is False
    assert get(job)["rows"][0]["value"] == 4
    assert "folder" not in get(job)
    assert not results.index(lab, query="%")["items"]


def test_secondary_measurements_and_missing_value(hub):
    lab = hub.engineering
    register(hub, metrics={"tip":{"unit":"mm"},"stress":{"unit":"MPa"}},code="""
import json
x=json.load(open("input.json"))["x"]
json.dump({"version":"1","metrics":{"tip":x,"stress":10*x}},open("result.json","w"))
""")
    async def scenario():
        d = lab.experiments.start(project="two",case_id="case",axes={"x":[1,2]},metric="tip",reference=1)
        await idle(lab)
        return results.detail(lab, hub.series, d["id"])
    archive = asyncio.run(scenario())
    assert [s["metrics"] for s in archive["sources"]] == [{"tip":1,"stress":10},{"tip":2,"stress":20}]
    job = lab.get(archive["rows"][1]["job_id"])
    job["value"] = 2
    del job["metrics"]["stress"]
    lab.save(job)
    rows = {r["metric"]:r for r in results.detail(lab, hub.series, job["id"])["rows"]}
    assert rows["tip"]["abs_error"] == 1
    assert all(rows["stress"][k] is None for k in ("value","reference","abs_error","rel_error","accepted"))


def test_results_job_identity_and_missing_latest_metric():
    row = dict(node="beam", metric="tip", case_no=1, params={}, value=99)
    job = dict(id="new", case_id="case", node="beam", digest="hash", engine="python",
               attempt=2, params={}, version="1", status="done", error="",
               metrics={"tip":20}, metric_specs={"tip":{"unit":"mm"},"stress":{"unit":"MPa"}})
    sources = []
    results._include_job(row, job, sources)
    assert row["value"] == 20 and row["job_id"] == "new"
    assert "stress" not in sources[0]["metrics"] and sources[0]["units"]["stress"] == "MPa"
    with pytest.raises(ValueError):
        results._include_job(row, dict(job,id="old",attempt=1,metrics={"tip":10}), sources)
    assert row["value"] == 20 and row["job_id"] == "new"
