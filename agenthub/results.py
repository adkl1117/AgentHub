"""Search and compare measurements from persisted runs without launching a solver."""
from __future__ import annotations

import json
import re

from starlette.requests import Request
from starlette.responses import JSONResponse

from .lab_api import checked


# A workflow or experiment is one entry. Standalone jobs include research solves.
_INDEX = """
WITH history AS (
 SELECT id, 'job' kind, body FROM lab_jobs
 WHERE json_extract(body,'$.workflow_id') IS NULL AND json_extract(body,'$.study_id') IS NULL
 AND json_extract(body,'$.experiment_id') IS NULL
 UNION ALL SELECT id,kind,body FROM lab_batches
 UNION ALL SELECT id,'study',body FROM studies
 UNION ALL SELECT id,json_extract(body,'$.mode'),body FROM lab_series
)
SELECT id,kind,json_extract(body,'$.project') project,json_extract(body,'$.created_at') created_at,
       json_extract(body,'$.status') status,json_extract(body,'$.metric') metric,
       json_extract(body,'$.case_id') case_id
FROM history WHERE (?='' OR kind=?) AND
 (instr(lower(json_extract(body,'$.project')),lower(?)) OR instr(id,lower(?)))
ORDER BY created_at DESC,id DESC LIMIT 51 OFFSET ?
"""


def index(lab, query="", kind="", page=1):
    if (kind not in ("", "job", "workflow", "study", "experiment", "loop", "grid")
            or type(page) is not int or not 1 <= page <= 1000000
            or not isinstance(query, str) or len(query) > 160):
        raise ValueError("查询条件无效")
    rows = lab.db._all(_INDEX, (kind, kind, query, query, 50 * (page - 1)))
    return dict(items=rows[:50], page=page, more=len(rows) > 50)


def _include_job(row, job, sources):
    """Keep the per-point acceptance separate from every solver's measurements."""
    meta = dict(job_id=job["id"], case_id=job["case_id"], node=job.get("node", ""),
                digest=job["digest"], version=job["version"], engine=job["engine"],
                attempt=job["attempt"], inputs=job["params"])
    metrics = job.get("metrics", {})
    units = {k: spec.get("unit", "") for k, spec in job["metric_specs"].items()}
    sources.append(dict(meta, case_no=row["case_no"], params=row["params"], status=job["status"],
                        workflow_id=job.get("workflow_id"), error=job["error"], metrics=metrics, units=units))
    if row.get("node", "") == meta["node"]:
        # A series points to one immutable workflow per point. Experiments
        # identify each attempt separately. Never silently mix their identities.
        if row.get("job_id", job["id"]) != job["id"]:
            raise ValueError("指标关联到多个作业，不能确认来源")
        row.update(meta)
        row["value"] = metrics.get(row["metric"])


def detail(lab, series, key):
    if not isinstance(key, str) or not re.fullmatch("(job|workflow|series|experiment|study)-[a-f0-9]{32}", key):
        raise ValueError("无效的记录编号")
    kind = key.split("-")[0]
    axis = ""
    sources = []
    if kind == "series":
        data = series.get(key)
        kind = data["mode"]
        axis = next(iter(data["axes"])) if len(data["axes"]) == 1 else ""
        target, metric = data["metric"].split(".", 1)
        case = next(n["case_id"] for n in data["nodes"] if n["name"] == target)
        rows = [dict(row, metric=metric, node=target, unit=data["unit"], case_id=case,
                     digest=data["digests"][target]) for row in data["rows"]]
        for row in rows:
            batch = lab.batches.get("workflow", row["workflow_id"])
            for jid in batch["jobs"]:
                _include_job(row, lab.get(jid), sources)
    elif kind == "experiment":
        data = lab.experiments.detail(key)
        data.pop("report", None)
        metric = data["metric"]
        axis = data["convergence"] or (next(iter(data["axes"])) if len(data["axes"]) == 1 else "")
        rows = []
        for row in data["rows"]:
            job = lab.get(row["job_id"])
            spec = job["metric_specs"][metric]
            rows.append(dict(row, metric=metric, case_id=data["case_id"], digest=data["digest"],
                             unit=spec.get("unit", "")))
            _include_job(rows[-1], job, sources)
    else:
        if kind == "study":
            data = lab.studies.detail(key)
            jobs = data.pop("jobs")
            axis = next(iter(data["axes"])) if len(data["axes"]) == 1 else ""
        elif kind == "workflow":
            data = lab.batches.detail(key)
            jobs = [lab.get(n["job_id"]) for n in data["nodes"]]
        else:
            job = lab.get(key)
            data = {k: job[k] for k in ("project", "id", "status", "created_at")}
            jobs = [job]
        rows = []
        for i, job in enumerate(jobs, 1):
            legacy = not job.get("case_id") and "metric_specs" not in job
            values = {"displacement": job.get("value")} if legacy else job.get("metrics", {})
            specs = job.get("metric_specs", {"displacement": {"unit": "mm"}})
            for metric, spec in specs.items():
                assessed = legacy or metric == job.get("metric")
                rows.append(dict(case_no=job.get("case_no", i), params=job["params"], node=job.get("node", ""),
                                 status=job["status"], metric=metric, unit=spec.get("unit", ""),
                                 value=values.get(metric), job_id=job["id"],
                                 case_id=job.get("case_id", "bar"), engine=job["engine"],
                                 digest=job.get("digest", ""), version=job.get("version", ""),
                                 attempt=job["attempt"], error=job["error"],
                                 **{k: job.get(k) if assessed else None for k in
                                    ("reference","abs_error","rel_error","accepted")}))
    return dict(data, kind=kind, rows=rows, axis=axis, sources=sources)


def register(mcp, hub):
    @mcp.tool(description="按项目或编号搜索历史工程结果，每页 50 项。用 result_id 查询带单位、参数、误差的记录。")
    async def hub_results(result_id: str = "", query: str = "", kind: str = "", page: int = 1) -> dict:
        if result_id:
            return checked(detail, hub.engineering, hub.series, result_id)
        return checked(index, hub.engineering, query, kind, page)

    @mcp.custom_route("/api/results", methods=["GET"], include_in_schema=False)
    async def results(request: Request):
        params = request.query_params
        try:
            page = int(params.get("page", "1"))
        except ValueError:
            page = 0
        data = await hub_results(params.get("id", ""), params.get("query", ""), params.get("kind", ""), page)
        return JSONResponse(data, status_code=400 if "error" in data and "id" not in data else 200)
