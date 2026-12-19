"""执行环境：能力声明、预检、model/effort、UTF-8。"""
import asyncio
import subprocess
import sys

import agenthub.server as srv
from agenthub.runner import RunResult, build_command, parse_model, utf8_env
from conftest import FAKE


def _spec(**extra):
    return {"cmd": [sys.executable, FAKE], "prompt_via": "stdin", "parse": "json:result", **extra}


def test_platforms_and_requires(hub, tmp_path):
    hub.specs = {"fake": _spec(capabilities={"matlab": False, "network": True, "notes": "沙箱里 MATLAB 报错"},
                                models=["a", "b"]),
                 "plain": _spec()}
    ag = hub.list_agents()
    assert ag["platforms"]["fake"] == {"matlab": False, "network": True, "notes": "沙箱里 MATLAB 报错",
                                       "models": ["a", "b"]}
    assert ag["platforms"]["plain"] == {} and "fake" in ag["callable_platforms"]

    async def go():
        main = hub.register("claude", "主控")["agent_id"]
        e = await hub.call(main, "fake", "x", "t", str(tmp_path), requires=["matlab"])
        assert "不支持 matlab" in e["error"] and "沙箱里 MATLAB 报错" in e["error"] and "hub_preflight" in e["error"]
        assert "call_id" in await hub.call(main, "fake", "x", "t", str(tmp_path), requires=["network"])
        assert "call_id" in await hub.call(main, "fake", "x", "t", str(tmp_path), requires=["gpu"])   # 未声明放行
        assert "call_id" in await hub.call(main, "plain", "x", "t", str(tmp_path), requires=["matlab"])
    asyncio.run(go())


def test_preflight_configured_and_check(hub, tmp_path):
    ok_cmd = [sys.executable, "-c", "print('ready-123')"]
    hub.specs = {"fake": _spec(preflight={"cmd": ok_cmd, "expect": "ready-\\d+"}),
                 "bad": _spec(preflight={"cmd": ok_cmd, "expect": "never-matches"}),
                 "none": _spec(capabilities={"matlab": False}),
                 "ag": {"mode": "bridge"}}

    async def go():
        r = await hub.preflight("fake", str(tmp_path))
        assert r["ok"] is True and r["exit_code"] == 0 and "ready-123" in r["output"] and "duration_sec" in r
        assert (await hub.preflight("bad", str(tmp_path)))["ok"] is False        # expect 不匹配
        r = await hub.preflight("none", str(tmp_path))
        assert r["ok"] is None and r["capabilities"] == {"matlab": False} and "未配置" in r["note"]
        # check：用平台自己的启动方式派极短任务（fake agent 按格式回 EXIT_CODE）
        r = await hub.preflight("fake", str(tmp_path), check="echo hi")
        assert r["ok"] is True and r["exit_code"] == 0 and "echo hi" in r["output"]
        r = await hub.preflight("fake", str(tmp_path), check="FAILCMD")
        assert r["ok"] is False and r["exit_code"] == 3
        assert "error" in await hub.preflight("ag", str(tmp_path), check="x")
        assert "error" in await hub.preflight("nope", str(tmp_path))
        assert [c for c in hub.store.comms() if c["kind"] == "preflight"]
    asyncio.run(go())


def test_preflight_readonly_defaults(hub, tmp_path, monkeypatch):
    def run(spec, prompt, cwd, write, timeout_s, env, **kw):
        assert not write and kw == dict(model="test-model", effort="high")
        return RunResult("done", "EXIT_CODE: 0")

    monkeypatch.setattr(srv, "run_agent", run)
    hub.specs["fake"].update(default_model="test-model", default_effort="medium", default_effort_readonly="high")
    assert asyncio.run(hub.preflight("fake", str(tmp_path), "echo ok"))["ok"]


def test_build_command_model_effort():
    spec = {"cmd": ["codex", "exec"], "model_args": ["-m", "{model}"],
            "effort_args": ["-c", "model_reasoning_effort={effort}"], "readonly_args": ["--sandbox", "read-only"],
            "tail": ["-"], "session_from": "json:s",
            "resume_cmd": ["codex", "exec", "{model_args}", "{effort_args}", "{mode_args}", "resume", "{session_id}"]}
    cmd, _ = build_command(spec, "p", False, "/o", model="gpt-x", effort="high")
    assert cmd[1:] == ["exec", "-m", "gpt-x", "-c", "model_reasoning_effort=high", "--sandbox", "read-only", "-"]
    cmd, _ = build_command(spec, "p", False, "/o", "sid", "gpt-x", "high")   # 续跑也带上，占位符位置
    assert cmd[1:] == ["exec", "-m", "gpt-x", "-c", "model_reasoning_effort=high", "--sandbox", "read-only",
                       "resume", "sid", "-"]
    cmd, _ = build_command(spec, "p", False, "/o")                           # 没传就不加
    assert cmd[1:] == ["exec", "--sandbox", "read-only", "-"]
    cmd, _ = build_command({"cmd": ["claude"], "model_args": ["--model", "{model}"]}, "p", False, "/o",
                           model="opus", effort="high")                      # 没配 effort_args：忽略
    assert cmd[1:] == ["--model", "opus"]


def test_parse_model():
    out = '{"result":"x","modelUsage":{"claude-opus-4":{"in":1}},"meta":{"model":"m1"}}'
    assert parse_model({"model_from": "json-keys:modelUsage"}, out, "") == "claude-opus-4"
    assert parse_model({"model_from": "json:meta.model"}, out, "") == "m1"
    assert parse_model({"model_from": "regex:(?m)^model:\\s*(\\S+)"}, "", "x\nmodel: gpt-5\nsession id: 1") == "gpt-5"
    assert parse_model({"model_from": "json:nope.x"}, out, "") is None
    assert parse_model({}, out, "") is None


def test_model_in_results(hub, tmp_path, monkeypatch):
    seen = []

    def fake_run(spec, prompt, cwd, write, timeout_s, env, **kw):
        seen.append(kw)
        return RunResult("done", "ok", model="real-model" if kw.get("model") == "asked" else None)
    monkeypatch.setattr(srv, "run_agent", fake_run)
    hub.specs = {"fake": _spec(model="plat-default", model_args=["-m", "{model}"])}

    async def go():
        main = hub.register("claude", "主控")["agent_id"]
        r = await hub.call(main, "fake", "a", "t", str(tmp_path), model="asked", effort="high")
        res = await hub.result(r["call_id"], wait_sec=20)
        assert res["model"] == "real-model" and res["model_source"] == "reported" and res["effort"] == "high"
        assert "忽略 effort" in res["note"]                                   # 没配 effort_args
        assert seen[0] == {"model": "asked", "effort": "high"}
        assert "模型: real-model（reported）" in open(res["output_path"], encoding="utf-8").read()
        r = await hub.call(main, "fake", "b", "t", str(tmp_path), model="other")   # 没解析到：回落请求值
        res = await hub.result(r["call_id"], wait_sec=20)
        assert (res["model"], res["model_source"]) == ("other", "requested")
        r = await hub.call(main, "fake", "c", "t", str(tmp_path))                  # 没请求：平台默认
        res = await hub.result(r["call_id"], wait_sec=20)
        assert (res["model"], res["model_source"]) == ("plat-default", "default")
        assert hub.calls_brief()["calls"][0]["model"] == "plat-default"
    asyncio.run(go())


def test_subprocess_env_is_utf8(hub, tmp_path):
    assert utf8_env()["PYTHONUTF8"] == "1"

    async def go():
        main = hub.register("claude", "主控")["agent_id"]
        r = await hub.call(main, "fake", "环境", "PRINT_ENV", str(tmp_path))
        res = await hub.result(r["call_id"], wait_sec=20)
        assert "PYTHONUTF8=1" in res["output"] and "PYTHONIOENCODING=utf-8" in res["output"]
    asyncio.run(go())


def test_encoding_check(hub, tmp_path, monkeypatch):
    hub.allow_write = True
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)

    def fake_run(spec, prompt, cwd, write, timeout_s, env, **kw):
        (tmp_path / "bad_fffd.md").write_text("中文�损坏", encoding="utf-8")
        (tmp_path / "bad_gbk.txt").write_bytes("中文内容".encode("gbk"))
        (tmp_path / "bad_q.md").write_text("??? ?? ???", encoding="utf-8")
        (tmp_path / "good.md").write_text("正常的中文，含问号？??吗", encoding="utf-8")
        (tmp_path / "data.bin").write_bytes(b"\xff\xfe")   # 非文本扩展名不查
        return RunResult("done", "ok")
    monkeypatch.setattr(srv, "run_agent", fake_run)

    async def go():
        main = hub.register("claude", "主控")["agent_id"]
        r = await hub.call(main, "fake", "写中文", "t", str(tmp_path), write=True)
        res = await hub.result(r["call_id"], wait_sec=20)
        files = {i["file"] for i in res["encoding_issues"]}
        assert files == {"bad_fffd.md", "bad_gbk.txt", "bad_q.md"}
        assert "编码可疑：3 个文件" in res["summary"]
        msg = hub.inbox(main)["messages"][0]
        assert msg["from"] == "agenthub" and "编码可疑" in msg["text"]
        assert hub.calls_brief()["calls"][0]["encoding_issues"]
    asyncio.run(go())


def test_output_replacement_char_flagged(hub, tmp_path, monkeypatch):
    monkeypatch.setattr(srv, "run_agent", lambda *a, **k: RunResult("done", "乱码�"))

    async def go():
        main = hub.register("claude", "主控")["agent_id"]
        r = await hub.call(main, "fake", "读", "t", str(tmp_path))
        res = await hub.result(r["call_id"], wait_sec=20)
        assert res["encoding_issues"][0]["file"] == "(输出)"
    asyncio.run(go())


def test_cli_default_model_effort(hub, tmp_path, monkeypatch):
    """命令行平台没传 model/effort 时用 default_model/default_effort，且真的传给 CLI；显式传值优先。"""
    seen = []

    def fake_run(spec, prompt, cwd, write, timeout_s, env, **kw):
        seen.append(kw)
        return RunResult("done", "ok")
    monkeypatch.setattr(srv, "run_agent", fake_run)
    hub.specs = {"fake": _spec(default_model="gpt-6.2-sol", default_effort="high",
                               model_args=["-m", "{model}"], effort_args=["-c", "e={effort}"])}
    assert hub.list_agents()["platforms"]["fake"] == {"default_model": "gpt-6.2-sol", "default_effort": "high"}

    async def go():
        main = hub.register("claude", "主控")["agent_id"]
        res = await hub.result((await hub.call(main, "fake", "a", "t", str(tmp_path)))["call_id"], wait_sec=20)
        assert seen[-1] == {"model": "gpt-6.2-sol", "effort": "high"}
        assert (res["model"], res["model_source"], res["effort"]) == ("gpt-6.2-sol", "default", "high")
        assert "note" not in res
        r = await hub.call(main, "fake", "b", "t", str(tmp_path), model="gpt-6.1-sol", effort="xhigh")
        res = await hub.result(r["call_id"], wait_sec=20)
        assert seen[-1] == {"model": "gpt-6.1-sol", "effort": "xhigh"} and res["model_source"] == "requested"
    asyncio.run(go())


def test_shipped_codex_defaults():
    from agenthub.config import REPO_ROOT, load_agents
    from agenthub.runner import build_command
    codex = load_agents(REPO_ROOT / "config" / "agents.json")["codex"]
    assert (codex["default_model"], codex["default_effort"]) == ("gpt-6.3-astra", "medium")
    assert codex["default_effort_readonly"] == "high"
    cmd, _ = build_command(codex, "p", True, "/o", model=codex["default_model"], effort=codex["default_effort"])
    assert ["-m", "gpt-6.3-astra"] == cmd[cmd.index("-m"):cmd.index("-m") + 2]
    assert "model_reasoning_effort=medium" in cmd and cmd[-1] == "-"


def test_readonly_effort(hub, tmp_path):
    hub.specs["fake"].update(default_effort="medium", default_effort_readonly="high",
                             effort_args=["--effort", "{effort}"])
    assert hub.list_agents()["platforms"]["fake"]["default_effort_readonly"] == "high"

    async def go():
        main = hub.register("claude", "主控")["agent_id"]
        for write, effort, expected in [(False, "", "high"), (True, "", "medium"), (False, "low", "low")]:
            r = await hub.call(main, "fake", "测试", "t", str(tmp_path), write=write, grant_write=write, effort=effort)
            res = await hub.result(r["call_id"], wait_sec=20)
            assert res["effort"] == expected
            assert res["effort_source"] == ("requested" if effort else "default")
    asyncio.run(go())
