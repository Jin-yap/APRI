import hashlib
import json
import sqlite3
import zlib
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit


SCHEMA = """
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS sources (
    id TEXT PRIMARY KEY,
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS records (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    source_id TEXT NOT NULL REFERENCES sources(id),
    source_url TEXT NOT NULL,
    digest TEXT NOT NULL,
    payload TEXT NOT NULL,
    first_observed_at TEXT NOT NULL,
    last_observed_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS records_kind ON records(kind, id);
CREATE TABLE IF NOT EXISTS record_revisions (
    record_id TEXT NOT NULL REFERENCES records(id),
    digest TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    payload TEXT NOT NULL,
    PRIMARY KEY (record_id, digest)
);
CREATE TABLE IF NOT EXISTS fetch_state (
    source_id TEXT PRIMARY KEY REFERENCES sources(id),
    etag TEXT,
    last_modified TEXT
);
CREATE TABLE IF NOT EXISTS review_decisions (
    source_entry_id TEXT NOT NULL REFERENCES records(id),
    evidence_sha256 TEXT NOT NULL,
    release_event_id TEXT REFERENCES records(id),
    payload TEXT NOT NULL,
    PRIMARY KEY (source_entry_id, evidence_sha256)
);
CREATE TABLE IF NOT EXISTS crawl_history (
    id INTEGER PRIMARY KEY,
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL,
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS benchmark_runs (
    id INTEGER PRIMARY KEY,
    feed TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL,
    status TEXT NOT NULL,
    revision TEXT,
    payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS benchmark_runs_feed ON benchmark_runs(feed, id DESC);
CREATE TABLE IF NOT EXISTS benchmark_raw_blobs (
    digest TEXT PRIMARY KEY,
    body_zlib BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS benchmark_run_files (
    run_id INTEGER NOT NULL REFERENCES benchmark_runs(id),
    url TEXT NOT NULL,
    digest TEXT NOT NULL REFERENCES benchmark_raw_blobs(digest),
    PRIMARY KEY (run_id, url)
);
CREATE TABLE IF NOT EXISTS benchmark_members (
    record_id TEXT PRIMARY KEY REFERENCES records(id),
    feed TEXT NOT NULL,
    last_run_id INTEGER NOT NULL REFERENCES benchmark_runs(id),
    inactive_run_id INTEGER REFERENCES benchmark_runs(id)
);
CREATE INDEX IF NOT EXISTS benchmark_members_feed ON benchmark_members(feed);
CREATE TABLE IF NOT EXISTS benchmark_changes (
    run_id INTEGER NOT NULL REFERENCES benchmark_runs(id),
    record_id TEXT NOT NULL REFERENCES records(id),
    change TEXT NOT NULL,
    PRIMARY KEY (run_id, record_id)
);
CREATE TABLE IF NOT EXISTS pricing_runs (
    id INTEGER PRIMARY KEY,
    source_id TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL,
    status TEXT NOT NULL,
    payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS pricing_runs_source ON pricing_runs(source_id, id DESC);
CREATE TABLE IF NOT EXISTS pricing_versions (
    seq INTEGER PRIMARY KEY,
    offer_id TEXT NOT NULL,
    record_id TEXT UNIQUE NOT NULL REFERENCES records(id),
    source_id TEXT NOT NULL REFERENCES sources(id),
    declared_from TEXT NOT NULL,
    active_from TEXT NOT NULL,
    digest TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS pricing_timeline ON pricing_versions(offer_id, active_from, seq);
CREATE INDEX IF NOT EXISTS pricing_source ON pricing_versions(source_id, offer_id, seq);
CREATE TABLE IF NOT EXISTS pricing_review (
    id TEXT PRIMARY KEY,
    source_id TEXT NOT NULL,
    first_observed_at TEXT NOT NULL,
    last_observed_at TEXT NOT NULL,
    resolved_at TEXT,
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS confirmed_models (
    model_id TEXT PRIMARY KEY,
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS model_review_decisions (
    candidate_id TEXT PRIMARY KEY,
    revision INTEGER NOT NULL,
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS model_review_history (
    id INTEGER PRIMARY KEY,
    candidate_id TEXT NOT NULL,
    reviewed_at TEXT NOT NULL,
    payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS model_review_candidate_history ON model_review_history(candidate_id, id DESC);
"""

KINDS = {
    "release_event": {"vendor", "event_type", "title", "summary", "published_on"},
    "source_entry": {"title", "excerpt", "published_on"},
    "benchmark_result": {"model", "benchmark", "score", "evaluated_on", "effort"},
    "api_price": {"model_id", "currency", "price_unit", "meter", "conditions"},
    "subscription": {"provider", "plan", "currency", "billing_period", "conditions"},
    "price_change": {"offer_id", "previous_price_id", "new_price_id", "currency", "changes"},
    "agent_config": {"tool", "setting", "conditions"},
}


def canonical_json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False)


def evidence_fingerprint(record):
    data = record["data"]
    evidence = {
        "source_url": record["source_url"], "published_on": data["published_on"],
        "title": data["title"], "excerpt": data["excerpt"], "locator": data.get("locator"),
    }
    return hashlib.sha256(canonical_json(evidence).encode("utf-8")).hexdigest()


class ReviewConflict(ValueError):
    pass


def is_public_https(url):
    parsed = urlsplit(url)
    return (parsed.scheme == "https" and bool(parsed.hostname)
            and parsed.port in (None, 443) and not parsed.username and not parsed.password)


def stable_id(source_id, identity):
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]
    return f"{source_id}:{digest}"


def observation_time(value):
    moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if moment.tzinfo is None:
        if len(value) != 10:
            raise ValueError("完整的观测时间应带时区")
        moment = moment.replace(tzinfo=timezone(timedelta(hours=8)))
    return moment


def validate_record(record):
    for field in ("id", "kind", "source_id", "source_url", "observed_at"):
        if not isinstance(record.get(field), str) or not record[field].strip():
            raise ValueError(f"记录字段缺失：{field}")
    if not is_public_https(record["source_url"]):
        raise ValueError("来源链接必须是无认证信息的 HTTPS 地址")
    observation_time(record["observed_at"])
    fields = KINDS.get(record["kind"])
    if fields is None or not isinstance(record.get("data"), dict):
        raise ValueError(f"记录类型或 data 无效：{record['id']}")
    missing = fields - record["data"].keys()
    if missing:
        raise ValueError(f"{record['id']} 缺少字段：{sorted(missing)}")


class Store:
    def __init__(self, path, *, read_only=False):
        db_path = Path(path)
        if read_only:
            self.db = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)
        else:
            db_path.parent.mkdir(parents=True, exist_ok=True)
            self.db = sqlite3.connect(db_path)
            self.db.executescript(SCHEMA)

    def close(self):
        self.db.close()

    def import_snapshot(self, snapshot):
        if snapshot.get("schema_version") != 1:
            raise ValueError("仅支持 schema_version=1")
        counts = Counter(created=0, updated=0, unchanged=0)
        with self.db:
            for source in snapshot["sources"]:
                existing = self.source(source.get("id"))
                if existing and (existing.get("mode") == "automatic_pricing" or (
                        existing.get("mode") in {"automatic_benchmark", "authorized_api"}
                        and source.get("mode") == "dataset_snapshot")):
                    continue
                self._save_source(source)
            for record in snapshot["records"]:
                counts[self._upsert(record)] += 1
        return dict(counts)

    def _save_source(self, source):
        if not source.get("id") or not is_public_https(source["url"]):
            raise ValueError("来源 ID 或 URL 无效")
        self.db.execute(
            "INSERT INTO sources VALUES (?, ?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload",
            (source["id"], canonical_json(source)),
        )

    def last_benchmark_run(self, feed, *, successful=False):
        query = "SELECT id, started_at, finished_at, payload FROM benchmark_runs WHERE feed=?"
        if successful:
            query += " AND status='ok'"
        row = self.db.execute(query + " ORDER BY id DESC LIMIT 1", (feed,)).fetchone()
        return self._benchmark_run(row) if row else None

    @staticmethod
    def _benchmark_run(row):
        return {"run_id": row[0], "started_at": row[1], "finished_at": row[2], **json.loads(row[3])}

    def benchmark_history(self, limit, feed=None):
        query = "SELECT id, started_at, finished_at, payload FROM benchmark_runs"
        if feed:
            return [self._benchmark_run(row) for row in self.db.execute(
                query + " WHERE feed=? ORDER BY id DESC LIMIT ?", (feed, limit))]
        return [self._benchmark_run(row) for row in self.db.execute(
            query + " ORDER BY id DESC LIMIT ?", (limit,))]

    def _log_benchmark_run(self, started_at, result):
        finished = datetime.now(timezone.utc).isoformat(timespec="microseconds")
        return self.db.execute(
            """INSERT INTO benchmark_runs (feed, started_at, finished_at, status, revision, payload)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (result["feed"], started_at, finished, result["status"],
             result.get("revision"), canonical_json(result)),
        ).lastrowid

    def log_benchmark_failure(self, started_at, result):
        with self.db:
            return self._log_benchmark_run(started_at, result)

    def import_benchmarks(self, feed, started_at, batch):
        records = {record["id"]: record for record in batch.records}
        source_ids = {source["id"] for source in batch.sources}
        if (not records or not batch.files or not batch.revision
                or len(records) != len(batch.records) or len(source_ids) != len(batch.sources)
                or any(record["kind"] != "benchmark_result" or record["source_id"] not in source_ids
                       for record in records.values())):
            raise ValueError("评测快照为空、含重复 ID 或来源不完整")
        prepared_files = []
        for url, body in batch.files.items():
            if not is_public_https(url) or not body:
                raise ValueError("评测原始文件无效")
            prepared_files.append((url, hashlib.sha256(body).hexdigest(), zlib.compress(body)))

        result = {"feed": feed, "status": "ok", "revision": batch.revision,
                  "records": len(records), "details": batch.details}
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            latest = self.last_benchmark_run(feed, successful=True)
            if latest and observation_time(latest["started_at"]) >= observation_time(started_at):
                result["status"] = "superseded"
                run_id = self._log_benchmark_run(started_at, result)
                return {**result, "run_id": run_id}
            if "model_inventory" in batch.details:
                old_details = latest["details"] if latest else {}
                old_models = old_details.get("model_inventory", {})
                new_models = batch.details["model_inventory"]
                old_metrics = set(old_details.get("metrics", []))
                new_metrics = set(batch.details["metrics"])
                result["inventory_changes"] = {
                    "models_added": sorted(new_models.keys() - old_models.keys()),
                    "models_removed": sorted(old_models.keys() - new_models.keys()),
                    "models_renamed": sorted(model for model in new_models.keys() & old_models.keys()
                                             if new_models[model] != old_models[model]),
                    "metrics_added": sorted(new_metrics - old_metrics), "metrics_removed": sorted(old_metrics - new_metrics),
                }
            for source in batch.sources:
                self._save_source(source)

            previous = {record_id: inactive is None for record_id, inactive in self.db.execute(
                "SELECT record_id, inactive_run_id FROM benchmark_members WHERE feed=?", (feed,))}
            changes = {}
            counts = Counter(created=0, updated=0, unchanged=0, reactivated=0, invalidated=0)
            for record_id, record in records.items():
                upserted = self._upsert(record)
                change = "reactivated" if previous.get(record_id) is False else upserted
                if change == "unchanged" and record_id not in previous:
                    change = "adopted"
                counts[change] += 1
                if change != "unchanged":
                    changes[record_id] = change
            missing = [record_id for record_id, active in previous.items()
                       if active and record_id not in records]
            changes.update(dict.fromkeys(missing, "invalidated"))
            counts["invalidated"] = len(missing)
            result.update(counts)
            run_id = self._log_benchmark_run(started_at, result)

            for url, digest, compressed in prepared_files:
                self.db.execute("INSERT OR IGNORE INTO benchmark_raw_blobs VALUES (?, ?)",
                                (digest, compressed))
                self.db.execute("INSERT INTO benchmark_run_files VALUES (?, ?, ?)", (run_id, url, digest))
            self.db.executemany(
                """INSERT INTO benchmark_members (record_id, feed, last_run_id) VALUES (?, ?, ?)
                   ON CONFLICT(record_id) DO UPDATE SET last_run_id=excluded.last_run_id,
                   inactive_run_id=NULL""",
                ((record_id, feed, run_id) for record_id in records),
            )
            self.db.executemany("UPDATE benchmark_members SET inactive_run_id=? WHERE record_id=?",
                                ((run_id, record_id) for record_id in missing))
            self.db.executemany("INSERT INTO benchmark_changes VALUES (?, ?, ?)",
                                ((run_id, record_id, change) for record_id, change in changes.items()))
        return {**result, "run_id": run_id}

    def benchmark_records(self, *, include_inactive=False):
        table = self.db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='benchmark_members'"
        ).fetchone()
        if not table:
            return [json.loads(row[0]) for row in self.db.execute(
                "SELECT payload FROM records WHERE kind='benchmark_result' ORDER BY id")]
        query = """
            SELECT r.payload, m.feed, m.inactive_run_id, b.revision, b.finished_at
            FROM records r LEFT JOIN benchmark_members m ON m.record_id=r.id
            LEFT JOIN benchmark_runs b ON b.id=m.last_run_id
            WHERE r.kind='benchmark_result' ORDER BY r.id
        """
        managed_sources = {row[0] for row in self.db.execute(
            "SELECT DISTINCT r.source_id FROM benchmark_members m JOIN records r ON r.id=m.record_id")}
        items = []
        for payload, feed, inactive, revision, verified_at in self.db.execute(query):
            item = json.loads(payload)
            if feed:
                item["benchmark_ingestion"] = {
                    "feed": feed, "status": "inactive" if inactive else "active",
                    "dataset_revision": revision, "last_verified_at": verified_at,
                }
            elif item["source_id"] in managed_sources:
                item["benchmark_ingestion"] = {"status": "seed_history"}
            if include_inactive or item.get("benchmark_ingestion", {}).get("status") not in {
                "inactive", "seed_history"
            }:
                items.append(item)
        return items

    def import_crawl(self, source_id, records, etag=None, last_modified=None):
        counts = Counter(created=0, updated=0, unchanged=0)
        with self.db:
            for record in records:
                if record.get("source_id") != source_id:
                    raise ValueError("采集记录与来源不匹配")
                counts[self._upsert(record)] += 1
            self.db.execute(
                """INSERT INTO fetch_state VALUES (?, ?, ?)
                   ON CONFLICT(source_id) DO UPDATE SET
                   etag=excluded.etag, last_modified=excluded.last_modified""",
                (source_id, etag, last_modified),
            )
        return dict(counts)

    def _upsert(self, record):
        validate_record(record)
        logical_payload = {k: v for k, v in record.items()
                           if k not in ("observed_at", "observation_precision")}
        digest = hashlib.sha256(canonical_json(logical_payload).encode("utf-8")).hexdigest()
        observed_at = record["observed_at"]
        payload = canonical_json(record)
        previous = self.db.execute(
            "SELECT kind, source_id, digest, last_observed_at FROM records WHERE id=?",
            (record["id"],)
        ).fetchone()
        if previous is None:
            self.db.execute(
                "INSERT INTO records VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (record["id"], record["kind"], record["source_id"], record["source_url"],
                 digest, payload, observed_at, observed_at),
            )
            status = "created"
        else:
            if previous[:2] != (record["kind"], record["source_id"]):
                raise ValueError(f"重复 ID 指向不同记录类型或来源：{record['id']}")
            if observation_time(observed_at) < observation_time(previous[3]):
                self.db.execute(
                    "INSERT OR IGNORE INTO record_revisions VALUES (?, ?, ?, ?)",
                    (record["id"], digest, observed_at, payload),
                )
                return "unchanged"
            if previous[2] == digest:
                self.db.execute(
                    "UPDATE records SET last_observed_at=? WHERE id=?",
                    (observed_at, record["id"]),
                )
                return "unchanged"
            self.db.execute(
                """UPDATE records SET source_url=?, digest=?, payload=?, last_observed_at=?
                   WHERE id=?""",
                (record["source_url"], digest, payload, observed_at, record["id"]),
            )
            status = "updated"
        self.db.execute(
            "INSERT OR IGNORE INTO record_revisions VALUES (?, ?, ?, ?)",
            (record["id"], digest, observed_at, payload),
        )
        return status

    def source(self, source_id):
        row = self.db.execute("SELECT payload FROM sources WHERE id = ?", (source_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def state(self, source_id):
        return self.db.execute(
            "SELECT etag, last_modified FROM fetch_state WHERE source_id = ?", (source_id,)
        ).fetchone() or (None, None)

    def log_crawl(self, started_at, result):
        finished_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.db:
            self.db.execute(
                "INSERT INTO crawl_history (started_at, finished_at, payload) VALUES (?, ?, ?)",
                (started_at, finished_at, canonical_json(result)),
            )

    def crawl_history(self, limit):
        rows = self.db.execute(
            "SELECT started_at, finished_at, payload FROM crawl_history ORDER BY id DESC LIMIT ?",
            (limit,),
        )
        return [{"started_at": start, "finished_at": end, **json.loads(payload)}
                for start, end, payload in rows]

    def record(self, record_id, kind):
        row = self.db.execute("SELECT payload FROM records WHERE id=? AND kind=?",
                              (record_id, kind)).fetchone()
        return json.loads(row[0]) if row else None

    def review_decisions(self):
        table = self.db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='review_decisions'"
        ).fetchone()
        if table is None:
            return []
        return [json.loads(row[0]) for row in self.db.execute("SELECT payload FROM review_decisions")]

    def save_review(self, entry_id, evidence_hash, action, reason, *, event_id=None, event=None):
        if action not in ("link", "exclude", "create") or not isinstance(reason, str):
            raise ValueError("审核操作或理由无效")
        reason = reason.strip()
        if not 1 <= len(reason) <= 500:
            raise ValueError("审核理由应为 1 至 500 个字符")
        if action == "create":
            if event_id is not None or not isinstance(event, dict):
                raise ValueError("新增发布需要填写事件资料")
            fields = ("title", "summary", "event_type")
            if any(not isinstance(event.get(key), str) or not event[key].strip() for key in fields):
                raise ValueError("新增发布需要标题、摘要和事件类型")
            models = event.get("model_ids", [])
            if not isinstance(models, list) or any(not isinstance(model, str) or not model.strip()
                                                   for model in models):
                raise ValueError("模型 ID 应为字符串列表")
            event = {**{key: event[key].strip() for key in fields}, "model_ids": models}
            event_id = stable_id("review", entry_id)
        elif (action == "link" and not isinstance(event_id, str)) or (
                action == "exclude" and event_id is not None) or event is not None:
            raise ValueError("审核操作与事件资料不一致")

        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            raw = self.record(entry_id, "source_entry")
            if raw is None:
                raise LookupError("没有找到待审核条目")
            if evidence_hash != evidence_fingerprint(raw):
                raise ReviewConflict("原文证据已变化，请刷新后重新核对")
            old = self.db.execute(
                "SELECT payload FROM review_decisions WHERE source_entry_id=? AND evidence_sha256=?",
                (entry_id, evidence_hash),
            ).fetchone()
            details = {"action": action, "review_note": reason, "release_event_id": event_id,
                       "event_fields": event}
            if old:
                previous = json.loads(old[0])
                if all(previous[key] == value for key, value in details.items()):
                    return previous
                raise ReviewConflict("当前证据已经审核，请保留原决定")
            source = self.source(raw["source_id"])
            is_social = source["kind"] == "independent_social"
            if is_social and action == "create":
                raise ValueError("X 线索需要厂商来源佐证，请关联已有的正式事件")
            if action == "link":
                target = self.record(event_id, "release_event")
                if target is None:
                    raise ValueError("关联目标必须是已有的正式事件")
                if is_social and not self.source(target["source_id"])["kind"].startswith("official"):
                    raise ValueError("X 线索只能关联到具有厂商来源的正式事件")
            now = datetime.now(timezone.utc)
            moment = now.isoformat(timespec="microseconds")
            if action == "create":
                self._upsert({
                    "id": event_id, "kind": "release_event", "source_id": raw["source_id"],
                    "source_url": raw["source_url"], "observed_at": moment,
                    "data": {**event, "vendor": source["owner"],
                             "published_on": raw["data"]["published_on"],
                             "locator": raw["data"].get("locator")},
                })
            decision = {**details, "source_entry_id": entry_id, "evidence_sha256": evidence_hash,
                        "source_url": raw["source_url"], "reviewed_at": moment,
                        "reviewed_on": now.astimezone(timezone(timedelta(hours=8))).date().isoformat()}
            self.db.execute("INSERT INTO review_decisions VALUES (?, ?, ?, ?)",
                            (entry_id, evidence_hash, event_id, canonical_json(decision)))
            return decision

    def export(self, *, include_inactive_benchmarks=False):
        other = [json.loads(row[0]) for row in self.db.execute(
            "SELECT payload FROM records WHERE kind<>'benchmark_result' ORDER BY kind,id")]
        benchmarks = self.benchmark_records(include_inactive=include_inactive_benchmarks)
        return {
            "schema_version": 1,
            "sources": [json.loads(r[0]) for r in self.db.execute("SELECT payload FROM sources ORDER BY id")],
            "records": sorted(other + benchmarks, key=lambda item: (item["kind"], item["id"])),
        }

    def status(self):
        counts = dict(self.db.execute("SELECT kind, COUNT(*) FROM records GROUP BY kind ORDER BY kind"))
        if "benchmark_result" in counts:
            counts["benchmark_result"] = len(self.benchmark_records())
        return counts
