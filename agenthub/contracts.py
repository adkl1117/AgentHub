"""Data boundary between registered engineering programs and the scheduler."""
from __future__ import annotations

import hashlib
import json
import math
import re
import stat
from pathlib import Path


MAX_INTEGER = 2**53 - 1


def finite(x):
    if type(x) is int:
        return abs(x) <= MAX_INTEGER
    return type(x) is float and abs(x) <= 1e150 and math.isfinite(x)


def fields(items, maximum=64):
    if (not isinstance(items, dict) or len(items) > maximum or
            any(not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]{0,63}", k) or
                k in ("constructor", "prototype") for k in items)):
        raise ValueError("字段名或数量无效")
    return items


def check_value(key, spec, x):
    kind = spec.get("type")
    if kind in ("number", "integer"):
        if (not finite(x) or (kind == "integer" and type(x) is not int)
                or not spec.get("min", -1e150) <= x <= spec.get("max", 1e150)):
            raise ValueError(f"{key} 数值类型或范围不符")
    elif kind == "boolean":
        if type(x) is not bool:
            raise ValueError(f"{key} 必须为布尔值")
    elif kind == "choice":
        if not isinstance(x, str) or x not in spec["choices"]:
            raise ValueError(f"{key} 不属于允许选项")
    else:
        raise ValueError(f"{key} 参数类型无效")


def parameters(case, supplied):
    specs = fields(case["parameters"])
    files = fields(case.get("files", {}))
    if (not isinstance(supplied, dict) or set(supplied) - specs.keys() - files.keys()
            or files.keys() & specs.keys() or not fields(case["metrics"])):
        raise ValueError("参数、文件或指标声明不匹配")
    result = {}
    for key, spec in [*specs.items(), *case["metrics"].items()]:
        if not isinstance(spec, dict) or any(not isinstance(spec.get(k, ""), str) for k in ("label", "unit")):
            raise ValueError(f"{key} 缺少有效定义")
    for key, spec in specs.items():
        if spec.get("type") == "choice":
            options = spec.get("choices")
            if not isinstance(options, list) or not options or not all(isinstance(s, str) and s for s in options):
                raise ValueError(f"{key} 需要非空字符串选项")
        if not all(finite(spec.get(k, 0)) for k in ("min", "max")):
            raise ValueError(f"{key} 限值无效")
        if spec.get("type") == "integer" and any(type(spec.get(k, 0)) is not int for k in ("min", "max")):
            raise ValueError(f"{key} 的上下限必须为安全整数")
        check_value(key, spec, spec.get("default"))
        result[key] = supplied.get(key, spec["default"])
        check_value(key, spec, result[key])
    for key, choices in files.items():
        choice = supplied.get(key, choices[0])
        if not isinstance(choice, str) or choice not in choices:
            raise ValueError(f"{key} 文件不在登记清单中")
        result[key] = choice
    return result


def data_file(folder, name, limit):
    path = folder / name
    if not path.is_relative_to(folder) or ".." in Path(name).parts or "\\" in name or ":" in name:
        raise ValueError("非法文件路径")
    current = folder
    for part in Path(name).parts:
        current /= part
        info = current.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("不接受链接文件")
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > limit:
        raise ValueError("输出需为大小受限的普通文件")
    return path


def artifact(folder, name):
    path = data_file(folder, name, 64 * 1024**2)
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024**2):
            digest.update(chunk)
    return dict(name=name, size=path.stat().st_size, sha256=digest.hexdigest())


def result(folder, job):
    path = data_file(folder, "result.json", 1024**2)
    raw = json.loads(path.read_bytes())
    if not isinstance(raw, dict):
        raise ValueError("无效的求解结果")
    version = raw.get("version")
    if not isinstance(version, str) or not version.strip() or len(version) > 1024 or not version.isprintable():
        raise ValueError("缺少有效的环境版本")
    if not job.get("case_id"):
        if not finite(raw.get("value")):
            raise ValueError("位移不是有效数值")
        return dict(status="done", version=version, value=raw["value"])
    metrics = fields(raw.get("metrics"))
    if metrics.keys() != job["metric_specs"].keys() or not all(map(finite, metrics.values())):
        raise ValueError("输出必须包含完整的有限数值指标")
    tables = {}
    for key in ("curves", "matrices"):
        tables[key] = fields(raw.get(key, {}), 16)
        for rows in tables[key].values():
            if not isinstance(rows, list) or not rows or len(rows) > 10000:
                raise ValueError("数据行数无效")
            width = 2 if key == "curves" else len(rows[0]) if isinstance(rows[0], list) else 0
            if not 1 <= width <= 256 or any(not isinstance(row, list) or len(row) != width
                                          or not all(map(finite, row)) for row in rows):
                raise ValueError("曲线须为数值点对，矩阵须为矩形数值表")
    artifacts = [artifact(folder, name) for name in job["outputs"]]
    return dict(status="done", version=version, metrics=metrics, artifacts=artifacts, **tables)
