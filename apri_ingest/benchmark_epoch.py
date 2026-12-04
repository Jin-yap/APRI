import csv
import io
import re
from pathlib import PurePosixPath
from zipfile import ZipFile

from .benchmark_io import BenchmarkBatch, benchmark_record, date_part, download, files_revision
from .benchmark_io import model_effort, number, text


DATASET = "https://epoch.ai/data/benchmark_data.zip"
DOCUMENTATION = "https://epoch.ai/benchmarks/use-this-data"
FRONTIER = re.compile(r"frontiermath(?:_(tiers_1_3|tier_4|erdos))?(?:_(v\d+(?:_\d+)*))?\.csv")
SIMPLEQA = re.compile(r"simpleqa_verified(?:_(v\d+(?:_\d+)*))?\.csv")
SCORE_COLUMN = "Best score (across scorers)"
CC_BY = "https://creativecommons.org/licenses/by/4.0/"


def source_for(source_id, url):
    return {"id": source_id, "owner": "Epoch AI", "publisher_id": "epoch_ai",
            "url": url, "kind": "benchmark", "mode": "automatic_benchmark",
            "results_attribution": {"name": "Epoch AI", "license": "CC BY 4.0",
                                    "license_url": CC_BY, "source_url": DOCUMENTATION,
                                    "changes": "Selected official run CSVs and added structured fields."}}


def epoch_board(member):
    if match := FRONTIER.fullmatch(member):
        scope = match[1] or "tiers_1_3"
        version = match[2] or "original"
        slug = {"tiers_1_3": "frontiermath-archive" if version == "original" else "frontiermath-tiers-1-3-v2",
                "tier_4": "frontiermath-tier-4", "erdos": "frontiermath-erdos"}[scope]
        key = {"tiers_1_3": "Tiers 1–3", "tier_4": "Tier 4", "erdos": "Erdős"}[scope]
        return ("epoch_frontiermath", f"FrontierMath {key}", scope, version, "math_reasoning", slug)
    if match := SIMPLEQA.fullmatch(member):
        version = match[1] or "Verified"
        return ("epoch_simpleqa", "SimpleQA Verified", "verified", version, "factual_qa", "simple-qa-verified")
    return None


def parse_csv(body, member, board, observed_at):
    source, label, scope, version, axis, slug = board
    source_url = f"{DATASET}#{member}"
    rows = csv.DictReader(io.StringIO(body.decode("utf-8-sig"), newline=""))
    required = {"Model version", SCORE_COLUMN, "mean_score", "stderr", "Started at", "id"}
    if not required.issubset(rows.fieldnames or ()) or len(set(rows.fieldnames)) != len(rows.fieldnames):
        raise ValueError(f"Epoch CSV 列发生变化：{member}")
    result = []
    for row in rows:
        if None in row or any(value is None for value in row.values()):
            raise ValueError(f"Epoch CSV 行不完整：{member}")
        model = text(row["Model version"], "Model version")
        row_id = text(row["id"], "id")
        effort, effort_label = model_effort(model, separator="_")
        score = number(float(row[SCORE_COLUMN]), SCORE_COLUMN, low=0, high=1)
        mean = number(float(row["mean_score"]), "mean_score", low=0, high=1) if row["mean_score"] else None
        stderr = number(float(row["stderr"]), "stderr", low=0) if row["stderr"] else None
        run_time = row["Started at"] or None
        task_version = row.get("Task version") or row.get("task_version") or None
        data = {"model": model, "benchmark": label, "leaderboard": scope, "axis": axis,
                "benchmark_version": version, "task_version": task_version, "dataset_member": member,
                "score": score, "raw_score": score, "score_unit": "fraction", "score_statistic": SCORE_COLUMN,
                "mean_score": mean, "standard_error": stderr, "standard_error_unit": "fraction",
                "benchmark_homepage": f"https://epoch.ai/benchmarks/{slug}",
                "standard_error_percentage_points": stderr * 100 if stderr is not None else None,
                "effort": effort, "effort_source_label": effort_label, "evaluated_on": date_part(run_time),
                "test_started_at": run_time, "model_release_on": row.get("Release date") or None,
                "vendor": row.get("Organization") or None, "source_row_id": row_id}
        result.append(benchmark_record(source, source_url, observed_at,
                                       (scope, version, task_version, row_id, effort), data))
    if not result:
        raise ValueError(f"Epoch CSV 没有有效成绩：{member}")
    return result


def fetch_epoch(observed_at, *, fetch=download):
    body = fetch(DATASET)
    records = []
    files = {}
    counts = {}
    with ZipFile(io.BytesIO(body)) as archive:
        for entry in archive.infolist():
            member = PurePosixPath(entry.filename).name
            board = epoch_board(member)
            if not board:
                continue
            if not 0 < entry.file_size <= 4 * 1024 * 1024 or member in counts:
                raise ValueError("Epoch ZIP 中的 CSV 大小或名称异常")
            csv_body = archive.read(entry)
            parsed = parse_csv(csv_body, member, board, observed_at)
            files[f"{DATASET}#{member}"] = csv_body
            records.extend(parsed)
            counts[member] = len(parsed)
    if {record["source_id"] for record in records} != {"epoch_frontiermath", "epoch_simpleqa"}:
        raise ValueError("Epoch ZIP 缺少 FrontierMath 或 SimpleQA Verified")
    sources = [source_for("epoch_frontiermath", "https://epoch.ai/benchmarks/frontiermath-tiers-1-3-v2"),
               source_for("epoch_simpleqa", "https://epoch.ai/benchmarks/simple-qa-verified")]
    return BenchmarkBatch(sources, records, files, files_revision(files), {"members": counts})
