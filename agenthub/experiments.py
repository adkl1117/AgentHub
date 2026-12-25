"""Data-driven experiments. One immutable reference and tolerance per case."""
from __future__ import annotations

import itertools
import json
import math
import os

from . import casebook, contracts, references
from .engineering import ACTIVE, integer, validate


def tolerance(rtol, atol):
    if not contracts.finite(rtol) or not 0 <= rtol <= 1 or not contracts.finite(atol) or atol < 0:
        raise ValueError("相对误差限须在 0–1 之间，绝对误差限须非负")


def evaluate(job):
    if job["status"] != "done":
        return
    value = job["metrics"][job["metric"]]
    ref = job["reference"]
    if ref is None:
        return
    error = abs(value - ref)
    relative = error / abs(ref) if ref else None
    if relative is not None and not math.isfinite(relative):
        relative = None
    job.update(abs_error=error, rel_error=relative,
               accepted=error <= job["atol"] + job["rtol"] * abs(ref))


def log_ratio(x, y):
    """Keep adjacent values distinct without overflowing extreme quotients."""
    if abs(x - y) <= y * .5:
        return math.log1p((x - y) / y)
    return math.log(x) - math.log(y)


def observed(a, b, axis, direction):
    if not a["abs_error"] or not b["abs_error"]:
        return None
    x, y = a["params"][axis], b["params"][axis]
    denominator = log_ratio(y, x)
    if not denominator:
        return None
    order = log_ratio(a["abs_error"], b["abs_error"]) / denominator
    return order if direction == "refine" else -order


class Experiments:
    def __init__(self, lab):
        self.lab = lab
        self.db = lab.db
        self.root = lab.home / "data/experiments"
        self.db._x("""CREATE INDEX IF NOT EXISTS experiment_jobs ON lab_jobs(
                      json_extract(body,'$.experiment_id'))""")

    def start(self, project, case_id, axes, metric, params=None, reference=None, rtol=.01, atol=0,
              retries=0, objective="min", convergence="", direction="refine", threads=1,
              timeout_sec=120, priority=5):
        tolerance(rtol, atol)
        integer(retries, 0, 2, "retries")
        m = casebook.get(self.lab.home, case_id)
        if not isinstance(metric, str) or metric not in m["metrics"]:
            raise ValueError("请选择工程声明的指标")
        if objective not in ("min","max","error") or direction not in ("refine","shrink"):
            raise ValueError("目标或加密方向无效")
        if not isinstance(convergence, str) or (reference is None and (convergence or objective == "error")):
            raise ValueError("误差选优与收敛性分析需要参考解")
        if (not isinstance(axes, dict) or not axes or set(axes) - m["parameters"].keys()
                or not all(isinstance(v, list) and v for v in axes.values())
                or math.prod(map(len, axes.values())) > 32):
            raise ValueError("请使用已定义参数的非空数列，每批最多 32 组")
        for key, values in axes.items():
            for value in values:
                contracts.check_value(key, m["parameters"][key], value)
        if convergence:
            points = axes.get(convergence, [])
            if (len(axes) != 1 or len(points) < 2 or not all(contracts.finite(x) and x > 0 for x in points)
                    or len(set(points)) != len(points)):
                raise ValueError("收敛分析须指定单轴及至少两个不同的正值")
        params = contracts.parameters(m, {} if params is None else params)
        jobs = []
        for number, row in enumerate(itertools.product(*axes.values()), 1):
            values = {**params, **dict(zip(axes, row))}
            spec = validate(self.lab.home, project, m["engine"], values, threads, timeout_sec, priority, case_id)
            if spec["digest"] != m["digest"]:
                raise ValueError("批次创建时工程发生变化")
            ref = references.resolve(case_id, values, metric, reference)
            jobs.append(dict(self.lab.make(spec), case_no=number, metric=metric, retries=retries,
                             reference=ref, rtol=rtol, atol=atol, abs_error=None, rel_error=None, accepted=None))
        eid = self.lab.batches.commit("experiment", jobs, case_id=case_id, digest=m["digest"],
                                      axes=axes, metric=metric, objective=objective, reference=reference,
                                      rtol=rtol, atol=atol, retries=retries, convergence=convergence,
                                      direction=direction, total=len(jobs))
        return self.detail(eid)

    def detail(self, eid):
        d = self.lab.batches.get("experiment", eid)
        d.pop("jobs")
        rows, latest = [], {}
        for record in self.db._all("SELECT body FROM lab_jobs WHERE json_extract(body,'$.experiment_id')=? "
                                   "ORDER BY rowid", (eid,)):
            j = json.loads(record["body"])
            row = {k:j[k] for k in ("case_no","attempt","status","params","reference","accepted",
                                    "abs_error","rel_error","version","error")}
            row.update(job_id=j["id"], value=j.get("metrics", {}).get(d["metric"]), order=None,
                       retry_error=j.get("retry_error",""))
            rows.append(row)
            latest[j["case_no"]] = row
        candidates = [r for r in latest.values() if r["status"] == "done" and
                      (r["accepted"] is True or d["reference"] is None)]
        objective = d["objective"]
        score = "abs_error" if objective == "error" else "value"
        best = (max if objective == "max" else min)(candidates, key=lambda x:x[score], default=None)
        axis = d["convergence"]
        if axis:
            ordered = sorted(latest.values(), key=lambda x:x["params"][axis], reverse=d["direction"]=="shrink")
            for a,b in zip(ordered, ordered[1:]):
                b["order"] = observed(a, b, axis, d["direction"])
        running = any(r["status"] in ACTIVE for r in latest.values())
        status = "running" if running else "done" if len(candidates) == d["total"] else "failed"
        path = self.root / (eid + ".json")
        d.update(rows=rows, passed=len(candidates), status=status, best=best["case_no"] if best else None,
                 order=ordered[-1]["order"] if axis else None)
        current = False
        if not running and path.is_file():
            try:
                current = json.loads(path.read_text(encoding="utf8")) == d
            except (OSError, ValueError):
                pass
        d["report"] = str(path) if current else ""
        return d

    def index(self):
        items = []
        for eid in self.lab.batches.ids("experiment"):
            data = self.detail(eid)
            items.append({k:data[k] for k in ("id","project","case_id","metric","total","status","passed","created_at")})
        return {"experiments":items}

    def archive(self, eid):
        report = self.detail(eid)
        if report["status"] == "running":
            return
        self.root.mkdir(parents=True, exist_ok=True)
        path = self.root / (eid + ".json")
        tmp = path.with_suffix(".tmp")
        report.pop("report")
        tmp.write_text(json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2), encoding="utf8")
        os.replace(tmp, path)
