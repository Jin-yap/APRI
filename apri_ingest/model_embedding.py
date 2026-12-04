import json
import math
import re
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from .model_identity import dimension_conflict, explicit_conflict, vendor_key


LOCAL_EMBEDDINGS = "http://127.0.0.1:11434/api/embed"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError("本机 Embedding 接口返回意外跳转")


def ollama_vectors(model, names):
    if (not isinstance(model, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:-]{0,95}", model)
            or "cloud" in model.casefold()):
        raise ValueError("请指定本机已安装的 Embedding 模型")
    body = json.dumps({"model": model, "input": names, "truncate": False}).encode("utf-8")
    request = Request(LOCAL_EMBEDDINGS, data=body, headers={"Content-Type": "application/json"})
    with build_opener(ProxyHandler({}), NoRedirect()).open(request, timeout=20) as response:
        raw = response.read(4 * 1024 * 1024 + 1)
    if len(raw) > 4 * 1024 * 1024:
        raise ValueError("Embedding 响应超过大小限制")
    document = json.loads(raw)
    return document.get("embeddings") if isinstance(document, dict) else None


def unit_vectors(values, count):
    if not isinstance(values, list) or len(values) != count:
        raise ValueError("Embedding 响应数量不符")
    dim = len(values[0]) if isinstance(values[0], list) else 0
    if not 1 <= dim <= 8192:
        raise ValueError("Embedding 维数无效")
    normalized = []
    for vector in values:
        if (not isinstance(vector, list) or len(vector) != dim
                or not all(type(value) in (float, int) and math.isfinite(value) for value in vector)):
            raise ValueError("Embedding 向量不完整")
        magnitude = math.hypot(*vector)
        if not magnitude or not math.isfinite(magnitude):
            raise ValueError("Embedding 向量长度无效")
        normalized.append([value / magnitude for value in vector])
    return normalized


def embedding_suggestions(candidate, models, model, *, embed=ollama_vectors):
    if not candidate["vendor"] or candidate["status"] != "needs_review":
        return []
    eligible = [row for row in models if vendor_key(row["vendor"]) == candidate["vendor"]
                and not dimension_conflict(candidate["name"], row["name"])
                and not explicit_conflict(candidate["explicit_version"], candidate["model_stage"], row)][:40]
    if not eligible:
        return []
    names = [candidate["name"], *(row["name"] for row in eligible)]
    first, *vectors = unit_vectors(embed(model, names), len(names))
    scored = [{"model_id": row["model_id"], "name": row["name"], "method": "embedding",
               "similarity": round(max(-1, min(1, math.fsum(a * b for a, b in zip(first, vector)))), 4)}
              for row, vector in zip(eligible, vectors)]
    return sorted(scored, key=lambda row: (-row["similarity"], row["model_id"]))[:5]
