"""AgentHub 服务：一个本地 MCP 服务（Streamable HTTP）+ 实时前端。

平台只做三件事：传话（信箱）、代为启动子 agent、记录"谁担任什么职责、完成了什么、什么时候沟通"。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any

from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response

from mcp.server.mcpserver import MCPServer

from .automation import HTTP_SOURCES, OUTCOMES, Automation
from .config import Settings, load_agents
from .limits import Limits
from .runner import RunResult, run_agent
from .store import Store

WEB_DIR = Path(__file__).resolve().parent / "web"

INSTRUCTIONS = (
    "AgentHub：多 agent 传话与调用。先 hub_register 拿 agent_id；状态变化用 hub_status；"
    "传话用 hub_send/hub_inbox（只写结论，<=2000字）；派活用 hub_call 再 hub_result；"
    "子 agent 完成时 hub_done(summary<=500字)。发现需要处理的问题用 hub_event 报给自动化中台。"
    "详细准则见 agenthub-protocol skill；自动派出的工单按 agenthub-worker skill。"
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
        self.allow_write = os.environ.get("AGENTHUB_ALLOW_WRITE") == "1"
        self.quota = Quota()
        self.limits = Limits(state_file=settings.data_dir / "limits.json")
        self.auto = Automation(self, rules)
        # 桥接平台（没有命令行的 agent，例如 Windows 版 Antigravity）：任务排队，
        # 由该平台里常驻的桥接进程来取，结果靠子 agent 自己 hub_done 交回。
        self.bridge_jobs: dict[str, list[dict]] = {}
        self.bridge_seen: dict[str, float] = {}
        self.bridge_events: dict[str, dict] = {}

    BRIDGE_ONLINE_SEC = 60

    def bridge_online(self, platform: str) -> bool:
        return time.time() - self.bridge_seen.get(platform, 0) < self.BRIDGE_ONLINE_SEC

    def available(self, platform: str) -> bool:
        """现在能不能派活给这个平台：已配置，且桥接平台的桥接在线。"""
        spec = self.specs.get(platform)
        return bool(spec) and (spec.get("mode") != "bridge" or self.bridge_online(platform))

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
        if status not in ("started", "finished", "failed"):
            return {"error": "status 只能是 started|finished|failed"}
        self.bridge_events[call_id] = {"status": status, "info": _clip(info, 2000)}
        if status == "started":
            self.store.set_status(c["callee_id"], "working", note=_clip(info, 200) or "已开对话")
        return {"ok": True}

    # ---------- 工具实现 ----------
    def register(self, platform: str, responsibility: str, role: str = "main",
                 agent_id: str | None = None) -> dict:
        if agent_id and self.store.agent(agent_id):
            a = self.store.agent(agent_id)
            self.store.set_status(agent_id, "working", responsibility=responsibility)
            return {"agent_id": agent_id, "role": a["role"], "parent_id": a["parent_id"]}
        a = self.store.register(platform, _clip(responsibility, 200), role=role, agent_id=agent_id)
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
        self.store.send(from_id, to_id, text)
        return {"ok": True}

    def inbox(self, agent_id: str) -> dict:
        msgs = self.store.take_inbox(agent_id)
        return {"messages": [{"from": m["from_id"], "text": m["text"],
                              "at": time.strftime("%H:%M:%S", time.localtime(m["at"]))}
                             for m in msgs]}

    def list_agents(self, active_only: bool = True) -> dict:
        rows = self.store.agents(active_only=active_only)
        return {"agents": [{"id": a["id"], "platform": a["platform"], "role": a["role"],
                            "responsibility": a["responsibility"], "status": a["status"],
                            "parent": a["parent_id"], "note": a["note"]} for a in rows[:50]],
                "callable_platforms": sorted(p for p in self.specs
                                             if self.specs[p].get("mode") != "bridge"
                                             or self.bridge_online(p))}

    async def call(self, caller_id: str, platform: str, responsibility: str, task: str,
                   cwd: str, write: bool = False, timeout_min: int | None = None,
                   grant_write: bool = False, model: str = "") -> dict:
        """grant_write 只由自动化中台按规则传入（规则 mode=pr，且 cwd 是工单的 worktree）；
        MCP 的 hub_call 仍然只认全局开关 AGENTHUB_ALLOW_WRITE。"""
        caller = self.store.agent(caller_id)
        if not caller:
            return {"error": f"未知 caller_id {caller_id}，先 hub_register"}
        if platform not in self.specs:
            return {"error": f"未知平台 {platform}，可选 {sorted(self.specs)}"}
        if caller["depth"] + 1 > self.s.max_depth:
            return {"error": f"调用层数超过 {self.s.max_depth}，请自己完成或交回上级"}
        if not os.path.isdir(cwd):
            return {"error": f"cwd 不存在：{cwd}"}
        if write and not (self.allow_write or grant_write):
            return {"error": "AgentHub 默认不允许子 agent 写文件；需要时由用户设置 AGENTHUB_ALLOW_WRITE=1"}
        bridged = self.specs[platform].get("mode") == "bridge"
        if bridged and not self.bridge_online(platform):
            return {"error": f"{platform} 的桥接不在线：请先打开 {platform} 并启用 AgentHub 桥接"
                             "（见 config/snippets/antigravity.md），或换别的平台"}
        sub = self.store.register(platform, _clip(responsibility, 200), role="sub",
                                  parent_id=caller_id, status="waiting")
        call_id = self.store.start_call(caller_id, sub["id"], platform, sub["responsibility"])
        self.store.set_status(caller_id, "waiting", note=f"等待 {sub['id']}")
        self.events[call_id] = asyncio.Event()
        timeout_s = 60 * (timeout_min or self.s.default_timeout_min)
        model = normalize_model(model)
        if bridged:
            coro = self._run_bridge(call_id, sub["id"], caller_id, platform, task, cwd,
                                    write, timeout_s, model)
        else:
            coro = self._run(call_id, sub["id"], caller_id, platform, task, cwd, write, timeout_s)
        t = asyncio.create_task(coro)
        self.tasks.add(t)
        t.add_done_callback(self.tasks.discard)
        return {"call_id": call_id, "sub_agent_id": sub["id"]}

    def _sub_prompt(self, sub_id: str, caller_id: str, platform: str, task: str) -> str:
        a = self.store.agent(sub_id)
        return (
            f"[AgentHub] 你是子 agent，agent_id={sub_id}，平台={platform}，上级={caller_id}。\n"
            f"职责：{a['responsibility'] if a else ''}\n"
            "按 agenthub-protocol skill 工作：自己的过程记录写到 .agenthub/notes/<agent_id>.md；"
            "需要问上级用 hub_send(to_id='parent')；结束前调用 hub_done(agent_id, summary<=500字)。"
            "最终回复只写结论和产出文件路径。\n\n任务：\n" + task
        )

    async def _run(self, call_id: str, sub_id: str, caller_id: str, platform: str, task: str,
                   cwd: str, write: bool, timeout_s: float) -> None:
        try:
            async with self.sem:
                self.store.set_status(sub_id, "working", note="运行中")
                prompt = self._sub_prompt(sub_id, caller_id, platform, task)
                try:
                    res = await asyncio.to_thread(
                        run_agent, self.specs[platform], prompt, cwd, write, timeout_s,
                        {"AGENTHUB_AGENT_ID": sub_id, "AGENTHUB_PARENT_ID": caller_id})
                except Exception as e:  # 防止后台任务静默失败
                    res = RunResult("failed", f"AgentHub 内部错误：{e}")
            sub = self.store.agent(sub_id) or {}
            summary = sub.get("summary") or _clip(res.output, self.s.max_summary_chars)
            self.store.finish_call(call_id, res.status, summary, res.output, res.tokens)
            self.store.set_status(sub_id, "done" if res.status == "done" else "failed",
                                  note=res.status, summary=summary)
            caller = self.store.agent(caller_id)
            if caller and caller["status"] == "waiting":
                self.store.set_status(caller_id, "working", note="")
        finally:
            ev = self.events.get(call_id)
            if ev:
                ev.set()

    async def _run_bridge(self, call_id: str, sub_id: str, caller_id: str, platform: str,
                          task: str, cwd: str, write: bool, timeout_s: float,
                          model: str = "") -> None:
        """不占并发名额（对方自己跑），只排队并等子 agent 的 hub_done。"""
        spec = self.specs[platform]
        prompt = self._sub_prompt(sub_id, caller_id, platform, task) + (
            f"\n\n工作目录：{cwd}（用绝对路径读文件）。"
            + ("可以修改工作目录里的文件。" if write else "只读：不要修改任何文件。")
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
                sub = self.store.agent(sub_id) or {}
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
            self.store.finish_call(call_id, status, summary, output, None)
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
        c = self.store.call(call_id)
        if not c:
            return {"error": f"未知 call_id {call_id}"}
        if c["status"] == "running" and wait_sec > 0 and call_id in self.events:
            try:
                await asyncio.wait_for(self.events[call_id].wait(), timeout=min(wait_sec, 300))
            except asyncio.TimeoutError:
                pass
            c = self.store.call(call_id)
        if c["status"] == "running":
            return {"status": "running", "sub_agent_id": c["callee_id"]}
        self.events.pop(call_id, None)
        out = self.store.take_output(call_id)
        return {"status": c["status"], "summary": c["summary"],
                "output": out if out is not None else "(已取过，只保留摘要)"}

    def done(self, agent_id: str, summary: str, outcome: str = "") -> dict:
        if not self.store.agent(agent_id):
            return {"error": f"未知 agent_id {agent_id}"}
        outcome = (outcome or "").strip().lower()
        if outcome and outcome not in OUTCOMES:
            return {"error": f"outcome 只能是 {'|'.join(OUTCOMES)}"}
        if outcome:
            self.store.set_outcome(agent_id, outcome)
        self.store.set_status(agent_id, "done", summary=_clip(summary, self.s.max_summary_chars))
        return {"ok": True}

    # ---------- 前端用 ----------
    def snapshot(self) -> dict[str, Any]:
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
            "bridges": {p: {"online": self.bridge_online(p),
                            "last_seen": self.bridge_seen.get(p),
                            "queued": len(self.bridge_jobs.get(p) or [])}
                        for p, sp in self.specs.items() if sp.get("mode") == "bridge"},
        }


def build_server(hub: Hub) -> MCPServer:
    mcp = MCPServer(name="agenthub", instructions=INSTRUCTIONS)

    @mcp.tool(description="登记自己，返回 agent_id。role=main|sub；子 agent 用任务里给的 agent_id。")
    def hub_register(platform: str, responsibility: str, role: str = "main",
                     agent_id: str | None = None) -> dict:
        return hub.register(platform, responsibility, role, agent_id)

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
    def hub_agents(active_only: bool = True) -> dict:
        return hub.list_agents(active_only)

    @mcp.tool(description="派一个子 agent 干活，立刻返回 call_id。platform 见 hub_agents。"
                          "task 要自带完整上下文，cwd 为工作目录。之后用 hub_result 取结果。"
                          "model 目前只对 antigravity 生效：flash_lite|flash|pro 或具体模型 id，留空用默认。")
    async def hub_call(caller_id: str, platform: str, responsibility: str, task: str, cwd: str,
                       write: bool = False, timeout_min: int = 10, model: str = "") -> dict:
        return await hub.call(caller_id, platform, responsibility, task, cwd, write, timeout_min,
                              model=model)

    @mcp.tool(description="查子 agent 结果；wait_sec>0 时最多等这么久（建议 50）。完整输出只返回一次。")
    async def hub_result(call_id: str, wait_sec: int = 0) -> dict:
        return await hub.result(call_id, wait_sec)

    @mcp.tool(description="子 agent 完成时调用：summary 写完成了什么、产出在哪（<=500字）。"
                          "自动化工单要传 outcome：ok|need_code|need_human|failed，审查传 pass|changes。")
    def hub_done(agent_id: str, summary: str, outcome: str = "") -> dict:
        return hub.done(agent_id, summary, outcome)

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
        return FileResponse(WEB_DIR / "app.html")

    @mcp.custom_route("/console", methods=["GET"], include_in_schema=False)
    async def index(request: Request) -> Response:
        return FileResponse(WEB_DIR / "index.html")

    @mcp.custom_route("/play/{project}/{path:path}", methods=["GET"], include_in_schema=False)
    async def play(request: Request) -> Response:
        f = hub.auto.play_file(request.path_params["project"], request.path_params["path"])
        if not f:
            return JSONResponse({"error": "not found"}, status_code=404)
        return FileResponse(f, headers={"Cache-Control": "no-store"})

    @mcp.custom_route("/flow", methods=["GET"], include_in_schema=False)
    async def flow_page(request: Request) -> Response:
        return FileResponse(WEB_DIR / "flow.html")

    @mcp.custom_route("/api/flows", methods=["GET"], include_in_schema=False)
    async def flows(request: Request) -> Response:
        return JSONResponse(hub.auto.flows())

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

    @mcp.custom_route("/api/tickets/{trace_id}/decision", methods=["POST"], include_in_schema=False)
    async def ticket_decision(request: Request) -> Response:
        body = await _json_body(request)
        if body is None:
            return JSONResponse({"error": "forbidden"}, status_code=403)
        return _reply(hub.auto.decide(request.path_params["trace_id"], str(body.get("action") or ""),
                                      str(body.get("note") or "")))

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

    return mcp


def build_app(hub: Hub):
    mcp = build_server(hub)
    app = mcp.streamable_http_app(host=hub.s.host)
    token = hub.s.token

    async def guarded(scope, receive, send):
        if scope["type"] == "lifespan":
            # 服务启动时顺带启动自动化的排队和定时任务
            async def rcv():
                msg = await receive()
                if msg.get("type") == "lifespan.startup":
                    hub.auto.start()
                return msg
            await app(scope, rcv, send)
            return
        if token and scope["type"] == "http" and scope["path"].startswith("/mcp"):
            headers = dict(scope.get("headers") or [])
            if headers.get(b"authorization", b"").decode() != f"Bearer {token}":
                await JSONResponse({"error": "unauthorized"}, status_code=401)(scope, receive, send)
                return
        await app(scope, receive, send)

    return guarded


def main() -> None:
    import uvicorn

    p = argparse.ArgumentParser(description="AgentHub 本地服务")
    p.add_argument("--port", type=int)
    p.add_argument("--home", help="数据目录，默认 D:\\AgentHub")
    args = p.parse_args()
    s = Settings()
    if args.home:
        s.home = Path(args.home)
    if args.port:
        s.port = args.port
    s.log_dir.mkdir(parents=True, exist_ok=True)
    hub = Hub(s)
    print(f"AgentHub 已启动：MCP http://{s.host}:{s.port}/mcp  前端 http://{s.host}:{s.port}/")
    print(f"数据库：{s.db_path}")
    hub.limits.start()
    hub.quota.start()
    uvicorn.run(build_app(hub), host=s.host, port=s.port, log_level="warning")


if __name__ == "__main__":
    main()
