import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from difflib import SequenceMatcher

from .store import canonical_json, stable_id


VENDORS = {
    "openai": ("open ai",),
    "anthropic": (),
    "google": ("google deepmind", "deepmind", "google gemini"),
    "deepseek": ("deep seek", "deepseek ai"),
    "moonshot ai": ("moonshot", "kimi", "moonshotai", "月之暗面"),
    "z.ai": ("zai", "z-ai", "zhipu", "zhipu ai", "z.ai (zhipu ai)", "智谱"),
    "alibaba cloud": ("alibaba", "qwen", "qwen team", "aliyun", "百炼"),
    "xai": ("x.ai", "x-ai"),
    "meta": ("meta ai",),
}
VENDOR_INDEX = {value: vendor for vendor, aliases in VENDORS.items() for value in (vendor, *aliases)}
API_SCOPES = {
    "openai_api_changelog": "openai_pricing", "openai_news": "openai_pricing",
    "anthropic_platform": "claude_pricing", "anthropic_news": "claude_pricing",
    "google_api": "google_pricing", "deepseek_updates": "deepseek_pricing",
    "deepseek_usd_pricing": "deepseek_pricing", "zhipu_platform": "zhipu_pricing",
    "bailian_releases": "bailian_pricing",
}
API_SOURCES = {"openai_pricing", "claude_pricing", "google_pricing", "deepseek_pricing",
               "kimi_pricing", "kimi_k31_pricing", "zhipu_pricing", "bailian_pricing"}
API_OWNERS = {"openai_pricing": "openai", "claude_pricing": "anthropic", "google_pricing": "google",
              "deepseek_pricing": "deepseek", "kimi_pricing": "moonshot ai", "kimi_k31_pricing": "moonshot ai",
              "zhipu_pricing": "z.ai", "bailian_pricing": "alibaba cloud"}
ROLLING_API_IDS = {"deepseek-chat", "deepseek-reasoner", "deepseek-flash", "deepseek-v4-pro"}
IDENTIFIER = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{1,127}")
EFFORTS = r"none|no[- ]thinking|non[- ]thinking|minimal|low|medium|high|xhigh|xxhigh|max|promax|ultra|\d+k"
EFFORT_LABEL = re.compile(rf"\s*\(({EFFORTS})(?:\s*,\s*(\d{{4,8}}))?\)\s*$", re.I)
EFFORT_SUFFIX = re.compile(rf"(?:_|\s+)({EFFORTS})\s*$", re.I)
MODELS = {
    "openai": r"(?:gpt[- ]?(?:\d+(?:\.\d+)*[oa]?|live[- ]\d+(?:\.\d+)*)|o[134](?!\w))",
    "anthropic": r"claude[- ](?:opus|sonnet|haiku|fable|mythos)[- ]\d+(?:(?:\.|-)\d+)*",
    "google": r"(?:gemini|genie|veo|imagen)[- ](?:[a-z]+[- ])?\d+(?:\.\d+)*",
    "deepseek": r"deepseek[- ](?:v?\d+(?:\.\d+)*|r\d+|chat|reasoner|flash)",
    "moonshot ai": r"(?:kimi[- ]k\d+(?:\.\d+)*|moonshot-v\d+)",
    "z.ai": r"(?:glm[- ](?:\d+(?:\.\d+)*|(?:asr|tts)[- ]\w+)|cogvideox[- ]\d+)",
    "alibaba cloud": r"qwen[- ]?\d+(?:\.\d+)*",
}
MODEL_TAIL = (r"(?:-[a-z0-9.]+|[ ](?:astra|sol|terra|luna|opus|sonnet|haiku|fable|mythos|"
              r"neon|carbon|argon|hydrogen|pro|flash|flashx|lite|mini|nano|max|fast|highspeed|"
              r"turbo|vision|audio|code|coding|coder|thinking|preview|stable|beta|exp|\d+(?:\.\d+)?[bm]))*")
MODEL_MENTIONS = {vendor: re.compile(rf"(?<![A-Za-z0-9_.-]){pattern}{MODEL_TAIL}"
                                     r"(?![A-Za-z0-9_.-])", re.I) for vendor, pattern in MODELS.items()}
VARIANTS = {"pro", "flash", "flashx", "fast", "highspeed", "lite", "mini", "nano", "max", "astra",
            "sol", "terra", "luna", "neon", "carbon", "argon", "hydrogen", "opus", "sonnet", "haiku",
            "fable", "mythos", "turbo", "vision", "audio", "image", "coder", "code", "thinking", "instruct"}
STAGES = {"preview", "beta", "alpha", "rc", "experimental", "exp", "stable", "ga", "nightly"}
SIZE = re.compile(r"(?<![\d.])(?:\d+x)?\d+(?:\.\d+)?[bm]\b")
DEPLOYERS = {"together": "together ai", "togetherai": "together ai", "fireworks": "fireworks ai",
             "bedrock": "aws bedrock", "vertex": "google vertex ai", "vertexai": "google vertex ai",
             "openrouter": "openrouter", "azure": "azure openai", "deepinfra": "deepinfra",
             "baseten": "baseten", "groq": "groq", "siliconflow": "siliconflow"}


def text(value):
    return value.strip()[:180] if isinstance(value, str) and value.strip() else None


def vendor_key(value):
    key = text(value)
    return VENDOR_INDEX.get(key.casefold(), key.casefold()) if key else None


def search_name(name):
    name = unicodedata.normalize("NFKC", name).casefold().replace("×", "x")
    return " ".join(re.sub(r"[_\-\u2010-\u2015]+", " ", name).split())


def hints(name):
    key = search_name(name)
    words = set(re.findall(r"[a-z]+", key))
    numbers = re.findall(r"(?<![\d.])\d+(?:\.\d+)*(?![\d.])", SIZE.sub(" ", key))
    sizes = SIZE.findall(key)
    variants = sorted(words & VARIANTS)
    return tuple(numbers), tuple(sorted(sizes)), tuple(variants), tuple(sorted(words & STAGES))


def version_label(name):
    numbers, _, _, _ = hints(name)
    return "/".join(numbers) if numbers else None


def model_dimensions(name, version=None, stage=None):
    numbers, sizes, variants, stages = hints(name)
    family = re.match(r"[a-z]+", search_name(name))
    return {"family": family.group() if family else None, "version": version or ("/".join(numbers) if numbers else None),
            "sizes": list(sizes), "variants": list(variants),
            "lifecycle_tags": sorted(set(stages) | ({stage} if stage else set()))}


def catalog_model(model):
    identity = model_dimensions(model["name"], model.get("version"), model.get("model_stage"))
    return {**model, "identity": {"vendor": vendor_key(model["vendor"]), **identity}}


def split_effort(name, explicit=None):
    label = text(explicit)
    label = label.lower() if label else None
    match = EFFORT_LABEL.search(name)
    if match:
        effort = match[1].casefold()
        if label and effort != label:
            return name, label, True
        return (name[:match.start()].rstrip() + (" " + match[2] if match[2] else "")), label or effort, False
    match = EFFORT_SUFFIX.search(name)
    # A plain suffix such as "Max" is frequently a marketed model variant.
    if match and match[1].casefold() != "max" and (
            name[match.start():].startswith("_") or label == match[1].casefold()):
        return name[:match.start()].rstrip(), label or match[1].lower(), False
    if match and label == "max" and name[match.start():].startswith("_"):
        return name[:match.start()].rstrip(), label, False
    return name, label, False


def vendor_from_name(name):
    for vendor, matcher in MODEL_MENTIONS.items():
        if matcher.match(name):
            return vendor
    return None


def needs_api_version(api_id):
    return bool(api_id and (api_id.lower() in ROLLING_API_IDS or api_id.lower().endswith("-latest")))


def named_deployment(name):
    return DEPLOYERS.get(search_name(name).rsplit(" ", 1)[-1])


@dataclass(frozen=True)
class ModelObservation:
    source_id: str
    kind: str
    raw_name: str
    name: str
    vendor: str | None
    vendor_basis: str | None
    version: str | None
    explicit_version: str | None
    effort: str | None
    api_model_id: str | None
    api_scope: str | None
    api_evidence: str | None
    deployment_provider: str | None
    publisher_model_id: str | None
    model_stage: str | None
    ambiguous: bool = False
    source_disambiguator: str | None = None

    @property
    def candidate_id(self):
        identity = (
            self.source_id, self.kind, self.raw_name, self.vendor, self.vendor_basis, self.explicit_version,
            self.effort, self.api_model_id, self.api_scope, self.api_evidence, self.deployment_provider,
            self.publisher_model_id, self.model_stage, self.ambiguous)
        if self.source_disambiguator:
            identity = (*identity, self.source_disambiguator)
        return stable_id("model_candidate", canonical_json(identity))

    def public(self):
        return {"candidate_id": self.candidate_id, **self.__dict__,
                **model_dimensions(self.name, self.version, self.model_stage)}


def observation(row, raw, *, owner=None, api_id=None, scope=None, version=None, vendor=None):
    raw = text(raw)
    if not raw:
        return None
    data = row["data"]
    kind = row["kind"]
    name, effort, conflicting = split_effort(raw, data.get("effort")) if kind == "benchmark_result" else (
        raw, None, False)
    stated_vendor = vendor_key(vendor or data.get("vendor"))
    inferred_vendor = vendor_from_name(name)
    owner = vendor_key(owner)
    known = "publisher_field" if stated_vendor else "official_source" if owner and (
        not inferred_vendor or inferred_vendor == owner) else "name_prefix" if inferred_vendor else None
    resolved_vendor = stated_vendor or (owner if known == "official_source" else inferred_vendor)
    deployment = text(data.get("deployment_provider") or data.get("api_provider"))
    explicit_provider = scope if api_id else None
    if kind == "benchmark_result":
        deployment = deployment or named_deployment(name)
    if deployment:
        deployment = DEPLOYERS.get(deployment.casefold(), vendor_key(deployment))
    if scope == "bailian_pricing" and inferred_vendor and inferred_vendor != owner:
        # Alibaba is the API operator when the price table hosts another developer's model.
        resolved_vendor, known = inferred_vendor, "name_prefix"
    if kind == "api_price" and data.get("channel") == "third_party_aggregator":
        prefix = raw.partition("/")[0]
        resolved_vendor, known = vendor_key(prefix), "aggregator_namespace"
        deployment, explicit_provider = "openrouter", "openrouter"
    evidence = None
    if api_id:
        evidence = "benchmark_claim" if kind == "benchmark_result" else "aggregator" if explicit_provider == "openrouter" else (
            "display_label" if kind == "api_price" and data.get("conditions", {}).get("source_model_label")
            else "official")
    stage = text(data.get("model_stage"))
    ambiguous = bool(data.get("model_identity_ambiguous"))
    return ModelObservation(row["source_id"], kind, raw, name, resolved_vendor, known,
                            text(version) or version_label(name), text(version), effort, api_id,
                            explicit_provider, evidence, deployment or (API_OWNERS.get(scope) if api_id else None),
                            text(data.get("source_model_id")) if kind == "benchmark_result" else None,
                            stage.casefold() if stage else None,
                            conflicting or ambiguous, (data.get("source_row_fingerprint") or row["id"]) if ambiguous else None)


def observations_for(row, source):
    data, kind, source_id = row["data"], row["kind"], row["source_id"]
    owner = source.get("owner")
    if kind == "benchmark_result":
        model = data.get("model")
        # benchmark_version is an evaluation edition, not a model revision.
        version = data.get("model_version") or data.get("source_model_version")
        item = observation(row, model, version=version, api_id=text(data.get("api_model_id")),
                           scope=text(data.get("api_scope")))
        return [item] if item else []
    if kind == "api_price":
        raw = text(data.get("model_id"))
        scope = API_SCOPES.get(source_id, source_id)
        api_id = raw if raw and (IDENTIFIER.fullmatch(raw) or data.get("channel") == "third_party_aggregator") else None
        item = observation(row, raw, owner=owner or API_OWNERS.get(scope), scope=scope, api_id=api_id,
                           version=data.get("conditions", {}).get("model_version"))
        return [item] if item else []
    if kind not in {"release_event", "source_entry"} or not (source.get("kind") or "").startswith("official"):
        return []
    vendor = vendor_key(data.get("vendor") or owner)
    scope = API_SCOPES.get(source_id)
    explicit = data.get("api_model_ids") or []
    if isinstance(explicit, str):
        explicit = [explicit]
    explicit_ids = {value for value in explicit if isinstance(value, str) and IDENTIFIER.fullmatch(value)}
    single = text(data.get("api_model_id"))
    if single and IDENTIFIER.fullmatch(single):
        explicit_ids.add(single)
    model_ids = [value for value in data.get("model_ids") or [] if text(value)]
    stable_version = text(data.get("model_version"))
    if kind == "release_event" and model_ids:
        explicit_ids.update(value for value in model_ids if scope and IDENTIFIER.fullmatch(value))
    title = text(data.get("title")) or ""
    excerpt = (data.get("excerpt") or "")[:400]
    if kind == "source_entry" and scope:
        if source_id == "bailian_releases" and IDENTIFIER.fullmatch(title):
            explicit_ids.add(title)
        for item in re.findall(r"""\bmodel\s*=\s*['"]([\w.-]+)['"]""", excerpt):
            if IDENTIFIER.fullmatch(item):
                explicit_ids.add(item)
    names = sorted(set(model_ids) | explicit_ids)
    if not names:
        if stable_version and vendor_from_name(stable_version):
            names.append(stable_version)
        matcher = MODEL_MENTIONS.get(vendor)
        if not names and matcher:
            names.extend(dict.fromkeys(m.group().strip(" -.,") for m in matcher.finditer(title)))
            if not names and source_id in {"anthropic_platform", "google_api", "deepseek_updates"}:
                names.extend(dict.fromkeys(m.group().strip(" -.,") for m in matcher.finditer(excerpt)))
    # A formal event's one explicit model version belongs to the model it actually names.
    version = stable_version if len(names) == 1 else None
    return [item for name in names[:12] if (item := observation(
        row, name, owner=owner, scope=scope, api_id=name if name in explicit_ids else None,
        version=version, vendor=data.get("vendor")))]


def dimension_conflict(name, reference):
    left_version, left_size, left_variants, left_stage = hints(name)
    right_version, right_size, right_variants, right_stage = hints(reference)
    left_pre = set(left_stage) - {"stable", "ga"}
    right_pre = set(right_stage) - {"stable", "ga"}
    return ((left_version and right_version and left_version != right_version)
            or (left_size and right_size and left_size != right_size)
            or (left_variants and right_variants and left_variants != right_variants)
            or bool(left_pre) != bool(right_pre))


def explicit_conflict(version, stage, model):
    if version:
        known = model.get("version") or model["name"]
        if search_name(version) != search_name(known):
            revision = version_label(version)
            if not revision or revision != version_label(known) or dimension_conflict(version, model["name"]):
                return True
    if stage and stage in STAGES:
        tags = set(hints(model["name"])[3])
        if model.get("model_stage") in STAGES:
            tags.add(model["model_stage"])
        expected_preview = bool(tags - {"stable", "ga"})
        return (stage not in {"stable", "ga"}) != expected_preview
    return False


class ModelMatcher:
    def __init__(self, catalog, indexes):
        self.models, self.aliases, self.api, _ = indexes
        self.decisions = catalog.get("model_decisions", {})
        self.names = defaultdict(set)
        self.by_vendor = defaultdict(list)
        self.versions = defaultdict(set)
        for model_id, model in self.models.items():
            vendor = vendor_key(model["vendor"])
            self.names[vendor, search_name(model["name"])].add(model_id)
            self.by_vendor[vendor].append(model)
            for alias in model.get("api", []):
                source, name, version = alias["source_id"], alias["name"], alias.get("version")
                self.versions[source, name].add(version)

    def result(self, item, model_id=None, method=None, reason=None):
        return {"candidate_id": item.candidate_id, "model_id": model_id, "method": method,
                "reason": reason, "status": "matched" if model_id else "needs_review",
                "model_version": item.version, "effort": item.effort,
                "deployment_provider": item.deployment_provider}

    def resolve(self, item):
        decision = self.decisions.get(item.candidate_id, {})
        if decision.get("status") == "rejected":
            return {**self.result(item, reason="reviewer_rejected"), "status": "rejected"}
        if item.api_scope and item.api_evidence in {"official", "display_label"}:
            if needs_api_version(item.api_model_id) and not item.explicit_version:
                return self.result(item, reason="official_id_has_unverified_version")
            key = item.api_scope, item.api_model_id, item.explicit_version
            model_id = self.api.get(key)
            if model_id:
                if decision.get("target_model_id") not in {None, model_id}:
                    return self.result(item, reason="official_id_conflicts_with_review")
                vendor = vendor_key(self.models[model_id]["vendor"])
                if item.vendor and item.vendor != vendor and item.vendor_basis in {"publisher_field", "name_prefix"}:
                    return self.result(item, reason="official_id_conflicts_with_vendor")
                if item.api_scope in API_OWNERS and item.deployment_provider != API_OWNERS[item.api_scope]:
                    return self.result(item, reason="official_id_conflicts_with_deployment")
                if explicit_conflict(None, item.model_stage, self.models[model_id]):
                    return self.result(item, reason="official_id_conflicts_with_model_stage")
                if item.api_evidence == "official":
                    return self.result(item, model_id, "official_id")
                if decision.get("status") != "unlinked" and not decision.get("target_model_id"):
                    return self.result(item, model_id, "catalog_alias")
            if self.versions.get(key[:2]) and decision.get("target_model_id") is None:
                return self.result(item, reason="official_id_has_unverified_version")
        if (target := decision.get("target_model_id")) in self.models:
            return self.result(item, target, "reviewed_alias")
        if item.ambiguous:
            return self.result(item, reason="ambiguous_source_identity")
        if decision.get("status") == "unlinked":
            return self.result(item, reason="alias_unlinked_by_reviewer")

        source = item.source_id
        key = source, item.raw_name, item.effort
        exact = self.aliases.get(key)
        if not exact and source.startswith("terminal_bench_"):
            exact = self.aliases.get(("terminal_bench_41", *key[1:]))
        if exact:
            vendor = vendor_key(self.models[exact]["vendor"])
            if item.vendor and item.vendor != vendor:
                return self.result(item, reason="alias_conflicts_with_vendor")
            if explicit_conflict(item.explicit_version, item.model_stage, self.models[exact]):
                return self.result(item, reason="alias_conflicts_with_model_version")
            if item.deployment_provider and item.deployment_provider not in {vendor, named_deployment(item.name)}:
                return self.result(item, reason="alias_has_unverified_deployment")
            return self.result(item, exact, "catalog_alias")

        if item.kind == "api_price" or item.api_model_id or item.deployment_provider:
            return self.result(item, reason="unregistered_api_deployment")
        if item.kind == "source_entry":
            return self.result(item, reason="announcement_mention_unverified")
        if not item.vendor or item.vendor_basis == "name_prefix" or not item.version:
            return self.result(item, reason="insufficient_identity_evidence")
        names = self.names.get((item.vendor, search_name(item.name)), set())
        if len(names) == 1:
            candidate = next(iter(names))
            if explicit_conflict(item.explicit_version, item.model_stage, self.models[candidate]):
                return self.result(item, reason="model_version_conflict")
            return self.result(item, candidate, "normalized_name")
        return self.result(item, reason="ambiguous_normalized_name" if names else "not_in_catalog")

    def suggestions(self, item):
        candidates = []
        for model in self.by_vendor.get(item.vendor, []):
            if explicit_conflict(item.explicit_version, item.model_stage, model) or dimension_conflict(item.name, model["name"]):
                continue
            score = SequenceMatcher(None, search_name(item.name), search_name(model["name"]), autojunk=False).ratio()
            if score >= 0.68:
                candidates.append({"model_id": model["model_id"], "name": model["name"],
                                   "method": "fuzzy", "similarity": round(score, 4)})
        return sorted(candidates, key=lambda row: (-row["similarity"], row["model_id"]))[:5]
