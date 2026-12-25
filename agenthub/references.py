"""Numerical baselines for a metric, independent of the submitted program.

The analytic baselines apply only to the four original research examples. They
use final, validated parameters in the units of those manifests. A workflow with
an overriding geometry file needs to supply its actual length and area here.
The thermal reference describes the two synthetic series shipped with the
example. Custom data and models require their own baseline.
"""
from __future__ import annotations

import ast
import math
import operator
import re

from .contracts import finite


_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
        ast.Div: operator.truediv}


def _number(value):
    if not finite(value):
        raise ValueError("参考解与中间量须为绝对值不超过 1e150 的有限实数")
    return float(value)


def _power(node):
    sign = 1
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        sign = -1 if isinstance(node.op, ast.USub) else 1
        node = node.operand
    if not isinstance(node, ast.Constant) or type(node.value) is not int or abs(node.value) > 8:
        raise ValueError("指数须为 −8 到 8 的整数字面量")
    return sign * node.value


def _formula(expression, params):
    if (not isinstance(expression, str) or not 1 <= len(expression) <= 256
            or not re.fullmatch(r"[a-zA-Z0-9_ .()+*/-]+", expression)):
        raise ValueError("公式只接受 1 至 256 个字符的算术表达式")
    try:
        tree = ast.parse(expression.strip(), mode="eval")
    except (SyntaxError, RecursionError, ValueError) as exc:
        raise ValueError("参考公式语法错误") from exc
    if sum(1 for _ in ast.walk(tree)) > 64:
        raise ValueError("参考公式不能超过 64 个语法节点")

    def visit(node):
        if isinstance(node, ast.Constant):
            return _number(node.value)
        if isinstance(node, ast.Name):
            if node.id == "pi":
                return math.pi
            if node.id == "sqrt" or node.id not in params:
                raise ValueError(f"参考公式中的参数名无效 {node.id}")
            return _number(params[node.id])
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
            value = visit(node.operand)
            return -value if isinstance(node.op, ast.USub) else value
        if isinstance(node, ast.BinOp):
            if isinstance(node.op, ast.Pow):
                return _number(visit(node.left) ** _power(node.right))
            op = _OPS.get(type(node.op))
            if op is not None:
                return _number(op(visit(node.left), visit(node.right)))
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id == "sqrt" and not node.keywords and len(node.args) == 1):
            arg = visit(node.args[0])
            if arg < 0:
                raise ValueError("平方根的被开方数必须非负")
            return math.sqrt(arg)
        raise ValueError("参考公式只支持数字参数、四则运算、小整数幂、sqrt 和 pi")

    return visit(tree.body)


def _analytic(case_id, p, metric):
    def param(name):
        if name not in p:
            raise ValueError(f"解析复算缺少参数 {name}")
        return _number(p[name])

    if case_id == "cantilever" and metric in ("tip", "slope"):
        # Small-deflection Euler-Bernoulli beam under an end load.
        compliance = param("force") / (param("young") * param("inertia"))
        length = param("length")
        return compliance * length**3 / 3 if metric == "tip" else compliance * length**2 / 2
    if case_id == "section" and metric in ("area", "inertia", "volume"):
        area = param("width") * param("height")
        if metric == "volume":
            return area * param("length")
        if metric == "inertia":
            return area * param("height")**2 / 12
        return area
    if case_id == "modal" and metric in ("mass", "frequency"):
        length_m = param("length") * 1e-3
        mass_per_length = param("density") * param("area") * 1e-6
        if metric == "mass":
            return mass_per_length * length_m
        # Use the known first eigenvalue, independently of MATLAB's root finding.
        beta = 1.875104068711961
        rigidity = param("young") * param("inertia") * 1e-6
        return beta**2 * math.sqrt(rigidity / mass_per_length) / (2 * math.pi * length_m**2)
    if case_id == "thermal" and metric in ("prediction", "rate"):
        # Generating lines for the two fixtures, independent of the regression.
        series = p.get("series")
        if series not in ("warm.csv", "cool.csv"):
            raise ValueError("温度解析基准仅适用于原始 warm.csv 和 cool.csv")
        intercept, slope = (20., 2.) if series == "warm.csv" else (30., -0.5)
        if metric == "rate":
            return slope * param("gain")
        return (intercept + slope * param("horizon")) * param("gain") + param("offset")
    raise ValueError("该工程或指标没有内置解析基准，请指定常数或参考公式")


def resolve(case_id, params, metric, reference) -> float | None:
    """Return no reference, a numeric target, an example baseline or a bounded formula."""
    if reference is None:
        return None
    if type(reference) in (int, float):
        return _number(reference)
    if not isinstance(params, dict):
        raise ValueError("复算参数须为对象")
    try:
        if reference == "analytic":
            return _number(_analytic(case_id, params, metric))
        if isinstance(reference, dict) and reference.keys() == {"formula"}:
            return _formula(reference["formula"], params)
    except ArithmeticError as exc:
        raise ValueError("参考计算溢出或除数为零") from exc
    raise ValueError("参考解应为空、常数、analytic 或仅含 formula 的对象")
