import asyncio
import json
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from agenthub.server import build_app
from agenthub.engineering import Engineering
from test_engineering import custom, idle, HEAD

BASE = dict(project="试验", engine="python")


def test_grid(hub):
    async def simulate():
        lab = hub.engineering
        initial = lab.studies.start(**BASE, axes={"area": [50, 100], "force": [500, 1000]})
        assert initial["total"] == 4 and initial["status"] == "running"
        await idle(lab)
        data = Engineering(hub).studies.detail(initial["id"])
        assert data["accepted"] == 4 and data["status"] == "done"
        assert [j["reference"] for j in data["jobs"]] == [.05,.1,.025,.05]
        for j in data["jobs"]:
            folder = Path(j["folder"])
            assert j["rel_error"] <= 1e-8 and j["accepted"] and not j["can_retry"]
            assert (folder / "solver.log").is_file()
            assert json.loads((folder / "input.json").read_text()) == j["params"]
            assert json.loads((folder / "assessment.json").read_text(encoding="utf-8"))["accepted"]
    asyncio.run(simulate())


@pytest.mark.parametrize("opts", [
    {"axes":{"area":[0]}}, {"axes":{"area":[1,-1]}}, {"axes":{}}, {"axes":{"young":[]}},
    {"axes":{"force":[1]*17,"length":[1,2]}}, {"axes":{"other":[1]}},
    {"rtol":-1}, {"rtol":float("nan")}, {"retries":True}, {"retries":3}])
def test_atomic(hub, opts):
    with pytest.raises(ValueError):
        hub.engineering.studies.start(**{**BASE,"axes":{"area":[10]},**opts})
    assert not hub.engineering.studies.index()["studies"]
    assert not hub.engineering.state()["jobs"]


def test_recovery_and_retry(hub):
    lab = hub.engineering
    custom(hub, """import json
from pathlib import Path
attempt = json.loads(Path("manifest.json").read_text(encoding="utf8"))["attempt"]
if attempt == 1: raise RuntimeError("failed")
Path("result.json").write_text(json.dumps({"value": 2 if attempt == 2 else .05,"version":"test"}))
""")
    async def simulate():
        sid = lab.studies.start(project="p", engine="test", axes={"area":[100]})["id"]
        await idle(lab)
        study = lab.studies.detail(sid)
        first, second = study["jobs"]
        assert study["status"] == "failed" and study["accepted"] == 0
        assert first["status"] == "failed" and not first["can_retry"]
        assert second["status"] == "done" and second["accepted"] is False
        assert second["automatic"] and second["can_retry"] and second["rel_error"] == 39
        with pytest.raises(ValueError):
            lab.studies.retry(first["id"])
        third = lab.studies.retry(second["id"])
        with pytest.raises(ValueError):
            lab.studies.retry(second["id"])
        await idle(lab)
        assert lab.studies.index()["studies"][0]["accepted"] == 1
        assert lab.get(third["id"])["previous_id"] == second["id"]
        assert len(lab.studies.detail(sid)["jobs"]) == 3
    asyncio.run(simulate())


def test_retry_limit_cancel(hub):
    lab = hub.engineering
    custom(hub, "raise SystemExit(1)")
    async def simulate():
        sid = lab.studies.start(project="p", engine="test", axes={"force":[100,200]},
                                retries=2, threads=4)["id"]
        lab.cancel(lab.studies.detail(sid)["jobs"][1]["id"])
        await idle(lab)
        result = lab.studies.detail(sid)
        assert result["status"] == "failed" and len(result["jobs"]) == 4
        assert not any(j["can_retry"] for j in result["jobs"])
    asyncio.run(simulate())


def test_http(hub):
    with TestClient(build_app(hub)) as c:
        url = "/api/studies"
        assert c.post(url, json={}).status_code == 403
        assert c.post(url, headers=HEAD, json=dict(BASE, axes={"area":[-1]})).status_code == 400
        sid = c.post(url, headers=HEAD, json=dict(BASE, axes={"area":[1]})).json()["id"]
        assert c.get(url).json()["studies"][0]["id"] == sid
        assert c.get(url + "/" + sid).json()["total"] == 1
        assert c.post("/api/engineering/missing/retry", headers=HEAD, json={}).status_code == 400
