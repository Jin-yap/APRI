"""Read-only evidence and pricing tools used by the selection assistant."""

from collections import Counter, defaultdict
from decimal import Decimal

from apri_ingest.selection import api_token_cost

from .rankings import API_SCOPE, benchmark_axis, composite_boards, source_info, tie_ranks

AXES = {"preference": "对话偏好", "agent_terminal": "终端 Agent",
        "math_reasoning": "数学推理", "factual_qa": "事实问答", "coding": "编程偏好"}
SCENARIOS = {"general": None, "chat": "preference", "agent": "agent_terminal",
             "math": "math_reasoning", "factual": "factual_qa", "coding": "coding"}


def request_usage(requirements):
    if "monthly_input_tokens" in requirements or "monthly_output_tokens" in requirements:
        mode, multiplier = "monthly", 1
        in_key, out_key, cache_key = "monthly_input_tokens", "monthly_output_tokens", "monthly_cached_input_tokens"
    else:
        mode, multiplier = "per_request", requirements.get("requests_per_month")
        in_key, out_key, cache_key = "input_tokens_per_request", "output_tokens_per_request", "cached_input_tokens_per_request"
    required = [in_key, out_key] + (["requests_per_month"] if mode == "per_request" else [])
    missing = [key for key in required if key not in requirements]
    if missing:
        return None, missing
    total_input, output = requirements[in_key], requirements[out_key]
    cached = requirements.get(cache_key, 0)
    if cached > total_input:
        return None, [cache_key]
    tokens = {"uncached_input": total_input - cached, "cached_input": cached, "output": output}
    if mode == "per_request":
        shape = tokens
    elif {"input_tokens_per_request", "output_tokens_per_request"} <= requirements.keys():
        shape = {"uncached_input": requirements["input_tokens_per_request"],
                 "output": requirements["output_tokens_per_request"]}
    else:
        shape = None
    return {"mode": mode, "requests_per_month": requirements.get("requests_per_month") if mode == "per_request" else None,
            "tokens_per_month": {key: value * multiplier for key, value in tokens.items()},
            "representative_request": shape}, []


def monthly_quotes(bundle, policy, requirements, usage, model_ids):
    """Strictly match billing scope, then apply the original per-million-token rates."""
    currency = requirements["currency"]
    region = None if requirements["region"] == "unspecified" else requirements["region"]
    tier = requirements.get("tier", "standard")
    day = bundle["as_of"]
    quotes, warnings = defaultdict(list), Counter()
    for record in bundle["api_prices"]:
        data = record["data"]
        conditions = data["conditions"]
        model_id = record.get("model_id")
        raw_tier = conditions.get("tier")
        price_tier = policy["tier_equivalents"].get(raw_tier, raw_tier)
        if model_id not in model_ids or (data["currency"], conditions.get("region"), price_tier) != (currency, region, tier):
            continue
        if any(conditions.get(key) for key in (*API_SCOPE, "eligibility", "offer", "promotion",
                                               "deployment_scope", "billing_period")):
            warnings["conditional_quote"] += 1
            continue
        calculated = api_token_cost(record, day, usage["tokens_per_month"],
                                    request_tokens=usage["representative_request"])
        if calculated["status"] != "estimated":
            warnings[calculated["status"]] += 1
            continue
        quotes[model_id].append({"amount": calculated["amount"], "currency": currency, "region": region,
                                 "tier": tier, "original_tier": raw_tier, "provider_model": data["model_id"],
                                 "meter_per_million": data["meter"], "conditions": conditions,
                                 "effective_range": record.get("price_monitor"), "evidence": source_info(record)})
    for model_id, rows in list(quotes.items()):
        if len(rows) > 1:
            warnings["multiple_applicable_rates"] += 1
            del quotes[model_id]
    return {model: rows[0] for model, rows in quotes.items()}, dict(warnings)


def scenario_evidence(rankings, policy, models, scenario):
    axis = SCENARIOS[scenario]
    base_cohorts = rankings["benchmark_cohorts"]
    if axis is None:
        return rankings["boards"]["overall"], base_cohorts
    cohorts = [group for group in base_cohorts if group["config"]["axis"] == axis]
    specialist_policy = {**policy, "axis_weights": {axis: 1}, "min_axes": 1,
                         "min_weight_coverage": 1, "min_independent_publishers": 1}
    return composite_boards(cohorts, models, specialist_policy)["overall"], cohorts


def expand_benchmarks(row, index):
    evidence = []
    for axis in row["axes"]:
        details = []
        for item in axis["benchmarks"]:
            cohort, raw = index[item["cohort_id"], row["model_id"]]
            details.append({**item, "publisher": cohort["publisher"], "population": cohort["population"],
                            "raw_score": raw["raw_score"], "score_unit": cohort["config"]["score_unit"],
                            "score_lower": raw["score_lower"], "score_upper": raw["score_upper"], "votes": raw["votes"],
                            "evaluated_on": raw["evaluated_on"]})
        evidence.append({**axis, "benchmarks": details})
    return evidence


def screen_candidates(bundle, rankings, policy, requirements, usage, *, requested=(), cost_only=False):
    models = {row["model_id"]: row for row in bundle["models"]}
    scenario = requirements.get("scenario") or "general"
    rows, cohorts = ([], []) if cost_only else scenario_evidence(rankings, policy, models, scenario)
    if cost_only:
        rows = [{"model_id": key, "id": key, "model_name": models[key]["name"], "tested_effort": None,
                 "score": None, "weights": models[key]["weights"], "axes": [], "weight_coverage": None}
                for key in models]
    index = {(cohort["id"], record["model_id"]): (cohort, record)
             for cohort in cohorts if cohort["used_for_aggregation"] for record in cohort["items"]}
    excluded, eligible = {}, []
    remaining = Counter()
    picked = set(requested)
    weights_status = requirements.get("weights_status", "any")
    priced = {row["model_id"] for row in rows if (not picked or row["model_id"] in picked)
              and (weights_status == "any" or weights_status == row["weights"]["status"])}
    quote_map, quote_warnings = monthly_quotes(bundle, policy, requirements, usage, priced)
    budget = requirements.get("budget")
    minimum_context = requirements.get("minimum_context_tokens", 0)
    for row in rows:
        model_id = row["model_id"]
        if picked and model_id not in picked:
            continue
        quote = quote_map.get(model_id)
        if weights_status != "any" and row["weights"]["status"] != weights_status:
            reason = "weights_filter"
        elif quote is None:
            reason = "missing_comparable_quote"
        elif minimum_context and (quote["conditions"].get("context_window_tokens") or 0) < minimum_context:
            reason = "missing_verified_context"
        elif budget is not None and Decimal(str(quote["amount"])) > Decimal(str(budget)):
            reason = "over_budget"
        else:
            eligible.append((row, quote))
            continue
        remaining[reason] += 1
        if model_id in picked:
            excluded[model_id] = reason
    for key in sorted(picked - {row["model_id"] for row in rows}):
        excluded[key] = "missing_scenario_evidence"
    amounts = [quote["amount"] for _, quote in eligible]
    lowest = min(amounts, default=0)
    spread = max(amounts, default=0) - lowest
    quality = policy["recommendation_quality_weight"][requirements.get("preference", "balanced")]
    items = []
    for row, quote in eligible:
        cost_score = (1 - (quote["amount"] - lowest) / spread) * 100 if spread else 100
        items.append({"id": row["id"], "model_id": row["model_id"], "model_name": row["model_name"],
                      "tested_effort": row["tested_effort"], "weights": row["weights"],
                      "quality_score": row["score"], "quality_coverage": row["weight_coverage"],
                      "cost_score": round(cost_score, 6), "monthly_cost": quote,
                      "score": quote["amount"] if cost_only else round(quality * row["score"] + (1 - quality) * cost_score, 6),
                      "benchmark_evidence": expand_benchmarks(row, index)})
    # Different effort configurations can be compared by evidence, but offer one default row per model.
    ordered = tie_ranks(items, "score", descending=not cost_only)
    unique = {}
    for row in ordered:
        unique.setdefault(row["model_id"], row)
    results = tie_ranks(list(unique.values()), "score", descending=not cost_only)[:5]
    return results, {**dict(remaining), **{f"quote_{k}": v for k, v in quote_warnings.items()}}, excluded


def evaluation_diagnostics(bundle, rankings, policy):
    """Describe coverage and rerank the same eligible models under alternative weights."""
    base = rankings["boards"]["overall"]
    models = {row["model_id"]: row for row in bundle["models"]}
    weights = policy["axis_weights"]
    cases = {"configured": weights, "equal": dict.fromkeys(weights, 1 / len(weights))}
    for axis in weights:
        for factor, label in ((0.8, "down20"), (1.2, "up20")):
            modified = {key: value * factor if key == axis else value for key, value in weights.items()}
            total = sum(modified.values())
            cases[f"{axis}_{label}"] = {key: value / total for key, value in modified.items()}
    runs, ranks = [], defaultdict(list)
    for label, alternative in cases.items():
        rows = []
        for entry in base:
            score = sum(alternative[axis["axis"]] * axis["score"] for axis in entry["axes"])
            weight = sum(alternative[axis["axis"]] for axis in entry["axes"])
            rows.append({"id": entry["id"], "score": round(score / weight, 6)})
        ordered = tie_ranks(rows, "score")
        for row in ordered:
            ranks[row["id"]].append(row["rank"])
        runs.append({"case": label, "weights": alternative,
                     "leaders": [row["id"] for row in ordered if row["rank"] == 1]})
    groups = rankings["benchmark_cohorts"]
    coverage = {}
    for axis in AXES:
        source_rows = [row for row in bundle["benchmark_results"] if benchmark_axis(row) == axis]
        matched = {row["model_id"] for row in source_rows if row.get("match_status") == "matched"}
        comparable = [group for group in groups if group["config"]["axis"] == axis and group["used_for_aggregation"]]
        observed = {row["model_id"] for group in comparable for row in group["items"]}
        coverage[axis] = {"source_rows": len(source_rows), "matched_models": len(matched),
                          "comparable_cohorts": len(comparable), "comparable_models": len(observed),
                          "independent_publishers": len({group["publisher"] for group in comparable})}
    return {"schema_version": 1, "as_of": bundle["as_of"], "catalog_models": len(models),
            "overall_ranked_configurations": len(base), "coverage_by_axis": coverage, "weight_scenarios": runs,
            "rank_ranges": [{"id": key, "configured_rank": values[0], "best": min(values), "worst": max(values)}
                            for key, values in ranks.items()],
            "methodology": "Fixed eligible configurations and cohort observations. Relative sensitivity only."}
