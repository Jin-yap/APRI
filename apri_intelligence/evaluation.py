import hashlib
import json
import time
from collections import Counter
from pathlib import Path

from .extraction import NEGATIVE, PROMPT, SCHEMA, TYPES, extract

METHODS = ("rules", "llm", "hybrid")
EVENT_FIELDS = ("product", "version", "published_on", "release_channel")


def ratio(n, d):
    return round(n / d, 6) if d else None


def measures(tp, fp, fn):
    return {"precision": ratio(tp, tp + fp), "recall": ratio(tp, tp + fn),
            "f1": ratio(2 * tp, 2 * tp + fp + fn), "tp": tp, "fp": fp, "fn": fn}


def corpus_split(corpus, split):
    labels = corpus["labels"]
    records = corpus["records"]
    ids = {row["id"] for row in records}
    if len(ids) != len(records) or ids != labels.keys():
        raise ValueError("标注集 ID 重复或未和数据条目对应")
    if any(entry["fields"]["event_type"] not in TYPES or entry["split"] not in {"dev", "test"}
           for entry in labels.values()):
        raise ValueError("标注分类或开发/测试分组无效")
    selected = [row for row in records if labels[row["id"]]["split"] == split]
    if not selected:
        raise ValueError("选中的标注集为空")
    return {**corpus, "records": selected}, {row["id"]: labels[row["id"]] for row in selected}


def metrics(labels, predictions):
    by_id = {row["source_entry_id"]: row for row in predictions}
    if set(by_id) != set(labels) or len(by_id) != len(predictions):
        raise ValueError("预测必须与标注集一一对应")
    pair_counts, errors, field_scores = Counter(), [], {}
    evidence = positive_predictions = confirmed = 0
    for key in EVENT_FIELDS:
        field_scores[key] = Counter(annotated=0, exact=0, emitted=0)
    for identifier, label in labels.items():
        expected = label["fields"]
        row = by_id[identifier]
        category = expected["event_type"]
        actual = row["event_type"] if row["raw_prediction"] is not None else "error"
        pair_counts[category, actual] += 1
        if category != NEGATIVE:
            for key in EVENT_FIELDS:
                if key not in expected:
                    continue
                normalized = lambda value: " ".join(value.casefold().split()) if isinstance(value, str) else value
                field_scores[key]["annotated"] += 1
                field_scores[key]["emitted"] += int(actual not in {"error", NEGATIVE} and row[key] is not None)
                field_scores[key]["exact"] += int(actual == category and normalized(row[key]) ==
                                                  normalized(expected[key]))
        if actual not in {NEGATIVE, "error"}:
            positive_predictions += 1
            evidence += int(bool(row["evidence"]["claim"]))
            confirmed += int(bool(row["review_proposal"]))
        if actual != category or row["issues"]:
            errors.append({"source_entry_id": identifier, "expected": category, "actual": actual,
                           "issues": row["issues"]})
    by_type = {}
    for label in sorted(TYPES):
        tp = pair_counts[label, label]
        fp = sum(n for (gold, pred), n in pair_counts.items() if pred == label and gold != label)
        fn = sum(n for (gold, pred), n in pair_counts.items() if gold == label and pred != label)
        by_type[label] = measures(tp, fp, fn)
    tp = sum(n for (gold, pred), n in pair_counts.items() if gold != NEGATIVE and pred not in {NEGATIVE, "error"})
    fp = sum(n for (gold, pred), n in pair_counts.items() if gold == NEGATIVE and pred not in {NEGATIVE, "error"})
    fn = sum(n for (gold, pred), n in pair_counts.items() if gold != NEGATIVE and pred in {NEGATIVE, "error"})
    per_type_f1 = [row["f1"] for row in by_type.values() if row["tp"] + row["fn"]]
    return {
        "documents": len(labels), "release_detection": measures(tp, fp, fn),
        "class_accuracy": ratio(sum(pair_counts[k, k] for k in TYPES), len(labels)),
        "class_macro_f1": ratio(sum(per_type_f1), len(per_type_f1)),
        "by_type": by_type, "confusion": [{"gold": g, "prediction": p, "count": n}
                                         for (g, p), n in sorted(pair_counts.items())],
        "fields": {key: dict(value, exact_rate=ratio(value["exact"], value["annotated"]))
                   for key, value in field_scores.items()},
        "positive_predictions": positive_predictions, "literal_evidence_count": evidence,
        "literal_evidence_rate": ratio(evidence, positive_predictions), "review_proposals": confirmed,
        "technical_failures": sum(n for (_, p), n in pair_counts.items() if p == "error"),
        "errors": errors,
    }


def run_benchmark(corpus, models, client, *, split="test", methods=METHODS, batch_size=4,
                  progress=None, retry_llm=None):
    selected, labels = corpus_split(corpus, split)
    result = {"schema_version": 1, "split": split, "documents": len(labels),
              "annotation_status": corpus.get("annotation_status"),
              "model": client.model if client else None, "batch_size": batch_size,
              "corpus_sha256": hashlib.sha256(json.dumps(corpus, sort_keys=True).encode()).hexdigest(),
              "prompt_sha256": hashlib.sha256(PROMPT.encode()).hexdigest(),
              "ollama_schema_sha256": hashlib.sha256(json.dumps(SCHEMA, sort_keys=True).encode()).hexdigest(),
              "methods": {}}
    for method in methods:
        start = time.perf_counter()
        predictions = []
        for row in extract(selected, models, method, client=client, batch_size=batch_size):
            predictions.append(row)
            if progress:
                progress(method, len(predictions), len(labels))
        trial = {"elapsed_seconds": round(time.perf_counter() - start, 3),
                 "metrics": metrics(labels, predictions), "predictions": predictions}
        if method == "llm" and retry_llm is not None:
            recover_baseline(trial, selected, labels, models, retry_llm, batch_size, progress)
        result["methods"][method] = trial
    return result


def recover_baseline(trial, selected, labels, models, client, batch_size, progress):
    """Retry technical failures with structured JSON. Keep every valid first prediction."""
    predictions = trial["predictions"]
    failed = {row["source_entry_id"] for row in predictions if row["raw_prediction"] is None}
    trial["first_pass"] = {"technical_failures": len(failed), "duration_seconds": trial["elapsed_seconds"],
                           "metrics": trial["metrics"]}
    if not failed:
        return
    subset = {**selected, "records": [row for row in selected["records"] if row["id"] in failed]}
    start = time.perf_counter()
    recovered = {}
    for i, row in enumerate(extract(subset, models, "llm", client=client, batch_size=batch_size), 1):
        if row["raw_prediction"] is not None:
            recovered[row["source_entry_id"]] = row
        if progress:
            progress("llm_retry", i, len(failed))
    elapsed = round(time.perf_counter() - start, 3)
    trial["format_retry"] = {"attempted": len(failed), "recovered": len(recovered), "seconds": elapsed,
                             "batch_size": batch_size, "transport": "json_schema_without_rule_hints_for_direct_llm"}
    trial["elapsed_seconds"] = round(trial["elapsed_seconds"] + elapsed, 3)
    trial["predictions"] = [recovered.get(row["source_entry_id"], row) for row in predictions]
    trial["metrics"] = metrics(labels, trial["predictions"])
