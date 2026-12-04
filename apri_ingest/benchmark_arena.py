import io
import re
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote

from .benchmark_io import BenchmarkBatch, MAX_DOWNLOAD, benchmark_record, date_part, download
from .benchmark_io import interval, json_object, model_effort, number, sha256, text
from .store import canonical_json


DATASET = "lmarena-ai/leaderboard-dataset"
METADATA = f"https://huggingface.co/api/datasets/{DATASET}"
DATASET_PAGE = f"https://huggingface.co/datasets/{DATASET}"
DESCRIPTION = "https://arena.ai/blog/arena-leaderboard-dataset"
LICENSE = "https://creativecommons.org/licenses/by/4.0/"
PUBLIC_CDNS = ("cdn-lfs.huggingface.co", "cdn-lfs-us-1.hf.co", "cdn-lfs-us-2.hf.co",
               "cas-bridge.xethub.hf.co", "us.aws.cdn.hf.co", "eu.aws.cdn.hf.co")
SAFE_NAME = re.compile(r"[a-zA-Z0-9_-]+")
LATEST_SHARD = re.compile(r"([a-zA-Z0-9_-]+)/latest-(\d{5})-of-(\d{5})\.parquet")
SOURCE_ID = "arena_text"  # Legacy ID used by the current catalog.


def arena_manifest(document):
    revision = document.get("sha")
    card = document.get("cardData")
    if (not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{40}", revision)
            or document.get("private") is not False or document.get("gated") is not False
            or not isinstance(card, dict) or card.get("license") != "cc-by-4.0"):
        raise ValueError("Arena 数据集的提交、公开状态或许可发生变化")
    latest = {}
    for config in card["configs"]:
        name = text(config["config_name"], "config_name")
        if not SAFE_NAME.fullmatch(name) or name in latest:
            raise ValueError("Arena 榜单子集有重复或非法名称")
        if any(split["split"] == "latest" for split in config["data_files"]):
            latest[name] = {}
    for sibling in document["siblings"]:
        path = sibling["rfilename"]
        match = LATEST_SHARD.fullmatch(path)
        if match and match[1] in latest:
            _, index, total = match.groups()
            fragments = latest[match[1]]
            if int(index) in fragments:
                raise ValueError("Arena 数据分片清单重复")
            fragments[int(index)] = (int(total), path)
    if not latest:
        raise ValueError("Arena 数据集没有公开的 latest 榜单")
    groups = {}
    for config, fragments in latest.items():
        if not fragments or set(fragments) != set(range(len(fragments))) or any(
                total != len(fragments) for total, _ in fragments.values()):
            raise ValueError(f"Arena 数据分片不完整：{config}")
        groups[config] = [fragments[i][1] for i in sorted(fragments)]
    return revision, groups


def integer(value, field, *, low=0):
    if value is None:
        return None
    value = number(value, field, low=low)
    if int(value) != value:
        raise ValueError(f"Arena 计数 {field} 必须为整数")
    return int(value)


def arena_row(row, config, observed_at):
    model = text(row.get("model_name"), "model_name")
    category = text(row.get("category"), "category")
    vendor = row.get("organization") or None
    date = date_part(text(row.get("leaderboard_publish_date"), "leaderboard_publish_date"))
    effort, effort_label = model_effort(model)
    if row.get("rating") is not None:
        mode = "bradley_terry_rating"
        score = number(row["rating"], "rating")
        lower = number(row.get("rating_lower"), "rating_lower", optional=True)
        upper = number(row.get("rating_upper"), "rating_upper", optional=True)
        extra = {"votes": integer(row.get("vote_count"), "vote_count"),
                 "variance": number(row.get("variance"), "variance", optional=True, low=0)}
        unit = "elo"
    elif row.get("index_score") is not None:
        mode = "agent_arena_index"
        score = number(row["index_score"], "index_score")
        lower = number(row.get("index_score_ci_lower"), "index_score_ci_lower", optional=True)
        upper = number(row.get("index_score_ci_upper"), "index_score_ci_upper", optional=True)
        extra = {"published_raw_component": number(row.get("raw_score"), "raw_score", optional=True),
                 "published_raw_component_lower": number(row.get("raw_score_ci_lower"), "raw_score_ci_lower",
                                                         optional=True),
                 "published_raw_component_upper": number(row.get("raw_score_ci_upper"), "raw_score_ci_upper",
                                                         optional=True),
                 "session_count": integer(row.get("session_count"), "session_count")}
        unit = "index"
    else:
        mode = "inverse_propensity_scoring"
        score = number(row.get("score"), "score")
        lower = number(row.get("score_ci_lower"), "score_ci_lower", optional=True)
        upper = number(row.get("score_ci_upper"), "score_ci_upper", optional=True)
        extra = {"observation_count": integer(row.get("observation_count"), "observation_count"),
                 "session_count": integer(row.get("session_count"), "session_count")}
        unit = "ips"
    interval(score, lower, upper, mode)
    source_model_id = row.get("model_id")
    data = {"model": model, "vendor": vendor, "benchmark": f"Arena {config} / {category}",
            "source_model_id": source_model_id,
            "benchmark_version": row.get("benchmark_version"), "dataset_config": config,
            "leaderboard": category, "score_method": mode, "axis": "preference" if unit == "elo" else "agent_usage",
            "score": score, "raw_score": score, "score_unit": unit, "score_lower": lower, "score_upper": upper,
            "rank": integer(row.get("rank"), "rank", low=1),
            "effort": effort, "effort_source_label": effort_label,
            "evaluated_on": date, "date_kind": "leaderboard_publish_date",
            "model_license_source_label": row.get("license"), **extra}
    return benchmark_record(SOURCE_ID, f"{DATASET_PAGE}/viewer/{config}/latest", observed_at,
                            (config, category, mode, data["benchmark_version"], source_model_id or model,
                             vendor, effort), data)


def distinguish_arena_rows(records):
    by_identity = defaultdict(list)
    for record in records:
        by_identity[record["id"]].append(record)
    unique = []
    ambiguous = 0
    for identity, rows in by_identity.items():
        if len(rows) == 1:
            unique.append(rows[0])
            continue
        by_content = {}
        for row in rows:
            evidence = sha256(canonical_json(row["data"]).encode("utf-8"))
            by_content.setdefault(evidence, row)
        if len(by_content) == 1:
            unique.append(rows[0])
            continue
        for evidence, row in by_content.items():
            data = {**row["data"], "model_identity_ambiguous": True, "source_row_fingerprint": evidence}
            unique.append(benchmark_record(SOURCE_ID, row["source_url"], row["observed_at"],
                                           (identity, evidence), data))
            ambiguous += 1
    return unique, ambiguous


def fetch_arena(observed_at, *, fetch=download):
    import pyarrow.parquet as parquet

    manifest = fetch(METADATA)
    revision, groups = arena_manifest(json_object(manifest))
    immutable_root = f"{DATASET_PAGE}/resolve/{revision}/"
    records, files, counts = [], {METADATA: manifest}, {}
    size = len(manifest)
    urls = [(config, immutable_root + quote(path)) for config, paths in sorted(groups.items()) for path in paths]
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(fetch, url, redirect_hosts=PUBLIC_CDNS) for _, url in urls]
        for (config, url), future in zip(urls, futures):
            body = future.result()
            size += len(body)
            if size > MAX_DOWNLOAD:
                raise ValueError("Arena 单次下载超过大小限制")
            files[url] = body
            dataset = parquet.ParquetFile(io.BytesIO(body))
            if not 0 < dataset.metadata.num_rows <= 150_000:
                raise ValueError(f"Arena 最新榜单文件为空或异常偏大：{config}")
            rows = dataset.read().to_pylist()
            if len(rows) != dataset.metadata.num_rows:
                raise ValueError(f"Arena 榜单文件行数不完整：{config}")
            records.extend(arena_row(row, config, observed_at) for row in rows)
            counts[config] = counts.get(config, 0) + len(rows)
    attribution = {"name": "Arena.ai", "license": "CC BY 4.0", "license_url": LICENSE,
                   "source_url": f"{DATASET_PAGE}/tree/{revision}",
                   "changes": "Structured latest leaderboards; original scores retained."}
    source = {"id": SOURCE_ID, "owner": "Arena.ai", "publisher_id": "arena_ai",
              "url": DATASET_PAGE, "kind": "benchmark", "mode": "automatic_benchmark",
              "dataset": DATASET, "dataset_split": "latest", "license": "CC-BY-4.0",
              "upstream_description": DESCRIPTION, "results_attribution": attribution}
    unique, ambiguous = distinguish_arena_rows(records)
    return BenchmarkBatch([source], unique, files, revision, {"leaderboards": counts,
                          "ambiguous_rows": ambiguous, "exact_duplicates": len(records) - len(unique)})
