"""One turn of the model selection assistant, with stateless client-carried memory."""

import re

from .assistant_intent import interpret, read_state
from .assistant_tools import AXES, SCENARIOS, request_usage, screen_candidates

QUESTIONS = {
    "scenario": "主要用来编程、做数学题、运行 Agent、对话、事实问答，还是做通用选型？",
    "currency": "按哪种币种核算？如果有预算，可以说“每月最多 50 美元”。",
    "budget": "新的月预算是多少？也可以明确说“预算不限”。",
    "region": "按哪个计费地区？可指定中国大陆、美国等地区，也可以明确说“按未注明地区”。",
    "requests_per_month": "大约每月调用多少次？也可直接提供月度输入和输出 Token 总量。",
    "input_tokens_per_request": "单次请求平均输入多少 Token（含缓存命中）？",
    "output_tokens_per_request": "单次请求平均计费输出多少 Token（含可计费推理）？",
    "monthly_input_tokens": "每月输入总量是多少 Token（含缓存命中）？",
    "monthly_output_tokens": "每月计费输出总量是多少 Token（含可计费推理）？",
    "monthly_cached_input_tokens": "每月缓存命中的输入 Token 是多少？需小于等于输入总量。",
    "cached_input_tokens_per_request": "单次缓存命中的输入 Token 是多少？需小于等于输入总量。",
    "model_names": "想比较哪些模型？请给出至少两个型号，或回复“比较前两名”。",
}
SCENARIO_LABELS = {key: AXES[axis] if axis else "通用" for key, axis in SCENARIOS.items()}
SCENARIO_LABELS.update(coding="编程", chat="对话")
LIMITS = [
    {"code": "billing_scope", "text": "只使用核算日有效的官方 API 直连报价，按选定币种、地区和计费档匹配。"},
    {"code": "cost_scope", "text": "月费按所填 Token 用量测算，未计缓存写入、工具调用、存储、税费和包月额度。"},
    {"code": "benchmark_scope", "text": "评测档位与 API 计费档分别记录。评测使用数据库有效快照，相对得分受样本范围影响。"},
]


def apply_updates(requirements, updates):
    previous = dict(requirements)
    per_request = "requests_per_month" in updates
    totals = {"monthly_input_tokens", "monthly_output_tokens"} & updates.keys()
    if per_request and not totals:
        previous = {key: value for key, value in previous.items() if not key.startswith("monthly_")}
    if totals:
        previous.pop("requests_per_month", None)
        if not any(key.endswith("_per_request") for key in updates):
            previous = {key: value for key, value in previous.items() if not key.endswith("_per_request")}
    for key, value in updates.items():
        if value is None:
            previous.pop(key, None)
        elif key != "requests_per_month" or not totals:
            previous[key] = value
    return previous


def named_targets(message, models):
    text = message.casefold().replace("–", "-")
    aliases = {}
    for model in models:
        names = {model["name"].casefold(), model["model_id"].casefold()}
        suffix = model["name"].casefold().split()[-1]
        if len(suffix) >= 4 and suffix.isalpha():
            names.add(suffix)
        for name in names:
            aliases.setdefault(name, set()).add(model["model_id"])
    found = []
    for alias, ids in aliases.items():
        if len(ids) != 1:
            continue
        pattern = rf"(?<![a-z0-9.]){re.escape(alias)}(?![a-z0-9.])"
        for match in re.finditer(pattern, text):
            found.append((match.start(), -len(alias), next(iter(ids))))
    return list(dict.fromkeys(key for _, _, key in sorted(found)))[:5]


def target_models(action, message, named, previous):
    if action == "compare":
        if named:
            return named
        if re.search(r"前三|前\s*3|前三名", message):
            return previous[:3]
        return previous[:2]
    if action == "explain":
        return named or previous[:1]
    if action == "cost":
        return named or previous[:1]
    return named


def reply(status, answer, state, day, interpretation, tools, *, questions=(), items=(), warnings=(),
          usage=None, excluded=None, unavailable=None):
    return {"schema_version": 1, "status": status, "answer": answer, "as_of": day, "state": state,
            "interpretation": interpretation, "questions": [{"field": key, "text": QUESTIONS[key]} for key in questions],
            "items": list(items), "usage": usage, "warnings": list(warnings), "excluded": excluded or {},
            "unavailable": unavailable or {}, "tools": tools}


def assistant_turn(message, raw_state, day, load_data, *, planner=None):
    if not isinstance(message, str) or not message.strip() or len(message) > 1200:
        raise ValueError("message 应为 1 到 1200 个字符")
    state = read_state(raw_state)
    if message.strip().strip("。！!").lower() in {"重新开始", "重置", "清空条件", "reset"}:
        questions = ["scenario", "currency", "region", "requests_per_month"]
        state = {**read_state(None), "awaiting": questions}
        return reply("clarification_needed", "已清空本轮条件。可以说一下新的用途和用量。", state, day,
                     "rules", [], questions=questions)
    action, updates, method = interpret(message, state, planner)
    if action == "unsupported" and "model_names" in state["awaiting"]:
        action = "continue"
    if action in {"unsupported", "continue"} and not updates and not state["last_model_ids"] and not state["awaiting"]:
        return reply("clarification_needed", "我可以按用途、预算和用量筛选模型，也能比较几个已有型号。",
                     state, day, method, [], questions=["scenario", "currency", "region", "requests_per_month"])
    if action == "unsupported":
        return reply("unsupported", "这个入口用于模型选型、成本估算和比较。你可以继续补充原来的选型条件。",
                     state, day, method, [])
    action = state["action"] if action == "continue" else action
    non_monthly_budget = bool(re.search(r"(?:每天|每日|单次|每次|每周)\s*(?:预算|成本上限)|"
                                       r"(?:预算|成本上限)\s*(?:为|在|是)?\s*(?:每天|每日|单次|每次|每周)", message))
    requirements = apply_updates(state["requirements"], updates)
    previous_currency = state["requirements"].get("currency")
    changed_currency = bool(previous_currency and requirements.get("currency") != previous_currency)
    budget_question = non_monthly_budget or ("budget" not in updates and (
        "budget" in state["awaiting"] or (changed_currency and "budget" in requirements)))
    if budget_question:
        requirements.pop("budget", None)
    if action != state["action"]:
        state["target_model_ids"] = []
    state.update(requirements=requirements, action=action)
    data = None
    named = []
    if action in {"compare", "cost", "explain"}:
        data = load_data(day)
        named = named_targets(message, data[0]["models"])
        pending = state["target_model_ids"]
        if named:
            if action == "compare" and len(named) == 1 and "model_names" in state["awaiting"]:
                named = list(dict.fromkeys([*pending, *named]))[:5]
            state["target_model_ids"] = named
    missing = []
    if action != "cost" and "scenario" not in requirements:
        missing.append("scenario")
    missing.extend(key for key in ("currency", "region") if key not in requirements)
    if budget_question:
        missing.append("budget")
    usage, needed = request_usage(requirements)
    missing.extend(needed)
    if missing:
        state["awaiting"] = missing
        return reply("clarification_needed", "还需要这些信息来按同一计费口径比较。", state, day, method, [],
                     questions=missing)

    bundle, rankings, policy = data or load_data(day)
    state["awaiting"] = []
    previous = state["last_model_ids"]
    if data is None:
        named = named_targets(message, bundle["models"])
    targets = target_models(action, message, named or state["target_model_ids"], previous)
    if action == "compare" and len(targets) < 2:
        state["target_model_ids"] = targets
        state["awaiting"] = ["model_names"]
        return reply("clarification_needed", "我需要至少两个可识别的型号。", state, day, method,
                     ["model_catalog"], questions=["model_names"])
    items, excluded, unavailable = screen_candidates(
        bundle, rankings, policy, requirements, usage, requested=targets, cost_only=action == "cost")
    tools = ["model_catalog", "monthly_api_cost"] if action == "cost" else [
        "model_catalog", "scenario_benchmark", "monthly_api_cost", "rank_and_filter"]
    warnings = LIMITS[:2] if action == "cost" else list(LIMITS)
    if requirements.get("scenario") == "coding" and action != "cost":
        warnings.append({"code": "coding_evidence",
                         "text": "编程专项依据公开编程偏好评测，覆盖取决于入库样本。优先用自己的任务复测。"})
    if excluded.get("missing_verified_context"):
        warnings.append({"code": "missing_verified_context",
                         "text": "部分报价缺少达到所要求长度的已核验上下文窗口，已从候选中排除。"})

    if not items:
        ask = []
        if "quote_request_shape_required" in excluded:
            ask = ["input_tokens_per_request", "output_tokens_per_request"]
            text = "有报价需要按单次请求长度判断适用费率。"
        elif excluded.get("over_budget"):
            text = "当前可核价的候选都超过了这次的月预算。"
        else:
            text = "当前数据里找不到同时符合这些条件的候选。可以核对地区、计费档或必需的专项评测。"
        state["awaiting"] = ask
        return reply("clarification_needed" if ask else "insufficient_data", text, state, day, method, tools,
                     questions=ask, warnings=warnings, usage=usage, excluded=excluded, unavailable=unavailable)
    if "quote_request_shape_required" in excluded:
        warnings.append({"code": "request_shape_required",
                         "text": "部分报价需要单次请求的输入和输出长度，目前只展示可按月度总量核算的候选。"})
    result_model_ids = [row["model_id"] for row in items]
    if action == "recommend" or not previous:
        state["last_model_ids"] = result_model_ids
    if action in {"compare", "cost", "explain"}:
        state["target_model_ids"] = targets
    lead = items[0]
    first_cost = lead["monthly_cost"]
    price = f'{first_cost["amount"]:.6f}'.rstrip("0").rstrip(".")
    name = lead["model_name"]
    scenario = SCENARIO_LABELS[requirements.get("scenario", "general")]
    status = "ok"
    if action == "compare" and len(result_model_ids) < 2:
        status = "partial"
        answer = f"只有 {name} 有足够的可比评测和报价。返回结果列出了其他型号缺少的条件。"
    elif action == "compare":
        answer = f"在指定条件下可比较 {len(items)} 个型号。按{scenario}得分与成本排序，{name} 排在首位。"
    elif action == "cost":
        answer = f"按这次的用量，{name} 的 API 月费估算是 {price} {first_cost['currency']}。"
    elif action == "explain":
        best = lead["benchmark_evidence"]
        names = "、".join(AXES.get(row["axis"], row["axis"]) for row in best)
        answer = f"{name} 有{names}评测记录，月费估算为 {price} {first_cost['currency']}。下方可核对原始分数和报价。"
    else:
        answer = f"按{scenario}需求，当前优先考虑 {name}，API 月费估算为 {price} {first_cost['currency']}。"
    return reply(status, answer, state, day, method, tools, items=items, warnings=warnings, usage=usage,
                 excluded=excluded, unavailable=unavailable)
