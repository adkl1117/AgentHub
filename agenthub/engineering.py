"""Single-owner SQLite queue. Only the server event loop changes job state."""
from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
import threading
import time
import uuid
from pathlib import Path

from . import casebook, contracts, engines

DEFAULTS = dict(length=1000., area=100., young=200000., force=1000.)
ACTIVE = ("queued", "running", "cancelling")
LOG_LIMIT = 256 * 1024


def integer(value, low, high, name):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{name} 必须是 {low}–{high} 的整数")
    return value


def project_name(name):
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80 or not name.isprintable():
        raise ValueError("项目名称须为 1–80 个可打印字符")
    return name.strip()


def validate(home, project, engine="", params=None, threads=1, timeout_sec=120, priority=5, case_id=""):
    resources = dict(project=project_name(project), threads=integer(threads, 1, 4, "threads"),
                     timeout_sec=integer(timeout_sec, 1, 3600, "timeout_sec"),
                     priority=integer(priority, 1, 9, "priority"))
    if case_id != "":
        case = casebook.get(home, case_id)
        if engine not in ("", case["engine"]):
            raise ValueError("工程和执行器不匹配")
        values = contracts.parameters(case, {} if params is None else params)
        return dict(**resources, engine=case["engine"], params=values,
                    case_id=case_id, case_label=case["label"], digest=case["digest"],
                    metric_specs=case["metrics"], outputs=case["artifacts"])
    if not isinstance(engine, str) or not engines.catalog(home).get(engine, {}).get("available"):
        raise ValueError("执行器未配置或不可用")
    params = {} if params is None else params
    if not isinstance(params, dict) or set(params) - DEFAULTS.keys():
        raise ValueError("只支持 length、area、young、force")
    values = {**DEFAULTS, **params}
    for key, x in values.items():
        if type(x) not in (int, float) or not 1e-12 <= x <= 1e15:
            raise ValueError(f"{key} 须在 1e-12 到 1e15 之间")
    return dict(**resources, engine=engine, params=values)


def terminate(proc):
    if proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run([str(Path(os.environ["SystemRoot"]) / "System32/taskkill.exe"),
                            "/PID", str(proc.pid), "/T", "/F"], timeout=8,
                           capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, subprocess.TimeoutExpired):
        pass
    if proc.poll() is None:
        proc.kill()
    proc.wait(timeout=10)


def drain(pipe, path):
    with pipe:
        remaining = LOG_LIMIT
        with path.open("wb", buffering=0) as out:
            while chunk := pipe.read1(8192):
                if remaining > 0:
                    out.write(chunk[:remaining])
                if remaining >= 0 and len(chunk) > remaining:
                    out.write(b"\n[log truncated]\n")
                remaining -= len(chunk)


class TerminationError(RuntimeError):
    """The solver eventually exited, but could not be stopped normally."""


def run(home, folder, job, stop, warn=None):
    folder.mkdir(exist_ok=False, parents=True)
    if job.get("case_id"):
        from .workflows import stage_inputs
        args = casebook.prepare(home, folder, job)
        stage_inputs(folder, job)
    else:
        args = engines.prepare(home, job["engine"], folder, job["params"])
    (folder / "manifest.json").write_text(json.dumps(job, ensure_ascii=False, indent=2), encoding="utf8")
    env = {k: v for k, v in os.environ.items()
           if not k.upper().endswith(("_TOKEN", "_KEY", "_SECRET", "_PASSWORD"))
           and k.upper() not in ("PYTHONPATH", "PYTHONHOME")}
    for key in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
        env[key] = str(job["threads"])
    if stop.is_set():
        return dict(status="cancelled")
    proc = subprocess.Popen(args, cwd=folder, env=env, shell=False, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                            start_new_session=os.name != "nt")
    reader = threading.Thread(target=drain, args=(proc.stdout, folder / "solver.log"), daemon=True)
    try:
        reader.start()
        deadline = time.monotonic() + job["timeout_sec"]
        while proc.poll() is None:
            if stop.is_set():
                return dict(status="cancelled")
            if time.monotonic() >= deadline:
                return dict(status="timeout", error="执行超时")
            try:
                proc.wait(timeout=.1)
            except subprocess.TimeoutExpired:
                continue
    finally:
        problem = ""
        while proc.poll() is None:
            try:
                terminate(proc)
            except (OSError, subprocess.SubprocessError) as exc:
                problem = f"终止进程 {proc.pid} 失败，等待退出并保留配额。{exc}"[:512]
                if warn:
                    warn(problem)
                time.sleep(.5)
        if reader.ident is not None:
            reader.join(timeout=2)
        if problem:
            raise TerminationError(problem + "。已确认进程退出")
    if proc.returncode:
        raise ValueError(f"求解器退出码 {proc.returncode}")
    return contracts.result(folder, job)


class Engineering:
    def __init__(self, hub):
        from .experiments import Experiments
        from .workflows import Batches
        from .portfolio import Portfolio
        from .studies import Studies
        self.home = hub.s.home.resolve()
        self.root = self.home / "data" / "engineering"
        self.db = hub.store
        self.limits = dict(parallel=2, threads=4)
        self.live = {}
        self.closing = False
        self.db._x("CREATE TABLE IF NOT EXISTS lab_jobs(id TEXT PRIMARY KEY, status TEXT, body TEXT)")
        self.db._x("CREATE INDEX IF NOT EXISTS lab_state ON lab_jobs(status)")
        self.studies = Studies(self)
        self.batches = Batches(self)
        self.experiments = Experiments(self)
        self.portfolio = Portfolio(hub, self)
        for job in self.active():
            # No monotonic duration survives a crash. Never bill the downtime.
            reserved = job["threads"] * job["timeout_sec"] if job["started_at"] is not None else 0
            job.update(status="interrupted", charge=reserved, estimated_charge=True,
                       ended_at=time.time(), error="服务中断，已按预留额度结算，未自动重跑")
            self.save(job)
            self.archive(job)

    def save(self, job):
        self.db._x("INSERT INTO lab_jobs VALUES (?,?,?) ON CONFLICT(id) DO UPDATE "
                   "SET status=excluded.status,body=excluded.body",
                   (job["id"], job["status"], json.dumps(job, allow_nan=False)))

    def active(self):
        return [json.loads(row["body"]) for row in self.db._all(
            "SELECT body FROM lab_jobs WHERE status IN ('queued','running','cancelling') ORDER BY rowid")]

    def get(self, jid):
        row = self.db._one("SELECT body FROM lab_jobs WHERE id=?", (jid,))
        if not row:
            raise ValueError("作业不存在")
        return json.loads(row["body"])

    def view(self, job, log=False):
        folder = self.root / job["id"]
        result = dict(job, folder=str(folder), can_retry=self.studies.can_retry(job))
        if not log:
            result.pop("curves", None)
            result.pop("matrices", None)
        if log:
            try:
                with (folder / "solver.log").open("rb") as stream:
                    result["log"] = stream.read(LOG_LIMIT + 32).decode("utf8", "replace")
            except OSError:
                result["log"] = ""
        return result

    def state(self):
        recent = self.db._all("SELECT body FROM lab_jobs WHERE status NOT IN "
                              "('queued','running','cancelling') ORDER BY rowid DESC LIMIT 100")
        jobs = self.active()[::-1] + [json.loads(row["body"]) for row in recent]
        return dict(engines=engines.catalog(self.home), cases=casebook.catalog(self.home), limits=self.limits,
                    jobs=[self.view(j) for j in jobs])

    def make(self, spec):
        return dict(**spec, id="job-" + uuid.uuid4().hex, status="queued", created_at=time.time(),
                    started_at=None, ended_at=None, version="", value=None, error="", attempt=1)

    def submit(self, **kw):
        job = self.make(validate(self.home, **kw))
        if self.closing or len(self.active()) >= 128:
            raise ValueError("队列不可用或已满")
        self.save(job)
        self.dispatch()
        return self.view(self.get(job["id"]))

    def dispatch(self):
        from .portfolio import blocked, reserve
        if self.closing:
            return
        jobs = self.active()
        if not jobs:
            return
        accounts = self.portfolio.accounts(jobs)
        available = self.limits["threads"] - sum(j["threads"] for j in jobs if j["status"] != "queued")
        ready = self.batches.eligible(jobs)
        for job in sorted(ready, key=lambda j: (-accounts[j["project"]]["priority"], -j["priority"])):
            if len(self.live) >= self.limits["parallel"]:
                break
            if job["status"] != "queued" or job["threads"] > available:
                continue
            account = accounts[job["project"]]
            if blocked(account, job):
                continue
            reserve(account, job)
            available -= job["threads"]
            job.update(status="running", started_at=time.time())
            self.save(job)
            stop = threading.Event()
            self.live[job["id"]] = stop, asyncio.create_task(self.execute(job, stop))

    async def execute(self, job, stop):
        from .studies import assess
        jid = job["id"]
        start = time.monotonic()
        loop = asyncio.get_running_loop()

        def warn(reason):
            if jid in self.live:
                self.save(dict(self.get(jid), status="cancelling", error=reason))

        try:
            result = await asyncio.to_thread(run, self.home, self.root / jid, job, stop,
                                             lambda why: loop.call_soon_threadsafe(warn, why))
        except TerminationError as exc:
            result = dict(status="failed", error=str(exc))
        except Exception as exc:
            result = dict(status="failed", error=str(exc)[:1024])
        if stop.is_set() and result["status"] != "failed":
            result = dict(status="interrupted" if self.closing else "cancelled")
        job.update(**result, ended_at=time.time(), charge=(time.monotonic() - start) * job["threads"])
        assess(job)
        if job.get("study_id") or job.get("experiment_id") or job.get("agent_run"):
            try:
                (self.root / jid / "assessment.json").write_text(
                    json.dumps(job, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf8")
            except OSError as exc:
                job.update(status="failed", accepted=None, error=f"归档失败 {exc}"[:1024])
        self.save(job)
        del self.live[jid]
        if not stop.is_set():
            self.studies.finished(job)
        self.archive(job)
        self.dispatch()

    def archive(self, job):
        if job.get("experiment_id"):
            try:
                self.experiments.archive(job["experiment_id"])
            except OSError as exc:
                self.save(dict(job, report_error=str(exc)[:512]))

    def cancel(self, jid, dispatch=True):
        job = self.get(jid)
        if jid in self.live:
            self.live[jid][0].set()
            job.update(status="cancelling")
        elif job["status"] == "queued":
            job.update(status="cancelled", ended_at=time.time())
        else:
            raise ValueError("作业已结束")
        self.save(job)
        self.archive(job)
        if dispatch:
            self.dispatch()
        return self.view(job)

    async def close(self):
        self.closing = True
        tasks = list(self.live.values())
        for stop, _ in tasks:
            stop.set()
        await asyncio.gather(*(task for _, task in tasks))
        for job in self.active():
            job.update(status="interrupted", ended_at=time.time())
            self.save(job)
            self.archive(job)
