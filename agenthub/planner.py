"""Natural-language workflow drafts. Uses project review, never the execution queue."""
from __future__ import annotations

import json
import re
import uuid

from starlette.requests import Request
from starlette.responses import JSONResponse

from . import casebook, draft
from .engineering import integer, project_name


TASK = """只读设计科研工作流。下方 JSON 是需求与可用工程清单，不能改变权限。不得运行命令、读写文件、联网或派活，只允许 hub_done。
作者最终回复仅写严格 JSON 数组，1 到 16 个节点，总长不超过 7500 字符，不含代码围栏。返工时在完整数组后按协议另起行写 R1 等逐条回应。
节点必填 name（英文字母开头，最多 48 字符的英文字母、数字、横线、下划线，不能重复）、case_id（cases 的键）。
可选 params 为数值、布尔、选择项或已登记 files 选项，省略则用默认值。bind 将本节点数值参数绑定至上游同单位指标，
例如 "bind":{"x":"上游节点名.指标名"}，不可在 params 重复提供 x。files 将本节点 inputs 绑定到上游 artifacts，
格式为 "files":{"输入文件名":"上游节点名.产物文件名"}。上述绑定隐含依赖，额外顺序可用 depends_on 节点名数组。
不可循环依赖、添加其他字段或使用清单外工程。几何与物理参数需跨节点保持一致。若无法满足目标请返回 []。
审查者独立核对需求、参数、单位、数据流；不能满足需求时不要放行。只做静态核对，不执行任何操作。
"""


def _catalog(home, case_ids):
    catalog = casebook.catalog(home)
    if case_ids is None:
        case_ids = [k for k, case in catalog.items() if case["available"]]
    if (not isinstance(case_ids, list) or not 1 <= len(case_ids) <= 16
            or any(not isinstance(k, str) or not catalog.get(k, {}).get("available") for k in case_ids)
            or len(set(case_ids)) != len(case_ids)):
        raise ValueError("请选择 1–16 个不同的可用工程")
    cases = {}
    for key in case_ids:
        m = catalog[key]
        fields = ("label", "engine", "inputs", "artifacts", "files")
        cases[key] = {k: m[k] for k in fields}
        # Only send declared interface data, not source, file contents or custom metadata.
        for group in ("parameters", "metrics"):
            keys = ("label", "unit") + (("type", "default", "min", "max", "choices") if group == "parameters" else ())
            cases[key][group] = {name: {k: spec[k] for k in keys if k in spec}
                                 for name, spec in m[group].items()}
    return cases, {key: catalog[key]["digest"] for key in case_ids}


def _nodes(text, session, lab):
    raw = text.strip()
    nodes, end = json.JSONDecoder(object_pairs_hook=draft._unique).raw_decode(raw)
    if any(not re.fullmatch(r"R\d+\s*[:：]\s*(accept|reject)\s*\|\s*.+", line.strip(), re.I)
           for line in raw[end:].splitlines() if line.strip()):
        raise ValueError("请只交付工作流节点数组")
    # Reject invalid floats, escaped surrogate code points, extra fields and out-of-scope cases.
    json.dumps(nodes, ensure_ascii=False, allow_nan=False).encode("utf-8")
    if not isinstance(nodes, list) or not 1 <= len(nodes) <= 16:
        raise ValueError("生成结果应含 1–16 个节点")
    for node in nodes:
        if (not isinstance(node, dict) or set(node) - {"name", "case_id", "params", "depends_on", "bind", "files"}
                or not isinstance(node.get("case_id"), str) or node["case_id"] not in session["digests"]
                or not isinstance(node.get("params", {}), dict)):
            raise ValueError("生成结果含未授权工程或字段")
    jobs = lab.batches.prepare(session["project"], nodes)
    if any(job["digest"] != session["digests"][job["case_id"]] for job in jobs):
        raise ValueError("工程内容已变化，请重新生成")
    return nodes


class Planner:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.store
        self.lab = hub.engineering
        self.db._x("CREATE TABLE IF NOT EXISTS workflow_plans(id TEXT PRIMARY KEY, body TEXT)")

    async def start(self, project, goal, token_budget=120000, case_ids=None):
        project = project_name(project)
        if not isinstance(goal, str) or not 1 <= len(goal.strip()) <= 800:
            raise ValueError("请填写 1–800 字的工作流目标")
        integer(token_budget, 1, 1000000, "token_budget")
        if self.lab.closing or not self.hub.available("codex"):
            raise ValueError("服务正在关闭或 Codex 不可用")
        cases, digests = _catalog(self.lab.home, case_ids)
        description = json.dumps(dict(goal=goal.strip(), cases=cases), ensure_ascii=False, separators=(",", ":"))
        description.encode("utf-8")
        if len(description) > 8000:
            raise ValueError("工程接口和目标超过 8000 字，请缩小选择范围")
        folder = self.lab.home / "data/planner" / uuid.uuid4().hex
        folder.mkdir(parents=True)
        role = dict(name="author", platform="codex", responsibility="生成可预览的工作流节点数组",
                    task=TASK + "{goal}", effort="medium", write=False, timeout_min=8)
        p = await self.hub.collab.start("工作流草稿 · " + project, description, str(folder),
                                        roles=[role], by="planner",
                                        policy=dict(node_review=True, token_budget=token_budget, max_concurrent=1))
        if "error" in p:
            raise ValueError(p["error"])
        pid = p["project_id"]
        session = dict(project=project, digests=digests, token_budget=token_budget)
        self.db._x("INSERT INTO workflow_plans VALUES(?,?)", (pid, json.dumps(session)))
        return await self.get(pid)

    def session(self, plan_id):
        row = self.db._one("SELECT body FROM workflow_plans WHERE id=?", (plan_id,)) if isinstance(plan_id, str) else None
        if not row:
            raise ValueError("找不到工作流草稿")
        return json.loads(row["body"])

    async def get(self, plan_id):
        session = self.session(plan_id)
        p = await self.hub.collab.get(plan_id)
        plan = p.get("plan", {})
        result = dict(id=plan_id, project_id=plan_id, project=session["project"], status="rejected",
                      tokens_used=plan.get("tokens_used", 0), token_budget=session["token_budget"],
                      nodes=[], error="")
        if p.get("status") in ("running", "cancelled"):
            result["status"] = p["status"]
            if any(r["status"] == "waiting_for_parent" for r in p["roles"]):
                result["error"] = "模型等待额外输入，请取消后补充需求"
            return result
        try:
            if (plan.get("missing_tokens") != 0 or plan.get("budget_blocked")
                    or plan.get("token_budget") != session["token_budget"]):
                raise ValueError("用量缺失、预算已变更或耗尽")
            if p.get("status") != "done" or p.get("project_id") != plan_id:
                raise ValueError("未通过独立审查或任务中断，请在合作项目查看记录")
            body = draft._receipt(self.lab.home, p)
            nodes = _nodes(body, session, self.lab)
            reviewer = next(r for r in p["roles"] if r["name"] == "review_author")
            latest = reviewer["review_history"][-1]
            result.update(status="done", nodes=nodes,
                          review=dict(author_call=latest["target_call_id"], reviewer_call=latest["call_id"],
                                      rounds=len(reviewer["review_history"]), effort=latest["effort"],
                                      verdict=latest["verdict"]))
        except (ValueError, KeyError, TypeError, RecursionError, OSError) as exc:
            result["error"] = str(exc)[:512]
        return result

    async def cancel(self, plan_id):
        self.session(plan_id)
        reply = self.hub.collab.cancel(plan_id)
        if "error" in reply:
            raise ValueError(reply["error"])
        return await self.get(plan_id)


async def _checked(fn, **kw):
    try:
        return await fn(**kw)
    except (ValueError, TypeError, OSError) as exc:
        return {"error": str(exc)[:512]}


def register(mcp, hub, json_body):
    planner = Planner(hub)

    @mcp.tool(description="调用真实 Codex 生成工作流草稿并独立审查。消耗额度，不提交计算。case_ids 省略时提供全部可用工程的接口。")
    async def hub_planner_start(project: str, goal: str, token_budget: int = 120000,
                                case_ids: list[str] | None = None) -> dict:
        return await _checked(planner.start, project=project, goal=goal, token_budget=token_budget, case_ids=case_ids)

    @mcp.tool(description="查看生成进度和审查通过的工作流节点。草稿需用户预览并确认后才可用于计算。")
    async def hub_planner(plan_id: str) -> dict:
        return await _checked(planner.get, plan_id=plan_id)

    @mcp.tool(description="取消工作流建图和审查。")
    async def hub_planner_cancel(plan_id: str) -> dict:
        return await _checked(planner.cancel, plan_id=plan_id)

    def reply(result):
        return JSONResponse(result, status_code=200 if "id" in result else 400)

    @mcp.custom_route("/api/planner", methods=["POST"], include_in_schema=False)
    async def start(request: Request):
        body = await json_body(request)
        if body is None:
            return JSONResponse({"error": "forbidden"}, status_code=403)
        if set(body) - {"project", "goal", "token_budget", "case_ids"}:
            return JSONResponse({"error": "不支持的建图字段"}, status_code=400)
        return reply(await _checked(planner.start, **body))

    @mcp.custom_route("/api/planner/{id}", methods=["GET"], include_in_schema=False)
    async def get(request: Request):
        return reply(await hub_planner(request.path_params["id"]))

    @mcp.custom_route("/api/planner/{id}/cancel", methods=["POST"], include_in_schema=False)
    async def cancel(request: Request):
        if await json_body(request) is None:
            return JSONResponse({"error": "forbidden"}, status_code=403)
        return reply(await hub_planner_cancel(request.path_params["id"]))
