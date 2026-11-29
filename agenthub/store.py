"""SQLite 存储。

只长期保存三类东西：agent 的职责/状态、调用记录（职责、完成了什么）、沟通的时间元数据。
消息正文只在信箱里暂存，收件人读走后立即删除；子 agent 的完整输出取走一次后也会清空。
"""
from __future__ import annotations

import secrets
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS agents (
    id TEXT PRIMARY KEY,
    platform TEXT NOT NULL,
    role TEXT NOT NULL,              -- main | sub
    responsibility TEXT NOT NULL,
    status TEXT NOT NULL,            -- working | waiting | idle | done | failed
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
    status TEXT NOT NULL,            -- running | done | failed | timeout
    summary TEXT NOT NULL DEFAULT '',
    output TEXT,                     -- 子 agent 完整输出，取走一次后清空
    tokens INTEGER,                  -- 本次调用消耗的 token（拿不到为 NULL）
    started_at REAL NOT NULL,
    ended_at REAL
);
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
            cols = {r[1] for r in self._db.execute("PRAGMA table_info(agents)")}
            if "outcome" not in cols:
                self._db.execute("ALTER TABLE agents ADD COLUMN outcome TEXT")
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
                 status: str = "working") -> dict[str, Any]:
        depth = 0
        if parent_id:
            parent = self.agent(parent_id)
            depth = (parent["depth"] + 1) if parent else 1
        now = time.time()
        aid = agent_id or new_id(platform.split("-")[0])
        self._x(
            """INSERT INTO agents(id, platform, role, responsibility, status, parent_id, depth,
                                  started_at, last_seen)
               VALUES(?,?,?,?,?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET responsibility=excluded.responsibility,
                   status=excluded.status, last_seen=excluded.last_seen, ended_at=NULL""",
            (aid, platform, role, responsibility, status, parent_id, depth, now, now),
        )
        return self.agent(aid)  # type: ignore[return-value]

    def agent(self, agent_id: str) -> dict[str, Any] | None:
        return self._one("SELECT * FROM agents WHERE id=?", (agent_id,))

    def touch(self, agent_id: str) -> None:
        self._x("UPDATE agents SET last_seen=? WHERE id=?", (time.time(), agent_id))

    def set_status(self, agent_id: str, status: str, note: str | None = None,
                   responsibility: str | None = None, summary: str | None = None) -> None:
        now = time.time()
        sets, args = ["status=?", "last_seen=?"], [status, now]
        if note is not None:
            sets.append("note=?"); args.append(note)
        if responsibility:
            sets.append("responsibility=?"); args.append(responsibility)
        if summary is not None:
            sets.append("summary=?"); args.append(summary)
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

    # ---- mailbox / comms ----
    def log_comm(self, from_id: str, to_id: str, kind: str, chars: int = 0,
                 call_id: str | None = None) -> None:
        self._x("INSERT INTO comms(at, from_id, to_id, kind, chars, call_id) VALUES(?,?,?,?,?,?)",
                (time.time(), from_id, to_id, kind, chars, call_id))

    def send(self, from_id: str, to_id: str, text: str) -> None:
        self._x("INSERT INTO mailbox(to_id, from_id, text, at) VALUES(?,?,?,?)",
                (to_id, from_id, text, time.time()))
        self.log_comm(from_id, to_id, "message", len(text))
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
                      c.responsibility, c.summary, c.status AS call_status
               FROM comms m LEFT JOIN calls c ON c.id = m.call_id
               ORDER BY m.id DESC LIMIT ?""", (limit,))

    # ---- calls ----
    def start_call(self, caller_id: str, callee_id: str, platform: str,
                   responsibility: str) -> str:
        cid = new_id("call")
        self._x("""INSERT INTO calls(id, caller_id, callee_id, platform, responsibility, status,
                                     started_at) VALUES(?,?,?,?,?, 'running', ?)""",
                (cid, caller_id, callee_id, platform, responsibility, time.time()))
        self.log_comm(caller_id, callee_id, "call", call_id=cid)
        return cid

    def finish_call(self, call_id: str, status: str, summary: str, output: str,
                    tokens: int | None = None) -> None:
        self._x("UPDATE calls SET status=?, summary=?, output=?, tokens=?, ended_at=? WHERE id=?",
                (status, summary, output, tokens, time.time(), call_id))
        c = self.call(call_id)
        if c:
            self.log_comm(c["callee_id"], c["caller_id"], "result", len(output), call_id=call_id)

    def call(self, call_id: str) -> dict[str, Any] | None:
        return self._one("SELECT * FROM calls WHERE id=?", (call_id,))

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
                      tokens, started_at, ended_at FROM calls ORDER BY started_at DESC LIMIT ?""",
            (limit,))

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
        return self._all("SELECT * FROM trace_steps WHERE trace_id=? ORDER BY id", (trace_id,))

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
            f"""SELECT trace_id, at, kind, stage, status, platform, agent_id, substr(summary, 1, 160) AS summary
                FROM trace_steps WHERE trace_id IN ({','.join('?' * len(trace_ids))}) ORDER BY id""",
            tuple(trace_ids))
        for r in rows:
            out[r["trace_id"]].append(r)
        return out
