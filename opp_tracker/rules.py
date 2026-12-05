"""Deterministic rule engine: HTML denoising, scoring, eligibility flags, signals, and date extraction."""

from __future__ import annotations

import difflib
import html as html_lib
import re
from datetime import date, datetime
from typing import Any

MONTH_MAP = {
    "jan": 1, "january": 1,
    "feb": 2, "february": 2,
    "mar": 3, "march": 3,
    "apr": 4, "april": 4,
    "may": 5,
    "jun": 6, "june": 6,
    "jul": 7, "july": 7,
    "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}

# Remove noisy boilerplate blocks before text extraction.
NOISE_TAGS_RE = re.compile(
    r"(?is)<(script|style|noscript|svg|nav|footer|header|aside|iframe|form)\b[^>]*>.*?</\1>"
)
COMMENT_RE = re.compile(r"(?s)<!--.*?-->")
TAG_RE = re.compile(r"(?s)<[^>]+>")


def strip_html(page: str, ignore_line_patterns: list[str] | None = None) -> str:
    """Clean HTML into denoised plain text lines suitable for stable diffing."""
    cleaned = COMMENT_RE.sub(" ", page)
    cleaned = NOISE_TAGS_RE.sub(" ", cleaned)
    cleaned = TAG_RE.sub("\n", cleaned)
    text = html_lib.unescape(cleaned)

    compiled_ignores = []
    for pat in ignore_line_patterns or []:
        try:
            compiled_ignores.append(re.compile(pat, re.IGNORECASE))
        except re.error:
            continue

    lines: list[str] = []
    for raw_ln in text.splitlines():
        ln = re.sub(r"[ \t\u00a0]+", " ", raw_ln).strip()
        if not ln:
            continue
        if any(rx.search(ln) for rx in compiled_ignores):
            continue
        lines.append(ln)
    return "\n".join(lines)


def diff_summary(old_text: str, new_text: str, max_changes: int = 3, width: int = 200) -> str:
    """Produce a concise, human-readable diff summary between two denoised snapshots."""
    old_lines = old_text.splitlines()
    new_lines = new_text.splitlines()
    matcher = difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False)
    snippets: list[str] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        if tag in ("insert", "replace"):
            added = " / ".join(new_lines[j1:j2]).strip()
            if added:
                snippets.append(f"新增: {added[:width]}")
        elif tag == "delete":
            removed = " / ".join(old_lines[i1:i2]).strip()
            if removed:
                snippets.append(f"移除: {removed[:width]}")
        if len(snippets) >= max_changes:
            break
    return "；".join(snippets)


def detect_signals(text: str, cfg: dict[str, Any]) -> list[str]:
    """Detect OPEN_SIGNAL / CLOSED_SIGNAL and target cycle mentions."""
    signals: list[str] = []
    open_pats = cfg.get("open_patterns") or []
    closed_pats = cfg.get("closed_patterns") or []
    cycles = cfg.get("target_cycles") or []

    has_open = False
    for pat in open_pats:
        try:
            if re.search(pat, text, re.IGNORECASE):
                has_open = True
                break
        except re.error:
            continue

    has_closed = False
    for pat in closed_pats:
        try:
            if re.search(pat, text, re.IGNORECASE):
                has_closed = True
                break
        except re.error:
            continue

    # Also check cycle + apply/open proximity
    cycle_hit = False
    for cyc in cycles:
        if not cyc:
            continue
        esc = re.escape(str(cyc))
        if re.search(esc, text, re.IGNORECASE):
            cycle_hit = True
            prox = re.compile(
                rf"({esc}[^.\n]{{0,60}}(application|apply|open|deadline)|"
                rf"(application|apply|open|deadline)[^.\n]{{0,60}}{esc})",
                re.IGNORECASE,
            )
            if prox.search(text):
                has_open = True

    if has_open and not has_closed:
        signals.append("OPEN_SIGNAL")
    if has_closed:
        signals.append("CLOSED_SIGNAL")
    if cycle_hit:
        signals.append("CYCLE_MATCH")
    return signals


def extract_dates(text: str) -> list[str]:
    """Extract ISO date candidates (YYYY-MM-DD) from English or Chinese text."""
    found: list[str] = []
    seen: set[str] = set()

    def _add(y: int, m: int, d: int) -> None:
        if not (2024 <= y <= 2035):
            return
        try:
            iso = date(y, m, d).isoformat()
        except ValueError:
            return
        if iso not in seen:
            seen.add(iso)
            found.append(iso)

    # 1) YYYY-MM-DD or YYYY/MM/DD
    for m in re.finditer(r"\b(20\d{2})[-/](\d{1,2})[-/](\d{1,2})\b", text):
        _add(int(m.group(1)), int(m.group(2)), int(m.group(3)))

    # 2) Chinese: 2027年2月15日
    for m in re.finditer(r"(20\d{2})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日", text):
        _add(int(m.group(1)), int(m.group(2)), int(m.group(3)))

    # 3) English: Feb 15, 2027 / February 15 2027
    month_names = "|".join(MONTH_MAP.keys())
    for m in re.finditer(
        rf"\b({month_names})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(20\d{{2}})\b",
        text,
        re.IGNORECASE,
    ):
        _add(int(m.group(3)), MONTH_MAP[m.group(1).lower()], int(m.group(2)))

    # 4) English: 15 Feb 2027 / 15 February, 2027
    for m in re.finditer(
        rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+({month_names})\.?,?\s+(20\d{{2}})\b",
        text,
        re.IGNORECASE,
    ):
        _add(int(m.group(3)), MONTH_MAP[m.group(2).lower()], int(m.group(1)))

    return found


def parse_deadline(deadline_str: str | None) -> date | None:
    """Parse a record's deadline field into a date object if possible."""
    if not deadline_str:
        return None
    s = str(deadline_str).strip()
    if not s or s.lower() == "rolling":
        return None
    try:
        return datetime.strptime(s[:10], "%Y-%m-%d").date()
    except ValueError:
        candidates = extract_dates(s)
        if candidates:
            return datetime.strptime(candidates[0], "%Y-%m-%d").date()
        return None


def score_item(item: dict[str, Any], cfg: dict[str, Any], extra_text: str = "") -> dict[str, Any]:
    """Deterministically score an item and attach matched keywords + risk/highlight flags."""
    haystack_parts = [
        str(item.get("name") or ""),
        str(item.get("notes") or ""),
        str(item.get("reason") or ""),
        str(item.get("url") or ""),
        str(item.get("region") or ""),
        str(item.get("mode") or ""),
        str(item.get("opens") or ""),
        str(item.get("deadline") or ""),
        extra_text or "",
    ]
    haystack = "\n".join(p for p in haystack_parts if p)
    haystack_lower = haystack.lower()

    include_kws: dict[str, int] = cfg.get("include_keywords") or {}
    exclude_kws: dict[str, int] = cfg.get("exclude_keywords") or {}
    region_weights: dict[str, int] = cfg.get("region_weights") or {}
    high_threshold = int(cfg.get("high_weight_threshold", 7))
    exclude_threshold = int(cfg.get("exclude_score_threshold", 6))

    score = 0
    matched_keywords: list[str] = []
    high_weight_hit = False

    for kw, weight in include_kws.items():
        kw_clean = kw.strip()
        if not kw_clean:
            continue
        if kw_clean.lower() in haystack_lower:
            score += int(weight)
            matched_keywords.append(kw_clean)
            if int(weight) >= high_threshold:
                high_weight_hit = True

    excluded_matches: list[str] = []
    exclude_penalty = 0
    for kw, penalty in exclude_kws.items():
        kw_clean = kw.strip()
        if not kw_clean:
            continue
        if kw_clean.lower() in haystack_lower:
            exclude_penalty += int(penalty)
            score -= int(penalty)
            excluded_matches.append(kw_clean)

    # Region bonus
    region = str(item.get("region") or "").strip()
    if region and region in region_weights:
        score += int(region_weights[region])
    elif str(item.get("mode") or "").strip().lower() == "remote" and "Remote" in region_weights:
        score += int(region_weights["Remote"])

    # Target cycle bonus (+2 if any target cycle appears)
    for cyc in cfg.get("target_cycles") or []:
        if cyc and str(cyc).lower() in haystack_lower:
            score += 2
            break

    # Eligibility & informational flags (supports both plain keywords and optional regex pattern)
    flags: list[str] = []
    for rule in cfg.get("eligibility_flags") or []:
        if not rule.get("enabled", True):
            continue
        label = rule.get("label") or rule.get("id") or "[注意: 资格提示]"
        matched_rule = False

        # 1) Plain-language keywords (beginner-friendly, no regex needed)
        for kw in rule.get("keywords") or []:
            kw_s = str(kw).strip()
            if kw_s and kw_s.lower() in haystack_lower:
                matched_rule = True
                break

        # 2) Optional regex pattern (advanced mode)
        pattern = rule.get("pattern") or ""
        if not matched_rule and pattern:
            try:
                if re.search(pattern, haystack, re.IGNORECASE):
                    matched_rule = True
            except re.error:
                pass

        if matched_rule and label not in flags:
            flags.append(label)

    if exclude_penalty >= exclude_threshold and "[注意: 疑似不匹配方向]" not in flags:
        flags.append("[注意: 疑似不匹配方向]")

    if high_weight_hit:
        flags.append("[高匹配]")

    item["score"] = score
    item["matched_keywords"] = sorted(set(matched_keywords), key=lambda k: -int(include_kws.get(k, 0)))
    item["excluded_matches"] = sorted(set(excluded_matches))
    item["flags"] = flags
    return item
