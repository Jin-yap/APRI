import argparse
import json
import sqlite3
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile
from xml.etree.ElementTree import ParseError

from .benchmarks import FEEDS, update_benchmarks
from .collectors import HTTP_ADAPTERS, crawl_source
from .model_catalog import REVIEW_ACTIONS, discovery_snapshot, model_review_history, save_model_review, stored_catalog
from .model_embedding import embedding_suggestions
from .model_identity import ModelMatcher
from .pricing import PRICE_SOURCES, SOURCES, update_prices
from .pricing_store import pricing_runs, review_items
from .review import build_review_queue
from .selection import benchmark_review, build_selection, model_indexes
from .social import add_x_lead
from .store import Store


def write_json(destination, value):
    path = Path(destination)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n",
                                dir=path.parent, delete=False) as output:
            temporary = Path(output.name)
            json.dump(value, output, ensure_ascii=False, indent=2)
            output.write("\n")
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def main():
    ap = argparse.ArgumentParser(description="APRI public model intelligence ingestion")
    ap.add_argument("--db", default="runtime/apri.sqlite3")
    sub = ap.add_subparsers(dest="command", required=True)
    seed = sub.add_parser("seed", help="Import a checked public snapshot")
    seed.add_argument("path", nargs="?", default="data/source-snapshot.json")
    selection = sub.add_parser("selection", help="Export aligned benchmark, model and pricing data")
    selection.add_argument("--catalog", default="data/model-catalog.json")
    selection.add_argument("--out", default="runtime/selection-data.json")
    selection.add_argument("--as-of", default=datetime.now(timezone(timedelta(hours=8))).date().isoformat())
    selection.add_argument("--include-price-history", action="store_true")
    discover = sub.add_parser("model-discover", help="Find catalog matches and candidates in collected sources")
    discover.add_argument("--source-id")
    discover.add_argument("--candidate")
    discover.add_argument("--status", choices=["needs_review", "matched", "rejected", "all"], default="needs_review")
    discover.add_argument("--limit", type=int, default=50)
    discover.add_argument("--embedding-model", help="Optional model installed in local Ollama, with --candidate")
    discover.add_argument("--out")
    registry = sub.add_parser("model-catalog", help="Export the effective model catalog and local decisions")
    registry.add_argument("--out", default="runtime/model-catalog-effective.json")
    model_coverage = sub.add_parser("model-coverage", help="Report current matching and evidence coverage")
    model_coverage.add_argument("--as-of", default=datetime.now(timezone(timedelta(hours=8))).date().isoformat())
    edit_model = sub.add_parser("model-review", help="Confirm, merge or reject a model candidate, or change its alias")
    edit_model.add_argument("candidate")
    edit_model.add_argument("--action", choices=sorted(REVIEW_ACTIONS), required=True)
    edit_model.add_argument("--revision", type=int, required=True)
    edit_model.add_argument("--reason", required=True)
    edit_model.add_argument("--target-model-id")
    edit_model.add_argument("--model-id")
    edit_model.add_argument("--name")
    edit_model.add_argument("--vendor")
    edit_model.add_argument("--weights-file")
    model_history = sub.add_parser("model-history", help="Read append-only model review history")
    model_history.add_argument("--candidate")
    model_history.add_argument("--limit", type=int, default=50)
    for command in (discover, registry, model_coverage, edit_model):
        command.add_argument("--catalog", default="data/model-catalog.json")
    price_update = sub.add_parser("pricing-update", help="Update official prices, subscriptions and aggregator quotes")
    price_update.add_argument("--source", choices=PRICE_SOURCES, default="all")
    price_update.add_argument("--due", action="store_true")
    price_runs = sub.add_parser("pricing-runs", help="Inspect pricing collection attempts")
    price_runs.add_argument("--source", choices=SOURCES)
    price_runs.add_argument("--limit", type=int, default=25)
    price_changes = sub.add_parser("pricing-changes", help="Show old prices, new prices and change magnitudes")
    price_changes.add_argument("--source", choices=SOURCES)
    price_changes.add_argument("--limit", type=int, default=25)
    price_queue = sub.add_parser("pricing-review", help="List unresolved pricing observations")
    price_queue.add_argument("--source", choices=SOURCES)
    price_queue.add_argument("--limit", type=int, default=25)
    sub.add_parser("aa-fetch", help="Cache authorized Artificial Analysis data locally")
    benchmarks = sub.add_parser("benchmark-update", help="Import complete official benchmark snapshots")
    benchmarks.add_argument("--source", choices=[*FEEDS, "all"], default="all")
    benchmarks.add_argument("--config", default="data/benchmark-schedule.json")
    benchmarks.add_argument("--due", action="store_true", help="Only update feeds due by their configured interval")
    benchmark_history = sub.add_parser("benchmark-history", help="Read recent benchmark import attempts")
    benchmark_history.add_argument("--source", choices=FEEDS)
    benchmark_history.add_argument("--limit", type=int, default=20)
    benchmark_queue = sub.add_parser("benchmark-review", help="Export unmatched benchmark rows for review")
    benchmark_queue.add_argument("--source-id")
    benchmark_queue.add_argument("--catalog", default="data/model-catalog.json")
    benchmark_queue.add_argument("--out", default="runtime/benchmark-review.json")
    crawl = sub.add_parser("crawl", help="Pull a supported public source")
    crawl.add_argument("--source", choices=[*HTTP_ADAPTERS, "all"], default="all")
    crawl.add_argument("--limit", type=int, default=None, help="Max records per source")
    history = sub.add_parser("crawl-history", help="Read recent crawl successes and failures")
    history.add_argument("--limit", type=int, default=20)
    social = sub.add_parser("add-x-lead", help="Record a checked X link as an independent lead")
    social.add_argument("source")
    social.add_argument("url")
    social.add_argument("--date", required=True)
    social.add_argument("--title", required=True)
    social.add_argument("--note", required=True)
    exp = sub.add_parser("export", help="Export records to the shared JSON contract")
    exp.add_argument("--out", default="runtime/export.json")
    exp.add_argument("--include-inactive-benchmarks", action="store_true")
    review = sub.add_parser("review", help="Export the release evidence review queue")
    review.add_argument("--bindings", default="data/reviewed-evidence.json")
    review.add_argument("--out", default="runtime/review-queue.json")
    review.add_argument("--pending-only", action="store_true")
    serve = sub.add_parser("serve", help="Open the project preview on localhost")
    serve.add_argument("--bindings", default="data/reviewed-evidence.json")
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument("--allow-review", action="store_true", help="Enable local review writes")
    sub.add_parser("status", help="Count records by type")
    args = ap.parse_args()
    if getattr(args, "limit", None) is not None and args.limit < 1:
        ap.error("--limit must be positive")
    if args.command in {"export", "review", "selection", "benchmark-review"} and Path(args.out).resolve() == Path(args.db).resolve():
        ap.error("--out must not point to the database")
    if args.command in {"model-discover", "model-catalog"} and args.out and Path(args.out).resolve() in {
            Path(args.db).resolve(), Path(args.catalog).resolve()}:
        ap.error("--out must not point to the database or source catalog")
    if args.command == "model-discover" and args.embedding_model and not args.candidate:
        ap.error("--embedding-model requires --candidate")
    if args.command == "serve" and not 1 <= args.port <= 65535:
        ap.error("--port must be between 1 and 65535")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    store = None
    try:
        if args.command == "aa-fetch":
            from .aa import load_language_models
            bundle = load_language_models()
            output = "runtime/aa-language-models.json"
            write_json(output, bundle)
            print(json.dumps({"exported": output, "models": len(bundle["data"])}))
            return 0
        if args.command == "serve":
            from .web import create_app
            create_app(args.db, args.bindings, allow_review=args.allow_review).run(
                host="127.0.0.1", port=args.port, debug=False, use_reloader=False)
            return 0
        store = Store(args.db)
        if args.command == "seed":
            data = json.loads(Path(args.path).read_text(encoding="utf-8-sig"))
            result = store.import_snapshot(data)
        elif args.command == "status":
            result = store.status()
        elif args.command == "crawl-history":
            result = store.crawl_history(args.limit)
        elif args.command == "pricing-update":
            result = update_prices(store, args.source, due=args.due)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return int(any(entry["status"] == "failed" for entry in result))
        elif args.command == "pricing-runs":
            result = pricing_runs(store, args.limit, args.source)
        elif args.command == "model-discover":
            catalog = stored_catalog(store, read_json(args.catalog))
            matcher = ModelMatcher(catalog, model_indexes(catalog))
            entries = discovery_snapshot(store.export(), matcher, source_id=args.source_id, candidate_id=args.candidate)
            counts = Counter(entry["status"] for entry in entries)
            items = [entry for entry in entries if args.status == "all" or args.candidate
                     or entry["status"] == args.status][:args.limit]
            if args.embedding_model and items:
                try:
                    items[0]["embedding_suggestions"] = embedding_suggestions(items[0], catalog["models"], args.embedding_model)
                except (OSError, ValueError) as error:
                    items[0]["embedding_error"] = "本机 Embedding 服务不可用" if isinstance(error, OSError) else str(error)
            result = {"counts": dict(counts), "items": items}
            if args.out:
                write_json(args.out, result)
                result = {"exported": args.out, "counts": dict(counts), "items_emitted": len(items)}
        elif args.command == "model-review":
            weights = read_json(args.weights_file) if args.weights_file else None
            result = save_model_review(store, read_json(args.catalog), args.candidate, args.action, args.reason,
                                       args.revision, target_model_id=args.target_model_id, model_id=args.model_id,
                                       name=args.name, vendor=args.vendor, weights=weights)
        elif args.command == "model-catalog":
            catalog = stored_catalog(store, read_json(args.catalog))
            write_json(args.out, catalog)
            result = {"exported": args.out, "models": len(catalog["models"])}
        elif args.command == "model-history":
            result = model_review_history(store, args.candidate, limit=args.limit)
        elif args.command == "model-coverage":
            catalog = stored_catalog(store, read_json(args.catalog))
            result = build_selection(store.export(), catalog, args.as_of)["coverage"]
        elif args.command == "pricing-changes":
            query = "SELECT payload FROM records WHERE kind='price_change'"
            source_filter = " AND source_id=?" if args.source else ""
            parameters = (args.source, args.limit) if args.source else (args.limit,)
            result = [json.loads(row[0]) for row in store.db.execute(
                query + source_filter + " ORDER BY last_observed_at DESC, id LIMIT ?", parameters)]
        elif args.command == "pricing-review":
            result = review_items(store, args.source, args.limit)
        elif args.command == "benchmark-update":
            result = update_benchmarks(store, args.source, args.config, due=args.due)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return int(any(entry["status"] == "failed" for entry in result))
        elif args.command == "benchmark-history":
            result = store.benchmark_history(args.limit, args.source)
        elif args.command == "benchmark-review":
            if Path(args.out).resolve() == Path(args.catalog).resolve():
                raise ValueError("审核输出不能覆盖模型目录")
            catalog = stored_catalog(store, read_json(args.catalog))
            items = benchmark_review(store.benchmark_records(), catalog, args.source_id)
            write_json(args.out, {"schema_version": 1, "scope": "benchmark_model_mapping",
                                  "counts": {"needs_review": len(items)}, "items": items})
            result = {"exported": str(Path(args.out)), "needs_review": len(items)}
        elif args.command == "add-x-lead":
            result = add_x_lead(store, args.source, args.url, args.date, args.title, args.note)
        elif args.command == "export":
            write_json(args.out, store.export(include_inactive_benchmarks=args.include_inactive_benchmarks))
            result = {"exported": str(Path(args.out)), "counts": store.status()}
        elif args.command == "selection":
            if Path(args.out).resolve() == Path(args.catalog).resolve():
                raise ValueError("数据导出不能覆盖模型目录")
            catalog = stored_catalog(store, read_json(args.catalog))
            bundle = build_selection(store.export(), catalog, args.as_of, include_price_history=args.include_price_history)
            write_json(args.out, bundle)
            result = {"exported": str(Path(args.out)), "coverage": bundle["coverage"]}
        elif args.command == "review":
            if Path(args.out).resolve() == Path(args.bindings).resolve():
                raise ValueError("审核输出不能覆盖证据关联文件")
            bindings = json.loads(Path(args.bindings).read_text(encoding="utf-8-sig"))
            store.db.execute("BEGIN")
            projection = build_review_queue(store.export()["records"], bindings,
                                            pending_only=args.pending_only,
                                            decisions=store.review_decisions())
            write_json(args.out, projection)
            result = {"exported": str(Path(args.out)), "counts": projection["counts"],
                      "items_emitted": len(projection["items"])}
        else:
            selected = HTTP_ADAPTERS if args.source == "all" else [args.source]
            result = []
            for source in selected:
                started = datetime.now(timezone.utc).isoformat(timespec="seconds")
                try:
                    entry = crawl_source(store, source, args.limit)
                except (OSError, ValueError, ParseError) as error:
                    reason = getattr(error, "reason", error)
                    entry = {"source": source, "status": "failed", "reason": str(reason)}
                store.log_crawl(started, entry)
                result.append(entry)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return int(any(entry["status"] == "failed" for entry in result))
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (OSError, ValueError, LookupError, sqlite3.Error) as error:
        print(f"apri_ingest: {error}", file=sys.stderr)
        return 1
    finally:
        if store:
            store.close()


if __name__ == "__main__":
    raise SystemExit(main())
