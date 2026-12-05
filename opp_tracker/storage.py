"""Data layer: URL canonicalization, checked.json / seen.json / sources.json, import/migrate, render & export."""

from __future__ import annotations

import csv
import hashlib
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .rules import parse_deadline, score_item

TRACKING_PARAMS = {
    "ref", "ref_src", "ref_url", "fbclid", "gclid", "dclid",
    "mc_cid", "mc_eid", "spm", "from", "source", "igshid",
    "si", "_hsenc", "_hsmi", "mkt_tok",
}

STATUS_VALUES = ("new", "watching", "reported", "excluded", "pending")
STATUS_ORDER = {"new": 0, "watching": 1, "reported": 2, "pending": 3, "excluded": 4}
STATUS_LABEL = {
    "new": "待查看",
    "watching": "盯紧中",
    "reported": "已收到提醒",
    "pending": "待确认",
    "excluded": "不合适/已忽略",
}


def normalize_url(url: str | None) -> str:
    """Canonicalize URL for deduplication: lowercase host, drop tracking params & fragment, trim trailing slash."""
    raw = (url or "").strip()
    if not raw:
        return ""
    parts = urlsplit(raw)
    scheme = (parts.scheme or "https").lower()
    netloc = parts.netloc.lower()
    # Strip default ports
    if scheme == "http" and netloc.endswith(":80"):
        netloc = netloc[:-3]
    elif scheme == "https" and netloc.endswith(":443"):
        netloc = netloc[:-4]

    path = parts.path or ""
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")

    kept_params = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if not k.lower().startswith("utm_") and k.lower() not in TRACKING_PARAMS
    ]
    kept_params.sort()
    query = urlencode(kept_params, doseq=True)
    return urlunsplit((scheme, netloc, path, query, ""))


def make_item_id(url: str, name: str) -> str:
    key = normalize_url(url) or ("name:" + (name or "").strip().lower())
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]


def dedupe_key(row: dict[str, Any]) -> str:
    norm = normalize_url(row.get("url"))
    if norm:
        return norm
    return "name:" + (row.get("name") or "").strip().lower()


def today_iso() -> str:
    return date.today().isoformat()


def normalize_record(raw: dict[str, Any], cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """Ensure a record has all standard fields with clean defaults."""
    url = str(raw.get("url") or "").strip()
    name = str(raw.get("name") or "").strip() or url
    canon = normalize_url(url)
    item_id = str(raw.get("id") or "").strip() or make_item_id(url, name)

    status = str(raw.get("status") or "").strip().lower()
    if status not in STATUS_VALUES:
        status = "watching" if raw.get("watch") else "new"

    # Combine notes and legacy reason/watch_note gracefully
    notes = str(raw.get("notes") or "").strip()
    if not notes:
        parts = [str(raw.get("reason") or "").strip(), str(raw.get("watch_note") or "").strip()]
        notes = " | ".join(p for p in parts if p)

    deadline = str(raw.get("deadline") or raw.get("watch_deadline") or "").strip()

    rec: dict[str, Any] = {
        "id": item_id,
        "date": str(raw.get("date") or today_iso()).strip(),
        "name": name,
        "kind": str(raw.get("kind") or "research").strip(),
        "url": url,
        "canonical_url": canon,
        "status": status,
        "region": str(raw.get("region") or "").strip(),
        "mode": str(raw.get("mode") or "").strip(),
        "deadline": deadline,
        "opens": str(raw.get("opens") or "").strip(),
        "score": int(raw.get("score") or 0),
        "matched_keywords": list(raw.get("matched_keywords") or []),
        "excluded_matches": list(raw.get("excluded_matches") or []),
        "flags": list(raw.get("flags") or []),
        "notes": notes,
        "watch": bool(raw.get("watch", False)),
        "last_checked": str(raw.get("last_checked") or "").strip(),
        "announced": str(raw.get("announced") or "").strip(),
        "source_id": str(raw.get("source_id") or "").strip(),
        "evidence": str(raw.get("evidence") or "").strip(),
        "last_diff": str(raw.get("last_diff") or "").strip(),
        "signals": list(raw.get("signals") or []),
        "detected_dates": list(raw.get("detected_dates") or []),
    }
    if cfg is not None:
        score_item(rec, cfg)
    return rec


# ------------------------------------------------------------------ file paths


def checked_path(data_dir: Path) -> Path:
    return data_dir / "checked.json"


def seen_path(data_dir: Path) -> Path:
    return data_dir / "seen.json"


def sources_path(data_dir: Path) -> Path:
    return data_dir / "sources.json"


def snapshots_dir(data_dir: Path) -> Path:
    return data_dir / "snapshots"


def digests_dir(data_dir: Path) -> Path:
    return data_dir / "digests"


def last_run_path(data_dir: Path) -> Path:
    return data_dir / "last_run.json"


# ------------------------------------------------------------------ CRUD


def load_items(data_dir: Path) -> list[dict[str, Any]]:
    path = checked_path(data_dir)
    if not path.exists():
        return []
    raw = json.loads(path.read_text(encoding="utf-8"))
    return [normalize_record(r) for r in raw]


def save_items(data_dir: Path, rows: list[dict[str, Any]]) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    checked_path(data_dir).write_text(
        json.dumps(rows, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def upsert_items(
    data_dir: Path,
    new_rows: list[dict[str, Any]],
    cfg: dict[str, Any] | None = None,
) -> tuple[int, int, list[dict[str, Any]]]:
    rows = load_items(data_dir)
    index = {dedupe_key(r): r for r in rows}
    added, updated = 0, 0
    for raw in new_rows:
        rec = normalize_record(raw, cfg=cfg)
        key = dedupe_key(rec)
        if key in index:
            existing = index[key]
            for k, v in rec.items():
                if k == "id":
                    continue
                if v not in ("", None, []):
                    existing[k] = v
            if cfg is not None:
                score_item(existing, cfg)
            updated += 1
        else:
            rows.append(rec)
            index[key] = rec
            added += 1
    save_items(data_dir, rows)
    return added, updated, rows


def load_seen(data_dir: Path) -> set[str]:
    path = seen_path(data_dir)
    if not path.exists():
        return set()
    raw = json.loads(path.read_text(encoding="utf-8"))
    return {normalize_url(u) or str(u).strip() for u in raw if str(u).strip()}


def save_seen(data_dir: Path, urls: set[str]) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    cleaned = sorted({normalize_url(u) or str(u).strip() for u in urls if str(u).strip()})
    seen_path(data_dir).write_text(
        json.dumps(cleaned, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def mark_seen(data_dir: Path, urls: list[str]) -> set[str]:
    seen = load_seen(data_dir)
    for u in urls:
        norm = normalize_url(u) or str(u).strip()
        if norm:
            seen.add(norm)
    save_seen(data_dir, seen)
    return seen


def load_sources(data_dir: Path) -> list[dict[str, Any]]:
    path = sources_path(data_dir)
    if not path.exists():
        return []
    return json.loads(path.read_text(encoding="utf-8"))


def save_sources(data_dir: Path, sources: list[dict[str, Any]]) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    sources_path(data_dir).write_text(
        json.dumps(sources, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def load_last_run(data_dir: Path) -> dict[str, Any]:
    path = last_run_path(data_dir)
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def save_last_run(data_dir: Path, report: dict[str, Any]) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    last_run_path(data_dir).write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


# ------------------------------------------------------------------ import / migrate


def import_file(
    data_dir: Path,
    file_path: Path,
    cfg: dict[str, Any] | None = None,
) -> tuple[int, int]:
    """Import records from a CSV or JSON file."""
    suffix = file_path.suffix.lower()
    if suffix == ".json":
        payload = json.loads(file_path.read_text(encoding="utf-8"))
        if isinstance(payload, dict):
            payload = [payload]
        added, updated, _ = upsert_items(data_dir, payload, cfg=cfg)
        return added, updated
    if suffix == ".csv":
        records: list[dict[str, Any]] = []
        with file_path.open("r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            for row in reader:
                clean = {k.strip(): (v or "").strip() for k, v in row.items() if k}
                if "watch" in clean:
                    clean["watch"] = clean["watch"].lower() in ("true", "1", "yes", "y")
                records.append(clean)
        added, updated, _ = upsert_items(data_dir, records, cfg=cfg)
        return added, updated
    raise ValueError(f"Unsupported import format: {file_path.suffix} (use .json or .csv)")


def migrate_legacy(
    data_dir: Path,
    legacy_checked_path: Path,
    cfg: dict[str, Any] | None = None,
    legacy_seen_path: Path | None = None,
) -> dict[str, int]:
    """Losslessly migrate legacy summer2027-daily/checked.json (and optional seen.json)."""
    raw_rows = json.loads(legacy_checked_path.read_text(encoding="utf-8"))
    converted: list[dict[str, Any]] = []
    for r in raw_rows:
        kind = str(r.get("kind") or "research").strip().lower()
        name = str(r.get("name") or "").strip()
        if kind == "opportunity":
            # Map legacy "opportunity" to internship if explicitly named internship, else research
            if "intern" in name.lower() or "實習" in name or "实习" in name:
                kind = "internship"
            elif "fellowship" in name.lower():
                kind = "fellowship"
            else:
                kind = "research"
        elif kind == "lab" and (name.lower().startswith("prof.") or name.lower().startswith("dr.")):
            kind = "person"

        status = str(r.get("status") or "").strip().lower()
        if r.get("watch") and status not in ("excluded", "reported"):
            status = "watching"
        elif status not in STATUS_VALUES:
            status = "pending"

        notes_parts = []
        if r.get("reason"):
            notes_parts.append(str(r["reason"]).strip())
        if r.get("watch_note"):
            notes_parts.append(f"观察备注: {str(r['watch_note']).strip()}")

        converted.append(
            {
                "date": r.get("date") or today_iso(),
                "name": name,
                "kind": kind,
                "url": r.get("url") or "",
                "status": status,
                "region": r.get("region") or "",
                "mode": "Remote" if ("遠端" in str(r.get("reason", "")) or "remote" in str(r.get("reason", "")).lower()) else "",
                "deadline": r.get("watch_deadline") or r.get("deadline") or "",
                "opens": r.get("opens") or "",
                "notes": " | ".join(notes_parts),
                "watch": bool(r.get("watch", False)),
                "last_checked": r.get("last_checked") or "",
                "announced": r.get("announced") or "",
                "evidence": r.get("evidence") or "legacy",
            }
        )

    added, updated, _ = upsert_items(data_dir, converted, cfg=cfg)
    seen_imported = 0
    if legacy_seen_path and legacy_seen_path.exists():
        legacy_seen = json.loads(legacy_seen_path.read_text(encoding="utf-8"))
        before = len(load_seen(data_dir))
        after = len(mark_seen(data_dir, legacy_seen))
        seen_imported = max(0, after - before)
    return {"added": added, "updated": updated, "seen_imported": seen_imported}


# ------------------------------------------------------------------ upcoming / render / export


def get_upcoming(
    rows: list[dict[str, Any]],
    window_days: int = 14,
    today: date | None = None,
    enabled_kinds: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Return non-excluded items with deadlines within [today, today + window_days], sorted by urgency."""
    ref = today or date.today()
    cutoff = ref + timedelta(days=window_days)
    results: list[dict[str, Any]] = []
    for r in rows:
        if r.get("status") == "excluded":
            continue
        if enabled_kinds is not None and r.get("kind") not in enabled_kinds:
            continue
        dl = parse_deadline(r.get("deadline"))
        if dl is None:
            continue
        if ref <= dl <= cutoff:
            days_left = (dl - ref).days
            item_copy = dict(r)
            item_copy["days_left"] = days_left
            item_copy["deadline_iso"] = dl.isoformat()
            results.append(item_copy)
    results.sort(key=lambda x: (x["days_left"], -int(x.get("score", 0)), x.get("name", "")))
    return results


def render_markdown(data_dir: Path, rows: list[dict[str, Any]], cfg: dict[str, Any] | None = None) -> dict[str, int]:
    """Generate human-readable checked.md from checked.json."""
    sorted_rows = sorted(
        rows,
        key=lambda r: (
            STATUS_ORDER.get(r.get("status", "pending"), 9),
            -int(r.get("score", 0)),
            r.get("date", ""),
        ),
    )
    counts = {s: sum(1 for r in rows if r.get("status") == s) for s in STATUS_VALUES}
    title = (cfg or {}).get("project_name", "资源追踪记录")
    lines = [
        f"# {title} — 查核总表（checked.json 只读视图）",
        "",
        "由 `tracker.py render` 自动生成，请勿手动编辑；如需修改请使用 CLI 或本地网页控制台。",
        "",
        f"总计 **{len(rows)}** 条：新发现 {counts['new']}、观察中 {counts['watching']}、"
        f"已推送 {counts['reported']}、待确认 {counts['pending']}、已排除 {counts['excluded']}。",
        "",
        "| 日期 | 名称 | 类型 | 状态 | 匹配分 | 地区 | 截止日 | 风险/标签 | 备注 | 链接 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for r in sorted_rows:
        url = r.get("url") or ""
        link = f"[链接]({url})" if url else "无"
        flags_str = " / ".join(r.get("flags") or [])
        cells = [
            r.get("date", ""),
            str(r.get("name", "")).replace("|", "/"),
            r.get("kind", ""),
            STATUS_LABEL.get(r.get("status", ""), r.get("status", "")),
            str(r.get("score", 0)),
            str(r.get("region", "")).replace("|", "/"),
            str(r.get("deadline", "")).replace("|", "/"),
            flags_str.replace("|", "/"),
            str(r.get("notes", "")).replace("|", "/")[:120],
            link,
        ]
        lines.append("| " + " | ".join(cells) + " |")

    watching = [r for r in rows if r.get("watch")]
    lines += ["", "## 观察池（每日抓取比对）", ""]
    if watching:
        lines += [
            "| 名称 | 类型 | 地区 | 预计开放 | 截止日 | 最后检查 | 信号 | 链接 |",
            "| --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
        for r in sorted(watching, key=lambda x: (-int(x.get("score", 0)), x.get("name", ""))):
            url = r.get("url") or ""
            link = f"[链接]({url})" if url else "无"
            lines.append(
                "| "
                + " | ".join(
                    [
                        str(r.get("name", "")).replace("|", "/"),
                        r.get("kind", ""),
                        str(r.get("region", "")).replace("|", "/"),
                        str(r.get("opens", "")).replace("|", "/"),
                        str(r.get("deadline", "")).replace("|", "/"),
                        r.get("last_checked", ""),
                        ", ".join(r.get("signals") or []),
                        link,
                    ]
                )
                + " |"
            )
    else:
        lines.append("目前没有观察中的项目。")

    md_path = data_dir / "checked.md"
    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return counts


def export_csv(data_dir: Path, rows: list[dict[str, Any]], out_path: Path | None = None) -> Path:
    target = out_path or (data_dir / "export.csv")
    fields = [
        "id", "date", "name", "kind", "status", "score", "region", "mode",
        "deadline", "opens", "watch", "matched_keywords", "flags", "notes", "url", "last_checked",
    ]
    with target.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        for r in rows:
            row = {k: r.get(k, "") for k in fields}
            row["matched_keywords"] = ", ".join(r.get("matched_keywords") or [])
            row["flags"] = "; ".join(r.get("flags") or [])
            writer.writerow(row)
    return target


def export_ics(
    data_dir: Path,
    rows: list[dict[str, Any]],
    out_path: Path | None = None,
    window_days: int = 365,
    today: date | None = None,
) -> Path:
    """Export upcoming deadlines as an iCalendar (.ics) file."""
    target = out_path or (data_dir / "upcoming.ics")
    upcoming = get_upcoming(rows, window_days=window_days, today=today)
    now_stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//StudentOppTracker//EN",
        "CALSCALE:GREGORIAN",
    ]
    for item in upcoming:
        dt_str = item["deadline_iso"].replace("-", "")
        uid = f"{item['id']}@student-opp-tracker"
        summary = str(item.get("name", "")).replace("\n", " ")
        desc = f"Kind: {item.get('kind', '')} | Score: {item.get('score', 0)} | URL: {item.get('url', '')}"
        lines.extend(
            [
                "BEGIN:VEVENT",
                f"UID:{uid}",
                f"DTSTAMP:{now_stamp}",
                f"DTSTART;VALUE=DATE:{dt_str}",
                f"SUMMARY:[DDL] {summary}",
                f"DESCRIPTION:{desc}",
                f"URL:{item.get('url', '')}",
                "END:VEVENT",
            ]
        )
    lines.append("END:VCALENDAR")
    target.write_text("\r\n".join(lines) + "\r\n", encoding="utf-8")
    return target
