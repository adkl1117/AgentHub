"""Parameter grids, independent bar reference and append-only case attempts."""
from __future__ import annotations

import itertools
import json
import math
import uuid
from decimal import Decimal, localcontext

from .engineering import ACTIVE, DEFAULTS, integer, validate


def reference(values):
    with localcontext() as ctx:
        ctx.prec = 48
        l, a, e, f = (Decimal(str(values[key])) for key in ("length", "area", "young", "force"))
        return float(f * l / (a * e))


def assess(job):
    if job.get("experiment_id") or job.get("agent_run"):
        from .experiments import evaluate
        return evaluate(job)
    if not job.get("study_id") or job["status"] != "done":
        return
    error = abs(job["value"] - job["reference"])
    ratio = error / job["reference"]
    if not math.isfinite(ratio):
        job.update(status="failed", error="相对误差超出数值范围")
        return
    job.update(abs_error=error, rel_error=ratio, accepted=ratio <= job["rtol"])


def retryable(job):
    return job["attempt"] < 3 and (job["status"] in ("failed", "timeout", "interrupted")
                                    or job.get("accepted") is False)


class Studies:
    def __init__(self, lab):
        self.lab = lab
        self.db = lab.db
        self.db._x("CREATE TABLE IF NOT EXISTS studies(id TEXT PRIMARY KEY, body TEXT)")
        self.db._x("CREATE TABLE IF NOT EXISTS cases(job TEXT PRIMARY KEY, study TEXT, prior TEXT UNIQUE)")
        self.db._x("CREATE INDEX IF NOT EXISTS case_study ON cases(study)")

    def commit(self, jobs, study=None):
        if self.lab.closing or len(self.lab.active()) + len(jobs) > 128:
            raise ValueError("队列不可用或已满")
        # Case index, retry lineage and jobs must all survive or none should.
        with self.db._lock, self.db._db as conn:
            if study:
                conn.execute("INSERT INTO studies VALUES(?,?)", (study["id"], json.dumps(study)))
            for j in jobs:
                conn.execute("INSERT INTO lab_jobs VALUES (?,?,?)",
                             (j["id"], j["status"], json.dumps(j, allow_nan=False)))
                conn.execute("INSERT INTO cases VALUES(?,?,?)",
                             (j["id"], j.get("study_id"), j.get("previous_id")))
        self.lab.dispatch()

    def start(self, axes, rtol=1e-8, retries=1, **kw):
        base = validate(self.lab.home, **kw)
        if base.get("case_id"):
            raise ValueError("请使用通用工程实验入口")
        integer(retries, 0, 2, "retries")
        if type(rtol) not in (float, int) or not 0 <= rtol <= 1:
            raise ValueError("rtol 须为 0 至 1 的相对误差限")
        if not isinstance(axes, dict) or not axes or set(axes) - DEFAULTS.keys():
            raise ValueError("请指定 1 至 4 个扫描参数")
        if not all(isinstance(v, list) and v for v in axes.values()) or math.prod(map(len, axes.values())) > 32:
            raise ValueError("每个扫描参数需要非空数列，一批至多 32 个组合")
        sid = "study-" + uuid.uuid4().hex
        jobs = []
        for i, row in enumerate(itertools.product(*axes.values()), 1):
            values = {**base["params"], **dict(zip(axes, row))}
            job = self.lab.make(validate(self.lab.home, **dict(base, params=values)))
            job.update(study_id=sid, case_no=i, rtol=rtol, retries=retries, reference=reference(values),
                       abs_error=None, rel_error=None, accepted=None)
            jobs.append(job)
        study = dict(id=sid, project=base["project"], engine=base["engine"], axes=axes, retries=retries,
                     rtol=rtol, total=len(jobs), created_at=jobs[0]["created_at"])
        self.commit(jobs, study)
        return self.detail(sid)

    def can_retry(self, job):
        if job.get("workflow_id") or job.get("agent_run"):
            return False
        return retryable(job) and not self.db._one("SELECT job FROM cases WHERE prior=?", (job["id"],))

    def retry(self, jid, automatic=False):
        old = self.lab.get(jid)
        if not self.can_retry(old):
            raise ValueError("只能重试最后一次失败或中断的作业，每个算例最多执行三次")
        spec = {k: old[k] for k in ("project", "engine", "threads", "timeout_sec", "priority", "params")}
        job = self.lab.make(validate(self.lab.home, case_id=old.get("case_id", ""), **spec))
        if old.get("digest") != job.get("digest"):
            raise ValueError("原工程已改变，请创建新作业")
        job.update(previous_id=jid, attempt=old["attempt"] + 1, automatic=automatic)
        if old.get("study_id") or old.get("experiment_id"):
            for key in ("study_id", "experiment_id", "metric", "case_no", "rtol", "atol", "retries", "reference"):
                if key in old:
                    job[key] = old[key]
            job.update(abs_error=None, rel_error=None, accepted=None)
        self.commit([job])
        return self.lab.view(self.lab.get(job["id"]))

    def finished(self, job):
        if not (job.get("study_id") or job.get("experiment_id")):
            return
        if retryable(job) and job["attempt"] <= job["retries"] and not self.lab.closing:
            try:
                self.retry(job["id"], automatic=True)
            except (ValueError, OSError) as exc:
                job["retry_error"] = str(exc)
                self.lab.save(job)

    def detail(self, sid, summary=False):
        row = self.db._one("SELECT body FROM studies WHERE id=?", (sid,))
        if not row:
            raise ValueError("扫描不存在")
        study = json.loads(row["body"])
        jobs = [json.loads(x["body"]) for x in self.db._all(
            "SELECT j.body FROM cases c JOIN lab_jobs j ON j.id=c.job WHERE c.study=? ORDER BY j.rowid", (sid,))]
        last = {j["case_no"]: j for j in jobs}
        accepted = sum(j["accepted"] is True for j in last.values())
        running = any(j["status"] in ACTIVE for j in last.values())
        status = "running" if running else "done" if accepted == study["total"] else "failed"
        study.update(status=status, accepted=accepted)
        if not summary:
            study["jobs"] = [self.lab.view(j) for j in jobs]
        return study

    def index(self):
        return {"studies": [self.detail(r["id"], True) for r in self.db._all(
            "SELECT id FROM studies ORDER BY rowid DESC LIMIT 30")]}
