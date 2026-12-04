import re
import xml.etree.ElementTree as ET
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
from html import unescape
from urllib.error import HTTPError
from urllib.parse import quote, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from urllib.robotparser import RobotFileParser

from bs4 import BeautifulSoup

from .store import is_public_https, stable_id


USER_AGENT = "APRI-PublicSourceMonitor/0.1"
MAX_BYTES = 4 * 1024 * 1024
DATE_RE = re.compile(r"\b(20\d{2}-\d{2}-\d{2})\b")
NO_SPACE = re.compile(r"\s+")
MARKDOWN_DATE = re.compile(r"^##\s+([A-Za-z]+)\s+(\d{1,2}),\s+(20\d{2})\b")
MARKDOWN_ANCHOR = re.compile(r'{%\s*id="([A-Za-z0-9_-]+)"\s*%}')
MARKDOWN_BULLET = re.compile(r"^[-*]\s+(.+)")
MARKDOWN_LABEL = re.compile(r"^\*\*(.+?)\*\*:?\s*(.*)$")
MARKDOWN_LINK = re.compile(r"\[([^\[\]]+)\]\([^)]*\)")
BACKTICK = chr(96)
MONTHS = {name: i for i, name in enumerate(
    ("january", "february", "march", "april", "may", "june",
     "july", "august", "september", "october", "november", "december"), 1)}
HTTP_ADAPTERS = {
    "deepseek_updates": ("https://api-docs.deepseek.com/zh-cn/updates/", "html"),
    "anthropic_platform": ("https://platform.claude.com/docs/en/release-notes/feed.xml", "rss"),
    "google_api": ("https://aistudio.google.com/docs/changelog.md", "markdown"),
    "openai_news": ("https://openai.com/news/rss.xml", "rss"),
    "kimi_research": ("https://www.kimi.com/en/blog/", "kimi"),
    "zhipu_platform": ("https://docs.bigmodel.cn/cn/update/new-releases.md", "zhipu"),
    "bailian_releases": ("https://help.aliyun.com/zh/model-studio/newly-released-models", "bailian"),
}
FEED_LINK_HOSTS = {
    "anthropic_platform": {"platform.claude.com", "docs.anthropic.com", "www.anthropic.com"},
    "openai_news": {"openai.com", "www.openai.com"},
}


def tidy(value):
    return NO_SPACE.sub(" ", value or "").strip()


def iso_day(value):
    text = (value or "").strip()
    if not text:
        return None
    match = DATE_RE.search(text)
    try:
        if match:
            return date.fromisoformat(match.group(1)).isoformat()
        if re.match(r"^20\d{2}-\d{2}-\d{2}[T ]", text):
            return datetime.fromisoformat(text.replace("Z", "+00:00")).date().isoformat()
        return parsedate_to_datetime(text).date().isoformat()
    except (TypeError, ValueError, AttributeError, OverflowError):
        return None


def source_entry(source_id, identity, url, title, day, excerpt, observed_at, locator=None):
    return {
        "id": stable_id(source_id, identity),
        "kind": "source_entry",
        "source_id": source_id,
        "source_url": url,
        "observed_at": observed_at,
        "data": {
            "title": title, "published_on": day, "excerpt": tidy(excerpt)[:140],
            "locator": locator, "review_state": "unclassified", "method": "live_public_fetch",
        },
    }


def parse_deepseek(payload, url, observed_at):
    soup = BeautifulSoup(payload, "html.parser")
    content = (soup.select_one(".theme-doc-markdown") or soup.select_one("article")
               or soup.select_one("main"))
    if content is None:
        raise ValueError("DeepSeek 更新页没有找到正文")
    day = None
    entry = None
    records = []

    def flush():
        if entry is not None:
            title, anchor, body = entry
            loc = anchor or f"{day} / {title}"
            link = urljoin(url, "#" + quote(anchor)) if anchor else url
            records.append(source_entry(
                "deepseek_updates", f"{day}/{loc}", link, title, day,
                " ".join(body), observed_at, loc,
            ))

    for item in content.find_all(["h2", "h3", "p", "ul", "ol"]):
        if item.name in ("h2", "h3"):
            for link in item.select("a.hash-link, a.header-anchor"):
                link.decompose()
        text = tidy(item.get_text(" ", strip=True))
        if item.name == "h2":
            flush()
            entry = None
            day = iso_day(text)
        elif item.name == "h3":
            flush()
            entry = (text, item.get("id"), []) if day and text else None
        elif entry is not None and text and item.find_parent(["ul", "ol"]) is None:
            entry[2].append(text)
    flush()
    if not records:
        raise ValueError("DeepSeek 页面未解析出带日期的标题，检查页面结构")
    return records


def _tag(name):
    return name.rsplit("}", 1)[-1].lower()


def parse_feed(payload, url, observed_at, source_id):
    if re.search(br"<!\s*(?:DOCTYPE|ENTITY)\b", payload, re.IGNORECASE):
        raise ValueError("RSS 包含不支持的 XML 声明")
    root = ET.fromstring(payload)
    records = []
    for node in root.iter():
        if _tag(node.tag) not in ("item", "entry"):
            continue
        tags = {_tag(item.tag): item for item in node}

        def item_text(*names):
            for name in names:
                item = tags.get(name)
                if item is not None and item.text:
                    return item.text.strip()
            return ""

        title = tidy(unescape(item_text("title")))
        link = next((item for item in node if _tag(item.tag) == "link"
                     and item.get("rel", "alternate") == "alternate"), None)
        href = (link.get("href") or link.text or "").strip() if link is not None else ""
        if not title or not href:
            continue
        target = urljoin(url, href)
        if not is_public_https(target) or urlsplit(target).hostname not in FEED_LINK_HOSTS[source_id]:
            continue
        day = iso_day(item_text("pubdate", "published"))
        updated = iso_day(item_text("updated"))
        uid = item_text("guid", "id") or f"{target}/{day or updated}/{title}"
        body = BeautifulSoup(item_text("description", "summary", "encoded", "content"), "html.parser")
        record = source_entry(
            source_id, uid, target, title, day,
            body.get_text(" ", strip=True), observed_at, uid,
        )
        if updated:
            record["data"]["updated_on"] = updated
        records.append(record)
    if not records:
        raise ValueError(f"{source_id} 订阅源未解析出公开文章")
    return records


def markdown_text(value):
    linked = MARKDOWN_LINK.sub(r"\1", value)
    return tidy(linked.replace("**", "").replace(BACKTICK, ""))


def parse_google_changelog(payload, url, observed_at):
    day = anchor = entry = fence = None
    records = []
    identities = set()
    document_url = url.removesuffix(".md")

    def flush():
        if entry is None:
            return
        title, body = entry
        identity = f"{day}/{title.casefold()}"
        if identity in identities:
            return
        identities.add(identity)
        target = f"{document_url}#{anchor}" if anchor else document_url
        records.append(source_entry("google_api", identity, target, title, day,
                                    markdown_text(" ".join(body)), observed_at,
                                    f"{day} / {title}"))

    for line in payload.decode("utf-8-sig").splitlines():
        stripped = line.lstrip()
        marker = stripped[:3]
        if fence:
            if marker == fence and not stripped.lstrip(marker[0]).strip():
                fence = None
            continue
        if marker in (BACKTICK * 3, "~~~"):
            fence = marker
            continue
        if line.startswith("## "):
            flush()
            day = anchor = entry = None
            match = MARKDOWN_DATE.match(line)
            if match and match[1].lower() in MONTHS:
                try:
                    day = date(int(match[3]), MONTHS[match[1].lower()], int(match[2])).isoformat()
                except ValueError:
                    continue
                anchor_match = MARKDOWN_ANCHOR.search(line)
                anchor = anchor_match[1] if anchor_match else None
            continue
        if day is None:
            continue
        bullet = MARKDOWN_BULLET.match(line)
        if bullet:
            flush()
            label = MARKDOWN_LABEL.match(bullet[1])
            title = markdown_text(label[1] if label else bullet[1])[:170]
            body = label[2] if label else bullet[1]
            entry = (title, [body]) if title else None
        elif entry and stripped and not stripped.startswith(("{%", "<!--")):
            entry[1].append(stripped)
    flush()
    if not records:
        raise ValueError("Gemini 更新日志没有解析出带日期的条目，检查页面结构")
    return records


def parse_kimi(payload, url, observed_at):
    soup = BeautifulSoup(payload.decode("utf-8-sig"), "html.parser")
    records = {}
    for card in soup.select("main .menu-card"):
        heading = card.select_one(".card-title")
        published = card.select_one(".card-date")
        link = card.select_one("a[href]")
        if heading is None or published is None or link is None:
            continue
        day = iso_day(published.get_text(strip=True))
        title = heading.get_text(" ", strip=True)
        article = urljoin(url, link["href"])
        parsed = urlsplit(article)
        if (day and title and parsed.hostname == urlsplit(url).hostname
                and parsed.path.startswith("/en/blog/") and parsed.path != "/en/blog/"
                and is_public_https(article)):
            canonical = parsed._replace(query="", fragment="").geturl()
            records[canonical] = source_entry(
                "kimi_research", canonical, canonical, title, day, "", observed_at, day,
            )
    if not records:
        raise ValueError("Kimi 研究页没有解析出带日期的条目")
    return list(records.values())


ZHIPU_DATE = re.compile(r"^\*\*(20\d{2})-(\d{1,2})-(\d{1,2})\*\*[ \t]*$", re.MULTILINE)
ZHIPU_LINK = re.compile(r"\[[^\]]+\]\((https://docs\.bigmodel\.cn/[^)\s]+)\)")


def parse_zhipu(payload, url, observed_at):
    rendered = payload.decode("utf-8-sig").replace("\r\n", "\n")
    blocks = list(ZHIPU_DATE.finditer(rendered))
    page = url.removesuffix(".md")
    records = {}
    for index, match in enumerate(blocks):
        try:
            day = date(*(int(value) for value in match.groups())).isoformat()
        except ValueError:
            continue
        end = blocks[index + 1].start() if index + 1 < len(blocks) else len(rendered)
        lines = [line.strip() for line in rendered[match.end():end].splitlines() if line.strip()]
        if not lines:
            continue
        title = markdown_text(lines[0])
        reference = ZHIPU_LINK.search("\n".join(lines[1:]))
        identity = f"{day}/{reference.group(1).removesuffix('.md') if reference else title}"
        excerpt = " ".join(markdown_text(line.lstrip("*- ")) for line in lines[1:] if line.startswith(("* ", "- ")))
        records[identity] = source_entry(
            "zhipu_platform", identity, page, title, day, excerpt, observed_at, f"{day} / {title}",
        )
    if not records:
        raise ValueError("智谱发布记录没有解析出带日期的条目")
    return list(records.values())


def parse_bailian(payload, url, observed_at):
    soup = BeautifulSoup(payload.decode("utf-8-sig"), "html.parser")
    records = {}
    for update in soup.select(".rkb-update[id]"):
        day_label = update.select_one(".rkb-update-label")
        body = update.select_one(".rkb-update-body")
        region = update.find_parent("section", id=True)
        day = iso_day(day_label.get_text(" ", strip=True)) if day_label else None
        if body is None or day is None or region is None:
            continue
        anchor = update["id"]
        occurrence = {}
        for heading in body.find_all("h4", recursive=False):
            title = heading.get_text(" ", strip=True)
            if not re.search(r"qwen|通义", title, re.IGNORECASE):
                continue
            parts = []
            for element in heading.find_next_siblings():
                if element.name in {"h4", "hr"}:
                    break
                if element.name in {"p", "ul", "ol"}:
                    parts.append(element.get_text(" ", strip=True))
            occurrence[title] = occurrence.get(title, 0) + 1
            identity = f"{anchor}/{title}/{occurrence[title]}"
            records[identity] = source_entry(
                "bailian_releases", identity, f"{url}#{quote(anchor, safe='-_.')}", title, day,
                " ".join(parts), observed_at, f"{region['id']} / {day} / {title}",
            )
    if not records:
        raise ValueError("阿里云百炼发布页没有解析出带日期的通义记录")
    return list(records.values())


class SameHostRedirect(HTTPRedirectHandler):
    def __init__(self, host):
        self.host = host

    def redirect_request(self, req, fp, code, msg, headers, new_url):
        if not is_public_https(new_url) or urlsplit(new_url).hostname != self.host:
            raise ValueError("采集端点跳转到未配置的站点，先核对来源")
        return super().redirect_request(req, fp, code, msg, headers, new_url)


def get_public(opener, url, extra_headers=None):
    headers = {"User-Agent": USER_AGENT}
    headers.update(extra_headers or {})
    request = Request(url, headers=headers, method="GET")
    with opener.open(request, timeout=12) as response:
        body = response.read(MAX_BYTES + 1)
        if len(body) > MAX_BYTES:
            raise ValueError("来源响应超过 4 MiB")
        return body, response.headers


def verify_robots(opener, url):
    robots_url = urljoin(url, "/robots.txt")
    try:
        body, _ = get_public(opener, robots_url)
    except HTTPError as error:
        if error.code == 404:
            return
        raise
    rules = RobotFileParser()
    rules.parse(body.decode("utf-8-sig", errors="replace").splitlines())
    if not rules.can_fetch(USER_AGENT, url):
        raise ValueError("来源 robots.txt 不允许此采集端点")


def crawl_source(store, source_id, limit):
    source = store.source(source_id)
    if not source:
        raise ValueError("请先导入数据快照以登记来源")
    url, channel = HTTP_ADAPTERS[source_id]
    opener = build_opener(SameHostRedirect(urlsplit(url).hostname))
    verify_robots(opener, url)
    etag, modified = store.state(source_id)
    headers = {}
    if etag:
        headers["If-None-Match"] = etag
    if modified:
        headers["If-Modified-Since"] = modified
    try:
        body, response_headers = get_public(opener, url, headers)
    except HTTPError as error:
        if error.code == 304:
            return {"source": source_id, "status": "not_modified"}
        raise
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if channel == "rss":
        records = parse_feed(body, url, now, source_id)
    elif channel == "markdown":
        records = parse_google_changelog(body, url, now)
    elif channel == "kimi":
        records = parse_kimi(body, url, now)
    elif channel == "zhipu":
        records = parse_zhipu(body, url, now)
    elif channel == "bailian":
        records = parse_bailian(body, url, now)
    else:
        records = parse_deepseek(body, url, now)
    if channel in {"kimi", "zhipu", "bailian"}:
        records.sort(key=lambda item: item["data"]["published_on"], reverse=True)
    partial = limit is not None and len(records) > limit
    stats = store.import_crawl(
        source_id, records[:limit],
        response_headers.get("ETag") if not partial else None,
        response_headers.get("Last-Modified") if not partial else None,
    )
    return {"source": source_id, "status": "ok", **stats}
