"""命令行写任务的受保护目录报告。"""
import asyncio
import json

import pytest

from agenthub import scope, server
from agenthub.store import Store
from test_continue import new_hub, rspecs, wait_session


@pytest.fixture
def root(hub, tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    hub.allow_write = True
    path = tmp_path / "work"
    for folder in ("repo", "backup", "nested/repo/.git"):
        (path / folder).mkdir(parents=True)
    hub.s.scope_file.parent.mkdir(exist_ok=True)
    hub.s.scope_file.write_text(json.dumps(dict(root=str(path), watch=["repo", "backup", "nested"])),
                                encoding="utf-8")
    return path


async def run(hub, root, task="x", paths=None):
    main = hub.register("claude", "主控")["agent_id"]
    r = await hub.call(main, "fake", "测试", task, str(root), write=True, write_paths=paths)
    result = await hub.result(r["call_id"], 15)
    assert result["status"] == "done"
    assert (await hub.result(r["call_id"])).get("scope_report") == result.get("scope_report")
    brief = hub.calls_brief()["calls"][0]
    if "scope_report" in result:
        assert brief["scope_report"] == {k: v for k, v in result["scope_report"].items() if k != "examples"}
    else:
        assert "scope_report" not in brief
    return main, result


def test_classification(hub, root):
    (root / "repo/a").write_bytes(b"old")
    other = hub.store.start_call("parent", "parallel", "fake", "parallel")
    hub.store.update_call(other, write_flag=1, write_paths=json.dumps(hub._resolve_paths(str(root), ["repo/b"])))
    task = "WRITE_FILE=repo/a WRITE_FILE=repo/b WRITE_FILE=backup/c WRITE_FILE=nested/repo/d"
    main, result = asyncio.run(run(hub, root, task, ["repo/a"]))
    r = result["scope_report"]
    assert r["complete"] and r["dirs"] == "3/3" and r["files"] == 4 and r["elapsed"] >= 0
    assert (r["allowed"], r["shared"], r["outside"]) == (1, 1, 2)
    assert r["examples"] == {"allowed": ["修改 repo/a"], "shared": ["新增 repo/b"],
                             "outside": ["新增 backup/c", "新增 nested/repo/d"]}
    assert not r["wide_scope"] and "范围外候选" in result["summary"]
    assert "范围外候选" in hub.inbox(main)["messages"][0]["text"]
    assert result["scope_check"] == "skipped(非 git 仓库)"


def test_wide(hub, root):
    _, result = asyncio.run(run(hub, root, " ".join(f"WRITE_FILE=repo/{i}" for i in range(8))))
    r = result["scope_report"]
    assert r["wide_scope"] and r["allowed"] == 8 and len(r["examples"]["allowed"]) == 5


@pytest.mark.parametrize("case", ["missing", "limit", "broken", "snapshot", "diff", "absent", "other"])
def test_config_and_failures(hub, root, monkeypatch, case):
    path = hub.s.scope_file
    (root / "repo/old").write_bytes(b"old")
    if case == "missing":
        (root / "backup").rmdir()
    elif case == "limit":
        path.write_text(json.dumps(dict(root=str(root), watch=["repo"], max_entries=1)), encoding="utf-8")
    elif case == "broken":
        path.write_text("{", encoding="utf-8")
    elif case == "absent":
        path.unlink()
    elif case == "other":
        root = root / "nested"
    else:
        def fail(*args):
            raise RuntimeError("oops")
        monkeypatch.setattr(scope, case, fail)
    main, result = asyncio.run(run(hub, root, "WRITE_FILE=repo/new", ["copy"]))
    if case in ("absent", "other"):
        assert "scope_report" not in result
        return
    r = result["scope_report"]
    assert not r["complete"] and r["errors"] and "检查不完整" in result["summary"]
    assert "检查不完整" in hub.inbox(main)["messages"][0]["text"]
    assert "删除" not in str(r["examples"])
    if case == "missing":
        assert r["dirs"] == "2/3" and len(r["errors"]) == 1
    if case == "limit":
        assert r["dirs"] == "0/1" and "max_entries" in str(r["errors"])
    if case == "broken":
        assert "配置" in str(r["errors"])


def test_no_readonly_scan(hub, root, monkeypatch):
    hub.allow_write = False
    seen = []
    monkeypatch.setattr(scope, "load", lambda path: seen.append(path))

    async def go():
        main = hub.register("claude", "主控")["agent_id"]
        for write in (False, True):
            r = await hub.call(main, "fake", "读", "x", str(root), write=write)
            if write:
                hub.decide_write(r["call_id"], "readonly")
            assert "scope_report" not in await hub.result(r["call_id"], 10)
    asyncio.run(go())
    assert not seen


def test_timeout_reports_outside_once(hub, root, monkeypatch):
    def timeout(*args):
        (root / "backup/x").write_bytes(b"new")
        return server.RunResult("timeout", "timeout")

    monkeypatch.setattr(server, "run_agent", timeout)

    async def go():
        main = hub.register("claude", "主控")["agent_id"]
        call = await hub.call(main, "fake", "写", "x", str(root), write=True, write_paths=["repo"])
        result = await hub.result(call["call_id"], 10)
        assert result["status"] == "timeout" and "范围外候选" in result["summary"]
        r = result["scope_report"]
        assert r["complete"] and r["outside"] == 1
        assert r["examples"]["outside"] == ["新增 backup/x"]
        assert len([m for m in hub.inbox(main)["messages"] if "范围外候选" in m["text"]]) == 1
    asyncio.run(go())


@pytest.mark.parametrize("end", ["cancelled", "interrupted"])
def test_unfinished(hub, root, tmp_path, monkeypatch, end):
    import threading
    release = threading.Event()

    def hold(*args):
        release.wait(10)
        return server.RunResult("timeout", "timeout")

    monkeypatch.setattr(server, "run_agent", hold)

    async def go():
        main = hub.register("claude", "主控")["agent_id"]
        cid = (await hub.call(main, "fake", "写", "x", str(root), write=True))["call_id"]
        try:
            for _ in range(200):
                if hub.store.call(cid)["scope_report"]:
                    break
                await asyncio.sleep(.02)
            assert hub.store.call(cid)["scope_report"]
            if end == "cancelled":
                hub.cancel(main, cid)
            else:
                for task in list(hub.tasks):
                    task.cancel()
            other = new_hub(tmp_path)
            result = await other.result(cid)
            assert result["status"] == end
            r = result["scope_report"]
            assert not r["complete"] and "结束检查未完成" in r["errors"]
            assert other.calls_brief()["calls"][0]["scope_report"] == {k: v for k, v in r.items() if k != "examples"}
        finally:
            release.set()
    asyncio.run(go())


def test_resume_keeps_outside(hub, root):
    hub.specs = rspecs()

    async def go():
        main = hub.register("claude", "主控")["agent_id"]
        r = await hub.call(main, "fake", "写", "ASK_PARENT WRITE_FILE=repo/x", str(root),
                           write=True, write_paths=["copy"])
        cid = r["call_id"]
        assert (await hub.ask(r["sub_agent_id"], "继续？"))["ok"]
        await wait_session(hub, cid)
        first = (await hub.result(cid))["scope_report"]
        assert len([m for m in hub.inbox(main)["messages"] if "范围外候选" in m["text"]]) == 1
        assert first["outside"] == 1 and first["rounds"] == 1
        assert (await hub.continue_call(main, cid, "继续"))["mode"] == "resume"
        last = (await hub.result(cid, 15))["scope_report"]
        assert not any("范围外候选" in m["text"] for m in hub.inbox(main)["messages"])
        assert last["complete"] and not last.get("errors") and last["rounds"] == 2
        assert last["outside"] == 1 and last["examples"]["outside"] == ["新增 repo/x"]
    asyncio.run(go())


def test_migration(tmp_path):
    path = tmp_path / "old.db"
    db = Store(path)
    cid = db.start_call("p", "a", "fake", "old")
    db._x("ALTER TABLE calls DROP COLUMN scope_report")
    db._db.close()
    assert Store(path).call(cid)["scope_report"] is None
