"""模型和思考强度从 CLI、登记和调用记录进入控制台。"""
import asyncio
import sqlite3
import time
from pathlib import Path

import pytest

from agenthub import runner
from agenthub.config import Settings
from agenthub.runner import parse_effort, run_agent
from agenthub.server import Hub
from agenthub.store import SCHEMA, Store
from conftest import make_rules

EFFORT_REGEX = r"regex:(?m)^reasoning effort:\s*(\S+)"


def test_parse_effort_regex():
    spec = {"effort_from": EFFORT_REGEX}
    assert parse_effort(spec, "reasoning effort: high\n", "") == "high"
    assert parse_effort(spec, "output", "model: fake\nreasoning effort: xhigh") == "xhigh"
    assert parse_effort(spec, "", "reasoning effort: ") is None
    assert parse_effort({"effort_from": "regex:("}, "", "") is None
    assert parse_effort({}, "reasoning effort: high", "") is None


def test_parse_claude_session_effort(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    spec = {"effort_from": "claude-session"}
    project = tmp_path / "projects" / "test-project"
    project.mkdir(parents=True)
    session = project / "abcd-12.jsonl"
    session.write_bytes(b'{"type":"assistant","effort":"low"}\n'
                        b'{bad json\n'
                        b'{"type":"assistant","effort":"high"}\n'
                        b'{"type":"assistant","effort":42}\n'
                        b'{"type":"assistant","message":{"effort":"medium"}}\n'
                        b'{"type":"user","effort":"xhigh"}\n'
                        b'\xff\n')
    assert parse_effort(spec, "", "", "abcd-12") == "high"
    for sid in ("beef", "../abcd-12", "*", "not-a-hex-id", None):
        assert parse_effort(spec, "", "", sid) is None
    session.write_text('{"bad"', encoding="utf-8")
    assert parse_effort(spec, "", "", "abcd-12") is None


@pytest.mark.parametrize(("task", "status"), [("REPORT_EFFORT FAIL", "failed"),
                                             ("REPORT_EFFORT SLEEP", "timeout")])
def test_runner_reports_effort_when_call_does_not_finish(specs, tmp_path, monkeypatch, task, status):
    monkeypatch.setattr(runner, "_kill_tree", lambda proc: proc.kill())
    spec = {**specs["fake"], "effort_from": EFFORT_REGEX}
    res = run_agent(spec, task, str(tmp_path), False, 2)
    assert (res.status, res.effort) == (status, "medium")


@pytest.mark.parametrize(("asked", "configured", "task", "expected", "source"), [
    ("xhigh", True, "hello", "xhigh", "requested"),
    ("", True, "hello", "high", "default"),
    ("xhigh", False, "hello", "xhigh", "ignored"),
    ("", False, "hello", "", ""),
    ("xhigh", True, "REPORT_EFFORT", "medium", "reported"),
])
def test_effort_source(hub, tmp_path, asked, configured, task, expected, source):
    spec = hub.specs["fake"]
    if configured:
        spec.update(effort_args=["--effort", "{effort}"], default_effort="high")
    spec.update(effort_from=EFFORT_REGEX, model_from=r"regex:(?m)^model:\s*(\S+)")
    main = hub.register("fake", "主控")["agent_id"]

    async def go():
        call = await hub.call(main, "fake", "测试", task, str(tmp_path), effort=asked)
        cid = call["call_id"]
        result = await hub.result(cid, wait_sec=10)
        assert result["status"] == "done"
        assert (result.get("effort", ""), result.get("effort_source", "")) == (expected, source)
        for row in (hub.store.calls()[0], hub.store.calls_list()[0]):
            assert (row["effort"], row["effort_source"]) == (expected, source)
        if source == "reported":
            assert result["model"] == "fake-reported" and result["model_source"] == "reported"
        if source == "ignored":
            header = Path(result["output_path"]).read_text(encoding="utf-8").split("---", 1)[0]
            assert "xhigh" not in header and "effort" in result["note"]

    asyncio.run(go())


def test_pending_bridge_ignores_effort_and_keeps_message_call_id(hub, tmp_path):
    hub.allow_write = False
    hub.specs["bridge"] = {"mode": "bridge", "model": "flash", "effort_args": ["--effort", "{effort}"]}
    hub.bridge_seen["bridge"] = time.time()
    main = hub.register("fake", "主控")["agent_id"]

    async def go():
        call = await hub.call(main, "bridge", "测试", "hello", str(tmp_path), write=True, effort="high")
        cid = call["call_id"]
        approval, = hub.write_pending()
        assert (approval["model"], approval["effort"], approval["effort_source"]) == ("flash", "high", "ignored")
        assert hub.send(call["sub_agent_id"], "parent", "测试消息") == {"ok": True}
        message = hub.store.comms()[0]
        assert (message["kind"], message["call_id"], message["effort_source"]) == ("message", cid, "ignored")
        await asyncio.sleep(0)
        assert hub.cancel(main, cid)["ok"]
        await asyncio.gather(*hub.tasks)

    asyncio.run(go())


def test_register_model_effort_on_old_database(tmp_path, specs):
    db = tmp_path / "hub.db"
    with sqlite3.connect(db) as legacy:
        legacy.executescript(SCHEMA)
        legacy.execute("""INSERT INTO agents(id, platform, role, responsibility, status, started_at, last_seen)
                          VALUES('old', 'fake', 'main', '旧职责', 'expired', 1, 1)""")
        legacy.execute("ALTER TABLE calls ADD COLUMN effort TEXT")
        legacy.execute("""INSERT INTO calls(id, caller_id, callee_id, platform, responsibility, status, effort, started_at)
                          VALUES('old-call', 'old', 'sub', 'fake', '旧调用', 'done', 'high', 1)""")
    store = Store(db)
    hub = Hub(Settings(home=tmp_path), store=store, agents=specs, rules=make_rules())
    assert store.agent("old")["model"] is None and store.agent("old")["effort"] is None
    assert store.calls()[0]["effort"] == "high" and store.calls()[0]["effort_source"] is None

    new = hub.register("fake", "新职责", model=" new-model ", effort="medium")["agent_id"]
    hub.register("fake", "继续干", agent_id="old", model="m" * 81, effort="e" * 81)
    hub.register("fake", "继续干", agent_id="old", model="  ", effort="")
    agents = {a["id"]: a for a in hub.snapshot()["agents"]}
    assert (agents[new]["model"], agents[new]["effort"]) == ("new-model", "medium")
    assert (agents["old"]["model"], agents["old"]["effort"], agents["old"]["status"]) == (
        "m" * 80, "e" * 80, "working")
    hub.register("fake", "继续干", agent_id="old", effort="high")
    assert (store.agent("old")["model"], store.agent("old")["effort"]) == ("m" * 80, "high")


def test_steps_join_their_call(hub):
    store = hub.store
    cid = store.start_call("caller", "callee", "fake", "测试")
    store.update_call(cid, model="fake-reported", model_source="reported", effort="medium", effort_source="reported")
    store.add_step("trace-a", "event", summary="派单")
    store.add_step("trace-a", "run", call_id=cid, platform="fake", status="done", summary="说" * 200)
    store.add_step("trace-b", "run", call_id="missing", platform="fake", status="interrupted")
    bulk = store.steps_for(["trace-a", "trace-b"])
    assert bulk["trace-b"][0]["model"] is None and len(bulk["trace-a"][1]["summary"]) == 160
    for event, run in (store.steps("trace-a"), bulk["trace-a"]):
        assert event["model"] is None
        assert (run["model"], run["model_source"], run["effort"], run["effort_source"]) == (
            "fake-reported", "reported", "medium", "reported")


def _conversation(root, conv_id, rows):
    with sqlite3.connect(root / f"{conv_id}.db") as db:
        db.execute("CREATE TABLE gen_metadata(idx INTEGER, data BLOB)")
        db.executemany("INSERT INTO gen_metadata VALUES(?, ?)", list(enumerate(rows)))
    db.close()


def test_antigravity_model_from_conversation_db(tmp_path):
    _conversation(tmp_path, "aaaa-1111", [b"\x01gemini-4-x-high\x00", b"\x01gemini-4-x-high\x00",
                                          b"gemini-3-lite\x00gemini-4-x-xhigh\x00gemini-4-x-high"])
    _conversation(tmp_path, "bbbb-2222", [b"gemini-3-lite\x00gemini-4-x-xhigh"])
    (tmp_path / "cccc-3333.db").write_bytes(b"not a database, just some bytes" * 50)
    assert runner.antigravity_model("aaaa-1111", tmp_path) == "gemini-4-x-high"
    for bad in ("bbbb-2222", "cccc-3333", "dddd-4444", "../aaaa-1111", "", None):
        assert runner.antigravity_model(bad, tmp_path) is None


@pytest.mark.parametrize("asked,used,shown,source", [
    ("", "gemini-4-x-xhigh", "gemini-4-x-xhigh", "reported"),
    ("gemini-4-x-xhigh", "gemini-4-x", "gemini-4-x-xhigh", "reported"),
    ("", None, "flash", "default"),
])
def test_bridge_records_actual_model(hub, tmp_path, monkeypatch, asked, used, shown, source):
    looked = []
    monkeypatch.setattr("agenthub.server.antigravity_model", lambda conv: looked.append(conv) or used)
    hub.specs["bridge"] = {"mode": "bridge", "model": "flash", "model_from": "antigravity-db"}
    hub.bridge_seen["bridge"] = time.time()
    main = hub.register("fake", "主控")["agent_id"]

    async def go():
        call = await hub.call(main, "bridge", "测试", "hello", str(tmp_path), model=asked)
        await asyncio.sleep(0.1)
        hub.bridge_update(call["call_id"], "started", "Antigravity 对话 2153e002-bc7f-44e7")
        hub.done(call["sub_agent_id"], "完成")
        return await hub.result(call["call_id"], 10)

    res = asyncio.run(go())
    assert looked == ["2153e002-bc7f-44e7"]
    assert (res["status"], res["model"], res["model_source"]) == ("done", shown, source)
