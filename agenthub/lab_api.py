"""Local engineering endpoints. No executable, cwd or file paths accepted."""
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse

from .config import REPO_ROOT


def checked(fn, /, *args, **kw):
    try:
        return fn(*args, **kw)
    except (TypeError, ValueError, OSError) as exc:
        return {"error": str(exc)[:512]}


def register(mcp, hub, json_body):
    lab = hub.engineering

    @mcp.tool(description="查看本机工程执行器、资源上限、队列及最近100个结果。指定 job_id 可取单个结果和日志。")
    async def hub_engineering(job_id: str = "") -> dict:
        return checked(lambda: lab.view(lab.get(job_id), True) if job_id else lab.state())

    @mcp.tool(description="按 case_id 运行已登记工程，params 按工程定义填写。省略 case_id 时按 engine 运行旧拉杆算例。")
    async def hub_engineering_submit(project: str, engine: str = "", params: dict | None = None,
                                     threads: int = 1, timeout_sec: int = 120, priority: int = 5,
                                     case_id: str = "") -> dict:
        return checked(lab.submit, project=project, engine=engine, params=params, case_id=case_id,
                       threads=threads, timeout_sec=timeout_sec, priority=priority)

    @mcp.tool(description="取消尚未完成的工程作业。")
    async def hub_engineering_cancel(job_id: str) -> dict:
        return checked(lab.cancel, job_id)

    @mcp.tool(description="查询最近30批参数扫描。指定 study_id 返回各次输入、参考解、误差和验收结果。")
    async def hub_studies(study_id: str = "") -> dict:
        return checked(lambda: lab.studies.detail(study_id) if study_id else lab.studies.index())

    @mcp.tool(description="拉杆参数扫描。axes 如 {force:[500,1000],area:[50,100]}，最多32组。rtol 为相对误差上限。")
    async def hub_study_start(project: str, engine: str, axes: dict, params: dict | None = None,
                              threads: int = 1, timeout_sec: int = 120, priority: int = 5,
                              rtol: float = 1e-8, retries: int = 1) -> dict:
        return checked(lab.studies.start, project=project, engine=engine, axes=axes, params=params,
                       threads=threads, timeout_sec=timeout_sec, priority=priority, rtol=rtol, retries=retries)

    @mcp.tool(description="重试失败、中断或未通过误差验收的作业，含自动重试共计最多三次。")
    async def hub_engineering_retry(job_id: str) -> dict:
        return checked(lab.studies.retry, job_id)

    def reply(result):
        return JSONResponse(result, status_code=400 if "error" in result and "id" not in result else 200)

    async def mutate(request, fn):
        body = await json_body(request)
        if body is None:
            return JSONResponse({"error": "forbidden"}, status_code=403)
        return reply(checked(lambda: fn(**body)))

    @mcp.custom_route("/engineering", methods=["GET"], include_in_schema=False)
    async def engineering_page(request: Request):
        return FileResponse(REPO_ROOT / "agenthub/web/research.html", headers={"Cache-Control": "no-store"})

    @mcp.custom_route("/bar", methods=["GET"], include_in_schema=False)
    async def bar_page(request: Request):
        return FileResponse(REPO_ROOT / "agenthub/web/engineering.html", headers={"Cache-Control": "no-store"})

    @mcp.custom_route("/api/engineering", methods=["GET", "POST"], include_in_schema=False)
    async def engineering(request: Request):
        if request.method == "POST":
            return await mutate(request, lab.submit)
        return reply(await hub_engineering())

    @mcp.custom_route("/api/engineering/{id}", methods=["GET"], include_in_schema=False)
    async def job_detail(request: Request):
        return reply(await hub_engineering(request.path_params["id"]))

    @mcp.custom_route("/api/engineering/{id}/cancel", methods=["POST"], include_in_schema=False)
    async def cancel(request: Request):
        return await mutate(request, lambda: lab.cancel(request.path_params["id"]))

    @mcp.custom_route("/api/engineering/{id}/retry", methods=["POST"], include_in_schema=False)
    async def retry(request: Request):
        return await mutate(request, lambda: lab.studies.retry(request.path_params["id"]))

    @mcp.custom_route("/api/studies", methods=["GET", "POST"], include_in_schema=False)
    async def studies(request: Request):
        if request.method == "POST":
            return await mutate(request, lab.studies.start)
        return reply(await hub_studies())

    @mcp.custom_route("/api/studies/{id}", methods=["GET"], include_in_schema=False)
    async def study_detail(request: Request):
        return reply(await hub_studies(request.path_params["id"]))

    @mcp.tool(description="查看跨项目资源、合作项目 token 预算、工程线程秒预算和最近 200 条交付。")
    async def hub_portfolio() -> dict:
        return checked(hub.portfolio.snapshot)

    @mcp.tool(description="设置本地工程项目优先级（1–9）、线程上限（1–4）和总线程秒预算（0 不限）。")
    async def hub_engineering_policy(project: str, priority: int, threads: int, budget: int) -> dict:
        return checked(hub.portfolio.configure, project, priority, threads, budget)

    @mcp.tool(description="立即更新本机多项目日报。")
    async def hub_portfolio_report() -> dict:
        return await hub.portfolio.report()

    @mcp.custom_route("/portfolio", methods=["GET"], include_in_schema=False)
    async def portfolio_page(request: Request):
        return FileResponse(REPO_ROOT / "agenthub/web/portfolio.html", headers={"Cache-Control": "no-store"})

    @mcp.custom_route("/api/portfolio", methods=["GET"], include_in_schema=False)
    async def portfolio(request: Request):
        return reply(await hub_portfolio())

    @mcp.custom_route("/api/portfolio/policy", methods=["POST"], include_in_schema=False)
    async def policy(request: Request):
        return await mutate(request, hub.portfolio.configure)

    @mcp.custom_route("/api/portfolio/report", methods=["POST"], include_in_schema=False)
    async def report(request: Request):
        if await json_body(request) is None:
            return JSONResponse({"error": "forbidden"}, status_code=403)
        return reply(await hub_portfolio_report())

    @mcp.tool(description="运行 1–16 节点工作流。节点含 name、case_id，选填 params、depends_on、bind 和 files。")
    async def hub_workflow_start(project: str, nodes: list[dict]) -> dict:
        return checked(lab.batches.start, project, nodes)

    @mcp.tool(description="查看近期科研工作流或指定工作流各节点的状态及指标。")
    async def hub_workflows(workflow_id: str = "") -> dict:
        return checked(lambda: lab.batches.detail(workflow_id) if workflow_id else
                       {"workflows":[lab.batches.detail(k) for k in lab.batches.ids("workflow")]})

    @mcp.tool(description="取消工作流中未完成的所有节点。")
    async def hub_workflow_cancel(workflow_id: str) -> dict:
        return checked(lab.batches.cancel, workflow_id)

    @mcp.custom_route("/workflows", methods=["GET"], include_in_schema=False)
    async def flow_page(request: Request):
        return FileResponse(REPO_ROOT / "agenthub/web/studio.html", headers={"Cache-Control": "no-store"})

    @mcp.custom_route("/workflows/json", methods=["GET"], include_in_schema=False)
    async def json_page(request: Request):
        return FileResponse(REPO_ROOT / "agenthub/web/workflows.html", headers={"Cache-Control": "no-store"})

    @mcp.custom_route("/static/studio/{file}", methods=["GET"], include_in_schema=False)
    async def studio_asset(request: Request):
        name = request.path_params["file"]
        if name not in ("studio.js", "studio.css", "graph.js", "planner.js", "batch.js", "results.js"):
            return JSONResponse({"error": "Not found"}, status_code=404)
        return FileResponse(REPO_ROOT / "agenthub/web" / name, headers={"Cache-Control": "no-store"})

    @mcp.custom_route("/importer", methods=["GET"], include_in_schema=False)
    async def importer_page(request: Request):
        return FileResponse(REPO_ROOT / "agenthub/web/importer.html", headers={"Cache-Control": "no-store"})

    @mcp.custom_route("/results", methods=["GET"], include_in_schema=False)
    async def results_page(request: Request):
        return FileResponse(REPO_ROOT / "agenthub/web/results.html", headers={"Cache-Control": "no-store"})

    @mcp.custom_route("/api/workflows", methods=["GET", "POST"], include_in_schema=False)
    async def workflows(request: Request):
        if request.method == "POST":
            return await mutate(request, lab.batches.start)
        return reply(await hub_workflows())

    @mcp.custom_route("/api/workflows/{id}", methods=["GET"], include_in_schema=False)
    async def workflow(request: Request):
        return reply(await hub_workflows(request.path_params["id"]))

    @mcp.custom_route("/api/workflows/{id}/cancel", methods=["POST"], include_in_schema=False)
    async def cancel_flow(request: Request):
        return await mutate(request, lambda: lab.batches.cancel(request.path_params["id"]))

    @mcp.tool(description="运行自定义工程的网格扫描，独立参考值可为数字、analytic、{formula:表达式} 或空。")
    async def hub_experiment_start(project: str, case_id: str, axes: dict, metric: str,
                                   params: dict | None = None, reference: str | dict | float | None = None,
                                   rtol: float = .01, atol: float = 0, retries: int = 0,
                                   objective: str = "min", convergence: str = "", direction: str = "refine",
                                   threads: int = 1, timeout_sec: int = 120, priority: int = 5) -> dict:
        return checked(lab.experiments.start, project, case_id, axes, metric, params, reference,
                       rtol, atol, retries, objective, convergence, direction, threads, timeout_sec, priority)

    @mcp.tool(description="查询最近实验，或按实验 id 获取每次误差、收敛阶、最优组合和报告路径。")
    async def hub_experiments(experiment_id: str = "") -> dict:
        return checked(lambda: lab.experiments.detail(experiment_id) if experiment_id else lab.experiments.index())

    @mcp.custom_route("/experiments", methods=["GET"], include_in_schema=False)
    async def experiments_page(request: Request):
        return FileResponse(REPO_ROOT / "agenthub/web/experiments.html", headers={"Cache-Control": "no-store"})

    @mcp.custom_route("/api/experiments", methods=["GET", "POST"], include_in_schema=False)
    async def experiments(request: Request):
        if request.method == "POST":
            return await mutate(request, lab.experiments.start)
        return reply(await hub_experiments())

    @mcp.custom_route("/api/experiments/{id}", methods=["GET"], include_in_schema=False)
    async def experiment(request: Request):
        return reply(await hub_experiments(request.path_params["id"]))

    @mcp.tool(description="启动真实 Codex 科研分析及高一档独立审查，会消耗额度。只允许调整 adjustable 指定的数值字段，最多重算一次。")
    async def hub_research_start(project: str, case_id: str, metric: str, goal: str,
                                 params: dict | None = None, reference: str | dict | float = "analytic",
                                 rtol: float = .01, atol: float = 0, token_budget: int = 120000,
                                 timeout_sec: int = 120, adjustable: list[str] | None = None) -> dict:
        return checked(hub.research.start, project, case_id, metric, goal, params, reference, rtol, atol,
                       token_budget, timeout_sec, adjustable)

    @mcp.tool(description="查看近期科研 Agent 任务或指定 id 的逐轮脚本、误差、审查与用量。")
    async def hub_research(run_id: str = "") -> dict:
        return checked(lambda: hub.research.get(run_id) if run_id else hub.research.index())

    @mcp.tool(description="终止科研 Agent 的计算与审查。")
    async def hub_research_cancel(run_id: str) -> dict:
        return checked(hub.research.cancel, run_id)

    @mcp.custom_route("/research-agent", methods=["GET"], include_in_schema=False)
    async def research_page(request: Request):
        return FileResponse(REPO_ROOT / "agenthub/web/research-agent.html", headers={"Cache-Control": "no-store"})

    @mcp.custom_route("/api/research-agent", methods=["GET", "POST"], include_in_schema=False)
    async def research(request: Request):
        if request.method == "POST":
            return await mutate(request, hub.research.start)
        return reply(await hub_research())

    @mcp.custom_route("/api/research-agent/{id}", methods=["GET"], include_in_schema=False)
    async def research_result(request: Request):
        return reply(await hub_research(request.path_params["id"]))

    @mcp.custom_route("/api/research-agent/{id}/cancel", methods=["POST"], include_in_schema=False)
    async def research_cancel(request: Request):
        return await mutate(request, lambda: hub.research.cancel(request.path_params["id"]))
