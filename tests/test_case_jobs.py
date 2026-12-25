import asyncio
import json
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from agenthub import casebook, contracts
from agenthub.server import build_app
from test_engineering import HEAD, idle


def register(hub, key="case", code=None, **extra):
    src = hub.s.home / ("src-" + key)
    src.mkdir()
    manifest = dict(id=key, label=key, entry="run.py", engine="python",
                    parameters={"x": {"type":"number", "default":2}}, metrics={"y":{"unit":"s"}})
    manifest.update(extra)
    (src / "case.json").write_text(json.dumps(manifest))
    (src / "run.py").write_text(code or """import json,platform
x=json.load(open("input.json"))["x"]
json.dump(dict(version=platform.python_version(),metrics=dict(y=x*x),curves={"test":[[1,x]]},
               matrices={"M":[[1,2],[3,4]]}),open("result.json","w"))
""")
    return casebook.register(hub.s.home, src)


def test_registered_submission(hub):
    m = register(hub)
    lab = hub.engineering
    async def scenario():
        j = lab.submit(case_id=m["id"], project="p", params={"x":-3})
        await idle(lab)
        result = lab.get(j["id"])
        assert result["digest"] == m["digest"]
        assert result["status"] == "done" and result["metrics"] == {"y":9}
        assert result["matrices"]["M"][1][1] == 4
        assert "curves" not in lab.state()["jobs"][0]
        assert "9 s" in hub.portfolio.snapshot()["deliveries"][0]["summary"]
    asyncio.run(scenario())


def test_job_compatibility_and_inputs(hub):
    register(hub)
    with TestClient(build_app(hub)) as c:
        api = "/api/engineering"
        assert c.get(api).json()["cases"]["case"]["available"]
        for bad in (dict(params={"x":False}), dict(params={"force":1}), dict(case_id="../m"),
                    dict(engine="kratos"), dict(entry="a.py"), dict(digest="123")):
            assert c.post(api, headers=HEAD, json={**dict(project="p",case_id="case"),**bad}).status_code==400


def test_modified_project_never_runs(hub):
    register(hub)
    lab = hub.engineering
    async def scenario():
        a = lab.submit(project="p", case_id="case")
        (lab.home/"config/cases/case/run.py").write_text("raise Exception('changed')")
        await idle(lab)
        result = lab.get(a["id"])
        assert result["status"]=="failed" and "摘要" in result["error"]
        assert not lab.state()["cases"]["case"]["available"]
    asyncio.run(scenario())


@pytest.mark.parametrize("bad", [
    {"metrics":{"unknown":1}}, {"metrics":{"y":float("inf")}}, {"metrics":{"y":False}},
    {"matrices":{"m":[[1],[1,2]]}}, {"curves":{"c":[[1]]}}, {"curves":{"c":[[1,None]]}},
    {"version":""}])
def test_bad_result(tmp_path,bad):
    (tmp_path/"result.json").write_text(json.dumps({**dict(version="test",metrics={"y":1}),**bad}))
    with pytest.raises(ValueError):
        contracts.result(tmp_path,dict(case_id="test",metric_specs={"y":{}},outputs=[]))


def test_typed_parameters():
    case = dict(parameters={"flag":{"type":"boolean","default":False},
                            "n":{"type":"integer","min":1,"max":5,"default":1},
                            "kind":{"type":"choice","choices":["one","two"],"default":"one"}},
                files={"file":["one.csv","two.csv"]},metrics={"out":{}})
    assert contracts.parameters(case,{"flag":True}) == dict(flag=True,n=1,kind="one",file="one.csv")
    for bad in (dict(flag=1),dict(n=2.5),dict(n=8),dict(file="../secret"),dict(kind="none")):
        with pytest.raises(ValueError):
            contracts.parameters(case,bad)


@pytest.mark.parametrize("value", [2**53, -(2**53), 2**53+1, 0.5, 1.0, False])
def test_integer_domain(value):
    spec = {"type":"integer", "default":1}
    m = {"parameters":{"n":spec}, "metrics":{"y":{}}}
    for bound in (2**53-1, -(2**53-1)):
        assert contracts.parameters(m, {"n":bound})["n"] == bound
    with pytest.raises(ValueError):
        contracts.parameters(m, {"n":value})
    spec["min"] = value
    with pytest.raises(ValueError):
        contracts.parameters(m, {})
