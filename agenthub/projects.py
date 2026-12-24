"""合作项目：按依赖派活，审查最多自动返工一轮。"""
from __future__ import annotations

import asyncio
import json
import re
import time
from itertools import combinations
from pathlib import Path

from . import runner
from .automation import parse_tag
from .store import new_id

DEFAULTS = dict(name="", platform="", responsibility="", task="", depends_on=[], write=False,
                write_paths=[], model="", effort="", timeout_min=30, review_of="", team=[])
ACTIVE = {"running", "waiting_for_parent"}
FAILED = {"failed", "blocked", "need_human"}


def _validate(hub, cwd, roles):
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
        self.db._x("""CREATE TABLE IF NOT EXISTS collab_projects(
            project_id TEXT PRIMARY KEY, title TEXT, goal TEXT, cwd TEXT, template TEXT,
            caller_id TEXT, external INTEGER, by TEXT, status TEXT, created_at REAL, updated_at REAL)""")
        self.db._x("""CREATE TABLE IF NOT EXISTS collab_roles(
            project_id TEXT, name TEXT, status TEXT, body TEXT, PRIMARY KEY(project_id,name))""")
        self.db._x("""UPDATE collab_roles SET status='interrupted'
            WHERE status IN ('pending','running','waiting_for_parent')
            AND project_id IN (SELECT project_id FROM collab_projects WHERE status='running')""")
        self.db._x("UPDATE collab_projects SET status='interrupted' WHERE status='running'")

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
        return self.db._one("SELECT * FROM collab_projects WHERE project_id=?", (pid,))

    def _roles(self, pid):
        rows = self.db._all("SELECT * FROM collab_roles WHERE project_id=? ORDER BY rowid", (pid,))
        return {row["name"]: dict(json.loads(row["body"]), status=row["status"]) for row in rows}

    def _notify(self, pid):
        event = self.events.pop(pid, None)
        if event:
            event.set()

    def _save(self, pid, r, status):
        r["status"] = status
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
            r["team"] = r.pop("members", []) or r["team"]
            for key in ("model", "effort"):
                r[key] = r.pop("actual_" + key, "") or r[key]
        return dict(p, roles=list(roles.values()))

    def list(self, limit=20):
        rows = self.db._all("SELECT * FROM collab_projects ORDER BY updated_at DESC LIMIT ?", (limit,))
        return [self._view(p) for p in rows]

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
        return dict(project_id=project_id, title=p["title"], status=p["status"], roles=roles)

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

    async def start(self, title, goal, cwd, roles=None, template="", caller_id="", by="agent"):
        if not all(isinstance(x, str) for x in (title, goal, template, caller_id, by)):
            return {"error": "项目参数类型错误"}
        if not title.strip() or not goal.strip():
            return {"error": "标题和目标不能为空"}
        if len(title) > 200 or len(goal) > 8000:
            return {"error": "标题最多 200 字，目标最多 8000 字"}
        if bool(template) == (roles is not None):
            return {"error": "template 和 roles 必须二选一"}
        if template:
            try:
                spec = self._templates(strict=True).get(template)
            except ValueError as exc:
                return {"error": str(exc)}
            if not isinstance(spec, dict):
                return {"error": "未知模板"}
            roles = spec.get("roles")
        if caller_id and not self.db._one("SELECT id FROM agents WHERE id=?", (caller_id,)):
            return {"error": "未知 caller_id"}
        try:
            if not cwd or not Path(cwd).is_dir():
                return {"error": "cwd 不存在"}
            cwd = Path(cwd).resolve()
            graph = _validate(self.hub, cwd, roles)
            json.dumps(graph)
        except (ValueError, TypeError, OSError, RuntimeError) as e:
            return {"error": str(e)}
        pid, now = new_id("project"), time.time()
        caller = caller_id or self.hub.register("agenthub", title)["agent_id"]
        self.db._x("INSERT INTO collab_projects VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                   (pid, title, goal, str(cwd), template, caller, int(bool(caller_id)), by, "running", now, now))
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
            self.db._x("UPDATE collab_projects SET goal='' WHERE project_id=?", (pid,))
            for r in roles.values():
                r.update(task="", feedback="", question="", team=[])
                self._save(pid, r, r["status"])
        self._set_status(pid, status)

    def _advance(self, pid):
        """每次角色结束后推进一次，先传递阻塞，再并行启动所有就绪角色。"""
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
        for r in roles.values():
            if r["status"] == "pending" and all(roles[d]["status"] == "done" for d in r["depends_on"]):
                resume = r.pop("resume_call_id", "")
                short = _prompt(p, r, roles, resume=True) if resume else ""
                r.update(attempts=r["attempts"] + 1, call_id="", sub_agent_id="", members=[],
                         actual_model="", actual_effort="", tokens=r.get("tokens") or 0, write_decision="", verdict="",
                         summary="", output_path="", question="")
                self._save(pid, r, "running")
                self.tasks[pid, r["name"]] = asyncio.create_task(
                    self._run(p, r, _prompt(p, r, roles), resume, short))
        states = {r["status"] for r in roles.values()}
        if not states & ACTIVE:
            status = "need_human" if "need_human" in states else "done" if states == {"done"} else "failed"
            self._finish(pid, status, roles)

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
                self._save(pid, r, "failed")
            else:
                r.update(call_id=call["call_id"], sub_agent_id=call["sub_agent_id"])
                self._save(pid, r, "running")
                result = await self._wait(pid, r)
                self._complete(pid, r, result)
        except Exception as e:
            if r["call_id"]:
                self.hub.cancel(None, r["call_id"])
            r["summary"] = str(e)[:500]
            self._save(pid, r, "failed")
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

    def _complete(self, pid, r, result):
        r.update(summary=result.get("summary") or result.get("error", ""),
                 output_path=result.get("output_path") or "")
        if result.get("status") != "done":
            self._save(pid, r, "failed")
            return
        if r["review_of"]:
            agent = self.db._one("SELECT outcome FROM agents WHERE id=?", (r["sub_agent_id"],))
            votes = [(agent or {}).get("outcome"), result.get("outcome")]
            for text in (result.get("output"), r["summary"]):
                votes.append(parse_tag((text or "").replace("**", ""), "VERDICT"))
            verdict = "changes" if "changes" in votes else "pass" if "pass" in votes else ""
            r["verdict"] = verdict
            target = self._roles(pid)[r["review_of"]]
            if verdict == "changes" and not target["reworks"]:
                target.update(reworks=1, feedback=f"{r['summary']}\noutput_path：{r['output_path']}")
                for role in (target, r):
                    if not role["team"]:
                        role["resume_call_id"] = role["call_id"]
                self._save(pid, target, "pending")
                self._save(pid, r, "pending")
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

    async def retry(self, project_id, note="", caller_id=None):
        p = self._project(project_id)
        if p and caller_id is not None and caller_id != p["caller_id"]:
            return {"error": "只有发起者可以重试"}
        if not p or p["status"] not in ("failed", "need_human", "interrupted"):
            return {"error": "项目不能重试"}
        if not isinstance(note, str):
            return {"error": "用户意见必须为字符串"}
        roles = self._roles(project_id)
        for r in roles.values():
            r.pop("resume_call_id", None)
            if r["status"] == "need_human" and r["review_of"] and note.strip():
                target = roles[r["review_of"]]
                target.update(reworks=1, feedback=f"{r['summary']}\noutput_path：{r['output_path']}\n用户意见：{note}")
                self._save(project_id, target, "pending")
            if r["status"] in FAILED | {"interrupted"}:
                if r["status"] == "interrupted" and r["call_id"]:
                    self.hub.cancel(None, r["call_id"])
                r.update(call_id="", sub_agent_id="", question="", verdict="")
                self._save(project_id, r, "pending")
        self._set_status(project_id, "running")
        self._advance(project_id)
        return await self.get(project_id)

    async def accept(self, project_id, role):
        p = self._project(project_id)
        roles = self._roles(project_id)
        reviewer = roles.get(role)
        if (not p or p["status"] not in ("running", "need_human") or not reviewer
                or not reviewer["review_of"] or reviewer["status"] != "need_human"):
            return {"error": "只能接受等待人工处理的审查"}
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
                r["status"] = "cancelled"
        self._finish(project_id, "cancelled", roles)
        return self._view(self._project(project_id))
