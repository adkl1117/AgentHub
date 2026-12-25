"""SQLite 存储。

持久保存 agent 状态、调用与验收、工单和沟通元数据。
消息正文只在信箱里暂存，收件人读走后立即删除；子 agent 的完整输出取走一次后也会清空。
"""
from __future__ import annotations

import secrets
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from . import quality

SCHEMA = """
CREATE TABLE IF NOT EXISTS agents (
    id TEXT PRIMARY KEY,
    platform TEXT NOT NULL,
    role TEXT NOT NULL,              -- main | sub
    responsibility TEXT NOT NULL,
    status TEXT NOT NULL,            -- working | waiting | idle | done | failed | expired
    note TEXT NOT NULL DEFAULT '',
    parent_id TEXT,
    depth INTEGER NOT NULL DEFAULT 0,
    started_at REAL NOT NULL,
    last_seen REAL NOT NULL,
    ended_at REAL,
    summary TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS calls (
    id TEXT PRIMARY KEY,
    caller_id TEXT NOT NULL,
    callee_id TEXT NOT NULL,
    platform TEXT NOT NULL,
    responsibility TEXT NOT NULL,
    status TEXT NOT NULL,            -- running | done | failed | timeout | interrupted | waiting_for_parent
    summary TEXT NOT NULL DEFAULT '',
    output TEXT,                     -- 子 agent 完整输出，取走一次后清空
    tokens INTEGER,                  -- 本次调用消耗的 token（拿不到为 NULL）
    started_at REAL NOT NULL,
    ended_at REAL
);
CREATE TABLE IF NOT EXISTS write_grants (
    id TEXT PRIMARY KEY,
    platform TEXT NOT NULL,          -- 平台名，或 * 表示所有平台
    path TEXT NOT NULL,              -- 规范化后的绝对路径，这个目录下的写入自动放行
    expires_at REAL NOT NULL,
    created_at REAL NOT NULL,
    created_by TEXT NOT NULL DEFAULT 'console',
    revoked_at REAL
);
CREATE TABLE IF NOT EXISTS call_acceptances (
    seq INTEGER PRIMARY KEY,
    call_id TEXT NOT NULL REFERENCES calls(id),
    decision TEXT NOT NULL CHECK(decision IN ('accepted','changes','rejected')),
    note TEXT NOT NULL,
    actor TEXT NOT NULL,
    at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_acceptance_call ON call_acceptances(call_id, seq);
CREATE TABLE IF NOT EXISTS call_reworks (
    call_id TEXT PRIMARY KEY REFERENCES calls(id),
    prior_call_id TEXT NOT NULL REFERENCES calls(id),
    depth INTEGER NOT NULL CHECK(depth>0)
);
CREATE INDEX IF NOT EXISTS idx_rework_prior ON call_reworks(prior_call_id);
CREATE TABLE IF NOT EXISTS comms (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at REAL NOT NULL,
    from_id TEXT NOT NULL,
    to_id TEXT NOT NULL,
    kind TEXT NOT NULL,              -- message | call | result
    chars INTEGER NOT NULL DEFAULT 0,
    call_id TEXT                     -- call/result 对应的调用
);
CREATE TABLE IF NOT EXISTS mailbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    to_id TEXT NOT NULL,
    from_id TEXT NOT NULL,
    text TEXT NOT NULL,
    at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS tickets (
    trace_id TEXT PRIMARY KEY,
    source TEXT NOT NULL,            -- manual | script | agent | schedule
    kind TEXT NOT NULL,              -- issue | bug | change | patrol ...
    project TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    rule_id TEXT NOT NULL DEFAULT '',
    skill TEXT NOT NULL DEFAULT '',
    mode TEXT NOT NULL DEFAULT 'readonly',   -- readonly | pr
    status TEXT NOT NULL,            -- queued | running | done | need_human | failed | closed
    stage TEXT NOT NULL DEFAULT 'triage',    -- triage | code | check | review | fix | merge
    reason TEXT NOT NULL DEFAULT '',
    priority INTEGER NOT NULL DEFAULT 5,
    dup_count INTEGER NOT NULL DEFAULT 1,
    attempts INTEGER NOT NULL DEFAULT 0,     -- 当前阶段失败重派的次数
    fix_rounds INTEGER NOT NULL DEFAULT 0,   -- 退回修改的轮数
    runs INTEGER NOT NULL DEFAULT 0,         -- 一共派了几次 agent
    tokens INTEGER NOT NULL DEFAULT 0,
    author_platform TEXT NOT NULL DEFAULT '',
    branch TEXT NOT NULL DEFAULT '',
    worktree TEXT NOT NULL DEFAULT '',
    base TEXT NOT NULL DEFAULT '',
    chain INTEGER NOT NULL DEFAULT 0,        -- 由 agent 上报的事件链深度
    payload TEXT,                    -- 事件正文，用完即删
    feedback TEXT,                   -- 交给下一阶段的意见，用完即删
    summary TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    ended_at REAL
);
CREATE TABLE IF NOT EXISTS trace_steps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trace_id TEXT NOT NULL,
    at REAL NOT NULL,
    kind TEXT NOT NULL,              -- event | run | commit | check | review | state
    stage TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT '',
    platform TEXT NOT NULL DEFAULT '',
    agent_id TEXT NOT NULL DEFAULT '',
    call_id TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    ref TEXT NOT NULL DEFAULT ''     -- 日志路径、分支名等
);
CREATE TABLE IF NOT EXISTS ops (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project TEXT NOT NULL,
    kind TEXT NOT NULL,              -- release | push
    at REAL NOT NULL,
    status TEXT NOT NULL,            -- ok | failed
    ref TEXT NOT NULL DEFAULT '',    -- tag 名或提交
    summary TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS schedule_runs (
    id TEXT PRIMARY KEY,
    last_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_mailbox_to ON mailbox(to_id);
CREATE INDEX IF NOT EXISTS idx_tickets_fp ON tickets(fingerprint, created_at);
CREATE INDEX IF NOT EXISTS idx_tickets_status ON tickets(status, priority, created_at);
CREATE INDEX IF NOT EXISTS idx_steps_trace ON trace_steps(trace_id, id);
CREATE INDEX IF NOT EXISTS idx_calls_started ON calls(started_at);
CREATE INDEX IF NOT EXISTS idx_comms_at ON comms(at);
"""

ACTIVE = ("working", "waiting", "idle")

# 调用表后加的列（老数据库自动补上）
CALL_MIGRATIONS = {
    "team": "TEXT",
    "question": "TEXT",       # 子 agent 向上级提的问题（waiting_for_parent 时有值）
    "asked_at": "REAL",       # 提问时间，用来判断上级是否太久没答复
    "resumed_from": "TEXT",   # 跨调用续跑来源，CLI 换了 id 也不能从此处分叉
    "session_id": "TEXT",     # 命令行子 agent 的会话 id，用来 resume 续跑
    "session_tokens": "INTEGER",  # 本会话最近一次有效的累计用量
    "session_tokens_base": "INTEGER NOT NULL DEFAULT 0",  # 本次调用开始前的会话用量
    "cwd": "TEXT",            # 续跑要用的工作目录和写权限（不依赖内存里的任务正文）
    "write_flag": "INTEGER",
    "write_decision": "TEXT", # 写权限审批结果：allow|readonly|deny|timeout
    "write_paths": "TEXT",    # 写入范围（规范化路径的 JSON 列表），进行中的调用据此判断冲突
    "scope_violations": "TEXT",  # 越界改动的文件（JSON 列表）
    "scope_report": "TEXT",  # 受保护目录检查摘要（JSON）
    "scope_check": "TEXT",    # ok | violations | shared(N) | skipped(非 git 仓库)
    "model": "TEXT",          # 实际（或请求的/默认的）模型
    "model_req": "TEXT",      # 请求的模型，续跑时沿用
    "effort": "TEXT",
    "effort_source": "TEXT",  # reported | requested | default | ignored
    "model_source": "TEXT",   # reported | requested | default
    "encoding_issues": "TEXT",  # 编码可疑的文件（JSON 列表）
    "timeout_s": "REAL",      # 原调用的超时，续跑沿用
    "tokens_source": "TEXT",  # parsed | self_reported | prior_session | not_started
    "tokens_partial": "INTEGER NOT NULL DEFAULT 0",  # 轮次或小队用量缺失，tokens 仅为已知部分
}

# 第 3、4 期给 tickets 加的列（老数据库自动补上）
TICKET_MIGRATIONS = {
    "merge_commit": "TEXT NOT NULL DEFAULT ''",   # 合并进主分支后的提交
    "bonus_runs": "INTEGER NOT NULL DEFAULT 0",   # 你点「重试」时额外放宽的派单次数
    "bonus_tokens": "INTEGER NOT NULL DEFAULT 0", # 你点「重试」时额外放宽的 token 预算
    "avoid_platform": "TEXT NOT NULL DEFAULT ''", # 你要求换人时避开的平台
    "last_platform": "TEXT NOT NULL DEFAULT ''",  # 最近一次派单用的平台
    "current_agent": "TEXT NOT NULL DEFAULT ''",  # 正在处理的人：「平台|agent_id」，没人在处理时为空
    "current_since": "REAL",                      # 当前处理人从什么时候开始
    "assignee": "TEXT NOT NULL DEFAULT ''",       # 事件里指定的写代码平台（跨 agent 分工用）
}


def new_id(prefix: str) -> str:
    return f"{prefix}-{secrets.token_hex(3)}"


class Store:
    def __init__(self, path: Path | str):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            self._db.executescript(SCHEMA)
            cols = {r[1] for r in self._db.execute("PRAGMA table_info(comms)")}
            if "call_id" not in cols:
                self._db.execute("ALTER TABLE comms ADD COLUMN call_id TEXT")
            cols = {r[1] for r in self._db.execute("PRAGMA table_info(calls)")}
            if "tokens" not in cols:
                self._db.execute("ALTER TABLE calls ADD COLUMN tokens INTEGER")
            if "output_path" not in cols:
                self._db.execute("ALTER TABLE calls ADD COLUMN output_path TEXT")
            for col, ddl in CALL_MIGRATIONS.items():
                if col not in cols:
                    self._db.execute(f"ALTER TABLE calls ADD COLUMN {col} {ddl}")
            if "tokens_partial" not in cols:
                self._db.execute("""UPDATE calls SET tokens=0, tokens_source='not_started'
                    WHERE status='failed' AND write_decision IN ('deny','timeout')
                    AND write_flag IS NULL AND tokens IS NULL""")
                self._db.commit()
            cols = {r[1] for r in self._db.execute("PRAGMA table_info(agents)")}
            for col in ("outcome", "model", "effort", "thread_id", "team_name"):
                if col not in cols:
                    self._db.execute(f"ALTER TABLE agents ADD COLUMN {col} TEXT")
            if "tokens" not in cols:
                self._db.execute("ALTER TABLE agents ADD COLUMN tokens INTEGER")
            self._db.execute("""CREATE INDEX IF NOT EXISTS idx_team_missing ON agents(parent_id)
                                WHERE thread_id IS NOT NULL AND tokens IS NULL""")
            cols = {r[1] for r in self._db.execute("PRAGMA table_info(tickets)")}
            for col, ddl in TICKET_MIGRATIONS.items():
                if col not in cols:
                    self._db.execute(f"ALTER TABLE tickets ADD COLUMN {col} {ddl}")
            self._db.execute("PRAGMA journal_mode=WAL")

    # ---- 内部工具 ----
    def _x(self, sql: str, args: tuple = ()) -> sqlite3.Cursor:
        with self._lock:
            cur = self._db.execute(sql, args)
            self._db.commit()
            return cur

    def _all(self, sql: str, args: tuple = ()) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self._db.execute(sql, args).fetchall()]

    def _one(self, sql: str, args: tuple = ()) -> dict[str, Any] | None:
        rows = self._all(sql, args)
        return rows[0] if rows else None

    # ---- agents ----
    def register(self, platform: str, responsibility: str, role: str = "main",
                 parent_id: str | None = None, agent_id: str | None = None,
                 status: str = "working", model: str = "", effort: str = "") -> dict[str, Any]:
        depth = 0
        if parent_id:
            parent = self.agent(parent_id)
            depth = (parent["depth"] + 1) if parent else 1
        now = time.time()
        aid = agent_id or new_id(platform.split("-")[0])
        self._x(
            """INSERT INTO agents(id, platform, role, responsibility, status, parent_id, depth,
                                  started_at, last_seen, model, effort)
               VALUES(?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET responsibility=excluded.responsibility,
                   status=excluded.status, last_seen=excluded.last_seen, ended_at=NULL,
                   model=COALESCE(NULLIF(excluded.model, ''), agents.model),
                   effort=COALESCE(NULLIF(excluded.effort, ''), agents.effort)""",
            (aid, platform, role, responsibility, status, parent_id, depth, now, now, model, effort),
        )
        return self.agent(aid)  # type: ignore[return-value]

    def agent(self, agent_id: str) -> dict[str, Any] | None:
        return self._one("SELECT * FROM agents WHERE id=?", (agent_id,))

    def team_members(self, parent_id: str) -> list[dict]:
        return self._all("SELECT * FROM agents WHERE parent_id=? AND thread_id IS NOT NULL ORDER BY started_at",
                         (parent_id,))

    def close_team(self, parent_id: str, status: str) -> None:
        now = time.time()
        self._x("""UPDATE agents SET status=?, ended_at=?, last_seen=? WHERE parent_id=?
                   AND thread_id IS NOT NULL AND status='working'""", (status, now, now, parent_id))

    def touch(self, agent_id: str) -> None:
        self._x("UPDATE agents SET last_seen=? WHERE id=?", (time.time(), agent_id))

    def set_status(self, agent_id: str, status: str, note: str | None = None,
                   responsibility: str | None = None, summary: str | None = None,
                   model: str = "", effort: str = "") -> None:
        now = time.time()
        sets, args = ["status=?", "last_seen=?"], [status, now]
        if note is not None:
            sets.append("note=?"); args.append(note)
        if responsibility:
            sets.append("responsibility=?"); args.append(responsibility)
        if summary is not None:
            sets.append("summary=?"); args.append(summary)
        if model:
            sets.append("model=?")
            args.append(model)
        if effort:
            sets.append("effort=?")
            args.append(effort)
        sets.append("ended_at=?"); args.append(now if status in ("done", "failed") else None)
        args.append(agent_id)
        self._x(f"UPDATE agents SET {', '.join(sets)} WHERE id=?", tuple(args))

    def agents(self, active_only: bool = True, stale_after: float = 1800) -> list[dict[str, Any]]:
        rows = self._all("SELECT * FROM agents ORDER BY started_at DESC LIMIT 500")
        now = time.time()
        out = []
        for r in rows:
            r["active"] = r["status"] in ACTIVE and now - r["last_seen"] < stale_after
            if active_only and not r["active"]:
                continue
            out.append(r)
        return out

    def expire_stale(self, hours: float) -> int:
        """把超过 hours 小时没动静、且没有进行中调用（作为调用方或被调用方）的在岗 agent 标为 expired。"""
        now = time.time()
        marks = ",".join("?" * len(ACTIVE))
        rows = self._all(
            f"""SELECT id FROM agents WHERE status IN ({marks}) AND last_seen < ?
                AND NOT EXISTS (SELECT 1 FROM calls WHERE status IN ('running','waiting_for_parent')
                                AND (caller_id=agents.id OR callee_id=agents.id))""",
            (*ACTIVE, now - hours * 3600))
        note = f"超过 {hours:g} 小时无活动，已标记过期"
        for r in rows:
            self._x("UPDATE agents SET status='expired', note=?, ended_at=? WHERE id=?", (note, now, r["id"]))
        return len(rows)

    TERMINAL_CALLS = ("done", "failed", "timeout", "interrupted", "cancelled")

    def costs(self, days: float = 7) -> dict[str, Any]:
        """按平台、平台+模型汇总近 days 天的终态调用：次数、成败、tokens、耗时。"""
        since = time.time() - days * 86400
        marks = ",".join("?" * len(self.TERMINAL_CALLS))
        rows = self._all(
            f"""SELECT platform, model, status, tokens, tokens_source, started_at, ended_at,
                       {quality.PARTIAL} AS incomplete FROM calls
                WHERE status IN ({marks}) AND started_at >= ?""", (*self.TERMINAL_CALLS, since))

        def agg(keyf):
            groups: dict[Any, dict[str, Any]] = {}
            for r in rows:
                g = groups.setdefault(keyf(r), {"calls": 0, "ok": 0, "failed": 0, "tokens_total": 0,
                                                "_tok_n": 0, "calls_without_tokens": 0, "partial_calls": 0,
                                                "_partial_tokens": 0,
                                                "self_reported_calls": 0, "total_sec": 0.0, "_dur_n": 0})
                g["calls"] += 1
                g["ok" if r["status"] == "done" else "failed"] += 1
                if r["tokens"] is None:
                    g["calls_without_tokens"] += 1
                else:
                    g["tokens_total"] += r["tokens"]
                    if r["incomplete"]:
                        g["partial_calls"] += 1
                        g["_partial_tokens"] += r["tokens"]
                    else:
                        g["_tok_n"] += 1
                    if r["tokens_source"] == "self_reported":
                        g["self_reported_calls"] += 1
                if r["ended_at"]:
                    g["total_sec"] += max(0.0, r["ended_at"] - r["started_at"]); g["_dur_n"] += 1
            out = []
            for k, g in sorted(groups.items(), key=lambda kv: -kv[1]["calls"]):
                tn, dn = g.pop("_tok_n"), g.pop("_dur_n")
                complete = g["tokens_total"] - g.pop("_partial_tokens")
                g["tokens_avg"] = round(complete / tn) if tn else None
                g["avg_sec"] = round(g["total_sec"] / dn, 1) if dn else None
                g["total_sec"] = round(g["total_sec"], 1)
                out.append((k, g))
            return out

        return {"days": days,
                "note": "只统计终态调用；failed 含 failed/timeout/interrupted/cancelled；"
                        "tokens 总计包含已知部分，平均值只算数据完整的调用。partial_calls 是用量不全的次数，"
                        "self_reported_calls 是子 agent 自报的次数",
                "by_platform": [{"platform": k, **g} for k, g in agg(lambda r: r["platform"])],
                "by_model": [{"platform": k[0], "model": k[1], **g}
                             for k, g in agg(lambda r: (r["platform"], r["model"] or "(未知)"))]}

    # ---- mailbox / comms ----
    def log_comm(self, from_id: str, to_id: str, kind: str, chars: int = 0,
                 call_id: str | None = None) -> None:
        self._x("INSERT INTO comms(at, from_id, to_id, kind, chars, call_id) VALUES(?,?,?,?,?,?)",
                (time.time(), from_id, to_id, kind, chars, call_id))

    def send(self, from_id: str, to_id: str, text: str, call_id: str | None = None) -> None:
        self._x("INSERT INTO mailbox(to_id, from_id, text, at) VALUES(?,?,?,?)",
                (to_id, from_id, text, time.time()))
        self.log_comm(from_id, to_id, "message", len(text), call_id)
        self.touch(from_id)

    def take_inbox(self, agent_id: str, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock:
            rows = [dict(r) for r in self._db.execute(
                "SELECT id, from_id, text, at FROM mailbox WHERE to_id=? ORDER BY id LIMIT ?",
                (agent_id, limit)).fetchall()]
            if rows:
                self._db.execute(
                    f"DELETE FROM mailbox WHERE id IN ({','.join('?' * len(rows))})",
                    tuple(r["id"] for r in rows))
            self._db.execute("UPDATE agents SET last_seen=? WHERE id=?", (time.time(), agent_id))
            self._db.commit()
        return rows

    def pending_count(self, agent_id: str) -> int:
        row = self._one("SELECT COUNT(*) AS n FROM mailbox WHERE to_id=?", (agent_id,))
        return row["n"] if row else 0

    def comms(self, limit: int = 100) -> list[dict[str, Any]]:
        """沟通记录（新到旧），附带调用的职责/摘要，供前端画成对话。"""
        return self._all(
            """SELECT m.id, m.at, m.from_id, m.to_id, m.kind, m.chars, m.call_id,
                      c.responsibility, c.summary, c.status AS call_status,
                      c.model, c.model_source, c.effort, c.effort_source
               FROM comms m LEFT JOIN calls c ON c.id = m.call_id
               ORDER BY m.id DESC LIMIT ?""", (limit,))

    # ---- calls ----
    def session_available(self, c: dict) -> bool:
        # rowid 按登记顺序排列，同一时刻登记也能区分先后。
        return not self._one("""SELECT 1 FROM calls WHERE resumed_from=? OR
            (session_id=? AND (status IN ('running','waiting_for_parent')
             OR rowid > (SELECT rowid FROM calls WHERE id=?))) LIMIT 1""",
            (c["id"], c["session_id"], c["id"]))

    def start_call(self, caller_id: str, callee_id: str, platform: str,
                   responsibility: str, resume: dict | None = None) -> str:
        cid = new_id("call")
        old = resume or {}
        self._x("""INSERT INTO calls(id, caller_id, callee_id, platform, responsibility, status,
                                     started_at, resumed_from, session_id, session_tokens_base, session_tokens)
                   VALUES(?,?,?,?,?, 'running', ?,?,?,?,?)""",
                (cid, caller_id, callee_id, platform, responsibility, time.time(), old.get("id"),
                 old.get("session_id"), old.get("session_tokens") or 0, old.get("session_tokens")))
        self.log_comm(caller_id, callee_id, "call", call_id=cid)
        return cid

    def finish_call(self, call_id: str, status: str, summary: str, output: str,
                    tokens: int | None = None) -> None:
        # 有 token 数且之前没标过来源（例如自报）的，记为命令行解析得到
        self._x("""UPDATE calls SET status=?, summary=?, output=?, tokens=?, ended_at=?,
                   tokens_source=CASE WHEN ? IS NULL THEN tokens_source
                                      WHEN tokens_source IS NULL THEN 'parsed' ELSE tokens_source END
                   WHERE id=?""",
                (status, summary, output, tokens, time.time(), tokens, call_id))
        c = self.call(call_id)
        if c:
            self.log_comm(c["callee_id"], c["caller_id"], "result", len(output), call_id=call_id)

    CALL_FIELDS = {"status", "question", "asked_at", "session_id", "cwd", "write_flag", "timeout_s", "write_decision",
                   "write_paths", "scope_violations", "scope_check", "scope_report",
                   "model", "model_req", "effort", "effort_source", "model_source", "encoding_issues",
                   "output", "tokens", "tokens_source", "tokens_partial", "team", "session_tokens",
                   "session_tokens_base", "resumed_from"}

    def update_call(self, call_id: str, **f: Any) -> None:
        bad = set(f) - self.CALL_FIELDS
        if bad:
            raise ValueError(f"unknown call fields {bad}")
        sets = ", ".join(f"{k}=?" for k in f)
        self._x(f"UPDATE calls SET {sets} WHERE id=?", (*f.values(), call_id))

    def active_call_of(self, callee_id: str) -> dict[str, Any] | None:
        """某个子 agent 名下进行中（running 或等上级答复）的调用。"""
        return self._one("""SELECT * FROM calls WHERE callee_id=?
                            AND status IN ('running','waiting_for_parent')
                            ORDER BY started_at DESC LIMIT 1""", (callee_id,))

    def waiting_calls(self) -> list[dict[str, Any]]:
        return self._all("SELECT * FROM calls WHERE status='waiting_for_parent'")

    def set_output_path(self, call_id: str, path: str) -> None:
        self._x("UPDATE calls SET output_path=? WHERE id=?", (path, call_id))

    def interrupt_running(self, summary: str) -> list[dict[str, Any]]:
        """服务重启时，把还停在 running 的调用标成 interrupted，返回这些调用。"""
        rows = self._all("SELECT * FROM calls WHERE status='running'")
        for c in rows:
            self._x("""UPDATE calls SET status='interrupted', summary=?, output=?, ended_at=?
                       WHERE id=?""", (summary, summary, time.time(), c["id"]))
        return rows

    def interrupted_call_of(self, callee_id: str) -> dict[str, Any] | None:
        """某个子 agent 名下被重启中断的调用（迟到的 hub_done 用）。"""
        return self._one("""SELECT * FROM calls WHERE callee_id=? AND status='interrupted'
                            ORDER BY started_at DESC LIMIT 1""", (callee_id,))

    def call(self, call_id: str) -> dict[str, Any] | None:
        return self._one(f"SELECT calls.*, {quality.FIELDS} FROM calls {quality.JOINS} WHERE id=?", (call_id,))

    def record_acceptance(self, call_id: str, decision: str, note: str = "", by: str = "console") -> dict:
        """只对已完成的交付验收，修正决定时追加记录，重复提交保持幂等。"""
        if not all(isinstance(s, str) for s in (call_id, decision, note, by)):
            return {"error": "验收参数必须为字符串"}
        note, by = note.strip(), by.strip()
        if decision not in ("accepted", "changes", "rejected"):
            return {"error": "验收决定须为 accepted、changes 或 rejected"}
        if decision != "accepted" and not note:
            return {"error": "退回或拒绝必须说明原因"}
        if not by or len(by) > 200 or len(note) > 1000:
            return {"error": "验收人不能为空且最多 200 字，说明最多 1000 字"}
        with self._lock, self._db:
            # 在同一条写语句内检查状态及最新决定，多个连接同时提交不会重复记账。
            self._db.execute("""INSERT INTO call_acceptances(call_id, decision, note, actor, at)
                SELECT id, ?, ?, ?, ? FROM calls WHERE id=? AND status='done'
                AND NOT EXISTS (SELECT 1 FROM call_acceptances
                    WHERE seq=(SELECT MAX(seq) FROM call_acceptances WHERE call_id=calls.id)
                    AND decision=? AND note=? AND actor=?)""",
                (decision, note, by, time.time(), call_id, decision, note, by))
            row = self._db.execute("""SELECT call_id, decision, note, actor AS 'by', at
                FROM call_acceptances JOIN calls ON calls.id=call_id
                WHERE call_id=? AND calls.status='done' ORDER BY seq DESC LIMIT 1""", (call_id,)).fetchone()
            return {"ok": True, **dict(row)} if row else {"error": "未知调用或调用未正常完成"}

    def acceptance_history(self, call_id: str) -> dict:
        if not isinstance(call_id, str) or not self._one("SELECT 1 FROM calls WHERE id=?", (call_id,)):
            return {"error": "未知调用"}
        rows = self._all("""SELECT decision, note, actor AS 'by', at FROM call_acceptances
                            WHERE call_id=? ORDER BY seq""", (call_id,))
        return {"call_id": call_id, "history": rows}

    def link_rework(self, call_id: str, prior_call_id: str) -> dict:
        """返工关系由上级明确记录。续跑可以用于新工作，不能从 resumed_from 自动推断。"""
        if not isinstance(call_id, str) or not isinstance(prior_call_id, str):
            return {"error": "调用编号必须为字符串"}
        with self._lock, self._db:
            # 仅从旧调用指向新调用。禁止事后改挂已有子链，保证深度和首次通过率稳定。
            self._db.execute("""INSERT INTO call_reworks(call_id, prior_call_id, depth)
                SELECT child.id, parent.id, COALESCE(r.depth,0)+1 FROM calls child
                JOIN calls parent ON parent.caller_id=child.caller_id AND parent.rowid<child.rowid
                LEFT JOIN call_reworks r ON r.call_id=parent.id
                WHERE child.id=? AND parent.id=? AND parent.status='done'
                AND NOT EXISTS (SELECT 1 FROM call_reworks WHERE prior_call_id=child.id)
                ON CONFLICT(call_id) DO NOTHING""", (call_id, prior_call_id))
            row = self._db.execute("""SELECT call_id, prior_call_id, depth AS reworks FROM call_reworks
                                      WHERE call_id=? AND prior_call_id=?""", (call_id, prior_call_id)).fetchone()
            return {"ok": True, **dict(row)} if row else {"error": "返工需同一发起者、较早的已完成调用且不能改挂"}

    def quality(self, days: float = 30) -> dict:
        return quality.report(self, days)

    def take_output(self, call_id: str) -> str | None:
        c = self.call(call_id)
        if not c or c["output"] is None:
            return None
        self._x("UPDATE calls SET output=NULL WHERE id=?", (call_id,))
        return c["output"]

    def token_totals(self, since: float) -> dict[str, int]:
        rows = self._all("""SELECT platform, SUM(tokens) AS n FROM calls
                            WHERE tokens IS NOT NULL AND started_at >= ? GROUP BY platform""", (since,))
        return {r["platform"]: int(r["n"]) for r in rows}

    def calls(self, limit: int = 200) -> list[dict[str, Any]]:
        return self._all(
            """SELECT id, caller_id, callee_id, platform, responsibility, status, summary,
                      tokens, tokens_partial, model, model_source, effort, effort_source, started_at, ended_at
               FROM calls ORDER BY started_at DESC LIMIT ?""",
            (limit,))

    def overlapping_writes(self, call_id: str, start: float, end: float) -> list[dict[str, Any]]:
        """含先结束的并行写调用，排除未获写权限的请求。"""
        return self._all("""SELECT write_paths FROM calls WHERE id != ? AND write_paths IS NOT NULL
                            AND write_flag=1 AND started_at <= ? AND (ended_at IS NULL OR ended_at >= ?)""",
                         (call_id, end, start))

    def active_scopes(self) -> list[dict[str, Any]]:
        """进行中（含等审批、等上级答复）且持有写入范围的调用。"""
        return self._all("""SELECT id, platform, responsibility, write_paths FROM calls
                            WHERE status IN ('running','waiting_for_parent') AND write_paths IS NOT NULL""")

    # ---- 写入授权 ----
    def add_grant(self, platform: str, path: str, expires_at: float, created_by: str = "console") -> str:
        gid = new_id("grant")
        self._x("""INSERT INTO write_grants(id, platform, path, expires_at, created_at, created_by)
                   VALUES(?,?,?,?,?,?)""", (gid, platform, path, expires_at, time.time(), created_by))
        return gid

    def grants(self) -> list[dict[str, Any]]:
        """有效授权（未过期、未撤销）。"""
        return self._all("""SELECT * FROM write_grants WHERE revoked_at IS NULL AND expires_at>?
                            ORDER BY created_at DESC""", (time.time(),))

    def revoke_grant(self, grant_id: str) -> bool:
        return self._x("UPDATE write_grants SET revoked_at=? WHERE id=? AND revoked_at IS NULL",
                       (time.time(), grant_id)).rowcount > 0

    def calls_list(self, caller_id: str = "", statuses: tuple = (), limit: int = 20) -> list[dict[str, Any]]:
        where, args = [], []
        if caller_id:
            where.append("caller_id=?"); args.append(caller_id)
        if statuses:
            where.append(f"status IN ({','.join('?' * len(statuses))})"); args.extend(statuses)
        sql = ("SELECT id, caller_id, callee_id, platform, responsibility, status, question, tokens, "
               "tokens_partial, tokens_source, team, "
               "write_decision, scope_violations, scope_check, scope_report, model, effort, effort_source, model_source, "
               f"encoding_issues, started_at, ended_at, {quality.FIELDS} FROM calls {quality.JOINS}"
               + (" WHERE " + " AND ".join(where) if where else "")
               + " ORDER BY started_at DESC LIMIT ?")
        return self._all(sql, tuple(args) + (limit,))

    # ---- agent 回执 ----
    def set_outcome(self, agent_id: str, outcome: str) -> None:
        self._x("UPDATE agents SET outcome=? WHERE id=?", (outcome, agent_id))

    # ---- tickets（自动化工单）----
    TICKET_FIELDS = {
        "status", "stage", "reason", "priority", "dup_count", "attempts", "fix_rounds", "runs",
        "tokens", "author_platform", "branch", "worktree", "base", "payload", "feedback",
        "summary", "ended_at", "rule_id", "skill", "mode",
        *TICKET_MIGRATIONS,
    }

    def create_ticket(self, **f: Any) -> dict[str, Any]:
        now = time.time()
        f.setdefault("created_at", now)
        f.setdefault("updated_at", now)
        cols = list(f)
        self._x(f"INSERT INTO tickets({','.join(cols)}) VALUES({','.join('?' * len(cols))})",
                tuple(f[c] for c in cols))
        return self.ticket(f["trace_id"])  # type: ignore[return-value]

    def ticket(self, trace_id: str) -> dict[str, Any] | None:
        return self._one("SELECT * FROM tickets WHERE trace_id=?", (trace_id,))

    def update_ticket(self, trace_id: str, **f: Any) -> None:
        bad = set(f) - self.TICKET_FIELDS
        if bad:
            raise ValueError(f"unknown ticket fields {bad}")
        f["updated_at"] = time.time()
        sets = ", ".join(f"{k}=?" for k in f)
        self._x(f"UPDATE tickets SET {sets} WHERE trace_id=?", (*f.values(), trace_id))

    def find_dup(self, fingerprint: str, since: float) -> dict[str, Any] | None:
        return self._one("""SELECT * FROM tickets WHERE fingerprint=? AND created_at>=?
                            ORDER BY created_at DESC LIMIT 1""", (fingerprint, since))

    def next_queued(self, exclude: set[str]) -> dict[str, Any] | None:
        for t in self._all("""SELECT * FROM tickets WHERE status='queued'
                              ORDER BY priority ASC, created_at ASC LIMIT 50"""):
            if t["trace_id"] not in exclude:
                return t
        return None

    def requeue_running(self) -> int:
        """服务重启时，把上次没跑完的工单放回队列。"""
        return self._x("UPDATE tickets SET status='queued' WHERE status='running'").rowcount

    def tickets(self, limit: int = 100) -> list[dict[str, Any]]:
        return self._all("""SELECT trace_id, source, kind, project, title, rule_id, skill, mode,
                                   status, stage, reason, priority, dup_count, attempts, fix_rounds,
                                   runs, tokens, author_platform, branch, summary, created_at,
                                   updated_at, ended_at, merge_commit, last_platform,
                                   current_agent, current_since, assignee
                            FROM tickets ORDER BY created_at DESC LIMIT ?""", (limit,))

    def tickets_by_status(self, status: str, limit: int = 50) -> list[dict[str, Any]]:
        return self._all("SELECT * FROM tickets WHERE status=? ORDER BY updated_at DESC LIMIT ?",
                         (status, limit))

    def ticket_by_agent(self, agent_id: str) -> dict[str, Any] | None:
        """agent 是哪张工单派出来的。"""
        return self._one("""SELECT t.* FROM trace_steps s JOIN tickets t ON t.trace_id=s.trace_id
                            WHERE s.agent_id=? ORDER BY s.id DESC LIMIT 1""", (agent_id,))

    def add_step(self, trace_id: str, kind: str, **f: Any) -> None:
        cols = ["trace_id", "at", "kind"] + list(f)
        vals = [trace_id, time.time(), kind] + [("" if v is None else v) for v in f.values()]
        self._x(f"INSERT INTO trace_steps({','.join(cols)}) VALUES({','.join('?' * len(cols))})",
                tuple(vals))

    def steps(self, trace_id: str) -> list[dict[str, Any]]:
        return self._all("""SELECT s.*, c.model, c.model_source, c.effort, c.effort_source
                            FROM trace_steps s LEFT JOIN calls c ON s.call_id=c.id
                            WHERE s.trace_id=? ORDER BY s.id""", (trace_id,))

    # ---- 定时任务 ----
    def schedule_last(self, sid: str) -> float | None:
        r = self._one("SELECT last_at FROM schedule_runs WHERE id=?", (sid,))
        return r["last_at"] if r else None

    def schedule_mark(self, sid: str, at: float) -> None:
        self._x("""INSERT INTO schedule_runs(id, last_at) VALUES(?,?)
                   ON CONFLICT(id) DO UPDATE SET last_at=excluded.last_at""", (sid, at))

    def merged_since(self, project: str, since: float) -> list[dict[str, Any]]:
        return self._all("""SELECT trace_id, title, merge_commit, ended_at FROM tickets
                            WHERE project=? AND merge_commit!='' AND status='done' AND ended_at>?
                            ORDER BY ended_at""", (project, since))

    # ---- 发布 / 推送记录 ----
    def add_op(self, project: str, kind: str, status: str, ref: str = "", summary: str = "") -> None:
        self._x("INSERT INTO ops(project, kind, at, status, ref, summary) VALUES(?,?,?,?,?,?)",
                (project, kind, time.time(), status, ref, summary))

    def ops(self, limit: int = 50) -> list[dict[str, Any]]:
        return self._all("SELECT * FROM ops ORDER BY id DESC LIMIT ?", (limit,))

    def last_op(self, project: str, kind: str) -> dict[str, Any] | None:
        return self._one("""SELECT * FROM ops WHERE project=? AND kind=? AND status='ok'
                            ORDER BY id DESC LIMIT 1""", (project, kind))

    def steps_for(self, trace_ids: list[str]) -> dict[str, list[dict[str, Any]]]:
        """一次取多张工单的步骤（工作串视图用），摘要截短。"""
        out: dict[str, list[dict[str, Any]]] = {t: [] for t in trace_ids}
        if not trace_ids:
            return out
        rows = self._all(
            f"""SELECT s.trace_id, s.at, s.kind, s.stage, s.status, s.platform, s.agent_id,
                       substr(s.summary, 1, 160) AS summary, c.model, c.model_source, c.effort, c.effort_source
                FROM trace_steps s LEFT JOIN calls c ON s.call_id=c.id
                WHERE s.trace_id IN ({','.join('?' * len(trace_ids))}) ORDER BY s.id""",
            tuple(trace_ids))
        for r in rows:
            out[r["trace_id"]].append(r)
        return out
