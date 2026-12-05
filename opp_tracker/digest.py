"""Template-based daily digest generator, structured archive, read-state tracking, and linter."""

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path
from typing import Any

from .config import get_kind_group
from .storage import (
    digests_dir,
    get_upcoming,
    load_items,
    load_last_run,
    load_seen,
    normalize_url,
)


def _read_state_path(data_dir: Path) -> Path:
    return data_dir / "read_digests.json"


def load_read_digests(data_dir: Path) -> set[str]:
    p = _read_state_path(data_dir)
    if not p.exists():
        return set()
    try:
        return {str(x).strip() for x in json.loads(p.read_text(encoding="utf-8")) if str(x).strip()}
    except Exception:  # noqa: BLE001
        return set()


def save_read_digests(data_dir: Path, dates: set[str]) -> list[str]:
    data_dir.mkdir(parents=True, exist_ok=True)
    cleaned = sorted(dates)
    _read_state_path(data_dir).write_text(json.dumps(cleaned, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return cleaned


def mark_digest_read(data_dir: Path, date_str: str) -> list[str]:
    read_set = load_read_digests(data_dir)
    read_set.add(date_str)
    return save_read_digests(data_dir, read_set)


def mark_digest_unread(data_dir: Path, date_str: str) -> list[str]:
    read_set = load_read_digests(data_dir)
    read_set.discard(date_str)
    return save_read_digests(data_dir, read_set)


def _sanitize_plain(text: str, forbidden: dict[str, str]) -> str:
    out = str(text or "")
    for ch in forbidden:
        out = out.replace(ch, "")
    return out.strip()


def _is_en(cfg: dict[str, Any] | None) -> bool:
    return bool(cfg and str(cfg.get("language") or "").lower().startswith("en"))


def _format_plain_item(
    idx: int,
    item: dict[str, Any],
    forbidden: dict[str, str],
    extra_note: str = "",
    en: bool = False,
) -> list[str]:
    name = _sanitize_plain(item.get("name", ""), forbidden)
    kind = item.get("kind", "")
    score = item.get("score", 0)
    region = item.get("region") or ""
    if en:
        deadline = item.get("deadline") or (
            f"Est. {', '.join(item['detected_dates'][:2])}" if item.get("detected_dates") else "TBD"
        )
    else:
        deadline = item.get("deadline") or (
            f"疑似 {', '.join(item['detected_dates'][:2])}" if item.get("detected_dates") else "待确认"
        )
    kws = ", ".join((item.get("matched_keywords") or [])[:5])
    flags = "; ".join(item.get("flags") or []) if en else "；".join(item.get("flags") or [])
    url = item.get("url") or ""

    if en:
        header_meta = f" ({kind} | Score {score}" + (f" | {region}" if region else "") + ")"
        lines = [f"{idx}. {name}{header_meta}"]
        lines.append(f"  Deadline: {deadline}")
        if kws:
            lines.append(f"  Matched: {_sanitize_plain(kws, forbidden)}")
        if flags:
            lines.append(f"  Notice: {_sanitize_plain(flags, forbidden)}")
        if extra_note:
            lines.append(f"  Info: {_sanitize_plain(extra_note[:160], forbidden)}")
        elif item.get("notes"):
            lines.append(f"  Notes: {_sanitize_plain(str(item['notes'])[:140], forbidden)}")
        if url:
            lines.append(f"  URL: {url}")
        return lines

    header_meta = f"（{kind}｜匹配分 {score}" + (f"｜{region}" if region else "") + "）"
    lines = [f"{idx}. {name}{header_meta}"]
    lines.append(f"　　截止：{deadline}")
    if kws:
        lines.append(f"　　命中词：{_sanitize_plain(kws, forbidden)}")
    if flags:
        lines.append(f"　　提示：{_sanitize_plain(flags, forbidden)}")
    if extra_note:
        lines.append(f"　　说明：{_sanitize_plain(extra_note[:160], forbidden)}")
    elif item.get("notes"):
        lines.append(f"　　备注：{_sanitize_plain(str(item['notes'])[:140], forbidden)}")
    if url:
        lines.append(f"　　链接：{url}")
    return lines


def _compact_item(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": item.get("id", ""),
        "name": item.get("name", ""),
        "kind": item.get("kind", ""),
        "url": item.get("url", ""),
        "score": int(item.get("score") or 0),
        "region": item.get("region", ""),
        "deadline": item.get("deadline", ""),
        "deadline_iso": item.get("deadline_iso", ""),
        "days_left": item.get("days_left"),
        "matched_keywords": list(item.get("matched_keywords") or []),
        "flags": list(item.get("flags") or []),
        "notes": str(item.get("notes") or "")[:200],
        "detected_dates": list(item.get("detected_dates") or [])[:3],
    }


def generate_digest(
    data_dir: Path,
    cfg: dict[str, Any],
    run_report: dict[str, Any] | None = None,
    ref_date: date | None = None,
) -> dict[str, Any]:
    """Assemble plain-text (.txt) and structured JSON (.json) daily digest, marking it unread."""
    today = ref_date or date.today()
    date_str = today.isoformat()
    rows = load_items(data_dir)
    seen = load_seen(data_dir)
    report = run_report if run_report is not None else load_last_run(data_dir)

    enabled_kinds = list(cfg.get("enabled_kinds") or [])
    window_days = int(cfg.get("upcoming_window_days", 14))
    digest_cfg = cfg.get("digest") or {}
    char_limit = int(digest_cfg.get("char_limit", 3000))
    max_per_sec = int(digest_cfg.get("max_items_per_section", 10))
    forbidden = digest_cfg.get("forbidden_chars") or {"*": "星号", "#": "井号", "`": "反引号"}

    prefix = (cfg.get("subject_prefix") or "[OpportunityBot]").strip()
    project_name = (cfg.get("project_name") or "OpportunityBot").strip()
    subject = _sanitize_plain(f"{prefix} {project_name} – {date_str}", forbidden)

    # 1. Status changes / OPEN_SIGNAL
    changed_list = list(report.get("changed_items") or [])
    if not changed_list:
        for r in rows:
            if (not enabled_kinds or r.get("kind") in enabled_kinds) and (
                r.get("last_diff") or "OPEN_SIGNAL" in (r.get("signals") or [])
            ):
                changed_list.append(
                    {
                        "id": r["id"],
                        "name": r["name"],
                        "kind": r["kind"],
                        "url": r["url"],
                        "change_type": "OPEN_SIGNAL" if "OPEN_SIGNAL" in (r.get("signals") or []) else "CHANGED",
                        "summary": r.get("last_diff") or "检测到开放信号",
                        "signals": r.get("signals") or [],
                        "detected_dates": r.get("detected_dates") or [],
                    }
                )
    changed_list = [c for c in changed_list if not enabled_kinds or c.get("kind") in enabled_kinds][:max_per_sec]

    # 2. Upcoming deadlines
    upcoming_list = get_upcoming(rows, window_days=window_days, today=today, enabled_kinds=enabled_kinds)[:max_per_sec]

    # 3. Opportunities (group == "opportunity")
    def _is_candidate(r: dict[str, Any]) -> bool:
        if r.get("status") in ("excluded", "reported"):
            return False
        norm = normalize_url(r.get("url"))
        if norm and norm in seen and not r.get("watch"):
            return False
        return True

    opp_candidates = [
        r
        for r in rows
        if r.get("kind") in enabled_kinds
        and get_kind_group(cfg, r.get("kind", "")) == "opportunity"
        and _is_candidate(r)
    ]
    opp_candidates.sort(key=lambda r: (-int(r.get("score", 0)), r.get("date", ""), r.get("name", "")))
    opp_candidates = opp_candidates[:max_per_sec]

    # 4. People & Labs (group == "people_lab")
    people_candidates = [
        r
        for r in rows
        if r.get("kind") in enabled_kinds
        and get_kind_group(cfg, r.get("kind", "")) == "people_lab"
        and _is_candidate(r)
    ]
    people_candidates.sort(key=lambda r: (-int(r.get("score", 0)), r.get("date", ""), r.get("name", "")))
    people_candidates = people_candidates[:max_per_sec]

    included_urls: list[str] = []
    for item in opp_candidates + people_candidates:
        if item.get("url"):
            included_urls.append(item["url"])
    for c in changed_list:
        if c.get("url"):
            included_urls.append(c["url"])

    en = _is_en(cfg)
    run_errors = list(report.get("errors") or [])
    if en:
        summary_line = (
            f"Summary: {len(changed_list)} updated/open, {len(upcoming_list)} upcoming deadlines, "
            f"{len(opp_candidates)} opportunities, {len(people_candidates)} faculty/labs."
        )
        if run_errors:
            summary_line += f" (Note: {len(run_errors)} network error(s) occurred)"
    else:
        summary_line = (
            f"今日概览：{len(changed_list)} 项更新/开放、{len(upcoming_list)} 项即将截止、"
            f"{len(opp_candidates)} 项机会、{len(people_candidates)} 项教授/实验室。"
        )
        if run_errors:
            summary_line += f"（提示：本次抓取有 {len(run_errors)} 项网络错误）"

    def _build_plain(opp_limit: int, people_limit: int) -> str:
        lines = [subject, "", summary_line, ""]

        if en:
            lines.append("1. Status Changes & Open Signals")
            lines.append("")
            if changed_list:
                for idx, c in enumerate(changed_list, 1):
                    tag = "Open Signal" if c.get("change_type") == "OPEN_SIGNAL" else "Updated"
                    lines.append(f"{idx}. {_sanitize_plain(c.get('name', ''), forbidden)} ({tag})")
                    if c.get("summary"):
                        lines.append(f"  Change: {_sanitize_plain(c['summary'][:160], forbidden)}")
                    if c.get("detected_dates"):
                        lines.append(f"  Dates: {', '.join(c['detected_dates'][:3])}")
                    if c.get("url"):
                        lines.append(f"  URL: {c['url']}")
                    lines.append("")
            else:
                lines.append("No page changes or open signals today.")
                lines.append("")

            lines.append(f"2. Upcoming Deadlines (Next {window_days} Days)")
            lines.append("")
            if upcoming_list:
                for idx, u in enumerate(upcoming_list, 1):
                    days_txt = "Due today" if u["days_left"] == 0 else f"{u['days_left']} days left"
                    lines.append(f"{idx}. {_sanitize_plain(u.get('name', ''), forbidden)} ({u.get('kind', '')})")
                    lines.append(f"  Deadline: {u['deadline_iso']} ({days_txt})")
                    if u.get("flags"):
                        lines.append(f"  Notice: {_sanitize_plain('; '.join(u['flags']), forbidden)}")
                    if u.get("url"):
                        lines.append(f"  URL: {u['url']}")
                    lines.append("")
            else:
                lines.append(f"No upcoming deadlines in the next {window_days} days.")
                lines.append("")

            lines.append("3. Opportunities")
            lines.append("")
            shown_opp = opp_candidates[:opp_limit]
            if shown_opp:
                for idx, item in enumerate(shown_opp, 1):
                    lines.extend(_format_plain_item(idx, item, forbidden, en=True))
                    lines.append("")
            else:
                lines.append("No matching opportunities today.")
                lines.append("")

            lines.append("4. Faculty & Labs")
            lines.append("")
            shown_people = people_candidates[:people_limit]
            if shown_people:
                for idx, item in enumerate(shown_people, 1):
                    lines.extend(_format_plain_item(idx, item, forbidden, en=True))
                    lines.append("")
            else:
                lines.append("No faculty or lab updates today.")
                lines.append("")

            return "\n".join(lines).strip() + "\n"

        lines.append("一、状态变更与开放信号")
        lines.append("")
        if changed_list:
            for idx, c in enumerate(changed_list, 1):
                tag = "开放信号" if c.get("change_type") == "OPEN_SIGNAL" else "页面更新"
                lines.append(f"{idx}. {_sanitize_plain(c.get('name', ''), forbidden)}（{tag}）")
                if c.get("summary"):
                    lines.append(f"　　变更：{_sanitize_plain(c['summary'][:160], forbidden)}")
                if c.get("detected_dates"):
                    lines.append(f"　　疑似日期：{', '.join(c['detected_dates'][:3])}")
                if c.get("url"):
                    lines.append(f"　　链接：{c['url']}")
                lines.append("")
        else:
            lines.append("今日无页面变更或新开放信号。")
            lines.append("")

        lines.append(f"二、即将截止提醒（未来 {window_days} 天）")
        lines.append("")
        if upcoming_list:
            for idx, u in enumerate(upcoming_list, 1):
                days_txt = "今天截止" if u["days_left"] == 0 else f"剩余 {u['days_left']} 天"
                lines.append(f"{idx}. {_sanitize_plain(u.get('name', ''), forbidden)}（{u.get('kind', '')}）")
                lines.append(f"　　截止：{u['deadline_iso']}（{days_txt}）")
                if u.get("flags"):
                    lines.append(f"　　提示：{_sanitize_plain('；'.join(u['flags']), forbidden)}")
                if u.get("url"):
                    lines.append(f"　　链接：{u['url']}")
                lines.append("")
        else:
            lines.append(f"未来 {window_days} 天内无即将截止项目。")
            lines.append("")

        lines.append("三、新发现与盯紧机会")
        lines.append("")
        shown_opp = opp_candidates[:opp_limit]
        if shown_opp:
            for idx, item in enumerate(shown_opp, 1):
                lines.extend(_format_plain_item(idx, item, forbidden))
                lines.append("")
        else:
            lines.append("今日暂无符合条件的机会。")
            lines.append("")

        lines.append("四、教授与实验室动态")
        lines.append("")
        shown_people = people_candidates[:people_limit]
        if shown_people:
            for idx, item in enumerate(shown_people, 1):
                lines.extend(_format_plain_item(idx, item, forbidden))
                lines.append("")
        else:
            lines.append("今日暂无教授或实验室动态。")
            lines.append("")

        return "\n".join(lines).strip() + "\n"

    opp_n, ppl_n = len(opp_candidates), len(people_candidates)
    plain_text = _build_plain(opp_n, ppl_n)
    while len(plain_text) > char_limit and (opp_n > 1 or ppl_n > 1):
        if opp_n >= ppl_n and opp_n > 1:
            opp_n -= 1
        elif ppl_n > 1:
            ppl_n -= 1
        else:
            break
        plain_text = _build_plain(opp_n, ppl_n)

    out_dir = digests_dir(data_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    txt_path = out_dir / f"{date_str}.txt"
    json_path = out_dir / f"{date_str}.json"
    txt_path.write_text(plain_text, encoding="utf-8")

    structured = {
        "date": date_str,
        "subject": subject,
        "summary": summary_line,
        "window_days": window_days,
        "counts": {
            "changed": len(changed_list),
            "upcoming": len(upcoming_list),
            "opportunities": len(opp_candidates[:opp_n]),
            "people_lab": len(people_candidates[:ppl_n]),
        },
        "sections": {
            "changed": changed_list,
            "upcoming": [_compact_item(u) for u in upcoming_list],
            "opportunities": [_compact_item(x) for x in opp_candidates[:opp_n]],
            "people_lab": [_compact_item(x) for x in people_candidates[:ppl_n]],
        },
        "included_urls": included_urls,
        "errors": run_errors,
        "plain_text": plain_text,
    }
    json_path.write_text(json.dumps(structured, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    mark_digest_unread(data_dir, date_str)

    result = dict(structured)
    result["txt_path"] = str(txt_path)
    result["json_path"] = str(json_path)
    return result


def list_digests(data_dir: Path) -> list[dict[str, Any]]:
    """Return all archived digests newest-first with read/unread flags."""
    ddir = digests_dir(data_dir)
    if not ddir.exists():
        return []
    read_set = load_read_digests(data_dir)
    date_keys: set[str] = set()
    for p in ddir.glob("*.json"):
        date_keys.add(p.stem)
    for p in ddir.glob("*.txt"):
        date_keys.add(p.stem)

    items: list[dict[str, Any]] = []
    for dstr in sorted(date_keys, reverse=True):
        jpath = ddir / f"{dstr}.json"
        tpath = ddir / f"{dstr}.txt"
        subject = f"日报 {dstr}"
        summary = ""
        counts = {"changed": 0, "upcoming": 0, "opportunities": 0, "people_lab": 0}
        if jpath.is_file():
            try:
                data = json.loads(jpath.read_text(encoding="utf-8"))
                subject = data.get("subject") or subject
                summary = data.get("summary") or ""
                counts = data.get("counts") or counts
            except Exception:  # noqa: BLE001
                pass
        elif tpath.is_file():
            lines = tpath.read_text(encoding="utf-8").splitlines()
            if lines:
                subject = lines[0].strip() or subject
        is_read = dstr in read_set
        items.append(
            {
                "date": dstr,
                "subject": subject,
                "summary": summary,
                "counts": counts,
                "read": is_read,
                "unread": not is_read,
            }
        )
    return items


def load_digest_detail(data_dir: Path, date_str: str, cfg: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """Load one archived digest by date (YYYY-MM-DD)."""
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", date_str):
        return None
    ddir = digests_dir(data_dir)
    jpath = ddir / f"{date_str}.json"
    tpath = ddir / f"{date_str}.txt"
    if not jpath.is_file() and not tpath.is_file():
        return None

    read_set = load_read_digests(data_dir)
    detail: dict[str, Any]
    if jpath.is_file():
        detail = json.loads(jpath.read_text(encoding="utf-8"))
    else:
        plain = tpath.read_text(encoding="utf-8")
        first = plain.splitlines()[0].strip() if plain.splitlines() else f"日报 {date_str}"
        detail = {
            "date": date_str,
            "subject": first,
            "summary": "",
            "counts": {"changed": 0, "upcoming": 0, "opportunities": 0, "people_lab": 0},
            "sections": {"changed": [], "upcoming": [], "opportunities": [], "people_lab": []},
            "plain_text": plain,
        }

    detail["read"] = date_str in read_set
    detail["unread"] = not detail["read"]
    if tpath.is_file() and cfg is not None:
        ok, errs = lint_digest(tpath, cfg)
        detail["lint_ok"] = ok
        detail["lint_errors"] = errs
    return detail


def lint_digest(path: Path | str, cfg: dict[str, Any]) -> tuple[bool, list[str]]:
    """Validate a plain-text digest against configurable lint rules."""
    p = Path(path)
    text = p.read_text(encoding="utf-8")
    digest_cfg = cfg.get("digest") or {}
    char_limit = int(digest_cfg.get("char_limit", 3000))
    forbidden: dict[str, str] = digest_cfg.get("forbidden_chars") or {"*": "星号", "#": "井号", "`": "反引号"}
    en = _is_en(cfg)
    req_sections: list[str] = (
        ["1. Status Changes", "2. Upcoming Deadlines", "3. Opportunities", "4. Faculty & Labs"]
        if en
        else (digest_cfg.get("require_sections") or ["一、", "二、", "三、", "四、"])
    )
    prefix = (cfg.get("subject_prefix") or "[OpportunityBot]").strip()

    errs: list[str] = []
    if len(text) > char_limit:
        errs.append(f"总字数 {len(text)} 超过上限 {char_limit}")
    for ch, label in forbidden.items():
        if ch in text:
            errs.append(f"包含禁用字符「{label}」({ch})")

    lines = text.splitlines()
    if not lines or not lines[0].startswith(prefix):
        errs.append(f"第一行必须以配置的标题前缀「{prefix}」开头")

    for i, ln in enumerate(lines, 1):
        if re.match(r"^-\s|^–\s|^—\s", ln):
            errs.append(f"第 {i} 行使用了连字符作为列表符号")

    for head in req_sections:
        if not any(ln.startswith(head) for ln in lines):
            errs.append(f"缺少必要章节：{head}")

    return (len(errs) == 0), errs
