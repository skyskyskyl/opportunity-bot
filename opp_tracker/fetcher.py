"""Multi-source fetching engine: Watch Pool diffing, RSS/Atom feeds, and Link Watcher."""

from __future__ import annotations

import gzip
import hashlib
import json
import re
import ssl
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urljoin, urlsplit

from .rules import detect_signals, diff_summary, extract_dates, score_item, strip_html
from .searcher import run_web_discovery
from .storage import (
    dedupe_key,
    load_items,
    load_seen,
    load_sources,
    normalize_record,
    normalize_url,
    save_items,
    save_last_run,
    save_sources,
    snapshots_dir,
    today_iso,
)

USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) StudentOppTracker/1.0"

FetchFn = Callable[[str], str]


def _read_response(req: urllib.request.Request, ctx: ssl.SSLContext, timeout: int) -> str:
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        raw = resp.read()
        if (resp.headers.get("Content-Encoding") or "").lower() == "gzip":
            raw = gzip.decompress(raw)
        charset = resp.headers.get_content_charset() or "utf-8"
    return raw.decode(charset, errors="replace")


def default_fetch(url: str, timeout: int = 12) -> str:
    """Fetch URL text with gzip support and TLS fallback for environments without CA bundle."""
    if url.startswith("file://"):
        local_path = Path(urlsplit(url).path)
        return local_path.read_text(encoding="utf-8")
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Encoding": "gzip",
        },
    )
    try:
        return _read_response(req, ssl.create_default_context(), timeout)
    except Exception as exc:  # noqa: BLE001
        if "CERTIFICATE_VERIFY_FAILED" not in str(exc):
            raise
        return _read_response(req, ssl._create_unverified_context(), timeout)


def _snap_path(data_dir: Path, url: str) -> Path:
    sdir = snapshots_dir(data_dir)
    sdir.mkdir(parents=True, exist_ok=True)
    key = normalize_url(url) or url
    return sdir / (hashlib.sha1(key.encode("utf-8")).hexdigest()[:12] + ".txt")


def _links_snap_path(data_dir: Path, source_id: str) -> Path:
    sdir = snapshots_dir(data_dir)
    sdir.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^a-zA-Z0-9_-]+", "_", source_id)[:40] or "src"
    return sdir / f"links_{safe}.json"


# ------------------------------------------------------------------ Watch Pool


def check_watch_pool(
    data_dir: Path,
    rows: list[dict[str, Any]],
    cfg: dict[str, Any],
    fetch_fn: FetchFn = default_fetch,
) -> dict[str, Any]:
    """Fetch all watch=True items, save denoised snapshots, compute diffs & signals."""
    watching = [r for r in rows if r.get("watch") and r.get("url")]
    changed: list[dict[str, Any]] = []
    errors: list[str] = []
    logs: list[str] = []
    ignore_pats = cfg.get("ignore_line_patterns") or []

    if not watching:
        logs.append("[watch] 观察池为空")
        return {"checked": 0, "changed": changed, "errors": errors, "logs": logs}

    for r in watching:
        url = r["url"]
        try:
            page = fetch_fn(url)
        except Exception as exc:  # noqa: BLE001
            msg = f"ERROR   {r.get('name')} ({url}): {type(exc).__name__}: {exc}"
            errors.append(msg)
            logs.append(msg)
            continue

        text = strip_html(page, ignore_line_patterns=ignore_pats)
        spath = _snap_path(data_dir, url)
        old_text = spath.read_text(encoding="utf-8") if spath.exists() else None
        spath.write_text(text, encoding="utf-8")

        r["last_checked"] = today_iso()
        signals = detect_signals(text, cfg)
        dates = extract_dates(text)
        r["signals"] = signals
        r["detected_dates"] = dates[:8]
        score_item(r, cfg, extra_text=text[:12000])

        if old_text is None:
            r["last_diff"] = ""
            logs.append(f"NEW     {r.get('name')} ({len(text)} chars) signals={signals}")
            if "OPEN_SIGNAL" in signals:
                changed.append(
                    {
                        "id": r["id"],
                        "name": r["name"],
                        "kind": r["kind"],
                        "url": r["url"],
                        "change_type": "OPEN_SIGNAL",
                        "summary": "首次抓取即检测到开放信号",
                        "signals": signals,
                        "detected_dates": dates[:5],
                    }
                )
        elif old_text == text:
            r["last_diff"] = ""
            logs.append(f"SAME    {r.get('name')}")
        else:
            summary = diff_summary(old_text, text)
            r["last_diff"] = summary
            logs.append(f"CHANGED {r.get('name')} | {summary}")
            if "OPEN_SIGNAL" in signals:
                logs.append(f"  SIGNAL OPEN_SIGNAL detected on {r.get('name')}")
            changed.append(
                {
                    "id": r["id"],
                    "name": r["name"],
                    "kind": r["kind"],
                    "url": r["url"],
                    "change_type": "OPEN_SIGNAL" if "OPEN_SIGNAL" in signals else "CHANGED",
                    "summary": summary or "页面内容已更新",
                    "signals": signals,
                    "detected_dates": dates[:5],
                }
            )

    return {"checked": len(watching), "changed": changed, "errors": errors, "logs": logs}


# ------------------------------------------------------------------ RSS / Atom


def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower() if "}" in tag else tag.lower()


def _child_text(elem: ET.Element, *names: str) -> str:
    wanted = {n.lower() for n in names}
    for child in elem:
        if _local_tag(child.tag) in wanted:
            if child.text and child.text.strip():
                return child.text.strip()
    return ""


def parse_feed_xml(xml_text: str) -> list[dict[str, str]]:
    """Parse RSS 2.0 or Atom XML into a list of {title, url, summary, published} dicts."""
    root = ET.fromstring(xml_text.strip())
    entries: list[dict[str, str]] = []
    root_name = _local_tag(root.tag)

    if root_name == "rss" or root_name == "rdf":
        items = [el for el in root.iter() if _local_tag(el.tag) == "item"]
        for item in items:
            title = _child_text(item, "title")
            link = _child_text(item, "link", "guid")
            summary = _child_text(item, "description", "summary", "encoded")
            pub = _child_text(item, "pubdate", "date", "published")
            if title or link:
                entries.append(
                    {
                        "title": strip_html(title) if "<" in title else title,
                        "url": link.strip(),
                        "summary": strip_html(summary)[:500],
                        "published": pub.strip(),
                    }
                )
    elif root_name == "feed":
        for entry in root:
            if _local_tag(entry.tag) != "entry":
                continue
            title = _child_text(entry, "title")
            summary = _child_text(entry, "summary", "content")
            pub = _child_text(entry, "updated", "published")
            link = ""
            for child in entry:
                if _local_tag(child.tag) == "link":
                    href = (child.attrib.get("href") or "").strip()
                    rel = (child.attrib.get("rel") or "alternate").strip().lower()
                    if href and (not link or rel == "alternate"):
                        link = href
                    elif child.text and child.text.strip() and not link:
                        link = child.text.strip()
            if title or link:
                entries.append(
                    {
                        "title": strip_html(title) if "<" in title else title,
                        "url": link.strip(),
                        "summary": strip_html(summary)[:500],
                        "published": pub.strip(),
                    }
                )
    return entries


def fetch_rss_sources(
    rows: list[dict[str, Any]],
    sources: list[dict[str, Any]],
    cfg: dict[str, Any],
    fetch_fn: FetchFn = default_fetch,
) -> dict[str, Any]:
    """Fetch all enabled RSS/Atom sources and add new scored items to rows."""
    index = {dedupe_key(r): r for r in rows}
    new_items: list[dict[str, Any]] = []
    errors: list[str] = []
    logs: list[str] = []
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")

    rss_sources = [s for s in sources if s.get("enabled", True) and s.get("type") == "rss" and s.get("url")]
    for src in rss_sources:
        sid = src.get("id") or src.get("name") or src["url"]
        try:
            xml_text = fetch_fn(src["url"])
            entries = parse_feed_xml(xml_text)
        except Exception as exc:  # noqa: BLE001
            msg = f"ERROR   [RSS] {src.get('name', sid)}: {type(exc).__name__}: {exc}"
            errors.append(msg)
            logs.append(msg)
            continue

        found_here = 0
        default_kind = src.get("default_kind") or "research"
        default_region = src.get("region") or ""
        for entry in entries:
            url = entry.get("url") or ""
            title = entry.get("title") or url
            summary = entry.get("summary") or ""
            temp_rec = normalize_record(
                {
                    "date": today_iso(),
                    "name": title,
                    "kind": default_kind,
                    "url": url,
                    "status": "new",
                    "region": default_region,
                    "notes": summary[:300],
                    "source_id": sid,
                    "evidence": f"rss:{src.get('name', sid)}",
                }
            )
            key = dedupe_key(temp_rec)
            if key in index:
                continue
            dates = extract_dates(f"{title}\n{summary}")
            if dates and not temp_rec["deadline"]:
                temp_rec["detected_dates"] = dates[:5]
            score_item(temp_rec, cfg, extra_text=summary)
            rows.append(temp_rec)
            index[key] = temp_rec
            new_items.append(temp_rec)
            found_here += 1

        src["last_fetched"] = now_str
        src["last_found_count"] = found_here
        logs.append(f"RSS     {src.get('name', sid)}: parsed {len(entries)}, new {found_here}")

    return {"new_items": new_items, "errors": errors, "logs": logs}


# ------------------------------------------------------------------ Link Watcher


class _AnchorExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.links: list[tuple[str, str]] = []
        self._href: str | None = None
        self._buf: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() == "a":
            attr_map = dict(attrs)
            href = attr_map.get("href")
            if href:
                self._href = href.strip()
                self._buf = []

    def handle_data(self, data: str) -> None:
        if self._href is not None:
            self._buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "a" and self._href is not None:
            text = re.sub(r"\s+", " ", "".join(self._buf)).strip()
            self.links.append((self._href, text))
            self._href = None
            self._buf = []


def extract_links_from_html(
    page: str,
    base_url: str,
    include_regex: str = "",
    exclude_regex: str = "",
    same_domain_only: bool = False,
) -> list[dict[str, str]]:
    """Extract normalized, filtered <a href> links from an HTML page."""
    parser = _AnchorExtractor()
    parser.feed(page)
    base_host = urlsplit(base_url).netloc.lower()
    inc_rx = re.compile(include_regex, re.IGNORECASE) if include_regex else None
    exc_rx = re.compile(exclude_regex, re.IGNORECASE) if exclude_regex else None

    seen: set[str] = set()
    out: list[dict[str, str]] = []
    for raw_href, text in parser.links:
        if not raw_href or raw_href.startswith(("#", "mailto:", "javascript:", "tel:")):
            continue
        abs_url = urljoin(base_url, raw_href)
        norm = normalize_url(abs_url)
        if not norm or norm in seen:
            continue
        if same_domain_only and urlsplit(norm).netloc.lower() != base_host:
            continue
        if inc_rx and not inc_rx.search(norm):
            continue
        if exc_rx and exc_rx.search(norm):
            continue
        seen.add(norm)
        out.append({"url": abs_url, "canonical_url": norm, "text": text or abs_url})
    return out


def fetch_link_watchers(
    data_dir: Path,
    rows: list[dict[str, Any]],
    sources: list[dict[str, Any]],
    cfg: dict[str, Any],
    fetch_fn: FetchFn = default_fetch,
) -> dict[str, Any]:
    """Check aggregator / faculty list pages for newly added links."""
    index = {dedupe_key(r): r for r in rows}
    new_items: list[dict[str, Any]] = []
    errors: list[str] = []
    logs: list[str] = []
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")

    watchers = [s for s in sources if s.get("enabled", True) and s.get("type") == "link_watcher" and s.get("url")]
    for src in watchers:
        sid = src.get("id") or src.get("name") or src["url"]
        try:
            page = fetch_fn(src["url"])
        except Exception as exc:  # noqa: BLE001
            msg = f"ERROR   [LINKS] {src.get('name', sid)}: {type(exc).__name__}: {exc}"
            errors.append(msg)
            logs.append(msg)
            continue

        links = extract_links_from_html(
            page,
            base_url=src["url"],
            include_regex=src.get("url_include_regex") or "",
            exclude_regex=src.get("url_exclude_regex") or "",
            same_domain_only=bool(src.get("same_domain_only", False)),
        )
        snap_file = _links_snap_path(data_dir, sid)
        prev_urls: set[str] = set()
        first_run = not snap_file.exists()
        if not first_run:
            prev_urls = set(json.loads(snap_file.read_text(encoding="utf-8")))

        curr_urls = [lk["canonical_url"] for lk in links]
        snap_file.write_text(json.dumps(sorted(set(curr_urls)), indent=2) + "\n", encoding="utf-8")

        # On first run, only seed if seed_on_first_run is True; otherwise record baseline or add all if requested.
        # Default seed_on_first_run=True so students immediately see discovered links on first check.
        seed_first = bool(src.get("seed_on_first_run", True))
        found_here = 0
        default_kind = src.get("default_kind") or "research"
        default_region = src.get("region") or ""

        for lk in links:
            if not first_run and lk["canonical_url"] in prev_urls:
                continue
            if first_run and not seed_first:
                continue
            temp_rec = normalize_record(
                {
                    "date": today_iso(),
                    "name": lk["text"][:160],
                    "kind": default_kind,
                    "url": lk["url"],
                    "status": "new",
                    "region": default_region,
                    "notes": f"来自汇总页: {src.get('name', sid)}",
                    "source_id": sid,
                    "evidence": f"link_watcher:{src.get('name', sid)}",
                }
            )
            key = dedupe_key(temp_rec)
            if key in index:
                continue
            score_item(temp_rec, cfg)
            rows.append(temp_rec)
            index[key] = temp_rec
            new_items.append(temp_rec)
            found_here += 1

        src["last_fetched"] = now_str
        src["last_found_count"] = found_here
        logs.append(f"LINKS   {src.get('name', sid)}: total {len(links)}, new {found_here}")

    return {"new_items": new_items, "errors": errors, "logs": logs}


# ------------------------------------------------------------------ Orchestrator


def run_check_all(
    data_dir: Path,
    cfg: dict[str, Any],
    fetch_fn: FetchFn = default_fetch,
    delay_sec: float = 0.25,
) -> dict[str, Any]:
    """Run watch pool + RSS feeds + link watchers + automatic web/OpenAlex search."""
    rows = load_items(data_dir)
    sources = load_sources(data_dir)
    seen = load_seen(data_dir)

    watch_res = check_watch_pool(data_dir, rows, cfg, fetch_fn=fetch_fn)
    rss_res = fetch_rss_sources(rows, sources, cfg, fetch_fn=fetch_fn)
    link_res = fetch_link_watchers(data_dir, rows, sources, cfg, fetch_fn=fetch_fn)

    if cfg.get("auto_search_enabled", True):
        search_res = run_web_discovery(rows, seen, cfg, fetch_fn=fetch_fn, delay_sec=delay_sec)
    else:
        search_res = {"new_items": [], "excluded_count": 0, "errors": [], "logs": ["[search] 已关闭全网自动搜索"]}

    save_items(data_dir, rows)
    save_sources(data_dir, sources)

    all_new = rss_res["new_items"] + link_res["new_items"] + search_res["new_items"]
    report = {
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "date": today_iso(),
        "watch_checked": watch_res["checked"],
        "changed_items": watch_res["changed"],
        "new_items": [
            {"id": x["id"], "name": x["name"], "kind": x["kind"], "url": x["url"], "score": x["score"]}
            for x in all_new
        ],
        "search_discovered": len(search_res["new_items"]),
        "errors": watch_res["errors"] + rss_res["errors"] + link_res["errors"] + search_res["errors"],
        "logs": watch_res["logs"] + rss_res["logs"] + link_res["logs"] + search_res["logs"],
    }
    save_last_run(data_dir, report)
    return report
