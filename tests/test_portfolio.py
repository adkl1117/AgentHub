import asyncio
import json

import pytest
from starlette.testclient import TestClient

from agenthub.server import build_app
from test_engineering import idle, HEAD


def test_budget_held_before_admission(hub):
    lab, p = hub.engineering, hub.portfolio
    async def scenario():
        p.configure("one", 4, 2, 10)
        a = lab.submit(project="one", engine="python", timeout_sec=10)
        b = lab.submit(project="one", engine="python", timeout_sec=10)
        c = lab.submit(project="two", engine="python")
        assert b["status"] == "queued" and a["status"] == c["status"] == "running"
        row = next(r for r in p.snapshot()["projects"] if r["project"]=="one")
        assert row["reserved"] == 10 and row["blocked"] == 1
        await idle(lab)
        assert lab.get(b["id"])["status"] == "queued"
        p.configure("one", 4, 2, 100)
        await idle(lab)
        assert lab.get(b["id"])["status"] == "done"
        row = next(r for r in p.snapshot()["projects"] if r["project"]=="one")
        assert row["used"] > 0 and not row["reserved"] and row["done"] == 2
    asyncio.run(scenario())


def test_priorities_and_project_caps(hub):
    lab, p = hub.engineering, hub.portfolio
    async def scenario():
        p.configure("first", 9, 1, 0)
        lab.submit(project="start", engine="python", threads=4)
        later = lab.submit(project="later", engine="python", threads=4, priority=9)
        early = [lab.submit(project="first", engine="python", priority=1) for _ in range(2)]
        await idle(lab)
        a,b,c = (lab.get(x["id"]) for x in (*early,later))
        assert a["ended_at"] <= b["started_at"] <= b["ended_at"] <= c["started_at"]
        assert len(p.snapshot()["deliveries"]) == 4
    asyncio.run(scenario())


def test_artifacts_and_report_errors(hub, monkeypatch):
    p,lab = hub.portfolio, hub.engineering
    async def scenario():
        sid = lab.studies.start(project="p", engine="python", axes={"force":[100]})["id"]
        await idle(lab)
        p.interval = .05
        p.start()
        for _ in range(100):
            if p.path.exists():
                break
            await asyncio.sleep(.02)
        await p.close()
        contents = json.loads(p.path.read_text(encoding="utf-8"))
        assert {d["kind"] for d in contents["deliveries"]} == {"study", "job"}
        assert sid in {d["id"] for d in contents["deliveries"]}
        def fail(*args):
            raise OSError("no space")
        monkeypatch.setattr(p, "_write", fail)
        assert (await p.report())["error"] and p.snapshot()["report"]["error"]
        assert json.loads(p.path.read_text(encoding="utf-8")) == contents
    asyncio.run(scenario())


def test_portfolio_http(hub):
    with TestClient(build_app(hub)) as c:
        url = "/api/portfolio"
        policy = dict(project="中文", priority=8, threads=2, budget=90)
        for endpoint in ("/policy","/report"):
            assert c.post(url+endpoint,json={}).status_code==403
        for bad in (dict(priority=False),dict(threads=0),dict(budget=-1),dict(project=" ")):
            assert c.post(url+"/policy",headers=HEAD,json={**policy,**bad}).status_code==400
        assert c.post(url+"/policy",headers=HEAD,json=policy).json()["ok"]
        assert c.get(url).json()["projects"][0]["budget"]==90
        assert c.post(url+"/report",headers=HEAD,json={}).json()["ok"]
