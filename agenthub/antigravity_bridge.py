"""Antigravity 桥接：让 AgentHub 能把 Antigravity 当子 agent 调用。

Windows 版 Antigravity 没有 agy 命令行，但它的 language server 提供
ConversationService（本机 HTTP），只有 Antigravity 自己启动的进程（sidecar）才拿得到
地址和 CSRF 令牌。所以这个脚本作为 Antigravity 的常驻 sidecar 运行：

1. 每隔几秒向 AgentHub 取一个排队的任务（POST /api/bridge/antigravity/next）；
2. 在 Antigravity 里新开一个对话，把任务作为第一条消息发进去；
3. 盯着对话状态，对话停下后告诉 AgentHub（结果由子 agent 自己调用 hub_done 交回）。

平台仍然只传话：本脚本不读对话内容，只转交任务文本和对话的运行状态。
只用标准库，sidecar 用 AgentHub 的 venv 启动即可。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

PLATFORM = "antigravity"
HUB = os.environ.get("AGENTHUB_URL", "http://127.0.0.1:8765").rstrip("/")
POLL_SEC = float(os.environ.get("AGENTHUB_BRIDGE_POLL_SEC", "3"))
LOG = Path(os.environ.get("AGENTHUB_HOME", r"D:\AgentHub")) / "logs" / "antigravity-bridge.log"


def log(msg: str) -> None:
    line = time.strftime("%Y-%m-%d %H:%M:%S ") + msg
    print(line, flush=True)
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def _post(url: str, body: dict, headers: dict[str, str], timeout: float = 15) -> dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), method="POST",
                                 headers={"Content-Type": "application/json", **headers})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read().decode("utf-8") or "{}"
    return json.loads(raw)


def hub(path: str, body: dict) -> dict:
    return _post(HUB + path, body, {"X-AgentHub-Bridge": "1"})


class LanguageServer:
    """Antigravity 本机的 ConversationService（Connect HTTP+JSON）。"""

    def __init__(self) -> None:
        self.addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "")
        self.token = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "")

    @property
    def ok(self) -> bool:
        return bool(self.addr)

    def rpc(self, method: str, body: dict) -> dict:
        return _post(f"http://{self.addr}/product.v1.ConversationService/{method}", body,
                     {"Connect-Protocol-Version": "1",
                      "x-antigravity-csrf-token": self.token})

    def create(self, job: dict) -> str:
        body = {"title": job.get("title") or "AgentHub 子任务",
                "tags": ["agenthub", job["call_id"]],
                "prompt": [{"text": job["prompt"]}]}
        if job.get("model"):
            body["model"] = job["model"]
        conv = self.rpc("CreateConversation", body).get("conversation") or {}
        if not conv.get("id"):
            raise RuntimeError(f"CreateConversation 没有返回对话 id：{str(conv)[:300]}")
        return conv["id"]

    def state(self, conv_id: str) -> dict:
        conv = self.rpc("GetConversation", {"conversationId": conv_id})
        conv = conv.get("conversation", conv)
        return conv.get("state") or {}


def create_with_agentapi(job: dict) -> str:
    """备用路径：用 agentapi 命令开对话（同样需要 sidecar 环境变量）。"""
    exe = os.environ.get("ANTIGRAVITY_AGENTAPI_EXE") or str(
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "antigravity" / "resources"
        / "bin" / "language_server.exe")
    args = [exe, "agentapi", "new-conversation", f"--title={job.get('title', 'AgentHub')}"]
    if job.get("model"):
        args.append(f"--model={job['model']}")
    args += ["--", job["prompt"]]
    p = subprocess.run(args, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=60)
    out = (p.stdout or "").strip()
    try:
        data = json.loads(out)
    except json.JSONDecodeError:
        data = {}
    if p.returncode != 0 or "error" in data:
        raise RuntimeError(f"agentapi 失败：{(out or p.stderr)[:300]}")
    cid = data.get("conversationId") or data.get("id") or (data.get("conversation") or {}).get("id")
    if not cid:
        raise RuntimeError(f"agentapi 没有返回对话 id：{out[:300]}")
    return cid


def main() -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    ls = LanguageServer()
    log(f"桥接启动：hub={HUB} ls={'有' if ls.ok else '无（不在 Antigravity sidecar 里？）'}")
    active: dict[str, dict] = {}  # call_id -> {conv, seen_running, since}
    hub_down = False
    while True:
        try:
            job = hub(f"/api/bridge/{PLATFORM}/next", {}).get("job")
            if hub_down:
                log("AgentHub 已恢复连接")
                hub_down = False
        except (urllib.error.URLError, OSError, ValueError) as e:
            if not hub_down:
                log(f"连不上 AgentHub（{type(e).__name__}），继续重试；请确认已运行 start.bat")
                hub_down = True
            time.sleep(10)
            continue

        if job:
            cid = job["call_id"]
            try:
                if not ls.ok:
                    raise RuntimeError("拿不到 ANTIGRAVITY_LS_ADDRESS，桥接必须作为 Antigravity sidecar 运行")
                try:
                    conv = ls.create(job)
                except Exception as e:  # HTTP 路径失败时退回 agentapi
                    log(f"{cid} CreateConversation 失败（{e}），改用 agentapi")
                    conv = create_with_agentapi(job)
                active[cid] = {"conv": conv, "seen_running": False, "since": time.time()}
                hub("/api/bridge/update", {"call_id": cid, "status": "started",
                                           "info": f"Antigravity 对话 {conv}"})
                log(f"{cid} 已开对话 {conv}（子 agent {job['sub_agent_id']}）")
            except Exception as e:
                log(f"{cid} 开对话失败：{e}")
                try:
                    hub("/api/bridge/update", {"call_id": cid, "status": "failed", "info": str(e)})
                except Exception:
                    pass

        for cid, a in list(active.items()):
            try:
                st = ls.state(a["conv"])
            except Exception as e:
                if time.time() - a["since"] > 3600:
                    active.pop(cid, None)
                log(f"{cid} 读对话状态失败：{e}")
                continue
            run = st.get("runState", "")
            if run == "RUN_STATE_RUNNING":
                a["seen_running"] = True
            elif run == "RUN_STATE_IDLE" and (a["seen_running"] or time.time() - a["since"] > 30):
                try:
                    hub("/api/bridge/update", {"call_id": cid, "status": "finished",
                                               "info": st.get("summary", "")})
                except Exception:
                    continue
                log(f"{cid} 对话已停下")
                active.pop(cid, None)

        time.sleep(POLL_SEC)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
