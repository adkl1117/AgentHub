"""远程托管模式：你不在电脑前的 N 小时里，原本要你在控制台点的请求由 AgentHub 按默认选项自动处理。

纳入自动处理的三类（开启时可以只勾一部分）：
- write：子 agent 的写权限请求 → 自动「允许写入」（只放行这一次请求，不顺带建长期授权）
- merge：检查和审查都通过、等你批准合并的工单 → 自动「批准合并」（只合进本地主分支，
         合并后照常复检；复检没通过 → 自动「撤销合并」，主分支回到合并前）
- retry：因为重派次数/预算用完、内部错误、agent 没改出东西而停下的工单 → 自动「换个 agent 重试」，
         每张工单最多一次
始终留给你的：发布、推送到云端、结案、退回修改（要写意见）、转为改代码（扩大权限）、
agent 明确说要你判断的、合并失败的。

状态存在 data/autopilot.json，服务重启后只要还没到期就继续生效；到期自动恢复人工审批。
每次自动处理都记一条日志（同时在调用的 write_decision / 工单的决定步骤里标成托管模式）。"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Callable

SCOPES = ("write", "merge", "retry")
MAX_HOURS = 72
LOG_KEEP = 200


class Autopilot:
    def __init__(self, state_file: Path | None = None, clock: Callable[[], float] = time.time):
        self.path = state_file
        self.clock = clock
        self.st: dict[str, Any] = {"until": 0.0, "started_at": 0.0, "hours": 0.0,
                                   "scopes": list(SCOPES), "ended_at": 0.0, "end_reason": "", "log": []}
        self._load()

    # ---------------------------------------------------------------- 持久化
    def _load(self) -> None:
        if not self.path or not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if isinstance(data, dict):
            self.st.update({k: data[k] for k in self.st if k in data})
            self.st["scopes"] = [s for s in self.st.get("scopes") or [] if s in SCOPES]
            if not isinstance(self.st.get("log"), list):
                self.st["log"] = []

    def _save(self) -> None:
        if not self.path:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.st, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError as e:   # 写不了文件不影响托管本身
            print(f"[托管] 状态保存失败：{e}")

    # ---------------------------------------------------------------- 状态
    def _check_expired(self) -> None:
        st = self.st
        if st["until"] and self.clock() >= st["until"] and not st["ended_at"]:
            st["ended_at"] = st["until"]
            st["end_reason"] = "expired"
            self._log("end", "expired", "")

    def active(self, scope: str | None = None) -> bool:
        self._check_expired()
        if self.st["ended_at"] or self.clock() >= self.st["until"]:
            return False
        return scope is None or scope in self.st["scopes"]

    def start(self, hours: Any, scopes: Any = None) -> dict[str, Any]:
        try:
            h = float(hours)
        except (TypeError, ValueError):
            return {"error": "时长要是数字（小时）"}
        if not (0 < h <= MAX_HOURS):
            return {"error": f"时长要在 0 到 {MAX_HOURS} 小时之间"}
        if scopes is None:
            sc = list(SCOPES)
        elif isinstance(scopes, list) and all(s in SCOPES for s in scopes):
            sc = [s for s in SCOPES if s in scopes]
        else:
            return {"error": f"范围只能从 {'、'.join(SCOPES)} 里选"}
        if not sc:
            return {"error": "至少选一类要自动通过的请求"}
        now = self.clock()
        renewing = self.active()
        self.st.update(until=now + h * 3600, hours=h, scopes=sc, ended_at=0.0, end_reason="")
        if not renewing:
            self.st["started_at"] = now
        self._log("renew" if renewing else "start", f"{h:g}", ",".join(sc))   # ref=小时数，summary=范围
        return {"ok": True, **self.get()}

    def stop(self, reason: str = "manual") -> dict[str, Any]:
        if not self.active():
            return {"error": "托管模式没有开启"}
        self.st.update(ended_at=self.clock(), end_reason=reason)
        self._log("end", reason, "")
        return {"ok": True, **self.get()}

    def record(self, kind: str, ref: str, summary: str) -> None:
        """记一条自动处理。kind=write|merge|revert|retry|switch；ref=call_id/trace_id；
        summary 只放平台、职责、标题这类原文（界面按 kind 配说明文字）。"""
        self._log(kind, ref, summary)

    def _log(self, kind: str, ref: str, summary: str) -> None:
        self.st["log"].insert(0, {"at": self.clock(), "kind": kind, "ref": ref, "summary": summary[:300]})
        del self.st["log"][LOG_KEEP:]
        self._save()

    def get(self) -> dict[str, Any]:
        on = self.active()
        st = self.st
        since = st["started_at"]
        n = sum(1 for x in st["log"] if x["kind"] not in ("start", "renew", "end") and x["at"] >= since) if since else 0
        return {"active": on, "until": st["until"], "started_at": st["started_at"], "hours": st["hours"],
                "scopes": list(st["scopes"]), "ended_at": st["ended_at"], "end_reason": st["end_reason"],
                "left_sec": max(0, int(st["until"] - self.clock())) if on else 0,
                "handled": n, "log": st["log"][:30]}
