import re
from datetime import date, datetime, timezone
from urllib.parse import urlsplit

from .store import is_public_https, stable_id


def add_x_lead(store, source_id, post_url, published_on, title, note):
    source = store.source(source_id)
    if not source or source["kind"] != "independent_social":
        raise ValueError("请使用来源清单中已登记的 X 账号")
    parsed = urlsplit(post_url)
    match = re.fullmatch(r"/([A-Za-z0-9_]{1,15})/status/([0-9]{8,24})/?", parsed.path)
    expected = urlsplit(source["url"]).path.strip("/")
    if (not is_public_https(post_url) or parsed.hostname not in ("x.com", "twitter.com")
            or not match or match[1].casefold() != expected.casefold()):
        raise ValueError("推文链接必须对应已登记账号")
    if date.fromisoformat(published_on).isoformat() != published_on:
        raise ValueError("推文日期请使用 YYYY-MM-DD")
    title = title.strip()
    note = note.strip()
    if not 1 <= len(title) <= 200 or not 1 <= len(note) <= 300:
        raise ValueError("请输入简短的标题和自己的核对摘要")
    post_id = match[2]
    record_id = stable_id(source_id, post_id)
    record = {
        "id": record_id, "kind": "source_entry", "source_id": source_id,
        "source_url": f"https://x.com/{expected}/status/{post_id}",
        "observed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "data": {"title": title, "excerpt": note, "published_on": published_on,
                 "locator": f"@{expected} / {post_id}", "method": "manual_x_lead"},
    }
    return {"source_entry_id": record_id, **store.import_crawl(source_id, [record])}
