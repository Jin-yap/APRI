import hashlib
import json
import re
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from apri_ingest.store import evidence_fingerprint, is_public_https

CONFIG = Path(__file__).resolve().parents[1] / "data/intelligence"
SCHEMA = json.loads((CONFIG / "event-schema.json").read_text(encoding="utf-8"))
PROMPT = (CONFIG / "event-prompt.txt").read_text(encoding="utf-8")
FIELDS = SCHEMA["properties"]["rows"]["items"]["required"]
TYPES = frozenset(SCHEMA["properties"]["rows"]["items"]["properties"]["type"]["enum"])
NEGATIVE = "non_release"
A_TYPES = {"model_weights_release": "model_release", "price_change": "pricing_change",
           "pricing_update": "pricing_change", "platform_availability": "feature_update",
           "model_availability": "feature_update"}
VERSION = re.compile(r"(?<![\w.])v?\d{1,3}\.\d{1,3}(?:\.\d{1,3})?(?![\w.])", re.I)
RULES = {
    "pricing_change": r"pric(?:e|es|ing)|billing|billing period|discount|quota|资费|价格|计费|额度",
    "api_update": r"\b(?:API|SDK|endpoint)s?\b|接口|开发者平台",
    "version_update": r"\b(?:version|v)\s*\d+\.\d+|版本\s*\d|\brelease\s+\d+\.\d+",
    "model_release": r"\b(?:GPT[- ‑]?\d|Gemini\s+\d|Claude\s+\w+\s+\d|DeepSeek[- ]V\d|Qwen\s*\d|GLM[- ]?\d)|新模型",
    "product_release": r"introduc(?:e|es|ing)|推出|首发",
    "feature_update": r"now (?:available|supports?)|available|roll(?:ing|ed)? out|adds?|updates?|preview|launch(?:es|ed)?|"
                      r"support(?:s|ed)?|发布|上线|新增|支持|开放|更新|推出|改进",
}
COMPILED = {key: re.compile(value, re.I) for key, value in RULES.items()}
HARD_NEG = re.compile(r"^(?:how we (?:built|measured|evaluated)|our approach to|a message from|"
                      r"openai (?:appoints|to acquire)|introducing (?:our research|a benchmark))\b", re.I)
PLATFORM = re.compile(r"\b(?:now available|in GitHub Copilot|in Cursor|on (?:OpenRouter|AWS Marketplace))\b|上架|接入", re.I)
WEIGHTS = re.compile(r"open.weights|model weights|模型权重|开放权重|权重公开", re.I)
EFFECTIVE_DATE = re.compile(r"(?:effective(?:\s+(?:from|on))?\s+|生效(?:日|时间)?[：:\s]*|自\s*)(20\d{2}-\d{2}-\d{2})", re.I)
RELEASE_VERB = re.compile(r"introduc|releas|launch|now|available|\bnew\b|adds?|roll|更新|发布|新增|上线|降价|调整", re.I)


def document(record):
    """Map A's record to the exact text used for evidence offsets."""
    data = record["data"]
    body = data.get("body") or data.get("text")
    return {"id": record["id"], "title": data["title"], "text": body or data.get("excerpt") or "",
            "text_kind": "body" if body else "excerpt"}


def empty(row_id):
    return dict.fromkeys(FIELDS) | {"id": row_id, "type": NEGATIVE}


def rules(doc, aliases):
    title = doc["title"]
    if HARD_NEG.search(title):
        return empty(doc["id"])
    for event_type, pattern in COMPILED.items():
        if not pattern.search(title):
            continue
        if event_type in {"pricing_change", "api_update", "model_release"} and not RELEASE_VERB.search(title):
            continue
        channel = "weights" if WEIGHTS.search(title) else "platform" if PLATFORM.search(title) else None
        if channel == "platform" and event_type == "model_release":
            event_type = "feature_update"
        product = next((m.group() for label in aliases
                        if (m := re.search(r"(?<!\w)" + re.escape(label) + r"(?!\w)", title, re.I))), None)
        v = VERSION.search(product or title)
        return {"id": doc["id"], "type": event_type, "product": product,
                "version": v.group() if v else None, "channel": channel, "quote": title}
    return empty(doc["id"])


def validate_row(row):
    if not isinstance(row, dict) or row.keys() != set(FIELDS):
        raise ValueError("抽取字段不完整或包含多余字段")
    if (not isinstance(row["id"], str) or not isinstance(row["type"], str)
            or row["type"] not in TYPES or row["channel"] not in (None, "weights", "platform")):
        raise ValueError("抽取编号、类别或发布渠道无效")
    for field in ("product", "version", "quote"):
        if row[field] is not None and (not isinstance(row[field], str) or not row[field].strip()):
            raise ValueError(f"抽取字段应为非空字符串或 null：{field}")


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Ollama:
    """Use a local model only. No webpage fetching, tools or credentials."""

    def __init__(self, model, endpoint="http://127.0.0.1:11434", timeout=150, *, structured_baseline=False):
        url = urlsplit(endpoint)
        if (url.scheme != "http" or url.hostname not in {"127.0.0.1", "localhost", "::1"}
                or url.username or url.password or url.path not in {"", "/"} or url.query or url.fragment):
            raise ValueError("Ollama 地址必须是本机 HTTP 服务")
        self.endpoint = endpoint.rstrip("/") + "/api/chat"
        self.model = model
        self.timeout = timeout
        self.structured_baseline = structured_baseline
        self.opener = build_opener(ProxyHandler({}), _NoRedirect())

    def __call__(self, docs, *, constrained=False):
        prompt = PROMPT
        if constrained:
            prompt += "\nThe optional hint is a keyword heuristic. Check it against the text and override if needed.\n"
        # Short temporary IDs prevent copies of long source hashes from consuming model output.
        ids = {str(i): doc["id"] for i, doc in enumerate(docs, 1)}
        inputs = [{**doc, "id": str(i)} for i, doc in enumerate(docs, 1)]
        structured = constrained or self.structured_baseline
        schema = {**SCHEMA, "properties": {"rows": {**SCHEMA["properties"]["rows"],
                                                   "minItems": len(docs), "maxItems": len(docs)}}}
        content = self.chat_json(prompt, inputs, schema if structured else "json", min(1500, len(docs) * 145 + 80))
        if isinstance(content, dict) and isinstance(content.get("rows"), list):
            rows = content["rows"]
        elif not constrained and isinstance(content, list):
            rows = content
        elif not constrained and isinstance(content, dict) and "id" in content:
            rows = [content]
        else:
            raise ValueError("Ollama 未返回 rows 数组")
        return [{**row, "id": ids[str(row["id"])]}
                for row in rows if isinstance(row, dict) and str(row.get("id")) in ids]

    def chat_json(self, prompt, inputs, output_format, limit):
        body = {"model": self.model, "stream": False, "think": False, "keep_alive": "15m",
                "format": output_format,
                "options": {"temperature": 0, "seed": 26, "presence_penalty": 0, "num_ctx": 4096, "num_predict": limit},
                "messages": [{"role": "system", "content": prompt},
                             {"role": "user", "content": json.dumps(inputs, ensure_ascii=False)}]}
        request = Request(self.endpoint, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
        with self.opener.open(request, timeout=self.timeout) as response:
            result = json.loads(response.read(2_000_000))
        return json.loads(result["message"]["content"])


def locate(doc, quote):
    """Exact substring range, using zero-based Python character offsets."""
    if not quote or len(quote) > 320:
        return None
    for field in ("title", "text"):
        start = doc[field].find(quote)
        if start >= 0:
            return {"field": field, "start": start, "end": start + len(quote), "text": quote}
    return None


def verify(doc, row):
    """Reject missing evidence and clear unsupported fields before review."""
    if row["type"] == NEGATIVE:
        return empty(doc["id"]), ["negative_with_event_fields"] if row != empty(doc["id"]) else []
    row = dict(row)
    issues = []
    if not locate(doc, row["quote"]) or len(row["quote"].strip()) < 5:
        issues.append("missing_exact_evidence")
        row["quote"] = None
    for key in ("product", "version"):
        if row[key] and not locate(doc, row[key]):
            issues.append("unsupported_" + key)
            row[key] = None
    if row["channel"] == "weights" and not WEIGHTS.search(doc["title"] + " " + doc["text"]):
        issues.append("unsupported_channel")
        row["channel"] = None
    return row, issues


def identity_aliases(models):
    index = {}
    for model in models:
        for name in [model["model_id"], model["name"]]:
            index.setdefault(name.casefold(), set()).add(model["model_id"])
    aliases = sorted(index, key=lambda text: (-len(text), text))
    vendors = {model["model_id"]: model.get("vendor", "").casefold() for model in models}
    return index, aliases, vendors


def _normalized_url(link):
    parts = urlsplit(link)
    return urlunsplit((parts.scheme, parts.netloc.casefold(), parts.path.rstrip("/"), "", parts.fragment))


def _known_event(record, matching_ids, event_type, channel, known):
    data = record["data"]
    key = _normalized_url(record["source_url"])
    matches = []
    for event in known.get(record["source_id"], []):
        info = event["data"]
        if _normalized_url(event["source_url"]) != key or info.get("published_on") != data.get("published_on"):
            continue
        if (info["title"].casefold() == data["title"].casefold()
                or (info.get("locator") and info["locator"] == data.get("locator"))
                or (matching_ids and set(matching_ids) == set(info.get("model_ids", []))
                    and channel is None and A_TYPES.get(info["event_type"], info["event_type"]) == event_type)):
            matches.append(event["id"])
    return matches


def _infer_batch(docs, client, constrained):
    try:
        rows = client(docs, constrained=constrained)
    except (OSError, ValueError, KeyError, TypeError) as error:
        # Retry transport/format problems once, then retry each item separately.
        try:
            rows = client(docs, constrained=constrained)
        except (OSError, ValueError, KeyError, TypeError):
            if len(docs) > 1 and not isinstance(error, OSError):
                return {key: item for doc in docs
                        for key, item in _infer_batch([doc], client, constrained).items()}
            return {doc["id"]: (None, "llm_error:" + type(error).__name__) for doc in docs}
    by_id = {}
    duplicates = set()
    for row in rows:
        if isinstance(row, dict) and isinstance(row.get("id"), str):
            if row["id"] in by_id:
                duplicates.add(row["id"])
            by_id[row["id"]] = row
    output = {}
    for doc in docs:
        row_id = doc["id"]
        try:
            if row_id in duplicates:
                raise ValueError("duplicate")
            validate_row(by_id.get(row_id))
            output[row_id] = by_id[row_id], None
        except ValueError:
            if len(docs) > 1:
                output.update(_infer_batch([doc], client, constrained))
            else:
                output[row_id] = None, "invalid_llm_response"
    return output


def extract(snapshot, models, method="rules", *, client=None, batch_size=4):
    """Yield results in batches without altering A's source or formal event records."""
    if snapshot.get("schema_version") != 1 or not 1 <= batch_size <= 8:
        raise ValueError("需要 A 的 v1 快照，批大小范围为 1 至 8")
    if method not in {"rules", "llm", "hybrid"} or (method != "rules" and client is None):
        raise ValueError("LLM 与混合模式需要 Ollama 客户端")
    sources = {row["id"]: row for row in snapshot["sources"]}
    known = {}
    entries = []
    for row in snapshot["records"]:
        if row["kind"] == "release_event":
            known.setdefault(row["source_id"], []).append(row)
        elif row["kind"] == "source_entry":
            entries.append(row)
    index, aliases, vendors = identity_aliases(models)
    for start in range(0, len(entries), batch_size):
        batch = entries[start:start + batch_size]
        docs = {row["id"]: document(row) for row in batch}
        baseline = {key: rules(doc, aliases) for key, doc in docs.items()}
        inferred = {}
        if method != "rules":
            payload = []
            text_budget = min(6000, 6500 // len(docs))
            for doc in docs.values():
                if method == "hybrid" and HARD_NEG.search(doc["title"]):
                    continue
                item = {**doc, "text": doc["text"][:text_budget]}
                if method == "hybrid":
                    item["hint"] = baseline[doc["id"]]["type"]
                payload.append(item)
            if payload:
                inferred = _infer_batch(payload, client, method == "hybrid")
        for record in batch:
            key = record["id"]
            checked, error = inferred.get(key, (baseline[key], None))
            raw = checked
            issues = []
            if error:
                checked = empty(key)
                issues.append(error)
            if method == "hybrid" and not error:
                checked, validation = verify(docs[key], checked)
                issues.extend(validation)
            yield build_item(record, docs[key], sources.get(record["source_id"], {}), known,
                             index, vendors, checked, raw, method, issues)


def build_item(record, doc, source, known, aliases, vendors, row, raw, method, issues):
    quote = locate(doc, row["quote"])
    event_type = row["type"]
    product = row["product"]
    ids = aliases.get(product.casefold(), set()) if product else set()
    version = row["version"]
    if len(ids) != 1 or not locate(doc, product) or (version and version not in (product or "")):
        ids = set()
    if row["channel"] != "platform":
        owner = (source.get("owner") or "").casefold()
        ids = {identifier for identifier in ids if vendors[identifier] == owner}
    ids = sorted(ids)
    official = (source.get("kind", "").startswith("official")
                and is_public_https(record["source_url"]))
    matches = _known_event(record, ids, event_type, row["channel"], known) if event_type != NEGATIVE else []
    if not official and event_type != NEGATIVE:
        issues.append("nonofficial_source")
    if event_type != NEGATIVE and quote is None and "missing_exact_evidence" not in issues:
        issues.append("missing_exact_evidence")
    if not doc["text"] and not RELEASE_VERB.search(doc["title"]):
        issues.append("title_only_requires_review")
    if len(matches) > 1:
        issues.append("multiple_known_events")
    confidence = "high" if quote and official and not issues and doc["text_kind"] == "body" else (
        "medium" if quote and official and not issues else "low")
    disposition = "needs_review" if (raw is None or "title_only_requires_review" in issues
                                     or (event_type != NEGATIVE and issues)) else (
        "irrelevant" if event_type == NEGATIVE else "known_event_update" if matches else "new_event")
    proposal = None
    if disposition in {"known_event_update", "new_event"}:
        proposal = {"action": "link" if matches else "create", "evidence_sha256": evidence_fingerprint(record)}
        if matches:
            proposal["release_event_id"] = matches[0]
        else:
            proposal["event"] = {"title": doc["title"], "summary": quote["text"],
                                 "event_type": event_type, "model_ids": ids}
    channel = row["channel"] or ("official_release" if event_type == "model_release" and official else None)
    effective = {}
    if event_type != NEGATIVE:
        for line in (doc["title"], doc["text"]):
            for match in EFFECTIVE_DATE.finditer(line):
                try:
                    day = date.fromisoformat(match[1]).isoformat()
                except ValueError:
                    continue
                effective[day] = locate(doc, match.group())
    effective_on = next(iter(effective)) if len(effective) == 1 else None
    return {
        "source_entry_id": record["id"], "source_id": record["source_id"], "source_url": record["source_url"],
        "observed_at": record["observed_at"], "published_on": record["data"].get("published_on"),
        "locator": record["data"].get("locator"), "vendor": source.get("owner"), "title": doc["title"],
        "event_type": event_type, "product": product, "model_ids": ids, "version": version,
        "release_channel": channel, "effective_on": effective_on, "summary": quote["text"] if quote else None,
        "evidence": {"claim": quote, "product": locate(doc, product), "version": locate(doc, version),
                     "effective_on": effective.get(effective_on)},
        "text_sha256": hashlib.sha256(doc["text"].encode("utf-8")).hexdigest(),
        "text_kind": doc["text_kind"], "method": method, "confidence": confidence if event_type != NEGATIVE else None,
        "status": "needs_review", "disposition": disposition, "issues": issues, "raw_prediction": raw,
        "existing_event_id": matches[0] if len(matches) == 1 else None, "review_proposal": proposal,
        "evidence_sha256": evidence_fingerprint(record),
    }
