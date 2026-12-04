import hashlib
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import InvalidOperation
from http.client import HTTPException

from .benchmark_io import BenchmarkAccessError, download
from .price_api import anthropic_api, bailian_api, google_api, openai_api, openrouter_api
from .price_plans import bailian_coding, bailian_plans, chatgpt_plus, chatgpt_pro, claude_plans
from .price_plans import google_plans, kimi_entitlements, kimi_plans, zhipu_plans
from .price_sources import deepseek, kimi_resource, zhipu_api
from .pricing_store import import_price_quotes, last_run, log_run
from .store import observation_time


@dataclass
class Source:
    vendor: str
    owner: str
    url: str
    parser: object
    redirect_hosts: tuple = ()
    supplemental_url: str | None = None
    hours: int = 24


KIMI_PRICING = "https://www.kimi.com/resources/kimi-k3-1-pro-pricing"
SOURCES = {
    "openai_pricing": Source("openai", "OpenAI",
                              "https://developers.openai.com/api/docs/pricing?site_locale=en", openai_api),
    "claude_pricing": Source("anthropic", "Anthropic", "https://platform.claude.com/docs/en/about-claude/pricing.md", anthropic_api),
    "google_pricing": Source("google", "Google", "https://aistudio.google.com/docs/pricing.md", google_api),
    "deepseek_pricing": Source("deepseek", "DeepSeek", "https://api-docs.deepseek.com/zh-cn/quick_start/pricing/",
                                lambda body: deepseek(body, "CNY")),
    "deepseek_usd_pricing": Source("deepseek", "DeepSeek", "https://api-docs.deepseek.com/quick_start/pricing/",
                                    lambda body: deepseek(body, "USD")),
    "kimi_k31_pricing": Source("kimi", "Moonshot AI", KIMI_PRICING, kimi_resource),
    "zhipu_pricing": Source("zhipu", "Z.ai", "https://docs.bigmodel.cn/cn/guide/start/pricing.md", zhipu_api),
    "bailian_pricing": Source("bailian", "Alibaba Cloud", "https://help.aliyun.com/zh/model-studio/model-pricing", bailian_api),
    "openrouter_pricing": Source("openrouter", "OpenRouter", "https://openrouter.ai/api/v1/models", openrouter_api, hours=12),
    "chatgpt_plus_plan": Source("openai", "OpenAI", "https://help.openai.com/en/articles/6950777-what-is-chatgpt-plus", chatgpt_plus),
    "chatgpt_pro_plan": Source("openai", "OpenAI", "https://help.openai.com/en/articles/9793128-about-chatgpt-pro-tiers", chatgpt_pro),
    "claude_plans": Source("anthropic", "Anthropic", "https://claude.com/pricing", claude_plans),
    "google_plans": Source("google", "Google", "https://gemini.google/us/subscriptions/?hl=en", google_plans),
    "kimi_plan": Source("kimi", "Moonshot AI", "https://www.kimi.com/help/membership/membership-pricing", kimi_plans,
                         supplemental_url=KIMI_PRICING),
    "zhipu_plan": Source("zhipu", "Z.ai", "https://docs.bigmodel.cn/cn/coding-plan/overview.md", zhipu_plans),
    "bailian_plan": Source("bailian", "Alibaba Cloud", "https://help.aliyun.com/zh/model-studio/token-plan-personal-overview", bailian_plans),
    "bailian_coding_plan": Source("bailian", "Alibaba Cloud", "https://help.aliyun.com/zh/model-studio/coding-plan", bailian_coding),
}
PRICE_SOURCES = sorted({source.vendor for source in SOURCES.values()} | set(SOURCES) | {"all"})


def update_prices(store, target, *, due=False, fetch=download):
    results = []
    for name, source in SOURCES.items():
        if target not in {"all", source.vendor, name}:
            continue
        now = datetime.now(timezone.utc)
        attempt = last_run(store, name)
        latest = last_run(store, name, successful=True)
        success_at = latest["finished_at"] if latest else None
        if due and attempt:
            normal_delay = attempt["status"] in {"ok", "needs_review"} or attempt.get("http_status") in {401, 403, 429}
            delay = max((source.hours if normal_delay else 1) * 3600, attempt.get("retry_after_seconds", 0))
            if now < observation_time(attempt["finished_at"]) + timedelta(seconds=delay):
                results.append({"source_id": name, "status": "not_due", "last_success_at": success_at})
                continue
        started = now.isoformat(timespec="microseconds")
        try:
            request = {"user_agent": "APRI-Pricing/1.0", "accept_language": "en-US,en;q=0.9"}
            body = fetch(source.url, redirect_hosts=source.redirect_hosts, **request)
            quotes = source.parser(body)
            digest = hashlib.sha256(body)
            if source.supplemental_url:
                rights = fetch(source.supplemental_url, **request)
                quotes = kimi_entitlements(quotes, rights)
                digest.update(rights)
            result = import_price_quotes(store, {"id": name, "url": source.url, "owner": source.owner,
                              "kind": "aggregator_pricing" if name == "openrouter_pricing"
                              else "official_pricing", "mode": "automatic_pricing"}, started, quotes, digest.hexdigest())
        except (OSError, ValueError, AttributeError, LookupError, TypeError, InvalidOperation, HTTPException) as error:
            result = {"source_id": name, "source_url": source.url, "status": "failed",
                      "reason": str(error) if isinstance(error, ValueError) else type(error).__name__}
            if isinstance(error, BenchmarkAccessError):
                result["http_status"] = error.status
                result["reason"] = f"来源返回 HTTP {error.status}"
                if error.retry_after is not None:
                    result["retry_after_seconds"] = error.retry_after
            with store.db:
                result = log_run(store, started, result)
        result["last_success_at"] = result.get("finished_at") if result["status"] == "ok" else success_at
        results.append(result)
    return results
