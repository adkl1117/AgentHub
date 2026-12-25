"""合作项目的调度策略。预览和执行使用相同决策，额度只影响后续派发。"""
from itertools import combinations
from statistics import median

DEFAULT = dict(mode="balanced", complexity="medium", max_concurrent=3, priority=5,
               token_budget=0, reuse_session=True, node_review=False)
WIDTH = {"economy": (1, 1, 2), "balanced": (1, 2, 3), "performance": (2, 4, 5)}
EFFORT = {"economy": ("low", "medium", "medium"), "balanced": ("low", "medium", "high"),
          "performance": ("medium", "high", "high")}
LEVELS = ("simple", "medium", "complex")


def normalize(raw):
    if not isinstance(raw, dict) or raw.keys() - DEFAULT.keys():
        raise ValueError("调度策略格式错误或有未知字段")
    p = {**DEFAULT, **raw}
    if not isinstance(p["mode"], str) or p["mode"] not in WIDTH or p["complexity"] not in LEVELS:
        raise ValueError("调度模式或复杂度无效")
    if type(p["max_concurrent"]) is not int or not 1 <= p["max_concurrent"] <= 5:
        raise ValueError("并发上限必须为 1 到 5 的整数")
    if type(p["priority"]) is not int or not 1 <= p["priority"] <= 9:
        raise ValueError("项目优先级必须为 1 到 9 的整数")
    if type(p["token_budget"]) is not int or not 0 <= p["token_budget"] <= 2**53-1:
        raise ValueError("预算必须为非负安全整数")
    if type(p["reuse_session"]) is not bool:
        raise ValueError("会话复用必须为布尔值")
    if type(p["node_review"]) is not bool:
        raise ValueError("节点审查必须为布尔值")
    return p


def independent_width(roles):
    """最多 8 个自定义角色及其审查者。按依赖图最大反链限制并行。"""
    ancestors = {}

    def parents(name):
        if name not in ancestors:
            deps = set(roles[name]["depends_on"])
            ancestors[name] = deps.union(*(parents(d) for d in deps))
        return ancestors[name]

    for n in range(min(len(roles), 5), 1, -1):
        for batch in combinations(roles, n):
            if all(parents(name).isdisjoint(batch) for name in batch):
                return n
    return 1


def usage(roles):
    return (sum(r.get("tokens") or 0 for r in roles.values()),
            sum(r.get("missing_tokens", 0) for r in roles.values()))


def plan(hub, policy, roles, estimate=None):
    mode, level = policy["mode"], LEVELS.index(policy["complexity"])
    reasons = ["按运行模式和任务复杂度选择并发数"]
    width = min(WIDTH[mode][level], policy["max_concurrent"], hub.s.max_concurrent)
    graph_width = independent_width(roles)
    if graph_width < width:
        width = graph_width
        reasons.append("依赖关系限制并行度")
    spec = hub.specs.get("codex", {})
    models = spec.get("mode_models") or {}
    model = models.get(mode) if isinstance(models, dict) else None
    if not model or model not in (spec.get("models") or []):
        model = spec.get("default_model", "")
    effort = EFFORT[mode][level]
    platforms = {r["platform"] for r in roles.values()}
    if "codex" not in platforms:
        model = effort = ""
    limits = hub.limits.get() or {}
    for platform in platforms:
        info = limits.get(platform) or {}
        if any(isinstance(w.get("used"), (int, float)) and w["used"] >= 90 and not w.get("stale")
               for w in (info.get("five_hour") or {}, info.get("seven_day") or {})):
            width = 1
            reasons.append("五小时或周额度使用达到 90%，降为串行")
            break
    used, missing = usage(roles)
    budget = policy["token_budget"]
    if estimate is None:
        # 只用相同平台的已知调用作为预算参考，不把缺数解释为零成本。
        samples = []
        if budget:
            for platform in platforms:
                samples.extend(row["tokens"] for row in hub.store._all(
                    "SELECT tokens FROM calls WHERE platform=? AND status='done' AND tokens>0 AND tokens_partial=0 "
                    "ORDER BY ended_at DESC LIMIT 30", (platform,)))
        estimate = max(1, int(median(samples))) if samples else 12000
    if budget and (budget - used) // estimate < width:
        width = max(1, (budget - used) // estimate)
        reasons.append("按可用预算和单次用量估计限制并发")
    return dict(policy, concurrency=width, model=model, effort=effort, reasons=reasons,
                estimate=estimate, tokens_used=used, missing_tokens=missing, budget_blocked=False)
