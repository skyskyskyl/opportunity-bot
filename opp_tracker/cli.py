"""Unified CLI entry point for OpportunityBot (local digest archive + native desktop notifications)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

from .config import DEFAULT_CONFIG, config_path, load_config, save_config
from .digest import generate_digest, lint_digest
from .fetcher import run_check_all
from .notifier import notify_digest, send_test_notification
from .rules import score_item
from .storage import (
    export_csv,
    export_ics,
    get_upcoming,
    import_file,
    load_items,
    migrate_legacy,
    render_markdown,
    save_items,
    save_seen,
    save_sources,
    upsert_items,
)
from .web import ensure_data_initialized, serve_forever


def _default_data_dir() -> Path:
    return Path(__file__).resolve().parent.parent / "data"


def cmd_init(args: argparse.Namespace, data_dir: Path) -> int:
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "digests").mkdir(parents=True, exist_ok=True)
    (data_dir / "snapshots").mkdir(parents=True, exist_ok=True)
    cpath = config_path(data_dir)
    if not cpath.exists() or args.force:
        save_config(data_dir, DEFAULT_CONFIG)
        print(f"[ok] initialized default config at {cpath}")
    else:
        print(f"[skip] config already exists at {cpath} (use --force to overwrite)")

    if not (data_dir / "checked.json").exists():
        save_items(data_dir, [])
    if not (data_dir / "seen.json").exists():
        save_seen(data_dir, set())
    if not (data_dir / "sources.json").exists():
        save_sources(data_dir, [])
    render_markdown(data_dir, load_items(data_dir), cfg=load_config(data_dir))
    print(f"[ok] data directory ready: {data_dir}")
    return 0


def cmd_serve(args: argparse.Namespace, data_dir: Path) -> int:
    ensure_data_initialized(data_dir)
    return serve_forever(
        data_dir,
        host=args.host,
        port=args.port,
        open_browser=args.open,
        auto_port=not args.strict_port,
    )


def cmd_add(args: argparse.Namespace, data_dir: Path) -> int:
    cfg = load_config(data_dir)
    if args.stdin:
        payload = json.load(sys.stdin)
        records = payload if isinstance(payload, list) else [payload]
    else:
        if not args.name and not args.url:
            print("[error] provide --name / --url or --stdin", file=sys.stderr)
            return 2
        records = [
            {
                "name": args.name or args.url,
                "url": args.url or "",
                "kind": args.kind,
                "status": args.status,
                "region": args.region,
                "mode": args.mode,
                "deadline": args.deadline,
                "opens": args.opens,
                "notes": args.notes,
                "watch": args.watch,
            }
        ]
    added, updated, rows = upsert_items(data_dir, records, cfg=cfg)
    render_markdown(data_dir, rows, cfg=cfg)
    print(f"[ok] added {added}, updated {updated}, total {len(rows)}")
    return 0


def cmd_import(args: argparse.Namespace, data_dir: Path) -> int:
    cfg = load_config(data_dir)
    fpath = Path(args.file).expanduser()
    if not fpath.is_file():
        print(f"[error] file not found: {fpath}", file=sys.stderr)
        return 2
    added, updated = import_file(data_dir, fpath, cfg=cfg)
    rows = load_items(data_dir)
    render_markdown(data_dir, rows, cfg=cfg)
    print(f"[ok] imported {fpath.name}: added {added}, updated {updated}, total {len(rows)}")
    return 0


def cmd_migrate(args: argparse.Namespace, data_dir: Path) -> int:
    cfg = load_config(data_dir)
    legacy_checked = Path(args.legacy_checked).expanduser()
    if not legacy_checked.is_file():
        print(f"[error] legacy checked.json not found: {legacy_checked}", file=sys.stderr)
        return 2
    legacy_seen = Path(args.legacy_seen).expanduser() if args.legacy_seen else legacy_checked.parent / "seen.json"
    stats = migrate_legacy(data_dir, legacy_checked, cfg=cfg, legacy_seen_path=legacy_seen)
    rows = load_items(data_dir)
    render_markdown(data_dir, rows, cfg=cfg)
    print(
        f"[ok] migrated legacy data: added {stats['added']}, updated {stats['updated']}, "
        f"seen imported {stats['seen_imported']}, total {len(rows)}"
    )
    return 0


def cmd_check(args: argparse.Namespace, data_dir: Path) -> int:
    cfg = load_config(data_dir)
    report = run_check_all(data_dir, cfg)
    for line in report["logs"]:
        print(line)
    rows = load_items(data_dir)
    render_markdown(data_dir, rows, cfg=cfg)
    print(
        f"[check] watch={report['watch_checked']} changed={len(report['changed_items'])} "
        f"new={len(report['new_items'])} errors={len(report['errors'])}"
    )
    return 1 if report["errors"] else 0


def cmd_rescore(args: argparse.Namespace, data_dir: Path) -> int:
    cfg = load_config(data_dir)
    rows = load_items(data_dir)
    for r in rows:
        score_item(r, cfg)
    save_items(data_dir, rows)
    render_markdown(data_dir, rows, cfg=cfg)
    print(f"[ok] rescored {len(rows)} items")
    return 0


def cmd_upcoming(args: argparse.Namespace, data_dir: Path) -> int:
    cfg = load_config(data_dir)
    rows = load_items(data_dir)
    days = args.days if args.days is not None else int(cfg.get("upcoming_window_days", 14))
    items = get_upcoming(rows, window_days=days, enabled_kinds=None if args.all_kinds else cfg.get("enabled_kinds"))
    if not items:
        print(f"[upcoming] 未来 {days} 天内无即将截止项目")
        return 0
    for it in items:
        left = "今天" if it["days_left"] == 0 else f"{it['days_left']}天后"
        print(f"{it['deadline_iso']} ({left})\t[{it['kind']}]\tscore={it['score']}\t{it['name']}\t{it.get('url', '')}")
    print(f"[upcoming] 共 {len(items)} 项")
    return 0


def cmd_digest(args: argparse.Namespace, data_dir: Path) -> int:
    cfg = load_config(data_dir)
    dig = generate_digest(data_dir, cfg)
    ok, errs = lint_digest(dig["txt_path"], cfg)
    print(f"[digest] generated {dig['txt_path']}")
    if not ok:
        print(f"[lint] failed with {len(errs)} issues:", file=sys.stderr)
        for e in errs:
            print(f"  - {e}", file=sys.stderr)
        return 1
    print(f"[lint] ok ({len(dig['plain_text'])} chars)")
    return 0


def cmd_notify_test(args: argparse.Namespace, data_dir: Path) -> int:
    res = send_test_notification(dry_run=args.dry_run)
    tag = "OK" if res.get("ok") else "FAIL"
    print(f"[{tag}] {res.get('message')}")
    return 0 if res.get("ok") else 1


def cmd_render(args: argparse.Namespace, data_dir: Path) -> int:
    cfg = load_config(data_dir)
    rows = load_items(data_dir)
    counts = render_markdown(data_dir, rows, cfg=cfg)
    print(f"[ok] rendered {data_dir / 'checked.md'} ({len(rows)} rows: {counts})")
    if args.csv:
        p = export_csv(data_dir, rows)
        print(f"[ok] exported {p}")
    if args.ics:
        p = export_ics(data_dir, rows)
        print(f"[ok] exported {p}")
    return 0


def cmd_run(args: argparse.Namespace, data_dir: Path) -> int:
    cfg = load_config(data_dir)
    exit_code = 0

    if not args.skip_check:
        report = run_check_all(data_dir, cfg)
        for line in report["logs"]:
            print(line)
        if report["errors"]:
            print(f"[warn] check completed with {len(report['errors'])} errors", file=sys.stderr)
            exit_code = 1
    else:
        report = None

    dig = generate_digest(data_dir, cfg, run_report=report)
    ok, errs = lint_digest(dig["txt_path"], cfg)
    print(f"[digest] {dig['txt_path']} ({len(dig['plain_text'])} chars)")
    if not ok:
        print(f"[lint] failed: {errs}", file=sys.stderr)
        return 2

    if not args.no_notify:
        res = notify_digest(dig, cfg, dry_run=args.dry_run)
        tag = "OK" if res.get("ok") else "WARN"
        print(f"[{tag}] {res.get('message')}")

    rows = load_items(data_dir)
    render_markdown(data_dir, rows, cfg=cfg)
    if args.export_ics:
        export_ics(data_dir, rows)
    if args.export_csv:
        export_csv(data_dir, rows)
    print(f"[run] done (exit={exit_code})")
    return exit_code


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tracker.py",
        description="OpportunityBot — local student opportunity digest + desktop notifications",
    )
    parser.add_argument(
        "--data-dir",
        default=str(_default_data_dir()),
        help="Directory for config.json, checked.json, seen.json, sources.json, snapshots/, digests/",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="Initialize empty config and data directory")
    p_init.add_argument("--force", action="store_true", help="Overwrite existing config.json")

    p_serve = sub.add_parser("serve", help="Start local Web console")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8765)
    p_serve.add_argument("--open", action="store_true", help="Open browser automatically")
    p_serve.add_argument("--strict-port", action="store_true", help="Fail instead of trying next port if busy")

    p_add = sub.add_parser("add", help="Add a single item or JSON array via --stdin")
    p_add.add_argument("--stdin", action="store_true", help="Read JSON object or array from stdin")
    p_add.add_argument("--name", default="")
    p_add.add_argument("--url", default="")
    p_add.add_argument("--kind", default="research")
    p_add.add_argument("--status", default="watching")
    p_add.add_argument("--region", default="")
    p_add.add_argument("--mode", default="")
    p_add.add_argument("--deadline", default="")
    p_add.add_argument("--opens", default="")
    p_add.add_argument("--notes", default="")
    p_add.add_argument("--watch", action="store_true")

    p_imp = sub.add_parser("import", help="Bulk import items from CSV or JSON")
    p_imp.add_argument("file", help="Path to .csv or .json file")

    p_mig = sub.add_parser("migrate", help="Optional: migrate legacy summer2027-daily/checked.json")
    p_mig.add_argument("legacy_checked", help="Path to legacy checked.json")
    p_mig.add_argument("--legacy-seen", default=None, help="Optional path to legacy seen.json")

    sub.add_parser("check", help="Fetch watch pool, RSS/Atom feeds, and link watchers")
    sub.add_parser("rescore", help="Re-score all items using current config.json rules")

    p_up = sub.add_parser("upcoming", help="Show upcoming deadlines")
    p_up.add_argument("--days", type=int, default=None, help="Lookahead window in days")
    p_up.add_argument("--all-kinds", action="store_true", help="Include disabled kinds too")

    sub.add_parser("digest", help="Generate today's digest (.txt + .json) and run lint")

    p_nt = sub.add_parser("notify-test", help="Send a test OS desktop notification")
    p_nt.add_argument("--dry-run", action="store_true")

    p_ren = sub.add_parser("render", help="Render checked.md (and optional .csv / .ics)")
    p_ren.add_argument("--csv", action="store_true", help="Also export export.csv")
    p_ren.add_argument("--ics", action="store_true", help="Also export upcoming.ics")

    p_run = sub.add_parser("run", help="Full pipeline: check -> digest -> lint -> desktop notify -> render")
    p_run.add_argument("--dry-run", action="store_true", help="Simulate notification without popping up")
    p_run.add_argument("--no-notify", action="store_true", help="Skip desktop notification")
    p_run.add_argument("--skip-check", action="store_true", help="Skip network fetching")
    p_run.add_argument("--export-ics", action="store_true")
    p_run.add_argument("--export-csv", action="store_true")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    data_dir = Path(args.data_dir).expanduser().resolve()

    dispatch = {
        "init": cmd_init,
        "serve": cmd_serve,
        "add": cmd_add,
        "import": cmd_import,
        "migrate": cmd_migrate,
        "check": cmd_check,
        "rescore": cmd_rescore,
        "upcoming": cmd_upcoming,
        "digest": cmd_digest,
        "notify-test": cmd_notify_test,
        "render": cmd_render,
        "run": cmd_run,
    }
    return dispatch[args.command](args, data_dir)
