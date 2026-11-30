import asyncio
import io
import json
import sys
import time

import pytest

from agenthub.limits import Limits, parse_codex_rate_limits, read_codex_limits_live
from agenthub.server import Quota

from agenthub.store import Store


def test_mailbox_deletes_body_after_read(tmp_path):
    st = Store(tmp_path / "h.db")
    a = st.register("claude", "主控")
    b = st.register("codex", "实现")
    st.send(a["id"], b["id"], "[类型] 请求")
    assert st.pending_count(b["id"]) == 1
    msgs = st.take_inbox(b["id"])
    assert msgs[0]["text"] == "[类型] 请求"
    assert st.take_inbox(b["id"]) == []
    # 只剩元数据
    c = st.comms()[0]
    assert (c["from_id"], c["to_id"], c["kind"], c["chars"]) == (a["id"], b["id"], "message", 7)


def test_send_rules(hub):
    a = hub.register("claude", "主控")["agent_id"]
    assert "error" in hub.send(a, "nobody", "hi")
    assert "error" in hub.send(a, a, "x" * 5000)
    assert hub.send(a, a, "ok") == {"ok": True}


def test_call_roundtrip(hub, tmp_path):
    async def go():
        main = hub.register("claude", "主控")["agent_id"]
        r = await hub.call(main, "fake", "写函数", "实现 add()", str(tmp_path))
        assert "call_id" in r
        res = await hub.result(r["call_id"], wait_sec=20)
        assert res["status"] == "done"
        assert res["output"].startswith(f"done by {r['sub_agent_id']}")
        again = await hub.result(r["call_id"])
        assert again["output"].startswith("(已取过")
        assert again["summary"]
        sub = hub.store.agent(r["sub_agent_id"])
        assert sub["role"] == "sub" and sub["parent_id"] == main and sub["status"] == "done"
        assert hub.store.agent(main)["status"] == "working"
    asyncio.run(go())


def test_sub_summary_from_hub_done_wins(hub, tmp_path):
    async def go():
        main = hub.register("claude", "主控")["agent_id"]
        r = await hub.call(main, "fake", "写函数", "x", str(tmp_path))
        hub.done(r["sub_agent_id"], "实现了 add，见 a.py")
        res = await hub.result(r["call_id"], wait_sec=20)
        assert res["summary"] == "实现了 add，见 a.py"
    asyncio.run(go())


def test_failure_and_depth_and_write_guard(hub, tmp_path):
    async def go():
        main = hub.register("claude", "主控")["agent_id"]
        r = await hub.call(main, "fake", "会失败", "FAIL", str(tmp_path))
        res = await hub.result(r["call_id"], wait_sec=20)
        assert res["status"] == "failed"
        assert "error" in await hub.call(main, "fake", "x", "y", str(tmp_path), write=True)
        assert "error" in await hub.call(main, "nope", "x", "y", str(tmp_path))
        assert "error" in await hub.call(main, "fake", "x", "y", str(tmp_path / "missing"))
        # 深度：main(0) -> s1(1) -> s2(2) -> 拒绝
        s1 = hub.store.register("fake", "a", role="sub", parent_id=main)
        s2 = hub.store.register("fake", "b", role="sub", parent_id=s1["id"])
        assert s2["depth"] == 2
        assert "error" in await hub.call(s2["id"], "fake", "c", "d", str(tmp_path))
    asyncio.run(go())


def test_timeout(hub, tmp_path):
    async def go():
        main = hub.register("claude", "主控")["agent_id"]
        r = await hub.call(main, "fake", "慢", "SLEEP", str(tmp_path), timeout_min=0)
        res = await hub.result(r["call_id"], wait_sec=20)
        assert res["status"] == "timeout"
    hub.s.default_timeout_min = 0
    asyncio.run(go())


def test_tokens_recorded(hub, tmp_path):
    async def go():
        main = hub.register("claude", "主控")["agent_id"]
        r = await hub.call(main, "fake", "写函数", "x", str(tmp_path))
        await hub.result(r["call_id"], wait_sec=20)
        assert hub.store.call(r["call_id"])["tokens"] == 1500
        assert hub.snapshot()["tokens_today"] == {"fake": 1500}
    asyncio.run(go())


def test_parse_tokens_variants():
    from agenthub.runner import parse_tokens
    assert parse_tokens('{"usage": {"total_tokens": 42}}', "") == 42
    assert parse_tokens("hello", "tokens used: 12,345") == 12345
    assert parse_tokens("hello", "") is None


def test_codex_limits_from_session_file(tmp_path):
    import json as _j
    from agenthub.limits import read_codex_limits
    d = tmp_path / "sessions" / "2026" / "11" / "28"
    d.mkdir(parents=True)
    ev = {"type": "event_msg", "payload": {"type": "token_count", "rate_limits": {
        "primary": {"used_percent": 23.0, "window_minutes": 300, "resets_at": 9999999999},
        "secondary": {"used_percent": 41.5, "window_minutes": 10080, "resets_at": 9999999999}}}}
    (d / "rollout-x.jsonl").write_text('{"type":"session_meta"}\n' + _j.dumps(ev) + "\n")
    r = read_codex_limits(tmp_path)
    assert r["five_hour"]["used"] == 23.0 and r["seven_day"]["used"] == 41.5


def test_claude_limits_update(hub):
    hub.limits.update_claude({"five_hour": {"used_percentage": 12, "resets_at": 9999999999},
                              "seven_day": {"used_percentage": 55, "resets_at": 9999999999}})
    lim = hub.snapshot()["limits"]["claude"]
    assert lim["five_hour"]["used"] == 12 and lim["seven_day"]["used"] == 55


def test_install_claude_statusline(tmp_path):
    import importlib.util, json
    spec = importlib.util.spec_from_file_location("isl", "scripts/install_claude_statusline.py")
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    f = tmp_path / "settings.json"
    f.write_text(json.dumps({"model": "opus", "statusLine": {"type": "command", "command": "other.sh"}}))
    assert "没有改动" in m.install(f)
    m.install(f, force=True)
    cfg = json.loads(f.read_text())
    assert cfg["model"] == "opus" and "claude_statusline.py" in cfg["statusLine"]["command"]
    assert cfg["statusLine"]["refreshInterval"] == 60 and (tmp_path / "settings.json.bak").exists()
    assert "已写入" in m.install(f)  # 已是 AgentHub 的状态栏时可直接更新


def test_codex_limits_prefer_newest_event_over_newest_file(tmp_path):
    import json as _j, os as _os
    from agenthub.limits import read_codex_limits
    d = tmp_path / "sessions"
    d.mkdir()

    def ev(ts, used):
        return _j.dumps({"timestamp": ts, "type": "event_msg", "payload": {"rate_limits": {
            "primary": {"used_percent": used, "window_minutes": 300, "resets_at": 9999999999}}}})
    new, old = d / "rollout-new.jsonl", d / "rollout-old.jsonl"
    new.write_text(ev("2026-11-29T22:22:05.125Z", 100.0) + "\n")
    old.write_text(ev("2026-10-27T22:14:33.710Z", 11.0) + "\n")  # 旧会话被续上，文件 mtime 更新
    _os.utime(new, (1000, 1000))
    r = read_codex_limits(tmp_path)
    assert r["five_hour"]["used"] == 100.0


def test_bridge_platform_roundtrip(tmp_path):
    from agenthub.config import Settings
    from agenthub.server import Hub
    from agenthub.store import Store

    hub = Hub(Settings(home=tmp_path), store=Store(tmp_path / "b.db"),
              agents={"ag": {"mode": "bridge", "model": "flash"}})

    async def go():
        main = hub.register("claude", "主控")["agent_id"]
        r = await hub.call(main, "ag", "查资料", "x", str(tmp_path))
        assert "error" in r and "桥接不在线" in r["error"]
        assert "ag" not in hub.list_agents()["callable_platforms"]
        assert hub.bridge_next("ag") is None  # 心跳
        assert "ag" in hub.list_agents()["callable_platforms"]
        r = await hub.call(main, "ag", "查资料", "列出文件", str(tmp_path))
        await asyncio.sleep(0)
        job = hub.bridge_next("ag")
        assert job["call_id"] == r["call_id"] and job["model"] == "flash"
        assert r["sub_agent_id"] in job["prompt"] and "hub_done" in job["prompt"]
        assert hub.bridge_update(r["call_id"], "started", "对话 c1") == {"ok": True}
        hub.done(r["sub_agent_id"], "找到 3 个文件")
        res = await hub.result(r["call_id"], wait_sec=10)
        assert res["status"] == "done" and res["summary"] == "找到 3 个文件"

        r2 = await hub.call(main, "ag", "会失败", "x", str(tmp_path), model="hydrogen xhigh")
        await asyncio.sleep(0)
        assert hub.bridge_next("ag")["model"] == "gemini-4-hydrogen-xhigh"
        hub.bridge_update(r2["call_id"], "failed", "开不了对话")
        res2 = await hub.result(r2["call_id"], wait_sec=10)
        assert res2["status"] == "failed" and "开不了对话" in res2["output"]
        assert hub.snapshot()["bridges"]["ag"]["online"] is True
    asyncio.run(go())


def test_pick_platform_skips_offline_bridge(tmp_path):
    from agenthub.config import Settings
    from agenthub.server import Hub, normalize_model
    from agenthub.store import Store

    hub = Hub(Settings(home=tmp_path), store=Store(tmp_path / "p.db"),
              agents={"antigravity": {"mode": "bridge"}, "codex": {"cmd": ["codex"]}},
              rules={"tiers": {"light": ["antigravity", "codex"]}})
    assert hub.auto.pick_platform("light") == "codex"  # 桥接离线 -> 跳过
    hub.bridge_next("antigravity")  # 心跳
    assert hub.auto.pick_platform("light") == "antigravity"
    assert normalize_model("hydrogen xhigh") == "gemini-4-hydrogen-xhigh"
    assert normalize_model("Flash-Lite") == "flash_lite"
    assert normalize_model("gemini-3.8-flash-high") == "gemini-3.8-flash-high"


def test_config_snippets_are_valid_json():
    import json
    from pathlib import Path
    for f in Path("config/snippets").glob("*.json"):
        json.loads(f.read_text(encoding="utf-8"))  # Antigravity 遇到 "D:\A" 这类非法转义会拒绝加载 sidecar


def test_rules_project_placeholders():
    import sys
    from agenthub.automation import _expand_project
    from agenthub.config import REPO_ROOT
    p = _expand_project({"path": "{code}", "base": "main", "checks": ["{python} -m pytest -q"]})
    assert p["path"] == str(REPO_ROOT) and p["checks"] == [f'"{sys.executable}" -m pytest -q']


@pytest.mark.parametrize("by_id", [False, True])
def test_parse_codex_rate_limits(by_id):
    rl = {"primary": {"usedPercent": 16, "windowDurationMins": 300, "resetsAt": 1796043495},
          "secondary": {"usedPercent": 18, "windowDurationMins": 10080, "resetsAt": 1796591877},
          "planType": "plus"}
    result = {"rateLimits": rl}
    if by_id:
        result = {"rateLimitsByLimitId": {"codex": rl}, "rateLimits": {"planType": "other"}}
    assert parse_codex_rate_limits(result, 42) == {
        "source": "Codex 官方接口", "live": True, "at": 42, "plan": "plus",
        "five_hour": {"used": 16, "minutes": 300, "resets_at": 1796043495},
        "seven_day": {"used": 18, "minutes": 10080, "resets_at": 1796591877}}
    for bad in (None, [], {}, {"rateLimits": {"primary": "无效"}}):
        assert parse_codex_rate_limits(bad, 42) is None


@pytest.mark.parametrize("mode", ["success", "error", "hang"])
def test_codex_live_protocol(tmp_path, mode):
    script = tmp_path / "fake.py"
    script.write_text("""import sys, json, time
mode = sys.argv[1]
assert sys.argv[2] == "app-server"
for method in ("initialize", "initialized", "account/rateLimits/read"):
    msg = json.loads(sys.stdin.readline())
    assert msg["jsonrpc"] == "2.0" and msg["method"] == method
    if method == "initialize":
        assert msg["params"]["clientInfo"]["name"] == "agenthub"
        print('{"id":1,"result":{}}', flush=True)
print("non-json")
print('{"method":"notification"}', flush=True)
if mode == "hang":
    time.sleep(30)
elif mode == "error":
    print('{"id":2,"error":{"code":-1}}', flush=True)
else:
    print('{"id":2,"result":{"rateLimits":{"primary":{"usedPercent":16}}}}', flush=True)
sys.stdin.read()
""", encoding="utf-8")
    start = time.monotonic()
    entry = read_codex_limits_live([sys.executable, str(script), mode], timeout=2)
    if mode == "success":
        assert entry["five_hour"]["used"] == 16 and entry["live"]
    else:
        assert entry is None
    assert time.monotonic() - start < 4


def test_limits_refresh_codex():
    live = {"at": 20, "live": True, "source": "Codex 官方接口"}
    results = iter([live, None, None])
    files = iter([{"at": 10}, {"at": 30}])
    limits = Limits(codex_live=lambda: next(results), codex_files=lambda: next(files))
    limits.refresh_codex()
    assert limits.get()["codex"]["live"]
    limits.refresh_codex()
    assert limits.get()["codex"]["at"] == 20
    limits.refresh_codex()
    assert limits.get()["codex"]["at"] == 30
    limits = Limits(codex_live=lambda: None, codex_files=lambda: {"at": 10})
    limits.refresh_codex()
    entry = limits.get()["codex"]
    assert entry["live"] is False and entry["hint"] == "使用 Codex 后更新"


def test_claude_persistence_and_age(tmp_path, monkeypatch):
    state = tmp_path / "data" / "limits.json"
    monkeypatch.setattr(time, "time", lambda: 100)
    limits = Limits(state)
    limits.update_claude({"five_hour": {"used_percentage": 50, "resets_at": 110},
                          "seven_day": {"used_percentage": 60, "resets_at": 90}})
    monkeypatch.setattr(time, "time", lambda: 125)
    entry = Limits(state).get()["claude"]
    assert entry == limits.get()["claude"]
    assert entry["age"] == 25 and entry["live"] is False
    assert entry["five_hour"]["stale"] and entry["seven_day"]["used"] == 60
    state.write_text("{", encoding="utf-8")
    assert "还没收到数据" in Limits(state).get()["claude"]["hint"]


def test_quota_keeps_last_good_balance(monkeypatch):
    def fail(*args, **kwargs):
        raise OSError()
    quota = Quota()
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test")
    data = {"is_available": True, "balance_infos": [{"currency": "CNY", "total_balance": "49.71"}]}
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **kw: io.BytesIO(json.dumps(data).encode()))
    quota._refresh()
    good = quota.get()["deepseek"]
    assert good["balances"] == [{"currency": "CNY", "total": "49.71"}] and good["available"]
    monkeypatch.setattr("urllib.request.urlopen", fail)
    quota._refresh()
    cached = quota.get()["deepseek"]
    assert cached == {**good, "error": "查询失败：OSError", "error_at": cached["error_at"]}
    assert cached["error_at"] >= good["at"]
