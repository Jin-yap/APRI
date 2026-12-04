import os
from datetime import datetime, timezone
from decimal import Decimal

from .benchmark_io import BenchmarkBatch, benchmark_record, count, date_part, download
from .benchmark_io import files_revision, json_object, model_effort, number, text

HOST = "artificialanalysis.ai"
LANGUAGE_MODELS = f"https://{HOST}/api/v2/language/models/free"
ATTRIBUTION = {"name": "Artificial Analysis", "url": "https://artificialanalysis.ai"}
TERMS = "https://artificialanalysis.ai/data-api/docs#attribution-and-licensing"
INDEX = "artificial_analysis_intelligence_index"


def api_key():
    return (os.environ.get("ARTIFICIAL_ANALYSIS_API_KEY", "").strip()
            or os.environ.get("AA_API_KEY", "").strip())


def download_language_models(fetch=download):
    key = api_key()
    if not key:
        raise ValueError("缺少 Artificial Analysis API key")
    files = {}

    def fetch_page(page):
        url = f"{LANGUAGE_MODELS}?page={page}"
        body = fetch(url, headers={"x-api-key": key, "Accept": "application/json"})
        files[url] = body
        return json_object(body)

    return collect_language_models(fetch_page, strict=True), files


def load_language_models():
    return download_language_models()[0]


def collect_language_models(fetch_page, *, strict=False):
    page = 1
    metadata = None
    records = {}
    while True:
        document = fetch_page(page)
        paging = document.get("pagination")
        if not isinstance(paging, dict):
            raise ValueError("Artificial Analysis 缺少分页信息")
        tier = document.get("tier")
        version = document.get("intelligence_index_version")
        total = paging.get("total_pages")
        if (tier not in {"free", "pro", "commercial"} or type(paging.get("page")) is not int
                or paging["page"] != page or type(total) is not int or not page <= total <= 100
                or paging.get("has_more") is not (page < total)
                or not isinstance(document.get("data"), list)):
            raise ValueError("Artificial Analysis API 返回未知的版本或分页格式")
        number(version, "intelligence_index_version", low=0)
        size = paging.get("page_size")
        if strict or size is not None:
            count(size, "page_size", 1)
        versions = document.get("evaluation_versions")
        composition = document.get("intelligence_index_evaluations")
        if (versions is not None and not isinstance(versions, dict)) or (
                composition is not None and not isinstance(composition, list)):
            raise ValueError("Artificial Analysis 指标版本字段无效")
        published_total = paging.get("total")
        if published_total is not None:
            count(published_total, "total", 1)
        current = {"tier": tier, "intelligence_index_version": version, "pages": total,
                   "page_size": size, "evaluation_versions": versions,
                   "intelligence_index_evaluations": composition, "total": published_total}
        if metadata and metadata != current:
            raise ValueError("Artificial Analysis 分页期间数据版本已变化，请重新获取")
        metadata = current
        rows = document["data"]
        if size is not None and (len(rows) > size or (strict and page < total and len(rows) != size)):
            raise ValueError("Artificial Analysis 分页记录数不完整")
        for record in rows:
            if not isinstance(record, dict):
                raise ValueError("Artificial Analysis 模型格式无效")
            record_id = record.get("id")
            if (not isinstance(record_id, str) or not record_id.strip()
                    or not isinstance(record.get("slug"), str) or not record["slug"].strip()
                    or record_id in records):
                raise ValueError("Artificial Analysis 返回重复或不完整的模型 ID")
            records[record_id] = record
        if page == total:
            break
        page += 1
    if not records or (strict and not rows) or (published_total is not None and len(records) != published_total):
        raise ValueError("Artificial Analysis 返回空或不完整的数据集")
    return {"schema_version": 1, **metadata, "source_attribution": ATTRIBUTION,
            "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "data": list(records.values())}


def fetch_aa(observed_at, *, fetch=download):
    bundle, files = download_language_models(fetch)
    version = bundle["intelligence_index_version"]
    metrics = set()
    records = []
    for item in bundle["data"]:
        model = text(item.get("name"), "name")
        creator = item.get("model_creator")
        scores = item.get("evaluations")
        if not isinstance(creator, dict) or not isinstance(scores, dict):
            raise ValueError("Artificial Analysis 缺少模型厂商或 evaluations")
        effort, effort_label = model_effort(model)
        for metric, value in scores.items():
            if value is None:
                continue
            score = number(value, metric)
            metrics.add(metric)
            metric_version = (bundle["evaluation_versions"] or {}).get(metric)
            if metric == INDEX:
                metric_version = format(Decimal(str(version)).normalize(), "f")
            elif metric_version is not None:
                metric_version = str(metric_version)
            data = {"model": model, "vendor": creator.get("name"), "benchmark": metric,
                    "score": score, "raw_score": score,
                    "score_unit": "index" if metric.endswith("_index") else "source_defined",
                    "axis": "composite_intelligence" if metric == INDEX else "aa_evaluation",
                    "benchmark_version": metric_version, "intelligence_index_version": version,
                    "evaluated_on": None, "effort": effort, "effort_source_label": effort_label,
                    "source_model_id": item["id"], "source_model_slug": item["slug"],
                    "model_release_on": date_part(item.get("release_date"))}
            records.append(benchmark_record("artificial_analysis", LANGUAGE_MODELS, observed_at,
                                            (item["id"], metric, metric_version, effort), data))
    if INDEX not in metrics:
        raise ValueError("Artificial Analysis 快照缺少 Intelligence Index 有效成绩")
    source = {"id": "artificial_analysis", "owner": "Artificial Analysis", "publisher_id": "artificial_analysis",
              "url": ATTRIBUTION["url"], "kind": "benchmark", "mode": "authorized_api",
              "results_attribution": {**ATTRIBUTION, "source_url": LANGUAGE_MODELS, "terms_url": TERMS}}
    return BenchmarkBatch([source], records, files, files_revision(files),
                          {"models": len(bundle["data"]), "pages": bundle["pages"],
                           "model_inventory": {item["id"]: item["name"] for item in bundle["data"]},
                           "metrics": sorted(metrics), "intelligence_index_version": version,
                           "evaluation_versions": bundle["evaluation_versions"]})
