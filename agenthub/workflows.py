"""Persistent engineering batches and data-only dependencies."""
from __future__ import annotations

import hashlib
import json
import re
import time
import uuid
from graphlib import TopologicalSorter

from . import casebook, contracts
from .engineering import ACTIVE, validate


def stage_inputs(folder, job):
    for target, ref in job.get("transfers", {}).items():
        source = contracts.data_file(folder.parent / ref["job"], ref["name"], 64 * 1024**2)
        dest = folder / target  # Validated against this case's immutable, conflict-free input list.
        dest.parent.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256()
        with source.open("rb") as src, dest.open("xb") as dst:
            remaining = ref["size"]
            while chunk := src.read(1024**2):
                remaining -= len(chunk)
                if remaining < 0:
                    raise ValueError("上游文件大小变化")
                digest.update(chunk)
                dst.write(chunk)
        if remaining or digest.hexdigest() != ref["sha256"]:
            raise ValueError("上游产物已变化，停止计算")


class Batches:
    def __init__(self, lab):
        self.lab = lab
        self.db = lab.db
        self.db._x("CREATE TABLE IF NOT EXISTS lab_batches(id TEXT PRIMARY KEY, kind TEXT, body TEXT)")

    def commit(self, kind, jobs, **info):
        if self.lab.closing or len(self.lab.active()) + len(jobs) > 128:
            raise ValueError("工程队列不可用或已满")
        key = kind + "-" + uuid.uuid4().hex
        header = dict(id=key, project=jobs[0]["project"], created_at=time.time(),
                      jobs=[j["id"] for j in jobs], **info)
        with self.db._lock, self.db._db as conn:
            conn.execute("INSERT INTO lab_batches VALUES(?,?,?)", (key, kind, json.dumps(header, allow_nan=False)))
            for job in jobs:
                job[kind + "_id"] = key
                conn.execute("INSERT INTO lab_jobs VALUES (?,?,?)",
                             (job["id"], "queued", json.dumps(job, allow_nan=False)))
        self.lab.dispatch()
        return key

    def get(self, kind, key):
        row = self.db._one("SELECT body FROM lab_batches WHERE kind=? AND id=?", (kind, key))
        if not row:
            raise ValueError("没有找到该批次")
        return json.loads(row["body"])

    def ids(self, kind):
        return [r["id"] for r in self.db._all(
            "SELECT id FROM lab_batches WHERE kind=? ORDER BY rowid DESC LIMIT 30", (kind,))]

    def start(self, project, nodes):
        return self.detail(self.commit("workflow", self.prepare(project, nodes)))

    def prepare(self, project, nodes):
        """Validate a whole graph without enqueueing jobs or running any solver."""
        if not isinstance(nodes, list) or not 1 <= len(nodes) <= 16:
            raise ValueError("工作流需要 1–16 个节点")
        jobs, graph, cases = {}, {}, {}
        keys = {"name", "case_id", "params", "depends_on", "bind", "files", "threads", "timeout_sec", "priority"}
        for n in nodes:
            if not isinstance(n, dict) or set(n) - keys or not {"name", "case_id"} <= n.keys():
                raise ValueError("节点字段不完整或含未知字段")
            name = n["name"]
            if not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_-]{0,47}", name) or name in jobs:
                raise ValueError("节点名无效或重复")
            case = cases[name] = casebook.get(self.lab.home, n["case_id"])
            spec = validate(self.lab.home, project, case_id=n["case_id"], params=n.get("params"),
                            **{k:n[k] for k in ("threads", "timeout_sec", "priority") if k in n})
            if case["digest"] != spec["digest"]:
                raise ValueError("工程已改变")
            job = jobs[name] = self.lab.make(spec)
            deps = n.get("depends_on", [])
            if not isinstance(deps, list) or not all(isinstance(d, str) for d in deps):
                raise ValueError("依赖应为名称列表")
            graph[name] = set(deps)
            bind, files = n.get("bind", {}), n.get("files", {})
            if not isinstance(bind, dict) or not isinstance(files, dict) or bind.keys() & (n.get("params") or {}).keys():
                raise ValueError("输入绑定无效或重复")
            job.update(node=name, bind=bind, files=files)
        for name, j in jobs.items():
            for kind in ("bind", "files"):
                for dest, ref in j[kind].items():
                    if not isinstance(ref, str) or "." not in ref:
                        raise ValueError("引用格式应为 节点.字段")
                    src, key = ref.split(".", 1)
                    if src not in jobs:
                        raise ValueError("来源节点不存在")
                    graph[name].add(src)
                    if kind == "files":
                        if key not in jobs[src]["outputs"] or dest not in cases[name]["inputs"]:
                            raise ValueError("请使用登记的文件端口")
                    else:
                        p = cases[name]["parameters"].get(dest, {})
                        m = jobs[src]["metric_specs"].get(key)
                        if m is None or p.get("type") not in ("number","integer"):
                            raise ValueError("标量端口不匹配")
                        if m.get("unit") and p.get("unit") and m["unit"] != p["unit"]:
                            raise ValueError("标量单位不匹配")
            if graph[name] - jobs.keys():
                raise ValueError("依赖节点不存在")
            j["upstream"] = {d:jobs[d]["id"] for d in sorted(graph[name])}
        order = list(TopologicalSorter(graph).static_order())
        return [jobs[name] for name in order]

    def eligible(self, active):
        """Resolve dependency failures before scheduling, even if a store reorders rows."""
        queue = {j["id"]:j for j in active if j["status"] == "queued"}
        graph = {key:set(j.get("upstream", {}).values()) & queue.keys() for key,j in queue.items()}
        ready = {key for key in TopologicalSorter(graph).static_order() if self.ready(queue[key])}
        return [j for key,j in queue.items() if key in ready]

    def ready(self, job):
        """Failed upstream jobs never consume downstream resources."""
        if not job.get("upstream"):
            return True
        deps = {k:self.lab.get(jid) for k,jid in job["upstream"].items()}
        try:
            if any(j["status"] not in (*ACTIVE,"done") for j in deps.values()):
                raise ValueError("上游作业未成功")
            if not all(j["status"] == "done" for j in deps.values()):
                return False
            case = casebook.get(self.lab.home, job["case_id"])
            if case["digest"] != job["digest"]:
                raise ValueError("工程已改变")
            params = job["params"].copy()
            for k, ref in job["bind"].items():
                name, metric = ref.split(".", 1)
                params[k] = deps[name]["metrics"][metric]
            job["params"] = contracts.parameters(case, params)
            job["transfers"] = {}
            for dest, ref in job["files"].items():
                name, path = ref.split(".", 1)
                src = deps[name]
                artifact = next(a for a in src["artifacts"] if a["name"] == path)
                job["transfers"][dest] = dict(artifact, job=src["id"])
            return True
        except (ValueError, KeyError, OSError, StopIteration) as exc:
            job.update(status="blocked", ended_at=time.time(), error=str(exc) or "上游缺少数据")
            self.lab.save(job)
            return False

    def detail(self, key):
        result = self.get("workflow", key)
        jobs = [self.lab.get(jid) for jid in result.pop("jobs")]
        state = {j["id"]:j["status"] for j in jobs}
        values = set(state.values())
        result["status"] = ("running" if values.intersection(ACTIVE) else "interrupted" if "interrupted" in values
                            else "cancelled" if "cancelled" in values else "done" if values == {"done"} else "failed")
        result["nodes"] = [dict(name=j["node"], case_id=j["case_id"], job_id=j["id"],
            status="waiting" if j["status"] == "queued" and any(state[d] != "done" for d in j["upstream"].values())
            else j["status"], depends_on=list(j["upstream"]), error=j["error"], metrics=j.get("metrics", {}),
            params=j["params"], bind=j["bind"], files=j["files"]) for j in jobs]
        return result

    def cancel(self, key):
        for jid in self.get("workflow", key)["jobs"]:
            if self.lab.get(jid)["status"] in ACTIVE:
                self.lab.cancel(jid, dispatch=False)
        self.lab.dispatch()
        return self.detail(key)
