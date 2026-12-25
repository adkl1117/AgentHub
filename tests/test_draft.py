"""Use mock MCP replies and an isolated receipt tree. Never launch a model."""
import asyncio
import hashlib
import json
from types import SimpleNamespace

import pytest

from agenthub import draft


SOURCE = """import json, platform
with open("input.json", "r", encoding="utf-8") as f:
    x = json.load(f)["x"]
with open("result.json", "w", encoding="utf-8") as f:
    json.dump({"metrics":{"y":x**2},"version":platform.python_version()},f,allow_nan=False)
raise RuntimeError("The CLI must never execute this file")
"""


def example():
    return {"case.json": dict(id="square", label="平方", entry="solve.py", engine="python",
                              parameters=dict(x=dict(type="number", default=2)), metrics=dict(y={})),
            "solve.py": SOURCE}


class Mock:
    def __init__(self, home):
        self.log = []
        self.receipt = home / "data" / "calls" / "call-012abc.md"
        self.receipt.parent.mkdir(parents=True)
        self.author = dict(name="author", platform="codex", status="done", call_id="call-012abc",
                           output_path=str(self.receipt), reviewer="review_author")
        entry = dict(round=1, verdict="pass", call_id="call-789def", target_call_id="call-012abc")
        self.reviewer = dict(name="review_author", platform="codex", status="done", call_id="call-789def",
                             review_of="author", verdict="pass", review_history=[entry])
        self.result = dict(status="done", project_id="project-c01fee", roles=[self.author, self.reviewer],
                           plan={"node_review": True, "token_budget": 100000})
        self.write(json.dumps(example(), ensure_ascii=False))

    def write(self, text):
        self.receipt.write_text("- call_id: call-012abc\n- 平台: codex\n- 职责: author\n- 状态: done\n"
                                "- 模型: test\n\n---\n\n" + text, encoding="utf-8")
        self.author["approved_digest"] = hashlib.sha256(text.encode("utf-8")).hexdigest()

    async def call_tool(self, name, args):
        self.log.append((name, args))
        value = {"hub_project_preview": dict(node_review=True, token_budget=100000),
                 "hub_register": dict(agent_id="codex-test"),
                 "hub_project_start": dict(self.result, status="running"),
                 "hub_project": self.result,
                 "hub_status": {"ok": True}}[name]
        return SimpleNamespace(structured_content=value)


def invoke(tmp_path, service):
    dest = tmp_path / "output"
    asyncio.run(draft.generate(service, tmp_path, "平方", dest, 100000))
    return dest


@pytest.mark.parametrize("revised", [False, True])
def test_authorized_draft_only(tmp_path, revised):
    mcp = Mock(tmp_path)
    if revised:
        final = mcp.reviewer["review_history"][0]
        final["round"] = 2
        mcp.reviewer["review_history"].insert(0, dict(round=1, verdict="changes"))
        mcp.write(json.dumps(example()) + "\nR1: accept | fixed\n")
    target = invoke(tmp_path, mcp)
    assert {p.name for p in target.iterdir()} == {"case.json", "solve.py"}
    assert (target / "solve.py").read_text(encoding="utf-8") == SOURCE
    assert not (tmp_path / "config").exists()
    assert [op for op, _ in mcp.log] == [
        "hub_project_preview", "hub_register", "hub_project_start", "hub_project", "hub_status"]
    start = mcp.log[2][1]
    assert start["policy"] == dict(node_review=True, token_budget=100000)
    assert start["roles"][0]["write"] is False
    assert mcp.log[-1][1]["status"] == "done"


@pytest.mark.parametrize("mutation", [
    lambda m: m.author.pop("approved_digest"),
    lambda m: m.author.update(approved_digest="1" * 64),
    lambda m: m.author.update(output_path="other.md"),
    lambda m: m.author.update(call_id="../escape"),
    lambda m: m.author.update(platform="other"),
    lambda m: m.reviewer.update(verdict="changes"),
    lambda m: m.reviewer["review_history"][0].update(target_call_id="call-999999"),
    lambda m: m.reviewer["review_history"][0].update(call_id="call-999999"),
    lambda m: m.reviewer.update(review_history=[]),
    lambda m: m.result.update(status="need_human"),
    lambda m: m.result["plan"].update(node_review=False),
    lambda m: m.write(json.dumps(example()) + " " * 8000),
    lambda m: m.write("界" * 14000),
    lambda m: m.write(json.dumps(example()) + "\nAnd also files..."),
    lambda m: m.write(json.dumps({**example(), "../evil.py": "pass"})),
    lambda m: m.write('{"solve.py":"a","solve.py":"b","case.json":{}}'),
])
def test_unapproved_or_changed_receipt(tmp_path, mutation):
    mcp = Mock(tmp_path)
    mutation(mcp)
    with pytest.raises(ValueError):
        invoke(tmp_path, mcp)
    assert not (tmp_path / "output").exists()
    assert mcp.log[-1][1]["status"] == "failed"


@pytest.mark.parametrize("source", [
    "return 1", "invalid (", "import os\n" + SOURCE, SOURCE.replace("input.json", "../input.json"),
    SOURCE.replace("result.json", "/tmp/file.json"), SOURCE + "\nexec('anything')",
    SOURCE + "\nopen('extra.md','w')", SOURCE + "\nfrom pathlib import Path",
    SOURCE + "\nwrite = open", SOURCE + "\nprint(platform.os)", "# coding: utf-7\n" + SOURCE,
])
def test_bad_script(tmp_path, source):
    mcp = Mock(tmp_path)
    mcp.write(json.dumps({**example(), "solve.py": source}))
    with pytest.raises((ValueError, SyntaxError)):
        invoke(tmp_path, mcp)
    assert not (tmp_path / "output").exists()


@pytest.mark.parametrize("change", [
    dict(id="../bad"), dict(entry="other.py"), dict(engine="matlab"), dict(metrics={}),
    dict(parameters={"x": {"type": "number", "default": True}}), dict(files={"a": ["x.csv"]}),
])
def test_bad_manifest(tmp_path, change):
    mcp = Mock(tmp_path)
    payload = example()
    payload["case.json"].update(change)
    mcp.write(json.dumps(payload))
    with pytest.raises(ValueError):
        invoke(tmp_path, mcp)
    assert not (tmp_path / "output").exists()


def test_existing_output_fails_before_dispatch(tmp_path):
    mcp = Mock(tmp_path)
    (tmp_path / "output").mkdir()
    (tmp_path / "config").mkdir()
    with pytest.raises(FileExistsError):
        invoke(tmp_path, mcp)
    with pytest.raises(ValueError):
        asyncio.run(draft.generate(mcp, tmp_path, "test", tmp_path / "config" / "draft", 100000))
    assert not mcp.log


def test_real_project_protocol_with_fake_agents(hub, tmp_path, monkeypatch):
    from agenthub.server import build_server
    from test_node_review import PASS, simulate

    hub.specs["codex"] = dict(hub.specs["fake"], effort_args=["--effort", "{effort}"], default_model="test")
    seen = simulate(monkeypatch, [json.dumps(example(), ensure_ascii=False), PASS])
    monkeypatch.chdir(tmp_path)

    async def go():
        async with draft.Client(build_server(hub)) as client:
            await draft.generate(client, tmp_path, "平方", tmp_path / "out", 100000)
    asyncio.run(asyncio.wait_for(go(), 15))
    assert [kw["effort"] for _, _, kw in seen] == ["medium", "high"]
    assert all(not write for _, write, _ in seen)
    assert (tmp_path / "out" / "solve.py").read_text(encoding="utf-8") == SOURCE
