"""远程托管模式：开着的 N 小时里，写权限请求和部分待决定工单自动按默认选项处理，到期恢复人工。"""
import asyncio
import json
import threading
import time
import urllib.error
import urllib.request

import uvicorn

from agenthub import server as srv
from agenthub.autopilot import Autopilot
from agenthub.runner import RunResult
from agenthub.server import build_app
from test_automation import ev, pr_hub, repo, run  # noqa: F401  (复用 fixture)
from test_decisions import to_merge
from test_http import _free_port


class Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        return self.t


# ---------------------------------------------------------------- 状态本身
def test_start_stop_expire_and_persist(tmp_path):
    clk, f = Clock(), tmp_path / "autopilot.json"
    ap = Autopilot(f, clock=clk)
    assert not ap.active() and ap.get()["active"] is False
    assert "error" in ap.start(0) and "error" in ap.start(100) and "error" in ap.start("abc")
    assert "error" in ap.start(2, []) and "error" in ap.start(2, ["push"])
    r = ap.start(2, ["write", "merge"])
    assert r["ok"] and r["active"] and r["left_sec"] == 7200 and r["scopes"] == ["write", "merge"]
    assert ap.active("write") and not ap.active("retry")
    # 重启后读回来，仍在有效期内就继续生效
    clk.t += 3600
    ap2 = Autopilot(f, clock=clk)
    assert ap2.active("merge") and ap2.get()["left_sec"] == 3600
    # 到期自动结束，并留一条记录
    clk.t += 3601
    assert not ap2.active()
    g = ap2.get()
    assert g["end_reason"] == "expired" and g["log"][0]["kind"] == "end" and g["log"][0]["ref"] == "expired"
    assert [x["kind"] for x in g["log"]] == ["end", "start"]
    assert not Autopilot(f, clock=clk).active()
    # 手动结束
    ap2.start(1)
    assert ap2.stop()["ok"] and not ap2.active() and ap2.get()["end_reason"] == "manual"
    assert "error" in ap2.stop()


def test_handled_count_only_this_session(tmp_path):
    clk = Clock()
    ap = Autopilot(tmp_path / "a.json", clock=clk)
    ap.start(1)
    ap.record("write", "c1", "x")
    ap.stop()
    clk.t += 10
    ap.start(1)
    ap.record("merge", "t1", "y")
    ap.record("write", "c2", "z")
    assert ap.get()["handled"] == 2


# ---------------------------------------------------------------- 写权限
def _spy(monkeypatch):
    seen = []

    def fake_run(spec, prompt, cwd, write, timeout_s, env):
        seen.append(write)
        return RunResult("done", "ok")
    monkeypatch.setattr(srv, "run_agent", fake_run)
    return seen


def test_write_auto_allowed_while_active(hub, tmp_path, monkeypatch):
    seen = _spy(monkeypatch)

    async def go():
        main = hub.register("claude", "主控")["agent_id"]
        assert hub.autopilot_start(1, ["write"])["ok"]
        r = await hub.call(main, "fake", "改 README", "改标题", str(tmp_path), write=True)
        assert "write" not in r                                 # 没有挂到控制台
        res = await hub.result(r["call_id"], wait_sec=10)
        assert res["status"] == "done" and res["write_decision"] == "autopilot"
        assert seen == [True]
        assert hub.snapshot()["write_requests"] == []
        assert any("托管模式自动允许写入" in m["text"] for m in hub.store.take_inbox(main))
        log = hub.snapshot()["autopilot"]["log"]
        assert log[0]["kind"] == "write" and log[0]["ref"] == r["call_id"]
    asyncio.run(go())


def test_pending_write_swept_on_start_and_back_to_ask_after_stop(hub, tmp_path, monkeypatch):
    seen = _spy(monkeypatch)

    async def go():
        main = hub.register("claude", "主控")["agent_id"]
        r = await hub.call(main, "fake", "改 A", "改", str(tmp_path), write=True)
        assert r["write"] == "pending"
        await asyncio.sleep(0.05)
        hub.autopilot_start(1)                                   # 已经挂着的请求也一并放行
        res = await hub.result(r["call_id"], wait_sec=10)
        assert res["status"] == "done" and res["write_decision"] == "autopilot" and seen == [True]
        hub.autopilot_stop()
        r2 = await hub.call(main, "fake", "改 B", "改", str(tmp_path), write=True)
        assert r2["write"] == "pending"                          # 结束后恢复逐个问你
        hub.decide_write(r2["call_id"], "deny")
        await hub.result(r2["call_id"], wait_sec=10)
    asyncio.run(go())


def test_write_scope_off_still_asks(hub, tmp_path, monkeypatch):
    _spy(monkeypatch)

    async def go():
        main = hub.register("claude", "主控")["agent_id"]
        hub.autopilot_start(1, ["merge"])
        r = await hub.call(main, "fake", "改 A", "改", str(tmp_path), write=True)
        assert r["write"] == "pending"
        hub.decide_write(r["call_id"], "deny")
        await hub.result(r["call_id"], wait_sec=10)
    asyncio.run(go())


# ---------------------------------------------------------------- 待你决定的工单
def _auto_steps(h, tid):
    return [s for s in h.store.steps(tid) if s["kind"] == "decision" and s["agent_id"] == "autopilot"]


def test_merge_auto_approved(pr_hub, repo):
    t = to_merge(pr_hub)                                         # 托管没开：停在「等你批准合并」
    pr_hub.autopilot_start(2)
    run(pr_hub.auto.drain(60))
    t2 = pr_hub.store.ticket(t["trace_id"])
    assert t2["status"] == "done" and (repo / "out.txt").read_text() == "good"
    steps = _auto_steps(pr_hub, t["trace_id"])
    assert [s["status"] for s in steps] == ["merge"] and "托管模式" in steps[0]["summary"]
    assert pr_hub.autopilot.get()["log"][0]["kind"] == "merge"


def test_branch_check_fail_not_auto_handled(pr_hub, repo):
    pr_hub.auto.cfg["projects"]["demo"]["checks"] = ["exit 1"]
    pr_hub.autopilot_start(2, ["merge"])
    r = pr_hub.auto.ingest(ev("change", "改坏了", "WANT_CODE", "demo"), "manual")
    run(pr_hub.auto.drain(120))
    t = pr_hub.store.ticket(r["trace_id"])
    # 分支里的检查就会失败 → 退回修改用完 → 停下等你（不在托管范围内，不自动处理）
    assert t["status"] == "need_human" and _auto_steps(pr_hub, r["trace_id"]) == []
    assert not (repo / "out.txt").exists()


def test_merge_then_verify_fail_then_auto_revert(pr_hub, repo):
    t = to_merge(pr_hub)
    pr_hub.auto.cfg["projects"]["demo"]["checks"] = ["exit 1"]   # 合并后主分支复检必然失败
    pr_hub.autopilot_start(2, ["merge"])
    run(pr_hub.auto.drain(90))
    t2 = pr_hub.store.ticket(t["trace_id"])
    assert t2["status"] == "closed" and "已撤销" in t2["reason"]
    assert [s["status"] for s in _auto_steps(pr_hub, t["trace_id"])] == ["merge", "revert"]
    assert not (repo / "out.txt").exists()


def test_merge_scope_off_waits(pr_hub, repo):
    t = to_merge(pr_hub)
    pr_hub.autopilot_start(2, ["write", "retry"])
    run(pr_hub.auto.drain(30))
    assert pr_hub.store.ticket(t["trace_id"])["status"] == "need_human"


def test_retry_once_then_wait(pr_hub):
    pr_hub.autopilot_start(2)
    r = pr_hub.auto.ingest(ev("issue", "偶发失败", "TRIAGE_FAIL", "demo"), "manual")
    run(pr_hub.auto.drain(90))
    t = pr_hub.store.ticket(r["trace_id"])
    # light 档只有 fake 一个平台，没人可换 → 原平台再试一次（多给 4 次），之后停下等你
    assert t["status"] == "need_human" and t["runs"] == 6, t["reason"]
    assert [s["status"] for s in _auto_steps(pr_hub, r["trace_id"])] == ["retry"]
    # agent 明确要你判断 / 要扩大权限的，不自动处理
    r2 = pr_hub.auto.ingest(ev("issue", "要改 out", "WANT_CODE", "demo"), "manual")
    r3 = pr_hub.auto.ingest({"kind": "weird", "title": "没有规则"}, "manual")
    run(pr_hub.auto.drain(60))
    for tid in (r2["trace_id"], r3["trace_id"]):
        assert pr_hub.store.ticket(tid)["status"] == "need_human" and _auto_steps(pr_hub, tid) == []


def test_retry_switches_when_another_platform_exists(pr_hub):
    pr_hub.auto.cfg["tiers"]["light"] = ["fake", "fake2"]
    pr_hub.autopilot_start(2, ["retry"])
    r = pr_hub.auto.ingest(ev("issue", "偶发失败", "TRIAGE_FAIL", "demo"), "manual")
    run(pr_hub.auto.drain(90))
    t = pr_hub.store.ticket(r["trace_id"])
    assert [s["status"] for s in _auto_steps(pr_hub, r["trace_id"])] == ["switch"]
    assert t["status"] == "need_human" and t["avoid_platform"] == "fake"
    assert any(s["kind"] == "run" and s["platform"] == "fake2" for s in pr_hub.store.steps(r["trace_id"]))


# ---------------------------------------------------------------- HTTP
def test_autopilot_api(hub):
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(build_app(hub), host="127.0.0.1", port=port, log_level="error"))
    th = threading.Thread(target=server.run, daemon=True); th.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)

    def post(path, body, headers):
        req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json", **headers}, method="POST")
        try:
            return 200, json.loads(urllib.request.urlopen(req).read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    try:
        assert post("/api/autopilot", {"hours": 2}, {})[0] == 403          # 跨站请求带不了这个头
        assert post("/api/autopilot", {"hours": 999}, {"X-AgentHub": "1"})[0] == 400
        code, d = post("/api/autopilot", {"hours": 2, "scopes": ["write", "retry"]}, {"X-AgentHub": "1"})
        assert code == 200 and d["active"] and d["scopes"] == ["write", "retry"]
        st = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state").read())
        assert st["autopilot"]["active"] and 7190 < st["autopilot"]["left_sec"] <= 7200
        assert post("/api/autopilot/stop", {}, {})[0] == 403
        code, d = post("/api/autopilot/stop", {}, {"X-AgentHub": "1"})
        assert code == 200 and not d["active"]
        assert (hub.s.data_dir / "autopilot.json").exists()
    finally:
        server.should_exit = True
        th.join(5)
