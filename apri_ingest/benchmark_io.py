import hashlib
import json
import math
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .store import canonical_json, is_public_https, stable_id


MAX_RESPONSE = 24 * 1024 * 1024
MAX_DOWNLOAD = 128 * 1024 * 1024
EFFORT = re.compile(
    r"(?:minimal|light|low|medium|standard|high|xhigh|xxhigh|extra high|max|promax|"
    r"none|thinking|non.thinking|no.thinking|\d+k)", re.I
)


class BenchmarkAccessError(ValueError):
    def __init__(self, status, retry_after=None):
        self.status = status
        self.retry_after = retry_after
        super().__init__(f"评测来源返回 HTTP {status}")


class BenchmarkRedirect(HTTPRedirectHandler):
    def __init__(self, hosts, *, authenticated=False):
        self.hosts = hosts
        self.authenticated = authenticated

    def redirect_request(self, req, fp, code, msg, headers, new_url):
        if (not is_public_https(new_url) or urlsplit(new_url).hostname not in self.hosts
                or self.authenticated or req.get_method() != "GET"):
            raise ValueError("评测端点返回未配置的跳转")
        return super().redirect_request(req, fp, code, msg, headers, new_url)


def download(url, *, redirect_hosts=(), headers=None, post=None, user_agent="APRI-Benchmarks/1.0",
             accept_language=None):
    if not is_public_https(url):
        raise ValueError("评测地址必须为公开格式的 HTTPS URL")
    request_headers = {"User-Agent": user_agent, "Accept-Encoding": "identity"}
    if accept_language:
        request_headers["Accept-Language"] = accept_language
    request_headers.update(headers or {})
    body = None
    if post is not None:
        body = canonical_json(post).encode("utf-8")
        request_headers["Content-Type"] = "application/json"
    request = Request(url, data=body, headers=request_headers)
    opener = build_opener(BenchmarkRedirect(
        {urlsplit(url).hostname, *redirect_hosts}, authenticated=bool(headers),
    ))
    try:
        with opener.open(request, timeout=18) as response:
            content = response.read(MAX_RESPONSE + 1)
            length = response.headers.get("Content-Length")
            if (not content or response.status != 200 or len(content) > MAX_RESPONSE
                    or (length and length.isdecimal() and int(length) != len(content))):
                raise ValueError("评测响应为空、超出限制或传输不完整")
    except HTTPError as error:
        header = error.headers.get("Retry-After", "") if error.headers else ""
        retry = None
        if header.isdecimal() and len(header) <= 9:
            retry = int(header)
        elif header:
            try:
                retry = max(0, int((parsedate_to_datetime(header) - datetime.now(timezone.utc)).total_seconds()))
            except (TypeError, ValueError, OverflowError):
                pass
        error.close()
        raise BenchmarkAccessError(error.code, retry) from None
    return content


@dataclass
class BenchmarkBatch:
    sources: list
    records: list
    files: dict
    revision: str
    details: dict


def sha256(body):
    return hashlib.sha256(body).hexdigest()


def files_revision(files):
    return sha256(canonical_json({url: sha256(body) for url, body in files.items()}).encode())


def json_object(body):
    obj = json.loads(body)
    if not isinstance(obj, dict):
        raise ValueError("评测响应不是 JSON 对象")
    return obj


def text(value, field):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"评测原始字段 {field} 为空或格式错误")
    return value


def number(value, field, *, optional=False, low=None, high=None):
    if optional and value is None:
        return None
    if (type(value) not in (int, float) or not math.isfinite(value)
            or (low is not None and value < low) or (high is not None and value > high)):
        raise ValueError(f"评测原始数值 {field} 无效")
    return value


def count(value, field, minimum=0):
    if type(value) is not int or value < minimum:
        raise ValueError(f"评测原始计数 {field} 无效")
    return value


def date_part(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")).date().isoformat() if value else None


def model_effort(model, *, separator=None):
    if separator:
        label = model.rpartition(separator)[2] if separator in model else None
    else:
        match = re.search(r"\(([^()]+)\)\s*$", model)
        label = match[1] if match else None
    if label and EFFORT.fullmatch(label):
        return label.lower(), label
    return None, None


def benchmark_record(source, url, observed_at, identity, data):
    return {"kind": "benchmark_result", "id": stable_id(source, canonical_json(identity)),
            "source_id": source, "source_url": url, "observed_at": observed_at, "data": data}


def interval(value, lower, upper, field):
    if (lower is None) != (upper is None) or (lower is not None and not lower <= value <= upper):
        raise ValueError(f"评测置信区间 {field} 无效")
    return lower, upper
