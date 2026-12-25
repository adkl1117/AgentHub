import asyncio
import json
import sys
import time
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from agenthub.engineering import Engineering, LOG_LIMIT, validate
from agenthub.server import build_app

HEAD = {"X-AgentHub": "1"}


async def idle(lab):
    async def wait():
        while lab.live:
            await asyncio.sleep(.02)
    await asyncio.wait_for(wait(), 15)


def custom(hub, code):
    script = hub.s.home / "custom.py"
    script.write_text(code)
    cfg = hub.s.home / "config"
    cfg.mkdir(exist_ok=True)
    (cfg / "engines.json").write_text(json.dumps(
        {"test": dict(executable=sys.executable, script=str(script))}))


def test_http_engine(hub):
    with TestClient(build_app(hub)) as c:
        url = "/api/engineering"
        body = dict(project="拉杆", engine="python")
        assert c.post(url, json=body).status_code == 403
        assert c.post(url, json=dict(body, cwd="evil"), headers=HEAD).status_code == 400
        job = c.post(url, json=body, headers=HEAD).json()
        assert job["status"] == "running"
        for _ in range(150):
            j = c.get(url + "/" + job["id"]).json()
            if j["ended_at"]:
                break
            time.sleep(.04)
        assert j["value"] == pytest.approx(.05) and j["version"]
        assert j["status"] == "done" and "log" in j
        assert (Path(j["folder"]) / "manifest.json").is_file()
        assert c.post(url + "/" + j["id"] + "/cancel", headers=HEAD).status_code == 400
        assert c.get(url).json()["jobs"][0]["id"] == j["id"]


@pytest.mark.parametrize("opts", [dict(project=" "), dict(engine="../"), dict(threads=True),
    dict(timeout_sec=0), dict(params={"length":float("inf")}), dict(params={"area":-1}),
    dict(params={"force":"bad"}), dict(priority=10), dict(params={"unknown":1})])
def test_bad_options(hub, opts):
    with pytest.raises(ValueError):
        validate(hub.s.home, **{**dict(project="ok", engine="python"), **opts})


def test_queue(hub):
    lab = hub.engineering
    custom(hub, "import time; time.sleep(60)")
    async def scenario():
        a = lab.submit(project="a", engine="test", threads=4)
        b = lab.submit(project="b", engine="python")
        c = lab.submit(project="c", engine="test", priority=9, threads=4, timeout_sec=1)
        d = lab.submit(project="d", engine="python")
        assert b["status"] == c["status"] == "queued"
        assert lab.cancel(d["id"])["status"] == "cancelled"
        await asyncio.sleep(.25)
        assert lab.cancel(a["id"])["status"] == "cancelling"
        await idle(lab)
        assert lab.get(a["id"])["status"] == "cancelled"
        assert lab.get(c["id"])["status"] == "timeout"
        assert lab.get(b["id"])["started_at"] >= lab.get(c["id"])["ended_at"]
        assert lab.get(b["id"])["status"] == "done"
    asyncio.run(scenario())


def test_bad_result_limited_output(hub):
    lab = hub.engineering
    custom(hub, """import os
print(os.getenv('OMP_NUM_THREADS'))
print('x'*400000)
open('result.json','w').write('{"value":NaN,"version":"test"}')
""")
    async def scenario():
        a = lab.submit(project="a", engine="test", threads=3)
        await idle(lab)
        j = lab.view(lab.get(a["id"]), True)
        assert j["status"] == "failed"
        assert j["log"].startswith("3") and "truncated" in j["log"]
        assert len(j["log"]) <= LOG_LIMIT + 32
    asyncio.run(scenario())


def test_restart(hub):
    lab = hub.engineering
    job = lab.make(validate(lab.home, "p", "python"))
    lab.save(job)
    new = Engineering(hub)
    assert new.get(job["id"])["status"] == "interrupted"
    assert new.get(job["id"])["charge"] == 0
    assert not new.active()


def test_restart_preserves_budget_without_charging_downtime(hub):
    lab = hub.engineering
    job = lab.make(validate(lab.home, "p", "python", threads=2, timeout_sec=15))
    lab.save(dict(job, started_at=1., status="running"))
    new = Engineering(hub)
    assert new.get(job["id"])["estimated_charge"]
    assert new.portfolio.snapshot()["projects"][0]["used"] == 30

def test_termination_error_retains_slots(hub, monkeypatch):
    from agenthub import engineering
    lab = hub.engineering
    original = engineering.terminate
    attempts = []
    def unreliable(proc):
        if not attempts:
            attempts.append(proc.pid)
            raise PermissionError("test denial")
        return original(proc)
    monkeypatch.setattr(engineering, "terminate", unreliable)
    custom(hub, "import time; time.sleep(20)")
    async def scenario():
        a = lab.submit(project="a", engine="test", threads=4)
        b = lab.submit(project="b", engine="python")
        await asyncio.sleep(.2)
        lab.cancel(a["id"])
        for _ in range(50):
            if lab.get(a["id"])["error"]:
                break
            await asyncio.sleep(.02)
        assert "test denial" in lab.get(a["id"])["error"]
        assert lab.get(b["id"])["status"] == "queued"
        await idle(lab)
        assert lab.get(a["id"])["status"] == "failed"
        assert lab.get(b["id"])["status"] == "done"
    asyncio.run(scenario())
