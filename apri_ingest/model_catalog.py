import json
import re
from datetime import datetime, timezone

from .model_identity import ModelMatcher, catalog_model, dimension_conflict, explicit_conflict, needs_api_version, observations_for
from .model_identity import text, vendor_key
from .store import ReviewConflict, canonical_json, is_public_https


REVIEW_ACTIONS = {"confirm", "merge", "reject", "set_alias", "remove_alias"}
DISCOVERY_KINDS = {"source_entry", "release_event", "benchmark_result", "api_price"}


def has_registry(store):
    return store.db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='confirmed_models'"
    ).fetchone() is not None


def stored_catalog(store, base):
    if not has_registry(store):
        return {**base, "models": [catalog_model(model) for model in base["models"]]}
    models = {row["model_id"]: row for row in base["models"]}
    for key, raw in store.db.execute("SELECT model_id,payload FROM confirmed_models ORDER BY model_id"):
        # A later reviewed team catalog takes precedence over a local record for that ID.
        models.setdefault(key, json.loads(raw))
    decisions = dict(base.get("model_decisions", {}))
    for candidate_id, revision, raw in store.db.execute(
            "SELECT candidate_id,revision,payload FROM model_review_decisions"):
        decisions[candidate_id] = {**json.loads(raw), "revision": revision}
    return {**base, "models": [catalog_model(model) for model in models.values()], "model_decisions": decisions}


def discovery_snapshot(snapshot, matcher, *, source_id=None, candidate_id=None, suggestions=True):
    sources = {row["id"]: row for row in snapshot["sources"]}
    grouped = {}
    for row in snapshot["records"]:
        if row["kind"] not in DISCOVERY_KINDS or (source_id and row["source_id"] != source_id):
            continue
        for identity in observations_for(row, sources.get(row["source_id"], {})):
            key = identity.candidate_id
            if candidate_id and candidate_id != key:
                continue
            if key not in grouped:
                grouped[key] = {
                    "observation": identity, **matcher.resolve(identity),
                    "revision": matcher.decisions.get(key, {}).get("revision", 0),
                    "first_observed_at": row["observed_at"], "observed_at": row["observed_at"],
                    "evidence_count": 0, "evidence": [],
                }
            entry = grouped[key]
            entry["first_observed_at"] = min(entry["first_observed_at"], row["observed_at"])
            entry["observed_at"] = max(entry["observed_at"], row["observed_at"])
            entry["evidence_count"] += 1
            evidence = {"record_id": row["id"], "kind": row["kind"], "source_url": row["source_url"],
                        "observed_at": row["observed_at"]}
            if row["data"].get("harness"):
                evidence["harness"] = row["data"]["harness"]
            entry["evidence"].append(evidence)
            entry["evidence"] = sorted(entry["evidence"],
                                       key=lambda e: (e["observed_at"], e["record_id"]), reverse=True)[:5]
    result = []
    for entry in grouped.values():
        item = entry.pop("observation")
        result.append({**item.public(), **entry, "suggestions": matcher.suggestions(item)
                       if suggestions and entry["status"] == "needs_review" else []})
    return sorted(result, key=lambda row: (row["observed_at"], row["candidate_id"]), reverse=True)


def model_review_history(store, candidate_id=None, *, limit=50):
    if not has_registry(store):
        return []
    base = "SELECT id,candidate_id,reviewed_at,payload FROM model_review_history"
    where = " WHERE candidate_id=?" if candidate_id else ""
    params = (candidate_id, limit) if candidate_id else (limit,)
    return [{"id": event_id, "candidate_id": candidate, "reviewed_at": reviewed_at, **json.loads(raw)}
            for event_id, candidate, reviewed_at, raw in store.db.execute(
                base + where + " ORDER BY id DESC LIMIT ?", params)]


def _new_model(candidate, model_id, name, vendor, weights):
    if not isinstance(model_id, str) or not re.fullmatch(r"[a-z0-9][a-z0-9._-]{1,100}", model_id):
        raise ValueError("请填写稳定的模型 ID，只能使用小写字母、数字、点、下划线和连字符")
    name = text(name) or candidate["name"]
    vendor = text(vendor) or candidate["vendor"]
    if not vendor:
        raise ValueError("候选缺少开发厂商，请核对后填写")
    if candidate["vendor"] and vendor_key(vendor) != candidate["vendor"]:
        raise ValueError("目录厂商与候选证据冲突")
    if dimension_conflict(candidate["name"], name):
        raise ValueError("候选的型号、版本、规模或预览标记与所填模型冲突")
    weights = weights or {"status": "unverified", "license": None,
                          "source_url": candidate["evidence"][0]["source_url"]}
    if (not isinstance(weights, dict) or weights.get("status") not in {"unverified", "open_weights", "closed_weights"}
            or not isinstance(weights.get("source_url"), str) or not is_public_https(weights["source_url"])
            or (weights["status"] == "open_weights" and not text(weights.get("license")))):
        raise ValueError("权重记录需要有效状态、官方证据，开放权重还需许可证")
    weights = {**weights, "license": weights.get("license")}
    entry = {"model_id": model_id, "name": name, "vendor": vendor,
             "version": candidate["version"], "weights": weights}
    if candidate["model_stage"]:
        entry["model_stage"] = candidate["model_stage"]
    if candidate["api_model_id"] and candidate["api_scope"] and candidate["api_evidence"] == "official":
        entry["api"] = [{"source_id": candidate["api_scope"], "name": candidate["api_model_id"],
                         "version": candidate["explicit_version"]}]
    return entry


def save_model_review(store, base, candidate_id, action, reason, revision, *, target_model_id=None,
                      model_id=None, name=None, vendor=None, weights=None):
    from .selection import model_indexes

    if action not in REVIEW_ACTIONS or not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 500:
        raise ValueError("审核操作无效，或理由不是 1 至 500 个字符")
    if type(revision) is not int or revision < 0:
        raise ValueError("审核需要候选的 revision")
    if target_model_id is not None and not isinstance(target_model_id, str):
        raise ValueError("目标模型 ID 无效")
    details = {"action": action, "reason": reason.strip(), "target_model_id": target_model_id,
               "model_id": model_id, "name": name, "vendor": vendor, "weights": weights}
    with store.db:
        store.db.execute("BEGIN IMMEDIATE")
        effective = stored_catalog(store, base)
        indexes = model_indexes(effective)
        matcher = ModelMatcher(effective, indexes)
        before = matcher.decisions.get(candidate_id)
        if before and before.get("request") == details:
            return {"candidate_id": candidate_id, **before}
        if revision != (before or {}).get("revision", 0):
            raise ReviewConflict("候选审核状态已更新，请刷新后再处理")
        candidates = discovery_snapshot(store.export(), matcher, candidate_id=candidate_id, suggestions=False)
        if not candidates:
            raise LookupError("候选已经离开当前来源记录，请在审核历史核对")
        candidate = candidates[0]
        official = candidate["model_id"] if candidate["method"] == "official_id" else None
        if (action in {"confirm", "merge", "set_alias"} and candidate["api_evidence"] == "official"
                and needs_api_version(candidate["api_model_id"]) and not candidate["explicit_version"]):
            raise ValueError("此 API ID 会随时间指向不同版本，请先核对来源提供的实际模型版本")
        new_model = None
        if action == "confirm":
            if candidate["status"] == "matched":
                raise ValueError("此候选已经有确定的目录关联")
            new_model = _new_model(candidate, model_id, name, vendor, weights)
            target = new_model["model_id"]
            if target in matcher.models:
                raise ReviewConflict("模型 ID 已存在，可审核合并或指定不同 ID")
            model_indexes({**effective, "models": [*effective["models"], new_model]})
            store.db.execute("INSERT INTO confirmed_models VALUES (?,?)", (target, canonical_json(new_model)))
            status = "confirmed"
        elif action in {"merge", "set_alias"}:
            target = target_model_id
            model = matcher.models.get(target)
            if model is None:
                raise ValueError("目标必须是目录中的已有模型")
            if official and target != official:
                raise ReviewConflict("目标与已验证的官方模型 ID 冲突")
            if candidate["vendor"] and candidate["vendor"] != vendor_key(model["vendor"]):
                raise ValueError("候选厂商与目标厂商冲突")
            if (dimension_conflict(candidate["name"], model["name"])
                    or explicit_conflict(candidate["explicit_version"], candidate["model_stage"], model)):
                raise ValueError("候选的型号、版本、规模或预览标记与目标冲突")
            status = "merged"
        else:
            if official:
                raise ReviewConflict("此候选仍有已验证的官方模型 ID")
            target = None
            status = "rejected" if action == "reject" else "unlinked"
        when = datetime.now(timezone.utc).isoformat(timespec="microseconds")
        decision = {"status": status, "target_model_id": target, "request": details,
                    "reviewed_at": when, "evidence": candidate["evidence"]}
        version = revision + 1
        store.db.execute(
            """INSERT INTO model_review_decisions VALUES (?,?,?)
               ON CONFLICT(candidate_id) DO UPDATE SET revision=excluded.revision,payload=excluded.payload""",
            (candidate_id, version, canonical_json(decision)))
        after = {**decision, "revision": version}
        audit = {"action": action, "reason": reason.strip(), "before": before, "after": after,
                 "candidate": candidate, "confirmed_model": new_model}
        store.db.execute("INSERT INTO model_review_history (candidate_id,reviewed_at,payload) VALUES (?,?,?)",
                         (candidate_id, when, canonical_json(audit)))
    return {"candidate_id": candidate_id, **after}
