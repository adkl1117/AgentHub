"""项目交接记录。只保留摘要、相对路径与指纹，不归档任务正文或文件内容。"""
from __future__ import annotations

import hashlib
import json
import time

from . import evidence, scheduling


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def paths(items):
    if not isinstance(items, list) or len(items) > 10:
        raise ValueError("产物应为最多 10 个相对文件路径")
    if any(not isinstance(p, str) or not p.strip() or len(p) > 500 for p in items):
        raise ValueError("产物路径不能为空且最多 500 字")
    return list(dict.fromkeys(evidence.validate_path(p) for p in items))


def _capture(cwd, files, required):
    result = []
    for path in files:
        try:
            result.append(evidence.fingerprint(cwd, path))
        except (OSError, ValueError):
            if required:
                raise ValueError(f"产物不存在、不可读取、超限或不安全：{path}") from None
            result.append({"path": path, "size": None, "sha256": ""})
    return result


def _check(cwd, saved, observed):
    if not saved.get("sha256"):
        return "unverified"
    try:
        current = evidence.fingerprint(cwd, saved["path"])
    except (OSError, ValueError):
        observed.append(None)
        return "missing"
    observed.append(current["sha256"])
    return "current" if current == saved else "stale"


class Journal:
    def __init__(self, hub):
        self.hub = hub
        self.db = hub.store
        self.data = hub.s.data_dir
        self.db._x("""CREATE TABLE IF NOT EXISTS project_journal(
            seq INTEGER PRIMARY KEY AUTOINCREMENT, project_id TEXT NOT NULL, kind TEXT NOT NULL,
            role TEXT NOT NULL, call_id TEXT NOT NULL, summary TEXT NOT NULL, reason TEXT NOT NULL,
            actor TEXT NOT NULL, at REAL NOT NULL, root TEXT NOT NULL, head TEXT NOT NULL,
            workspace TEXT NOT NULL, vcs TEXT NOT NULL, artifacts TEXT NOT NULL, receipt TEXT NOT NULL,
            dedup TEXT, UNIQUE(project_id,dedup))""")
        self.db._x("CREATE INDEX IF NOT EXISTS journal_repo ON project_journal(root, head, seq)")
        self.db._x("CREATE INDEX IF NOT EXISTS journal_project ON project_journal(project_id, seq)")

    def index(self, root="", head=""):
        if not isinstance(root, str) or not isinstance(head, str):
            return {"error": "仓库和提交必须为字符串"}
        rows = self.db._all("""SELECT p.project_id,title,status,cwd,
                MAX(updated_at,COALESCE((SELECT MAX(at) FROM project_journal j
                    WHERE j.project_id=p.project_id),0)) AS updated_at
            FROM collab_projects p WHERE (?='' AND ?='') OR EXISTS(
                SELECT 1 FROM project_journal e WHERE e.project_id=p.project_id
                AND (?='' OR e.root=?) AND (?='' OR e.head=?))
            ORDER BY updated_at DESC""", (root, head, root, root, head, head))
        return {"projects": rows}

    def add(self, project, kind, summary, reason="", *, actor="agenthub", role="", call_id="",
            files=None, dedup=None, manual=False, report=False):
        pid = project["project_id"]
        if dedup and self.db._one("SELECT 1 FROM project_journal WHERE project_id=? AND dedup=?", (pid, dedup)):
            return
        ctx = evidence.context(project["cwd"])
        artifacts = _capture(project["cwd"], files or [], manual)
        receipt = {}
        if report:
            receipt = _capture(self.data, [f"calls/{call_id}.md"], False)[0]
        self.db._x("""INSERT OR IGNORE INTO project_journal
            (project_id,kind,role,call_id,summary,reason,actor,at,root,head,workspace,vcs,artifacts,receipt,dedup)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (pid, kind, role, call_id, summary[:1500], reason[:1000], actor, time.time(), ctx["root"],
             ctx["head"], ctx["workspace"], ctx["kind"], _json(artifacts), _json(receipt), dedup))

    def append(self, project, kind, summary, reason="", artifacts=None, caller_id=None):
        if not project:
            return {"error": "未知项目"}
        if caller_id is not None and (not caller_id or caller_id != project["caller_id"]):
            return {"error": "只有项目发起者能追加交接记录"}
        if kind not in ("decision", "handoff"):
            return {"error": "只能追加决策或交接摘要"}
        if not isinstance(summary, str) or not summary.strip() or len(summary) > 1500:
            return {"error": "摘要不能为空且最多 1500 字"}
        if not isinstance(reason, str) or len(reason) > 1000 or (kind == "decision" and not reason.strip()):
            return {"error": "决策必须附理由，理由最多 1000 字"}
        try:
            self.add(project, kind, summary.strip(), reason.strip(), actor=caller_id or "console",
                     files=paths([] if artifacts is None else artifacts), manual=True)
        except (ValueError, OSError) as exc:
            return {"error": str(exc)}
        return {"ok": True, "project_id": project["project_id"]}

    def delivery(self, project, r):
        review = bool(r["review_of"])
        identity = r["call_id"] + ":" + r["name"] + ":" + r["verdict"]
        reason = ""
        if review:
            reason = f"{r['review_of']} · {r['verdict'] or r['status']}"
            history = r.get("review_history") or []
            if history:
                reason += "\n" + history[-1]["feedback"]
        elif r.get("feedback"):
            reason = r["feedback"]
        self.add(project, "review" if review else "delivery", r.get("summary") or r["status"], reason,
                 actor=r["sub_agent_id"] or r["name"], role=r["name"], call_id=r["call_id"],
                 files=r.get("artifacts"), dedup=identity, report=True)

    def read(self, project, roles):
        if not project:
            return {"error": "未知项目"}
        ctx = evidence.context(project["cwd"])
        pid = project["project_id"]
        entries = self.db._all("SELECT * FROM project_journal WHERE project_id=? ORDER BY seq DESC", (pid,))
        current, observed = {}, []
        for e in entries:
            e.pop("dedup")
            state = "current"
            if ctx["kind"] == "unavailable" or e["vcs"] == "unavailable":
                state = "unverified"
            elif (e["root"], e["head"], e["workspace"], e["vcs"]) != (
                    ctx["root"], ctx["head"], ctx["workspace"], ctx["kind"]):
                state = "stale"
            files = json.loads(e["artifacts"])
            e["artifacts"] = [dict(f, state=_check(project["cwd"], f, observed)) for f in files]
            receipt = json.loads(e.pop("receipt"))
            checks = [f["state"] for f in e["artifacts"]]
            if receipt:
                e["receipt_state"] = _check(self.data, receipt, observed)
                checks.append(e["receipt_state"])
                call = self.db.call(e["call_id"]) or {}
                e["decision"] = call.get("decision", "pending")
                if e["decision"] in ("changes", "rejected") or call.get("status") != "done":
                    checks.append("unverified")
            role = roles.get(e["role"])
            if role and role["write"] and not files:
                checks.append("unverified")
            e["state"] = next((s for s in ("missing","stale","unverified") if s in [state, *checks]), "current")
            if role and e["call_id"] == role["call_id"]:
                current.setdefault(e["role"], e)
        handoff = next((e for e in entries if e["kind"] == "handoff"), None)
        if handoff and handoff["actor"] == "agenthub" and handoff["state"] == "current":
            handoff["state"] = next((e["state"] for e in current.values()
                                     if e["state"] != "current"), "current")
        summary = handoff["summary"] if handoff else " · ".join(
            f"{r['name']} {r['status']} {r['summary'][:120]}" for r in roles.values())
        recovery = None
        if project["status"] == "interrupted":
            recovery = self._recovery(project, roles, ctx, entries, current, observed)
        return dict(project_id=pid, title=project["title"], status=project["status"], cwd=project["cwd"],
                    context=ctx, entries=entries, summary=summary, recovery=recovery)

    def _recovery(self, project, roles, ctx, entries, current, observed):
        start = next((e for e in entries if e["kind"] == "start"), None)
        issues, invalid = [], set()
        blocked = ctx["kind"] == "unavailable"
        if blocked:
            issues.append("工作目录或仓库状态不可用")
        if not start or start["state"] != "current":
            issues.append("项目基线缺失或版本已改变")
        if start and (start["root"], start["workspace"]) != (ctx["root"], ctx["workspace"]):
            blocked = True
            issues.append("仓库或工作区身份改变，请另建项目")
        for r in roles.values():
            name = r["name"]
            if r.get("review_block") or r["status"] == "need_human":
                blocked = True
                issues.append(f"{name} 未放行")
            if r["status"] != "done":
                continue
            e = current.get(name)
            state = e["state"] if e else "unverified"
            if state != "current":
                invalid.add(name)
                issues.append(f"{name} 的交付证据未通过核对 ({state})")
        # 任一旧证据失效时，把依赖该证据的已完成节点也列入重派范围。
        while True:
            affected = {n for n, r in roles.items() if r["status"] == "done"
                        and invalid.intersection(r["depends_on"])}
            if affected <= invalid:
                break
            invalid.update(affected)
        rerun = [n for n, r in roles.items() if r["status"] != "done" or n in invalid]
        keep = [n for n in roles if n not in rerun]
        for n in rerun:
            r = roles[n]
            if "review_history" in r and r["attempts"] >= 2:
                blocked = True
                issues.append(f"{n} 已用完两轮审查，请另建项目")
        used, missing = scheduling.usage(roles)
        calls = []
        for r in roles.values():
            if r["status"] == "interrupted" and "_attempt_base" in r:
                call = self.db.call(r["call_id"]) or {}
                tokens = call.get("tokens")
                used += max(0, r["_attempt_base"] + (tokens or 0) - r["tokens"])
                missing += int(tokens is None or call.get("status") == "interrupted" or
                               bool(self.hub._call_extras(call).get("tokens_partial")))
                calls.append((r["call_id"], call.get("status"), tokens))
        plan = project.get("plan", {})
        budget = plan.get("token_budget", 0)
        if budget and rerun and (budget-used < plan["estimate"] or missing > plan.get("ack_missing", 0)):
            issues.append("剩余预算不足或用量不全，恢复后先暂停派发")
        signature = [project["updated_at"], ctx, calls, keep, rerun, used, missing, observed,
                     [(e["seq"], e["state"], e.get("decision")) for e in entries]]
        revision = hashlib.sha256(_json(signature).encode()).hexdigest()
        safe = not blocked and not invalid and bool(start) and start["state"] == "current"
        return dict(keep=keep, rerun=rerun, issues=issues, can_resume=safe,
                    can_redispatch=not blocked and not safe and bool(rerun), revision=revision,
                    tokens_used=used, token_budget=budget, missing_tokens=missing)
