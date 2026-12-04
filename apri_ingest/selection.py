from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal

from .model_identity import ModelMatcher, catalog_model, observations_for
from .pricing_store import PRICE_KINDS, amount_changes, prices_as_of
from .store import is_public_https


SCENARIO = {"uncached_input": 100_000, "cached_input": 0, "output": 20_000}
WEIGHT_STATES = {"open_weights", "closed_weights", "unverified"}


def model_indexes(catalog):
    if catalog.get("schema_version") != 1:
        raise ValueError("模型目录仅支持 schema_version=1")
    models, benchmarks, api, releases = {}, {}, {}, {}
    for model in catalog["models"]:
        model_id = model["model_id"]
        if model_id in models:
            raise ValueError(f"重复的标准模型 ID：{model_id}")
        weights = model["weights"]
        if (weights["status"] not in WEIGHT_STATES or not is_public_https(weights["source_url"])
                or (weights["status"] == "open_weights" and not weights["license"])):
            raise ValueError(f"权重状态缺少有效来源：{model_id}")
        models[model_id] = model
        benchmark_keys = [("arena_text", name, effort) for name, effort in model.get("arena", [])]
        benchmark_keys.extend((row["source_id"], row["name"], row.get("effort"))
                              for row in model.get("benchmark_aliases", []))
        for index, keys in (
            (benchmarks, benchmark_keys),
            (api, [(row["source_id"], row["name"], row.get("version")) for row in model.get("api", [])]),
        ):
            for key in keys:
                if key in index:
                    raise ValueError(f"模型映射重复：{key}")
                index[key] = model_id
        for release_id in model.get("release_event_ids", []):
            releases.setdefault(release_id, []).append(model_id)
    return models, benchmarks, api, releases


def decimal_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = Decimal(str(value))
    return number if number.is_finite() and number >= 0 else None


def benchmark_review(records, catalog, source=None):
    matcher = ModelMatcher(catalog, model_indexes(catalog))
    items = []
    for row in records:
        if row["kind"] != "benchmark_result" or (source and row["source_id"] != source):
            continue
        for candidate in observations_for(row, {}):
            match = matcher.resolve(candidate)
            if match["status"] == "needs_review":
                reason = "ambiguous_source_identity" if match["reason"] == "ambiguous_source_identity" else "unmatched_model_alias"
                items.append({**row, "review_status": "needs_review", "reason": reason, "model_match": match})
    return items


def api_scenario(record, day):
    return api_token_cost(record, day, SCENARIO, request_tokens=SCENARIO)


def api_token_cost(record, day, totals, *, request_tokens=None):
    """Apply a unit rate to total billable tokens and test bands against one request."""
    data = record["data"]
    conditions = data["conditions"]
    start = conditions.get("effective_from")
    end = conditions.get("effective_through")
    if start and end and start > end:
        raise ValueError(f"价格生效日期区间不成立：{record['id']}")
    if start and day < start:
        return {"status": "scheduled", "amount": None}
    if end and day > end:
        return {"status": "ended", "amount": None}
    if day < record["observed_at"][:10] and not start:
        return {"status": "not_observed", "amount": None}
    if data["price_unit"] != "per_1000000_tokens":
        return {"status": "unsupported_unit", "amount": None}
    if request_tokens is None and any(conditions.get(key) is not None for key in (
            "context_window_tokens", "input_min_tokens", "input_max_tokens", "context_min_tokens", "context_max_tokens")):
        return {"status": "request_shape_required", "amount": None}
    shape = request_tokens or {}
    context = shape.get("uncached_input", 0) + shape.get("cached_input", 0)
    window = conditions.get("context_window_tokens")
    if type(window) is int and window > 0 and context + shape.get("output", 0) > window:
        return {"status": "outside_context_window", "amount": None}
    for prefix in ("input", "context"):
        lower, upper = conditions.get(f"{prefix}_min_tokens"), conditions.get(f"{prefix}_max_tokens")
        if ((lower is not None and (context < lower or (
                context == lower and conditions.get(f"{prefix}_min_inclusive") is False))) or
                (upper is not None and (context > upper or (
                    context == upper and conditions.get(f"{prefix}_max_inclusive") is False)))):
            return {"status": "outside_input_band", "amount": None}
    amount = Decimal(0)
    for meter, tokens in totals.items():
        if not tokens:
            continue
        price = decimal_number(data["meter"].get(meter))
        if price is None:
            return {"status": "missing_meter", "amount": None}
        amount += price * tokens / 1_000_000
    return {"status": "estimated", "amount": float(amount)}


def subscription_data(data):
    price = decimal_number(data.get("price"))
    quota = data.get("quota") or {}
    monthly = decimal_number(quota.get("monthly"))
    states = []
    if price is None:
        states.append("missing_price")
    if not monthly or not quota.get("unit"):
        states.append("missing_monthly_quota")
    if data["billing_period"] != "month":
        states.append("non_monthly_billing")
    return {"status": states or ["provider_unit_only"],
            "per_1000_provider_units": None if states else float(price * 1_000 / monthly),
            "quota_unit": quota.get("unit")}


ROUTER_SOURCE = {"openai": "openai_pricing", "anthropic": "claude_pricing", "google": "google_pricing",
                 "moonshotai": "kimi_k31_pricing", "z-ai": "zhipu_pricing", "qwen": "bailian_pricing"}
COMPARABLE_TIERS = {"standard", "base", "standard_paid", "published_api_rate"}


def router_comparison_model(row, aliases):
    data = row["data"]
    publisher, _, slug = data["model_id"].partition("/")
    slug = slug.split(":")[0]
    if publisher == "deepseek":
        options = {model_id for (provider, _, version), model_id in aliases.items()
                   if provider == "deepseek_pricing" and version and slug == version.lower()}
        return next(iter(options)) if len(options) == 1 else None
    if publisher == "anthropic":
        slug = slug.replace(".", "-")
    return aliases.get((ROUTER_SOURCE.get(publisher), slug, None))


def crosscheck_prices(direct, aggregators):
    router = defaultdict(list)
    for row in aggregators:
        data = row["data"]
        reference = row.get("model_id") or row.get("comparison_model_id")
        if (reference and data["conditions"].get("tier") == "default"
                and row["example_cost"]["status"] == "estimated"):
            router[reference, data["currency"]].append(row)
    checks = []
    for row in direct:
        data = row["data"]
        if (not row.get("model_id") or data["currency"] != "USD"
                or row["example_cost"]["status"] != "estimated"
                or data["conditions"].get("tier") not in COMPARABLE_TIERS
                or data["conditions"].get("region") not in {None, "global"}):
            continue
        for external in router[row["model_id"], data["currency"]]:
            other = external["data"]
            keys = data["meter"].keys() & other["meter"].keys()
            official = {key: data["meter"][key] for key in keys}
            quoted = {key: other["meter"][key] for key in keys}
            checks.append({"model_id": row["model_id"], "official_record_id": row["id"],
                           "aggregator_record_id": external["id"], "currency": data["currency"],
                           "official_meter": official, "aggregator_meter": quoted,
                           "differences": amount_changes(official, quoted),
                           "comparison": "same_model_separate_channels"})
    return checks


def build_selection(snapshot, catalog, as_of, *, include_price_history=False):
    day = date.fromisoformat(as_of).isoformat()
    indexes = model_indexes(catalog)
    models, _, api, releases = indexes
    matcher = ModelMatcher(catalog, indexes)
    rows = {"benchmark_result": [], "api_price": [], "subscription": [], "agent_config": [],
            "release_event": []}
    matched = Counter()
    missing_matches = []
    sources = {source["id"]: source for source in snapshot.get("sources", [])}
    publishers = {key: source.get("publisher_id", key) for key, source in sources.items()}
    benchmark_sources = defaultdict(set)
    benchmark_publishers = defaultdict(set)
    effort_publishers = defaultdict(lambda: defaultdict(set))
    selected, upcoming = prices_as_of(snapshot["records"], day, include_history=include_price_history)
    aggregators = []
    matched_models, unmatched_identities = set(), set()
    rejected_identities = set()
    matched_bench_models, matched_price_models = set(), set()
    missing_efforts, missing_versions = set(), set()
    identity_cache = {}
    for row in [r for r in snapshot["records"] if r["kind"] not in PRICE_KINDS] + selected:
        kind = row["kind"]
        if kind not in rows and kind != "source_entry":
            continue
        data = row["data"]
        item = dict(row)
        decisions = []
        for identity in observations_for(row, sources.get(row["source_id"], {})):
            key = identity.candidate_id
            if key not in identity_cache:
                identity_cache[key] = matcher.resolve(identity)
            decision = identity_cache[key]
            decisions.append(decision)
            if decision["model_id"]:
                matched_models.add(decision["model_id"])
            elif decision["status"] == "needs_review":
                unmatched_identities.add(key)
            else:
                rejected_identities.add(key)
            if kind == "benchmark_result" and not identity.effort:
                missing_efforts.add(row["id"])
            if not identity.version:
                missing_versions.add(row["id"])
        if kind == "source_entry":
            continue
        if kind == "benchmark_result":
            effort = identity.effort if decisions else data.get("effort")
            source_id = row["source_id"]
            decision = decisions[0] if decisions else {}
            model_id = decision.get("model_id")
            item["model_id"] = model_id
            item["tested_effort"] = effort
            item["model_match"] = decision or None
            item["match_status"] = "matched" if model_id else "rejected" if decision.get("status") == "rejected" else "unmatched"
            item["score_unit"] = data.get("score_unit") or ("elo" if source_id == "arena_text" else None)
            item["axis"] = data.get("axis") or ("preference" if source_id == "arena_text" else None)
            if model_id:
                matched_bench_models.add(model_id)
                publisher = publishers.get(source_id, source_id)
                benchmark_sources[model_id].add(source_id)
                benchmark_publishers[model_id].add(publisher)
                if effort is not None:
                    effort_publishers[model_id][effort].add(publisher)
            license_label = data.get("model_license_source_label")
            weight_license = models[model_id]["weights"]["license"] if model_id else None
            item["source_license_differs"] = bool(
                license_label and weight_license and license_label.casefold() != weight_license.casefold()
            )
        elif kind == "api_price":
            decision = decisions[0] if decisions else {}
            item["model_id"] = decision.get("model_id")
            item["model_match"] = decision or None
            item["example_cost"] = {"currency": data["currency"], **api_scenario(row, day)}
            if data.get("channel") == "third_party_aggregator":
                if decision.get("status") != "rejected":
                    item["comparison_model_id"] = router_comparison_model(row, api)
                aggregators.append(item)
                continue
            if item["model_id"] and item["example_cost"]["status"] in {
                    "estimated", "outside_input_band", "outside_context_window"}:
                matched_price_models.add(item["model_id"])
        elif kind == "subscription":
            item["cost_inputs"] = subscription_data(data)
        elif kind == "release_event":
            item["model_match"] = decisions
            linked = [match["model_id"] for match in decisions if match["model_id"]]
            item["model_ids"] = list(dict.fromkeys([*releases.get(row["id"], []), *linked]))
            matched_models.update(item["model_ids"])
            if not item["model_ids"]:
                continue
        rows[kind].append(item)
        if kind in ("benchmark_result", "api_price"):
            if item["model_id"] is None:
                missing_matches.append(row["id"])
            else:
                matched[kind, item["model_id"]] += 1

    missing_prices = [m for m in models if not matched["api_price", m]]
    missing_benchmarks = [m for m in models if not matched["benchmark_result", m]]
    attributions = {"arena_text": {
        "name": "Arena.ai", "license": "CC BY 4.0",
        "license_url": "https://creativecommons.org/licenses/by/4.0/",
        "source_url": "https://huggingface.co/datasets/lmarena-ai/leaderboard-dataset/viewer/text_style_control/latest",
        "changes": "Selected rows and added verified model mappings. Ratings are unchanged.",
    }}
    attributions.update({source["id"]: source["results_attribution"]
                         for source in snapshot.get("sources", []) if "results_attribution" in source})
    cross_source = [
        {"model_id": model_id, "sources": sorted(sources),
         "publishers": sorted(benchmark_publishers[model_id]),
         "shared_effort_labels": sorted(effort for effort, sources_with_label
                                        in effort_publishers[model_id].items() if len(sources_with_label) > 1)}
        for model_id, sources in sorted(benchmark_sources.items()) if len(benchmark_publishers[model_id]) > 1
    ]
    return {
        "schema_version": 1, "as_of": day,
        "benchmark_attribution": attributions,
        "benchmark_cross_source": cross_source,
        "scenario": {"tokens": SCENARIO, "cache_write_included": False},
        "models": [catalog_model(model) for model in models.values()],
        "benchmark_results": rows["benchmark_result"], "api_prices": rows["api_price"],
        "aggregator_api_prices": aggregators,
        "price_crosschecks": [] if include_price_history else crosscheck_prices(rows["api_price"], aggregators),
        "scheduled_prices": upcoming,
        "subscriptions": rows["subscription"], "agent_configs": rows["agent_config"],
        "release_links": rows["release_event"],
        "coverage": {"models": len(models), "matched_benchmarks": sum(
            value for (kind, _), value in matched.items() if kind == "benchmark_result"),
            "matched_api_prices": sum(value for (kind, _), value in matched.items() if kind == "api_price"),
            "matched_model_count": len(matched_models),
            "unmatched_model_count": len(unmatched_identities),
            "rejected_model_count": len(rejected_identities),
            "evaluated_without_prices": sorted(matched_bench_models - matched_price_models),
            "priced_without_evaluations": sorted(matched_price_models - matched_bench_models),
            "missing_effort_record_ids": sorted(missing_efforts),
            "missing_model_version_record_ids": sorted(missing_versions),
            "unmatched_record_ids": missing_matches, "models_without_prices": missing_prices,
            "models_without_benchmarks": missing_benchmarks,
            "unverified_weights": [m for m in models if models[m]["weights"]["status"] == "unverified"]},
    }
