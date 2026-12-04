import hashlib
import json
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from .store import canonical_json, observation_time, stable_id


DIMENSIONS = ("market", "region", "deployment", "tier", "offer", "mode", "modality",
              "input_modality", "output_modality", "input_min_tokens", "input_max_tokens",
              "input_min_inclusive", "input_max_inclusive", "context_min_tokens", "context_max_tokens",
              "context_min_inclusive", "context_max_inclusive", "seat_basis")
PRICE_KINDS = {"api_price", "subscription"}


def offer_id(source_id, quote):
    data = quote.data
    product = ((data["model_id"], data["price_unit"]) if quote.kind == "api_price"
               else (data["provider"], data["plan"], data["billing_period"]))
    conditions = data["conditions"]
    return stable_id("pricing_offer", canonical_json((source_id, quote.kind, product, data["currency"],
                     data["channel"], {key: conditions[key] for key in DIMENSIONS if key in conditions})))


def amounts(data, kind):
    if kind == "api_price":
        values = dict(data["meter"])
        field = "cache_storage_per_million_token_hour"
        if data["conditions"].get(field) is not None:
            values[field] = data["conditions"][field]
        return values
    return {"price": data.get("price")}


def amount_changes(old, new):
    result = {}
    for key in sorted(old.keys() | new.keys()):
        before, after = old.get(key), new.get(key)
        if before == after:
            continue
        absolute = None if before is None or after is None else Decimal(str(after)) - Decimal(str(before))
        percent = None if absolute is None or not before else absolute / Decimal(str(before)) * 100
        result[key] = {"old": before, "new": after,
                       "absolute": float(absolute) if absolute is not None else None,
                       "percent": float(percent) if percent is not None else None}
    return result


def validate_quote(quote, observed_on):
    data = quote.data
    values = amounts(data, quote.kind)
    if any(type(value) not in (int, float) or not Decimal(str(value)).is_finite() or value < 0
           for value in values.values()):
        return "amount_unavailable"
    required = {"uncached_input", "output"} if quote.kind == "api_price" else {"price"}
    if not required.issubset(values):
        return "required_amount_unavailable"
    start = data["conditions"].get("effective_from")
    end = data["conditions"].get("effective_through")
    try:
        if any(value and date.fromisoformat(value).isoformat() != value for value in (start, end)):
            return "invalid_effective_date"
    except (TypeError, ValueError):
        return "invalid_effective_date"
    if end and end < (start or observed_on):
        return "expired_or_invalid_window"
    return None


def prices_as_of(records, day, *, include_history=False):
    """Select one effective monitored version per offer while preserving seed fallback."""
    monitored = defaultdict(list)
    legacy = []
    for row in records:
        if row["kind"] not in PRICE_KINDS:
            continue
        marker = row.get("price_monitor")
        if marker and "offer_id" in marker:
            monitored[marker["offer_id"]].append(row)
        else:
            legacy.append(row)
    if include_history:
        return [*legacy, *(row for rows in monitored.values() for row in rows)], []

    def fallback_key(row):
        data = row["data"]
        identity = (data["model_id"] if row["kind"] == "api_price"
                    else (data["plan"].casefold(), data["billing_period"]))
        return row["kind"], row["source_id"], identity, data["currency"]

    current, upcoming, covered = [], [], set()
    for rows in monitored.values():
        versions = sorted(rows, key=lambda row: (row["price_monitor"]["active_from"], row["observed_at"],
                           bool(row["data"]["conditions"].get("effective_from")), row["id"]))
        eligible = [r for r in versions if r["price_monitor"]["active_from"] <= day]
        if eligible:
            latest = eligible[-1]
            covered.add(fallback_key(latest))
            end = latest["data"]["conditions"].get("effective_through")
            if not end or day <= end:
                current.append(latest)
        scheduled = {r["price_monitor"]["active_from"]: r for r in versions
                     if r["price_monitor"]["active_from"] > day and r["data"]["conditions"].get("effective_from")}
        upcoming.extend(scheduled.values())
    return [row for row in legacy if fallback_key(row) not in covered] + current, upcoming


def last_run(store, source, *, successful=False):
    query = "SELECT id, started_at, finished_at, payload FROM pricing_runs WHERE source_id=?"
    if successful:
        query += " AND status='ok'"
    row = store.db.execute(query + " ORDER BY id DESC LIMIT 1", (source,)).fetchone()
    return run_payload(row) if row else None


def run_payload(row):
    return {"run_id": row[0], "started_at": row[1], "finished_at": row[2], **json.loads(row[3])}


def pricing_runs(store, limit, source=None):
    args = (source, limit) if source else (limit,)
    where = "WHERE source_id=?" if source else ""
    rows = store.db.execute(
        f"""SELECT r.id,r.started_at,r.finished_at,r.payload,
            (SELECT p.finished_at FROM pricing_runs p WHERE p.source_id=r.source_id AND p.id<=r.id AND p.status='ok'
             ORDER BY p.id DESC LIMIT 1)
            FROM pricing_runs r {where} ORDER BY r.id DESC LIMIT ?""", args)
    return [{**run_payload(row), "last_success_at": row[4]} for row in rows]


def log_run(store, started_at, result):
    end = datetime.now(timezone.utc).isoformat(timespec="microseconds")
    entry = store.db.execute(
        "INSERT INTO pricing_runs (source_id,started_at,finished_at,status,payload) VALUES (?,?,?,?,?)",
        (result["source_id"], started_at, end, result["status"], canonical_json(result)))
    return {**result, "run_id": entry.lastrowid, "finished_at": end}


def review_items(store, source=None, limit=100):
    args = (source, limit) if source else (limit,)
    where = "AND source_id=?" if source else ""
    rows = store.db.execute(
        f"""SELECT id, source_id, first_observed_at, last_observed_at, payload FROM pricing_review
            WHERE resolved_at IS NULL {where} ORDER BY last_observed_at DESC, id LIMIT ?""", args)
    return [{"id": key, "source_id": name, "first_observed_at": first, "last_observed_at": last,
             **json.loads(payload)} for key, name, first, last, payload in rows]


def push_review(store, source, observed, identity, reason, data, locator):
    key = stable_id("price_review", canonical_json((source, identity, reason)))
    payload = {"status": "needs_review", "offer_id": identity, "reason": reason, "candidate": data,
               "locator": locator}
    store.db.execute(
        """INSERT INTO pricing_review (id,source_id,first_observed_at,last_observed_at,payload)
           VALUES (?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
           last_observed_at=excluded.last_observed_at, resolved_at=NULL, payload=excluded.payload""",
        (key, source, observed, observed, canonical_json(payload)),
    )
    return key


def previous_quote(store, identity, day):
    return store.db.execute(
        """SELECT p.record_id, p.digest, r.payload FROM pricing_versions p JOIN records r
           ON r.id=p.record_id WHERE p.offer_id=? AND p.active_from<=?
           ORDER BY p.active_from DESC,p.seq DESC LIMIT 1""", (identity, day)).fetchone()


def current_slot(store, identity, declared):
    return store.db.execute(
        """SELECT p.record_id,p.digest,r.payload FROM pricing_versions p JOIN records r
           ON r.id=p.record_id WHERE p.offer_id=? AND p.declared_from=?
           ORDER BY p.seq DESC LIMIT 1""", (identity, declared)).fetchone()


def repeated_after_effective_date(previous_data, current):
    known, incoming = previous_data["conditions"], current["conditions"]
    if not known.get("effective_from") or incoming.get("effective_from"):
        return False
    strip_start = {key: value for key, value in known.items() if key not in {"effective_from", "effective_timezone"}}
    return {**previous_data, "conditions": strip_start} == current


def accept_quote(store, source, observed, observed_on, identity, quote):
    data = quote.data
    conditions = data["conditions"]
    declared = conditions.get("effective_from") or ""
    day = declared or observed_on
    digest = hashlib.sha256(canonical_json(data).encode()).hexdigest()
    slot = current_slot(store, identity, declared)
    prev = previous_quote(store, identity, day)
    if slot and slot[1] == digest and (conditions.get("effective_through") or declared or not prev or prev[1] == digest):
        return "unchanged"
    if prev and prev[1] == digest:
        return "unchanged"
    if prev and repeated_after_effective_date(json.loads(prev[2])["data"], data):
        return "unchanged"
    comparison = slot if declared and slot else prev or slot
    if comparison:
        old = json.loads(comparison[2])
        old_numbers = amounts(old["data"], quote.kind)
        new_numbers = amounts(data, quote.kind)
        if old_numbers.keys() - new_numbers.keys():
            return "previous_meter_disappeared"
    version_id = stable_id("price_version", canonical_json((identity, digest, day,
                           (slot or comparison or [None])[0])))
    row = {"id": version_id, "kind": quote.kind, "source_id": source["id"], "source_url": source["url"],
           "observed_at": observed, "data": data,
           "price_monitor": {"offer_id": identity, "active_from": day,
                             "observed_on": observed_on,
                             "effective_date_basis": "publisher" if declared else "first_observed",
                             "source_locator": quote.locator}}
    store._upsert(row)
    store.db.execute(
        "INSERT INTO pricing_versions (offer_id,record_id,source_id,declared_from,active_from,digest) VALUES (?,?,?,?,?,?)",
        (identity, version_id, source["id"], declared, day, digest))
    if comparison:
        changes = amount_changes(old_numbers, new_numbers)
        store._upsert({
            "id": stable_id("price_change", version_id), "kind": "price_change",
            "source_id": source["id"], "source_url": source["url"], "observed_at": observed,
            "data": {"offer_id": identity, "previous_price_id": comparison[0], "new_price_id": version_id,
                     "product": data.get("model_id") or data["plan"], "price_kind": quote.kind,
                     "currency": data["currency"], "channel": data["channel"], "active_from": day,
                     "effective_from": conditions.get("effective_from"), "changes": changes,
                     "change_type": "amount_changed" if changes else "terms_changed"},
        })
    return "changed" if comparison else "created"


def import_price_quotes(store, source, observed, quotes, body_digest):
    observed_on = observation_time(observed).astimezone(timezone(timedelta(hours=8))).date().isoformat()
    by_window = defaultdict(list)
    for quote in quotes:
        identity = offer_id(source["id"], quote)
        by_window[identity, quote.data["conditions"].get("effective_from") or ""].append(quote)
    if not by_window:
        raise ValueError("未找到来源对应的公开报价")
    counts = Counter(created=0, unchanged=0, changed=0, needs_review=0)
    accepted = set()
    pending = set()
    with store.db:
        store.db.execute("BEGIN IMMEDIATE")
        last = last_run(store, source["id"])
        if last and observation_time(last["started_at"]) >= observation_time(observed):
            return {"source_id": source["id"], "status": "superseded"}
        store._save_source(source)
        for (identity, _), variants in sorted(by_window.items(), key=lambda item: item[0]):
            quote = variants[0]
            conflicting = len({canonical_json(q.data) for q in variants}) > 1
            reason = (quote.review_reason or ("conflicting_quotes" if conflicting else None)
                      or validate_quote(quote, observed_on))
            if not reason:
                result = accept_quote(store, source, observed, observed_on, identity, quote)
                if result == "previous_meter_disappeared":
                    reason = result
                else:
                    counts[result] += 1
                    accepted.add(identity)
            if reason:
                evidence = {"kind": quote.kind, "data": quote.data}
                if conflicting:
                    evidence["alternatives"] = [q.data for q in variants[1:]]
                pending.add(push_review(store, source["id"], observed, identity, reason, evidence, quote.locator))
                counts["needs_review"] += 1
        if accepted:
            present = {identity for identity, _ in by_window}
            known = store.db.execute(
                "SELECT DISTINCT offer_id FROM pricing_versions WHERE source_id=?", (source["id"],))
            for (identity,) in known:
                if identity in present:
                    continue
                old = previous_quote(store, identity, "9999-12-31")
                row = json.loads(old[2])
                end = row["data"]["conditions"].get("effective_through")
                if end and end < observed_on:
                    continue
                pending.add(push_review(store, source["id"], observed, identity, "missing_from_source",
                                        {"kind": row["kind"], "data": row["data"]}, row["source_url"]))
                counts["needs_review"] += 1
            # Close earlier reviews when the same offer can again be parsed with confidence.
            rows = store.db.execute(
                "SELECT id,payload FROM pricing_review WHERE source_id=? AND resolved_at IS NULL", (source["id"],))
            for key, payload in rows:
                if key not in pending and json.loads(payload)["offer_id"] in accepted:
                    store.db.execute("UPDATE pricing_review SET resolved_at=? WHERE id=?", (observed, key))
        status = "ok" if accepted else "needs_review"
        result = log_run(store, observed, {"source_id": source["id"], "status": status,
                                          "source_url": source["url"], "sha256": body_digest, **counts})
    return result
