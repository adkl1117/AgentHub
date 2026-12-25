"""AgentHub 服务：一个本地 MCP 服务（Streamable HTTP）+ 实时前端。

平台只做三件事：传话（信箱）、代为启动子 agent、记录"谁担任什么职责、完成了什么、什么时候沟通"。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any

from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response

from mcp.server.mcpserver import MCPServer

from .automation import HTTP_SOURCES, OUTCOMES, Automation
from .autopilot import Autopilot
from .config import REPO_ROOT, Settings, load_agents
from .limits import Limits
from .projects import Projects
from . import runner, scope
from .runner import RunResult, antigravity_model, can_resume, run_agent, utf8_env
from . import __version__
from .instance import AlreadyRunning, acquire_lock, bind_socket, port_in_use
from .store import Store

WEB_DIR = Path(__file__).resolve().parent / "web"
NO_CACHE = {"Cache-Control": "no-store"}  # 页面更新后浏览器不要用旧缓存（嵌入的 iframe 不随 Ctrl+F5 刷新）

INSTRUCTIONS = (
    "合作项目见 agenthub-project skill。"
    "主 agent 先 hub_register 拿 agent_id，详见 agenthub-protocol skill。状态变化用 hub_status；"
    "传话用 hub_send/hub_inbox（只写结论，<=2000字）；派活用 hub_call 再 hub_result；"
    "子 agent 完成时 hub_done(summary<=500字)。发现需要处理的问题用 hub_event 报给自动化中台。"
    "AgentHub 派出的子 agent 按任务开头的规则做，不用先登记。自动工单按 agenthub-worker skill。"
)


class Quota:
    """DeepSeek 余额，每分钟刷新并保留最后一次成功的结果。"""

    TTL = 60

    def __init__(self) -> None:
        self._cache: dict[str, Any] = {}
        self._started = False
        self._pending = False
        self._lock = threading.Lock()

    def start(self) -> None:
        def run():
            while True:
                self._refresh()
                time.sleep(self.TTL)
        with self._lock:
            if not self._started:
                self._started = True
                threading.Thread(target=run, daemon=True).start()

    def get(self) -> dict[str, Any]:
        with self._lock:
            if not self._started and not self._cache and not self._pending:
                self._pending = True
                threading.Thread(target=self._refresh, daemon=True).start()
            return self._cache

    def _refresh(self) -> None:
        key = os.environ.get("DEEPSEEK_API_KEY")
        try:
            if not key:
                raise ValueError("未设置 DEEPSEEK_API_KEY")
            req = urllib.request.Request("https://api.deepseek.com/user/balance",
                                         headers={"Authorization": f"Bearer {key}",
                                                  "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=10) as r:
                data = json.loads(r.read().decode())
            infos = data.get("balance_infos") or []
            entry = {"available": data.get("is_available"),
                     "balances": [{"currency": i.get("currency"), "total": i.get("total_balance")}
                                  for i in infos],
                     "at": time.time()}
        except Exception as e:
            error = f"查询失败：{type(e).__name__}" if key else "未设置 DEEPSEEK_API_KEY"
            with self._lock:
                self._cache = {"deepseek": {**self._cache.get("deepseek", {}), "error": error,
                                            "error_at": time.time()}}
            return
        with self._lock:
            self._cache = {"deepseek": entry}


# Antigravity 的模型档位；其余按具体模型 id 传（例如 gemini-4-hydrogen-xhigh、gemini-3.8-flash-high）
MODEL_TIERS = ("flash_lite", "flash", "pro")
_GEMINI4 = ("hydrogen", "carbon", "neon", "argon")


def normalize_model(model: str) -> str:
    """"hydrogen xhigh" / "hydrogen-xhigh" -> "gemini-4-hydrogen-xhigh"；档位和完整 id 原样返回。"""
    m = "-".join((model or "").strip().lower().split())
    if m.replace("-", "_") in MODEL_TIERS:
        return m.replace("-", "_")
    if m.split("-")[0] in _GEMINI4:
        return "gemini-4-" + m
    return m


CANCELLED = object()   # 唤醒阻塞在 hub_ask 里的子 agent，告诉它调用被取消
WRITE_NOTICE = {"allow": "已允许写入", "readonly": "改为只读运行", "deny": "被拒绝",
                "timeout": "超时未批", "autopilot": "托管模式自动允许写入"}
TEXT_EXTS = {".md", ".txt", ".py", ".m", ".json", ".csv", ".yaml", ".yml", ".toml", ".html", ".js", ".ts"}
RESUME_SEP = "--- 上级答复后续跑 ---"
INTERRUPT_MSG = "服务重启，调用中断（子 agent 可能仍在运行，可用 hub_done 交回）"


def _norm(p: str) -> str:
    """规范化成绝对路径（Windows 下大小写不敏感）。"""
    return os.path.normcase(os.path.abspath(p))


def _under(child: str, parent: str) -> bool:
    """child 是否等于 parent 或在它之下（用 commonpath，D:\\proj 不会匹配 D:\\proj2）。"""
    try:
        return os.path.commonpath([child, parent]) == parent
    except ValueError:   # 不同盘符
        return False


def _protected_report(old, before, after=None, error="", wide=False):
    """占位和最终报告都从上一轮结果构造，避免占位错误混入最终结果。"""
    last = after or before
    done = min(before.dirs_done, last.dirs_done)
    errors = list(dict.fromkeys(old.get("errors", []) + before.errors + last.errors))
    if error:
        errors = [error] + [e for e in errors if e != error]
    return {
        "complete": bool(after and before.complete and after.complete and not error and old.get("complete", True)),
        "dirs": f"{done}/{before.dirs_total}", "files": len(last.files),
        "elapsed": round(old.get("elapsed", 0) + before.elapsed + (after.elapsed if after else 0), 4),
        "wide_scope": wide or old.get("wide_scope", False), "errors": errors[:10],
        "rounds": old.get("rounds", 0) + 1,
        "examples": {k: list(v) for k, v in old.get("examples", {}).items()},
        **{k: old.get(k, 0) for k in ("allowed", "shared", "outside")},
    }


def _classify(report, root, changes, paths, others):
    for action, files in zip(("新增", "修改", "删除"), changes):
        for rel in files:
            path = _norm(str(root / rel))
            if any(_under(path, p) for p in paths):
                kind = "allowed"
            elif any(_under(path, p) for p in others):
                kind = "shared"
            else:
                kind = "outside"
            report[kind] += 1
            samples = report["examples"].setdefault(kind, [])
            if len(samples) < 5:
                samples.append(f"{action} {rel}")
    return report


def _protected_warning(c):
    report = json.loads(c.get("scope_report") or "{}")
    if not report or (report["complete"] and not report["outside"]):
        return ""
    warning = f"⚠ 受保护目录：范围外候选 {report['outside']} 个文件"
    if not report["complete"]:
        warning += "，检查不完整"
    return warning


def _git_state(cwd: str) -> tuple[str, set[str]] | None:
    """(仓库根目录, 当前有改动/未跟踪的文件集合)；不是 git 仓库或失败返回 None。"""
    try:
        top = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=cwd, capture_output=True,
                             text=True, encoding="utf-8", errors="replace", timeout=5)
        if top.returncode != 0:
            return None
        p = subprocess.run(["git", "-c", "core.quotepath=off", "status", "--porcelain", "-z", "-uall"],
                           cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    if p.returncode != 0:
        return None
    ents, files, i = p.stdout.split("\0"), set(), 0
    while i < len(ents):
        e = ents[i]; i += 1
        if len(e) < 4:
            continue
        files.add(e[3:])
        if e[0] in "RC":   # 重命名/复制后面跟着原路径
            i += 1
    return top.stdout.strip(), files


def _clip(text: str, n: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= n else text[: n - 1] + "…"


class Hub:
    def __init__(self, settings: Settings, store: Store | None = None,
                 agents: dict[str, dict] | None = None, rules: dict | None = None):
        self.s = settings
        self.store = store or Store(settings.db_path)
        self.specs = agents if agents is not None else load_agents(settings.agents_file)
        self.sem = asyncio.Semaphore(settings.max_concurrent)
        self.events: dict[str, asyncio.Event] = {}
        self.tasks: set[asyncio.Task] = set()
        # 全局开关：设了 AGENTHUB_ALLOW_WRITE=1 就不再逐个询问
        self.allow_write = os.environ.get("AGENTHUB_ALLOW_WRITE") == "1"
        # 等用户在控制台授权写权限的请求（只在内存里，任务正文不落库）
        self.write_requests: dict[str, dict] = {}
        self.quota = Quota()
        self.limits = Limits(state_file=settings.data_dir / "limits.json")
        self.auto = Automation(self, rules)
        # 远程托管模式：开着的这段时间里，写权限请求和部分待决定工单自动按默认选项处理
        self.autopilot = Autopilot(settings.data_dir / "autopilot.json")
        # 桥接平台（没有命令行的 agent，例如 Windows 版 Antigravity）：任务排队，
        # 由该平台里常驻的桥接进程来取，结果靠子 agent 自己 hub_done 交回。
        self.bridge_jobs: dict[str, list[dict]] = {}
        self.bridge_seen: dict[str, float] = {}
        self.bridge_events: dict[str, dict] = {}
        self.started_at = time.time()
        # 子 agent 在 hub_ask(wait_sec>0) 里阻塞等上级答复：call_id -> Future（答复内容）
        self.ask_futures: dict[str, asyncio.Future] = {}
        self.ask_waiting: set[str] = set()   # 正有人阻塞等答复的 call_id
        self.team_lock = threading.Lock()
        self.procs = runner.PROCS            # 正在跑的命令行子进程（键是子 agent id）
        self.running_cli: set[str] = set()   # 命令行子进程这一轮还没结束的 call_id
        self.recover_after_restart()
        self.collab = Projects(self, REPO_ROOT / "config" / "teams.json")
        from .engineering import Engineering
        self.engineering = Engineering(self)
        self.portfolio = self.engineering.portfolio
        from .research import Research
        self.research = Research(self)
        from .series import Series
        self.series = Series(self)
        self._last_expire = 0.0
        self.expire_stale()

    def expire_stale(self) -> int:
        self._last_expire = time.time()
        return self.store.expire_stale(self.s.stale_agent_hours)

    def _maybe_expire(self) -> None:
        """懒检查：列 agent / 刷新控制台时顺带做，最多每 30 秒一次。"""
        if time.time() - self._last_expire > 30:
            self.expire_stale()

    BRIDGE_ONLINE_SEC = 60
    WRITE_ASK_SEC = 30 * 60   # 写权限请求等用户决定的最长时间
    WRITE_ACTIONS = {"allow": "允许写入", "allow_grant": "允许写入并授权", "readonly": "只读运行",
                     "deny": "拒绝"}

    def recover_after_restart(self) -> None:
        """启动时处理上次没跑完的调用：标成 interrupted，子 agent 记为 failed。"""
        for c in self.store.interrupt_running(INTERRUPT_MSG):
            warning = _protected_warning(c)
            if warning:
                self._notify(c["caller_id"], f"{c['id']} {warning}")
            self.store.close_team(c["callee_id"], "failed")
            self.store.set_status(c["callee_id"], "failed", note="服务重启中断", summary=INTERRUPT_MSG)
        self._expire_waiting()  # waiting_for_parent 的调用重启后保留（会话 id 在库里，仍可 resume）

    def _expire_waiting(self) -> None:
        """等上级答复超过 parent_wait_hours 的调用标为失败（懒检查，查询/续跑/刷新时顺带做）。"""
        limit = self.s.parent_wait_hours * 3600
        for c in self.store.waiting_calls():
            if time.time() - (c.get("asked_at") or c["started_at"]) <= limit:
                continue
            why = f"上级超过 {self.s.parent_wait_hours:g} 小时没有答复"
            self._finish_call(c["id"], "failed", why, why, c["tokens"])
            self.store.set_status(c["callee_id"], "failed", note=why, summary=why)
            caller = self.store.agent(c["caller_id"])
            if caller and caller["status"] == "waiting":
                self.store.set_status(c["caller_id"], "working", note="")
            self.ask_futures.pop(c["id"], None)
            ev = self.events.get(c["id"])
            if ev:
                ev.set()

    def _finish_call(self, call_id: str, status: str, summary: str, output: str,
                     tokens: int | None = None) -> None:
        """统一收尾：写库，再把完整输出落到文件。写文件失败不影响调用结果。"""
        c = self.store.call(call_id) or {}
        warning = _protected_warning(c)
        if warning:
            summary += "\n" + warning
            if status == "cancelled":
                self._notify(c["caller_id"], f"{call_id} {warning}")
        viol = json.loads(c.get("scope_violations") or "[]")
        if viol and status != "cancelled":
            summary += f"\n⚠ 越界改动：{len(viol)} 个文件"
        enc = json.loads((self.store.call(call_id) or {}).get("encoding_issues") or "[]")
        if enc and status != "cancelled":
            summary += f"\n⚠ 编码可疑：{len(enc)} 个文件"
        self.store.finish_call(call_id, status, summary, output, tokens)
        try:
            c = self.store.call(call_id) or {}
            path = self.s.data_dir / "calls" / f"{call_id}.md"
            path.parent.mkdir(parents=True, exist_ok=True)
            fmt = lambda t: time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t)) if t else "-"
            effort = c.get("effort") if c.get("effort_source") != "ignored" else None
            head = (f"- call_id: {call_id}\n- 平台: {c.get('platform')}\n"
                    f"- 职责: {c.get('responsibility')}\n- 状态: {status}\n"
                    f"- 开始: {fmt(c.get('started_at'))}\n- 结束: {fmt(c.get('ended_at'))}\n"
                    f"- tokens: {tokens if tokens is not None else '-'}\n"
                    f"- 模型: {c.get('model') or '-'}（{c.get('model_source') or '-'}）"
                    f"{' 强度 ' + effort if effort else ''}\n\n---\n\n")
            path.write_text(head + (output or ""), encoding="utf-8")
            self.store.set_output_path(call_id, str(path))
        except Exception:
            pass  # 落盘失败不能让调用失败，库里仍有输出

    def bridge_online(self, platform: str) -> bool:
        return time.time() - self.bridge_seen.get(platform, 0) < self.BRIDGE_ONLINE_SEC

    def available(self, platform: str) -> bool:
        """现在能不能派活给这个平台：已配置，且桥接平台的桥接在线。"""
        spec = self.specs.get(platform)
        return bool(spec) and (spec.get("mode") != "bridge" or self.bridge_online(platform))

    def supports_team(self, platform: str) -> bool:
        spec = self.specs[platform]
        return bool(spec.get("team") and spec.get("mode") != "bridge" and spec.get("prompt_via", "stdin") == "stdin")

    def bridge_next(self, platform: str) -> dict | None:
        """桥接进程轮询：登记心跳并取走一个待办。"""
        self.bridge_seen[platform] = time.time()
        q = self.bridge_jobs.get(platform) or []
        return q.pop(0) if q else None

    def bridge_update(self, call_id: str, status: str, info: str = "") -> dict:
        """桥接进程回报：started（已开对话）/ finished（对话结束）/ failed（开不了）。"""
        c = self.store.call(call_id)
        if not c:
            return {"error": f"未知 call_id {call_id}"}
        if self.specs.get(c["platform"], {}).get("mode") != "bridge":
            return {"error": "仅桥接平台调用可更新"}
        if status not in ("started", "finished", "failed"):
            return {"error": "status 只能是 started|finished|failed"}
        self.bridge_events[call_id] = {"status": status, "info": _clip(info, 2000)}
        if status == "started":
            self.store.set_status(c["callee_id"], "working", note=_clip(info, 200) or "已开对话")
            conv = re.search(r"对话\s+([0-9a-fA-F-]{8,})", info or "")
            if conv:   # 收尾时据此查实际模型（桥接平台不走 resume，不影响续跑）
                self.store.update_call(call_id, session_id=conv.group(1))
        return {"ok": True}

    # ---------- 工具实现 ----------
    def register(self, platform: str, responsibility: str, role: str = "main",
                 agent_id: str | None = None, model: str = "", effort: str = "") -> dict:
        model, effort = (model or "").strip()[:80], (effort or "").strip()[:80]
        a = self.store.agent(agent_id) if agent_id else None
        if a:
            # 过期的 agent 用旧 id 再登记，恢复为 working
            self.store.set_status(agent_id, "working", responsibility=responsibility,
                                  note="" if a["status"] == "expired" else None,
                                  model=model, effort=effort)
            return {"agent_id": agent_id, "role": a["role"], "parent_id": a["parent_id"]}
        a = self.store.register(platform, _clip(responsibility, 200), role=role, agent_id=agent_id,
                                model=model, effort=effort)
        return {"agent_id": a["id"], "role": a["role"], "parent_id": None}

    def status(self, agent_id: str, status: str, note: str = "",
               responsibility: str | None = None) -> dict:
        if status not in ("working", "waiting", "idle", "done", "failed"):
            return {"error": "status 只能是 working|waiting|idle|done|failed"}
        if not self.store.agent(agent_id):
            return {"error": f"未知 agent_id {agent_id}，先 hub_register"}
        self.store.set_status(agent_id, status, note=_clip(note, 200),
                              responsibility=_clip(responsibility or "", 200) or None)
        return {"ok": True, "inbox": self.store.pending_count(agent_id)}

    def send(self, from_id: str, to_id: str, text: str) -> dict:
        sender = self.store.agent(from_id)
        if not sender:
            return {"error": f"未知 from_id {from_id}"}
        if to_id == "parent":
            to_id = sender["parent_id"] or ""
        if not self.store.agent(to_id):
            return {"error": f"未知收件人 {to_id}"}
        if len(text) > self.s.max_message_chars:
            return {"error": f"消息超过 {self.s.max_message_chars} 字，请只发结论，细节写进自己的记录文件后发路径"}
        call = self.store.active_call_of(from_id) if sender["role"] == "sub" else None
        self.store.send(from_id, to_id, text, call_id=call["id"] if call else None)
        return {"ok": True}

    def inbox(self, agent_id: str) -> dict:
        msgs = self.store.take_inbox(agent_id)
        return {"messages": [{"from": m["from_id"], "text": m["text"],
                              "at": time.strftime("%H:%M:%S", time.localtime(m["at"]))}
                             for m in msgs]}

    @staticmethod
    def _as_bool(v: Any, default: bool = True) -> bool:
        if isinstance(v, str):
            s = v.strip().lower()
            if s in ("false", "0", "no", "off", ""):
                return False
            if s in ("true", "1", "yes", "on"):
                return True
            return default
        return default if v is None else bool(v)

    def list_agents(self, active_only: bool | str | None = True) -> dict:
        self._maybe_expire()
        # 非活动列表只给最近 50 条（rows 按开始时间新到旧），字段已精简
        rows = self.store.agents(active_only=self._as_bool(active_only))
        return {"hub": {"pid": os.getpid(), "code_dir": str(REPO_ROOT), "db": str(self.s.db_path),
                        "agents_file": str(self.s.agents_file)},
                "agents": [{"id": a["id"], "platform": a["platform"], "role": a["role"],
                            "responsibility": a["responsibility"], "status": a["status"],
                            "parent": a["parent_id"], "note": a["note"]} for a in rows[:50]],
                "platforms": {p: {**(sp.get("capabilities") or {}),
                                  **({"models": sp["models"]} if sp.get("models") else {}),
                                  **{k: sp[k] for k in ("default_model", "default_effort", "default_effort_readonly") if sp.get(k)},
                                  **({"online": self.bridge_online(p)} if sp.get("mode") == "bridge" else {})}
                              for p, sp in self.specs.items()},
                "callable_platforms": sorted(p for p in self.specs
                                             if self.specs[p].get("mode") != "bridge"
                                             or self.bridge_online(p))}

    @staticmethod
    def _resolve_paths(cwd: str, write_paths: list[str] | None) -> list[str]:
        """写入范围：相对 cwd 或绝对路径，不给就是整个 cwd。"""
        ps = [str(p) for p in (write_paths or []) if str(p).strip()]
        return [_norm(os.path.join(cwd, p)) for p in ps] or [_norm(cwd)]

    def _scope_conflict(self, paths: list[str]) -> str | None:
        """和进行中调用的写入范围重叠（相同或互为祖先）就返回错误文字。"""
        for c in self.store.active_scopes():
            for theirs in json.loads(c["write_paths"] or "[]"):
                for mine in paths:
                    if _under(mine, theirs) or _under(theirs, mine):
                        return (f"写入范围与 {c['id']}（{c['platform']}、{c['responsibility']}）冲突："
                                f"{theirs}，请等它结束或缩小范围")
        return None

    def _match_grant(self, platform: str, paths: list[str]) -> str | None:
        for g in self.store.grants():
            if g["platform"] in ("*", platform) and all(_under(p, g["path"]) for p in paths):
                return g["id"]
        return None

    @staticmethod
    def _path_options(cwd: str) -> list[str]:
        """授权范围可选：cwd 以及最多两级父目录。"""
        out, p = [_norm(cwd)], _norm(cwd)
        for _ in range(2):
            up = os.path.dirname(p)
            if up == p:
                break
            out.append(up); p = up
        return out

    def add_grant(self, platform: str, path: str, hours: float, created_by: str = "console") -> dict:
        """只能由控制台/HTTP 接口调用，没有对应的 MCP 工具：agent 不能给自己授权。"""
        if platform != "*" and platform not in self.specs:
            return {"error": f"未知平台 {platform}"}
        if not path or not os.path.isabs(path):
            return {"error": "path 必须是绝对路径"}
        try:
            hours = float(hours)
        except (TypeError, ValueError):
            return {"error": "hours 必须是数字"}
        if not 0 < hours <= 168:
            return {"error": "hours 要在 0 到 168 之间"}
        gid = self.store.add_grant(platform, _norm(path), time.time() + hours * 3600, created_by)
        return {"ok": True, "id": gid}

    def revoke_grant(self, grant_id: str) -> dict:
        if not self.store.revoke_grant(grant_id):
            return {"error": "授权不存在或已失效"}
        return {"ok": True}

    async def preflight(self, platform: str, cwd: str, check: str = "") -> dict:
        """预检平台环境。check 为空：直接运行 agents.json 里该平台的 preflight 命令；
        check 非空：用该平台自己的只读启动方式（同样的沙箱）派一个极短任务去跑这条命令。"""
        spec = self.specs.get(platform)
        if not spec:
            return {"error": f"未知平台 {platform}，可选 {sorted(self.specs)}"}
        if not os.path.isdir(cwd):
            return {"error": f"cwd 不存在：{cwd}"}
        pf = spec.get("preflight") or {}
        if not check and not pf.get("cmd"):
            return {"ok": None, "capabilities": spec.get("capabilities") or {}, "note": "未配置预检"}
        if check and spec.get("mode") == "bridge":
            return {"error": f"{platform} 是桥接平台，不支持自定义 check"}
        self.store.log_comm("agenthub", platform, "preflight", len(check))
        t0 = time.monotonic()
        timeout = pf.get("timeout_sec") or (120 if check else 60)
        if check:
            prompt = f"只运行下面这条命令，并按格式回复：第一行 EXIT_CODE: <退出码>，后面是最后 20 行输出。\n命令：{check}"
            res = await asyncio.to_thread(run_agent, spec, prompt, cwd, False, timeout,
                                          {"AGENTHUB_PREFLIGHT": "1"},
                                          model=str(spec.get("default_model") or "").strip(),
                                          effort=str(spec.get("default_effort_readonly") or
                                                     spec.get("default_effort") or "").strip())
            m = re.search(r"EXIT_CODE:\s*(-?\d+)", res.output or "")
            code = int(m.group(1)) if m else None
            r = {"ok": res.status == "done" and code == 0, "output": (res.output or "")[-1000:]}
            if code is not None:
                r["exit_code"] = code
        else:
            r = await asyncio.to_thread(self._run_preflight, pf, cwd)
        r["duration_sec"] = int(time.monotonic() - t0)
        return r

    @staticmethod
    def _run_preflight(pf: dict, cwd: str) -> dict:
        try:
            cmd = list(pf["cmd"])
            cmd[0] = runner._resolve(cmd[0])
            p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=pf.get("timeout_sec") or 60,
                               env={**os.environ, **utf8_env()})
        except subprocess.TimeoutExpired:
            return {"ok": False, "output": "预检超时"}
        except OSError as e:
            return {"ok": False, "output": f"无法运行预检命令：{e}"}
        out = ((p.stdout or "") + (p.stderr or "")).strip()
        ok = p.returncode == 0 and (not pf.get("expect") or bool(re.search(pf["expect"], out)))
        return {"ok": ok, "exit_code": p.returncode, "output": out[-1000:]}

    def _notify(self, to_id: str, text: str) -> None:
        self.store.send("agenthub", to_id, text)   # 系统消息，发件人不是真实 agent

    async def _protected_start(self, c, paths):
        old = json.loads(c.get("scope_report") or "{}")
        before = scope.Snapshot()
        wide = False
        stage = "配置"
        try:
            config = await asyncio.to_thread(scope.load, self.s.scope_file)
            if config is None or not config.matches(c["cwd"]):
                return None
            wide = any(_under(_norm(str(config.root)), p) for p in paths)
            stage = "开始检查"
            before = await asyncio.to_thread(scope.snapshot, config)
        except Exception as exc:
            report = _protected_report(old, before, error=f"{stage}错误：{exc}", wide=wide)
            self.store.update_call(c["id"], scope_report=json.dumps(report))
            self._notify(c["caller_id"], f"{c['id']} ⚠ 受保护目录检查不完整，{stage}错误")
            return None
        pending = _protected_report(old, before, error="结束检查未完成", wide=wide)
        self.store.update_call(c["id"], scope_report=json.dumps(pending))
        return config, before, old, wide

    async def _protected_end(self, c, paths, state):
        config, before, old, wide = state
        after = None
        try:
            after = await asyncio.to_thread(scope.snapshot, config)
            rows = self.store.overlapping_writes(c["id"], c["started_at"], time.time())
            others = [p for row in rows for p in json.loads(row["write_paths"])]
            changes = await asyncio.to_thread(scope.diff, before, after)
            incomplete = not (before.complete and after.complete)
            report = await asyncio.to_thread(_classify, _protected_report(old, before, after, wide=wide),
                                             config.root, changes, paths, others)
        except Exception as exc:
            incomplete = True
            report = _protected_report(old, before, after, f"结束检查错误：{exc}", wide)
        if self.store.call(c["id"])["status"] != "cancelled":
            self.store.update_call(c["id"], scope_report=json.dumps(report))
            if incomplete or report["outside"] > old.get("outside", 0):
                warning = _protected_warning(self.store.call(c["id"]))
                self._notify(c["caller_id"], f"{c['id']} {warning}")

    async def _scope_check(self, call_id: str, cwd: str, before: tuple | None) -> tuple[str, list[str]] | None:
        """结束时对比 git 状态：新出现的改动文件不在写入范围内就记为越界（不回滚）。"""
        c = self.store.call(call_id) or {}
        paths = json.loads(c.get("write_paths") or "[]")
        if not paths:
            return None
        if before is None:
            self.store.update_call(call_id, scope_check="skipped(非 git 仓库)")
            return None
        now = await asyncio.to_thread(_git_state, cwd)
        if now is None:
            return None
        root, after = now
        others = [p for row in self.store.overlapping_writes(call_id, c["started_at"], c["ended_at"] or time.time())
                  for p in json.loads(row["write_paths"])]
        bad, shared = [], 0
        for f in sorted(after - before[1]):
            path = _norm(os.path.join(root, f))
            if any(_under(path, p) for p in paths):
                continue
            if any(_under(path, p) for p in others):
                shared += 1
            else:
                bad.append(f)
        old = json.loads(c.get("scope_violations") or "[]")
        new = [f for f in bad if f not in old]
        check = "violations" if old or bad else "ok"
        self.store.update_call(call_id, scope_check=f"shared({shared})" if shared else check,
                               scope_violations=json.dumps(old + new, ensure_ascii=False))
        if new:
            self._notify(c["caller_id"], f"{call_id} 越界改动 {len(new)} 个文件（不在写入范围内）："
                         + "、".join(new[:5]) + ("…" if len(new) > 5 else ""))
        return root, sorted(after - before[1])

    async def _encoding_check(self, call_id: str, changed: tuple[str, list[str]] | None, output: str) -> None:
        """交付检查：新改动的文本文件和子进程输出里有没有疑似乱码（只提示，不改文件）。"""
        issues: list[dict] = []
        if "\ufffd" in (output or ""):
            issues.append({"file": "(输出)", "problem": "子进程输出含替换字符，可能是控制台代码页问题"})
        if changed:
            root, files = changed
            todo = [f for f in files if os.path.splitext(f)[1].lower() in TEXT_EXTS][:50]
            for f in todo:
                p = await asyncio.to_thread(self._file_problem, os.path.join(root, f))
                if p:
                    issues.append({"file": f, "problem": p})
        if not issues:
            return
        c = self.store.call(call_id) or {}
        old = json.loads(c.get("encoding_issues") or "[]")
        new = [i for i in issues if i not in old]
        self.store.update_call(call_id, encoding_issues=json.dumps(old + new, ensure_ascii=False))
        if new:
            self._notify(c["caller_id"], f"{call_id} 编码可疑 {len(new)} 处："
                         + "、".join(i["file"] for i in new[:5]) + ("…" if len(new) > 5 else ""))

    @staticmethod
    def _file_problem(path: str) -> str | None:
        try:
            if os.path.getsize(path) >= 2 * 1024 * 1024:
                return None
            raw = open(path, "rb").read()
        except OSError:
            return None
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            return "不是合法 UTF-8（可能是 GBK 等其它编码）"
        if "\ufffd" in text:
            return "含替换字符 U+FFFD，中文可能已损坏"
        if re.search(r"\?{2,}", text) and not re.search(r"[\u4e00-\u9fff]", text):
            return "出现连续的 ?? 且没有中文，疑似中文被转成问号（启发式）"
        return None

    def _team_event(self, c: dict, roles: dict, tid: str, info: dict) -> None:
        # 和取消串行，避免取消后迟到的 spawn 留下 working。
        with self.team_lock:
            if self.store.call(c["id"])["status"] not in ("running", "waiting_for_parent"):
                return
            parent = c["callee_id"]
            member = next((a for a in self.store.team_members(parent) if a["thread_id"] == tid), None)
            name = info.get("name") or (member or {}).get("team_name") or ""
            role = roles.get(name, {})
            resp = role.get("responsibility", "未命名子 agent")
            if not member:
                member = self.store.register(c["platform"], resp, role="sub", parent_id=parent)
            self.store._x("""UPDATE agents SET thread_id=?, team_name=?, tokens=COALESCE(?, tokens)
                             WHERE id=?""", (tid, name, info.get("tokens"), member["id"]))
            self.store.set_status(member["id"], info.get("status", member["status"]), responsibility=resp,
                                  summary=info.get("summary", member["summary"])[:200],
                                  model=info.get("model") or role.get("model", ""),
                                  effort=info.get("effort") or role.get("effort", ""))

    def _team_result(self, c: dict) -> dict:
        members = self.store.team_members(c["callee_id"])
        rows = []
        for role in json.loads(c["team"]):
            member = next((a for a in members if a["team_name"] == role["name"]), None)
            if member:
                members.remove(member)
            else:
                rows.append(dict(name=role["name"], agent_id=None, status="not_spawned",
                                 model=role.get("model"), effort=role.get("effort"), tokens=None, summary=""))
                continue
            rows.append(self._member_row(member))
        rows.extend(self._member_row(a) for a in members)
        result = {"team": rows}
        if c.get("tokens_source") != "not_started" and (
                any(a["agent_id"] and a["tokens"] is None for a in rows)
                or (c.get("ended_at") and (self.store.agent(c["callee_id"]) or {}).get("tokens") is None)):
            result["tokens_partial"] = True
        return result

    @staticmethod
    def _member_row(a: dict) -> dict:
        return dict(name=a["team_name"], agent_id=a["id"], status=a["status"], model=a["model"],
                    effort=a["effort"], tokens=a["tokens"], summary=a["summary"][:200])

    def _call_extras(self, c: dict) -> dict:
        r: dict[str, Any] = {}
        if c.get("tokens_partial"):
            r["tokens_partial"] = True
        if c.get("prior_call_id"):
            r.update(prior_call_id=c["prior_call_id"], reworks=c["reworks"])
        if c["status"] == "done":
            r["decision"] = c.get("decision", "pending")
            if c.get("acceptance_note"):
                r["acceptance_note"] = c["acceptance_note"]
        if c.get("team"):
            r.update(self._team_result(c))
        if c.get("model"):
            r["model"] = c["model"]
            r["model_source"] = c.get("model_source") or "default"
        if c.get("effort"):
            r["effort"] = c["effort"]
        if c.get("effort_source"):
            r["effort_source"] = c["effort_source"]
        enc = json.loads(c.get("encoding_issues") or "[]")
        if enc:
            r["encoding_issues"] = enc[:20]
        if c.get("scope_report"):
            r["scope_report"] = json.loads(c["scope_report"])
        viol = json.loads(c.get("scope_violations") or "[]")
        if viol:
            r["scope_violations"] = viol[:20]
        if c.get("scope_check") and c["scope_check"] != "ok":
            r["scope_check"] = c["scope_check"]
        return r

    async def call(self, caller_id: str, platform: str, responsibility: str, task: str,
                   cwd: str, write: bool = False, timeout_min: int | None = None,
                   grant_write: bool = False, model: str = "",
                   write_paths: list[str] | None = None, effort: str = "",
                   requires: list[str] | None = None, team: list[dict] | None = None,
                   resume_call_id: str = "", rework_of: str = "") -> dict:
        """grant_write 只由自动化中台按规则传入（规则 mode=pr，且 cwd 是工单的 worktree）。
        其它 write=True 的调用：开了全局开关 AGENTHUB_ALLOW_WRITE 就直接写；否则先挂在控制台
        「待你决定」里，等用户对这一个请求选 允许写入 / 只读运行 / 拒绝。"""
        caller = self.store.agent(caller_id)
        if not caller:
            return {"error": f"未知 caller_id {caller_id}，先 hub_register"}
        if platform not in self.specs:
            return {"error": f"未知平台 {platform}，可选 {sorted(self.specs)}"}
        if team is not None:
            if not self.supports_team(platform):
                return {"error": f"{platform} 不支持 team"}
            error = runner.validate_team(team)
            if error:
                return {"error": error}
        caps = self.specs[platform].get("capabilities") or {}
        for need in requires or []:
            if caps.get(need) is False:   # 只拦明确为 false 的，没声明就放行
                return {"error": f"{platform} 不支持 {need}（原因：{caps.get('notes') or '平台能力声明'}），"
                                 "请换平台或先 hub_preflight 确认"}
        if caller["depth"] + 1 > self.s.max_depth:
            return {"error": f"调用层数超过 {self.s.max_depth}，请自己完成或交回上级"}
        if not os.path.isdir(cwd):
            return {"error": f"cwd 不存在：{cwd}"}
        paths: list[str] = []
        if write:
            paths = self._resolve_paths(cwd, write_paths)
            clash = self._scope_conflict(paths)
            if clash:
                return {"error": clash}
        ask = write and not (self.allow_write or grant_write)
        grant_id = self._match_grant(platform, [_norm(cwd)] + paths) if ask else None
        if grant_id:
            ask = False   # 命中控制台给的授权：直接写，只在 write_decision 里留痕
        by_autopilot = ask and self.autopilot.active("write")
        if by_autopilot:
            ask = False   # 托管模式：不挂到控制台，直接允许写入，write_decision 记成 autopilot
        bridged = self.specs[platform].get("mode") == "bridge"
        if bridged and not self.bridge_online(platform):
            return {"error": f"{platform} 的桥接不在线：请先打开 {platform} 并启用 AgentHub 桥接"
                             "（见 config/snippets/antigravity.md），或换别的平台"}
        # 校验到 start_call 占用之间不能 await，审批和排队时也禁止分叉。
        old = None
        if resume_call_id:
            old = self.store.call(resume_call_id)
            spec = self.specs[platform]
            if not old or old["caller_id"] != caller_id:
                return {"error": "原调用不存在或 caller_id 不同"}
            if old["platform"] != platform or not old["cwd"] or _norm(old["cwd"]) != _norm(cwd):
                return {"error": "续跑要求 platform 和 cwd 相同"}
            if old["status"] != "done" or not old["session_id"]:
                return {"error": "原调用必须已完成且有 session_id"}
            if bridged or not runner.can_resume(spec) or old["team"] or team:
                return {"error": "平台不支持续跑或调用带 team"}
            if old["write_flag"] != int(write) or (write and set(paths) != set(json.loads(old["write_paths"] or "[]"))):
                return {"error": "续跑要求 write 和 write_paths 相同"}
            if not old["ended_at"] or time.time() - old["ended_at"] > spec.get("resume_within_min", 20) * 60:
                return {"error": "原调用已超过续跑时限"}
            if spec.get("tokens_cumulative") and old["session_tokens"] is None:
                return {"error": "原调用缺少 session_tokens"}
            model, effort = (model or "").strip(), (effort or "").strip()
            old_model, old_effort = old["model_req"] or "", old["effort"] or ""
            if (model and model != old_model) or (effort and effort != old_effort):
                return {"error": "续跑要求 model 和 effort 相同"}
            model, effort = old_model, old_effort
            if not self.store.session_available(old):
                return {"error": "会话正在使用或原调用不是最新一次调用"}
        if old and old.get("decision") == "changes" and not rework_of:
            rework_of = resume_call_id
        if rework_of:
            prior = self.store.call(rework_of)
            if (not prior or prior["caller_id"] != caller_id or prior["status"] != "done"
                    or (resume_call_id and rework_of != resume_call_id)):
                return {"error": "返工需同一发起者的已完成调用，续跑时须与原调用一致"}
        sub = self.store.register(platform, _clip(responsibility, 200), role="sub",
                                  parent_id=caller_id, status="waiting")
        call_id = self.store.start_call(caller_id, sub["id"], platform, sub["responsibility"], old)
        if rework_of:
            self.store.link_rework(call_id, rework_of)
        self.store.set_status(caller_id, "waiting", note=f"等待 {sub['id']}")
        self.store.update_call(call_id, cwd=cwd, team=json.dumps(team, ensure_ascii=False) if team else None)
        if write:
            self.store.update_call(call_id, write_paths=json.dumps(paths, ensure_ascii=False))
            if grant_id:
                self.store.update_call(call_id, write_decision=f"grant:{grant_id}")
            elif by_autopilot:
                self.store.update_call(call_id, write_decision="autopilot")
                self.autopilot.record("write", call_id, f"{platform} · {sub['responsibility']} · {cwd}")
                self.store.send("agenthub", caller_id, f"{call_id} 写权限：{WRITE_NOTICE['autopilot']}")
        self.events[call_id] = asyncio.Event()
        if not bridged:
            self.running_cli.add(call_id)   # 子进程还没真正启动前就算"这一轮在跑"
        timeout_s = 60 * (timeout_min or self.s.default_timeout_min)
        model = normalize_model(model) if bridged else (model or "").strip()   # 档位别名只对桥接平台有意义
        effort = (effort or "").strip()
        effort_source = ""
        if effort:
            effort_source = "requested" if not bridged and self.specs[platform].get("effort_args") else "ignored"
        elif not bridged and not old:
            spec = self.specs[platform]
            readonly = spec.get("default_effort_readonly") if not write else None
            effort = str(readonly or spec.get("default_effort") or "").strip()
            if effort:
                effort_source = "default"
        asked_model = bool(model)
        if not bridged and not old:   # 命令行平台：没指定就用 agents.json 的 default_model
            model = model or str(self.specs[platform].get("default_model") or "").strip()
        shown_model = model or self.specs[platform].get("model", "")
        model_source = "requested" if asked_model else "default"
        self.store.update_call(call_id, model_req=model, effort=effort, effort_source=effort_source,
                               model=shown_model, model_source=model_source)
        job = (call_id, sub["id"], caller_id, platform, task, cwd, timeout_s, model)
        if ask:
            self.write_requests[call_id] = {
                "call_id": call_id, "sub_agent_id": sub["id"], "caller_id": caller_id,
                "caller_platform": caller["platform"], "caller_resp": caller["responsibility"],
                "platform": platform, "responsibility": sub["responsibility"],
                "task": _clip(task, 2000), "cwd": cwd, "model": shown_model, "model_source": model_source,
                "effort": effort, "effort_source": effort_source, "write_paths": paths,
                "path_options": self._path_options(cwd),
                "team": [{"name": m["name"], "responsibility": m["responsibility"]} for m in team or []],
                "asked_at": time.time(), "expires_at": time.time() + self.WRITE_ASK_SEC,
                "decision": "", "event": asyncio.Event()}
            self.store.set_status(sub["id"], "waiting", note="等待你授权写权限")
            coro = self._ask_write(job)
        else:
            coro = self._start(job, write)
        t = asyncio.create_task(coro)
        self.tasks.add(t)
        t.add_done_callback(self.tasks.discard)
        result = {"call_id": call_id, "sub_agent_id": sub["id"]}
        if old:
            result["resumed_from"] = resume_call_id
        if ask:
            return {**result, "write": "pending",
                    "note": "写权限要等用户在 AgentHub 控制台批准；用 hub_result 等结果即可，"
                            "用户也可能改成只读运行或拒绝"}
        return result

    def _start(self, job: tuple, write: bool):
        call_id, sub_id, caller_id, platform, task, cwd, timeout_s, model = job
        if self.specs[platform].get("mode") == "bridge":
            return self._run_bridge(call_id, sub_id, caller_id, platform, task, cwd,
                                    write, timeout_s, model)
        return self._run(call_id, sub_id, caller_id, platform, task, cwd, write, timeout_s)

    async def ask(self, agent_id: str, question: str, wait_sec: int = 0) -> dict:
        """子 agent 向上级提问。wait_sec=0：登记问题后让子 agent 结束本轮，等上级 hub_continue；
        wait_sec>0：在这里阻塞等答复（能长时间阻塞的平台用）。"""
        question = (question or "").strip()
        if not question:
            return {"error": "question 不能为空"}
        if len(question) > self.s.max_message_chars:
            return {"error": f"问题超过 {self.s.max_message_chars} 字，请精简到只问要上级决定的点"}
        if not self.store.agent(agent_id):
            return {"error": f"未知 agent_id {agent_id}"}
        c = self.store.active_call_of(agent_id)
        if not c:
            return {"error": "你没有进行中的调用，不需要 hub_ask；可直接 hub_send 或 hub_done"}
        call_id = c["id"]
        if c["status"] == "running" or c["question"] != question:   # 同一个问题重复问不重复通知
            self.store.update_call(call_id, status="waiting_for_parent", question=question,
                                   asked_at=time.time())
            self.store.set_status(agent_id, "waiting", note="等上级答复")
            self.ask_futures.pop(call_id, None)
            ev = self.events.get(call_id)
            if ev:
                ev.set()   # 让在 hub_result 里等的上级马上返回
        if wait_sec <= 0:
            return {"ok": True, "note": "问题已交给上级。现在结束本轮，把进度写进笔记；"
                                        "上级答复后会用原会话唤醒你继续"}
        fut = self.ask_futures.get(call_id)
        if fut is None or fut.done():
            fut = self.ask_futures[call_id] = asyncio.get_running_loop().create_future()
        self.ask_waiting.add(call_id)
        try:
            reply = await asyncio.wait_for(asyncio.shield(fut), timeout=min(wait_sec, 300))
        except asyncio.TimeoutError:
            return {"reply": None, "note": "上级还没答复，可再调 hub_ask 同样问题继续等，或结束本轮"}
        finally:
            self.ask_waiting.discard(call_id)
        self.ask_futures.pop(call_id, None)
        if reply is CANCELLED:
            return {"reply": None, "cancelled": True}
        return {"reply": reply}

    async def continue_call(self, caller_id: str, call_id: str, reply: str) -> dict:
        """上级答复子 agent 的提问：优先交给正在阻塞等的子 agent，其次用会话续跑，最后走信箱。"""
        self._expire_waiting()
        c = self.store.call(call_id)
        if not c:
            return {"error": f"未知 call_id {call_id}"}
        if c["caller_id"] != caller_id:
            return {"error": "只有发起这个调用的上级才能答复"}
        if c["status"] != "waiting_for_parent":
            return {"error": f"这个调用现在是 {c['status']}，不是 waiting_for_parent，不需要答复"}
        reply = (reply or "").strip()
        if not reply:
            return {"error": "reply 不能为空"}
        if len(reply) > self.s.max_message_chars:
            return {"error": f"答复超过 {self.s.max_message_chars} 字，请只写结论"}
        sub_id, platform = c["callee_id"], c["platform"]
        spec = self.specs.get(platform) or {}
        fut = self.ask_futures.get(call_id)
        live = call_id in self.ask_waiting and fut is not None and not fut.done()
        resume = (not live and c.get("session_id") and spec.get("mode") != "bridge"
                  and can_resume(spec) and c.get("cwd") and os.path.isdir(c["cwd"]))
        if not live and call_id in self.running_cli:
            return {"error": "子 agent 这一轮还没结束，几秒后再 hub_continue"}
        self.store.update_call(call_id, status="running", question=None, asked_at=None)
        self.store.set_status(sub_id, "working", note="上级已答复")
        self.store.set_status(caller_id, "waiting", note=f"等待 {sub_id}")
        ev = self.events.get(call_id)
        if ev:
            ev.clear()
        else:
            self.events[call_id] = asyncio.Event()
        if live:
            fut.set_result(reply)
            return {"ok": True, "call_id": call_id, "mode": "live"}
        self.ask_futures.pop(call_id, None)
        if resume:
            prompt = f"[AgentHub] 上级答复：{reply}\n继续完成原任务，结束前 hub_done。"
            t = asyncio.create_task(self._run(
                call_id, sub_id, caller_id, platform, prompt, c["cwd"], bool(c.get("write_flag")),
                c.get("timeout_s") or 60 * self.s.default_timeout_min,
                resume_session=c["session_id"]))
            self.tasks.add(t)
            t.add_done_callback(self.tasks.discard)
            return {"ok": True, "call_id": call_id, "mode": "resume"}
        self.store.send(caller_id, sub_id, reply)
        return {"ok": True, "call_id": call_id, "mode": "inbox", "delivered": "inbox",
                "note": "子 agent 需自己 hub_inbox 取答复"}

    async def _ask_write(self, job: tuple) -> None:
        """等用户对这一个请求做决定，再按决定启动（或直接结束）。"""
        call_id, sub_id, caller_id, platform, task, cwd, timeout_s, model = job
        req = self.write_requests.get(call_id)
        if not req:  # 用户在事件循环启动审批协程之前已取消
            return
        try:
            await asyncio.wait_for(req["event"].wait(), timeout=self.WRITE_ASK_SEC)
        except asyncio.TimeoutError:
            req["decision"] = "timeout"
        finally:
            self.write_requests.pop(call_id, None)
        decision = req["decision"]
        if decision == "cancel":   # 已被 cancel 收尾
            return
        self.store.update_call(call_id, write_decision="autopilot" if req.get("autopilot") else decision)
        notice = f"{call_id} 写权限：{WRITE_NOTICE['autopilot' if req.get('autopilot') else decision]}"
        self.store.send("agenthub", caller_id, notice)   # 系统消息，发件人不是真实 agent
        if decision == "allow":
            self.store.set_status(sub_id, "waiting", note="托管模式已允许写入" if req.get("autopilot") else "你已允许写入")
            await self._start(job, True)
            return
        if decision == "readonly":
            self.store.update_call(call_id, write_paths=None)   # 只读运行不占写入范围
            self.store.set_status(sub_id, "waiting", note="你选择了只读运行")
            task = ("（用户没有授予写权限，这次只读运行：不要修改任何文件，"
                    "需要改的地方写成具体建议交回。）\n" + task)
            await self._start((call_id, sub_id, caller_id, platform, task, cwd, timeout_s, model),
                              False)
            return
        why = ("用户拒绝了写权限，子 agent 没有启动" if decision == "deny"
               else f"等了 {self.WRITE_ASK_SEC // 60} 分钟没人授权写权限，子 agent 没有启动")
        try:
            self.running_cli.discard(call_id)
            self.store.update_call(call_id, resumed_from=None, session_id=None, tokens_source="not_started")
            self._finish_call(call_id, "failed", why, why, 0)
            self.store.set_status(sub_id, "failed", note=why, summary=why)
            caller = self.store.agent(caller_id)
            if caller and caller["status"] == "waiting":
                self.store.set_status(caller_id, "working", note="")
        finally:
            ev = self.events.get(call_id)
            if ev:
                ev.set()

    def decide_write(self, call_id: str, action: str, hours: Any = None, path: str = "",
                     scope: int = 0) -> dict:
        """控制台对某个请求的写权限做决定：allow | readonly | deny。"""
        if action not in self.WRITE_ACTIONS:
            return {"error": f"action 只能是 {'|'.join(self.WRITE_ACTIONS)}"}
        req = self.write_requests.get(call_id)
        if not req or req["decision"]:
            return {"error": "这个请求已经处理过或已过期"}
        out: dict[str, Any] = {}
        if action == "allow_grant":
            # 允许，并在 hours 小时内放行同平台在 path（默认请求的 cwd，scope 选上 1/2 级）下的写入
            try:
                idx = int(scope or 0)
            except (TypeError, ValueError):
                return {"error": "scope 要是 0、1 或 2"}
            opts = req["path_options"]
            gpath = _norm(path) if path else opts[min(max(idx, 0), len(opts) - 1)]
            if not all(_under(p, gpath) for p in [_norm(req["cwd"])] + req["write_paths"]):
                return {"error": "授权目录必须包含这次请求的工作目录和写入范围"}
            g = self.add_grant(req["platform"], gpath, hours if hours is not None else 1)
            if "error" in g:
                return g
            out = {"grant_id": g["id"], "grant_path": gpath}
            action = "allow"
            req["grant_id"] = g["id"]
            decision_text = self.WRITE_ACTIONS["allow_grant"]
        else:
            decision_text = self.WRITE_ACTIONS[action]
        req["decision"] = action
        req["event"].set()
        return {"ok": True, "call_id": call_id, "decision": decision_text, **out}

    # ---------- 远程托管模式 ----------
    def autopilot_start(self, hours: Any, scopes: Any = None) -> dict:
        r = self.autopilot.start(hours, scopes)
        if "error" not in r:
            self.autopilot_sweep()
            self.auto.kick()
            r = {**r, **self.autopilot.get()}
        return r

    def autopilot_stop(self) -> dict:
        return self.autopilot.stop()

    def autopilot_sweep(self) -> int:
        """把已经挂着的请求按托管规则处理掉（开启托管时、调度循环里都会调）。返回处理了几个。"""
        n = 0
        if self.autopilot.active("write"):
            for r in list(self.write_requests.values()):
                if r["decision"]:
                    continue
                r["decision"], r["autopilot"] = "allow", True
                r["event"].set()
                self.autopilot.record("write", r["call_id"], f"{r['platform']} · {r['responsibility']} · {r['cwd']}")
                n += 1
        return n + self.auto.autopilot_sweep()

    def write_pending(self) -> list[dict]:
        return [{k: v for k, v in r.items() if k != "event"}
                for r in sorted(self.write_requests.values(), key=lambda r: r["asked_at"])
                if not r["decision"]]

    def _sub_prompt(self, sub_id: str, caller_id: str, platform: str, task: str,
                    write_paths: list[str] | None = None, team: list[dict] | None = None, *, cwd: str) -> str:
        a = self.store.agent(sub_id)
        note = f".agenthub/notes/{sub_id}.md"
        bridge = self.specs.get(platform, {}).get("mode") == "bridge"
        if not write_paths:
            instruction = "只读任务：不写任何文件，包括笔记" + ("。" if bridge else "；结论和依据写在最终回复里。")
        elif any(_under(_norm(os.path.join(cwd, note)), p) for p in write_paths):
            instruction = f"过程记录写到 {note}。"
        else:
            instruction = "不写笔记文件。"
        scope = (f"只允许修改：{'、'.join(write_paths)}，越界会被平台记录并报告给上级。"
                 "要改范围外的文件先用 hub_ask 问上级。\n"
                 + "在 PowerShell 里写文件用 -Encoding utf8（或 [IO.File]::WriteAllText 指定 UTF8），"
                   "不要用 > 重定向写中文。\n" if write_paths else "")
        if team:
            scope += ("你是组长，每个角色各派一个子 agent，能并行就并行，有先后依赖按顺序。"
                      "不要替他们干，写文件时给每个角色分配不重叠的文件，等全部完成再汇总。\n")
            for role in team:
                scope += (f"agent_type={role['name']} task_name={role['name']}：{role['responsibility']}\n"
                          f"{role.get('instructions', '')}\n")
        else:
            scope += "原则上自己完成，不往下派活。\n"
        report = ("桥接平台最终回复交不回来，上级必须知道的都写进 summary。" if bridge else
                  "summary 要能独立看懂（做了什么、结果、产出在哪）。最终回复写结论、依据和产出文件路径，"
                  "依据和细节只写在最终回复，不重复摘要。")
        return (
            f"[AgentHub] 你是子 agent，agent_id={sub_id}，平台={platform}，上级={caller_id}。\n"
            f"职责：{a['responsibility'] if a else ''}\n"
            "规则已写全，不用读 agenthub-protocol skill，不用 hub_register。"
            f"hub_status 只在长任务换阶段时用，短任务不用。{instruction}\n"
            "一般的话用 hub_send(to_id='parent')，要上级决定才能继续时用 hub_ask(agent_id, question)。"
            "命令行下 hub_ask 后直接结束本轮，上级答复后会唤醒你。\n"
            "做不下去就写明卡在哪、试过什么，不要瞎猜。"
            f"结束前调用 hub_done(agent_id, summary<=500字)。{report}"
            "引用写 路径:行号，不贴大段代码和日志。PowerShell 读中文文件加 -Encoding UTF8。\n"
            + scope + "\n任务：\n" + task
        )

    async def _run(self, call_id: str, sub_id: str, caller_id: str, platform: str, task: str,
                   cwd: str, write: bool, timeout_s: float,
                   resume_session: str | None = None) -> None:
        """跑一轮命令行子 agent。resume_session 不为空时是续跑，task 就是给它的完整提示。"""
        self.running_cli.add(call_id)
        try:
            if (self.store.call(call_id) or {}).get("status") == "cancelled":
                return   # 还没启动就被取消了
            self.store.update_call(call_id, cwd=cwd, write_flag=int(write), timeout_s=timeout_s)
            async with self.sem:
                if (self.store.call(call_id) or {}).get("status") == "cancelled":
                    return
                self.store.set_status(sub_id, "working", note="运行中")
                paths = json.loads((self.store.call(call_id) or {}).get("write_paths") or "[]") if write else []
                before = await asyncio.to_thread(_git_state, cwd) if paths else None
                c0 = self.store.call(call_id) or {}
                protected = await self._protected_start(c0, paths) if write else None
                if self.store.call(call_id)["status"] == "cancelled":
                    return
                team = json.loads(c0.get("team") or "[]")
                prompt = task if resume_session else self._sub_prompt(sub_id, caller_id, platform, task, paths, team, cwd=cwd)
                session = resume_session or c0.get("session_id")
                if session and not resume_session:
                    prompt = ("这是同一会话里新的一次 AgentHub 调用。之前的 agent_id、上级、写入范围、"
                              "笔记路径和交付结果都作废，以下面为准。之前读过的文件可能已变，要用到的请重新读。\n"
                              + prompt)
                kw = {k: v for k, v in (("resume_session_id", session), ("model", c0.get("model_req")),
                                        ("effort", c0.get("effort"))) if v}
                try:
                    if team:
                        roles = {role["name"]: role for role in team}
                        kw.update(team=runner.write_roles(self.s.data_dir / "teams" / call_id, team),
                                  known_threads=[a["thread_id"] for a in self.store.team_members(sub_id)],
                                  on_event=lambda tid, info: self._team_event(c0, roles, tid, info))
                    res = await asyncio.to_thread(
                        run_agent, self.specs[platform], prompt, cwd, write, timeout_s,
                        {"AGENTHUB_AGENT_ID": sub_id, "AGENTHUB_PARENT_ID": caller_id}, **kw)
                except Exception as e:  # 防止后台任务静默失败
                    res = RunResult("failed", f"AgentHub 内部错误：{e}")
            c = self.store.call(call_id) or {}
            if c.get("status") == "cancelled":
                return   # 已被取消，收尾由 cancel 做过了，这里只清理
            if protected:
                await self._protected_end(c, paths, protected)
                c = self.store.call(call_id) or {}
                if c.get("status") == "cancelled":
                    return
            changed = await self._scope_check(call_id, cwd, before)
            await self._encoding_check(call_id, changed, res.output)
            if (self.store.call(call_id) or {}).get("status") == "cancelled":
                return
            if res.model:
                self.store.update_call(call_id, model=res.model, model_source="reported")
            if res.effort:
                self.store.update_call(call_id, effort=res.effort, effort_source="reported")
            if res.session_id:
                self.store.update_call(call_id, session_id=res.session_id)
            prev = c.get("tokens")
            if team:
                self.store.close_team(sub_id, "done" if res.status == "done" else "failed")
                # 同一会话的 rollout 是累计值，按线程重算，避免续跑重复记账。
                leader = (self.store.agent(sub_id) or {}).get("tokens")
                if res.tokens is not None:
                    leader = leader + res.tokens if leader and res.tokens < leader else res.tokens
                    self.store._x("UPDATE agents SET tokens=? WHERE id=?", (leader, sub_id))
                usage = [leader] + [a["tokens"] for a in self.store.team_members(sub_id)]
                tokens = sum(n for n in usage if n is not None) if any(n is not None for n in usage) else None
                self.store.update_call(call_id, tokens_partial=res.tokens is None or None in usage)
            elif self.specs[platform].get("tokens_cumulative"):
                base = c["session_tokens_base"]
                tokens = prev
                # 换会话、缺数或回退时保留已确认用量，但不能再用旧累计值跨调用续跑。
                # 同一会话之后给出有效累计值，可补齐中间缺数。换会话后新累计值再大也无法补齐。
                changed = c.get("tokens_source") == "prior_session" or (
                    session and res.session_id and session != res.session_id)
                if not changed and res.tokens is not None and res.tokens >= max(
                        c["session_tokens"] or 0, base + (prev or 0)):
                    tokens = res.tokens - base
                    self.store.update_call(call_id, session_tokens=res.tokens, tokens_partial=False)
                else:
                    self.store.update_call(call_id, session_tokens=None, tokens_partial=True,
                                           tokens_source="prior_session" if changed else c.get("tokens_source"))
            else:
                tokens = res.tokens if prev is None else prev + (res.tokens or 0)
                # 非累计平台后续只上报本轮用量，无法补回缺失的轮次。
                if res.tokens is None:
                    self.store.update_call(call_id, tokens_partial=True)
            output = res.output
            if resume_session and c.get("output"):   # 续跑：保留提问那轮的输出，完整过程都在
                output = f"{c['output']}\n\n{RESUME_SEP}\n\n{res.output}"
            sub_done = (self.store.agent(sub_id) or {}).get("status") == "done"
            if c.get("status") == "waiting_for_parent" and res.status == "done" and not sub_done:
                # 子 agent 提问后正常结束本轮：不收尾，留着会话 id 等上级 hub_continue
                # （若它提问后没停、继续干完并 hub_done，就按正常完成收尾）
                self.store.update_call(call_id, output=output, tokens=tokens)
                self.store.set_status(sub_id, "waiting", note="等上级答复")
                return
            sub = self.store.agent(sub_id) or {}
            summary = sub.get("summary") or _clip(res.output, self.s.max_summary_chars)
            self._finish_call(call_id, res.status, summary, output, tokens)
            self.store.set_status(sub_id, "done" if res.status == "done" else "failed",
                                  note=res.status, summary=summary)
            caller = self.store.agent(caller_id)
            if caller and caller["status"] == "waiting":
                self.store.set_status(caller_id, "working", note="")
        finally:
            self.running_cli.discard(call_id)
            ev = self.events.get(call_id)
            if ev:
                ev.set()

    async def _bridge_model(self, call_id: str, spec: dict) -> None:
        """桥接调用收尾前，把档位（flash）换成对话里实际用的模型。"""
        if spec.get("model_from") != "antigravity-db":
            return
        c = self.store.call(call_id) or {}
        used = await asyncio.to_thread(antigravity_model, c.get("session_id"))
        if used:
            asked = c.get("model_req") or ""
            # 指定了 xxx-xhigh 而库里只写 xxx：保留更具体的名字
            self.store.update_call(call_id, model=asked if asked.startswith(f"{used}-") else used,
                                   model_source="reported")

    async def _run_bridge(self, call_id: str, sub_id: str, caller_id: str, platform: str,
                          task: str, cwd: str, write: bool, timeout_s: float,
                          model: str = "") -> None:
        """不占并发名额（对方自己跑），只排队并等子 agent 的 hub_done。"""
        self.store.update_call(call_id, write_flag=int(write))
        spec = self.specs[platform]
        paths = json.loads((self.store.call(call_id) or {}).get("write_paths") or "[]") if write else []
        before = await asyncio.to_thread(_git_state, cwd) if paths else None
        prompt = self._sub_prompt(sub_id, caller_id, platform, task, paths, cwd=cwd) + (
            f"\n\n工作目录：{cwd}（用绝对路径读文件）。"
            + ("仅限上述写入范围。" if write else "只读：不要修改任何文件。")
            + "完成后务必先调用 agenthub 的 hub_done 交回结论，否则上级拿不到结果。")
        self.bridge_jobs.setdefault(platform, []).append({
            "call_id": call_id, "sub_agent_id": sub_id, "prompt": prompt, "cwd": cwd,
            "model": model or spec.get("model", ""), "title": f"AgentHub {sub_id}"})
        status, output = "timeout", "超时：子 agent 没有在时限内调用 hub_done"
        deadline = time.monotonic() + timeout_s
        grace_until = None
        try:
            while time.monotonic() < deadline:
                await asyncio.sleep(1)
                cur = self.store.call(call_id) or {}
                if cur.get("status") not in ("running", "waiting_for_parent"):
                    return   # 已被别处收尾（例如等上级答复超时）
                sub = self.store.agent(sub_id) or {}
                if cur["status"] == "waiting_for_parent" and sub.get("status") != "done":
                    deadline += 1      # 等上级答复期间不计超时（上限由 parent_wait_hours 管）
                    grace_until = None
                    continue
                if sub.get("status") == "done":
                    status, output = "done", sub.get("summary") or ""
                    break
                ev = self.bridge_events.get(call_id) or {}
                if ev.get("status") == "failed":
                    status, output = "failed", ev.get("info") or "桥接开对话失败"
                    break
                if ev.get("status") == "finished":
                    # 对话已停但还没 hub_done：给 20 秒余量，之后按失败处理并带上对话摘要
                    grace_until = grace_until or time.monotonic() + 20
                    if time.monotonic() > grace_until:
                        status = "failed"
                        output = "对话结束但没有调用 hub_done。对话摘要：" + (ev.get("info") or "无")
                        break
            if status == "timeout":
                q = self.bridge_jobs.get(platform) or []
                self.bridge_jobs[platform] = [j for j in q if j["call_id"] != call_id]
            summary = _clip(output, self.s.max_summary_chars)
            changed = await self._scope_check(call_id, cwd, before)
            await self._encoding_check(call_id, changed, output)
            await self._bridge_model(call_id, spec)
            self._finish_call(call_id, status, summary, output, (self.store.call(call_id) or {}).get("tokens"))
            self.store.set_status(sub_id, "done" if status == "done" else "failed",
                                  note=status, summary=summary)
            caller = self.store.agent(caller_id)
            if caller and caller["status"] == "waiting":
                self.store.set_status(caller_id, "working", note="")
        finally:
            self.bridge_events.pop(call_id, None)
            ev = self.events.get(call_id)
            if ev:
                ev.set()

    async def result(self, call_id: str, wait_sec: int = 0) -> dict:
        self._expire_waiting()
        c = self.store.call(call_id)
        if not c:
            return {"error": f"未知 call_id {call_id}"}
        if c["status"] == "running" and wait_sec > 0 and call_id in self.events:
            deadline = time.monotonic() + min(wait_sec, 300)
            while c["status"] == "running":
                left = deadline - time.monotonic()
                ev = self.events.get(call_id)
                if left <= 0 or ev is None:
                    break
                ev.clear()   # clear 和读状态之间没有 await，不会漏掉通知
                c = self.store.call(call_id)
                if c["status"] != "running":
                    break
                try:
                    await asyncio.wait_for(ev.wait(), timeout=left)
                except asyncio.TimeoutError:
                    pass
                c = self.store.call(call_id)
        elapsed = int(time.time() - c["started_at"])
        if c["status"] == "waiting_for_parent":
            return {"status": "waiting_for_parent", "question": c["question"],
                    "sub_agent_id": c["callee_id"], "elapsed_sec": elapsed,
                    "hint": "用 hub_continue(caller_id, call_id, reply) 答复",
                    **await self._progress(c)}
        if c["status"] == "running":
            r = {"status": "running", "sub_agent_id": c["callee_id"], "elapsed_sec": elapsed,
                 **await self._progress(c)}
            if call_id in self.write_requests:
                r["write"] = "pending"
                r["note"] = "还在等用户在控制台授权写权限"
            return r
        self.events.pop(call_id, None)
        out = self.store.take_output(call_id)
        r = {"status": c["status"], "summary": c["summary"],
             "output": out if out is not None else "(已取过，完整输出见 output_path)",
             "duration_sec": int((c["ended_at"] or c["started_at"]) - c["started_at"]),
             "tokens": c["tokens"]}
        if c.get("output_path"):
            r["output_path"] = c["output_path"]
        if c.get("write_decision"):
            r["write_decision"] = c["write_decision"]
        r.update(self._call_extras(c))
        spec = self.specs.get(c["platform"]) or {}
        cli = spec.get("mode") != "bridge"
        ignored = []
        if c.get("effort_source") == "ignored" or (
                not c.get("effort_source") and c.get("effort") and cli and not spec.get("effort_args")):
            ignored.append("effort")
        if cli and c.get("model_req") and not spec.get("model_args"):
            ignored.append("model")
        if ignored:
            r["note"] = "该平台忽略 " + "、".join(ignored)
        return r

    @staticmethod
    def _git_changes(cwd: str) -> list[str] | None:
        try:
            p = subprocess.run(["git", "status", "--porcelain"], cwd=cwd, capture_output=True,
                               text=True, encoding="utf-8", errors="replace", timeout=3)
        except (OSError, subprocess.SubprocessError):
            return None
        if p.returncode != 0:
            return None
        return [ln[3:] for ln in p.stdout.splitlines() if len(ln) > 3][:20]

    async def _progress(self, c: dict) -> dict:
        """运行中/等答复时附带的进度：心跳、最近备注、改动文件。"""
        r: dict[str, Any] = {}
        a = self.store.agent(c["callee_id"])
        if a:
            r["heartbeat_sec"] = int(time.time() - a["last_seen"])
            r["note"] = a["note"]
        if c.get("write_decision"):
            r["write_decision"] = c["write_decision"]
        r.update(self._call_extras(c))
        if c.get("cwd") and os.path.isdir(c["cwd"]):
            files = await asyncio.to_thread(self._git_changes, c["cwd"])
            if files:
                r["changed_files"] = files
        return r

    def cancel(self, caller_id: str | None, call_id: str, reason: str = "") -> dict:
        """取消一个进行中的调用。caller_id=None 表示控制台取消（不校验调用方）。"""
        c = self.store.call(call_id)
        if not c:
            return {"error": f"未知 call_id {call_id}"}
        if caller_id is not None and c["caller_id"] != caller_id:
            return {"error": "只有发起这个调用的上级才能取消"}
        if c["status"] not in ("running", "waiting_for_parent"):
            return {"error": f"这个调用已结束（{c['status']}），无需取消"}
        who = "上级" if caller_id is not None else "控制台"
        why = f"已被取消：{_clip(reason, 200) or '无原因'}（{who}）"
        sub_id, platform = c["callee_id"], c["platform"]
        with self.team_lock:
            tokens = c["tokens"]
            if c.get("team"):
                self.store.close_team(sub_id, "failed")
                amounts = [a["tokens"] for a in self.store.team_members(sub_id) if a["tokens"] is not None]
                if amounts:
                    tokens = sum(amounts) + (self.store.agent(sub_id)["tokens"] or 0)
            self._finish_call(call_id, "cancelled", why, why, tokens)
        req = self.write_requests.pop(call_id, None)
        if req:
            req["decision"] = "cancel"
            req["event"].set()
        fut = self.ask_futures.pop(call_id, None)
        if fut and not fut.done():
            fut.set_result(CANCELLED)
        q = self.bridge_jobs.get(platform)
        if q:
            self.bridge_jobs[platform] = [j for j in q if j["call_id"] != call_id]
        proc = self.procs.get(sub_id)
        if proc:
            runner._kill_tree(proc)
        self.running_cli.discard(call_id)
        self.store.set_status(sub_id, "failed", note="已取消", summary=why)
        caller = self.store.agent(c["caller_id"])
        if caller and caller["status"] == "waiting":
            self.store.set_status(c["caller_id"], "working", note="")
        ev = self.events.get(call_id)
        if ev:
            ev.set()
        return {"ok": True, "call_id": call_id, "status": "cancelled"}

    def calls_brief(self, caller_id: str = "", status: str = "", limit: int = 20) -> dict:
        self._expire_waiting()
        statuses = ("running", "waiting_for_parent") if status == "active" else ((status,) if status else ())
        now = time.time()
        out = []
        for c in self.store.calls_list(caller_id, statuses, max(1, min(limit, 100))):
            a = self.store.agent(c["callee_id"]) or {}
            st = c["started_at"]
            r = {"call_id": c["id"], "platform": c["platform"], "responsibility": c["responsibility"],
                 "status": c["status"], "sub_agent_id": c["callee_id"],
                 "started_at": time.strftime("%H:%M:%S" if time.strftime("%Y%m%d", time.localtime(st))
                                             == time.strftime("%Y%m%d") else "%m-%d %H:%M",
                                             time.localtime(st)),
                 "tokens": c["tokens"]}
            if c["ended_at"]:
                r["duration_sec"] = int(c["ended_at"] - st)
            else:
                r["elapsed_sec"] = int(now - st)
                if a:
                    r["last_activity"] = int(now - a["last_seen"])
            if c["id"] in self.write_requests:
                r["write"] = "pending"
            if c["write_decision"]:
                r["write_decision"] = c["write_decision"]
            r.update(self._call_extras(c))
            if "scope_report" in r:
                r["scope_report"].pop("examples", None)
            if c["status"] == "waiting_for_parent":
                r["question"] = _clip(c["question"] or "", 100)
            out.append(r)
        return {"calls": out}

    def costs(self, days: Any = 7) -> dict:
        try:
            d = float(days)
        except (TypeError, ValueError):
            d = 7.0
        return self.store.costs(min(max(d, 0.01), 3650))

    def done(self, agent_id: str, summary: str, outcome: str = "", tokens: int | None = None) -> dict:
        if not self.store.agent(agent_id):
            return {"error": f"未知 agent_id {agent_id}"}
        outcome = (outcome or "").strip().lower()
        if outcome and outcome not in OUTCOMES:
            return {"error": f"outcome 只能是 {'|'.join(OUTCOMES)}"}
        if outcome:
            self.store.set_outcome(agent_id, outcome)
        summary = _clip(summary, self.s.max_summary_chars)
        pending = self.store.active_call_of(agent_id)
        if pending and tokens is not None and pending["id"] not in self.running_cli:
            # 自报 token（给拿不到用量的桥接平台用）；命令行子进程的用量由平台自己解析，不接受自报
            try:
                t = int(tokens)
            except (TypeError, ValueError):
                return {"error": "tokens 必须是整数"}
            if t < 0:
                return {"error": "tokens 不能为负"}
            self.store.update_call(pending["id"], tokens=t, tokens_source="self_reported")
            pending = {**pending, "tokens": t}
        if pending and pending["status"] == "waiting_for_parent":
            # 提问后没等答复就干完了：调用改回 running，让收尾正常进行；
            # 子进程已经退出（没人收尾）的话直接按完成收掉
            self.ask_futures.pop(pending["id"], None)
            if pending["id"] in self.running_cli or self.specs.get(pending["platform"], {}).get("mode") == "bridge":
                self.store.update_call(pending["id"], status="running", question=None, asked_at=None)
            else:
                self._finish_call(pending["id"], "done", summary, summary, pending["tokens"])
        self.store.set_status(agent_id, "done", summary=summary)
        late = self.store.interrupted_call_of(agent_id)  # 重启中断后迟到的交回
        if late:
            self.store.update_call(late["id"], session_id=None)
            self._finish_call(late["id"], "done", summary, summary, late["tokens"])
        return {"ok": True}

    # ---------- 前端用 ----------
    def snapshot(self) -> dict[str, Any]:
        self._expire_waiting()
        self._maybe_expire()
        agents = self.store.agents(active_only=False)
        now = time.time()
        midnight = time.mktime(time.localtime(now)[:3] + (0, 0, 0, 0, 0, -1))
        return {
            "now": now,
            "agents": agents[:200],
            "calls": self.store.calls(200),
            "comms": self.store.comms(100),
            "tokens_today": self.store.token_totals(midnight),
            "tokens": {"today": self.store.token_totals(midnight),
                       "week": self.store.token_totals(now - 7 * 86400),
                       "all": self.store.token_totals(0)},
            "quota": self.quota.get(),
            "limits": self.limits.get(),
            "tickets": self.store.tickets(100),
            "decisions": [{**{k: t[k] for k in ("trace_id", "title", "kind", "source", "project",
                                                 "stage", "reason", "summary", "branch", "fix_rounds",
                                                 "runs", "tokens", "updated_at")},
                           "options": self.auto.options(t)}
                          for t in self.store.tickets_by_status("need_human")],
            "projects": sorted(self.auto.projects),
            "project_state": self.auto.projects_state(),
            "ops": self.store.ops(20),
            "write_requests": self.write_pending(),
            "collab": self.collab.snapshot(),
            "grants": self.store.grants(),
            "write_default": "allow" if self.allow_write else "ask",
            "autopilot": self.autopilot.get(),
            "bridges": {p: {"online": self.bridge_online(p),
                            "last_seen": self.bridge_seen.get(p),
                            "queued": len(self.bridge_jobs.get(p) or [])}
                        for p, sp in self.specs.items() if sp.get("mode") == "bridge"},
        }


def build_server(hub: Hub) -> MCPServer:
    mcp = MCPServer(name="agenthub", instructions=INSTRUCTIONS)

    @mcp.tool(description="登记自己，返回 agent_id。role=main|sub；子 agent 用任务里给的 agent_id。"
                          "服务重启后可带旧 agent_id 再登记，沿用原身份（库里没有也会按该 id 新建）。"
                          "知道自己的模型或思考强度就填 model 或 effort。")
    def hub_register(platform: str, responsibility: str, role: str = "main",
                     agent_id: str | None = None, model: str = "", effort: str = "") -> dict:
        return hub.register(platform, responsibility, role, agent_id, model, effort)

    @mcp.tool(description="更新自己的状态 working|waiting|idle|done|failed 和一句话备注；返回未读消息数。")
    def hub_status(agent_id: str, status: str, note: str = "",
                   responsibility: str | None = None) -> dict:
        return hub.status(agent_id, status, note, responsibility)

    @mcp.tool(description="给另一个 agent 传话。to_id 可写 'parent'。只发结论，<=2000字。")
    def hub_send(from_id: str, to_id: str, text: str) -> dict:
        return hub.send(from_id, to_id, text)

    @mcp.tool(description="取走自己的未读消息（取后平台即删除正文）。")
    def hub_inbox(agent_id: str) -> dict:
        return hub.inbox(agent_id)

    @mcp.tool(description="列出在岗 agent 及其职责，和可调用的平台。")
    def hub_agents(active_only: bool | str | None = True) -> dict:
        return hub.list_agents(active_only)

    @mcp.tool(description="派一个子 agent 干活，立刻返回 call_id。platform 见 hub_agents。"
                          "合作项目见 agenthub-project skill。"
                          "task 要自带完整上下文，cwd 为工作目录。之后用 hub_result 取结果。"
                          "model/effort（low|medium|high|xhigh）按平台配置生效：antigravity 用 flash_lite|flash|pro 或具体模型 id，"
                          "命令行平台传给 CLI，不支持的会在结果 note 里说明；留空用 agents.json 的 default_model/default_effort（codex 默认 gpt-6.3-astra，编程 medium，只读 high）。"
                          "codex 可传 team，1~6 个角色，各含 name、responsibility，可选 instructions、model、effort，共享组长沙箱。"
                          "requires=['matlab','network'] 等：平台明确不支持就直接报错。"
                          "write=true 时，若用户没开全局写权限，会先等用户在控制台批准这一个请求"
                          "（可能被改成只读或拒绝），照常用 hub_result 等结果。"
                          "write=true 时用 write_paths 写明可改的文件/目录（相对 cwd 或绝对路径，缺省为整个 cwd）；"
                          "和进行中调用的写入范围重叠会被拒绝，越界改动会被记录并通知你。"
                          "返工可传 rework_of 关联上一轮。传 resume_call_id 复用会话时 task 只写新要求。")
    async def hub_call(caller_id: str, platform: str, responsibility: str, task: str, cwd: str,
                       write: bool = False, timeout_min: int = 10, model: str = "",
                       write_paths: list[str] | None = None, effort: str = "",
                       requires: list[str] | None = None, team: list[dict] | None = None,
                       resume_call_id: str = "", rework_of: str = "") -> dict:
        return await hub.call(caller_id, platform, responsibility, task, cwd, write, timeout_min,
                              model=model, write_paths=write_paths, effort=effort, requires=requires, team=team,
                              resume_call_id=resume_call_id, rework_of=rework_of)

    @mcp.tool(description="由发起者标记交付质量。accepted/changes/rejected，退回或拒绝须说明原因。不能批准写入或合并。")
    def hub_acceptance(caller_id: str, call_id: str, decision: str, note: str = "") -> dict:
        call = hub.store.call(call_id)
        if not caller_id or not call or call["caller_id"] != caller_id:
            return {"error": "只有原发起者可以验收"}
        return hub.store.record_acceptance(call_id, decision, note, by=caller_id)

    @mcp.tool(description="按平台、模型和推理强度汇总验收、返工、用量和耗时。")
    def hub_quality(days: int = 30) -> dict:
        result = hub.store.quality(days)
        result.pop("recent", None)
        return result

    @mcp.tool(description="预检平台环境：check 留空跑平台配置的预检；check=一条命令则在该平台同样的只读沙箱里试跑它。"
                          "返回 ok/exit_code/output。派活前不确定能力（matlab、网络等）时用。")
    async def hub_preflight(platform: str, cwd: str, check: str = "") -> dict:
        return await hub.preflight(platform, cwd, check)

    @mcp.tool(description="查子 agent 结果；wait_sec>0 时最多等这么久（建议 50）。"
                          "完整输出只内联返回一次，之后看返回的 output_path 文件。"
                          "返回 waiting_for_parent 表示子 agent 在提问，用 hub_continue 答复。")
    async def hub_result(call_id: str, wait_sec: int = 0) -> dict:
        return await hub.result(call_id, wait_sec)

    @mcp.tool(description="子 agent 需要上级确认/审核时提问（<=2000字）。wait_sec=0（命令行推荐）："
                          "登记后结束本轮，上级 hub_continue 后会用原会话唤醒你；wait_sec>0：阻塞等答复（最多300秒）。")
    async def hub_ask(agent_id: str, question: str, wait_sec: int = 0) -> dict:
        return await hub.ask(agent_id, question, wait_sec)

    @mcp.tool(description="上级答复子 agent 的提问（hub_result 返回 waiting_for_parent 时用）。"
                          "子 agent 带着原上下文继续，之后照常 hub_result 等结果。")
    async def hub_continue(caller_id: str, call_id: str, reply: str) -> dict:
        return await hub.continue_call(caller_id, call_id, reply)

    @mcp.tool(description="取消自己发起的调用（杀掉子进程/撤销排队或审批）。只有该调用的发起者能取消。")
    def hub_cancel(caller_id: str, call_id: str, reason: str = "") -> dict:
        return hub.cancel(caller_id, call_id, reason)

    @mcp.tool(description="列出调用（默认最近 20 条）。status 可过滤：active|running|waiting_for_parent|done|failed|cancelled…；"
                          "caller_id 留空列全部。")
    def hub_calls(caller_id: str = "", status: str = "", limit: int = 20) -> dict:
        return hub.calls_brief(caller_id, status, limit)

    @mcp.tool(description="子 agent 完成时调用：summary 写完成了什么、产出在哪（<=500字）。"
                          "自动化工单要传 outcome：ok|need_code|need_human|failed，审查传 pass|changes。"
                          "tokens（可选，整数）：拿得到自己用量时自报，仅对没有用量数据的桥接平台生效。")
    def hub_done(agent_id: str, summary: str, outcome: str = "", tokens: int | None = None) -> dict:
        return hub.done(agent_id, summary, outcome, tokens)

    @mcp.tool(description="按平台、平台+模型汇总近 days 天（默认 7）终态调用的成本：调用数、成败、tokens 总和/平均、"
                          "平均/总耗时；拿不到 tokens 的调用单独计数。")
    def hub_costs(days: int = 7) -> dict:
        return hub.costs(days)

    @mcp.tool(description="向自动化中台报告一个需要处理的问题（巡检发现的报错、告警等），"
                          "中台会去重、匹配规则、排队派单。kind 如 bug|alert|issue；body<=8000字。")
    def hub_event(agent_id: str, kind: str, title: str, body: str = "", project: str = "",
                  fingerprint: str = "") -> dict:
        if not hub.store.agent(agent_id):
            return {"error": f"未知 agent_id {agent_id}，先 hub_register"}
        return hub.auto.ingest({"kind": kind, "title": title, "body": body, "project": project,
                                "fingerprint": fingerprint}, "agent", reporter_id=agent_id)

    @mcp.custom_route("/", methods=["GET"], include_in_schema=False)
    async def app_shell(request: Request) -> Response:
        return FileResponse(WEB_DIR / "app.html", headers=NO_CACHE)

    @mcp.custom_route("/console", methods=["GET"], include_in_schema=False)
    async def index(request: Request) -> Response:
        return FileResponse(WEB_DIR / "index.html", headers=NO_CACHE)

    @mcp.custom_route("/play/{project}/{path:path}", methods=["GET"], include_in_schema=False)
    async def play(request: Request) -> Response:
        f = hub.auto.play_file(request.path_params["project"], request.path_params["path"])
        if not f:
            return JSONResponse({"error": "not found"}, status_code=404)
        return FileResponse(f, headers={"Cache-Control": "no-store"})

    @mcp.custom_route("/static/i18n.js", methods=["GET"], include_in_schema=False)
    async def i18n_js(request: Request):
        return FileResponse(WEB_DIR / "i18n.js", media_type="application/javascript", headers=NO_CACHE)

    @mcp.custom_route("/flow", methods=["GET"], include_in_schema=False)
    async def flow_page(request: Request) -> Response:
        return FileResponse(WEB_DIR / "flow.html", headers=NO_CACHE)

    @mcp.custom_route("/handoff", methods=["GET"], include_in_schema=False)
    async def handoff_page(request: Request) -> Response:
        return FileResponse(WEB_DIR / "handoff.html", headers=NO_CACHE)

    @mcp.custom_route("/api/flows", methods=["GET"], include_in_schema=False)
    async def flows(request: Request) -> Response:
        return JSONResponse(hub.auto.flows())

    @mcp.custom_route("/api/health", methods=["GET"], include_in_schema=False)
    async def health(request: Request) -> Response:
        return JSONResponse({"ok": True, "pid": os.getpid(), "python": sys.executable,
                             "code_dir": str(REPO_ROOT), "db": str(hub.s.db_path),
                             "port": hub.s.port, "started_at": hub.started_at,
                             "version": __version__, "max_concurrent": hub.s.max_concurrent})

    @mcp.custom_route("/api/costs", methods=["GET"], include_in_schema=False)
    async def costs(request: Request) -> Response:
        return JSONResponse(hub.costs(request.query_params.get("days", "7")))

    @mcp.custom_route("/api/state", methods=["GET"], include_in_schema=False)
    async def state(request: Request) -> Response:
        return JSONResponse(hub.snapshot())

    def _local(request: Request) -> bool:
        return not request.client or request.client.host in ("127.0.0.1", "::1", "localhost", "testclient")

    def _bridge_ok(request: Request) -> bool:
        # 自定义请求头让浏览器网页无法跨站伪造请求（需要预检，而这里不响应 CORS）
        return _local(request) and request.headers.get("x-agenthub-bridge") == "1"

    @mcp.custom_route("/api/bridge/{platform}/next", methods=["POST"], include_in_schema=False)
    async def bridge_next(request: Request) -> Response:
        if not _bridge_ok(request):
            return JSONResponse({"error": "forbidden"}, status_code=403)
        platform = request.path_params["platform"]
        if hub.specs.get(platform, {}).get("mode") != "bridge":
            return JSONResponse({"error": f"{platform} 不是桥接平台"}, status_code=404)
        return JSONResponse({"job": hub.bridge_next(platform)})

    @mcp.custom_route("/api/bridge/update", methods=["POST"], include_in_schema=False)
    async def bridge_update(request: Request) -> Response:
        if not _bridge_ok(request):
            return JSONResponse({"error": "forbidden"}, status_code=403)
        try:
            body = await request.json()
        except ValueError:
            return JSONResponse({"error": "bad json"}, status_code=400)
        return JSONResponse(hub.bridge_update(str(body.get("call_id", "")),
                                              str(body.get("status", "")),
                                              str(body.get("info", ""))))

    @mcp.custom_route("/api/events", methods=["POST"], include_in_schema=False)
    async def post_event(request: Request) -> Response:
        # 自定义请求头挡住别的网页偷偷往本机发请求（跨站请求带不了这个头）
        if not _local(request) or request.headers.get("x-agenthub") != "1":
            return JSONResponse({"error": "forbidden"}, status_code=403)
        try:
            body = await request.json()
        except ValueError:
            return JSONResponse({"error": "bad json"}, status_code=400)
        if not isinstance(body, dict):
            return JSONResponse({"error": "bad json"}, status_code=400)
        source = str(body.get("source") or "manual")
        if source not in HTTP_SOURCES:
            return JSONResponse({"error": f"来源只能是 {'|'.join(HTTP_SOURCES)}"}, status_code=400)
        token = hub.s.token
        if token and source != "manual" and request.headers.get("authorization") != f"Bearer {token}":
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        r = hub.auto.ingest(body, source)
        return JSONResponse(r, status_code=400 if "error" in r else 200)

    @mcp.custom_route("/api/tickets/{trace_id}", methods=["GET"], include_in_schema=False)
    async def ticket_detail(request: Request) -> Response:
        d = hub.auto.detail(request.path_params["trace_id"])
        return JSONResponse(d) if d else JSONResponse({"error": "not found"}, status_code=404)

    async def _json_body(request: Request) -> dict | None:
        if not _local(request) or request.headers.get("x-agenthub") != "1":
            return None
        try:
            body = await request.json()
        except ValueError:
            body = {}
        return body if isinstance(body, dict) else {}

    def _reply(r: dict) -> Response:
        return JSONResponse(r, status_code=400 if "error" in r else 200)

    from . import lab_api
    lab_api.register(mcp, hub, _json_body)
    from . import planner, series, results
    results.register(mcp, hub)
    planner.register(mcp, hub, _json_body)
    series.register(mcp, hub, _json_body)

    @mcp.custom_route("/api/quality", methods=["GET"], include_in_schema=False)
    async def quality(request: Request) -> Response:
        return _reply(hub.store.quality(request.query_params.get("days", "30")))

    @mcp.custom_route("/api/calls/{id}/acceptance", methods=["GET", "POST"], include_in_schema=False)
    async def acceptance(request: Request) -> Response:
        call_id = request.path_params["id"]
        if request.method == "GET":
            return _reply(hub.store.acceptance_history(call_id))
        body = await _json_body(request)
        if body is None:
            return JSONResponse({"error": "forbidden"}, status_code=403)
        return _reply(hub.store.record_acceptance(call_id, body.get("decision"), body.get("note", "")))

    @mcp.custom_route("/api/collab/preview", methods=["POST"], include_in_schema=False)
    async def project_preview(request: Request) -> Response:
        body = await _json_body(request)
        if body is None:
            return JSONResponse({"error": "forbidden"}, status_code=403)
        return _reply(hub.collab.preview(body.get("cwd"), body.get("roles"), body.get("template", ""),
                                         body.get("policy")))

    @mcp.custom_route("/api/collab/templates", methods=["GET"], include_in_schema=False)
    async def collab_templates(request: Request) -> Response:
        try:
            templates = hub.collab.templates(strict=True)
        except ValueError as exc:
            return _reply({"error": str(exc)})
        platforms = sorted(p for p in hub.specs if hub.available(p))
        return _reply(dict(templates=templates, platforms=platforms,
                           team_platforms=[p for p in platforms if hub.supports_team(p)]))

    @mcp.custom_route("/api/collab", methods=["POST"], include_in_schema=False)
    async def collab_start(request: Request) -> Response:
        body = await _json_body(request)
        if body is None:
            return JSONResponse({"error": "forbidden"}, status_code=403)
        return _reply(await hub.collab.start(body.get("title"), body.get("goal"), body.get("cwd"),
                                             roles=body.get("roles"), template=body.get("template", ""), by="console",
                                             policy=body.get("policy")))

    @mcp.custom_route("/api/handoffs", methods=["GET"], include_in_schema=False)
    async def handoffs(request: Request) -> Response:
        query = request.query_params
        return _reply(hub.collab.journal.index(query.get("root", ""), query.get("head", "")))

    @mcp.custom_route("/api/collab/{id}/handoff", methods=["GET", "POST"], include_in_schema=False)
    async def handoff(request: Request) -> Response:
        pid = request.path_params["id"]
        if request.method == "GET":
            return _reply(await asyncio.to_thread(hub.collab.handoff, pid))
        body = await _json_body(request)
        if body is None:
            return JSONResponse({"error": "forbidden"}, status_code=403)
        return _reply(hub.collab.add_handoff(pid, body.get("kind"), body.get("summary"),
                                            body.get("reason", ""), body.get("artifacts")))

    @mcp.custom_route("/api/collab/{id}/{action}", methods=["POST"], include_in_schema=False)
    async def collab_action(request: Request) -> Response:
        body = await _json_body(request)
        if body is None:
            return JSONResponse({"error": "forbidden"}, status_code=403)
        pid, action = request.path_params["id"], request.path_params["action"]
        if action == "recover":
            return _reply(await hub.collab.recover(pid, body.get("action"), body.get("revision")))
        role, reply = body.get("role", ""), body.get("reply", "")
        if not isinstance(role, str) or not isinstance(reply, str):
            return _reply({"error": "角色和答复必须为字符串"})
        if action == "answer":
            return _reply(await hub.collab.answer(pid, role, reply))
        if action == "retry":
            return _reply(await hub.collab.retry(pid, body.get("note", "")))
        if action == "budget":
            return _reply(await hub.collab.increase_budget(pid, body.get("token_budget")))
        if action == "accept":
            return _reply(await hub.collab.accept(pid, role))
        if action == "cancel":
            return _reply(hub.collab.cancel(pid))
        return JSONResponse({"error": "未知操作"}, status_code=404)

    @mcp.custom_route("/api/tickets/{trace_id}/decision", methods=["POST"], include_in_schema=False)
    async def ticket_decision(request: Request) -> Response:
        body = await _json_body(request)
        if body is None:
            return JSONResponse({"error": "forbidden"}, status_code=403)
        return _reply(hub.auto.decide(request.path_params["trace_id"], str(body.get("action") or ""),
                                      str(body.get("note") or "")))

    @mcp.custom_route("/api/calls/{call_id}/write", methods=["POST"], include_in_schema=False)
    async def call_write(request: Request) -> Response:
        body = await _json_body(request)
        if body is None:
            return JSONResponse({"error": "forbidden"}, status_code=403)
        return _reply(hub.decide_write(request.path_params["call_id"], str(body.get("action") or ""),
                                       body.get("hours"), str(body.get("path") or ""),
                                       body.get("scope") or 0))

    @mcp.custom_route("/api/autopilot", methods=["POST"], include_in_schema=False)
    async def autopilot_start(request: Request) -> Response:
        body = await _json_body(request)
        if body is None:
            return JSONResponse({"error": "forbidden"}, status_code=403)
        return _reply(hub.autopilot_start(body.get("hours"), body.get("scopes")))

    @mcp.custom_route("/api/autopilot/stop", methods=["POST"], include_in_schema=False)
    async def autopilot_stop(request: Request) -> Response:
        body = await _json_body(request)
        if body is None:
            return JSONResponse({"error": "forbidden"}, status_code=403)
        return _reply(hub.autopilot_stop())

    @mcp.custom_route("/api/grants", methods=["POST"], include_in_schema=False)
    async def grant_add(request: Request) -> Response:
        body = await _json_body(request)
        if body is None:
            return JSONResponse({"error": "forbidden"}, status_code=403)
        return _reply(hub.add_grant(str(body.get("platform") or ""), str(body.get("path") or ""),
                                    body.get("hours")))

    @mcp.custom_route("/api/grants/{grant_id}/revoke", methods=["POST"], include_in_schema=False)
    async def grant_revoke(request: Request) -> Response:
        body = await _json_body(request)
        if body is None:
            return JSONResponse({"error": "forbidden"}, status_code=403)
        return _reply(hub.revoke_grant(request.path_params["grant_id"]))

    @mcp.custom_route("/api/calls/{call_id}/cancel", methods=["POST"], include_in_schema=False)
    async def call_cancel(request: Request) -> Response:
        body = await _json_body(request)
        if body is None:
            return JSONResponse({"error": "forbidden"}, status_code=403)
        return _reply(hub.cancel(None, request.path_params["call_id"], str(body.get("reason") or "")))

    @mcp.custom_route("/api/projects/{name}/release", methods=["POST"], include_in_schema=False)
    async def project_release(request: Request) -> Response:
        body = await _json_body(request)
        if body is None:
            return JSONResponse({"error": "forbidden"}, status_code=403)
        return _reply(await asyncio.to_thread(hub.auto.release, request.path_params["name"],
                                              str(body.get("tag") or ""), bool(body.get("allow_empty"))))

    @mcp.custom_route("/api/projects/{name}/push", methods=["POST"], include_in_schema=False)
    async def project_push(request: Request) -> Response:
        body = await _json_body(request)
        if body is None:
            return JSONResponse({"error": "forbidden"}, status_code=403)
        return _reply(await asyncio.to_thread(hub.auto.push, request.path_params["name"]))

    @mcp.custom_route("/api/tickets/{trace_id}/diff", methods=["GET"], include_in_schema=False)
    async def ticket_diff(request: Request) -> Response:
        d = await asyncio.to_thread(hub.auto.diff, request.path_params["trace_id"])
        if d is None:
            return JSONResponse({"error": "这张工单没有改动"}, status_code=404)
        return Response(d, media_type="text/plain; charset=utf-8")

    @mcp.custom_route("/api/limits/claude", methods=["POST"], include_in_schema=False)
    async def claude_limits(request: Request) -> Response:
        # 只收 application/json：跨站网页发这种请求要先预检，而这里不响应 CORS，所以伪造不了
        if not _local(request) or not request.headers.get("content-type", "").startswith("application/json"):
            return JSONResponse({"error": "forbidden"}, status_code=403)
        try:
            body = await request.json()
        except ValueError:
            return JSONResponse({"error": "bad json"}, status_code=400)
        if isinstance(body, dict):
            hub.limits.update_claude(body)
        return JSONResponse({"ok": True})

    async def project_brief(result: dict) -> dict:
        if "error" in result:
            return result
        return await hub.collab.brief(result["project_id"])

    @mcp.tool(description="预览合作项目，不派活。policy 支持 mode=economy/balanced/performance、complexity=simple/medium/complex、max_concurrent=1..5、token_budget、reuse_session、node_review（默认 false，每节点由高一档 Codex 只读审查，最多两轮，仅审查者放行）。")
    def hub_project_preview(cwd: str, template: str = "", roles: list[dict] | None = None,
                            policy: dict | None = None) -> dict:
        return hub.collab.preview(cwd, roles, template, policy)

    @mcp.tool(description="发起合作项目，template 和 roles 二选一。传 policy={} 开启自适应策略，参数见 hub_project_preview。")
    async def hub_project_start(caller_id: str, title: str, goal: str, cwd: str,
                                template: str = "", roles: list[dict] | None = None,
                                policy: dict | None = None) -> dict:
        if not caller_id:
            return {"error": "请先 hub_register"}
        return await project_brief(await hub.collab.start(title, goal, cwd, roles, template, caller_id,
                                                          policy=policy))

    @mcp.tool(description="查看合作项目摘要，可等待项目进展。")
    async def hub_project(project_id: str, wait_sec: int = 0) -> dict:
        return await hub.collab.brief(project_id, wait_sec)

    @mcp.tool(description="按仓库根目录和完整 Git 提交号筛选项目交接记录。省略筛选时列出全部合作项目。")
    def hub_handoffs(root: str = "", head: str = "") -> dict:
        return hub.collab.journal.index(root, head)

    @mcp.tool(description="查看项目交接摘要、决策、产物状态及中断恢复预览，不派发任务。")
    def hub_project_handoff(project_id: str) -> dict:
        return hub.collab.handoff(project_id)

    @mcp.tool(description="发起者追加 decision 或 handoff，决策须附 reason，artifacts 为工作区相对文件路径。")
    def hub_project_record(caller_id: str, project_id: str, kind: str, summary: str,
                           reason: str = "", artifacts: list[str] | None = None) -> dict:
        return hub.collab.add_handoff(project_id, kind, summary, reason, artifacts, caller_id)

    @mcp.tool(description="依据最新交接预览的 revision 恢复中断项目。resume 保留已核实交付，redispatch 额外重派失效节点和下游。")
    async def hub_project_recover(caller_id: str, project_id: str, action: str, revision: str) -> dict:
        return await project_brief(await hub.collab.recover(project_id, action, revision, caller_id))

    @mcp.tool(description="发起者重试合作项目，可附返工意见。中断项目应先查看 hub_project_handoff。")
    async def hub_project_retry(caller_id: str, project_id: str, note: str = "") -> dict:
        return await project_brief(await hub.collab.retry(project_id, note, caller_id))

    @mcp.tool(description="发起者取消合作项目。")
    async def hub_project_cancel(caller_id: str, project_id: str) -> dict:
        return await project_brief(hub.collab.cancel(project_id, caller_id))

    return mcp


_DRAIN_LIMIT = 1024 * 1024
_DRAIN_TIMEOUT = 1.0


def build_app(hub: Hub):
    mcp = build_server(hub)
    # 无状态模式：服务重启后，旧客户端带着过期的 Mcp-Session-Id 也不会 404
    app = mcp.streamable_http_app(host=hub.s.host, stateless_http=True)
    token = hub.s.token

    async def guarded(scope, receive, send):
        if scope["type"] == "lifespan":
            # 服务启动时顺带启动自动化的排队和定时任务
            async def rcv():
                msg = await receive()
                if msg.get("type") == "lifespan.startup":
                    hub.auto.start()
                    hub.portfolio.start()
                elif msg["type"] == "lifespan.shutdown":
                    await hub.research.close()
                    await hub.series.close()
                    await hub.engineering.close()
                    await hub.portfolio.close()
                return msg
            await app(scope, rcv, send)
            return
        if token and scope["type"] == "http" and scope["path"].startswith("/mcp"):
            headers = dict(scope.get("headers") or [])
            if headers.get(b"authorization", b"").decode() != f"Bearer {token}":
                await JSONResponse({"error": "unauthorized"}, status_code=401)(scope, receive, send)
                return
        await app(scope, receive, send)

    async def outer(scope, receive, send):
        if scope["type"] != "http":
            return await guarded(scope, receive, send)
        finished = False

        async def tracked_receive():
            nonlocal finished
            msg = await receive()
            if msg["type"] == "http.disconnect" or not msg.get("more_body", False):
                finished = True
            return msg

        async def drain():
            remaining = _DRAIN_LIMIT
            while remaining > 0 and not finished:
                msg = await tracked_receive()
                remaining -= len(msg.get("body", b""))

        async def respond(msg):
            # 提前拒绝时先读完正文，避免 Windows 在关连接后收到迟到的正文而重置连接。
            if msg["type"] == "http.response.start" and msg["status"] >= 400 and not finished:
                try:
                    await asyncio.wait_for(drain(), _DRAIN_TIMEOUT)
                except asyncio.TimeoutError:
                    pass
            await send(msg)

        await guarded(scope, tracked_receive, respond)

    return outer


def main() -> None:
    import uvicorn

    p = argparse.ArgumentParser(description="AgentHub 本地服务")
    p.add_argument("--port", type=int)
    p.add_argument("--home", help="数据目录，默认 D:\\AgentHub")
    p.add_argument("--max-concurrent", type=int, choices=range(1, 6), help="全局 CLI 并发上限，默认 5")
    args = p.parse_args()
    s = Settings()
    if args.home:
        s.home = Path(args.home)
    if args.port:
        s.port = args.port
    if args.max_concurrent:
        s.max_concurrent = args.max_concurrent
    s.log_dir.mkdir(parents=True, exist_ok=True)
    # 先拿单实例锁，再查端口，最后用独占 socket 启动（避开 Windows 上 SO_REUSEADDR 的端口共享）
    try:
        lock = acquire_lock(s.data_dir, s.port)  # noqa: F841  持有到进程退出
    except AlreadyRunning as e:
        i = e.info
        port = i.get("port") or s.port
        sys.exit(f"AgentHub 已经在运行：pid={i.get('pid', '?')}，python={i.get('python', '?')}，"
                 f"代码目录={i.get('code_dir', '?')}，端口={port}；"
                 f"请先关掉它，或直接访问 http://{s.host}:{port}/")
    if port_in_use(s.host, s.port):
        sys.exit(f"端口 {s.port} 已被别的程序占用；可用 netstat -ano | findstr :{s.port} 查 pid，"
                 "或用 --port 换一个端口")
    try:
        sock = bind_socket(s.host, s.port)
    except OSError as e:
        sys.exit(str(e))
    hub = Hub(s)
    print(f"AgentHub 已启动：MCP http://{s.host}:{s.port}/mcp  前端 http://{s.host}:{s.port}/")
    print(f"数据库：{s.db_path}  pid={os.getpid()}  代码目录={REPO_ROOT}")
    hub.limits.start()
    hub.quota.start()
    config = uvicorn.Config(build_app(hub), host=s.host, port=s.port, log_level="warning")
    uvicorn.Server(config).run(sockets=[sock])


if __name__ == "__main__":
    main()
