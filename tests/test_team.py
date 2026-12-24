"""假 Codex 在临时目录里模拟 JSONL、会话和续跑。"""
import asyncio
import sqlite3
import sys
import tomllib

import pytest

from agenthub.config import REPO_ROOT, load_agents
from agenthub.runner import Rollout, build_command
from agenthub.store import SCHEMA, Store
from test_automation import ev, pr_hub, repo  # 复用临时 Git 仓库和假工单平台

ROLE = dict(name="audit", responsibility='审查 "中文" \\ \n\x00\x7f 😀 & echo secret',
            instructions="指令\n第二行", model="m-1", effort="high")
TEAM = [ROLE, dict(name="other", responsibility="未分配")]


@pytest.mark.parametrize("start", [5, "5"])
def test_rollout_parent_history(tmp_path, start):
    r = Rollout(tmp_path, "child")
    r.consume(dict(type="session_meta", payload=dict(agent_role="audit", subagent_history_start_ordinal=start)))
    r.consume(dict(type="turn_context", ordinal=1, payload=dict(model="parent")))
    msg = dict(type="token_count", info=dict(total_token_usage=dict(total_tokens=43)))
    r.consume(dict(type="event_msg", ordinal=2, payload=msg))
    r.consume(dict(type="event_msg", ordinal=4, payload=dict(type="turn_aborted")))
    assert r.info == {"name": "audit"}
    r.consume(dict(type="turn_context", ordinal=5, payload=dict(model="child")))
    r.consume(dict(type="event_msg", ordinal=6, payload=msg))
    assert r.info["model"] == "child" and r.info["tokens"] == 43
    msg["info"]["total_token_usage"]["cached_input_tokens"] = 44
    r.consume(dict(type="event_msg", ordinal=7, payload=msg))
    assert r.info["tokens"] == 0

FAKE = r"""
import json, os, sys, time
from pathlib import Path

prompt = sys.stdin.read()
args = sys.argv
resume = "resume" in args
assert "secret" not in str(args) and "--json" in args
assert "agents.max_concurrent_threads_per_session=2" in args
role = next(x for x in args if x.startswith("agents.audit.config_file="))
assert "\\" not in role
if resume:
    assert args.index(role) < args.index("resume") and "leader" in args
else:
    assert "agent_type=audit" in prompt and "task_name=audit" in prompt
root = Path(os.environ["CODEX_HOME"]) / "sessions/2026/12/18"
root.mkdir(parents=True, exist_ok=True)
def record(kind, **payload):
    with (root / "rollout-date-child.jsonl").open("a", encoding="utf8") as f:
        print(json.dumps(dict(type=kind, payload=payload)), file=f)
def emit(kind, **kw):
    print(json.dumps(dict(type=kind, **kw)), flush=True)
sys.stderr.write("x"*150000)
emit("thread.started", thread_id="leader", model="actual", effort="low")
record("session_meta", agent_role="audit", id="child")
record("session_meta", agent_role="parent", id="leader")
record("turn_context", model="parent")
record("turn_context", model="real", effort="medium")
record("event_msg", type="token_count", info={"total_token_usage":{
    "total_tokens": 85 if resume else 70, "cached_input_tokens": 60 if resume else 50}})
ids = ["child", "missing"] if "partial" in prompt else ["child"]
emit("item.completed", item=dict(type="collab_tool_call", tool="spawn_agent", receiver_thread_ids=ids))
if "mainlog" in prompt:
    with (root / "rollout-date-leader.jsonl").open("w", encoding="utf8") as f:
        print(json.dumps(dict(type="turn_context", payload=dict(model="leader-model", effort="high"))), file=f)
        print(json.dumps(dict(type="event_msg", payload=dict(type="token_count",
              info={"total_token_usage":{"total_tokens": 199548, "cached_input_tokens": 173542}}))), file=f, end="")
if "hang" in prompt:
    time.sleep(60)
if "fail" in prompt:
    sys.exit(1)
record("event_msg", type="turn_aborted" if "abort" in prompt else "task_complete", last_agent_message="好"*300)
if "pause" in prompt:
    while not Path("release").exists():
        time.sleep(.05)
emit("item.completed", item=dict(type="agent_message", text="fallback"))
emit("turn.completed", usage=dict(input_tokens=210 if resume else 150, cached_input_tokens=60, output_tokens=10))
if resume:
    Path(args[args.index("--output-last-message")+1]).write_text("final", encoding="utf8")
"""


@pytest.fixture
def squad(hub, tmp_path):
    fake = tmp_path / "fake codex.py"
    fake.write_text(FAKE, encoding="utf8")
    spec = load_agents(REPO_ROOT / "config/agents.json")["codex"]
    for key in ("cmd", "resume_cmd"):
        spec[key][:2] = [sys.executable, str(fake)]
    spec["env"] = {"CODEX_HOME": str(tmp_path)}
    hub.specs["codex"] = spec
    return hub.register("claude", "主控")["agent_id"]


def test_validation(squad, hub, tmp_path):
    invalid = [[], TEAM * 4, [ROLE, ROLE], [None], [dict(ROLE, bad=True)]]
    invalid += [[dict(ROLE, name=n)] for n in ("worker", "explorer", "default", "A", "a&", "a"*33)]
    invalid += [[dict(ROLE, **{k: v})] for k, v in [
        ("instructions", "a"*4001), ("responsibility", " "), ("responsibility", "x"*201),
        ("model", "bad&"), ("effort", "a"*81), ("model", None)]]
    for team in invalid:
        assert "error" in asyncio.run(hub.call(squad, "codex", "r", "t", str(tmp_path), team=team))
    assert "不支持" in asyncio.run(hub.call(squad, "fake", "r", "t", str(tmp_path), team=TEAM))["error"]
    assert len(hub.store.agents(False)) == 1
    cmd, _ = build_command(hub.specs["codex"], "p", False, "o")
    assert "--json" not in cmd and [a for a in cmd if "agents." in a] == ["agents.enabled=false"]


async def wait_member(hub, cid, status):
    for _ in range(150):
        r = hub.calls_brief()["calls"][0]
        if r["team"][0]["status"] == status:
            return await hub.result(cid)
        await asyncio.sleep(.05)
    raise AssertionError(r)


def test_live_resume(squad, hub, tmp_path):
    async def go():
        r = await hub.call(squad, "codex", "组长", "pause", str(tmp_path), team=TEAM)
        cid = r["call_id"]
        live = await wait_member(hub, cid, "done")
        assert live["status"] == "running"
        a, b = live["team"]
        assert a["tokens"] == 20
        assert b["status"] == "not_spawned"
        assert a["model"] == "real" and a["effort"] == "medium" and a["summary"] == "好"*200
        assert hub.store.agent(a["agent_id"])["parent_id"] == r["sub_agent_id"]
        path = hub.s.data_dir / "teams" / cid / "audit.toml"
        role = tomllib.loads(path.read_text(encoding="utf8"))
        assert role["description"] == ROLE["responsibility"]
        assert ROLE["instructions"] in role["developer_instructions"]
        assert role["model"] == "m-1" and role["model_reasoning_effort"] == "high"
        assert (await hub.ask(r["sub_agent_id"], "继续？"))["ok"]
        (tmp_path / "release").touch()
        for _ in range(100):
            if cid not in hub.running_cli:
                break
            await asyncio.sleep(.05)
        assert hub.store.call(cid)["tokens"] == (150 - 60 + 10) + 20
        assert (await hub.continue_call(squad, cid, "继续"))["mode"] == "resume"
        fin = await hub.result(cid, 15)
        assert fin["status"] == "done" and fin["tokens"] == 185, fin
        assert fin["output"].startswith("fallback") and fin["output"].endswith("final")
        assert fin["model"] == "actual" and fin["effort"] == "low"
        assert len(hub.store.calls()) == 1 and len(fin["team"]) == 2
        assert hub.calls_brief()["calls"][0]["team"] == fin["team"]
    asyncio.run(go())


@pytest.mark.parametrize("task,status", [("hang", "timeout"), ("hang cancel", "cancelled"),
                                         ("fail", "failed"), ("partial", "done"), ("abort", "done")])
def test_close(squad, hub, tmp_path, task, status):
    async def go():
        r = await hub.call(squad, "codex", "组长", task, str(tmp_path), team=TEAM,
                           timeout_min=.03 if status == "timeout" else 1)
        cid = r["call_id"]
        if status == "cancelled":
            await wait_member(hub, cid, "working")
            hub.cancel(squad, cid)
        res = await hub.result(cid, 10)
        assert res["status"] == status, res
        if task == "partial":
            assert res["tokens_partial"] and res["tokens"] == 120
            assert res["team"][-1]["status"] == "done"
        else:
            assert res["team"][0]["status"] == "failed"
        assert all(a["status"] != "working" for a in hub.store.team_members(r["sub_agent_id"]))
    asyncio.run(go())


def test_migration(tmp_path):
    path = tmp_path / "old.db"
    with sqlite3.connect(path) as db:
        db.executescript(SCHEMA)
    store = Store(path)
    a = store.register("fake", "x")
    assert a["tokens"] is None and a["thread_id"] is None
    assert "team" in {r["name"] for r in store._all("PRAGMA table_info(calls)")}


def test_ticket_effort(pr_hub):
    for spec in pr_hub.specs.values():
        spec.update(default_effort="medium", default_effort_readonly="high", effort_args=["--effort", "{effort}"])
    ticket = pr_hub.auto.ingest(ev("change", "测试", "WANT_CODE BAD_FIRST", "demo"), "manual")
    asyncio.run(pr_hub.auto.drain(90))
    steps = pr_hub.store.steps(ticket["trace_id"])
    efforts = {step["stage"]: step["effort"] for step in steps if step["kind"] == "run"}
    assert efforts == {"triage": "high", "code": "medium", "fix": "medium", "review": "high"}


def test_main_rollout(squad, hub, tmp_path):
    async def go():
        r = await hub.call(squad, "codex", "组长", "mainlog", str(tmp_path), team=TEAM)
        res = await hub.result(r["call_id"], 10)
        assert res["team"][0]["tokens"] == 20
        assert res["tokens"] == 26006 + 20
        assert res["model"] == "leader-model" and res["effort"] == "high"
        assert res["output"] == "fallback"
    asyncio.run(go())
