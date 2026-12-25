"""Bounded outer loops over immutable DAG definitions, one workflow at a time."""
from __future__ import annotations

import asyncio
import copy
import hashlib
import itertools
import json
import math
import time
import uuid

from starlette.requests import Request
from starlette.responses import JSONResponse

from . import casebook, contracts, references
from .engineering import ACTIVE
from .experiments import observed, tolerance
from .lab_api import checked


def _modal_input(node):
    return node["case_id"] == "modal" and "section.csv" in node["files"]


def _params(lab, node):
    """Reconstruct inputs actually used by the bundled MATLAB example."""
    params = dict(node["params"])
    if _modal_input(node):
        jid = node["job_id"]
        source = lab.get(jid)["transfers"]["section.csv"]
        raw = contracts.data_file(lab.root / jid, "section.csv", 4096).read_bytes()
        if hashlib.sha256(raw).hexdigest() != source["sha256"]:
            raise ValueError("复算时截面文件已改变")
        length, area = map(float, raw.decode("ascii").strip().split(","))
        if not all(contracts.finite(x) and x > 0 for x in (length, area)):
            raise ValueError("截面文件须提供有限正值长度及面积")
        params.update(length=length, area=area)
    return params


def _points(axes):
    for values in itertools.product(*axes.values()):
        yield dict(zip(axes, values))


def _validate_axes(lab, jobs, axes, mode):
    if (not isinstance(axes, dict) or not 1 <= len(axes) <= 32
            or not all(isinstance(v, list) and 1 <= len(v) <= 32 for v in axes.values())
            or math.prod(map(len, axes.values())) > 32):
        raise ValueError("请指定节点.参数及非空数列，组合总数最多 32 组")
    specs = {}
    for axis, values in axes.items():
        if not isinstance(axis, str) or "." not in axis:
            raise ValueError("扫描轴须指定节点.参数")
        name, key = axis.split(".", 1)
        job = jobs.get(name)
        if not job or key not in job["params"]:
            raise ValueError("扫描轴不存在")
        if key in job["bind"] or (_modal_input(job) and key in ("length", "area")):
            raise ValueError("扫描参数已由上游绑定，请改扫来源节点")
        if name not in specs:
            manifest = casebook.get(lab.home, job["case_id"])
            if manifest["digest"] != job["digest"]:
                raise ValueError("工程摘要已改变")
            specs[name] = manifest["parameters"]
        spec = specs[name].get(key, {})
        if spec.get("type") not in ("integer", "number"):
            raise ValueError("工作流扫描只接受数值参数")
        for value in values:
            contracts.check_value(axis, spec, value)
    if mode == "loop":
        xs = next(iter(axes.values()))
        if (len(axes) != 1 or len(xs) < 2 or min(xs) <= 0
                or not (all(x < y for x, y in zip(xs, xs[1:]))
                        or all(x > y for x, y in zip(xs, xs[1:])))):
            raise ValueError("收敛迭代需要一个严格递增或递减的正数轴，至少两个点")


class Series:
    def __init__(self, hub):
        self.lab = hub.engineering
        self.db = self.lab.db
        self.tasks = {}
        self.closing = False
        self.db._x("CREATE TABLE IF NOT EXISTS lab_series(id TEXT PRIMARY KEY, status TEXT, body TEXT)")
        for record in self.db._all("SELECT body FROM lab_series WHERE status='running'"):
            self._finish(json.loads(record["body"]), "interrupted", "服务重启，未自动续算")

    def _save(self, run):
        self.db._x("INSERT INTO lab_series VALUES(?,?,?) ON CONFLICT(id) DO UPDATE "
                   "SET status=excluded.status,body=excluded.body",
                   (run["id"], run["status"], json.dumps(run, allow_nan=False)))

    def get(self, key):
        record = self.db._one("SELECT body FROM lab_series WHERE id=?", (key,))
        if not record:
            raise ValueError("未找到工作流实验")
        return json.loads(record["body"])

    def index(self):
        rows = self.db._all("SELECT body FROM lab_series ORDER BY rowid DESC LIMIT 100")
        return {"series": [{k: v for k, v in json.loads(row["body"]).items()
                            if k not in ("nodes", "axes", "rows", "digests")} for row in rows]}

    def start(self, project, nodes, metric, mode, axes, reference=None, rtol=.01, atol=0):
        if self.closing or self.lab.closing or len(self.tasks) >= 4:
            raise ValueError("工作流实验最多同时 4 批，关闭期间不可提交")
        if mode not in ("grid", "loop") or (mode == "loop" and reference is None):
            raise ValueError("请选择 grid 或 loop，收敛迭代须提供参考解")
        tolerance(rtol, atol)
        if not isinstance(metric, str) or "." not in metric:
            raise ValueError("目标须指定节点.指标")
        nodes, axes, reference = copy.deepcopy((nodes, axes, reference))
        jobs = {j["node"]: j for j in self.lab.batches.prepare(project, nodes)}
        target, field = metric.split(".", 1)
        if target not in jobs or field not in jobs[target]["metric_specs"]:
            raise ValueError("目标节点或指标不存在")
        job = jobs[target]
        _validate_axes(self.lab, jobs, axes, mode)
        # Bound inputs are resolved from each actual workflow at completion.
        for point in _points(axes):
            values = dict(job["params"])
            for key, x in point.items():
                if key.startswith(target + "."):
                    values[key.split(".", 1)[1]] = x
            references.resolve(job["case_id"], values, field, reference)
        key = "series-" + uuid.uuid4().hex
        run = dict(id=key, project=job["project"], status="running", mode=mode, axes=axes, nodes=nodes,
                   metric=metric, unit=job["metric_specs"][field].get("unit", ""), reference=reference,
                   rtol=rtol, atol=atol, created_at=time.time(), ended_at=None, rows=[], error="",
                   total=math.prod(map(len, axes.values())), passed=0, completed=0,
                   digests={k: j["digest"] for k, j in jobs.items()})
        self._save(run)
        task = asyncio.create_task(self._drive(run))
        self.tasks[key] = (task, run)
        task.add_done_callback(lambda _: self.tasks.pop(key, None))
        return self.get(key)

    def _finish(self, run, status, error=""):
        if run["rows"] and run["rows"][-1]["status"] == "running":
            run["rows"][-1].update(status=status, error=error[:512])
        run.update(status=status, error=error[:512], ended_at=time.time())
        self._save(run)

    def _submit(self, run, point):
        graph = copy.deepcopy(run["nodes"])
        for node in graph:
            params = dict(node.get("params") or {})
            for axis, value in point.items():
                name, key = axis.split(".", 1)
                if name == node["name"]:
                    params[key] = value
            node["params"] = params
        jobs = self.lab.batches.prepare(run["project"], graph)
        if {j["node"]: j["digest"] for j in jobs} != run["digests"]:
            raise ValueError("登记工程摘要已改变，停止后续计算")
        # Commit precisely the jobs we checked. Do not resolve the case again.
        key = self.lab.batches.commit("workflow", jobs, series_id=run["id"])
        row = dict(case_no=len(run["rows"]) + 1, workflow_id=key, params=point, status="running",
                   value=None, reference=None, abs_error=None, rel_error=None, order=None, accepted=None, error="")
        run["rows"].append(row)
        self._save(run)
        return row

    def _assess(self, run, row, flow):
        row["status"] = flow["status"]
        if flow["status"] != "done":
            row["error"] = next((n["error"] for n in flow["nodes"] if n["error"]), "工作流未完成")
            return
        name, field = run["metric"].split(".", 1)
        node = next(n for n in flow["nodes"] if n["name"] == name)
        row["value"] = node["metrics"][field]
        if run["reference"] is None:
            return
        try:
            params = _params(self.lab, node)
            ref = references.resolve(node["case_id"], params, field, run["reference"])
        except (ValueError, OSError, KeyError) as exc:
            row.update(status="failed", error=str(exc)[:512])
            return
        error = abs(row["value"] - ref)
        relative = error / abs(ref) if ref else None
        row.update(reference=ref, abs_error=error, accepted=error <= run["atol"] + run["rtol"] * abs(ref),
                   rel_error=relative if relative is not None and math.isfinite(relative) else None)
        if run["mode"] == "loop" and len(run["rows"]) >= 2:
            axis, xs = next(iter(run["axes"].items()))
            direction = "refine" if xs[1] > xs[0] else "shrink"
            row["order"] = observed(run["rows"][-2], row, axis, direction)

    async def _drive(self, run):
        try:
            for point in _points(run["axes"]):
                row = self._submit(run, point)
                key = row["workflow_id"]
                # Poll only indexed state. Decoding all upstream curves and matrices
                # every tick would stall unrelated workflows on the server loop.
                ids = self.lab.batches.get("workflow", key)["jobs"]
                select = ("SELECT 1 FROM lab_jobs WHERE id IN (" + ",".join("?" for _ in ids) +
                          ") AND status IN (" + ",".join("?" for _ in ACTIVE) + ") LIMIT 1")
                while self.db._one(select, (*ids, *ACTIVE)):
                    await asyncio.sleep(.2)
                self._assess(run, row, self.lab.batches.detail(key))
                run["completed"] += 1
                if row["status"] in ("interrupted", "cancelled"):
                    return self._finish(run, row["status"], row["error"])
                if row["status"] == "done" and row["accepted"] is not False:
                    run["passed"] += 1
                if run["mode"] == "loop":
                    if row["status"] != "done":
                        return self._finish(run, "failed", row["error"])
                    if row["accepted"]:
                        return self._finish(run, "done")
                if run["completed"] < run["total"]:
                    self._save(run)
                    await asyncio.sleep(0)
            if run["mode"] == "loop":
                self._finish(run, "failed", "达到迭代上限，未满足误差容限")
            elif run["passed"] != run["total"]:
                self._finish(run, "failed", "部分组合未完成或未通过验收")
            else:
                self._finish(run, "done")
        except Exception as exc:
            warning = self._stop_child(run)
            self._finish(run, "failed", warning or str(exc))

    def _stop_child(self, run):
        if run["rows"] and run["rows"][-1]["status"] == "running":
            key = run["rows"][-1]["workflow_id"]
            try:
                self.lab.batches.cancel(key)
            except Exception as exc:
                return f"未能确认工作流 {key} 已停止，请核查在途作业：{exc}"
        return ""

    def cancel(self, key, interrupt=False):
        if key not in self.tasks or self.tasks[key][1]["status"] != "running":
            raise ValueError("实验不存在或已结束")
        task, run = self.tasks[key]
        task.cancel()
        warning = self._stop_child(run)
        self._finish(run, "interrupted" if interrupt or warning else "cancelled", warning)
        return self.get(key)

    async def close(self):
        self.closing = True
        tasks = list(self.tasks.values())
        for _, run in tasks:
            if run["status"] == "running":
                self.cancel(run["id"], True)
        await asyncio.gather(*(task for task, _ in tasks), return_exceptions=True)


def register(mcp, hub, json_body):
    service = hub.series

    @mcp.tool(description="逐组运行整张工作流。metric 指定节点.指标，axes 为节点.参数到数列，最多 32 组。"
                          "grid 做笛卡尔扫描，loop 按单调正数轴逐组计算，达到误差容限即停止。")
    async def hub_series_start(project: str, nodes: list[dict], metric: str, mode: str, axes: dict,
                               reference: str | dict | float | None = None, rtol: float = .01, atol: float = 0) -> dict:
        return checked(service.start, project, nodes, metric, mode, axes, reference, rtol, atol)

    @mcp.tool(description="列出最近 100 批工作流实验，或按编号查看逐组指标、工作流、误差与收敛阶。")
    async def hub_series(series_id: str = "") -> dict:
        return checked(service.get, series_id) if series_id else service.index()

    @mcp.tool(description="取消当前整图实验及其在途工作流，不再派发后续组。")
    async def hub_series_cancel(series_id: str) -> dict:
        return checked(service.cancel, series_id)

    def reply(result):
        return JSONResponse(result, status_code=400 if "error" in result and "id" not in result else 200)

    @mcp.custom_route("/api/series", methods=["GET", "POST"], include_in_schema=False)
    async def series(request: Request):
        if request.method == "POST":
            body = await json_body(request)
            if body is None:
                return JSONResponse({"error": "forbidden"}, status_code=403)
            return reply(checked(lambda: service.start(**body)))
        return reply(await hub_series())

    @mcp.custom_route("/api/series/{id}", methods=["GET"], include_in_schema=False)
    async def detail(request: Request):
        return reply(await hub_series(request.path_params["id"]))

    @mcp.custom_route("/api/series/{id}/cancel", methods=["POST"], include_in_schema=False)
    async def cancel(request: Request):
        if await json_body(request) is None:
            return JSONResponse({"error": "forbidden"}, status_code=403)
        return reply(await hub_series_cancel(request.path_params["id"]))
