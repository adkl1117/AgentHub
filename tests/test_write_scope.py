"""写权限：按授权自动放行、写入范围冲突、越界检测。"""
import asyncio
import json
import os
import subprocess
import time

from agenthub.config import Settings
from agenthub.server import Hub, build_server
from agenthub.store import Store
from conftest import make_rules


def _dirs(tmp_path):
    proj, proj2 = tmp_path / "proj", tmp_path / "proj2"
    proj.mkdir(); proj2.mkdir()
    return proj, proj2


def test_allow_grant_auto_allows_later_calls(hub, specs2, tmp_path):
    proj, proj2 = _dirs(tmp_path)
    (proj / "sub").mkdir()

    async def go():
        main = hub.register("claude", "主控")["agent_id"]
        r = await hub.call(main, "fake", "写", "x", str(proj), write=True)
        assert r["write"] == "pending"
        out = hub.decide_write(r["call_id"], "allow_grant", hours=1)
        assert out["ok"] and out["grant_id"]
        assert (await hub.result(r["call_id"], wait_sec=20))["status"] == "done"
        # 同平台、授权目录下（含子目录）：直接运行
        r2 = await hub.call(main, "fake", "写2", "x", str(proj / "sub"), write=True)
        assert "write" not in r2
        res = await hub.result(r2["call_id"], wait_sec=20)
        assert res["write_decision"].startswith("grant:")
        # write_paths 也必须在授权内
        r3 = await hub.call(main, "fake", "写3", "x", str(proj), write=True, write_paths=[str(proj2)])
        assert r3["write"] == "pending"
        hub.cancel(main, r3["call_id"])
        # 前缀陷阱：proj2 不在 proj 授权下
        r4 = await hub.call(main, "fake", "写4", "x", str(proj2), write=True)
        assert r4["write"] == "pending"
        hub.cancel(main, r4["call_id"])
        # 不同平台
        hub.specs = specs2
        r5 = await hub.call(main, "fake2", "写5", "x", str(proj), write=True)
        assert r5["write"] == "pending"
        hub.cancel(main, r5["call_id"])
        hub.specs = {"fake": specs2["fake"]}
        # 撤销后仍询问
        gid = hub.store.grants()[0]["id"]
        assert hub.revoke_grant(gid)["ok"] and "error" in hub.revoke_grant(gid)
        r6 = await hub.call(main, "fake", "写6", "x", str(proj), write=True)
        assert r6["write"] == "pending"
        hub.cancel(main, r6["call_id"])
        # 过期后仍询问
        g2 = hub.add_grant("*", str(proj), 1)["id"]
        r7 = await hub.call(main, "fake", "写7", "x", str(proj), write=True)
        assert "write" not in r7
        await hub.result(r7["call_id"], wait_sec=20)
        hub.store._x("UPDATE write_grants SET expires_at=? WHERE id=?", (time.time() - 1, g2))
        r8 = await hub.call(main, "fake", "写8", "x", str(proj), write=True)
        assert r8["write"] == "pending"
        hub.cancel(main, r8["call_id"])
    asyncio.run(go())


def test_grant_path_must_cover_request(hub, tmp_path):
    proj, _ = _dirs(tmp_path)

    async def go():
        main = hub.register("claude", "主控")["agent_id"]
        r = await hub.call(main, "fake", "写", "x", str(proj), write=True)
        assert "error" in hub.decide_write(r["call_id"], "allow_grant", hours=1, path=str(tmp_path / "proj2"))
        assert "error" in hub.decide_write(r["call_id"], "allow_grant", hours=0)
        out = hub.decide_write(r["call_id"], "allow_grant", hours=2, scope=1)   # 上一级
        assert out["ok"]
        assert hub.store.grants()[0]["path"] == os.path.normcase(str(tmp_path))
        await hub.result(r["call_id"], wait_sec=20)
    asyncio.run(go())


def test_no_mcp_tool_creates_grants(hub):
    async def go():
        tools = {t.name for t in (await build_server(hub).list_tools())}
        assert "hub_call" in tools
        assert not [n for n in tools if "grant" in n or "auth" in n]
    asyncio.run(go())


def test_write_paths_overlap_and_release(hub, tmp_path):
    hub.allow_write = True

    async def go():
        main = hub.register("claude", "主控")["agent_id"]
        a = await hub.call(main, "fake", "改 src", "SLEEP", str(tmp_path), write=True, write_paths=["src"])
        assert "call_id" in a
        e = await hub.call(main, "fake", "改文件", "x", str(tmp_path), write=True, write_paths=["src/x.py"])
        assert "冲突" in e["error"] and a["call_id"] in e["error"]
        e = await hub.call(main, "fake", "改上级", "x", str(tmp_path), write=True)   # 缺省整个 cwd 也冲突
        assert "冲突" in e["error"]
        ok = await hub.call(main, "fake", "改 lib", "x", str(tmp_path), write=True, write_paths=["lib"])
        assert "call_id" in ok
        await hub.result(ok["call_id"], wait_sec=20)
        hub.cancel(main, a["call_id"])    # 终态释放
        again = await hub.call(main, "fake", "改 src", "x", str(tmp_path), write=True, write_paths=["src"])
        assert "call_id" in again
        await hub.result(again["call_id"], wait_sec=20)
        # 只读调用不占范围
        ro = await hub.call(main, "fake", "读", "SLEEP", str(tmp_path))
        assert "call_id" in ro
        hub.cancel(main, ro["call_id"])
    asyncio.run(go())


def test_waiting_for_parent_keeps_scope_after_restart(tmp_path, specs):
    a = Hub(Settings(home=tmp_path), store=Store(tmp_path / "hub.db"), agents=specs, rules=make_rules())
    a.allow_write = True

    async def go():
        main = a.register("claude", "主控")["agent_id"]
        r = await a.call(main, "fake", "改 src", "SLEEP", str(tmp_path), write=True, write_paths=["src"])
        await a.ask(r["sub_agent_id"], "q")
        b = Hub(Settings(home=tmp_path), store=Store(tmp_path / "hub.db"), agents=specs, rules=make_rules())
        b.allow_write = True
        assert b.store.call(r["call_id"])["status"] == "waiting_for_parent"
        e = await b.call(main, "fake", "冲突", "x", str(tmp_path), write=True, write_paths=["src/a"])
        assert "冲突" in e["error"]
        a.cancel(main, r["call_id"])
    asyncio.run(go())


def _git_init(path):
    subprocess.run(["git", "init", "-q"], cwd=path, check=True)


def test_scope_violation_detected(hub, tmp_path):
    hub.allow_write = True
    _git_init(tmp_path)

    async def go():
        main = hub.register("claude", "主控")["agent_id"]
        r = await hub.call(main, "fake", "越界", "WRITE_FILE=src/a.py WRITE_FILE=other/b.py", str(tmp_path),
                           write=True, write_paths=["src"])
        res = await hub.result(r["call_id"], wait_sec=20)
        assert res["status"] == "done"
        assert res["scope_violations"] == ["other/b.py"]
        assert "越界改动：1 个文件" in res["summary"]
        msg = hub.inbox(main)["messages"][0]
        assert msg["from"] == "agenthub" and "other/b.py" in msg["text"]
        assert hub.calls_brief()["calls"][0]["scope_violations"] == ["other/b.py"]
        # 范围内的改动不算越界
        r2 = await hub.call(main, "fake", "守规矩", "WRITE_FILE=src/c.py", str(tmp_path),
                            write=True, write_paths=["src"])
        res2 = await hub.result(r2["call_id"], wait_sec=20)
        assert "scope_violations" not in res2 and "scope_check" not in res2
        assert hub.inbox(main)["messages"] == []
    asyncio.run(go())


def test_overlapping_writers(hub, tmp_path, monkeypatch):
    import agenthub.server as srv

    def writer(folder):
        cid = hub.store.start_call("parent", folder, "fake", folder)
        hub.store.update_call(cid, write_paths=json.dumps([srv._norm(str(tmp_path / folder))]), write_flag=1)
        return cid

    hub.store.finish_call(writer("past"), "done", "", "")
    time.sleep(.02)
    cid = writer("mine")
    hub.store.finish_call(writer("parallel"), "done", "", "")
    writer("active")
    files = {"mine/a", "parallel/b", "active/c", "past/d"}
    monkeypatch.setattr(srv, "_git_state", lambda cwd: (cwd, files))
    asyncio.run(hub._scope_check(cid, str(tmp_path), (str(tmp_path), set())))
    result = hub._call_extras(hub.store.call(cid))
    assert result["scope_check"] == "shared(2)"
    assert result["scope_violations"] == ["past/d"]


def test_scope_check_skipped_without_git(hub, tmp_path, monkeypatch):
    # --basetemp 可以放在仓库内，不能让 Git 向上找到外层仓库。
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    hub.allow_write = True

    async def go():
        main = hub.register("claude", "主控")["agent_id"]
        r = await hub.call(main, "fake", "写", "WRITE_FILE=a.txt", str(tmp_path), write=True, write_paths=["a.txt"])
        res = await hub.result(r["call_id"], wait_sec=20)
        assert res["status"] == "done" and res["scope_check"] == "skipped(非 git 仓库)"
        assert "scope_violations" not in res
    asyncio.run(go())


def test_sub_prompt_lists_write_paths(hub, tmp_path, monkeypatch):
    import agenthub.server as srv
    from agenthub.runner import RunResult
    hub.allow_write = True
    seen = []
    monkeypatch.setattr(srv, "run_agent", lambda spec, prompt, *a, **k: (seen.append(prompt), RunResult("done", "ok"))[1])

    async def go():
        main = hub.register("claude", "主控")["agent_id"]
        r = await hub.call(main, "fake", "写", "x", str(tmp_path), write=True, write_paths=["src"])
        await hub.result(r["call_id"], wait_sec=20)
    asyncio.run(go())
    assert "只允许修改：" in seen[0] and "src" in seen[0]


def test_grant_http_endpoints(hub, tmp_path):
    from starlette.testclient import TestClient
    from agenthub.server import build_app
    c = TestClient(build_app(hub))
    h = {"X-AgentHub": "1"}
    assert c.post("/api/grants", json={"platform": "fake", "path": str(tmp_path), "hours": 1}).status_code == 403
    r = c.post("/api/grants", json={"platform": "fake", "path": str(tmp_path), "hours": 1}, headers=h)
    gid = r.json()["id"]
    assert [g["id"] for g in hub.snapshot()["grants"]] == [gid]
    assert c.post("/api/grants", json={"platform": "nope", "path": str(tmp_path), "hours": 1}, headers=h).status_code == 400
    assert c.post(f"/api/grants/{gid}/revoke", json={}, headers=h).status_code == 200
    assert c.post(f"/api/grants/{gid}/revoke", json={}, headers=h).status_code == 400
    assert hub.snapshot()["grants"] == []
