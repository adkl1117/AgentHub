import json
import math
from pathlib import Path

import pytest

from agenthub.contracts import parameters
from agenthub.references import resolve


ROOT = Path(__file__).resolve().parents[1] / "examples" / "research"


@pytest.mark.parametrize("case_id, changes, expected", [
    ("cantilever", {}, {"tip": 0.29394473838918284, "slope": 0.0004409171075837742}),
    ("cantilever", {"elements": 1, "length": 500, "force": 50},
     {"tip": 0.29394473838918284 / 16, "slope": 0.0004409171075837742 / 8}),
    ("thermal", {}, {"prediction": 40, "rate": 2}),
    ("thermal", {"series": "cool.csv", "gain": 2, "offset": -3},
     {"prediction": 47, "rate": -1}),
    ("section", {"length": 1200, "width": 40, "height": 70},
     {"area": 2800, "inertia": 1143333.3333333333, "volume": 3360000}),
    ("modal", {}, {"mass": 14.13, "frequency": 50.13099566664483}),
    ("modal", {"inertia": 1143333.3333333333, "length": 1200, "area": 2800},
     {"mass": 26.376, "frequency": 40.61539000769835}),
])
def test_analytic_examples(case_id, changes, expected):
    manifest = json.loads((ROOT / case_id / "case.json").read_text(encoding="utf-8"))
    params = parameters(manifest, changes)
    assert expected.keys() == manifest["metrics"].keys()
    for metric, value in expected.items():
        assert resolve(case_id, params, metric, "analytic") == pytest.approx(value, rel=1e-12)


def test_constants_and_none():
    assert resolve("custom", {}, "x", None) is None
    assert resolve("custom", {}, "x", 0) == 0.
    assert resolve("custom", {}, "x", -1.5) == -1.5


def test_user_baseline():
    p = {"force": 100, "length": 1000, "young": 210000, "inertia": 540000}
    baseline = {"formula": "force * length**3 / (3*young*inertia)"}
    assert resolve("custom", p, "other", baseline) == pytest.approx(resolve("cantilever", p, "tip", "analytic"))
    value = resolve("custom", {"x": 4}, "y", {"formula": " +sqrt(x) * pi + 2**-3 - (-2) "})
    assert value == pytest.approx(2*math.pi + 0.125 + 2)


@pytest.mark.parametrize("bad", [
    "x.real", "x[0]", "math.sqrt(x)", "sqrt(*x)", "x.__class__",
    "max(x)", "globals()", "__import__('os')", "lambda: 1", "x or 1", "x//2", "x%2",
    "sqrt(-1)", "sqrt()", "sqrt(x,1)", "1 / 0", "0 ** -1", "x**9", "2**-9", "x**x",
    "x**(2**2)", "2**1.5", "x**True", "True", "flag+1", "word", "missing", "1j",
    "pi()", "1e151", "1e999", "1e100*1e99/1e100", "1e100**8", "1+", "1\n+2",
    "", " "*257, "1+"*30+"1", 42, None,
])
def test_formula_rejected(bad):
    with pytest.raises(ValueError):
        resolve("custom", {"x": 2, "flag": True, "word": "x"}, "y", {"formula": bad})


@pytest.mark.parametrize("bad", [
    True, False, "3", "unknown", math.inf, -math.inf, math.nan, 10**400,
    {"formula": "1", "extra": 0}, {}, [], "analytic",
])
def test_invalid_baseline(bad):
    with pytest.raises(ValueError):
        resolve("custom", {}, "x", bad)


@pytest.mark.parametrize("case_id, param, metric", [
    ("thermal", {"series": "another.csv"}, "rate"),
    ("thermal", {"series": "warm.csv", "gain": True}, "rate"),
    ("cantilever", {}, "slope"),
    ("cantilever", {"length": 1, "force": 1, "young": 0, "inertia": 1}, "tip"),
    ("section", {"width": 1, "height": math.inf}, "area"),
    ("section", {"width": 1, "height": 2}, "tip"),
])
def test_missing_or_invalid_analytic_input(case_id, param, metric):
    with pytest.raises(ValueError):
        resolve(case_id, param, metric, "analytic")
