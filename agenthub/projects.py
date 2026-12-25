"""合作项目：按依赖派活，审查最多自动返工一轮。"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from itertools import combinations
from pathlib import Path

from . import journal, node_review, runner, scheduling
from .automation import _review_verdict
from .store import new_id

DEFAULTS = dict(name="", platform="", responsibility="", task="", depends_on=[], write=False,
                write_paths=[], artifacts=[], model="", effort="", timeout_min=30, review_of="", team=[])
ACTIVE = {"running", "waiting_for_parent"}
FAILED = {"failed", "blocked", "need_human"}


def _validate(hub, cwd, roles, gated=False):
    if not isinstance(roles, list) or not 1 <= len(roles) <= 8:
        raise ValueError("需要 1~8 个角色")
    graph, writers, reviewers = {}, {}, {}
    for raw in roles:
        if not isinstance(raw, dict) or raw.keys() - DEFAULTS.keys():
            raise ValueError("角色格式错误或有未知字段")
        r = {**DEFAULTS, **raw}
        for k, default in DEFAULTS.items():
            if type(r[k]) is not type(default):
                raise ValueError(f"{k} 类型错误")
        name = r["name"]
        r["artifacts"] = journal.paths(r["artifacts"])
        if not re.fullmatch("[a-z][a-z0-9_]{0,31}", name) or name in graph:
            raise ValueError(f"角色名无效或重复：{name}")
        if not r["responsibility"].strip() or not r["task"].strip() or r["timeout_min"] <= 0:
            raise ValueError(f"{name} 需要职责、任务和正数超时")
        if len(r["responsibility"]) > 200 or len(r["task"]) > 8000:
            raise ValueError(f"{name} 职责最多 200 字，任务最多 8000 字")
        if not hub.available(r["platform"]):
            raise ValueError(f"平台未配置或不可用：{r['platform']}")
        if r["team"]:
            if not hub.supports_team(r["platform"]):
                raise ValueError(f"{r['platform']} 不支持 team")
            error = runner.validate_team(r["team"])
            if error:
                raise ValueError(error)
        deps = r["depends_on"]
        if any(not isinstance(p, str) or not p.strip() for p in deps + r["write_paths"]):
            raise ValueError("依赖和路径必须为非空字符串")
        if r["review_of"]:
            if r["write"]:
                raise ValueError("审查者必须只读")
            target = r["review_of"]
            if target in reviewers:
                raise ValueError(f"{target} 只能有一个审查者")
            reviewers[target] = name
            deps = deps + [target]
        r["depends_on"] = list(dict.fromkeys(deps))
        if r["write"]:
            writers[name] = [(cwd / p).resolve() for p in r["write_paths"] or ["."]]
        graph[name] = r

    if gated:
        node_review.expand(hub, graph, reviewers, DEFAULTS)
    ancestors = {}

    def visit(name, stack):
        if name not in graph:
            raise ValueError(f"未知依赖：{name}")
        if name in stack:
            raise ValueError(f"循环依赖：{name}")
        if name not in ancestors:
            parents = set(graph[name]["depends_on"])
            ancestors[name] = parents.union(*(visit(p, stack | {name}) for p in parents))
        return ancestors[name]

    for name in graph:
        visit(name, set())
    # 以原始依赖图确定审查所需的上游，避免加边顺序影响结果。
    if not gated:
        for target, reviewer in reviewers.items():
            for name, r in graph.items():
                if (target in ancestors[name] and name != reviewer and name not in ancestors[reviewer]
                        and reviewer not in r["depends_on"]):
                    r["depends_on"].append(reviewer)
        ancestors.clear()
        for name in graph:
            visit(name, set())
    for a, b in combinations(writers, 2):
        if a in ancestors[b] or b in ancestors[a]:
            continue
        if any(x.is_relative_to(y) or y.is_relative_to(x) for x in writers[a] for y in writers[b]):
            raise ValueError(f"{a} 和 {b} 写入范围重叠，请指定依赖")
    return graph


def _prompt(project, r, roles, resume=False):
    if "review_history" in r:
        return node_review.review_prompt(project, r, roles)
    if r.get("reviewer") and r["feedback"]:
        return node_review.response_prompt(project, r)
    if resume and not r["review_of"]:
        return "审查意见：\n" + r["feedback"] + "\n按原任务要求修改，重跑原来的验证。"
    goal = project["goal"]
    task = r["task"].replace("{goal}", goal)
    lines = [task] if "{goal}" in r["task"] else [f"项目目标：{goal}", task]
    if resume:
        lines = ["请重新读当前改动，逐条核对上一轮问题，并检查有没有新问题。"]
    for name in r["depends_on"]:
        dep = roles[name]
        lines.append(f"上游 {name}：{dep['summary']}\noutput_path：{dep['output_path']}")
    if r["feedback"]:
        lines.append("请按以下审查意见返工：\n" + r["feedback"])
    if r["review_of"]:
        lines.append(f"只读审查 {r['review_of']}，说明意见，hub_done 的 outcome 填 pass 或 changes，"
                     "最终回复最后一行只写 VERDICT: <结论>，将 <结论> 替换为 pass 或 changes。")
    return "\n".join(lines)


class Projects:
    def __init__(self, hub, templates_file):
        self.hub = hub
        self.db = hub.store
        self.file = Path(templates_file)
        self.events = {}
        self.tasks = {}
        self._queue = {}  # pid -> priority。相同优先级按插入顺序轮转，每次分配一个席位。
        self.db._x("""CREATE TABLE IF NOT EXISTS collab_projects(
            project_id TEXT PRIMARY KEY, title TEXT, goal TEXT, cwd TEXT, template TEXT,
            caller_id TEXT, external INTEGER, by TEXT, status TEXT, created_at REAL, updated_at REAL)""")
        self.db._x("""CREATE TABLE IF NOT EXISTS collab_roles(
            project_id TEXT, name TEXT, status TEXT, body TEXT, PRIMARY KEY(project_id,name))""")
        self.db._x("""CREATE TABLE IF NOT EXISTS collab_plans(
            project_id TEXT PRIMARY KEY, body TEXT NOT NULL)""")
        self.journal = journal.Journal(hub)
        interrupted = self.db._all("SELECT * FROM collab_projects WHERE status='running'")
        self.db._x("""UPDATE collab_roles SET status='interrupted'
            WHERE status IN ('pending','running','waiting_for_parent')
            AND project_id IN (SELECT project_id FROM collab_projects WHERE status='running')""")
        self.db._x("UPDATE collab_projects SET status='interrupted' WHERE status='running'")
        for project in interrupted:
            self.journal.add(project, "interruption", "服务重启，等待核对已交付成果，未自动重派。")

    def _templates(self, strict):
        local = self.hub.s.home / "config" / "teams.json"
        for path in (local, self.file):
            if path == local and path != self.file and not path.exists():
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8-sig"))
                if not isinstance(data, dict):
                    raise ValueError("顶层必须为对象")
                return data
            except (ValueError, OSError) as exc:
                if strict or path == self.file:
                    raise ValueError(f"模板文件 {path} 读取失败：{exc}") from exc

    def templates(self, strict=False):
        return self._templates(strict=strict)

    def _project(self, pid):
        p = self.db._one("SELECT * FROM collab_projects WHERE project_id=?", (pid,))
        return self._with_plan(p)

    def _with_plan(self, p):
        if p:
            row = self.db._one("SELECT body FROM collab_plans WHERE project_id=?", (p["project_id"],))
            if row:
                p["plan"] = json.loads(row["body"])
                p["plan"].setdefault("priority", scheduling.DEFAULT["priority"])
        return p

    def _save_plan(self, pid, plan):
        self.db._x("INSERT OR REPLACE INTO collab_plans VALUES(?,?)",
                   (pid, json.dumps(plan, ensure_ascii=False)))

    def _roles(self, pid):
        rows = self.db._all("SELECT * FROM collab_roles WHERE project_id=? ORDER BY rowid", (pid,))
        return {row["name"]: dict(json.loads(row["body"]), status=row["status"]) for row in rows}

    def _notify(self, pid):
        event = self.events.pop(pid, None)
        if event:
            event.set()

    def _save(self, pid, r, status):
        r["status"] = status
        if r.get("call_id") and (status == "done" or (r["review_of"] and r.get("verdict"))):
            self.journal.delivery(self._project(pid), r)
        body = json.dumps({k: v for k, v in r.items() if k != "status"}, ensure_ascii=False)
        self.db._x("""INSERT INTO collab_roles VALUES(?,?,?,?) ON CONFLICT(project_id,name)
            DO UPDATE SET status=excluded.status,body=excluded.body""", (pid, r["name"], status, body))
        self.db._x("UPDATE collab_projects SET updated_at=? WHERE project_id=?", (time.time(), pid))
        self._notify(pid)

    def _view(self, p):
        if not p:
            return {"error": "未知项目"}
        roles = self._roles(p["project_id"])
        for r in roles.values():
            r.pop("resume_call_id", None)
            r.pop("rework_from", None)
            r.pop("_attempt_base", None)
            r.pop("_delivery", None)
            r.pop("_candidate_digest", None)
            r["team"] = r.pop("members", []) or r["team"]
            for key in ("model", "effort"):
                r[key] = r.pop("actual_" + key, "") or r[key]
        return dict(p, roles=list(roles.values()))

    def list(self, limit=20):
        rows = self.db._all("SELECT * FROM collab_projects ORDER BY updated_at DESC LIMIT ?", (limit,))
        return [self._view(self._with_plan(p)) for p in rows]

    def snapshot(self):
        projects = self.list()
        for p in projects:
            for r in p["roles"]:
                del r["task"], r["feedback"]
                r["team"] = self._public_team(r)
        return {"projects": projects}

    @staticmethod
    def _public_team(r):
        return [{k: v for k, v in member.items() if k != "instructions"}
                for member in r["team"] if isinstance(member, dict)]

    async def brief(self, project_id, wait_sec=0):
        p = await self.get(project_id, wait_sec)
        if "error" in p:
            return p
        fields = ("name", "platform", "responsibility", "status", "call_id", "question",
                  "summary", "output_path", "model", "effort", "tokens", "verdict", "attempts")
        roles = [dict({k: r.get(k, 0 if k == "tokens" else "") for k in fields},
                      team=self._public_team(r)) for r in p["roles"]]
        for short, full in zip(roles, p["roles"]):
            for key in ("approved_digest", "reworks", "scope_check", "scope_violations", "scope_report",
                        "encoding_issues", "call_ids", "missing_tokens", "reviewer", "review_history", "review_block"):
                if full.get(key):
                    short[key] = full[key]
            if "review_history" in full:
                short["review_of"] = full["review_of"]
        result = dict(project_id=project_id, title=p["title"], status=p["status"], roles=roles)
        if "plan" in p:
            result["plan"] = p["plan"]
        return result

    async def get(self, project_id, wait_sec=0):
        p = self._project(project_id)
        if (p and p["status"] == "running" and wait_sec > 0 and not self.db._one(
                "SELECT 1 FROM collab_roles WHERE project_id=? AND status='waiting_for_parent'", (project_id,))):
            event = self.events.setdefault(project_id, asyncio.Event())
            try:
                await asyncio.wait_for(event.wait(), min(wait_sec, 300))
            except asyncio.TimeoutError:
                pass
            p = self._project(project_id)
        return self._view(p)

    def _prepare(self, cwd, roles, template, policy):
        if not isinstance(template, str) or bool(template) == (roles is not None):
            raise ValueError("template 和 roles 必须二选一")
        if template:
            spec = self._templates(strict=True).get(template)
            if not isinstance(spec, dict):
                raise ValueError("未知模板")
            roles = spec.get("roles")
        if not cwd or not Path(cwd).is_dir():
            raise ValueError("cwd 不存在")
        cwd = Path(cwd).resolve()
        if policy is not None:
            policy = scheduling.normalize(policy)
        graph = _validate(self.hub, cwd, roles, policy and policy["node_review"])
        json.dumps(graph)
        plan = None
        if policy is not None:
            plan = scheduling.plan(self.hub, policy, graph)
            for r in graph.values():
                if r["platform"] == "codex":
                    r["model"] = r["model"] or plan["model"]
                    r["effort"] = r["effort"] or plan["effort"]
            if policy["node_review"]:
                for r in graph.values():
                    if r["review_of"]:
                        author = graph[r["review_of"]]
                        r["effort"] = node_review.reviewer_effort(author, plan["effort"])
        return cwd, graph, plan

    def preview(self, cwd, roles=None, template="", policy=None):
        try:
            _, graph, plan = self._prepare(cwd, roles, template, {} if policy is None else policy)
            return dict(plan, roles=[{k: r[k] for k in ("name", "platform", "model", "effort", "review_of")}
                                     for r in graph.values()])
        except (ValueError, TypeError, OSError, RuntimeError) as e:
            return {"error": str(e)}

    async def start(self, title, goal, cwd, roles=None, template="", caller_id="", by="agent", policy=None):
        if not all(isinstance(x, str) for x in (title, goal, template, caller_id, by)):
            return {"error": "项目参数类型错误"}
        if not title.strip() or not goal.strip():
            return {"error": "标题和目标不能为空"}
        if len(title) > 200 or len(goal) > 8000:
            return {"error": "标题最多 200 字，目标最多 8000 字"}
        if caller_id and not self.db._one("SELECT id FROM agents WHERE id=?", (caller_id,)):
            return {"error": "未知 caller_id"}
        try:
            cwd, graph, plan = self._prepare(cwd, roles, template, policy)
        except (ValueError, TypeError, OSError, RuntimeError) as e:
            return {"error": str(e)}
        pid, now = new_id("project"), time.time()
        caller = caller_id or self.hub.register("agenthub", title)["agent_id"]
        self.db._x("INSERT INTO collab_projects VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                   (pid, title, goal, str(cwd), template, caller, int(bool(caller_id)), by, "running", now, now))
        self.journal.add(self._project(pid), "start", title, actor=caller)
        if plan:
            self._save_plan(pid, plan)
        for r in graph.values():
            r.update(call_id="", sub_agent_id="", question="", summary="", output_path="",
                     feedback="", attempts=0, reworks=0)
            self._save(pid, r, "pending")
        self._advance(pid)
        return await self.get(pid)

    def _set_status(self, pid, status):
        self.db._x("UPDATE collab_projects SET status=?,updated_at=? WHERE project_id=?",
                   (status, time.time(), pid))
        p = self._project(pid)
        if not p["external"]:
            state = {"running": "working", "done": "done", "cancelled": "done"}.get(status, "failed")
            self.hub.status(p["caller_id"], state)
        self._notify(pid)

    def _finish(self, pid, status, roles):
        if status in ("done", "cancelled"):
            overview = " · ".join(f"{r['name']} {r['status']} {r['summary'][:120]}" for r in roles.values())
            self.journal.add(self._project(pid), "handoff", f"{status} · {overview}")
            self._set_status(pid, status)
            self.db._x("UPDATE collab_projects SET goal='' WHERE project_id=?", (pid,))
            for r in roles.values():
                r.pop("_delivery", None)
                r.update(task="", feedback="", question="", team=[])
                self._save(pid, r, r["status"])
            return
        self._set_status(pid, status)

    def _advance(self, pid, recovering=False):
        """先结算刚发生变化的项目，再从全局队列分配空闲角色席位。"""
        self._queue.pop(pid, None)
        candidate = self._eligible(pid, recovering)
        if candidate:
            p, _, _ = candidate
            self._queue[pid] = p.get("plan", scheduling.DEFAULT)["priority"]
        self._dispatch()

    def _eligible(self, pid, recovering=False):
        """仅返回满足依赖、预算和项目并发上限的角色。无席位时也要及时结算。"""
        p = self._project(pid)
        if p["status"] != "running":
            return
        roles = self._roles(pid)
        while True:
            blocked = [r for r in roles.values() if r["status"] == "pending"
                       and any(roles[d]["status"] in FAILED for d in r["depends_on"])]
            if not blocked:
                break
            for r in blocked:
                self._save(pid, r, "blocked")
        ready = [r for r in roles.values() if r["status"] == "pending" and
                 all(roles[d]["status"] == "done" for d in r["depends_on"])]
        active = sum(r["status"] in ACTIVE for r in roles.values())
        old = p.get("plan")
        if old:
            policy = {k: old.get(k, v) for k, v in scheduling.DEFAULT.items()}
            plan = scheduling.plan(self.hub, policy, roles, old["estimate"])
            plan["ack_missing"] = old.get("ack_missing", 0)
            budget = plan["token_budget"]
            stop = budget and (plan["tokens_used"] >= budget or
                               (recovering and budget - plan["tokens_used"] < plan["estimate"]) or
                               plan["missing_tokens"] > plan["ack_missing"])
            plan["budget_blocked"] = bool(ready and stop and not active)
            if old != plan:
                self._save_plan(pid, plan)
            if plan["budget_blocked"]:
                self._set_status(pid, "need_human")
                return
            ready = [] if stop else ready[:max(0, plan["concurrency"] - active)]
        if ready:
            return p, roles, ready
        if not active:
            states = {r["status"] for r in roles.values()}
            status = "need_human" if "need_human" in states else "done" if states == {"done"} else "failed"
            self._finish(pid, status, roles)

    def _dispatch(self):
        # 同一事件循环内同步选取并占位。等待上级的角色可由外部直接续跑，故保留席位。
        while self._queue and len(self.tasks) < self.hub.s.max_concurrent:
            pid = max(self._queue, key=self._queue.get)
            priority = self._queue.pop(pid)
            # 等待期间额度与依赖状态可能变化，按当前状态重新核对。
            candidate = self._eligible(pid)
            if not candidate:
                continue
            p, roles, ready = candidate
            r = ready[0]
            resume = r.pop("resume_call_id", "")
            if not p.get("plan", {}).get("reuse_session", True):
                resume = ""
            for key in ("scope_check", "scope_violations", "scope_report", "encoding_issues"):
                r.pop(key, None)
            r.update(attempts=r["attempts"] + 1, call_id="", sub_agent_id="", members=[],
                     actual_model="", actual_effort="", tokens=r.get("tokens") or 0, write_decision="", verdict="",
                     summary="", output_path="", question="")
            r.pop("approved_digest", None)
            r.pop("_candidate_digest", None)
            self._save(pid, r, "running")
            short = _prompt(p, r, roles, resume=True) if resume else ""
            self.tasks[pid, r["name"]] = asyncio.create_task(
                self._run(p, r, _prompt(p, r, roles), resume, short))
            if len(ready) > 1:
                self._queue[pid] = priority

    async def _run(self, p, r, prompt, resume, short):
        pid, name = p["project_id"], r["name"]
        try:
            kwargs = {k: r[k] for k in ("platform", "responsibility", "write", "write_paths",
                                         "timeout_min", "model", "effort")}
            if r["team"]:
                kwargs["team"] = r["team"]
            kwargs.update(caller_id=p["caller_id"], cwd=p["cwd"])
            if resume:
                call = await self.hub.call(task=short, resume_call_id=resume, **kwargs)
            # 只有派活前被拒绝才退回完整任务，启动后的失败交给人工重试。
            if not resume or "error" in call:
                call = await self.hub.call(task=prompt, **kwargs)
            if "error" in call:
                r["summary"] = call["error"]
                self._failed(pid, r)
            else:
                r.update(call_id=call["call_id"], sub_agent_id=call["sub_agent_id"])
                r["_attempt_base"] = r["tokens"]
                r.setdefault("call_ids", []).append(call["call_id"])
                prior = r.pop("rework_from", "")
                if prior:
                    self.db.link_rework(call["call_id"], prior)
                self._save(pid, r, "running")
                result = await self._wait(pid, r)
                self._complete(pid, r, result)
        except Exception as e:
            if r["call_id"]:
                self.hub.cancel(None, r["call_id"])
            r["summary"] = str(e)[:500]
            self._failed(pid, r)
        finally:
            self.tasks.pop((pid, name), None)
        self._advance(pid)

    async def _wait(self, pid, r):
        previous = r["tokens"]  # result 是本轮总量，轮询时不能重复累加。
        while True:
            result = await self.hub.result(r["call_id"], wait_sec=50)
            status = result.get("status", "failed")
            if "team" in result:
                r["members"] = result["team"]
            if result.get("tokens") is not None:
                r["tokens"] = previous + result["tokens"]
            for key in ("model", "effort", "write_decision"):
                if key in result:
                    r["actual_" + key if key in ("model", "effort") else key] = result[key]
            question = result.get("question", "")
            changed = r["status"] != status or r["question"] != question
            r["question"] = question
            if status not in ACTIVE:
                return result
            if status == "waiting_for_parent":
                # 此时 result 会立即返回；外部上级也能直接用 hub_continue 续跑。
                if changed:
                    self._save(pid, r, status)
                await asyncio.sleep(1)
            else:
                self._save(pid, r, status)

    def _rework(self, pid, reviewer, note=""):
        roles = self._roles(pid)
        target = roles[reviewer["review_of"]]
        target["rework_from"] = target["call_id"]
        target.update(reworks=1, feedback=f"{reviewer['summary']}\noutput_path：{reviewer['output_path']}")
        if "review_history" in reviewer:
            target["feedback"] = reviewer["review_history"][-1]["feedback"]
        if note:
            target["feedback"] += "\n用户意见：" + note

        # 只作废位于交付和审查之间的检查，无关分支的既有结果继续有效。
        def parents(role):
            deps = set(role["depends_on"])
            return deps.union(*(parents(roles[d]) for d in deps))

        for name in parents(reviewer):
            if target["name"] in parents(roles[name]):
                self._save(pid, roles[name], "pending")
        for role in (target, reviewer):
            if not note and not role["team"]:
                role["resume_call_id"] = role["call_id"]
            self._save(pid, role, "pending")

    def _block(self, pid, r, reason):
        r["review_block"] = reason
        self._save(pid, r, "need_human")

    def _failed(self, pid, r):
        if "review_history" in r and r["attempts"] >= node_review.MAX_ROUNDS:
            self._block(pid, r, "两轮审查结束，审查者未放行")
        else:
            self._save(pid, r, "failed")

    def _node_delivery(self, pid, r, result):
        reviewer = self._roles(pid)[r["reviewer"]]
        text = result.get("output") or r["summary"]
        history = reviewer["review_history"]
        try:
            if history and history[-1]["verdict"] == "changes":
                previous = history[-1]
                previous["responses"] = node_review.parse_responses(text, len(previous["feedback"].splitlines()))
                previous["response_call_id"] = r["call_id"]
            reviewer["effort"] = node_review.reviewer_effort(r, self._project(pid)["plan"]["effort"])
        except ValueError as exc:
            self._block(pid, r, str(exc))
            return
        self._save(pid, reviewer, "pending")
        r["_delivery"] = node_review.delivery(text)
        if result.get("output") and len(text) <= 8000:
            r["_candidate_digest"] = hashlib.sha256(text.encode("utf-8")).hexdigest()
        self._save(pid, r, "done")

    def _node_verdict(self, pid, r, result):
        target = self._roles(pid)[r["review_of"]]
        text = result.get("output") or r["summary"]
        agent = self.db.agent(r["sub_agent_id"]) or {}
        actual = r.get("actual_effort") or r["effort"]
        entry = dict(round=r["attempts"], effort=actual, call_id=r["call_id"],
                     target_call_id=target["call_id"], responses=[])
        r["review_history"].append(entry)
        try:
            if actual != r["effort"]:
                raise ValueError("实际审查强度与计划不符")
            verdict, feedback = node_review.parse_review(
                text, agent.get("outcome") or result.get("outcome"), r["summary"])
        except ValueError as exc:
            entry.update(verdict="invalid", feedback=text[:3500])
            self._block(pid, r, str(exc))
            return
        r["verdict"] = verdict
        entry.update(verdict=verdict, feedback=feedback)
        message = f"节点审查 {r['attempts']}/2 · {verdict}\n{feedback}"
        size = self.hub.s.max_message_chars
        for start in range(0, len(message), size):
            self.hub.send(r["sub_agent_id"], target["sub_agent_id"], message[start:start+size])
        passed = verdict == "pass"
        self.db.record_acceptance(target["call_id"], "accepted" if passed else "changes",
                                  feedback[:1000], by="review:" + r["name"])
        if passed:
            target.pop("_delivery", None)
            if target.get("_candidate_digest"):
                target["approved_digest"] = target.pop("_candidate_digest")
            self._save(pid, target, "done")
            self._save(pid, r, "done")
        elif r["attempts"] < node_review.MAX_ROUNDS:
            self._rework(pid, r)
        else:
            self._block(pid, r, "两轮审查结束，审查者未放行")

    def _complete(self, pid, r, result):
        r.pop("_attempt_base", None)
        r.update(summary=result.get("summary") or result.get("error", ""),
                 output_path=result.get("output_path") or "")
        if result.get("tokens") is None or result.get("tokens_partial"):
            r["missing_tokens"] = r.get("missing_tokens", 0) + 1
        for key in ("scope_check", "scope_violations", "scope_report", "encoding_issues"):
            if result.get(key):
                r[key] = result[key]
        if result.get("status") != "done":
            self._failed(pid, r)
            return
        if r.get("reviewer"):
            return self._node_delivery(pid, r, result)
        if "review_history" in r:
            return self._node_verdict(pid, r, result)
        if r["review_of"]:
            agent = self.db._one("SELECT outcome FROM agents WHERE id=?", (r["sub_agent_id"],))
            votes = [(agent or {}).get("outcome"), result.get("outcome")]
            for text in (result.get("output"), r["summary"]):
                text = (text or "").replace("**", "")
                # 正文引用通过示例不能放行，明确退回优先。
                if re.search(r"\bVERDICT\s*[:：]\s*changes\b", text, re.I):
                    votes.append("changes")
                else:
                    votes.append(_review_verdict({"output": text}))
            verdict = "changes" if "changes" in votes else "pass" if "pass" in votes else ""
            r["verdict"] = verdict
            target = self._roles(pid)[r["review_of"]]
            if verdict:
                self.db.record_acceptance(target["call_id"], "accepted" if verdict == "pass" else "changes",
                                          (r["summary"].strip() or verdict)[:1000], by="review:" + r["name"])
            if verdict == "changes" and not target["reworks"]:
                self._rework(pid, r)
                return
            if verdict != "pass":
                self._save(pid, r, "need_human")
                return
        self._save(pid, r, "done")

    async def answer(self, project_id, role, reply):
        p = self._project(project_id)
        if not p or p["external"]:
            return {"error": "仅控制台发起的项目可以答复，其余请用 hub_continue"}
        r = self._roles(project_id).get(role)
        if not r or r["status"] != "waiting_for_parent":
            return {"error": "角色未等待答复"}
        result = await self.hub.continue_call(p["caller_id"], r["call_id"], reply)
        if "error" in result:
            return result
        r["question"] = ""
        self._save(project_id, r, "running")
        return await self.get(project_id)

    def handoff(self, project_id):
        return self.journal.read(self._project(project_id), self._roles(project_id))

    def add_handoff(self, project_id, kind, summary, reason="", artifacts=None, caller_id=None):
        return self.journal.append(self._project(project_id), kind, summary, reason, artifacts, caller_id)

    async def recover(self, project_id, action, revision, caller_id=None):
        """在同一个事件循环回合内重新核对并提交，旧预览及重复点击均无效。"""
        p = self._project(project_id)
        if not p or p["status"] != "interrupted":
            return {"error": "仅中断的项目可以恢复"}
        if caller_id is not None and (not caller_id or caller_id != p["caller_id"]):
            return {"error": "只有项目发起者能恢复"}
        roles = self._roles(project_id)
        check = self.journal.read(p, roles)["recovery"]
        if check["revision"] != revision:
            return {"error": "交接信息已变化，请刷新后重新核对"}
        if action not in ("resume", "redispatch") or not check["can_" + action]:
            return {"error": "当前成果或审查状态不允许此操作"}
        for name in check["rerun"]:
            r = roles[name]
            if r["status"] == "interrupted" and r["call_id"]:
                self.hub.cancel(None, r["call_id"])
                self._reconcile(r)
            r.pop("resume_call_id", None)
            if r["status"] == "done":
                r.pop("_delivery", None)
                r["feedback"] = ""
            r.update(call_id="", sub_agent_id="", question="", verdict="")
            self._save(project_id, r, "pending")
        self.journal.add(p, "recovery", f"{action} · 保留 {', '.join(check['keep']) or '无'} · "
                         f"重派 {', '.join(check['rerun']) or '无'}", "；".join(check["issues"]),
                         actor=caller_id or "console")
        self._set_status(project_id, "running")
        self._advance(project_id, recovering=True)
        return await self.get(project_id)

    async def retry(self, project_id, note="", caller_id=None):
        p = self._project(project_id)
        if p and caller_id is not None and caller_id != p["caller_id"]:
            return {"error": "只有发起者可以重试"}
        if not p or p["status"] not in ("failed", "need_human", "interrupted"):
            return {"error": "项目不能重试"}
        if p.get("plan", {}).get("budget_blocked"):
            return {"error": "预算暂停，请先提高预算"}
        if not isinstance(note, str):
            return {"error": "用户意见必须为字符串"}
        roles = self._roles(project_id)
        if p["status"] == "interrupted":
            preview = self.journal.read(p, roles)["recovery"]
            if preview["keep"] or not preview["can_resume"]:
                return {"error": "请先核对项目交接记录，再确认恢复或重派"}
            return await self.recover(project_id, "resume", preview["revision"], caller_id)
        if p.get("plan", {}).get("node_review") and any(
                r.get("review_block") or ("review_history" in r and r["status"] != "done"
                                           and r["attempts"] >= node_review.MAX_ROUNDS)
                for r in roles.values()):
            return {"error": "节点审查未放行，请另建项目处理"}
        for r in roles.values():
            r.pop("resume_call_id", None)
            if r["status"] == "need_human" and r["review_of"] and note.strip():
                self._rework(project_id, r, note)
            if r["status"] in FAILED | {"interrupted"}:
                if r["status"] == "interrupted" and r["call_id"]:
                    self.hub.cancel(None, r["call_id"])
                    self._reconcile(r)
                r.update(call_id="", sub_agent_id="", question="", verdict="")
                self._save(project_id, r, "pending")
        self._set_status(project_id, "running")
        self._advance(project_id)
        return await self.get(project_id)

    def _reconcile(self, role):
        # 重启可能发生在调用落库和角色收尾之间。按本轮基数覆盖，避免重复计费。
        base = role.pop("_attempt_base", None)
        if base is None:
            return
        call = self.db.call(role["call_id"]) or {}
        role["tokens"] = max(role["tokens"], base + (call.get("tokens") or 0))
        if (call.get("tokens") is None or call.get("status") == "interrupted"
                or self.hub._call_extras(call).get("tokens_partial")):
            role["missing_tokens"] = role.get("missing_tokens", 0) + 1

    async def increase_budget(self, project_id, token_budget):
        p = self._project(project_id)
        plan = (p or {}).get("plan") or {}
        if not plan.get("budget_blocked") or p["status"] != "need_human":
            return {"error": "项目未因预算暂停"}
        if type(token_budget) is not int or not max(plan["token_budget"], plan["tokens_used"]) < token_budget <= 2**53-1:
            return {"error": "新预算必须超过原预算和已用量"}
        plan.update(token_budget=token_budget, budget_blocked=False, ack_missing=plan["missing_tokens"])
        self._save_plan(project_id, plan)
        self._set_status(project_id, "running")
        self._advance(project_id)
        return await self.get(project_id)

    async def accept(self, project_id, role):
        p = self._project(project_id)
        if (p or {}).get("plan", {}).get("node_review"):
            return {"error": "节点审查只能由审查者放行"}
        roles = self._roles(project_id)
        reviewer = roles.get(role)
        if (not p or p["status"] not in ("running", "need_human") or not reviewer
                or not reviewer["review_of"] or reviewer["status"] != "need_human"):
            return {"error": "只能接受等待人工处理的审查"}
        if p.get("plan", {}).get("budget_blocked"):
            return {"error": "预算暂停，请先提高预算"}
        target = roles[reviewer["review_of"]]
        self.db.record_acceptance(target["call_id"], "accepted", "人工接受现状", by="console")
        reviewer["verdict"] = "accepted"
        self._save(project_id, reviewer, "done")
        for r in roles.values():
            if r["status"] == "blocked":
                self._save(project_id, r, "pending")
        self._set_status(project_id, "running")
        self._advance(project_id)
        return await self.get(project_id)

    def cancel(self, project_id, caller_id=None):
        p = self._project(project_id)
        if not p or p["status"] in ("done", "cancelled"):
            return {"error": "未知或已结束的项目"}
        if caller_id is not None and caller_id != p["caller_id"]:
            return {"error": "只有发起者可以取消"}
        roles = self._roles(project_id)
        for r in roles.values():
            if r["status"] in ACTIVE | {"pending", "interrupted"}:
                task = self.tasks.pop((project_id, r["name"]), None)
                if task:
                    task.cancel()
                if r["call_id"]:
                    self.hub.cancel(None, r["call_id"])
                    self._reconcile(r)
                r["status"] = "cancelled"
        if p.get("plan"):
            used, missing = scheduling.usage(roles)
            p["plan"].update(tokens_used=used, missing_tokens=missing, budget_blocked=False)
            self._save_plan(project_id, p["plan"])
        self._finish(project_id, "cancelled", roles)
        self._queue.pop(project_id, None)
        self._dispatch()
        return self._view(self._project(project_id))
