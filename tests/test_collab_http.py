"""合作项目控制台和 MCP 接口，只使用假平台。"""
import asyncio
import json

from starlette.testclient import TestClient

from agenthub.server import build_app, build_server

ROLE = dict(name="build", platform="fake", responsibility="实现", task="示例", write=True)
HEAD = {"X-AgentHub": "1"}


def test_console(hub, tmp_path):
    hub.allow_write = False
    hub.specs["fake"]["team"] = True
    hub.specs["offline"] = {"mode": "bridge"}
    team = [dict(name="mapper", responsibility="定位", instructions="private")]
    body = dict(title="示例", goal="目标", cwd=str(tmp_path), roles=[dict(ROLE, team=team)])

    app = build_app(hub)
    url = "/api/collab"
    remote = TestClient(app, client=("192.0.2.1", 1234))
    assert remote.post(url, headers=HEAD, json=body).status_code == 403
    with TestClient(app) as c:
        templates = c.get(url + "/templates").json()
        assert "build_review" in templates["templates"]
        assert templates["platforms"] == templates["team_platforms"] == ["fake"]
        assert c.post(url, json=body).status_code == 403
        assert c.post(url, headers=HEAD, json={}).status_code == 400
        p = c.post(url, headers=HEAD, json=body).json()
        assert p["by"] == "console" and not p["external"]

        state = c.get("/api/state").json()
        assert state["collab"]["projects"][0]["project_id"] == p["project_id"]
        assert state["write_requests"][0]["team"] == [dict(name="mapper", responsibility="定位")]
        path = url + "/" + p["project_id"] + "/"
        for action in ("answer", "retry", "accept", "cancel"):
            assert c.post(path + action, json={}).status_code == 403
            res = c.post(path + action, headers=HEAD, json={})
            if action == "cancel":
                assert res.json()["status"] == "cancelled"
            else:
                assert res.status_code == 400 and res.json()["error"]
        local = hub.s.home / "config" / "teams.json"
        local.parent.mkdir(exist_ok=True)
        local.write_text("{", encoding="utf-8")
        assert c.get(url + "/templates").status_code == 400


def test_mcp_projects(hub, tmp_path):
    mcp = build_server(hub)
    owner = hub.register("fake", "owner")["agent_id"]
    other = hub.register("fake", "other")["agent_id"]
    hub.allow_write = False

    async def call(name, **args):
        res = await mcp.call_tool("hub_project" + name, args)
        data = res.structured_content or json.loads(res.content[0].text)
        return data.get("result", data)

    async def run():
        assert "hub_project_accept" not in {t.name for t in await mcp.list_tools()}
        args = dict(title="t", goal="g", cwd=str(tmp_path), roles=[ROLE])
        for caller in ("", "unknown"):
            assert "error" in await call("_start", caller_id=caller, **args)
        p = await call("_start", caller_id=owner, **args)
        assert set(p) == {"project_id", "title", "status", "roles"}
        pid = p["project_id"]
        assert "task" not in (await call("", project_id=pid))["roles"][0]
        for action in ("_retry", "_cancel"):
            assert "发起者" in (await call(action, caller_id=other, project_id=pid))["error"]
        hub.collab._set_status(pid, "failed")
        retry = await call("_retry", caller_id=owner, project_id=pid)
        assert set(retry) == set(p) and retry["status"] == "running"
        end = await call("_cancel", caller_id=owner, project_id=pid)
        assert set(end) == set(p) and end["status"] == "cancelled"
    asyncio.run(run())


def test_team_checked_before_dispatch(hub, tmp_path):
    second = dict(ROLE, name="later", depends_on=["build"], team=[{"name": "mapper"}])
    for enabled in (False, True):
        hub.specs["fake"]["team"] = enabled
        result = asyncio.run(hub.collab.start("t", "g", tmp_path, roles=[ROLE, second]))
        assert ("responsibility" if enabled else "不支持") in result["error"]
        assert not hub.collab.list()
