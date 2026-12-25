"""Use real isolated solver processes for scans, checks, ranking and convergence."""
import asyncio
import json
import time
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from agenthub import casebook
from agenthub.engineering import Engineering
from agenthub.server import build_app
from test_case_jobs import register
from test_engineering import HEAD, idle


THERMAL = Path(__file__).resolve().parents[1] / "examples/research/thermal"
BASE = dict(project="experiment", case_id="case", metric="y", axes={"x": [1, 2, 3]},
            reference=None, retries=0)


def run(hub, **kw):
    lab = hub.engineering

    async def scenario():
        initial = lab.experiments.start(**{**BASE, **kw})
        assert initial["status"] == "running"
        assert not any(row["accepted"] is not None for row in initial["rows"])
        await idle(lab)
        return lab.experiments.detail(initial["id"])

    return asyncio.run(scenario())


@pytest.mark.parametrize("series, expected", [
    ("warm.csv", [21, 29, 41, 57]), ("cool.csv", [31, 29, 61, 57]),
])
def test_thermal_independent_grid_and_report(hub, series, expected):
    casebook.register(hub.s.home, THERMAL)
    data = run(hub, case_id="thermal", metric="prediction", params={"series": series, "offset": 1},
               axes={"gain": [1, 2], "horizon": [0, 4]}, reference="analytic", rtol=1e-10,
               objective="max")
    assert data["status"] == "done" and data["total"] == data["passed"] == 4
    results = sorted(data["rows"], key=lambda r: (r["params"]["gain"], r["params"]["horizon"]))
    assert [r["value"] for r in results] == pytest.approx(expected)
    assert [r["reference"] for r in results] == pytest.approx(expected)
    assert all(r["accepted"] and r["abs_error"] < 1e-10 for r in results)
    assert data["best"] == results[expected.index(max(expected))]["case_no"]
    path = Path(data["report"])
    assert path.is_absolute() and path.is_relative_to(hub.s.home)
    report = json.loads(path.read_text(encoding="utf-8"))
    assert report["id"] == data["id"] and len(report["rows"]) == 4
    restored = Engineering(hub).experiments
    assert restored.detail(data["id"])["rows"] == data["rows"]
    assert restored.index()["experiments"][0]["id"] == data["id"]


@pytest.mark.parametrize("objective, winner", [("min", 2), ("max", 3)])
def test_no_reference_grid_search(hub, objective, winner):
    register(hub)
    data = run(hub, axes={"x": [-2, 0, 3]}, objective=objective)
    assert data["status"] == "done" and data["best"] == winner
    assert all(row[field] is None for row in data["rows"]
               for field in ("accepted", "reference", "abs_error", "rel_error", "order"))


def test_formula_and_filtering(hub):
    register(hub)
    # x² compared with x+2. Absolute errors 2, 0 and 4, respectively.
    data = run(hub, reference={"formula": "x + 2"}, rtol=0, atol=2, objective="error")
    assert [row["abs_error"] for row in data["rows"]] == [2, 0, 4]
    assert [row["accepted"] for row in data["rows"]] == [True, True, False]
    assert data["status"] == "failed" and data["passed"] == 2 and data["best"] == 2
    # Maximizing the raw value would otherwise choose the rejected 3².
    data = run(hub, reference=3, rtol=0.5, atol=0.5, objective="max")
    assert data["rows"][0]["accepted"] is True
    assert data["best"] == 2 and data["passed"] == 2
    rejected = run(hub, reference=100, rtol=0, atol=0, objective="min")
    assert rejected["best"] is None and rejected["passed"] == 0


def test_zero_reference_and_exact_hit(hub):
    register(hub)
    data = run(hub, axes={"x": [0, 0.5, 1]}, reference=0, atol=0.25, rtol=0.1, objective="error")
    assert all(row["rel_error"] is None for row in data["rows"])
    assert [row["accepted"] for row in data["rows"]] == [True, True, False]
    assert data["best"] == 1
    exact = run(hub, reference={"formula": "x * x"}, convergence="x", direction="refine")
    assert exact["order"] is None and all(row["order"] is None for row in exact["rows"])


@pytest.mark.parametrize("direction, points, expression, first", [
    ("refine", [8, 2, 4], "1/(x*x)", 2),
    ("shrink", [0.25, 0.5, 0.125], "x*x", 0.5),
])
def test_observed_order_sorts_by_mesh(hub, direction, points, expression, first):
    register(hub, code=f"""import json
x=json.load(open("input.json"))["x"]
json.dump(dict(version="test",metrics=dict(y=1+{expression})),open("result.json","w"))
""")
    data = run(hub, axes={"x": points}, reference=1, atol=0.5, rtol=0,
               convergence="x", direction=direction)
    assert data["order"] == pytest.approx(2)
    for row in data["rows"]:
        if row["params"]["x"] == first:
            assert row["order"] is None
        else:
            assert row["order"] == pytest.approx(2)


def test_order_uses_last_two_refinements_not_last_submissions(hub):
    register(hub, code="""import json
x=json.load(open("input.json"))["x"]
error=1/x if x < 4 else 4/(x*x)
json.dump(dict(version="test",metrics=dict(y=1+error)),open("result.json","w"))
""")
    data = run(hub, axes={"x": [8, 2, 4]}, reference=1, atol=1, convergence="x")
    order = {row["params"]["x"]: row["order"] for row in data["rows"]}
    assert order[4] == pytest.approx(1) and order[8] == pytest.approx(2)
    assert data["order"] == pytest.approx(2)


def test_retry_retains_attempts_and_uses_latest(hub):
    register(hub, code="""import json
n=json.load(open("manifest.json",encoding="utf-8"))["attempt"]
if n==1: raise SystemExit(4)
json.dump(dict(version="test",metrics=dict(y=99 if n==2 else 1)),open("result.json","w"))
""")
    data = run(hub, axes={"x": [1]}, reference=1, retries=2, rtol=0, objective="max")
    assert data["status"] == "done" and data["passed"] == data["total"] == 1
    assert [r["attempt"] for r in data["rows"]] == [1, 2, 3]
    assert len({r["job_id"] for r in data["rows"]}) == 3
    assert [r["status"] for r in data["rows"]] == ["failed", "done", "done"]
    assert data["rows"][1]["accepted"] is False and data["rows"][2]["accepted"] is True
    assert data["best"] == 1


def test_cancelled_cases_do_not_retry(hub):
    register(hub)
    lab = hub.engineering
    lab.portfolio.configure("experiment", 5, 1, 1)

    async def scenario():
        initial = lab.experiments.start(**dict(BASE, retries=2))
        assert all(r["status"] == "queued" for r in initial["rows"])
        for r in initial["rows"]:
            lab.cancel(r["job_id"])
        await idle(lab)
        final = lab.experiments.detail(initial["id"])
        assert final["status"] == "failed" and final["best"] is None
        assert len(final["rows"]) == 3 and all(r["status"] == "cancelled" for r in final["rows"])
        assert final["report"] and Path(final["report"]).is_file()
    asyncio.run(scenario())


@pytest.mark.parametrize("bad", [
    {"metric": "not_declared"}, {"axes": {}}, {"axes": {"x": []}}, {"axes": {"x": [0, False]}},
    {"axes": {"unknown": [1]}}, {"axes": {"x": list(range(33))}}, {"axes": {"x": [float("inf")]}},
    {"objective": "error"}, {"objective": "bad"}, {"reference": True}, {"reference": float("nan")},
    {"reference": {"formula": "unknown + 1"}}, {"reference": {"formula": "x.__class__"}},
    {"reference": {"formula": "1 / (x - 3)"}}, {"reference": "unsupported"},
    {"rtol": -1}, {"atol": -1}, {"rtol": float("nan")}, {"retries": 3}, {"retries": True},
    {"convergence": "unknown", "reference": 1}, {"convergence": "x", "reference": 1, "axes": {"x": [1, 0]}},
    {"convergence": "x", "reference": 1, "direction": "bad"},
    {"convergence": "x", "reference": 1, "axes": {"x": [1, 1]}},
    {"reference": "analytic"}, {"convergence": "x"},
])
def test_invalid_experiment_is_atomic(hub, bad):
    register(hub)
    lab = hub.engineering

    async def scenario():
        try:
            with pytest.raises(ValueError):
                lab.experiments.start(**{**BASE, **bad})
            assert not lab.experiments.index()["experiments"]
            assert not lab.state()["jobs"]
        finally:
            await lab.close()

    asyncio.run(scenario())


def test_adjacent_values_and_wide_dynamic_range():
    from agenthub.experiments import observed, log_ratio
    a = dict(params={"n":1_000_000.0}, abs_error=1_000_000.0000000001)
    b = dict(params={"n":1_000_000.0000000001}, abs_error=1_000_000.0)
    assert observed(a,b,"n","refine") == pytest.approx(1)
    assert observed(b,a,"n","shrink") == pytest.approx(-1)
    assert 1080 < log_ratio(1e150, 5e-324) < 1100


def test_experiment_http(hub):
    register(hub)
    url = "/api/experiments"
    with TestClient(build_app(hub)) as c:
        assert c.post(url, json=BASE).status_code == 403
        assert c.post(url, headers=HEAD, json=dict(BASE, entry="bad.py")).status_code == 400
        started = c.post(url, headers=HEAD, json=BASE).json()
        assert c.get(url).json()["experiments"][0]["id"] == started["id"]
        for _ in range(150):
            data = c.get(url + "/" + started["id"]).json()
            if data["status"] != "running":
                break
            time.sleep(.04)
        assert data["status"] == "done" and data["best"] == 1
        assert c.get(url + "/missing").status_code == 400
