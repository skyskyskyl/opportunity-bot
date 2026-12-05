"""Local Web console server with Daily Digest archive, native notifications, and background daily scheduler."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import threading
import webbrowser
from datetime import date, datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import unquote, urlsplit

from .config import (
    DEFAULT_CONFIG,
    MAJOR_CATALOG,
    config_path,
    keywords_for_majors,
    load_config,
    save_config,
)
from .digest import (
    generate_digest,
    lint_digest,
    list_digests,
    load_digest_detail,
    mark_digest_read,
)
from .fetcher import default_fetch, run_check_all
from .notifier import notify_digest, send_test_notification
from .rules import parse_deadline, score_item
from .storage import (
    STATUS_VALUES,
    checked_path,
    digests_dir,
    export_csv,
    export_ics,
    get_upcoming,
    load_items,
    load_last_run,
    load_sources,
    render_markdown,
    save_items,
    save_seen,
    save_sources,
    seen_path,
    sources_path,
    today_iso,
    upsert_items,
)

STATIC_DIR = Path(__file__).resolve().parent / "static"


def ensure_data_initialized(data_dir: Path) -> None:
    """Silently initialize empty config, data files, and folders on first run."""
    data_dir.mkdir(parents=True, exist_ok=True)
    digests_dir(data_dir).mkdir(parents=True, exist_ok=True)
    (data_dir / "snapshots").mkdir(parents=True, exist_ok=True)
    if not config_path(data_dir).exists():
        save_config(data_dir, DEFAULT_CONFIG)
    if not checked_path(data_dir).exists():
        save_items(data_dir, [])
    if not seen_path(data_dir).exists():
        save_seen(data_dir, set())
    if not sources_path(data_dir).exists():
        save_sources(data_dir, [])


def _attach_deadline_meta(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    today = date.today()
    out = []
    for r in rows:
        item = dict(r)
        dl = parse_deadline(r.get("deadline"))
        if dl is not None:
            item["days_left"] = (dl - today).days
            item["deadline_iso"] = dl.isoformat()
        else:
            item["days_left"] = None
            item["deadline_iso"] = ""
        out.append(item)
    return out


def _json_resp(payload: Any, status: int = HTTPStatus.OK) -> tuple[int, str, bytes, str | None]:
    return (
        int(status),
        "application/json; charset=utf-8",
        json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        None,
    )


def handle_api_request(
    method: str,
    raw_path: str,
    body_bytes: bytes,
    data_dir: Path,
    fetch_fn=default_fetch,
    shutdown_cb: Callable[[], None] | None = None,
    notify_runner=None,
) -> tuple[int, str, bytes, str | None]:
    """Pure request router returning (status_code, content_type, body_bytes, attachment_filename)."""
    path = urlsplit(raw_path).path
    method = method.upper()

    def _parse_json() -> Any:
        return json.loads(body_bytes.decode("utf-8")) if body_bytes else {}

    # ---- GET ----
    if method == "GET":
        if path in ("/", "/index.html"):
            html_file = STATIC_DIR / "index.html"
            if not html_file.is_file():
                return _json_resp({"error": "index.html not found"}, HTTPStatus.NOT_FOUND)
            return int(HTTPStatus.OK), "text/html; charset=utf-8", html_file.read_bytes(), None

        if path == "/api/majors":
            return _json_resp({"majors": MAJOR_CATALOG})

        if path == "/api/config":
            return _json_resp(load_config(data_dir))

        if path == "/api/items":
            cfg = load_config(data_dir)
            rows = load_items(data_dir)
            window = int(cfg.get("upcoming_window_days", 14))
            return _json_resp(
                {
                    "items": _attach_deadline_meta(rows),
                    "upcoming": get_upcoming(rows, window_days=window, enabled_kinds=cfg.get("enabled_kinds")),
                    "total": len(rows),
                }
            )

        if path == "/api/sources":
            return _json_resp({"sources": load_sources(data_dir)})

        if path == "/api/digests":
            return _json_resp({"digests": list_digests(data_dir)})

        m_dig = re.match(r"^/api/digests/(\d{4}-\d{2}-\d{2})$", path)
        if m_dig:
            dstr = m_dig.group(1)
            cfg = load_config(data_dir)
            detail = load_digest_detail(data_dir, dstr, cfg=cfg)
            if detail is None:
                return _json_resp({"error": "Digest not found"}, HTTPStatus.NOT_FOUND)
            return _json_resp(detail)

        if path == "/api/status":
            cfg = load_config(data_dir)
            rows = load_items(data_dir)
            counts = {s: sum(1 for r in rows if r.get("status") == s) for s in STATUS_VALUES}
            watching_count = sum(1 for r in rows if r.get("watch"))
            window = int(cfg.get("upcoming_window_days", 14))
            upcoming = get_upcoming(rows, window_days=window, enabled_kinds=cfg.get("enabled_kinds"))
            digests = list_digests(data_dir)
            unread_count = sum(1 for d in digests if d["unread"])
            return _json_resp(
                {
                    "counts": counts,
                    "total": len(rows),
                    "watching_count": watching_count,
                    "upcoming": upcoming,
                    "digests_count": len(digests),
                    "unread_count": unread_count,
                    "last_run": load_last_run(data_dir),
                }
            )

        if path == "/api/export/csv":
            csv_path = export_csv(data_dir, load_items(data_dir))
            return int(HTTPStatus.OK), "text/csv; charset=utf-8", csv_path.read_bytes(), "export.csv"

        if path == "/api/export/ics":
            ics_path = export_ics(data_dir, load_items(data_dir))
            return int(HTTPStatus.OK), "text/calendar; charset=utf-8", ics_path.read_bytes(), "upcoming.ics"

        if path == "/api/export/md":
            cfg = load_config(data_dir)
            render_markdown(data_dir, load_items(data_dir), cfg=cfg)
            md_path = data_dir / "checked.md"
            return int(HTTPStatus.OK), "text/markdown; charset=utf-8", md_path.read_bytes(), "checked.md"

        return _json_resp({"error": f"Not found: {path}"}, HTTPStatus.NOT_FOUND)

    # ---- PUT ----
    if method == "PUT":
        if path == "/api/config":
            try:
                incoming = _parse_json()
                saved = save_config(data_dir, incoming)
                return _json_resp(saved)
            except Exception as exc:  # noqa: BLE001
                return _json_resp({"error": str(exc)}, HTTPStatus.BAD_REQUEST)

        m = re.match(r"^/api/sources/([^/]+)$", path)
        if m:
            sid = unquote(m.group(1))
            try:
                payload = _parse_json()
                sources = load_sources(data_dir)
                for i, s in enumerate(sources):
                    if s.get("id") == sid:
                        updated = dict(s)
                        updated.update(payload)
                        updated["id"] = sid
                        sources[i] = updated
                        save_sources(data_dir, sources)
                        return _json_resp(updated)
                return _json_resp({"error": "Source not found"}, HTTPStatus.NOT_FOUND)
            except Exception as exc:  # noqa: BLE001
                return _json_resp({"error": str(exc)}, HTTPStatus.BAD_REQUEST)

        return _json_resp({"error": f"Not found: {path}"}, HTTPStatus.NOT_FOUND)

    # ---- PATCH ----
    if method == "PATCH":
        m = re.match(r"^/api/items/([^/]+)$", path)
        if not m:
            return _json_resp({"error": f"Not found: {path}"}, HTTPStatus.NOT_FOUND)
        item_id = unquote(m.group(1))
        try:
            patch = _parse_json()
            cfg = load_config(data_dir)
            rows = load_items(data_dir)
            for row in rows:
                if row.get("id") == item_id:
                    for field in ("name", "kind", "url", "status", "region", "mode", "deadline", "opens", "notes", "watch"):
                        if field in patch:
                            row[field] = patch[field]
                    score_item(row, cfg)
                    save_items(data_dir, rows)
                    render_markdown(data_dir, rows, cfg=cfg)
                    return _json_resp(_attach_deadline_meta([row])[0])
            return _json_resp({"error": "Item not found"}, HTTPStatus.NOT_FOUND)
        except Exception as exc:  # noqa: BLE001
            return _json_resp({"error": str(exc)}, HTTPStatus.BAD_REQUEST)

    # ---- POST ----
    if method == "POST":
        m_read = re.match(r"^/api/digests/(\d{4}-\d{2}-\d{2})/read$", path)
        if m_read:
            dstr = m_read.group(1)
            read_list = mark_digest_read(data_dir, dstr)
            return _json_resp({"ok": True, "date": dstr, "read_dates": read_list})

        if path == "/api/majors/apply":
            try:
                payload = _parse_json()
                major_ids = [str(m).strip() for m in (payload.get("majors") or []) if str(m).strip()]
                custom_major = str(payload.get("custom_major") or "").strip()
                existing = load_config(data_dir)
                existing["selected_majors"] = major_ids
                existing["custom_major"] = custom_major
                suggested = keywords_for_majors(major_ids, custom_major=custom_major)
                if payload.get("replace_keywords", False):
                    existing["include_keywords"] = suggested
                else:
                    merged_kws = dict(existing.get("include_keywords") or {})
                    for k, v in suggested.items():
                        merged_kws.setdefault(k, v)
                    existing["include_keywords"] = merged_kws
                saved = save_config(data_dir, existing)
                rows = load_items(data_dir)
                for r in rows:
                    score_item(r, saved)
                save_items(data_dir, rows)
                render_markdown(data_dir, rows, cfg=saved)
                return _json_resp({"config": saved, "rescored": len(rows)})
            except Exception as exc:  # noqa: BLE001
                return _json_resp({"error": str(exc)}, HTTPStatus.BAD_REQUEST)

        if path == "/api/items":
            try:
                payload = _parse_json()
                records = payload if isinstance(payload, list) else [payload]
                cfg = load_config(data_dir)
                added, updated, rows = upsert_items(data_dir, records, cfg=cfg)
                render_markdown(data_dir, rows, cfg=cfg)
                return _json_resp({"added": added, "updated": updated, "total": len(rows)}, HTTPStatus.CREATED)
            except Exception as exc:  # noqa: BLE001
                return _json_resp({"error": str(exc)}, HTTPStatus.BAD_REQUEST)

        if path == "/api/items/import":
            try:
                payload = _parse_json()
                fmt = str(payload.get("format") or "json").lower()
                content = str(payload.get("content") or "")
                cfg = load_config(data_dir)
                if fmt == "json":
                    parsed_items = json.loads(content)
                    if isinstance(parsed_items, dict):
                        parsed_items = [parsed_items]
                elif fmt == "csv":
                    reader = csv.DictReader(io.StringIO(content))
                    parsed_items = []
                    for row in reader:
                        clean = {k.strip(): (v or "").strip() for k, v in row.items() if k}
                        if "watch" in clean:
                            clean["watch"] = clean["watch"].lower() in ("true", "1", "yes", "y")
                        parsed_items.append(clean)
                else:
                    return _json_resp({"error": "format must be json or csv"}, HTTPStatus.BAD_REQUEST)
                added, updated, rows = upsert_items(data_dir, parsed_items, cfg=cfg)
                render_markdown(data_dir, rows, cfg=cfg)
                return _json_resp({"added": added, "updated": updated, "total": len(rows)})
            except Exception as exc:  # noqa: BLE001
                return _json_resp({"error": str(exc)}, HTTPStatus.BAD_REQUEST)

        if path == "/api/rescore":
            cfg = load_config(data_dir)
            rows = load_items(data_dir)
            for r in rows:
                score_item(r, cfg)
            save_items(data_dir, rows)
            render_markdown(data_dir, rows, cfg=cfg)
            return _json_resp({"rescored": len(rows), "items": _attach_deadline_meta(rows)})

        if path == "/api/sources":
            try:
                payload = _parse_json()
                sources = load_sources(data_dir)
                url = str(payload.get("url") or "").strip()
                name = str(payload.get("name") or url).strip()
                if not url:
                    return _json_resp({"error": "请填写网址"}, HTTPStatus.BAD_REQUEST)
                sid = str(payload.get("id") or "").strip() or hashlib.sha1(url.encode("utf-8")).hexdigest()[:10]
                entry = {
                    "id": sid,
                    "name": name,
                    "type": str(payload.get("type") or "link_watcher"),
                    "url": url,
                    "default_kind": str(payload.get("default_kind") or "research"),
                    "region": str(payload.get("region") or ""),
                    "url_include_regex": str(payload.get("url_include_regex") or ""),
                    "url_exclude_regex": str(payload.get("url_exclude_regex") or ""),
                    "same_domain_only": bool(payload.get("same_domain_only", False)),
                    "seed_on_first_run": bool(payload.get("seed_on_first_run", True)),
                    "enabled": bool(payload.get("enabled", True)),
                    "last_fetched": "",
                    "last_found_count": 0,
                }
                sources.append(entry)
                save_sources(data_dir, sources)
                return _json_resp(entry, HTTPStatus.CREATED)
            except Exception as exc:  # noqa: BLE001
                return _json_resp({"error": str(exc)}, HTTPStatus.BAD_REQUEST)

        if path == "/api/actions/run_digest":
            try:
                payload = _parse_json()
                dry_run = bool(payload.get("dry_run", False))
                no_notify = bool(payload.get("no_notify", False))
                cfg = load_config(data_dir)
                report = run_check_all(data_dir, cfg, fetch_fn=fetch_fn)
                dig = generate_digest(data_dir, cfg, run_report=report)
                ok, errs = lint_digest(dig["txt_path"], cfg)
                dig["lint_ok"] = ok
                dig["lint_errors"] = errs
                render_markdown(data_dir, load_items(data_dir), cfg=cfg)
                if no_notify:
                    notif_res = {"ok": True, "skipped": True, "message": "已跳过桌面通知"}
                else:
                    kwargs: dict[str, Any] = {"dry_run": dry_run}
                    if notify_runner is not None:
                        kwargs["runner"] = notify_runner
                    notif_res = notify_digest(dig, cfg, **kwargs)
                return _json_resp({"check": report, "digest": dig, "notification": notif_res})
            except Exception as exc:  # noqa: BLE001
                return _json_resp({"error": str(exc)}, HTTPStatus.BAD_REQUEST)

        if path == "/api/actions/notify_test":
            try:
                payload = _parse_json()
                dry_run = bool(payload.get("dry_run", False))
                cfg = load_config(data_dir)
                kwargs = {"dry_run": dry_run, "cfg": cfg}
                if notify_runner is not None:
                    kwargs["runner"] = notify_runner
                return _json_resp(send_test_notification(**kwargs))
            except Exception as exc:  # noqa: BLE001
                return _json_resp({"error": str(exc)}, HTTPStatus.BAD_REQUEST)

        if path == "/api/actions/shutdown":
            if shutdown_cb is not None:
                threading.Timer(0.25, shutdown_cb).start()
            return _json_resp({"ok": True, "message": "程序已安全关闭"})

        return _json_resp({"error": f"Not found: {path}"}, HTTPStatus.NOT_FOUND)

    # ---- DELETE ----
    if method == "DELETE":
        m_item = re.match(r"^/api/items/([^/]+)$", path)
        if m_item:
            item_id = unquote(m_item.group(1))
            cfg = load_config(data_dir)
            rows = load_items(data_dir)
            new_rows = [r for r in rows if r.get("id") != item_id]
            if len(new_rows) == len(rows):
                return _json_resp({"error": "Item not found"}, HTTPStatus.NOT_FOUND)
            save_items(data_dir, new_rows)
            render_markdown(data_dir, new_rows, cfg=cfg)
            return _json_resp({"deleted": item_id, "total": len(new_rows)})

        m_src = re.match(r"^/api/sources/([^/]+)$", path)
        if m_src:
            sid = unquote(m_src.group(1))
            sources = load_sources(data_dir)
            new_sources = [s for s in sources if s.get("id") != sid]
            if len(new_sources) == len(sources):
                return _json_resp({"error": "Source not found"}, HTTPStatus.NOT_FOUND)
            save_sources(data_dir, new_sources)
            return _json_resp({"deleted": sid, "total": len(new_sources)})

        return _json_resp({"error": f"Not found: {path}"}, HTTPStatus.NOT_FOUND)

    return _json_resp({"error": f"Method not allowed: {method}"}, HTTPStatus.METHOD_NOT_ALLOWED)


def make_handler(data_dir: Path, fetch_fn=default_fetch, shutdown_cb: Callable[[], None] | None = None):
    class TrackerHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _dispatch(self, method: str) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length > 0 else b""
            status, ctype, data, filename = handle_api_request(
                method, self.path, body, data_dir, fetch_fn=fetch_fn, shutdown_cb=shutdown_cb
            )
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            if filename:
                self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802
            self._dispatch("GET")

        def do_POST(self) -> None:  # noqa: N802
            self._dispatch("POST")

        def do_PUT(self) -> None:  # noqa: N802
            self._dispatch("PUT")

        def do_PATCH(self) -> None:  # noqa: N802
            self._dispatch("PATCH")

        def do_DELETE(self) -> None:  # noqa: N802
            self._dispatch("DELETE")

    return TrackerHandler


def _start_daily_scheduler(data_dir: Path, stop_event: threading.Event) -> threading.Thread:
    """Lightweight daemon thread: checks once per minute if daily_check_time has passed without today's digest."""

    def _loop() -> None:
        while not stop_event.wait(60):
            try:
                cfg = load_config(data_dir)
                if not cfg.get("auto_check_enabled", True):
                    continue
                target_hhmm = str(cfg.get("daily_check_time") or "08:00")
                now = datetime.now()
                if now.strftime("%H:%M") < target_hhmm:
                    continue
                today_str = today_iso()
                if (digests_dir(data_dir) / f"{today_str}.txt").exists():
                    continue
                report = run_check_all(data_dir, cfg)
                dig = generate_digest(data_dir, cfg, run_report=report)
                render_markdown(data_dir, load_items(data_dir), cfg=cfg)
                notify_digest(dig, cfg)
            except Exception:  # noqa: BLE001
                continue

    t = threading.Thread(target=_loop, name="daily-digest-scheduler", daemon=True)
    t.start()
    return t


def create_server(
    data_dir: Path,
    host: str = "127.0.0.1",
    port: int = 8765,
    fetch_fn=default_fetch,
    auto_port: bool = True,
) -> ThreadingHTTPServer:
    ensure_data_initialized(data_dir)
    server_holder: list[ThreadingHTTPServer] = []

    def _shutdown() -> None:
        if server_holder:
            server_holder[0].shutdown()

    handler_cls = make_handler(data_dir, fetch_fn=fetch_fn, shutdown_cb=_shutdown)
    max_tries = 20 if (auto_port and port != 0) else 1
    last_err: OSError | None = None
    for offset in range(max_tries):
        try:
            srv = ThreadingHTTPServer((host, port + offset), handler_cls)
            server_holder.append(srv)
            return srv
        except OSError as exc:
            last_err = exc
    raise last_err or OSError(f"无法绑定端口 {port}")


def serve_forever(
    data_dir: Path,
    host: str = "127.0.0.1",
    port: int = 8765,
    open_browser: bool = False,
    auto_port: bool = True,
) -> int:
    server = create_server(data_dir, host=host, port=port, auto_port=auto_port)
    stop_event = threading.Event()
    _start_daily_scheduler(data_dir, stop_event)

    actual_port = server.server_address[1]
    url = f"http://{host}:{actual_port}"
    print("=" * 56)
    print(f"OpportunityBot 已启动，请在浏览器中访问：{url}")
    print(f"数据目录：{data_dir}")
    print("点击网页右上角「安全关闭」或按 Ctrl+C 退出。")
    print("=" * 56)
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop_event.set()
        server.server_close()
        print("[已安全关闭]")
    return 0
