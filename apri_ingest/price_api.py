import json
import re
from datetime import datetime
from decimal import Decimal, InvalidOperation

from .price_sources import AMOUNT, amount, api_quote, clean, expanded_table, html, markdown_tables, token_count


MONTH_DATE = r"[A-Z][a-z]+\s+\d{1,2},\s+\d{4}"
OPENAI_LONG_CONTEXT = {"gpt-6.2-astra", "gpt-6.2-sol", "gpt-6-astra", "gpt-6.1-sol", "gpt-6-sol"}


def english_date(value):
    return datetime.strptime(value, "%B %d, %Y").date().isoformat()


def astro_value(wrapped):
    if not isinstance(wrapped, list) or not wrapped or wrapped[0] not in (0, 1) or len(wrapped) > 2:
        raise ValueError("OpenAI 定价组件的结构化格式变化")
    value = wrapped[1] if len(wrapped) == 2 else None
    if wrapped[0] == 1:
        return [astro_value(item) for item in value]
    return {key: astro_value(item) for key, item in value.items()} if isinstance(value, dict) else value


def openai_api(body):
    doc = html(body)
    result = []
    for island in doc.select('astro-island[component-export="TextTokenPricingTables"][props]'):
        props = {k: astro_value(v) for k, v in json.loads(island["props"]).items()}
        tier_name = props["tier"]
        tier = tier_name.casefold().split()[0]
        window = {}
        if tier_name in {"Ultrafast promotion", "Ultrafast list"}:
            para = island.find_previous("p")
            period = clean(para.get_text(" ", strip=True))
            match = re.search(rf"through ({MONTH_DATE}).*?starting ({MONTH_DATE})", period)
            if not match:
                result.append(api_quote(tier_name, "OpenAI", "USD", {}, tier_name,
                                        tier=tier, reason="unverified_price_validity"))
                continue
            window = {"effective_through": english_date(match[1])} if tier_name.endswith("promotion") else {
                "effective_from": english_date(match[2])}
            window["effective_timezone"] = "America/Los_Angeles" if "Pacific time" in period else None
        for price_row in props["rows"]:
            label, *rates = price_row
            flags = label if isinstance(label, dict) else {}
            label = flags.get("label", label)
            match = re.fullmatch(r"([a-z0-9][\w.-]*)(?:\s+\(([<>≤≥])([\d.]+[KkMm]) context length\))?", label)
            if not match or len(rates) not in {3, 4}:
                result.append(api_quote(str(label), "OpenAI", "USD", {}, f"{tier_name} / {label}",
                                        tier=tier, reason="unparsed_model_or_conditions"))
                continue
            name, op, boundary = match.groups()
            scope = dict(window)
            if op:
                bound = token_count(boundary)
                side = "max" if op in {"<", "≤"} else "min"
                scope.update({f"context_{side}_tokens": bound, f"context_{side}_inclusive": op in {"≤", "≥"}})
            if flags.get("deprecated"):
                scope["deprecated"] = True
            if flags.get("tooltip"):
                scope["publisher_note"] = clean(str(flags["tooltip"]))
            if name == "gpt-5.6-sol":
                note = next((p.get_text(" ", strip=True) for p in doc.find_all("p")
                             if "GPT-5.6 Sol’s promotional pricing" in p.get_text(" ", strip=True)), "")
                if found := re.search(rf"until ({MONTH_DATE})", note):
                    scope["effective_through"] = english_date(found[1])
            keys = ["uncached_input", "cached_input"]
            if len(rates) == 4:
                keys.append("cache_write_30m")
            keys.append("output")
            meter = {k: v for k, v in zip(keys, rates) if type(v) in {int, float}}
            # 12h writes are exposed by the rendered table. Require the row to agree with the structured 30m price.
            for tr in island.select("tr"):
                cells = [t.get_text(" ", strip=True) for t in tr.find_all("td", recursive=False)]
                if len(cells) != 6 or cells[0] != label or "cache_write_30m" not in meter:
                    continue
                if amount(cells[4], "USD") == meter["cache_write_30m"] and cells[5] not in {"-", "—"}:
                    meter["cache_write_12h"] = amount(cells[5], "USD")
                break
            if "cache_write_30m" in meter and "cache_write_12h" not in meter:
                # The source uses one cache-write rate for 30m and explicitly doubles it for 12h in the page.
                sample_rows = [[t.get_text(" ", strip=True) for t in tr.find_all("td", recursive=False)]
                               for tr in island.select("tr")]
                examples = [(amount(cells[4], "USD"), amount(cells[5], "USD")) for cells in sample_rows
                            if len(cells) == 6 and cells[4].startswith("$") and cells[5].startswith("$")]
                if examples and all(Decimal(str(short)) * 2 == Decimal(str(long)) for short, long in examples):
                    meter["cache_write_12h"] = float(Decimal(str(meter["cache_write_30m"])) * 2)
            long_prices = props.get("longContextRows", {}).get(name)
            verified_multiplier = name in OPENAI_LONG_CONTEXT and (tier in {"standard", "batch", "fast"} or (
                tier == "flex" and name in {"gpt-6-astra", "gpt-6.1-sol", "gpt-6-sol"}))
            if (long_prices or verified_multiplier) and not boundary:
                scope["context_max_tokens"] = 272000
                scope["context_max_inclusive"] = True
                basis = f"https://developers.openai.com/api/docs/models/{name}"
                if long_prices:
                    long_names = {"input": "uncached_input", "cachedInput": "cached_input",
                                  "cacheWrite": "cache_write_30m", "output": "output"}
                    different = {key: long_prices[raw] for raw, key in long_names.items()
                                 if type(long_prices.get(raw)) in {int, float}}
                    if "cache_write_12h" in meter and "cache_write_30m" in different:
                        different["cache_write_12h"] = float(Decimal(str(different["cache_write_30m"])) * 2)
                else:
                    different = {key: float(Decimal(str(rate)) * (Decimal("1.5") if key == "output" else 2))
                                 for key, rate in meter.items()}
                    scope["pricing_conditions_url"] = basis
                result.append(api_quote(name, "OpenAI", "USD", different, f"{tier_name} / {name} / long context",
                                        tier=tier, **window, context_min_tokens=272000, context_min_inclusive=False,
                                        pricing_conditions_url=basis))
            result.append(api_quote(name, "OpenAI", "USD", meter, f"{tier_name} / {name}", tier=tier, **scope))
    if not any(q.data["conditions"]["tier"] == "standard" and q.data["meter"] for q in result):
        raise ValueError("OpenAI 官方结构化 Standard 报价表缺失")
    return result


def anthropic_api(body):
    markdown = body.decode("utf-8-sig")
    result = []
    base = {}
    for section, header, rows in markdown_tables(markdown):
        if header[0] != "Model":
            continue
        if header[1:] == ["Base input tokens", "5m cache writes", "1h cache writes",
                          "Cache hits and refreshes", "Output tokens"]:
            tier = "base"
            keys = ["uncached_input", "cache_write_5m", "cache_write_1h", "cached_input", "output"]
        elif header[1:] == ["Batch input", "Batch output"]:
            tier, keys = "batch", ["uncached_input", "output"]
        elif section == "Fast mode pricing" and header[1:] == ["Input", "Output"]:
            tier, keys = "fast", ["uncached_input", "output"]
        else:
            continue
        for row in rows:
            if len(row) != len(header):
                raise ValueError("Anthropic 官方价目表列数变化")
            source_label = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", row[0])
            labels = re.split(r"\s+/\s+(?=Claude )", source_label)
            for label in labels:
                match = re.match(r"Claude\s+([\w]+)\s+([\d.]+)(?:\s*\((.*))?$", label)
                if not match:
                    result.append(api_quote(label, "Anthropic", "USD", {}, f"{tier} / {label}",
                                            tier=tier, reason="unparsed_model_or_conditions"))
                    continue
                family, version, tail = match.groups()
                model = f"claude-{family}-{version}".lower().replace(".", "-")
                conditions = {"region": "global", "source_model_label": label}
                scope = {}
                if tail and (bound := re.search(r"(up to|over) ([\d,]+) tokens", tail)):
                    side = "max" if bound[1] == "up to" else "min"
                    scope = {f"input_{side}_tokens": token_count(bound[2]),
                             f"input_{side}_inclusive": side == "max"}
                if tail and "retired" in tail:
                    result.append(api_quote(model, "Anthropic", "USD", {}, f"{tier} / {label}",
                                            tier=tier, reason="retired_on_direct_api", **conditions, **scope))
                    continue
                if tail and "limited availability" in tail:
                    conditions["eligibility"] = "limited_availability"
                meter = {key: amount(re.sub(r"<sup>.*?</sup>", "", cell), "USD")
                         for key, cell in zip(keys, row[1:])}
                if tier == "base":
                    base[model] = meter
                if tier == "batch" and model in base and "50% discount" in markdown and not scope:
                    meter.update({key: float(Decimal(str(value)) / 2) for key, value in base[model].items()
                                  if key not in meter})
                if tier == "fast" and model in base and "apply on top of fast mode pricing" in markdown:
                    ratio = Decimal(str(meter["uncached_input"])) / Decimal(str(base[model]["uncached_input"]))
                    meter.update({key: float(Decimal(str(value)) * ratio) for key, value in base[model].items()
                                  if key not in meter})
                result.append(api_quote(model, "Anthropic", "USD", meter, f"{tier} / {label}",
                                        tier=tier, **conditions, **scope))
                parts = [int(n) for n in version.split(".")]
                if (parts + [0])[:2] >= [4, 6] and "incurs a 1.1x multiplier" in markdown:
                    us = {key: float(Decimal(str(value)) * Decimal("1.1")) for key, value in meter.items()}
                    result.append(api_quote(model, "Anthropic", "USD", us, f"{tier} / {label} / US-only",
                                            tier=tier, **{**conditions, "region": "US"}, **scope))
    if not base:
        raise ValueError("Anthropic token 报价表缺失")
    return result


def router_rate(raw, *, scale=1_000_000):
    if not isinstance(raw, str):
        raise ValueError("OpenRouter 价格字段应为字符串")
    price = Decimal(raw)
    if not price.is_finite() or price < 0:
        raise ValueError("OpenRouter 报价无效")
    return float(price * scale)


def openrouter_api(body):
    table = json.loads(body)["data"]
    if not isinstance(table, list) or len(table) < 20:
        raise ValueError("OpenRouter 返回的模型目录不完整")
    result = []
    for row in table:
        identity = row["id"]
        if not re.fullmatch(r"[\w.-]+/[\w.:-]+", identity):
            continue
        quoted = row["pricing"]
        keys = {"prompt": "uncached_input", "completion": "output",
                "input_cache_read": "cached_input", "input_cache_write": "cache_write"}
        try:
            meter = {key: router_rate(quoted[name]) for name, key in keys.items() if quoted.get(name) is not None}
            reason = None
        except (ValueError, InvalidOperation):
            meter, reason = {}, "non_public_or_unusable_router_rate"
        slug = identity.partition("/")[2]
        group = slug.partition(":")[2] or "default"
        result.append(api_quote(identity, identity.split("/", 1)[0], "USD", meter,
                                f"OpenRouter catalog / {identity}", channel="third_party_aggregator",
                                reason=reason, tier=group, context_window_tokens=row.get("context_length"),
                                source_catalog_model=row.get("canonical_slug"),
                                effective_through=row.get("expiration_date")))
    return result


def google_rate_parts(cell):
    matches = list(re.finditer(rf"\$({AMOUNT})", cell))
    rates = []
    for index, match in enumerate(matches):
        segment = cell[match.end():matches[index + 1].start() if index + 1 < len(matches) else len(cell)]
        segment = clean(segment)
        if re.match(r"\s*/(?:min|image|second)", segment) or "equivalent to" in segment.casefold():
            continue
        qualifier = re.match(r"\s*\(([^)]+)\)", segment)
        if qualifier and not re.search(r"\btext\b", qualifier[1], re.I):
            continue
        scope = {}
        if date_match := re.search(rf"(through|until|starting|from)\s+({MONTH_DATE})", segment):
            field = "effective_through" if date_match[1] in {"through", "until"} else "effective_from"
            scope[field] = english_date(date_match[2])
        if bound := re.search(r"(?:prompts?|input)\s*(<=|>=|[<>≤≥])\s*([\d,]+(?:[kKmM])?)", segment, re.I):
            op = bound[1]
            side = "max" if op.startswith("<") or op == "≤" else "min"
            scope.update({f"input_{side}_tokens": token_count(bound[2]),
                          f"input_{side}_inclusive": op in {"<=", "≥", "≤", ">="}})
        rate = float(Decimal(match[1].replace(",", "")))
        storage = "storage price" in segment.lower() or "tokens per hour" in segment.lower()
        rates.append((scope, rate, storage))
    return rates


def google_api(body):
    source = body.decode("utf-8-sig")
    sections = list(re.finditer(r'^## [^\n]+?\{% id="([^"]+)" %\}\s*$', source, re.M))
    quotes = []
    for i, section in enumerate(sections):
        model = section[1]
        if not re.match(r"^gemini-\d", model) or re.search(r"transcribe|tts|image|live|audio", model):
            continue
        contents = source[section.end():sections[i + 1].start() if i + 1 < len(sections) else len(source)]
        tabs = re.findall(r'\{% tab title="([^"]+)" %\}(.*?)\{% /tab %\}', contents, re.S)
        for label, tab in tabs:
            table = re.search(r"\{% table %\}(.*?)\{% /table %\}", tab, re.S)
            if not table:
                continue
            parts = re.split(r"(?m)^\s*---[ \t]*$", table[1].strip())
            rows = [re.split(r"(?m)^[ \t]*\*[ \t]+", cell) for cell in parts]
            if not rows or not re.search(r"1M tokens in USD", " ".join(rows[0]), re.I):
                continue
            fields = {}
            free = {}
            locator = model + " / " + label
            for chunks in rows[1:]:
                cells = [cell.strip() for cell in chunks if cell.strip()]
                if len(cells) != 3:
                    continue
                caption, free_text, quoted = cells
                mapping = {"input price": "uncached_input", "output price": "output",
                           "context caching price": "cached_input"}
                meter = next((key for title, key in mapping.items() if caption.lower().startswith(title)), None)
                if not meter:
                    continue
                if free_text.lower().startswith("free of charge"):
                    free[meter] = 0
                for scope, rate, is_storage in google_rate_parts(quoted):
                    key = "cache_storage_per_million_token_hour" if is_storage else meter
                    fields.setdefault(key, []).append((scope, rate))
            tier = label.lower().replace(" ", "_")
            variants = {tuple(sorted(scope.items())) for vec in fields.values() for scope, _ in vec if scope}
            variants = variants or {()}
            parsed = 0
            for variant in sorted(variants):
                scope = dict(variant)
                prices = {}
                ambiguous = False
                for key, options in fields.items():
                    matching = [(len(bounds), rate) for bounds, rate in options
                                if all(scope.get(k) == v for k, v in bounds.items())]
                    if not matching:
                        continue
                    greatest = max(specificity for specificity, _ in matching)
                    choices = {rate for specificity, rate in matching if specificity == greatest}
                    if len(choices) != 1:
                        ambiguous = True
                        continue
                    prices[key] = choices.pop()
                if "cache_storage_per_million_token_hour" in prices:
                    scope["cache_storage_per_million_token_hour"] = prices.pop("cache_storage_per_million_token_hour")
                reason = "unparsed_or_ambiguous_token_rate" if (ambiguous or not {"uncached_input", "output"} <= prices.keys()) else None
                quotes.append(api_quote(model, "Google", "USD", prices, locator,
                                        tier=f"{tier}_paid", reason=reason, **scope))
                parsed += reason is None
            if parsed and {"uncached_input", "output"} <= free.keys():
                quotes.append(api_quote(model, "Google", "USD", free, locator + " Free Tier", tier=f"{tier}_free"))
    if not any(q.data["model_id"].startswith("gemini-") and q.data["meter"] for q in quotes):
        raise ValueError("Gemini 官方 Markdoc token 报价表缺失")
    return quotes


REGIONS = {"华北2-北京": "cn-beijing", "美国-弗吉尼亚": "us-east-1", "新加坡": "ap-southeast-1",
           "德国-法兰克福": "eu-central-1", "日本-东京": "ap-northeast-1", "中国香港": "cn-hongkong"}


def bailian_band(text):
    if not text or "无阶梯" in text:
        return {}
    standard = text.replace(" ", "").replace("≤", "<=").replace("≥", ">=")
    if match := re.fullmatch(r"([\d.]+[kKmM]?)(<=|<)Token(<=|<)([\d.]+[kKmM]?)", standard, re.I):
        return {"input_min_tokens": token_count(match[1]), "input_min_inclusive": match[2] == "<=",
                "input_max_tokens": token_count(match[4]), "input_max_inclusive": match[3] == "<="}
    return None


def bailian_api(body):
    doc = html(body)
    quotes = []
    for table in doc.select(".icms-help-docs-content table"):
        rows = expanded_table(table)
        if len(rows) < 2:
            continue
        header = rows[0]
        if not header or not header[0].startswith("模型 ID") or not any("输入单价" in col and "百万" in col for col in header):
            continue
        ins = [i for i, label in enumerate(header) if "输入单价" in label and "百万" in label]
        outs = [i for i, label in enumerate(header) if "输出单价" in label and "百万" in label]
        if not outs:
            continue
        parent = table.find_parent("section", id=True)
        section = parent.get("id", "") if parent else ""
        region = next((value for prefix, value in REGIONS.items()
                       if section == prefix or section.startswith(prefix + "-")), None)
        deployment_col = next((i for i, title in enumerate(header) if "服务部署范围" in title), None)
        band_col = next((i for i, title in enumerate(header) if "输入 Token" in title and "单价" not in title), None)
        mode_col = next((i for i, title in enumerate(header) if title == "模式"), None)
        subhead = rows[1] if len(outs) > 1 else None
        for row in rows[2 if subhead else 1:]:
            if len(row) != len(header):
                continue
            initial = row[0]
            model_match = re.match(r"([a-zA-Z0-9][a-zA-Z0-9._-]*)\b", initial)
            if not model_match:
                continue
            model = model_match[1].lower()
            if not any(ch.isdigit() or ch == "-" for ch in model):
                continue
            band = bailian_band(row[band_col]) if band_col is not None else {}
            deployment = row[deployment_col] if deployment_col is not None else None
            for i, output in enumerate(outs):
                sample = row[ins[min(i, len(ins) - 1)]], row[output]
                reason = "unparsed_region_or_token_band" if region is None or band is None else None
                try:
                    meter = {"uncached_input": amount(sample[0], "CNY"), "output": amount(sample[1], "CNY")}
                    if any(re.search(r"限时.*折|起\s*$", cell) for cell in sample):
                        if all("原价" in cell for cell in sample):
                            pass  # The publisher lists a fixed list price and unbounded promotional terms.
                        else:
                            reason = "unclear_promotional_or_conditional_price"
                except ValueError:
                    reason, meter = "unparsed_or_ambiguous_price_cell", {}
                mode = subhead[output] if subhead else row[mode_col] if mode_col is not None else None
                locator = f"{section} / {model} / " + " | ".join(sample)
                quote = api_quote(model, "Alibaba Cloud", "CNY", meter, locator, reason=reason,
                                  tier="standard", region=region, deployment=deployment, mode=mode, **(band or {}))
                quotes.append(quote)
                if reason is None and any("限时" in cell for cell in sample):
                    quotes.append(api_quote(model, "Alibaba Cloud", "CNY", {}, locator, offer="promotion",
                                            reason="promotion_dates_or_eligibility_unclear", tier="standard",
                                            region=region, deployment=deployment, mode=mode, **(band or {})))
    if not any(q.data["conditions"].get("region") == "cn-beijing" and q.data["meter"] for q in quotes):
        raise ValueError("百炼公开分区 Token 价目表缺失")
    return quotes
