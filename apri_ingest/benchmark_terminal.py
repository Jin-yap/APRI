import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlencode

from .benchmark_io import BenchmarkBatch, benchmark_record, count, date_part, download, files_revision
from .benchmark_io import json_object, model_effort, number, text


REPOSITORY = "https://github.com/harbor-framework/terminal-bench-website"
MANIFEST = "https://raw.githubusercontent.com/harbor-framework/terminal-bench-website/main/lib/leaderboard.ts"
LEADERBOARD_API = "https://ofhuhcpkvzjlejydnvyd.supabase.co/functions/v1/leaderboard-read"
SITE = "https://www.tbench.ai/"
VERSION = re.compile(r"\d+(?:\.\d+){1,2}")
PAGE_SIZE = 100


def published_boards(body):
    contents = body.decode("utf-8")
    block = re.search(r"^export const HOME_BENCHMARKS:\s*HomeBenchmark\[\]\s*=\s*\[([\s\S]*?)^\];",
                      contents, re.M)
    if not block:
        raise ValueError("Terminal-Bench 官方版本清单格式变化")
    properties = re.compile(r"\b(id|package|leaderboard|datasetVersion|runDataset):\s*['\"]([^'\"]+)['\"]")
    boards = {}
    for item in re.findall(r"\{([^{}]+)\}", block[1]):
        values = dict(properties.findall(item))
        if (len(values) != 5 or not VERSION.fullmatch(values["id"])
                or not re.fullmatch(r"terminal-bench/[a-z0-9-]+", values["package"])
                or not re.fullmatch(r"[a-z0-9-]+", values["leaderboard"])
                or not re.fullmatch(r"(?:\d+|latest)", values["datasetVersion"])
                or not re.fullmatch(re.escape(values["package"]) + r"(?:@[0-9.]+)?", values["runDataset"])
                or values["id"] in boards):
            raise ValueError("Terminal-Bench 榜单版本元数据无效")
        boards[values["id"]] = values
    if not boards or len(boards) > 40:
        raise ValueError("Terminal-Bench 榜单版本清单为空或异常")
    return boards


def label(value, field):
    return text(value.get("label") if isinstance(value, dict) else value, field)


def terminal_row(row, spec, board, source_id, observed_at):
    meta = row["metadata"]
    scores = row["metrics"]
    model = label(meta.get("model_display"), "model_display")
    harness = label(meta.get("agent_display"), "agent_display")
    effort, original_effort = model_effort(model)
    if meta.get("reasoning_effort"):
        original_effort = text(meta["reasoning_effort"], "reasoning_effort")
        effort = original_effort.strip().lower()
    name_with_effort = f"{model} ({effort})" if effort and not model_effort(model)[0] else model
    accuracy = number(scores["accuracy"], "accuracy", low=0, high=100)
    half_width = number(scores.get("accuracy_ci95_half_width"), "accuracy_ci95_half_width",
                        optional=True, low=0)
    stderr = number(scores.get("accuracy_stderr"), "accuracy_stderr", optional=True, low=0)
    row_id = text(row["id"], "row.id")
    rank = count(row["rank"], "rank", 1) if row.get("rank") is not None else None
    test_at = meta.get("evaluated_at") or meta.get("test_started_at")
    release_date = meta.get("release_date")
    date_label = next((col.get("header", "") for col in board.get("columns", [])
                       if col.get("accessor") == "metadata.date"), "")
    if "release" in date_label.lower():
        release_date = release_date or meta.get("date")
    dataset_ref = spec["runDataset"]
    version = dataset_ref.partition("@")[2] or spec["id"]
    url = f"{SITE}?version={spec['id']}"
    source_url = (f"https://hub.harborframework.com/datasets/{spec['package']}/{spec['datasetVersion']}"
                  f"/leaderboards/{spec['leaderboard']}/rows/{row_id}")
    harness_version = meta.get("agent_version")
    vendor = label(meta["model_org"], "model_org") if meta.get("model_org") else None
    data = {"model": name_with_effort, "model_source_name": model, "vendor": vendor,
            "benchmark": board["title"], "benchmark_version": version, "leaderboard": spec["id"],
            "leaderboard_id": board["id"], "source_row_id": row_id, "leaderboard_url": url,
            "dataset_reference": dataset_ref, "dataset_version_ids": board["dataset_version_ids"],
            "run_dataset_version_id": row.get("dataset_version_id") or meta.get("dataset_version_id"),
            "axis": "agent_terminal", "effort": effort, "effort_source_label": original_effort,
            "harness": harness, "harness_version": harness_version, "evaluated_on": date_part(test_at),
            "test_started_at": test_at, "leaderboard_date": meta.get("date"),
            "model_release_on": release_date, "row_updated_at": row.get("updated_at"),
            "score": accuracy, "raw_score": accuracy, "score_unit": "percent",
            "confidence_level": 0.95 if half_width is not None else None,
            "confidence_half_width": half_width,
            "score_lower": accuracy - half_width if half_width is not None else None,
            "score_upper": accuracy + half_width if half_width is not None else None,
            "standard_error_percentage_points": stderr, "rank": rank, "trial_count": row.get("n_trials")}
    identity = (board["id"], version, row_id, data["run_dataset_version_id"], effort, harness, harness_version)
    return benchmark_record(source_id, source_url, observed_at, identity, data)


def fetch_board(spec, observed_at, fetch):
    files, records, seen = {}, [], set()
    page = 1
    baseline = None
    while True:
        params = {"package": spec["package"], "name": spec["leaderboard"], "page": page, "page_size": PAGE_SIZE}
        body = fetch(LEADERBOARD_API, post=params)
        files[f"{LEADERBOARD_API}#{urlencode(params)}"] = body
        document = json_object(body)
        board, paging, rows = document["leaderboard"], document["pagination"], document["rows"]
        if (board.get("visibility") != "public" or board.get("package") != spec["package"]
                or board.get("name") != spec["leaderboard"] or not board.get("dataset_version_ids")
                or not isinstance(rows, list)):
            raise ValueError("Terminal-Bench 榜单权限、标识或结构不符")
        total = count(paging.get("total"), "total", 1)
        size = count(paging.get("page_size"), "page_size", 1)
        pages = count(paging.get("total_pages"), "total_pages", 1)
        if (count(paging.get("page"), "page", 1) != page or not page <= pages <= 100
                or pages != (total + size - 1) // size or len(rows) != min(size, total - (page - 1) * size)):
            raise ValueError("Terminal-Bench 榜单分页不完整")
        fingerprint = board, total, size, pages
        if baseline is not None and fingerprint != baseline:
            raise ValueError("Terminal-Bench 榜单在翻页期间变化")
        baseline = fingerprint
        source_id = "terminal_bench_41" if spec["id"] == "4.1" else "terminal_bench_" + spec["id"].replace(".", "_")
        for row in rows:
            row_id = text(row.get("id"), "row.id")
            status = row.get("status")
            if row_id in seen or row.get("leaderboard_id") != board.get("id") or status not in {"display", "hide"}:
                raise ValueError("Terminal-Bench 榜单包含重复或格式异常的行")
            seen.add(row_id)
            if status == "display":
                records.append(terminal_row(row, spec, board, source_id, observed_at))
        if page == pages:
            break
        page += 1
    if not records or len(seen) != total:
        raise ValueError("Terminal-Bench 榜单没有有效的公开成绩")
    url = f"{SITE}?version={spec['id']}"
    source = {"id": source_id, "owner": "Terminal-Bench", "publisher_id": "terminal_bench",
              "url": url, "kind": "benchmark", "mode": "automatic_benchmark",
              "results_attribution": {"name": "Terminal-Bench Team (Stanford, Harbor, Laude Institute)",
                                      "source_url": url, "project_repository_url": REPOSITORY,
                                      "changes": "Structured public aggregate scores and accuracy intervals."}}
    return source, records, files


def fetch_terminal(observed_at, *, fetch=download):
    manifest = fetch(MANIFEST)
    boards = published_boards(manifest)
    sources, records, files, counts = [], [], {MANIFEST: manifest}, {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(fetch_board, spec, observed_at, fetch) for spec in boards.values()]
        for version, future in zip(boards, futures):
            source, rows, payloads = future.result()
            sources.append(source)
            records.extend(rows)
            files.update(payloads)
            counts[version] = len(rows)
    return BenchmarkBatch(sources, records, files, files_revision(files), {"leaderboards": counts})
