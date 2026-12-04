import re
from collections import Counter
from datetime import date

from .store import evidence_fingerprint, is_public_https


def _binding_index(document, event_ids):
    if (not isinstance(document, dict) or document.get("schema_version") != 1
            or not isinstance(document.get("bindings"), list)):
        raise ValueError("证据关联文件应包含 schema_version=1 与 bindings 列表")
    index = {}
    fields = ("source_entry_id", "release_event_id", "source_url", "published_on",
              "reviewed_on", "evidence_sha256")
    for binding in document["bindings"]:
        if not isinstance(binding, dict) or any(
            not isinstance(binding.get(field), str) or not binding[field].strip()
            for field in fields
        ):
            raise ValueError("证据关联缺少必填字段")
        source_entry_id = binding["source_entry_id"]
        if source_entry_id in index:
            raise ValueError(f"原始条目重复关联：{source_entry_id}")
        if binding["release_event_id"] not in event_ids:
            raise ValueError(f"证据关联指向缺失的正式事件：{binding['release_event_id']}")
        if not is_public_https(binding["source_url"]):
            raise ValueError(f"证据链接必须是 HTTPS：{source_entry_id}")
        if re.fullmatch(r"[a-f0-9]{64}", binding["evidence_sha256"]) is None:
            raise ValueError(f"证据校验值必须是 64 位十六进制：{source_entry_id}")
        for field in ("published_on", "reviewed_on"):
            if date.fromisoformat(binding[field]).isoformat() != binding[field]:
                raise ValueError(f"{field} 应使用 YYYY-MM-DD")
        index[source_entry_id] = binding
    return index


def build_review_queue(records, binding_document, *, pending_only=False, decisions=()):
    """Produce a review projection without mutating raw entries or confirmed events."""
    event_ids = {r["id"] for r in records if r["kind"] == "release_event"}
    bindings = _binding_index(binding_document, event_ids)
    current_decisions = {(row["source_entry_id"], row["evidence_sha256"]): row for row in decisions}
    previous_entries = {entry_id for entry_id, _ in current_decisions}
    counts = Counter(linked=0, needs_review=0)
    items = []
    for record in records:
        if record["kind"] != "source_entry":
            continue
        data = record["data"]
        evidence_hash = evidence_fingerprint(record)
        binding = bindings.get(record["id"])
        status = "needs_review"
        reason = "unreviewed"
        release_id = reviewed_on = None
        decision = current_decisions.get((record["id"], evidence_hash))
        if decision is not None:
            release_id = decision["release_event_id"]
            reviewed_on = decision["reviewed_on"]
            status = "excluded" if decision["action"] == "exclude" else "linked"
            reason = "manually_excluded" if status == "excluded" else "reviewed_evidence"
        elif record["id"] in previous_entries:
            reason = "evidence_changed"
        elif binding is not None:
            if (binding["source_url"] == record["source_url"]
                    and binding["published_on"] == data["published_on"]
                    and binding["evidence_sha256"] == evidence_hash):
                status = "linked"
                reason = "reviewed_evidence"
                release_id = binding["release_event_id"]
                reviewed_on = binding["reviewed_on"]
            else:
                reason = "evidence_changed"
        counts[status] += 1
        if pending_only and status != "needs_review":
            continue
        items.append({
            "source_entry_id": record["id"], "source_id": record["source_id"],
            "source_url": record["source_url"], "published_on": data["published_on"],
            "observed_at": record["observed_at"], "title": data["title"],
            "excerpt": data["excerpt"], "locator": data.get("locator"),
            "evidence_sha256": evidence_hash,
            "status": status, "reason": reason, "release_event_id": release_id,
            "reviewed_on": reviewed_on,
        })
        if decision is not None:
            items[-1].update({key: decision[key] for key in ("action", "review_note", "reviewed_at")})
    items.sort(key=lambda item: (item["source_id"], item["source_entry_id"]))
    items.sort(key=lambda item: item["published_on"] or "", reverse=True)
    return {
        "schema_version": 1,
        "scope": "pending_only" if pending_only else "all",
        "counts": dict(counts),
        "items": items,
    }
