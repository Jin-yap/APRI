import json
from datetime import datetime, timedelta, timezone
from http.client import HTTPException
from pathlib import Path
from zipfile import BadZipFile

from .aa import api_key, fetch_aa
from .benchmark_arena import fetch_arena
from .benchmark_epoch import fetch_epoch
from .benchmark_io import BenchmarkAccessError
from .benchmark_terminal import fetch_terminal
from .store import observation_time


FEEDS = {"arena": fetch_arena, "terminal_bench": fetch_terminal,
         "epoch_ai": fetch_epoch, "artificial_analysis": fetch_aa}


def update_benchmarks(store, source, config_path, *, due=False, adapters=None):
    config = json.loads(Path(config_path).read_text(encoding="utf-8-sig"))
    if (not isinstance(config, dict) or set(config) != set(FEEDS)
            or any(type(hours) is not int or not 1 <= hours <= 720 for hours in config.values())):
        raise ValueError("评测配置必须为每个来源指定 1 至 720 小时的整数更新周期")
    adapters = FEEDS if adapters is None else adapters
    results = []
    for feed in FEEDS if source == "all" else (source,):
        now = datetime.now(timezone.utc)
        interval = timedelta(hours=config[feed])
        previous = store.last_benchmark_run(feed) if due else None
        if previous:
            delay = interval
            if previous["status"] == "failed" and previous.get("http_status") not in {401, 403, 429}:
                delay = min(interval, timedelta(hours=1))
            if previous.get("retry_after_seconds") is not None:
                delay = max(delay, timedelta(seconds=previous["retry_after_seconds"]))
            if now < observation_time(previous["finished_at"]) + delay:
                results.append({"feed": feed, "status": "not_due"})
                continue
        if feed == "artificial_analysis" and source == "all" and not api_key():
            results.append({"feed": feed, "status": "unconfigured"})
            continue
        started = now.isoformat(timespec="microseconds")
        try:
            result = store.import_benchmarks(feed, started, adapters[feed](started))
        except (OSError, ValueError, KeyError, TypeError, AttributeError, ArithmeticError,
                BadZipFile, ImportError, HTTPException) as error:
            result = {"feed": feed, "status": "failed",
                      "reason": str(error) if isinstance(error, ValueError) else type(error).__name__}
            if isinstance(error, BenchmarkAccessError):
                result["http_status"] = error.status
                if error.retry_after is not None:
                    result["retry_after_seconds"] = error.retry_after
            result["run_id"] = store.log_benchmark_failure(started, result)
        results.append(result)
    return results
