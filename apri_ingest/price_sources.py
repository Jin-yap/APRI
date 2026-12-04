import re
from dataclasses import dataclass
from decimal import Decimal

from bs4 import BeautifulSoup


TOKEN_UNIT = "per_1000000_tokens"
AMOUNT = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
MARKERS = {"USD": r"(?:US\s*\$|USD\s*|\$)", "CNY": r"[¥￥]"}


@dataclass
class Quote:
    kind: str
    data: dict
    locator: str
    review_reason: str | None = None


def clean(value):
    return " ".join(value.split())


def money(value, currency, *, bare=False):
    value = clean(value)
    prefix = MARKERS[currency]
    if not bare and currency == "CNY":
        expression = rf"(?:{prefix}\s*({AMOUNT})|({AMOUNT})\s*(?:元|CNY))"
    elif not bare:
        expression = rf"{prefix}\s*({AMOUNT})"
    else:
        expression = rf"^({AMOUNT})$"
    matches = [next(g for g in match.groups() if g) for match in re.finditer(expression, value, re.I)]
    return [float(Decimal(amount.replace(",", ""))) for amount in matches]


def amount(value, currency, *, bare=False):
    values = money(value, currency, bare=bare)
    if len(values) != 1:
        raise ValueError("价格未标明，或同一单元格包含多种价格")
    return values[0]


def token_count(value):
    match = re.fullmatch(r"(\d+(?:[.,]\d+)*)([kKmM]?)", value.strip())
    if not match:
        raise ValueError("Token 边界格式无效")
    return int(Decimal(match[1].replace(",", "")) * {"": 1, "k": 1_000, "m": 1_000_000}[match[2].lower()])


def api_quote(model, vendor, currency, meter, locator, *, channel="official_direct", reason=None, **conditions):
    return Quote("api_price", {"model_id": model, "vendor": vendor, "currency": currency,
                               "price_unit": TOKEN_UNIT, "channel": channel, "meter": meter,
                               "conditions": conditions}, locator, reason)


def plan_quote(provider, plan, currency, billing_period, price, locator, *, reason=None,
               region=None, quota=None, models=None, **conditions):
    return Quote("subscription", {"provider": provider, "plan": plan, "currency": currency,
                                  "billing_period": billing_period, "price": price, "quota": quota,
                                  "applicable_models": models, "channel": "official_direct",
                                  "conditions": {"region": region, **conditions}}, locator, reason)


def html(body):
    return BeautifulSoup(body.decode("utf-8-sig"), "html.parser")


def raw_table(table):
    return [[clean(cell.get_text(" ", strip=True)) for cell in tr.find_all(["td", "th"], recursive=False)]
            for tr in table.find_all("tr")]


def expanded_table(table):
    """Expand rowspan and colspan into a rectangular logical table."""
    slots = {}
    rows = []
    for i, row in enumerate(table.find_all("tr")):
        j = 0
        for cell in row.find_all(["th", "td"], recursive=False):
            while (i, j) in slots:
                j += 1
            height, width = int(cell.get("rowspan", 1)), int(cell.get("colspan", 1))
            if not 1 <= height <= 150 or not 1 <= width <= 32:
                raise ValueError("定价表合并单元格异常")
            for y in range(i, i + height):
                for x in range(j, j + width):
                    slots[y, x] = clean(cell.get_text(" ", strip=True))
            j += width
        rows.append([slots.get((i, x), "") for x in range(max(
            (x for y, x in slots if y == i), default=-1) + 1)])
    return rows


def markdown_tables(markdown):
    section = ""
    rows = []
    for line in markdown.splitlines() + [""]:
        line = line.strip()
        if line.startswith("|") and line.endswith("|"):
            rows.append([clean(cell.replace(r"\|", "|")) for cell in
                         re.split(r"(?<!\\)\|", line[1:-1])])
            continue
        if len(rows) >= 3 and all(re.fullmatch(r":?-+:?", cell) for cell in rows[1]):
            yield section, rows[0], rows[2:]
        rows = []
        if re.match(r"^#+\s", line):
            section = line.lstrip("#").strip()


def deepseek(body, currency):
    doc = html(body)
    table = doc.find("table")
    if table is None:
        raise ValueError("DeepSeek 模型报价表缺失")
    rows = expanded_table(table)
    header = raw_table(table)[0]
    if header[0].upper() not in {"MODEL", "模型"} or len(header) < 3:
        raise ValueError("DeepSeek 模型表头变化")
    names = [re.sub(r"\s*\(\d+\)\s*$", "", name) for name in header[1:]]
    versions = next(row[-len(names):] for row in rows if row[0].upper() in {"MODEL VERSION", "模型版本"})
    context = next(row[-1] for row in rows if row[0].upper() in {"CONTEXT LENGTH", "上下文长度"})
    groups = {}
    for row in rows:
        if not ("价格" in row[0] or row[0].casefold().startswith(("price", "pricing"))):
            continue
        label = row[1].casefold().replace(" ", "")
        tier_text = row[-len(names)-1].casefold()
        tier = ("off_peak" if "空闲" in tier_text or "off-peak" in tier_text else
                "peak" if "高峰" in tier_text or "peak" in tier_text else None)
        if "未命中" in label or "cachemiss" in label:
            meter = "uncached_input"
        elif "命中" in label or "cachehit" in label:
            meter = "cached_input"
        else:
            meter = "output" if "output" in label or "输出" in label else None
        if not tier or not meter or meter in groups.setdefault(tier, {}):
            raise ValueError("DeepSeek 分时计费行无法唯一识别")
        groups[tier][meter] = [amount(cell, currency) for cell in row[-len(names):]]
    if set(groups) != {"peak", "off_peak"} or any(set(metrics) != {"uncached_input", "cached_input", "output"}
                                                for metrics in groups.values()):
        raise ValueError("DeepSeek 分时价格项不完整")
    article = clean(doc.find("article").get_text(" ", strip=True))
    schedule = next((clean(tag.get_text(" ", strip=True)) for tag in doc.select("article p")
                     if re.search(r"9:00\s*[-–]\s*12:00", tag.get_text())), None)
    if not schedule and "9:00" in article:
        schedule = re.search(r"\(2\)\s*(.{20,280}?)\s*\(3\)", article)
        schedule = schedule[1] if schedule else None
    return [api_quote(name, "DeepSeek", currency, {key: values[i] for key, values in metrics.items()},
                      f"Model Details / {title} / {name}", tier=title, model_version=versions[i],
                      context_window_tokens=token_count(context), billing_schedule=schedule,
                      billing_timezone="Asia/Shanghai", market=f"{currency}_published_rate")
            for i, name in enumerate(names) for title, metrics in sorted(groups.items())]


def kimi_resource(body):
    table = next((raw_table(t) for t in html(body).find_all("table")
                  if "缓存写入" in raw_table(t)[0][-1] and raw_table(t)[0][0] == "模型"), None)
    if not table:
        raise ValueError("Kimi API 模型价格表缺失")
    result = []
    for row in table[1:]:
        if len(row) != 6 or not re.fullmatch(r"kimi-[\w.\-]+", row[0], re.I):
            raise ValueError("Kimi API 价格列或模型名称异常")
        keys = ("uncached_input", "output", "cached_input", "cache_write_5m", "cache_write_1h")
        meter = {key: amount(cell, "CNY") for key, cell in zip(keys, row[1:])}
        result.append(api_quote(row[0], "Moonshot AI", "CNY", meter, f"Kimi API 价格表 / {row[0]}",
                                tier="published_api_rate", market="CNY_published_rate", region="CN",
                                context_window_tokens=1048576,
                                pricing_conditions_url="https://platform.kimi.com/docs/pricing/chat"))
    return result


def zhipu_api(body):
    result = []
    for section, header, rows in markdown_tables(body.decode("utf-8-sig")):
        if not ("模型名称" in header and any("输入单价" in col and "百万" in col for col in header)
                and any("输出单价" in col and "百万" in col for col in header)):
            continue
        ix = {key: next((i for i, col in enumerate(header) if all(term in col for term in terms)), None)
              for key, terms in {"input": ("输入单价",), "output": ("输出单价",), "cache": ("缓存命中",),
                                 "storage": ("缓存存储",), "context": ("上下文",), "modality": ("输入模态",)}.items()}
        previous = None
        for cells in rows:
            if len(cells) != len(header):
                raise ValueError("智谱 API 定价表列数变化")
            raw_model = cells[header.index("模型名称")]
            model = re.sub(r"[*`]", "", raw_model).lower().strip() or previous
            if model is None or not re.fullmatch(r"[a-z0-9][a-z0-9._-]*", model):
                result.append(api_quote(raw_model or "unknown", "Z.ai", "CNY", {}, clean(" | ".join(cells))[:500],
                                        reason="unrecognized_model_or_condition", tier="standard", region="CN"))
                continue
            previous = model
            def cell(key):
                return cells[ix[key]] if ix[key] is not None else ""
            def value(key):
                field = cell(key)
                if field in {"免费", "限时免费"}:
                    return 0.0
                return amount(field, "CNY", bare=True)
            context = cell("context").replace("\\", "")
            scope = {}
            if re.fullmatch(r"[\d.]+[kKmM]", context):
                scope["context_window_tokens"] = token_count(context)
            elif window := re.search(r"([\[(])\s*([\d.]+[kKmM]?)\s*,\s*([\d.]+[kKmM]?)\s*([\])])", context):
                scope.update(input_min_tokens=token_count(window[2]), input_max_tokens=token_count(window[3]),
                             input_min_inclusive=window[1] == "[", input_max_inclusive=window[4] == "]")
            try:
                reason = "unparsed_context_band" if context and not scope else None
                meter = {"uncached_input": value("input"), "output": value("output")}
                if cell("cache") not in {"", "-", "—", "/"}:
                    meter["cached_input"] = value("cache")
                storage = cell("storage")
                if storage not in {"", "-", "—", "/"}:
                    scope["cache_storage_per_million_token_hour"] = value("storage")
                    scope["cache_storage_terms"] = storage
            except ValueError:
                meter, reason = {}, "unparsed_price_cell"
            result.append(api_quote(model, "Z.ai", "CNY", meter,
                                    f"{section} / " + clean(" | ".join(cells))[:400],
                                    tier="standard", region="CN", reason=reason, **scope))
    return result
