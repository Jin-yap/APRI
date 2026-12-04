from bisect import bisect_left, bisect_right
import json
import math
from collections import Counter, defaultdict
from datetime import date
from statistics import mean

COHORT_FIELDS = ("source_id", "axis", "benchmark", "benchmark_version", "dataset_config",
                 "leaderboard", "effort", "harness", "score_unit", "score_method",
                 "dataset_revision", "provider", "backup_model", "settings", "harness_version",
                 "task_version", "dataset_reference", "score_statistic", "leaderboard_date")
API_SCOPE = ("service_tier", "location", "deployment_provider", "deployment", "mode",
             "market", "billing_timezone", "billing_schedule")


def finite(value):
    return type(value) in (float, int) and math.isfinite(value)


def tie_ranks(rows, score_key, *, descending=True):
    """Competition rank with deterministic ordering for equal scores."""
    rows.sort(key=lambda row: ((-1 if descending else 1) * row[score_key], row["id"]))
    previous = None
    rank = 0
    for i, row in enumerate(rows, 1):
        if row[score_key] != previous:
            rank = i
        row["rank"] = rank
        previous = row[score_key]
    return rows


def validate_policy(policy):
    weights = policy["axis_weights"]
    if (policy.get("schema_version") != 1 or not weights
            or not all(finite(v) and v > 0 for v in weights.values())
            or not math.isclose(sum(weights.values()), 1, abs_tol=1e-8)):
        raise ValueError("榜单权重必须为正且合计为 1")
    for key, limit in (("min_cohort_models", 2), ("min_axes", 1), ("min_independent_publishers", 1)):
        if type(policy[key]) is not int or policy[key] < limit:
            raise ValueError(f"无效的榜单门槛：{key}")
    threshold = policy["min_weight_coverage"]
    if not finite(threshold) or not 0 < threshold <= 1:
        raise ValueError("无效的榜单覆盖门槛")
    if not all(finite(v) and 0 <= v <= 1 for v in policy["recommendation_quality_weight"].values()):
        raise ValueError("无效的推荐权重")


def benchmark_value(row):
    data = row["data"]
    score = data.get("score")
    if not finite(score):
        return None
    unit = row.get("score_unit") or data.get("score_unit")
    if unit == "fraction":
        return score * 100 if 0 <= score <= 1 else None
    if unit == "percent":
        return score if 0 <= score <= 100 else None
    if unit in {"elo", "index", "ips"}:
        return score if score >= 0 else None
    return None


def scalar_config(value):
    """Keep explicit configuration distinct, including structured settings."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True) if isinstance(value, (dict, list)) else value


def benchmark_axis(row):
    data = row["data"]
    if (row["source_id"] == "arena_text" and data.get("dataset_config") == "text_style_control"
            and data.get("leaderboard") == "coding"):
        return "coding"
    return row.get("axis") or data.get("axis")


def cohort_config(row):
    data = row["data"]
    matching = row.get("model_match") or {}
    return dict(zip(COHORT_FIELDS, (
        row["source_id"], benchmark_axis(row), data.get("benchmark"),
        data.get("benchmark_version"), data.get("dataset_config"), data.get("leaderboard"),
        row.get("tested_effort"), data.get("harness"), row.get("score_unit") or data.get("score_unit"),
        data.get("score_method"), (row.get("benchmark_ingestion") or {}).get("dataset_revision"),
        matching.get("deployment_provider") or data.get("deployment_provider"),
        scalar_config(data.get("backup_model") or data.get("fallback_model")),
        scalar_config(data.get("settings") or data.get("agent_config")),
        data.get("harness_version"), data.get("task_version"), data.get("dataset_reference"),
        data.get("score_statistic"),
        data.get("leaderboard_date") or (data.get("evaluated_on")
                                        if data.get("date_kind") == "leaderboard_publish_date" else None),
    )))


def iso(value):
    try:
        return date.fromisoformat(value).isoformat() if value else None
    except (TypeError, ValueError):
        return None


def source_info(row):
    return {key: row.get(key) for key in ("source_id", "source_url", "observed_at")} | {"record_id": row["id"]}


def _publisher(row, attributions):
    source = row["source_id"]
    attribution = attributions.get(source, {})
    return attribution.get("name") or ("Epoch AI" if source.startswith("epoch_") else source)


def _latest_unique(rows, excluded):
    """Retain recent observations and refuse conflicting equal-date observations."""
    per_model = defaultdict(list)
    for row in rows:
        per_model[row["model_id"]].append(row)
    selected = []
    for candidates in per_model.values():
        order = lambda row: (row["data"].get("evaluated_on") or "", row.get("observed_at") or "")
        most_recent = max(order(row) for row in candidates)
        latest = [row for row in candidates if order(row) == most_recent]
        if len({row["data"]["score"] for row in latest}) > 1:
            for row in candidates:
                excluded.append({"record_id": row["id"], "reason": "conflicting_scores"})
            continue
        chosen = min(latest, key=lambda row: row["id"])
        selected.append(chosen)
        excluded.extend({"record_id": row["id"], "reason": "older_or_duplicate_observation"}
                        for row in candidates if row is not chosen)
    return selected


def benchmark_cohorts(bundle, models, policy):
    """Normalize only within the same published test configuration."""
    grouped, output, omitted = defaultdict(list), [], []
    for row in bundle["benchmark_results"]:
        config = cohort_config(row)
        if row.get("model_id") not in models or row.get("match_status") != "matched":
            reason = "unmatched_identity"
        elif (row.get("benchmark_ingestion") or {}).get("status") == "inactive":
            reason = "inactive"
        elif benchmark_value(row) is None:
            reason = "invalid_score_or_unit"
        elif not config["benchmark"] or not config["axis"]:
            reason = "missing_benchmark_identity"
        else:
            grouped[tuple(config.values())].append(row)
            continue
        omitted.append({"record_id": row["id"], "reason": reason})
    for number, (config, candidates) in enumerate(sorted(grouped.items(), key=lambda pair: repr(pair[0])), 1):
        config = dict(zip(COHORT_FIELDS, config))
        rows = _latest_unique(candidates, omitted)
        population = len(rows)
        # The raw comparison remains visible even when it is too sparse for aggregation.
        comparable = population >= policy["min_cohort_models"] and config["effort"] is not None
        values = sorted(benchmark_value(row) for row in rows)
        scored = []
        for row in rows:
            score = benchmark_value(row)
            lower, upper = bisect_left(values, score), bisect_right(values, score)
            percentile = (lower + (upper - lower - 1) / 2) / (population - 1) * 100 if comparable else None
            data = row["data"]
            scored.append({"id": row["model_id"], "model_id": row["model_id"],
                           "model_name": models[row["model_id"]]["name"],
                           "score": score, "raw_score": data.get("raw_score", data["score"]),
                           "normalized_score": round(percentile, 6) if percentile is not None else None,
                           "tested_effort": config["effort"], "source_model_name": data.get("model"),
                           "model_version": (row.get("model_match") or {}).get("model_version"),
                           "evaluated_on": data.get("evaluated_on"), "votes": data.get("votes"),
                           "score_lower": data.get("score_lower"), "score_upper": data.get("score_upper"),
                           "standard_error": data.get("standard_error"),
                           "standard_error_unit": data.get("standard_error_unit"),
                           "standard_error_percentage_points": data.get("standard_error_percentage_points"),
                           "evidence": source_info(row)})
        output.append({"id": f"benchmark-{number:03}", "config": config, "population": population,
                       "used_for_aggregation": comparable, "items": tie_ranks(scored, "score"),
                       "publisher": _publisher(candidates[0], bundle.get("benchmark_attribution", {}))})
    return output, omitted


def composite_boards(cohorts, models, policy):
    # A model at two different effort levels has two individually traceable rows.
    components = defaultdict(lambda: defaultdict(list))
    for cohort in cohorts:
        config = cohort["config"]
        if not cohort["used_for_aggregation"] or config["axis"] not in policy["axis_weights"]:
            continue
        for row in cohort["items"]:
            components[row["model_id"], config["effort"]][config["axis"]].append({
                "cohort_id": cohort["id"], "score": row["normalized_score"], "publisher": cohort["publisher"],
                "benchmark": config["benchmark"], "harness": config["harness"], "evidence": row["evidence"],
                "model_version": row["model_version"], "benchmark_version": config["benchmark_version"],
            })
    scores, insufficient = [], []
    for (model_id, effort), axes in sorted(components.items()):
        # Multiple versions/harnesses of the same benchmark are not extra votes.
        counts = Counter((item["publisher"], item["benchmark"]) for rows in axes.values() for item in rows)
        contributions, publishers, omitted = [], set(), []
        for axis, rows in sorted(axes.items()):
            distinct = defaultdict(list)
            for item in rows:
                if counts[item["publisher"], item["benchmark"]] > 1:
                    omitted.append(item["cohort_id"])
                    continue
                distinct[item["publisher"]].append(item["score"])
            if not distinct:
                continue
            publishers.update(distinct)
            contributions.append({"axis": axis, "weight": policy["axis_weights"][axis],
                                  "score": mean(mean(values) for values in distinct.values()),
                                  "benchmarks": [item for item in rows if item["cohort_id"] not in omitted]})
        coverage = round(sum(row["weight"] for row in contributions), 8)
        identity = {"id": f"{model_id}@{effort}", "model_id": model_id, "tested_effort": effort,
                    "model_name": models[model_id]["name"], "weights": models[model_id]["weights"],
                    "weight_coverage": coverage, "publisher_count": len(publishers),
                    "axis_count": len(contributions), "axes": contributions,
                    "omitted_cohort_ids": sorted(set(omitted))}
        if (len(contributions) < policy["min_axes"] or coverage < policy["min_weight_coverage"]
                or len(publishers) < policy["min_independent_publishers"]):
            insufficient.append(identity)
            continue
        observed_score = sum(row["score"] * row["weight"] for row in contributions) / coverage
        scores.append({**identity, "score": round(observed_score, 6)})
    return {
        "overall": tie_ranks([dict(row) for row in scores], "score"),
        "open_weights": tie_ranks([dict(row) for row in scores if row["weights"]["status"] == "open_weights"], "score"),
        "closed_weights": tie_ranks([dict(row) for row in scores if row["weights"]["status"] == "closed_weights"], "score"),
        "by_effort": {effort: tie_ranks([dict(row) for row in scores if row["tested_effort"] == effort], "score")
                      for effort in sorted({row["tested_effort"] for row in scores})},
        "insufficient_coverage": insufficient,
    }


def price_active(row, day):
    limits = row["data"]["conditions"]
    monitor = row.get("price_monitor") or {}
    start = limits.get("effective_from") or monitor.get("active_from") or row["observed_at"][:10]
    end = limits.get("effective_through") or monitor.get("active_through")
    return bool(iso(start) and start <= day and (not end or (iso(end) and day <= end)))


def price_groups(bundle, models, policy):
    groups, refs, skipped, subscriptions = defaultdict(list), [], [], defaultdict(list)
    for key, channel in (("api_prices", "official"), ("aggregator_api_prices", "aggregator")):
        for row in bundle[key]:
            data = row["data"]
            cost = row.get("example_cost") or {}
            cond = data["conditions"]
            model_id = row.get("model_id")
            reference_id = row.get("comparison_model_id")
            if (not price_active(row, bundle["as_of"]) or cost.get("status") != "estimated"
                    or data.get("price_unit") != "per_1000000_tokens" or not finite(cost.get("amount"))
                    or cost["amount"] < 0 or cost.get("currency") != data["currency"]):
                skipped.append({"record_id": row["id"], "channel": channel,
                                "reason": cost.get("status") if cost.get("status") != "estimated" else "invalid_or_inactive"})
                continue
            raw_tier = cond.get("tier")
            tier = policy["tier_equivalents"].get(raw_tier, raw_tier)
            region = cond.get("region")
            price = {"id": row["id"], "model_id": model_id, "comparison_model_id": reference_id,
                     "model_name": models[model_id]["name"] if model_id in models else data["model_id"],
                     "provider_model": data["model_id"], "currency": data["currency"], "amount": cost["amount"],
                     "region": region, "tier": tier, "original_tier": raw_tier,
                     "conditions": cond, "meter": data["meter"], "effective_range": row.get("price_monitor"),
                     "evidence": source_info(row), "channel": channel}
            # Restricted or unresolved rows are inspectable as references but excluded from rank and recommendations.
            if (model_id not in models or not tier or cond.get("eligibility") or cond.get("region") == ""
                    or any(cond.get(k) for k in ("offer", "promotion", "deployment_scope", "billing_period"))):
                refs.append(price)
                continue
            key_group = (channel, data["currency"], region, tier,
                         *(scalar_config(cond.get(field)) for field in API_SCOPE))
            groups[key_group].append(price)
    costs = []
    for key, rows in sorted(groups.items(), key=lambda pair: repr(pair[0])):
        channel, currency, region, tier, *scope = key
        # Keep overloads visible but rank a model only if one active rate applies.
        counts = Counter(row["model_id"] for row in rows)
        conflicted = [row for row in rows if counts[row["model_id"]] > 1]
        refs.extend(dict(row, reason="multiple_applicable_rates") for row in conflicted)
        rows = [row for row in rows if counts[row["model_id"]] == 1]
        if rows:
            costs.append({"channel": channel, "currency": currency, "region": region, "tier": tier,
                          **dict(zip(API_SCOPE, scope)),
                          "items": tie_ranks(rows, "amount", descending=False)})
    for row in bundle["subscriptions"]:
        data, cost = row["data"], row.get("cost_inputs") or {}
        cond = data["conditions"]
        value = cost.get("per_1000_provider_units")
        item = {"id": row["id"], "plan": data["plan"], "provider": data["provider"],
                "currency": data["currency"], "price": data.get("price"), "billing_period": data["billing_period"],
                "quota": data.get("quota"), "conditions": cond, "evidence": source_info(row),
                "amount": value if finite(value) else None, "quota_unit": cost.get("quota_unit"),
                "calculation_status": cost.get("status")}
        if (finite(value) and value >= 0 and cost.get("quota_unit") and data["billing_period"] == "month"
                and price_active(row, bundle["as_of"])):
            key = (data["provider"], row["source_id"], data["currency"], cond.get("region"), cost["quota_unit"],
                   cond.get("offer"), cond.get("market"), cond.get("eligibility"), cond.get("seat_basis"))
            subscriptions[key].append(item)
        else:
            refs.append(item)
    subs = [{"provider": p, "source_id": s, "currency": c, "region": r, "quota_unit": u,
             "offer": offer, "market": market, "eligibility": eligibility, "seat_basis": seat_basis,
             "items": tie_ranks(rows, "amount", descending=False)}
            for (p, s, c, r, u, offer, market, eligibility, seat_basis), rows in sorted(subscriptions.items(), key=lambda pair: repr(pair[0]))]
    return {"api": costs, "subscriptions": subs, "reference_only": refs, "excluded": skipped}


def build_rankings(bundle, policy):
    if bundle.get("schema_version") != 1 or not iso(bundle.get("as_of")) or iso(bundle.get("as_of")) != bundle.get("as_of"):
        raise ValueError("需要 A 的 v1 选型数据及价格核算日")
    validate_policy(policy)
    models = {row["model_id"]: row for row in bundle["models"]}
    if len(models) != len(bundle["models"]):
        raise ValueError("A 模型目录存在重复 ID")
    cohorts, omitted = benchmark_cohorts(bundle, models, policy)
    return {"schema_version": 1, "as_of": bundle["as_of"], "scope": "sample_relative_comparison",
            "policy": policy, "boards": composite_boards(cohorts, models, policy),
            "benchmark_cohorts": cohorts, "excluded_benchmarks": omitted,
            "coverage": bundle["coverage"], "scenario": bundle["scenario"],
            "benchmark_attribution": bundle.get("benchmark_attribution", {}),
            "costs": price_groups(bundle, models, policy),
            "price_crosschecks": bundle.get("price_crosschecks", []),
            "scheduled_prices": bundle.get("scheduled_prices", [])}


def recommend(rankings, *, currency, region, tier, max_cost=None, weights_status="any", use_case="balanced"):
    if max_cost is not None and (not finite(max_cost) or max_cost < 0):
        raise ValueError("成本上限必须是非负有限数")
    if weights_status not in {"any", "closed_weights", "open_weights"}:
        raise ValueError("无效权重状态")
    if use_case not in rankings["policy"]["recommendation_quality_weight"]:
        raise ValueError("无效推荐场景")
    normalized_region = None if region == "unspecified" else region
    counts = Counter()
    prices = defaultdict(list)
    for group in rankings["costs"]["api"]:
        if ((group["channel"], group["currency"], group["region"], group["tier"])
                != ("official", currency.upper(), normalized_region, tier)
                or any(group.get(k) for k in API_SCOPE)):
            continue
        for item in group["items"]:
            prices[item["model_id"]].append(item)
    qualified = []
    for row in rankings["boards"]["overall"]:
        if weights_status != "any" and row["weights"]["status"] != weights_status:
            counts["weights_filter"] += 1
            continue
        options = prices[row["model_id"]]
        if len(options) != 1:
            counts["missing_or_ambiguous_quote"] += 1
            continue
        price = options[0]
        if max_cost is not None and price["amount"] > max_cost:
            counts["over_budget"] += 1
            continue
        qualified.append((row, price))
    amounts = [price["amount"] for _, price in qualified]
    lowest = min(amounts, default=0)
    spread = max(amounts, default=0) - lowest
    weight = rankings["policy"]["recommendation_quality_weight"][use_case]
    items = []
    for row, price in qualified:
        price_score = (1 - (price["amount"] - lowest) / spread) * 100 if spread else 100
        items.append({"id": row["id"], "model_id": row["model_id"], "model_name": row["model_name"],
                      "tested_effort": row["tested_effort"], "score": round(weight * row["score"] + (1-weight)*price_score, 6),
                      "quality_score": row["score"], "quality_coverage": row["weight_coverage"],
                      "cost_score": round(price_score, 6), "price": price, "benchmark_evidence": row["axes"],
                      "weights": row["weights"]})
    return {"schema_version": 1, "as_of": rankings["as_of"], "scenario": rankings["scenario"],
            "requested": {"currency": currency.upper(), "region": normalized_region, "tier": tier,
                          "weights_status": weights_status, "max_cost": max_cost, "use_case": use_case},
            "quality_weight": weight, "status": "ok" if items else "insufficient_comparable_data",
            "excluded": dict(counts), "items": tie_ranks(items, "score")}
