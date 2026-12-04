import argparse
import json
import os
from pathlib import Path
import sys

from .evaluation import METHODS, corpus_split, metrics, run_benchmark
from .extraction import Ollama, extract

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CATALOG = ROOT / "data/model-catalog.json"
DEFAULT_CORPUS = ROOT / "data/intelligence/annotation-set.json"


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def emit(path, result):
    content = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    if path is None:
        sys.stdout.write(content)
    else:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        print(f"已写入 {target}", file=sys.stderr)


def ai_flags(command):
    command.add_argument("--catalog", type=Path, default=DEFAULT_CATALOG)
    command.add_argument("--model", default=os.environ.get("APRI_OLLAMA_MODEL", "qwen3.5:9b"))
    command.add_argument("--endpoint", default=os.environ.get("APRI_OLLAMA_URL", "http://127.0.0.1:11434"))
    command.add_argument("--batch-size", type=int, default=4)
    command.add_argument("--structured-baseline", action="store_true",
                         help="直接 LLM 使用 Schema 约束 JSON 格式，仍不采用规则提示或混合核验")


def main(argv=None):
    parser = argparse.ArgumentParser(description="APRI 模块 B")
    commands = parser.add_subparsers(dest="command", required=True)
    extraction = commands.add_parser("extract", help="从 A 快照生成待审事件")
    extraction.add_argument("snapshot", type=Path)
    extraction.add_argument("--method", choices=METHODS, default="rules")
    extraction.add_argument("--out", type=Path)
    ai_flags(extraction)
    benchmark = commands.add_parser("evaluate", help="运行同一测试集上的抽取对照实验")
    benchmark.add_argument("--dataset", type=Path, default=DEFAULT_CORPUS)
    benchmark.add_argument("--split", choices=["dev", "test"], default="test")
    benchmark.add_argument("--methods", nargs="+", choices=METHODS, default=METHODS)
    benchmark.add_argument("--out", type=Path)
    benchmark.add_argument("--progress", action="store_true")
    benchmark.add_argument("--retry-llm-with-schema", action="store_true",
                           help="仅对直接 LLM 的技术失败条目用 JSON Schema 重跑")
    ai_flags(benchmark)
    rescore = commands.add_parser("rescore", help="不运行模型，复算已保存预测的指标")
    rescore.add_argument("results", type=Path)
    rescore.add_argument("--dataset", type=Path, default=DEFAULT_CORPUS)
    rescore.add_argument("--out", type=Path)
    rank = commands.add_parser("rank", help="为 A 的选型导出生成榜单")
    rank.add_argument("selection", type=Path)
    rank.add_argument("--policy", type=Path, default=ROOT / "data/intelligence/ranking-policy.json")
    rank.add_argument("--out", type=Path)
    rec = commands.add_parser("recommend", help="根据质量与同口径成本推荐模型")
    rec.add_argument("rankings", type=Path)
    rec.add_argument("--currency", required=True)
    rec.add_argument("--region", required=True)
    rec.add_argument("--tier", default="standard")
    rec.add_argument("--max-cost", type=float)
    rec.add_argument("--weights-status", choices=["open_weights", "closed_weights", "any"], default="any")
    rec.add_argument("--use-case", choices=["balanced", "quality", "budget"], default="balanced")
    rec.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command in {"extract", "evaluate"}:
            models = read(args.catalog)["models"]
            use_llm = args.method != "rules" if args.command == "extract" else any(m != "rules" for m in args.methods)
            client = Ollama(args.model, args.endpoint, structured_baseline=args.structured_baseline) if use_llm else None
        if args.command == "extract":
            rows = list(extract(read(args.snapshot), models, args.method, client=client, batch_size=args.batch_size))
            result = {"schema_version": 1, "scope": "extraction_proposals", "method": args.method, "items": rows}
        elif args.command == "evaluate":
            def report_progress(method, current, total):
                if current in {1, total} or current % 8 == 0:
                    print(f"{method} {current}/{total}", file=sys.stderr, flush=True)
            retry_client = (Ollama(args.model, args.endpoint, structured_baseline=True)
                            if args.retry_llm_with_schema and "llm" in args.methods else None)
            result = run_benchmark(read(args.dataset), models, client, split=args.split, methods=args.methods,
                                   batch_size=args.batch_size, progress=report_progress if args.progress else None,
                                   retry_llm=retry_client)
        elif args.command == "rescore":
            saved = read(args.results)
            _, labels = corpus_split(read(args.dataset), saved["split"])
            result = {"split": saved["split"], "documents": len(labels),
                      "methods": {method: metrics(labels, trial["predictions"])
                                  for method, trial in saved["methods"].items()}}
        elif args.command == "rank":
            from .rankings import build_rankings
            result = build_rankings(read(args.selection), read(args.policy))
        else:
            from .rankings import recommend
            result = recommend(read(args.rankings), currency=args.currency, region=args.region, tier=args.tier,
                               max_cost=args.max_cost, weights_status=args.weights_status, use_case=args.use_case)
        emit(args.out, result)
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(2, f"处理失败：{error}\n")
    if args.command == "evaluate":
        return int(any(row["metrics"]["technical_failures"] for row in result["methods"].values()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
