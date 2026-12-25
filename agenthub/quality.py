"""验收与成本统计。只计算终态调用，人工判断与子 agent 的 outcome 分开。"""
from __future__ import annotations

import math
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .store import Store


# 只取每次调用最新的决定，避免修正意见导致结果、用量、耗时被重复计算。
JOINS = """
LEFT JOIN call_acceptances a
    ON a.seq=(SELECT MAX(seq) FROM call_acceptances WHERE call_id=calls.id)
LEFT JOIN call_reworks r ON r.call_id=calls.id
"""
FIELDS = """
COALESCE(a.decision, 'pending') AS decision, COALESCE(a.note, '') AS acceptance_note,
COALESCE(a.actor, '') AS acceptance_by, a.at AS accepted_at,
COALESCE(r.prior_call_id, '') AS prior_call_id, COALESCE(r.depth, 0) AS reworks
"""
# 旧库的小队缺数仍按实际启动的成员检查。审批未获通过时没有进程，用量确定为零。
PARTIAL = """(calls.tokens_partial OR
    (calls.team IS NOT NULL AND calls.tokens_source IS NOT 'not_started' AND (
        EXISTS(SELECT 1 FROM agents WHERE id=calls.callee_id AND tokens IS NULL)
        OR EXISTS(SELECT 1 FROM agents WHERE parent_id=calls.callee_id
                  AND thread_id IS NOT NULL AND tokens IS NULL))))"""

_TOTALS = ("calls", "done", "accepted", "changes", "rejected", "pending", "reworks",
           "first_pass", "first_reviewed", "tokens", "missing_tokens", "self_reported",
           "timed", "total_seconds")


def _rates(row: dict) -> dict:
    row["first_pass_rate"] = row["first_pass"] / row["first_reviewed"] if row["first_reviewed"] else None
    row["avg_seconds"] = round(row["total_seconds"] / row["timed"], 2) if row["timed"] else None
    row["tokens_per_accepted"] = (round(row["tokens"] / row["accepted"], 2)
                                  if row["accepted"] and not row["missing_tokens"] else None)
    return row


def report(store: Store, days: float) -> dict:
    try:
        window = float(days)
        if isinstance(days, bool) or not math.isfinite(window) or not 1 <= window <= 3650:
            raise ValueError
    except (ValueError, TypeError, OverflowError):
        return {"error": "统计天数须在 1 到 3650 之间"}
    params = (*store.TERMINAL_CALLS, time.time() - window * 86400)
    marks = ",".join("?" * len(store.TERMINAL_CALLS))
    where = f"WHERE calls.status IN ({marks}) AND calls.started_at>=?"
    dimensions = "platform, COALESCE(model,'') AS model, COALESCE(effort,'') AS effort"
    seconds = "CASE WHEN ended_at IS NOT NULL THEN MAX(0,ended_at-started_at) END"
    # 分组汇总与最近交付分别查询，长周期统计不取回历史正文。
    groups = store._all(f"""
        SELECT {dimensions}, COUNT(*) AS calls, SUM(status='done') AS done,
               COUNT(*) FILTER (WHERE a.decision='accepted') AS accepted,
               COUNT(*) FILTER (WHERE a.decision='changes') AS changes,
               COUNT(*) FILTER (WHERE a.decision='rejected') AS rejected,
               COUNT(*) FILTER (WHERE status='done' AND a.seq IS NULL) AS pending,
               COUNT(r.call_id) AS reworks,
               COUNT(*) FILTER (WHERE r.call_id IS NULL AND first.decision='accepted') AS first_pass,
               COUNT(*) FILTER (WHERE r.call_id IS NULL AND first.seq IS NOT NULL) AS first_reviewed,
               COALESCE(SUM(tokens),0) AS tokens, SUM(tokens IS NULL OR {PARTIAL}) AS missing_tokens,
               COUNT(*) FILTER (WHERE tokens_source='self_reported') AS self_reported,
               COUNT(ended_at) AS timed, COALESCE(SUM({seconds}),0) AS total_seconds
        FROM calls {JOINS}
        LEFT JOIN call_acceptances first
          ON first.seq=(SELECT MIN(seq) FROM call_acceptances WHERE call_id=calls.id)
        {where}
        GROUP BY 1,2,3 ORDER BY calls DESC, 1,2,3""", params)
    summary = _rates({k: sum(g[k] for g in groups) for k in _TOTALS})
    recent = store._all(f"""
        SELECT calls.id AS call_id, responsibility, substr(summary,1,500) AS summary,
               {dimensions}, model_source, effort_source, status, tokens, {PARTIAL} AS tokens_partial,
               started_at, ended_at,
               ROUND({seconds},2) AS seconds, COALESCE(a.decision,'pending') AS decision,
               COALESCE(a.note,'') AS note, COALESCE(a.actor,'') AS 'by', a.at AS accepted_at,
               COALESCE(r.prior_call_id,'') AS prior_call_id, COALESCE(r.depth,0) AS reworks
        FROM calls {JOINS} {where}
        ORDER BY started_at DESC, calls.rowid DESC LIMIT 100""", params)
    return {
        "days": window, "summary": summary, "groups": [_rates(g) for g in groups], "recent": recent,
        "note": "按开始时间统计终态调用，最近列表最多 100 条。验收计最新决定，首次通过率只看已验收原始调用的"
                "首个决定。返工数按关联的新调用计。每通过一次的用量为组内总消耗除以通过数，缺数、小队用量不全或无通过时留空。"
                "各平台缓存统计口径可能不同。",
    }
