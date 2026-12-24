"""子任务固定开销和会话累计用量。"""
import asyncio
import json
from pathlib import Path

import pytest

from agenthub.runner import RunResult, build_command
from agenthub.server import _norm
from agenthub.store import Store
from test_continue import new_hub, start_and_ask, wait_session


def test_sub_prompt(hub, tmp_path):
    hub.specs["bridge"] = {"mode": "bridge"}
    cwd = str(tmp_path)

    def prompt(paths=None, team=None, platform="fake"):
        text = hub._sub_prompt("sub", "main", platform, "任务正文", paths, team, cwd=cwd)
        assert "不用读 agenthub-protocol skill" in text and text.count("agenthub-protocol") == 1
        assert "不用 hub_register" in text and "短任务不用" in text
        assert "PowerShell 读中文文件加 -Encoding UTF8" in text
        assert "hub_ask" in text and "hub_done" in text and "hub_send(to_id='parent')" in text
        assert "路径:行号" in text and text.endswith("任务正文")
        assert "做不下去就写明卡在哪、试过什么，不要瞎猜。" in text
        assert ("要改范围外的文件先用 hub_ask 问上级。" in text) == bool(paths)
        return text

    ro = prompt()
    assert "只读任务：不写任何文件，包括笔记" in ro and "原则上自己完成，不往下派活。" in ro
    assert "summary 要能独立看懂" in ro and "依据和细节只写在最终回复" in ro
    writable = prompt([_norm(str(tmp_path / "a.py"))])
    assert "不写笔记文件" in writable and "写文件用 -Encoding utf8" in writable
    assert "过程记录写到 .agenthub/notes/sub.md" in prompt([_norm(cwd)])
    team = prompt(team=[dict(name="audit", responsibility="检查")])
    assert "你是组长" in team and "agent_type=audit" in team and "不往下派活" not in team
    bridge = prompt(platform="bridge")
    assert "上级必须知道的都写进 summary" in bridge and "写在最终回复" not in bridge


@pytest.mark.parametrize("platform", ["codex", "codex-deepseek"])
def test_solo_args(platform):
    spec = json.loads((Path(__file__).parents[1] / "config/agents.json").read_text(encoding="utf8"))[platform]
    assert spec["tokens_cumulative"] is True
    args = ["-c", "features.multi_agent=false", "-c", "agents.enabled=false"]
    plain = spec.copy()
    assert plain.pop("solo_args") == args
    for sid in (None, "sid"):
        for write in (False, True):
            cmd, _ = build_command(spec, "p", write, "out", sid)
            i = cmd.index(args[1]) - 1
            assert cmd[i:i+4] == args and cmd[-1] == "-"
            assert i + 4 <= cmd.index("resume" if sid else "-")
            assert cmd[:i] + cmd[i+4:] == build_command(plain, "p", write, "out", sid)[0]
        if platform == "codex":
            cmd, _ = build_command(spec, "p", False, "out", sid, team=[dict(name="audit", file="role")])
            assert "--json" in cmd and args[1] not in cmd and args[3] not in cmd
    assert build_command({"cmd": ["python", "a"], "tail": ["-"]}, "p", False, "out")[0][1:] == ["a", "-"]


@pytest.mark.parametrize("latest, expected, base", [(1200, 1200, 0), (None, 1000, 0), (900, 1000, 0),
                                                    (1200, 1200, 400)])
def test_session_usage(tmp_path, monkeypatch, latest, expected, base):
    hub = new_hub(tmp_path)
    hub.specs["fake"]["tokens_cumulative"] = True
    results = iter([RunResult("done", "q", tokens=1000, session_id="s"), RunResult("done", "end", tokens=latest)])
    monkeypatch.setattr("agenthub.server.run_agent", lambda *a, **kw: next(results))

    async def go():
        main, r = await start_and_ask(hub, tmp_path)
        cid = r["call_id"]
        hub.store.update_call(cid, session_tokens_base=base)
        await wait_session(hub, cid)
        assert hub.store.call(cid)["tokens"] == 1000 - base
        assert (await hub.continue_call(main, cid, "ok"))["mode"] == "resume"
        fin = await hub.result(cid, wait_sec=10)
        assert fin["status"] == "done" and fin["tokens"] == expected - base
        row = hub.store.call(cid)
        assert row["session_tokens"] == (latest if latest == expected else None) and row["session_id"] == "s"
        if latest != expected:
            retry = await hub.call(main, "fake", "审核", "重试", str(tmp_path), resume_call_id=cid)
            assert "session_tokens" in retry["error"]
    asyncio.run(go())


@pytest.mark.parametrize("cumulative, expected", [(True, 1000), (False, 2200)])
def test_changed_session(tmp_path, monkeypatch, cumulative, expected):
    hub = new_hub(tmp_path)
    if cumulative:
        hub.specs["fake"]["tokens_cumulative"] = True
    results = iter([RunResult("done", "q", tokens=1000, session_id="s"),
                    RunResult("done", "end", tokens=1200, session_id="other")])
    monkeypatch.setattr("agenthub.server.run_agent", lambda *a, **kw: next(results))

    async def go():
        main, r = await start_and_ask(hub, tmp_path)
        cid = r["call_id"]
        await wait_session(hub, cid)
        assert (await hub.continue_call(main, cid, "ok"))["mode"] == "resume"
        assert (await hub.result(cid, wait_sec=10))["tokens"] == expected
        assert hub.store.call(cid)["session_tokens"] is None
    asyncio.run(go())


def test_second_question(tmp_path, monkeypatch):
    hub = new_hub(tmp_path)
    hub.specs["fake"]["tokens_cumulative"] = True
    usage = iter([1000, None, 1300])
    monkeypatch.setattr("agenthub.server.run_agent", lambda *a, **kw: RunResult(
        "done", "ok", tokens=next(usage), session_id="s"))

    async def go():
        main, r = await start_and_ask(hub, tmp_path)
        cid = r["call_id"]
        hub.store.update_call(cid, session_tokens_base=400)
        await wait_session(hub, cid)
        assert (await hub.continue_call(main, cid, "ok"))["mode"] == "resume"
        await asyncio.sleep(0)  # 让续跑进入 _run
        assert cid in hub.running_cli
        assert (await hub.ask(r["sub_agent_id"], "再问"))["ok"]
        assert "这一轮还没结束" in (await hub.continue_call(main, cid, "稍等"))["error"]
        await wait_session(hub, cid)
        assert hub.store.call(cid)["session_tokens"] is None and hub.store.call(cid)["tokens"] == 600
        assert (await hub.continue_call(main, cid, "ok"))["mode"] == "resume"
        assert (await hub.result(cid, wait_sec=10))["status"] == "done"
        assert hub.store.call(cid)["session_tokens"] == 1300 and hub.store.call(cid)["tokens"] == 900
    asyncio.run(go())


def test_normal_session(tmp_path):
    hub = new_hub(tmp_path)

    async def go():
        main = hub.register("claude", "主控")["agent_id"]
        r = await hub.call(main, "fake", "检查", "直接完成", str(tmp_path))
        assert (await hub.result(r["call_id"], wait_sec=10))["status"] == "done"
        assert hub.store.call(r["call_id"])["session_id"] == "sess-fake"
    asyncio.run(go())


def test_upgrade_calls(tmp_path):
    path = tmp_path / "hub.db"
    db = Store(path)
    cid = db.start_call("main", "sub", "fake", "检查")
    db._x("ALTER TABLE calls DROP COLUMN session_tokens")
    db._x("ALTER TABLE calls DROP COLUMN session_tokens_base")
    row = Store(path).call(cid)
    assert row["session_tokens"] is None and row["session_tokens_base"] == 0
