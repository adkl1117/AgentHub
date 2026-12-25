"""Project resource accounting and local delivery reports."""
from __future__ import annotations

import asyncio
import json
import os
import time

from .engineering import integer, project_name
from .scheduling import usage


def defaults(project):
    return dict(project=project, priority=5, threads=4, budget=0, used=0., reserved=0.,
                queued=0, running=0, blocked=0, done=0, failed=0, allocated=0)


def blocked(p, j):
    if p["allocated"] + j["threads"] > p["threads"]:
        return "threads"
    if p["budget"] and p["used"] + p["reserved"] + j["threads"] * j["timeout_sec"] > p["budget"]:
        return "budget"
    return ""


def reserve(p, j):
    p["allocated"] += j["threads"]
    p["reserved"] += j["threads"] * j["timeout_sec"]
    p["running"] += 1


class Portfolio:
    def __init__(self, hub, lab):
        self.hub = hub
        self.db = hub.store
        self.lab = lab
        self.db._x("CREATE TABLE IF NOT EXISTS lab_policy(project TEXT PRIMARY KEY, body TEXT)")
        self.path = self.lab.home / "data/reports/latest.json"
        self.interval = 300
        self.error = ""
        self.task = None
        self.stop = asyncio.Event()
        self.lock = asyncio.Lock()

    def configure(self, project, priority, threads, budget):
        project = project_name(project)
        policy = dict(priority=integer(priority, 1, 9, "priority"), threads=integer(threads, 1, 4, "threads"),
                      budget=integer(budget, 0, 10**9, "budget"))
        self.db._x("INSERT OR REPLACE INTO lab_policy VALUES(?,?)", (project, json.dumps(policy)))
        self.lab.dispatch()
        return {"ok": True}

    def accounts(self, active):
        projects = {}
        for row in self.db._all("SELECT * FROM lab_policy"):
            name = row["project"]
            projects[name] = {**defaults(name), **json.loads(row["body"])}
        for row in self.db._all("""
            SELECT json_extract(body,'$.project') AS name,
                SUM(COALESCE(json_extract(body,'$.charge'),
                    MAX(0,json_extract(body,'$.ended_at')-json_extract(body,'$.started_at'))
                    *json_extract(body,'$.threads'),0)) AS used,
                SUM(status='done' AND COALESCE(json_extract(body,'$.accepted'),1)) AS done,
                SUM(status!='cancelled') AS attempted
            FROM lab_jobs WHERE status NOT IN ('running','queued','cancelling') GROUP BY name"""):
            p = projects.setdefault(row["name"], defaults(row["name"]))
            p.update(used=row["used"], done=row["done"], failed=row["attempted"] - row["done"])
        for j in active:
            p = projects.setdefault(j["project"], defaults(j["project"]))
            if j["status"] != "queued":
                reserve(p, j)
        for j in active:
            if j["status"] == "queued":
                p = projects[j["project"]]
                p["queued"] += 1
                p["blocked"] += bool(blocked(p, j))
        return projects

    def snapshot(self):
        projects = self.accounts(self.lab.active())
        collab, deliveries = [], []
        for row in self.db._all("""SELECT p.project_id,title,status,body FROM collab_projects p
                LEFT JOIN collab_plans ON p.project_id=collab_plans.project_id ORDER BY updated_at DESC"""):
            plan = json.loads(row.pop("body") or "{}")
            used, missing = usage(self.hub.collab._roles(row["project_id"]))
            collab.append(dict(row, priority=plan.get("priority", 5), token_budget=plan.get("token_budget", 0),
                               tokens_used=used, missing_tokens=missing))
        for row in self.db._all("""SELECT j.project_id,p.title,j.role,j.call_id,j.kind,j.summary,j.at
                FROM project_journal j JOIN collab_projects p ON j.project_id=p.project_id
                WHERE j.kind IN ('delivery','review','handoff') ORDER BY j.at DESC LIMIT 200"""):
            deliveries.append(dict(kind="role", project=row["title"], project_id=row["project_id"],
                                   id=row["call_id"] or row["project_id"], at=row["at"],
                                   status=row["kind"], summary=row["summary"]))
        for row in self.db._all("""SELECT body FROM lab_jobs WHERE status NOT IN
                ('queued','running','cancelling') ORDER BY json_extract(body,'$.ended_at') DESC LIMIT 200"""):
            j = json.loads(row["body"])
            status = "rejected" if j.get("accepted") is False else j["status"]
            result = j["error"] or (f'{j["value"]:.9g} mm' if j["value"] is not None else status)
            if j.get("metrics"):
                result = j["case_id"] + " · " + ", ".join(
                    f"{k}={v:.8g} {j['metric_specs'][k].get('unit','')}" for k, v in j["metrics"].items())[:500]
            deliveries.append(dict(kind="job", project=j["project"], id=j["id"], status=status,
                                   summary=f'{j["engine"]} · {result}', at=j["ended_at"]))
        for row in self.db._all("""SELECT c.study, MAX(json_extract(j.body,'$.ended_at')) AS at
                FROM cases c JOIN lab_jobs j ON c.job=j.id WHERE study IS NOT NULL GROUP BY study
                ORDER BY at DESC LIMIT 200"""):
            s = self.lab.studies.detail(row["study"], True)
            if s["status"] != "running":
                deliveries.append(dict(kind="study", project=s["project"], id=s["id"], status=s["status"],
                                       summary=f'{s["engine"]} · {s["accepted"]}/{s["total"]}', at=row["at"]))
        deliveries.sort(key=lambda d: d["at"], reverse=True)
        return dict(generated_at=time.time(), limits=dict(self.lab.limits, agents=self.hub.s.max_concurrent),
                    projects=sorted(projects.values(), key=lambda p: (-p["priority"], p["project"])),
                    collab=collab, deliveries=deliveries[:200],
                    report=dict(path=str(self.path), interval_sec=self.interval, error=self.error))

    def _write(self, report):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False)
        day = time.strftime("%Y-%m-%d", time.localtime(report["generated_at"]))
        for target in (self.path.with_name(day + ".json"), self.path):
            tmp = target.with_suffix(".tmp")
            tmp.write_text(data, encoding="utf-8")
            os.replace(tmp, target)

    async def report(self):
        async with self.lock:
            try:
                self.error = ""
                await asyncio.to_thread(self._write, self.snapshot())
            except Exception as exc:
                self.error = str(exc)[:512]
                return {"error": self.error}
            return {"ok": True}

    async def periodic(self):
        while not self.stop.is_set():
            await self.report()
            try:
                await asyncio.wait_for(self.stop.wait(), self.interval)
            except asyncio.TimeoutError:
                pass

    def start(self):
        self.task = asyncio.create_task(self.periodic())

    async def close(self):
        if self.task:
            self.stop.set()
            await asyncio.gather(self.task, return_exceptions=True)
            await self.report()
