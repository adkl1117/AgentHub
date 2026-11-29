"""第 3、4 期：待你决定 → 决定回流；本地合并、复检、撤销、自动合并、发布、推送。"""
import subprocess

import pytest

from test_automation import ev, git, pr_hub, repo, run  # noqa: F401  (复用 fixture)


def to_merge(h):
    r = h.auto.ingest(ev("change", "把 out.txt 写成 good", "WANT_CODE", "demo"), "manual")
    run(h.auto.drain(90))
    t = h.store.ticket(r["trace_id"])
    assert t["status"] == "need_human" and t["stage"] == "merge"
    return t


def actions(h, tid):
    return [o["action"] for o in h.auto.options(h.store.ticket(tid))]


def test_approve_merge_then_verify(pr_hub, repo):
    t = to_merge(pr_hub)
    assert actions(pr_hub, t["trace_id"]) == ["merge", "fix", "rereview", "close"]
    assert "error" in pr_hub.auto.decide(t["trace_id"], "revert")
    assert pr_hub.auto.decide(t["trace_id"], "merge")["ok"]
    run(pr_hub.auto.drain(60))
    t2 = pr_hub.store.ticket(t["trace_id"])
    assert t2["status"] == "done" and "复检通过" in t2["reason"], t2["reason"]
    assert (repo / "out.txt").read_text() == "good"            # 合进了本地 main
    assert t["branch"] not in git(repo, "branch")               # 分支删了
    assert t2["worktree"] == ""
    kinds = [(s["kind"], s["status"]) for s in pr_hub.store.steps(t["trace_id"])]
    assert ("decision", "merge") in kinds and ("commit", "merged") in kinds and ("check", "pass") in kinds


def test_merge_refused_when_repo_dirty(pr_hub, repo):
    t = to_merge(pr_hub)
    (repo / "README.md").write_text("我自己在改\n")
    pr_hub.auto.decide(t["trace_id"], "merge")
    run(pr_hub.auto.drain(60))
    t2 = pr_hub.store.ticket(t["trace_id"])
    assert t2["status"] == "need_human" and "没提交的改动" in t2["reason"]
    assert "merge" in actions(pr_hub, t["trace_id"])            # 收拾好之后可以再点一次


def test_send_back_with_note(pr_hub):
    t = to_merge(pr_hub)
    assert "error" in pr_hub.auto.decide(t["trace_id"], "fix")  # 必须写意见
    pr_hub.auto.decide(t["trace_id"], "fix", "变量名改清楚一点")
    run(pr_hub.auto.drain(60))
    t2 = pr_hub.store.ticket(t["trace_id"])
    assert t2["stage"] == "merge" and t2["fix_rounds"] == t["fix_rounds"] + 1
    fix_runs = [s for s in pr_hub.store.steps(t["trace_id"]) if s["kind"] == "run" and s["stage"] == "fix"]
    assert fix_runs and fix_runs[-1]["platform"] == t["author_platform"]


def test_rereview_avoids_last_reviewer(pr_hub):
    t = to_merge(pr_hub)
    pr_hub.auto.decide(t["trace_id"], "rereview")
    run(pr_hub.auto.drain(60))
    reviews = [s for s in pr_hub.store.steps(t["trace_id"]) if s["kind"] == "review"]
    # 作者 fake、上次审查 fake2 都排除后没人能审 → 转给你
    t2 = pr_hub.store.ticket(t["trace_id"])
    assert len(reviews) == 1 and t2["status"] == "need_human" and "审查平台" in t2["reason"]


def test_close_cleans_worktree(pr_hub, repo):
    t = to_merge(pr_hub)
    pr_hub.auto.decide(t["trace_id"], "close", "不需要了")
    t2 = pr_hub.store.ticket(t["trace_id"])
    assert t2["status"] == "closed" and t2["worktree"] == "" and t2["payload"] is None
    assert t["branch"] in git(repo, "branch")                   # 分支保留备查


def test_retry_after_limit_and_convert_to_code(pr_hub):
    r = pr_hub.auto.ingest(ev("issue", "偶发失败", "TRIAGE_FAIL", "demo"), "manual")
    run(pr_hub.auto.drain(60))
    tid = r["trace_id"]
    assert pr_hub.store.ticket(tid)["runs"] == 3
    assert actions(pr_hub, tid) == ["retry", "switch", "code", "close"]
    pr_hub.auto.decide(tid, "retry")
    run(pr_hub.auto.drain(60))
    t = pr_hub.store.ticket(tid)
    assert t["runs"] == 6 and t["status"] == "need_human" and t["bonus_runs"] == 4
    # 只读规则下需要改代码：你点「转为改代码」后才在分支里改
    r2 = pr_hub.auto.ingest(ev("issue", "要改 out", "WANT_CODE", "demo"), "manual")
    run(pr_hub.auto.drain(60))
    assert "只允许只读" in pr_hub.store.ticket(r2["trace_id"])["reason"]
    pr_hub.auto.decide(r2["trace_id"], "code", "顺手加个测试")
    run(pr_hub.auto.drain(90))
    t2 = pr_hub.store.ticket(r2["trace_id"])
    assert t2["mode"] == "pr" and t2["stage"] == "merge" and t2["branch"]


def test_verify_fail_then_revert(pr_hub, repo):
    t = to_merge(pr_hub)
    # 合并后主分支检查改成必然失败，模拟合并后才暴露的问题
    pr_hub.auto.cfg["projects"]["demo"]["checks"] = ["exit 1"]
    pr_hub.auto.decide(t["trace_id"], "merge")
    run(pr_hub.auto.drain(60))
    t2 = pr_hub.store.ticket(t["trace_id"])
    assert t2["status"] == "need_human" and t2["stage"] == "verify"
    assert actions(pr_hub, t["trace_id"]) == ["revert", "close"]
    pr_hub.auto.decide(t["trace_id"], "revert")
    run(pr_hub.auto.drain(60))
    t3 = pr_hub.store.ticket(t["trace_id"])
    assert t3["status"] == "closed" and "已撤销" in t3["reason"]
    assert not (repo / "out.txt").exists()


def test_auto_merge_rule(pr_hub, repo):
    pr_hub.auto.cfg["rules"][0]["mode"] = "auto_merge"
    r = pr_hub.auto.ingest(ev("change", "自动合并试试", "WANT_CODE", "demo"), "manual")
    run(pr_hub.auto.drain(90))
    t = pr_hub.store.ticket(r["trace_id"])
    assert t["status"] == "done" and (repo / "out.txt").exists()
    assert any(s["kind"] == "decision" and s["status"] == "auto" for s in pr_hub.store.steps(r["trace_id"]))


def test_release_and_push(pr_hub, repo, tmp_path):
    assert "error" in pr_hub.auto.release("demo")               # 还没有合并过的工单
    t = to_merge(pr_hub)
    pr_hub.auto.decide(t["trace_id"], "merge")
    run(pr_hub.auto.drain(60))
    r = pr_hub.auto.release("demo")
    assert r["tag"] == "v0.1.0" and "把 out.txt 写成 good" in r["notes"]
    assert "v0.1.0" in git(repo, "tag")
    assert "error" in pr_hub.auto.release("demo")               # 没有新东西
    assert pr_hub.auto.release("demo", allow_empty=True)["tag"] == "v0.1.1"
    st = pr_hub.auto.projects_state()[0]
    assert st["last_release"]["tag"] == "v0.1.1" and st["unreleased"] == 0
    # 推送：没有 origin 时报错；配置一个本地裸仓库当 origin 后成功
    assert "error" in pr_hub.auto.push("demo")
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    git(repo, "remote", "add", "origin", str(remote))
    assert pr_hub.auto.push("demo")["ok"]
    assert "v0.1.0" in subprocess.run(["git", "tag"], cwd=remote, capture_output=True, text=True).stdout
    assert [o["kind"] for o in pr_hub.store.ops()][:2] == ["push", "push"]


def test_flows_view_data(pr_hub):
    t = to_merge(pr_hub)
    f = pr_hub.auto.flows()
    row = next(x for x in f["tickets"] if x["trace_id"] == t["trace_id"])
    assert row["code_mode"] and row["current_agent"] == ""      # 处理完就清空处理人
    assert {s["platform"] for s in row["steps"] if s["kind"] == "run"} == {"fake", "fake2"}
    assert "payload" not in row


def test_assignee_and_play_file(pr_hub, repo):
    pr_hub.auto.cfg["rules"][0]["mode"] = "auto_merge"
    assert "error" in pr_hub.auto.ingest({**ev("change", "x", "WANT_CODE", "demo"), "assignee": "nobody"}, "manual")
    r = pr_hub.auto.ingest({**ev("change", "指定 fake2 来写", "WANT_CODE", "demo"), "assignee": "fake2"}, "manual")
    run(pr_hub.auto.drain(90))
    t = pr_hub.store.ticket(r["trace_id"])
    assert t["author_platform"] == "fake2" and t["status"] == "done"
    reviews = [s["platform"] for s in pr_hub.store.steps(r["trace_id"]) if s["kind"] == "review"]
    assert reviews == ["fake"]                                  # 审查自动换成另一个
    # 演示项目的静态文件：只能读项目目录里的文件
    pr_hub.auto.cfg["projects"]["demo"]["play"] = "README.md"
    assert pr_hub.auto.play_file("demo", "README.md")
    assert pr_hub.auto.play_file("demo", "../hub.db") is None
    assert pr_hub.auto.play_file("demo", ".git/config") is None


def test_rules_hot_reload(tmp_path, specs):
    import json
    from agenthub.config import Settings
    from agenthub.server import Hub
    from agenthub.store import Store
    s = Settings(home=tmp_path)
    h = Hub(s, store=Store(tmp_path / "hub.db"), agents=specs)   # 从文件读规则
    assert "newproj" not in h.auto.projects
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "rules.json").write_text(json.dumps({"projects": {"newproj": {"path": str(tmp_path)}}, "rules": []}))
    assert h.auto.maybe_reload() and "newproj" in h.auto.projects
    (tmp_path / "config" / "rules.json").write_text("{坏掉的 json")
    import os, time as _t
    os.utime(tmp_path / "config" / "rules.json", (_t.time() + 5, _t.time() + 5))
    assert not h.auto.maybe_reload() and "newproj" in h.auto.projects   # 读坏了就保留旧规则
