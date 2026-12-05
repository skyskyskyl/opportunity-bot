"""AI-free, API-key-free web & academic discovery engine (Python 3 stdlib only).

Web engines (with automatic fallback):
  1. Bing Web Search RSS (https://www.bing.com/search?q=...&format=rss)
  2. DuckDuckGo HTML     (https://html.duckduckgo.com/html/?q=...)
  3. Google News RSS     (https://news.google.com/rss/search?q=...)

Academic people engine:
  - OpenAlex public API  (https://api.openalex.org/works?search=...)
"""

from __future__ import annotations

import base64
import json
import re
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date
from html.parser import HTMLParser
from typing import Any, Callable
from urllib.parse import parse_qs, quote, quote_plus, unquote, urlsplit

from .config import MAJOR_BY_ID
from .rules import detect_signals, extract_dates, score_item, strip_html
from .storage import dedupe_key, normalize_record, normalize_url, today_iso

FetchFn = Callable[[str], str]

DEFAULT_BLOCKED_DOMAINS: list[str] = [
    "wikipedia.org",
    "zhihu.com",
    "quora.com",
    "reddit.com",
    "pinterest.com",
    "facebook.com",
    "instagram.com",
    "tiktok.com",
    "youtube.com",
    "twitter.com",
    "x.com",
    "baike.baidu.com",
    "coursehero.com",
    "chegg.com",
    "scribd.com",
    "amazon.com",
    "dictionary.cambridge.org",
    "merriam-webster.com",
    "iciba.com",
    "youdao.com",
    "bing.com",
    "dictionary.com",
    "oxfordlearnersdictionaries.com",
    "collinsdictionary.com",
]


# ------------------------------------------------------------------ Query Builder


def _extract_target_year(cfg: dict[str, Any]) -> str:
    for cyc in cfg.get("target_cycles") or []:
        m = re.search(r"\b(20\d{2})\b", str(cyc))
        if m:
            return m.group(1)
    # Default to next calendar year for upcoming summer/internship cycles
    return str(date.today().year + 1)


def _top_seed_terms(cfg: dict[str, Any], limit: int = 5) -> list[str]:
    inc: dict[str, int] = cfg.get("include_keywords") or {}
    if inc:
        ordered = sorted(inc.items(), key=lambda kv: (-int(kv[1]), kv[0]))
        return [k for k, _w in ordered[:limit]]

    terms: list[str] = []
    for mid in cfg.get("selected_majors") or []:
        entry = MAJOR_BY_ID.get(mid)
        if entry:
            for k in (entry.get("keywords") or {}).keys():
                if k not in terms:
                    terms.append(k)
            if not entry.get("keywords") and entry.get("name"):
                terms.append(entry["name"])
    custom = str(cfg.get("custom_major") or "").strip()
    if custom:
        terms.insert(0, custom)
    return terms[:limit]


def build_search_queries(cfg: dict[str, Any]) -> dict[str, list[str]]:
    """Build targeted search queries per enabled resource kind from user config."""
    enabled = set(cfg.get("enabled_kinds") or [])
    terms = _top_seed_terms(cfg, limit=5)
    if not terms:
        return {}

    year = _extract_target_year(cfg)
    primary = terms[0]
    pair = " ".join(terms[:2])
    top3 = " ".join(terms[:3])

    queries: dict[str, list[str]] = {}
    if "research" in enabled:
        queries["research"] = [
            f"{primary} undergraduate summer research {year} site:.edu",
            f"{pair} research internship student {year}",
        ]
    if "internship" in enabled:
        queries["internship"] = [
            f"{primary} summer {year} internship undergraduate apply",
            f"{pair} student internship {year}",
        ]
    if "lab" in enabled:
        queries["lab"] = [
            f'{primary} lab "undergraduate" OR "research assistant" site:.edu',
            f"{pair} research lab undergraduate position",
        ]
    if "fellowship" in enabled:
        queries["fellowship"] = [
            f'{primary} undergraduate fellowship OR "summer school" {year}',
            f"{pair} undergraduate summer program {year}",
        ]
    if "person" in enabled:
        queries["person"] = [top3]

    return queries


# ------------------------------------------------------------------ Parsers


def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower() if "}" in tag else tag.lower()


def _unwrap_bing_url(url: str) -> str:
    """Decode Bing click-tracking URLs (/ck/a?...&u=a1<base64>) when present."""
    parts = urlsplit(url)
    if "bing.com" in parts.netloc.lower() and "/ck/a" in parts.path:
        qs = parse_qs(parts.query)
        u_vals = qs.get("u") or []
        if u_vals and u_vals[0].startswith("a1"):
            b64 = u_vals[0][2:]
            pad = "=" * ((4 - len(b64) % 4) % 4)
            try:
                decoded = base64.urlsafe_b64decode(b64 + pad).decode("utf-8", errors="ignore")
                if decoded.startswith(("http://", "https://")):
                    return decoded
            except Exception:  # noqa: BLE001
                pass
    return url


def parse_bing_rss(xml_text: str, max_results: int = 10) -> list[dict[str, str]]:
    """Parse Bing Web Search RSS XML into [{title, url, snippet}]."""
    root = ET.fromstring(xml_text.strip())
    out: list[dict[str, str]] = []
    for item in root.iter():
        if _local_tag(item.tag) != "item":
            continue
        title, link, desc = "", "", ""
        for ch in item:
            name = _local_tag(ch.tag)
            txt = (ch.text or "").strip()
            if name == "title" and not title:
                title = strip_html(txt) if "<" in txt else txt
            elif name == "link" and not link:
                link = _unwrap_bing_url(txt)
            elif name == "description" and not desc:
                desc = strip_html(txt) if "<" in txt else txt
        if title and link and link.startswith(("http://", "https://")):
            out.append({"title": title[:180], "url": link, "snippet": desc[:400]})
        if len(out) >= max_results:
            break
    return out


class _DDGParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.results: list[dict[str, str]] = []
        self._in_title = False
        self._in_snippet = False
        self._curr_href = ""
        self._title_buf: list[str] = []
        self._snip_buf: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        amap = dict(attrs)
        cls = amap.get("class") or ""
        if tag == "a" and "result__a" in cls:
            self._in_title = True
            self._curr_href = (amap.get("href") or "").strip()
            self._title_buf = []
        elif "result__snippet" in cls:
            self._in_snippet = True
            self._snip_buf = []

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self._title_buf.append(data)
        elif self._in_snippet:
            self._snip_buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._in_title:
            self._in_title = False
            title = re.sub(r"\s+", " ", "".join(self._title_buf)).strip()
            url = _unwrap_ddg_url(self._curr_href)
            if title and url:
                self.results.append({"title": title[:180], "url": url, "snippet": ""})
        elif self._in_snippet and tag in ("a", "div", "span", "td"):
            self._in_snippet = False
            snip = re.sub(r"\s+", " ", "".join(self._snip_buf)).strip()
            if self.results and snip and not self.results[-1]["snippet"]:
                self.results[-1]["snippet"] = snip[:400]


def _unwrap_ddg_url(href: str) -> str:
    if not href:
        return ""
    if href.startswith("//"):
        href = "https:" + href
    parts = urlsplit(href)
    if "duckduckgo.com" in parts.netloc.lower() and "/l/" in parts.path:
        qs = parse_qs(parts.query)
        uddg = qs.get("uddg") or []
        if uddg:
            target = unquote(uddg[0])
            if target.startswith(("http://", "https://")):
                return target
    if href.startswith(("http://", "https://")):
        return href
    return ""


def parse_duckduckgo_html(html_text: str, max_results: int = 10) -> list[dict[str, str]]:
    """Parse DuckDuckGo HTML search page into [{title, url, snippet}]."""
    parser = _DDGParser()
    parser.feed(html_text)
    return parser.results[:max_results]


def parse_google_news_rss(xml_text: str, max_results: int = 8) -> list[dict[str, str]]:
    """Parse Google News RSS XML into [{title, url, snippet}]."""
    return parse_bing_rss(xml_text, max_results=max_results)


def parse_openalex_works(json_text: str, max_results: int = 8) -> list[dict[str, Any]]:
    """Extract active PI / professor candidates (last or corresponding author) from OpenAlex works JSON."""
    data = json.loads(json_text)
    works = data.get("results") or []
    seen_authors: set[str] = set()
    people: list[dict[str, Any]] = []

    for work in works:
        paper_title = str(work.get("display_name") or work.get("title") or "").strip()
        pub_year = work.get("publication_year") or ""
        authorships = work.get("authorships") or []
        if not authorships:
            continue

        # Prefer corresponding author or last author (typically PI / professor)
        chosen = None
        for a in reversed(authorships):
            if a.get("is_corresponding"):
                chosen = a
                break
        if chosen is None:
            chosen = authorships[-1]

        author = chosen.get("author") or {}
        name = str(author.get("display_name") or "").strip()
        if not name or name.lower() in seen_authors:
            continue

        orcid = str(author.get("orcid") or "").strip()
        oa_id = str(author.get("id") or "").strip()
        profile_url = orcid or oa_id
        if not profile_url:
            continue

        insts = chosen.get("institutions") or []
        inst_name = str(insts[0].get("display_name") or "").strip() if insts else ""
        country = str(insts[0].get("country_code") or "").strip() if insts else ""

        seen_authors.add(name.lower())
        display_name = f"{name} ({inst_name})" if inst_name else name
        note_parts = []
        if inst_name:
            note_parts.append(f"机构：{inst_name}")
        if paper_title:
            note_parts.append(f"近期论文：{paper_title[:120]} ({pub_year})" if pub_year else f"近期论文：{paper_title[:120]}")

        people.append(
            {
                "name": display_name,
                "url": profile_url,
                "kind": "person",
                "region": country,
                "notes": " | ".join(note_parts),
                "snippet": f"{display_name} {paper_title}",
                "evidence": "search:openalex",
            }
        )
        if len(people) >= max_results:
            break

    return people


# ------------------------------------------------------------------ Multi-Engine Execution


def _is_blocked_domain(url: str, blocked_domains: list[str]) -> bool:
    host = urlsplit(url).netloc.lower()
    if not host:
        return True
    for dom in blocked_domains:
        d = dom.lower().strip()
        if d and (host == d or host.endswith("." + d)):
            return True
    return False


def search_web_query(
    query: str,
    fetch_fn: FetchFn,
    max_results: int = 8,
) -> tuple[list[dict[str, str]], list[str]]:
    """Run one web search query with automatic fallback: DuckDuckGo HTML -> Bing RSS -> Google News RSS."""
    encoded_plus = quote_plus(query)
    encoded_pct = quote(query)
    errors: list[str] = []
    results: list[dict[str, str]] = []

    engines = [
        ("duckduckgo", f"https://html.duckduckgo.com/html/?q={encoded_plus}", parse_duckduckgo_html),
        ("bing_rss", f"https://www.bing.com/search?q={encoded_pct}&format=rss&mkt=en-US&setlang=en-US", parse_bing_rss),
        ("google_news", f"https://news.google.com/rss/search?q={encoded_plus}&hl=en-US&gl=US&ceid=US:en", parse_google_news_rss),
    ]

    for engine_name, url, parser_fn in engines:
        try:
            raw = fetch_fn(url)
            parsed = parser_fn(raw, max_results=max_results)
            if parsed:
                for item in parsed:
                    item["engine"] = engine_name
                results = parsed
                break
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{engine_name}: {type(exc).__name__}: {exc}")
            continue

    return results, errors


def search_openalex(
    query: str,
    fetch_fn: FetchFn,
    max_results: int = 8,
    min_year: int | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Query OpenAlex works API to discover active professors/PIs matching user keywords."""
    yr = min_year or max(2024, date.today().year - 1)
    url = (
        f"https://api.openalex.org/works?search={quote_plus(query)}"
        f"&filter=from_publication_date:{yr}-01-01&per-page={max(10, max_results)}&sort=cited_by_count:desc"
    )
    try:
        raw = fetch_fn(url)
        return parse_openalex_works(raw, max_results=max_results), []
    except Exception as exc:  # noqa: BLE001
        return [], [f"openalex: {type(exc).__name__}: {exc}"]


DEADLINE_LINE_RE = re.compile(r"(deadline|due\s+date|apply\s+by|applications?\s+close|closing\s+date|截止)", re.IGNORECASE)


def _verify_candidate_page(
    rec: dict[str, Any],
    cfg: dict[str, Any],
    fetch_fn: FetchFn,
) -> None:
    """Best-effort page fetch for Top-N candidates to refine deadline, signals, and risk flags."""
    url = rec.get("url") or ""
    if not url or not url.startswith(("http://", "https://")):
        return
    try:
        html_page = fetch_fn(url)
        text = strip_html(html_page, ignore_line_patterns=cfg.get("ignore_line_patterns") or [])
        if not text:
            return
        signals = detect_signals(text, cfg)
        dates = extract_dates(text)
        rec["signals"] = signals
        rec["detected_dates"] = dates[:5]
        # Fill deadline only from lines explicitly mentioning deadline/due/close with a strictly future date
        if not rec.get("deadline"):
            today_str = today_iso()
            deadline_candidates: list[str] = []
            for ln in text.splitlines():
                if DEADLINE_LINE_RE.search(ln):
                    for d in extract_dates(ln):
                        if d > today_str:
                            deadline_candidates.append(d)
            if deadline_candidates:
                rec["deadline"] = sorted(deadline_candidates)[0]
        score_item(rec, cfg, extra_text=text[:10000])
    except Exception:  # noqa: BLE001
        return


def run_web_discovery(
    rows: list[dict[str, Any]],
    seen: set[str],
    cfg: dict[str, Any],
    fetch_fn: FetchFn,
    delay_sec: float = 0.25,
) -> dict[str, Any]:
    """Execute full web + OpenAlex discovery, dedupe, score, verify Top-N, and append to rows."""
    queries_by_kind = build_search_queries(cfg)
    if not queries_by_kind:
        return {
            "new_items": [],
            "excluded_count": 0,
            "errors": [],
            "logs": ["[search] 未填写关键词或专业，跳过自动全网搜索"],
        }

    blocked = list(cfg.get("search_blocked_domains") or DEFAULT_BLOCKED_DOMAINS)
    max_per_run = max(1, int(cfg.get("search_max_per_run", 15)))
    verify_top_n = max(0, int(cfg.get("search_verify_top_n", 5)))

    existing_keys = {dedupe_key(r) for r in rows}
    candidates: list[dict[str, Any]] = []
    all_errors: list[str] = []
    logs: list[str] = []
    total_queries = 0
    failed_queries = 0

    for kind, qlist in queries_by_kind.items():
        for q in qlist:
            total_queries += 1
            if kind == "person":
                hits, errs = search_openalex(q, fetch_fn=fetch_fn, max_results=8)
                if errs:
                    failed_queries += 1
                    all_errors.extend(errs)
                    logs.append(f"SEARCH  [person] failed: {errs[0]}")
                else:
                    logs.append(f"SEARCH  [person/openalex] query='{q}' hits={len(hits)}")
                for h in hits:
                    rec = normalize_record(
                        {
                            "date": today_iso(),
                            "name": h["name"],
                            "kind": "person",
                            "url": h["url"],
                            "status": "new",
                            "region": h.get("region") or "",
                            "notes": h.get("notes") or "",
                            "evidence": h.get("evidence") or "search:openalex",
                        }
                    )
                    key = dedupe_key(rec)
                    norm = normalize_url(rec["url"])
                    if key in existing_keys or (norm and norm in seen):
                        continue
                    score_item(rec, cfg, extra_text=h.get("snippet") or "")
                    existing_keys.add(key)
                    candidates.append(rec)
            else:
                hits, errs = search_web_query(q, fetch_fn=fetch_fn, max_results=8)
                if not hits and errs:
                    failed_queries += 1
                    all_errors.append(f"[{kind}] {q} -> {errs[-1]}")
                    logs.append(f"SEARCH  [{kind}] failed: {errs[-1]}")
                else:
                    eng = hits[0].get("engine", "web") if hits else "none"
                    logs.append(f"SEARCH  [{kind}/{eng}] query='{q}' hits={len(hits)}")
                for h in hits:
                    url = h.get("url") or ""
                    if _is_blocked_domain(url, blocked):
                        continue
                    rec = normalize_record(
                        {
                            "date": today_iso(),
                            "name": h["title"],
                            "kind": kind,
                            "url": url,
                            "status": "new",
                            "notes": h.get("snippet") or "",
                            "evidence": f"search:{h.get('engine', 'web')}",
                        }
                    )
                    key = dedupe_key(rec)
                    norm = normalize_url(rec["url"])
                    if key in existing_keys or (norm and norm in seen):
                        continue
                    dates = extract_dates(f"{h['title']}\n{h.get('snippet', '')}")
                    if dates:
                        rec["detected_dates"] = dates[:3]
                    score_item(rec, cfg, extra_text=h.get("snippet") or "")
                    existing_keys.add(key)
                    candidates.append(rec)

            if delay_sec > 0:
                time.sleep(delay_sec)

    # Filter out clearly excluded negative-score items; keep others sorted by score
    accepted: list[dict[str, Any]] = []
    excluded_count = 0
    for rec in candidates:
        if rec["score"] < 0 and "[注意: 疑似不匹配方向]" in (rec.get("flags") or []):
            rec["status"] = "excluded"
            rows.append(rec)
            excluded_count += 1
        else:
            accepted.append(rec)

    accepted.sort(key=lambda r: (-int(r.get("score", 0)), r.get("name", "")))
    # Reserve balanced quota for people/professors so high-scoring web listings don't crowd them out
    people_acc = [r for r in accepted if r.get("kind") == "person"]
    other_acc = [r for r in accepted if r.get("kind") != "person"]
    if people_acc and other_acc:
        people_quota = min(len(people_acc), max(3, max_per_run // 3))
        other_quota = max_per_run - people_quota
        selected = other_acc[:other_quota] + people_acc[:people_quota]
    else:
        selected = accepted[:max_per_run]

    # Top-N page verification (web opportunities only, concurrent for speed)
    web_to_verify = [r for r in selected if r.get("kind") != "person" and r.get("url")][:verify_top_n]
    if web_to_verify:
        with ThreadPoolExecutor(max_workers=min(4, len(web_to_verify))) as pool:
            futs = [pool.submit(_verify_candidate_page, rec, cfg, fetch_fn) for rec in web_to_verify]
            for fut in as_completed(futs):
                try:
                    fut.result()
                except Exception:  # noqa: BLE001
                    pass
        selected.sort(key=lambda r: (-int(r.get("score", 0)), r.get("name", "")))

    rows.extend(selected)

    summary_errors: list[str] = []
    if total_queries > 0 and failed_queries == total_queries:
        summary_errors.append(
            f"全网搜索全部失败（共 {total_queries} 次查询均超时或受限），请检查网络连接。详情：{all_errors[0] if all_errors else '未知错误'}"
        )
    elif all_errors and not selected:
        summary_errors.append(f"部分搜索引擎请求失败：{all_errors[0]}")

    logs.append(f"SEARCH  summary: discovered={len(selected)}, excluded={excluded_count}, queries={total_queries}")
    return {
        "new_items": selected,
        "excluded_count": excluded_count,
        "errors": summary_errors,
        "logs": logs,
    }
