import re

from .price_sources import AMOUNT, amount, clean, html, markdown_tables, money, plan_quote, raw_table


def chatgpt_plus(body):
    page = html(body)
    article = page.select_one(".article-content")
    text = clean(article.get_text(" ", strip=True)) if article else ""
    prices = {amount(match[0], "USD") for match in re.finditer(rf"\$\s*{AMOUNT}\s*/\s*month", text)}
    if len(prices) != 1:
        raise ValueError("ChatGPT Plus 官方帮助页月价无法确定")
    return [plan_quote("OpenAI", "ChatGPT Plus", "USD", "month", prices.pop(), "Subscription Details / Price",
                       market="USD_published_rate", quota=None)]


def chatgpt_pro(body):
    page = html(body)
    tables = [raw_table(t) for t in page.select(".article-content table")]
    rows = next((t for t in tables if t and t[0][:2] == ["Plan", "Monthly price (USD)"]), None)
    if not rows:
        raise ValueError("ChatGPT Pro 官方套餐表缺失")
    quotes = []
    for plan, price, *rest in rows[1:]:
        if not re.fullmatch(r"Pro\s+[\d.]+", plan):
            continue
        note = " ".join(rest)
        models = sorted(set(re.findall(r"GPT-[\w.]+\s+(?:Astra|Sol|Terra|Luna)", note))) or None
        quotes.append(plan_quote("OpenAI", f"ChatGPT {plan}", "USD", "month", amount(price, "USD"),
                                 f"Pro plans / {plan}", market="USD_published_rate",
                                 models=models, model_entitlement_note=note or None,
                                 model_entitlement_scope="listed_ultrafast_entitlement"))
    return quotes


def claude_plans(body):
    page = html(body)
    grid = page.select_one("#individual-models table")
    if grid is None:
        raise ValueError("Claude 个人版权益表缺失")
    rights = raw_table(grid)
    columns = rights[0]
    quotes = []
    for title in page.find_all(["h2", "h3", "h4"]):
        name = title.get_text(strip=True)
        if name not in {"Free", "Pro", "Max", "Ultra", "Team"}:
            continue
        card = title.find_parent("div", class_=re.compile(r"PricingPage.*__card(?:\s|$)"))
        if not card:
            continue
        info = clean(card.get_text(" ", strip=True))
        quota, models, conditions = {}, [], {}
        if name in columns:
            ix = columns.index(name)
            for label, *values in rights[1:]:
                if len(values) < ix:
                    continue
                cell = values[ix - 1]
                if label.startswith("Limit every"):
                    window = "rolling_5h" if "5 hours" in label else "weekly"
                    quota[window] = cell
                elif (model_label := re.match(r"^(Fable|Opus|Sonnet|Haiku)\b", label)) and cell not in {"No", "—"}:
                    models.append(f"Claude {model_label[1]}")
                    conditions[f"{model_label[1].lower()}_access"] = cell
            quota["unit"] = "provider_usage_terms"
        model_list = models or None
        if name == "Team":
            tiers = re.findall(rf"(Standard|Premium) seat.*?\$\s*({AMOUNT}) Per seat / month if billed annually\. "
                               rf"\$\s*({AMOUNT}) if billed monthly", info)
            for tier, annual_equiv, monthly in tiers:
                quotes.append(plan_quote("Anthropic", f"Claude Team {tier}", "USD", "month",
                                         amount(monthly, "USD", bare=True), f"Team / {tier} seat",
                                         market="USD_published_rate", seat_basis="per_seat"))
                # This rate is a monthly equivalent. The published seat rate is not an annual invoice amount.
                quotes.append(plan_quote("Anthropic", f"Claude Team {tier}", "USD", "year", None,
                                         f"Team / {tier} seat annual",
                                         reason="annual_invoice_not_published", market="USD_published_rate",
                                         seat_basis="per_seat",
                                         quoted_monthly_equivalent=amount(annual_equiv, "USD", bare=True)))
            continue
        if name == "Pro":
            monthly = re.search(rf"\$\s*({AMOUNT}) if billed monthly", info)
            annual = re.search(rf"\$\s*({AMOUNT}) billed up front", info)
            equiv = re.search(rf"\$\s*({AMOUNT}) Per month with annual", info)
            if not monthly or not annual:
                raise ValueError("Claude Pro 包月和年度账单金额无法确认")
            for period, match in (("month", monthly), ("year", annual)):
                extra = {"quoted_monthly_equivalent": amount(equiv[1], "USD", bare=True)} if period == "year" and equiv else {}
                quotes.append(plan_quote("Anthropic", "Claude Pro", "USD", period, amount(match[1], "USD", bare=True),
                                         "Individual / Pro", market="USD_published_rate", quota=quota,
                                         models=model_list, **conditions, **extra))
        else:
            price = re.search(rf"\$\s*({AMOUNT}) (?:Per month|Free for everyone)", info)
            if price:
                quotes.append(plan_quote("Anthropic", f"Claude {name}", "USD", "month",
                                         amount(price[1], "USD", bare=True), f"Individual / {name}",
                                         market="USD_published_rate", quota=quota, models=model_list, **conditions))
    if not any(q.data["plan"] == "Claude Pro" for q in quotes):
        raise ValueError("Claude 官方套餐主卡片缺失")
    return quotes


def kimi_plans(body):
    doc = html(body)
    tables = [raw_table(t) for t in doc.find_all("table")]
    table = next((t for t in tables if t and t[0][:3] == ["套餐", "连续包月", "连续包年总价"]), None)
    if not table:
        raise ValueError("Kimi 官方会员月付及年付表缺失")
    quotes = []
    for name, monthly, annual, equivalent in table[1:]:
        for period, cell in (("month", monthly), ("year", annual)):
            options = {"quoted_monthly_equivalent": amount(equivalent, "CNY")} if period == "year" else {}
            quotes.append(plan_quote("Moonshot AI", f"Kimi {name}", "CNY", period, amount(cell, "CNY"),
                                     f"订阅方式与价格 / {name}", region="CN", offer="auto_renew", **options))
    return quotes


def kimi_entitlements(quotes, body):
    doc = html(body)
    options = [raw_table(t) for t in doc.find_all("table")]
    rights = next((table for table in options if table and table[0][0] == "方案 / 权益"), None)
    if not rights:
        return quotes
    plans = rights[0]
    for quote in quotes:
        short = quote.data["plan"].removeprefix("Kimi ")
        if short not in plans:
            continue
        column = plans.index(short)
        models = set()
        terms = {}
        for row in rights[1:]:
            if len(row) <= column:
                continue
            label = row[0]
            if label.startswith(("K3.1 Pro", "K3", "K2.")) and row[column] not in {"/", "—", "-"}:
                models.add(label.split("（")[0])
            if re.search("额度|次数|限额|5 小时", label) and row[column] not in {"/", "—", "-"}:
                terms[label] = row[column]
        quote.data["applicable_models"] = sorted(models) or None
        if terms:
            quote.data["quota"] = {"unit": "provider_usage_terms", "entitlement_terms": terms}
    return quotes


def zhipu_plans(body):
    source = body.decode("utf-8-sig")
    models_section = re.search(r"## 可用模型\s*(.*?)\n## ", source, re.S)
    models = sorted(set(re.findall(r"GLM-[\w.]+(?:-[\w.]+)?", models_section[1] if models_section else "", re.I)))
    for _, header, rows in markdown_tables(source):
        if header == ["套餐类型", "5 小时积分", "每周积分"]:
            return [plan_quote("Z.ai", "GLM Coding Plan " + name.split()[0], "CNY", "month", None,
                               f"积分额度 / {name}", region="CN", reason="price_not_publicly_quoted",
                               quota={"rolling_5h": int(rolling.replace(",", "")),
                                      "weekly": int(weekly.replace(",", "")), "unit": "points"}, models=models or None)
                    for name, rolling, weekly in rows]
    raise ValueError("智谱 Coding Plan 额度表缺失")


def bailian_plans(body):
    page = html(body)
    tables = [raw_table(t) for t in page.find_all("table")]
    plans = next((t for t in tables if len(t) >= 3 and t[1][0] == "定价" and t[2][0] == "每月限额"), None)
    if not plans:
        raise ValueError("百炼 Token Plan 公开档位与定价缺失")
    models = sorted({r[0] for t in tables if t and t[0][0].startswith("模型 ID")
                     for r in t[1:] if re.fullmatch(r"[a-zA-Z0-9][\w.-]*", r[0])})
    page_text = clean(page.get_text(" ", strip=True))
    expiry = re.search(r"新用户限时价有效期至\s*(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日", page_text)
    end = f"{int(expiry[1]):04d}-{int(expiry[2]):02d}-{int(expiry[3]):02d}" if expiry else None
    announcement = re.search(r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日\s*([\d:]+)"
                             r"\s*（UTC\+8）起，Token Plan\s*个人版四档套餐额度上调，Pro 套餐目录价", page_text)
    published_day = (f"{int(announcement[1]):04d}-{int(announcement[2]):02d}-{int(announcement[3]):02d}"
                     if announcement else None)
    quotes = []
    for i, label in enumerate(plans[0][1:], 1):
        name = f"Token Plan Personal {label.split()[0]}"
        prices = money(plans[1][i], "CNY")
        units = re.fullmatch(r"([\d,]+) Credits", plans[2][i], re.I)
        if not prices or not units:
            quotes.append(plan_quote("Alibaba Cloud", name, "CNY", "month", None, label,
                                     region="cn-beijing", reason="unparsed_price_or_quota"))
            continue
        quota = {"monthly": int(units[1].replace(",", "")), "unit": "credits"}
        terms = {}
        if published_day:
            time = f"{published_day}T{announcement[4]}+08:00"
            terms["quota_effective_at"] = time
            if label.startswith("Pro"):
                terms.update(effective_from=published_day, effective_at=time,
                             eligibility="new_subscription_or_next_renewal")
        quotes.append(plan_quote("Alibaba Cloud", name, "CNY", "month", prices[0], f"套餐档位与定价 / {label}",
                                 region="cn-beijing", offer="regular", models=models or None, quota=quota, **terms))
        if len(prices) == 2:
            quotes.append(plan_quote("Alibaba Cloud", name, "CNY", "month", prices[1], f"新用户限时价 / {label}",
                                     region="cn-beijing", offer="new_customer", models=models or None, quota=quota,
                                     effective_through=end, reason=None if end else "unverified_promotion_expiry"))
    return quotes


def bailian_coding(body):
    doc = html(body)
    tables = [raw_table(t) for t in doc.find_all("table")]
    rows = next((t for t in tables if len(t) >= 4 and t[1][0] == "支持的模型" and t[2][0] == "价格"), None)
    if not rows:
        raise ValueError("百炼 Coding Plan 公开价目表缺失")
    model_list = sorted(set(re.findall(r"(?:qwen|glm|kimi|MiniMax)[\w.-]+", rows[1][1])))
    terms = rows[3][1]
    units = {key: int(match[1].replace(",", "")) for key, pattern in (
        ("rolling_5h", r"每\s*5\s*小时\s*([\d,]+)\s*次请求"),
        ("weekly", r"每周\s*([\d,]+)\s*次请求"), ("monthly", r"每月\s*([\d,]+)\s*次请求"))
        if (match := re.search(pattern, terms))}
    return [plan_quote("Alibaba Cloud", "Coding Plan Pro", "CNY", "month", amount(rows[2][1], "CNY"),
                       "套餐详情 / Pro", region="CN", quota={"unit": "requests", **units}, models=model_list or None)]


def google_plans(body):
    page = html(body)
    quotes = []
    for card in page.select('#personal div[class*="_card_"]'):
        price_box = card.select_one('div[class*="_cardPricing_"]')
        if not price_box:
            continue
        text = clean(card.get_text(" ", strip=True))
        plan = re.search(r"\bGoogle AI (Plus|Pro|Ultra)\b", text[:170])
        if not plan and not text.startswith("Free "):
            continue
        name = f"Google AI {plan[1]}" if plan else "Gemini Free"
        label = clean(price_box.get_text(" ", strip=True))
        models = sorted(set(re.findall(r"Gemini 4 (?:Neon|Carbon|Argon|Hydrogen)", text)))
        if name == "Google AI Ultra":
            tiers = re.findall(rf"\$({AMOUNT})\s*/\s*month:\s*(\d+)x higher usage limits", label)
            if not tiers:
                quotes.append(plan_quote("Google", name, "USD", "month", None, "Gemini US / Ultra",
                                         region="US", reason="unparsed_ultra_tiers", models=models or None))
            for price, multiplier in tiers:
                quota = {"unit": "relative_usage", "multiplier": int(multiplier), "basis": "Google AI Pro"}
                quotes.append(plan_quote("Google", f"{name} {multiplier}x", "USD", "month", amount(price, "USD", bare=True),
                                         "Gemini US / Ultra tier", region="US", quota=quota, models=models or None))
            continue
        price_title = price_box.select_one('div[class*="_cardPricingTitle_"]')
        price = price_title.select_one(".price-amount") if price_title else None
        if price is None or "/ month" not in clean(price_title.get_text(" ", strip=True)):
            continue
        limits = re.search(r"((?:double|four times|\d+×|\d+x) (?:the )?(?:access|more access|usage limits|higher))", text, re.I)
        quota = {"unit": "relative_usage", "terms": limits[1]} if limits else None
        quotes.append(plan_quote("Google", name, "USD", "month", amount(price.get_text(strip=True), "USD"),
                                 f"Gemini US / {name}", region="US", quota=quota, models=models or None))
    if not quotes:
        raise ValueError("Google One 美区公开套餐卡片缺失或价格尚未加载")
    return quotes
