import json
import sqlite3
from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from flask import Flask, abort, g, jsonify, request, send_from_directory
from werkzeug.exceptions import HTTPException

from .model_catalog import discovery_snapshot, model_review_history, save_model_review, stored_catalog
from .model_identity import ModelMatcher
from .pricing_store import PRICE_KINDS, review_items
from .review import build_review_queue
from .selection import benchmark_review, build_selection, model_indexes
from .store import ReviewConflict, Store


REFERENCE_KINDS = {"benchmark_result", "api_price", "subscription", "agent_config"}
REVIEW_STATES = {"excluded", "linked", "needs_review"}


def create_app(database_path, bindings_path, *, allow_review=False, catalog_path=None):
    app = Flask(__name__, static_folder="web_static", static_url_path="/assets")
    app.config.update(TRUSTED_HOSTS=["127.0.0.1", "localhost"], MAX_CONTENT_LENGTH=16_384)
    app.json.ensure_ascii = False
    database = Path(database_path).resolve()
    bindings = Path(bindings_path).resolve()
    catalog = Path(catalog_path) if catalog_path else Path(__file__).resolve().parents[1] / "data/model-catalog.json"

    def records():
        if "records" not in g:
            try:
                with closing(Store(database, read_only=True)) as store:
                    store.db.execute("BEGIN")
                    snapshot = store.export()
                    g.records = snapshot["records"]
                    g.sources = snapshot["sources"]
                    g.decisions = store.review_decisions()
            except sqlite3.Error as error:
                app.logger.warning("Preview database unavailable: %s", type(error).__name__)
                abort(503, description="数据库不可用。请先用同一个数据库路径执行 seed。")
        return g.records

    def review_projection():
        if "projection" not in g:
            try:
                settings = json.loads(bindings.read_text(encoding="utf-8-sig"))
                g.projection = build_review_queue(records(), settings, decisions=g.decisions)
            except (OSError, ValueError) as error:
                app.logger.warning("Preview review bindings unavailable: %s", type(error).__name__)
                abort(503, description="审核证据配置暂不可用，请检查关联文件和数据快照。")
        return g.projection

    def effective_catalog():
        if "effective_catalog" not in g:
            base = json.loads(catalog.read_text(encoding="utf-8-sig"))
            with closing(Store(database, read_only=True)) as store:
                store.db.execute("BEGIN")
                g.effective_catalog = stored_catalog(store, base)
        return g.effective_catalog

    def search_text():
        query = request.args.get("q", "").strip().casefold()
        if len(query) > 120:
            abort(400, description="搜索词最多 120 个字符。")
        return query

    def paginated(items):
        try:
            page = int(request.args.get("page", "1"))
            per_page = int(request.args.get("per_page", "15"))
        except ValueError:
            abort(400, description="页码和每页数量应为整数。")
        if not 1 <= page <= 100_000 or not 1 <= per_page <= 100:
            abort(400, description="页码或每页数量超出范围。")
        start = (page - 1) * per_page
        return jsonify(items=items[start:start + per_page], page=page, per_page=per_page,
                       total=len(items))

    @app.after_request
    def response_headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'"
        )
        if request.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.errorhandler(HTTPException)
    def api_error(error):
        if request.path.startswith("/api/"):
            return jsonify(error=error.description), error.code
        return error

    @app.get("/")
    def index():
        return app.send_static_file("index.html")

    @app.get("/assets/console.js")
    def console_script():
        return send_from_directory(app.static_folder, "console.js", mimetype="text/javascript")

    @app.get("/api/v1/summary")
    def summary():
        data = records()
        counts = Counter(row["kind"] for row in data)
        releases = [row["data"] for row in data if row["kind"] == "release_event"]
        return jsonify(
            releases=counts["release_event"],
            vendors=sorted({row["vendor"] for row in releases}),
            event_types=sorted({row["event_type"] for row in releases}),
            review=review_projection()["counts"],
            review_enabled=allow_review,
            reference={kind: counts[kind] for kind in sorted(REFERENCE_KINDS)},
        )

    @app.get("/api/v1/releases")
    def releases():
        vendor = request.args.get("vendor", "")
        event_type = request.args.get("event_type", "")
        query = search_text()
        items = []
        for record in records():
            if record["kind"] != "release_event":
                continue
            data = record["data"]
            if vendor and data["vendor"] != vendor:
                continue
            if event_type and data["event_type"] != event_type:
                continue
            haystack = " ".join([data["title"], data["summary"], data["vendor"],
                                 *data.get("model_ids", [])]).casefold()
            if not query or query in haystack:
                items.append(record)
        items.sort(key=lambda row: (row["data"].get("published_on")
                                    or row["data"].get("effective_on") or "", row["id"]),
                   reverse=True)
        return paginated(items)

    @app.get("/api/v1/releases/<event_id>")
    def release_detail(event_id):
        event = next((r for r in records() if r["kind"] == "release_event"
                      and r["id"] == event_id), None)
        if event is None:
            abort(404, description="没有找到这条发布事件。")
        evidence = [row for row in review_projection()["items"]
                    if row["release_event_id"] == event_id]
        return jsonify(event=event, evidence=evidence)

    @app.get("/api/v1/review")
    def review():
        state = request.args.get("status", "")
        if state and state not in REVIEW_STATES:
            abort(400, description="无法识别审核状态。")
        query = search_text()
        items = [item for item in review_projection()["items"]
                 if (not state or item["status"] == state)
                 and (not query or query in " ".join(
                     [item["title"], item["excerpt"], item["source_id"]]).casefold())]
        return paginated(items)

    @app.post("/api/v1/review/<entry_id>")
    def submit_review(entry_id):
        if not allow_review:
            abort(405, description="请在本机以审核模式启动预览")
        if request.headers.get("Origin") != request.host_url.rstrip("/"):
            abort(403, description="只接受本机看板发起的审核操作")
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            abort(400, description="审核资料必须是 JSON 对象")
        records()  # Confirm an initialized database before opening a writable connection.
        try:
            with closing(Store(database)) as store:
                decision = store.save_review(entry_id, payload.get("evidence_sha256"),
                                             payload.get("action"), payload.get("reason"),
                                             event_id=payload.get("release_event_id"),
                                             event=payload.get("event"))
        except ReviewConflict as error:
            abort(409, description=str(error))
        except LookupError as error:
            abort(404, description=str(error))
        except ValueError as error:
            abort(400, description=str(error))
        except sqlite3.Error:
            abort(503, description="暂时无法保存审核决定，请稍后重试")
        return jsonify(decision=decision)

    @app.get("/api/v1/reference")
    def reference():
        kind = request.args.get("kind", "")
        if kind and kind not in REFERENCE_KINDS:
            abort(400, description="无法识别参考数据类型。")
        query = search_text()
        items = [record for record in records() if record["kind"] in REFERENCE_KINDS
                 and (not kind or record["kind"] == kind)
                 and (not query or query in json.dumps(record["data"], ensure_ascii=False).casefold())]
        items.sort(key=lambda row: (row["observed_at"], row["id"]), reverse=True)
        return paginated(items)

    @app.get("/api/v1/benchmark-review")
    def benchmark_review_queue():
        source = request.args.get("source_id")
        query = search_text()
        try:
            model_catalog = effective_catalog()
            items = benchmark_review(records(), model_catalog, source)
        except (OSError, KeyError, TypeError, ValueError) as error:
            app.logger.warning("Benchmark model catalog invalid: %s", type(error).__name__)
            abort(503, description="评测待审核队列暂不可用，请检查模型目录")
        if query:
            items = [row for row in items if query in row["data"]["model"].casefold()]
        items.sort(key=lambda row: (row["observed_at"], row["id"]), reverse=True)
        return paginated(items)

    @app.get("/api/v1/model-candidates")
    def model_candidates():
        status = request.args.get("status", "needs_review")
        if status not in {"needs_review", "matched", "rejected", "all"}:
            abort(400, description="候选模型状态无效")
        query = search_text()
        try:
            config = effective_catalog()
            matcher = ModelMatcher(config, model_indexes(config))
            items = discovery_snapshot({"records": records(), "sources": g.sources}, matcher,
                                       source_id=request.args.get("source_id"),
                                       candidate_id=request.args.get("candidate_id"))
        except (OSError, KeyError, TypeError, ValueError, sqlite3.Error) as error:
            app.logger.warning("Model catalog unavailable: %s", type(error).__name__)
            abort(503, description="模型目录或候选暂不可用")
        return paginated([item for item in items if (status == "all" or item["status"] == status)
                          and (not query or query in item["raw_name"].casefold())])

    @app.get("/api/v1/model-catalog")
    def model_catalog():
        try:
            return jsonify(effective_catalog())
        except (OSError, KeyError, TypeError, ValueError, sqlite3.Error):
            abort(503, description="模型目录暂不可用")

    @app.get("/api/v1/model-review-history")
    def model_history():
        try:
            with closing(Store(database, read_only=True)) as store:
                history = model_review_history(store, request.args.get("candidate_id"), limit=-1)
        except sqlite3.Error:
            abort(503, description="模型审核历史暂不可用")
        return paginated(history)

    @app.post("/api/v1/model-candidates/<candidate_id>/review")
    def submit_model_review(candidate_id):
        if not allow_review:
            abort(405, description="请在本机以审核模式启动预览")
        if request.headers.get("Origin") != request.host_url.rstrip("/"):
            abort(403, description="只接受本机同源发起的审核操作")
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            abort(400, description="审核资料必须是 JSON 对象")
        records()  # Validate the database before opening it for writes.
        try:
            base = json.loads(catalog.read_text(encoding="utf-8-sig"))
            with closing(Store(database)) as store:
                decision = save_model_review(store, base, candidate_id, body.get("action"), body.get("reason"),
                                             body.get("revision"), target_model_id=body.get("target_model_id"),
                                             model_id=body.get("model_id"), name=body.get("name"),
                                             vendor=body.get("vendor"), weights=body.get("weights"))
        except ReviewConflict as error:
            abort(409, description=str(error))
        except LookupError as error:
            abort(404, description=str(error))
        except (ValueError, TypeError) as error:
            abort(400, description=str(error))
        except (OSError, sqlite3.Error):
            abort(503, description="模型审核暂不可保存")
        return jsonify(decision=decision)

    @app.get("/api/v1/pricing-history")
    def pricing_history():
        kind = request.args.get("kind", "")
        if kind and kind not in PRICE_KINDS | {"price_change"}:
            abort(400, description="请选择 API 价格、套餐或变更记录。")
        source = request.args.get("source_id")
        query = search_text()
        items = [row for row in records() if row["kind"] in PRICE_KINDS | {"price_change"}
                 and (not kind or row["kind"] == kind)
                 and (not source or row["source_id"] == source)
                 and (not query or query in json.dumps(row["data"], ensure_ascii=False).casefold())]
        items.sort(key=lambda row: (row["observed_at"], row["id"]), reverse=True)
        return paginated(items)

    @app.get("/api/v1/pricing-review")
    def pricing_review_queue():
        try:
            with closing(Store(database, read_only=True)) as store:
                exists = store.db.execute("SELECT 1 FROM sqlite_master WHERE name='pricing_review'").fetchone()
                pending = review_items(store, request.args.get("source_id"), -1) if exists else []
        except sqlite3.Error:
            abort(503, description="价格审核队列暂不可用。")
        return paginated(pending)

    @app.get("/api/v1/selection")
    def selection():
        today = datetime.now(timezone(timedelta(hours=8))).date().isoformat()
        as_of = request.args.get("as_of", today)
        try:
            if datetime.fromisoformat(as_of).date().isoformat() != as_of:
                raise ValueError("日期格式无效")
        except ValueError:
            abort(400, description="as_of 应使用 YYYY-MM-DD")
        try:
            model_catalog = effective_catalog()
            return jsonify(build_selection({"records": records(), "sources": g.sources}, model_catalog, as_of,
                                           include_price_history=request.args.get("price_history") == "true"))
        except (OSError, KeyError, TypeError, ValueError, sqlite3.Error) as error:
            app.logger.warning("Selection data invalid: %s", type(error).__name__)
            abort(503, description="模型对齐数据暂不可用，请检查模型目录和快照")

    from apri_intelligence.web import register_intelligence_routes

    def selection_for_intelligence(as_of):
        return build_selection({"records": records(), "sources": g.sources}, effective_catalog(), as_of)

    register_intelligence_routes(app, selection_for_intelligence,
                                 lambda: datetime.now(timezone(timedelta(hours=8))).date().isoformat())

    return app
