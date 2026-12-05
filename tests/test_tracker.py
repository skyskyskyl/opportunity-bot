"""Offline unit tests for OpportunityBot (digest archive, native desktop notifications, zero-emoji gate)."""

from __future__ import annotations

import copy
import json
import re
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

from opp_tracker.config import DEFAULT_CONFIG, load_config, save_config
from opp_tracker.digest import (
    generate_digest,
    lint_digest,
    list_digests,
    load_digest_detail,
    mark_digest_read,
)
from opp_tracker.fetcher import parse_feed_xml, run_check_all
from opp_tracker.notifier import (
    build_macos_command,
    build_windows_command,
    notify_digest,
    send_desktop_notification,
)
from opp_tracker.rules import detect_signals, diff_summary, extract_dates, score_item, strip_html
from opp_tracker.searcher import (
    build_search_queries,
    parse_bing_rss,
    parse_duckduckgo_html,
    parse_openalex_works,
    run_web_discovery,
    search_web_query,
)
from opp_tracker.storage import (
    export_csv,
    export_ics,
    import_file,
    load_items,
    normalize_url,
    render_markdown,
    save_sources,
    upsert_items,
)
from opp_tracker.web import ensure_data_initialized, handle_api_request

PROJECT_ROOT = Path(__file__).resolve().parent.parent

EMOJI_RE = re.compile(
    "["
    "\U0001F000-\U0001FAFF"
    "\U00002600-\U000027BF"
    "\U00002300-\U000023FF"
    "\U0000FE0E-\U0000FE0F"
    "\U0000200D"
    "\U00002B50\U00002B55"
    "]"
)


class TestZeroEmojiCompliance(unittest.TestCase):
    def test_zero_emoji_across_repository(self):
        """Scan all project files for any Unicode Emoji character."""
        offenders: list[str] = []
        skip_dirs = {"__pycache__", ".git", ".pytest_cache"}

        for path in sorted(PROJECT_ROOT.rglob("*")):
            if path.is_dir():
                continue
            if any(part in skip_dirs for part in path.parts):
                continue
            if path.name.startswith("PROMPT") and path.suffix.lower() == ".md":
                continue
            if path.suffix.lower() in {".pyc", ".png", ".jpg", ".ico", ".zip"}:
                continue
            try:
                content = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            for lineno, line in enumerate(content.splitlines(), 1):
                m = EMOJI_RE.search(line)
                if m:
                    rel = path.relative_to(PROJECT_ROOT)
                    offenders.append(f"{rel}:{lineno}: U+{ord(m.group(0)):04X}")

        self.assertEqual(offenders, [], "Emoji characters detected:\n" + "\n".join(offenders))


class TestUrlAndStorage(unittest.TestCase):
    def test_normalize_url_dedupe(self):
        u1 = "https://EXAMPLE.EDU/programs/reu/?utm_source=twitter&id=42&ref=abc#apply"
        u2 = "https://example.edu:443/programs/reu?id=42"
        self.assertEqual(normalize_url(u1), normalize_url(u2))
        self.assertEqual(normalize_url(u1), "https://example.edu/programs/reu?id=42")

    def test_upsert_and_import_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            cfg = save_config(d, DEFAULT_CONFIG)
            csv_file = d / "seeds.csv"
            csv_file.write_text(
                "name,kind,url,region,deadline,watch,notes\n"
                "CSV Lab,lab,https://example.edu/lab,US-CA,2027-03-01,true,undergraduate research\n",
                encoding="utf-8",
            )
            added, updated = import_file(d, csv_file, cfg=cfg)
            self.assertEqual((added, updated), (1, 0))
            rows = load_items(d)
            self.assertTrue(rows[0]["watch"])

            render_markdown(d, rows, cfg=cfg)
            self.assertTrue((d / "checked.md").is_file())
            self.assertIn("CSV Lab", export_csv(d, rows).read_text(encoding="utf-8-sig"))
            self.assertIn("SUMMARY:[DDL] CSV Lab", export_ics(d, rows, window_days=400, today=date(2027, 2, 1)).read_text(encoding="utf-8"))


class TestRulesEngine(unittest.TestCase):
    def test_html_denoise_diff_and_signals(self):
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        cfg["target_cycles"] = ["2027"]
        old_html = "<nav>Menu</nav><main><h1>Summer 2026</h1><p>Applications are closed.</p></main><footer>Copyright 2026</footer>"
        new_html = "<nav>Menu 2</nav><main><h1>Summer 2027</h1><p>Applications are now open! Deadline: Feb 15, 2027.</p></main><footer>Copyright 2027</footer>"
        old_txt = strip_html(old_html, cfg["ignore_line_patterns"])
        new_txt = strip_html(new_html, cfg["ignore_line_patterns"])
        self.assertNotIn("Menu", old_txt)
        self.assertIn("Applications are now open", diff_summary(old_txt, new_txt))
        self.assertIn("OPEN_SIGNAL", detect_signals(new_txt, cfg))
        self.assertIn("2027-02-15", extract_dates(new_txt))

    def test_scoring_and_plain_keyword_flags(self):
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        cfg["target_cycles"] = ["2027"]
        cfg["region_weights"]["US-CA"] = 3
        cfg["include_keywords"] = {"economics": 9, "undergraduate": 5}
        cfg["exclude_keywords"] = {"phd only": 8}
        item = {
            "name": "Economics Undergraduate Summer 2027",
            "region": "US-CA",
            "notes": "Open to US citizens only. Program fee applies. Rising juniors preferred.",
            "url": "https://example.edu/econ",
        }
        scored = score_item(item, cfg)
        self.assertEqual(scored["score"], 19)
        self.assertIn("[注意: 疑似限公民/绿卡]", scored["flags"])
        self.assertIn("[注意: 疑似限高年级/研究生]", scored["flags"])
        self.assertIn("[注意: 疑似收费项目]", scored["flags"])
        self.assertIn("[高匹配]", scored["flags"])


class TestFetcherAndDiscovery(unittest.TestCase):
    def test_rss_and_link_watcher_and_watch_pool(self):
        rss_xml = '<rss version="2.0"><channel><item><title>2027 Intern</title><link>https://a.edu/1</link></item></channel></rss>'
        self.assertEqual(len(parse_feed_xml(rss_xml)), 1)

        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            cfg = save_config(d, DEFAULT_CONFIG)
            upsert_items(d, [{"name": "Test Program", "kind": "research", "url": "https://uni.edu/p", "watch": True}], cfg=cfg)
            save_sources(d, [{"id": "s1", "name": "List", "type": "link_watcher", "url": "https://uni.edu/list", "default_kind": "person", "enabled": True}])

            def fetch_v1(u):
                return "<main>Applications are closed.</main>" if u.endswith("/p") else '<a href="/people/a">Prof A</a>'

            def fetch_v2(u):
                return "<main>2027 Applications are now open! Deadline: 2027-03-01</main>" if u.endswith("/p") else '<a href="/people/a">Prof A</a><a href="/people/b">Prof B</a>'

            rep1 = run_check_all(d, cfg, fetch_fn=fetch_v1)
            self.assertEqual(len(rep1["new_items"]), 1)

            rep2 = run_check_all(d, cfg, fetch_fn=fetch_v2)
            self.assertEqual(len(rep2["changed_items"]), 1)
            self.assertEqual(rep2["changed_items"][0]["change_type"], "OPEN_SIGNAL")
            self.assertEqual(len(rep2["new_items"]), 1)
            self.assertEqual(rep2["new_items"][0]["name"], "Prof B")


class TestDesktopNotifications(unittest.TestCase):
    def test_macos_and_windows_escaping_and_mocked_runner(self):
        tricky_msg = 'Item "A" & \'B\'\n$(rm -rf /)\\end'

        # macOS command escaping
        mac_cmd = build_macos_command("OpportunityBot", 'Sub "1"', tricky_msg)
        self.assertEqual(mac_cmd[0], "osascript")
        self.assertNotIn("\n", mac_cmd[2])
        self.assertIn('\\"A\\"', mac_cmd[2])
        self.assertIn("\\\\end", mac_cmd[2])

        # Windows PowerShell single-quote escaping
        win_cmd = build_windows_command("OpportunityBot", "Sub '1'", tricky_msg)
        self.assertEqual(win_cmd[0], "powershell")
        self.assertNotIn("\n", win_cmd[-1])
        self.assertIn("''B''", win_cmd[-1])

        calls = []

        def fake_run(cmd, **kwargs):
            calls.append((cmd, kwargs))
            return SimpleNamespace(returncode=0, stderr="")

        r_mac = send_desktop_notification("OpportunityBot", "测试", tricky_msg, platform_name="Darwin", runner=fake_run)
        self.assertTrue(r_mac["ok"])
        self.assertEqual(r_mac["platform"], "macos")

        r_win = send_desktop_notification("OpportunityBot", "测试", tricky_msg, platform_name="Windows", runner=fake_run)
        self.assertTrue(r_win["ok"])
        self.assertEqual(r_win["platform"], "windows")
        self.assertEqual(len(calls), 2)

        # notify_digest respects desktop_notify_enabled=False
        cfg_off = copy.deepcopy(DEFAULT_CONFIG)
        cfg_off["desktop_notify_enabled"] = False
        skipped = notify_digest({"date": "2026-12-04", "counts": {}}, cfg_off, runner=fake_run)
        self.assertTrue(skipped["skipped"])
        self.assertEqual(len(calls), 2)


class TestDigestArchiveAndWebApi(unittest.TestCase):
    def test_digest_archive_read_state_and_clean_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            ensure_data_initialized(d)

            # Verify no email/relay/wechat fields remain in config
            cfg = load_config(d)
            self.assertNotIn("recipient_email", cfg)
            self.assertNotIn("notifications", cfg)
            self.assertNotIn("relay_url", cfg)
            self.assertEqual(cfg["daily_check_time"], "08:00")
            self.assertTrue(cfg["desktop_notify_enabled"])

            # Verify no relay/ directory exists in project
            self.assertFalse((PROJECT_ROOT / "relay").exists())

            # Verify HTML has no email/relay/wechat inputs and no Emoji
            st, _ct, html_bytes, _ = handle_api_request("GET", "/", b"", d)
            self.assertEqual(st, 200)
            html_str = html_bytes.decode("utf-8")
            self.assertIn("每日日报", html_str)
            self.assertNotIn("接收邮箱", html_str)
            self.assertNotIn("PushPlus", html_str)
            self.assertNotIn("Resend", html_str)
            self.assertIsNone(EMOJI_RE.search(html_str))

            # Generate two historical digests and test archive list + detail + read toggle via API
            upsert_items(
                d,
                [{"name": "Summer CS Research", "kind": "research", "url": "https://uni.edu/cs", "deadline": "2026-12-10", "watch": True}],
                cfg=cfg,
            )
            dig1 = generate_digest(d, cfg, ref_date=date(2026, 12, 3))
            dig2 = generate_digest(d, cfg, ref_date=date(2026, 12, 4))
            ok, errs = lint_digest(dig2["txt_path"], cfg)
            self.assertTrue(ok, f"Lint failed: {errs}")

            def req(method: str, path: str, body=None):
                data = json.dumps(body).encode("utf-8") if body is not None else b""
                code, _ctype, resp_bytes, _fn = handle_api_request(
                    method,
                    path,
                    data,
                    d,
                    fetch_fn=lambda _u: "<main>2027 Applications are now open!</main>",
                    notify_runner=lambda cmd, **kw: SimpleNamespace(returncode=0, stderr=""),
                )
                return code, json.loads(resp_bytes.decode("utf-8"))

            # List digests newest-first, both unread
            code, lst = req("GET", "/api/digests")
            self.assertEqual(code, 200)
            self.assertEqual([x["date"] for x in lst["digests"]], ["2026-12-04", "2026-12-03"])
            self.assertTrue(lst["digests"][0]["unread"])

            # Fetch single day detail
            code, detail = req("GET", "/api/digests/2026-12-04")
            self.assertEqual(code, 200)
            self.assertEqual(detail["date"], "2026-12-04")
            self.assertEqual(len(detail["sections"]["upcoming"]), 1)

            # Mark 2026-12-04 as read
            code, rd = req("POST", "/api/digests/2026-12-04/read", {})
            self.assertEqual(code, 200)
            self.assertIn("2026-12-04", rd["read_dates"])

            code, lst2 = req("GET", "/api/digests")
            self.assertFalse(lst2["digests"][0]["unread"])
            self.assertTrue(lst2["digests"][1]["unread"])

            # Run digest + desktop notification via API
            code, run_res = req("POST", "/api/actions/run_digest", {})
            self.assertEqual(code, 200)
            self.assertTrue(run_res["digest"]["lint_ok"])
            self.assertTrue(run_res["notification"]["ok"])

            # Test notification API
            code, nt = req("POST", "/api/actions/notify_test", {})
            self.assertEqual(code, 200)
            self.assertTrue(nt["ok"])


class TestWebAndAcademicSearcher(unittest.TestCase):
    def test_query_builder_for_majors_and_kinds(self):
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        cfg["target_cycles"] = ["Summer 2027"]
        cfg["enabled_kinds"] = ["research", "internship", "person"]
        cfg["include_keywords"] = {"machine learning": 9, "systems": 7, "NLP": 6}
        q = build_search_queries(cfg)
        self.assertIn("research", q)
        self.assertIn("internship", q)
        self.assertIn("person", q)
        self.assertNotIn("lab", q)
        self.assertTrue(any("machine learning" in s and "2027" in s for s in q["research"]))
        self.assertTrue(any("internship" in s and "2027" in s for s in q["internship"]))
        self.assertIn("machine learning", q["person"][0])

        # Fallback to selected major when include_keywords is empty
        cfg2 = copy.deepcopy(DEFAULT_CONFIG)
        cfg2["selected_majors"] = ["econ"]
        cfg2["enabled_kinds"] = ["research"]
        q2 = build_search_queries(cfg2)
        self.assertTrue(any("economics" in s for s in q2["research"]))

    def test_parsers_bing_ddg_openalex(self):
        bing_xml = """<?xml version="1.0" encoding="utf-8"?>
        <rss version="2.0"><channel>
          <item>
            <title>MIT Summer Research 2027</title>
            <link>https://web.mit.edu/summer-research</link>
            <description>Undergraduate stipend program for 2027.</description>
          </item>
        </channel></rss>"""
        b_res = parse_bing_rss(bing_xml)
        self.assertEqual(len(b_res), 1)
        self.assertEqual(b_res[0]["url"], "https://web.mit.edu/summer-research")

        ddg_html = (
            '<div class="result">'
            '<a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fcs.stanford.edu%2Fintern2027">Stanford CS Intern 2027</a>'
            '<a class="result__snippet">Apply by Feb 10, 2027. US citizens only.</a>'
            '</div>'
        )
        d_res = parse_duckduckgo_html(ddg_html)
        self.assertEqual(len(d_res), 1)
        self.assertEqual(d_res[0]["url"], "https://cs.stanford.edu/intern2027")
        self.assertIn("US citizens only", d_res[0]["snippet"])

        oa_json = json.dumps({
            "results": [
                {
                    "display_name": "Causal Inference in Macro Policy",
                    "publication_year": 2026,
                    "authorships": [
                        {"author": {"display_name": "Student First", "id": "https://openalex.org/A1"}, "is_corresponding": False, "institutions": []},
                        {
                            "author": {"display_name": "Prof. Alex Smith", "id": "https://openalex.org/A2", "orcid": "https://orcid.org/0000-0001-2345-6789"},
                            "is_corresponding": True,
                            "institutions": [{"display_name": "UC Berkeley", "country_code": "US"}],
                        },
                    ],
                }
            ]
        })
        p_res = parse_openalex_works(oa_json)
        self.assertEqual(len(p_res), 1)
        self.assertIn("Prof. Alex Smith", p_res[0]["name"])
        self.assertIn("UC Berkeley", p_res[0]["name"])
        self.assertEqual(p_res[0]["url"], "https://orcid.org/0000-0001-2345-6789")

    def test_engine_fallback_when_primary_fails(self):
        bing_xml = """<?xml version="1.0" encoding="utf-8"?>
        <rss version="2.0"><channel><item>
          <title>Econ Summer 2027</title>
          <link>https://econ.edu/summer2027</link>
          <description>Undergraduate research assistantship.</description>
        </item></channel></rss>"""

        def fake_fetch(url):
            if "duckduckgo.com" in url:
                raise RuntimeError("DDG rate limited")
            if "bing.com" in url:
                return bing_xml
            raise RuntimeError("unexpected")

        hits, errs = search_web_query("economics summer 2027", fetch_fn=fake_fetch)
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["engine"], "bing_rss")
        self.assertEqual(hits[0]["url"], "https://econ.edu/summer2027")
        self.assertEqual(len(errs), 1)

    def test_zero_url_discovery_dedupe_scoring_and_digest(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            cfg = copy.deepcopy(DEFAULT_CONFIG)
            cfg["enabled_kinds"] = ["research", "person"]
            cfg["include_keywords"] = {"economics": 9, "undergraduate": 6}
            cfg["target_cycles"] = ["2027"]
            cfg = save_config(d, cfg)

            bing_xml = """<?xml version="1.0" encoding="utf-8"?>
            <rss version="2.0"><channel>
              <item>
                <title>Economics Undergraduate Summer Research 2027</title>
                <link>https://econ.example.edu/summer2027?utm_source=bing</link>
                <description>Undergraduate summer research in economics. US citizens only.</description>
              </item>
              <item>
                <title>Wikipedia Economics</title>
                <link>https://en.wikipedia.org/wiki/Economics</link>
                <description>Encyclopedia article</description>
              </item>
            </channel></rss>"""

            oa_json = json.dumps({
                "results": [
                    {
                        "display_name": "Empirical Economics and Labor Markets",
                        "publication_year": 2026,
                        "authorships": [
                            {
                                "author": {"display_name": "Dr. Clara Lin", "id": "https://openalex.org/A99"},
                                "is_corresponding": True,
                                "institutions": [{"display_name": "Stanford University", "country_code": "US"}],
                            }
                        ],
                    }
                ]
            })

            def fake_fetch(url):
                if "duckduckgo.com" in url:
                    return (
                        '<a class="result__a" href="https://econ.example.edu/summer2027?utm_source=ddg">Economics Undergraduate Summer Research 2027</a>'
                        '<div class="result__snippet">Undergraduate summer research in economics. US citizens only.</div>'
                        '<a class="result__a" href="https://en.wikipedia.org/wiki/Economics">Wikipedia Economics</a>'
                        '<div class="result__snippet">Encyclopedia article</div>'
                    )
                if "api.openalex.org" in url:
                    return oa_json
                if "econ.example.edu/summer2027" in url:
                    return "<main><h1>Economics Summer 2027</h1><p>Applications are now open! Deadline: 2027-02-20. US citizens only.</p></main>"
                return ""

            # Run full pipeline with ZERO manually added URLs
            rep = run_check_all(d, cfg, fetch_fn=fake_fetch, delay_sec=0)
            self.assertEqual(rep["search_discovered"], 2)  # wikipedia filtered out
            self.assertEqual(rep["errors"], [])

            dig = generate_digest(d, cfg, run_report=rep, ref_date=date(2027, 2, 15))
            self.assertIn("Economics Undergraduate Summer Research 2027", dig["plain_text"])
            self.assertIn("Dr. Clara Lin", dig["plain_text"])
            self.assertIn("[注意: 疑似限公民/绿卡]", dig["plain_text"])
            self.assertIn("2027-02-20", dig["plain_text"])
            ok, errs = lint_digest(dig["txt_path"], cfg)
            self.assertTrue(ok, f"Lint failed: {errs}")

            # Verify all-network-error case surfaces explicit error instead of silent 0
            def always_fail(_u):
                raise TimeoutError("network unreachable")

            err_res = run_web_discovery([], set(), cfg, fetch_fn=always_fail, delay_sec=0)
            self.assertEqual(err_res["new_items"], [])
            self.assertTrue(err_res["errors"])
            self.assertIn("全网搜索全部失败", err_res["errors"][0])


class TestBilingualSupport(unittest.TestCase):
    def test_english_config_digest_notification_and_ui_toggle(self):
        from opp_tracker.config import MAJOR_CATALOG
        from opp_tracker.notifier import build_digest_notification_payload, send_test_notification

        # Every major has an English name
        for m in MAJOR_CATALOG:
            self.assertTrue(m.get("name_en"), f"Missing name_en for major {m['id']}")

        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            cfg = save_config(d, {"language": "en", "include_keywords": {"economics": 8}})
            self.assertEqual(cfg["language"], "en")
            for k in cfg["available_kinds"]:
                self.assertTrue(k.get("label_en"))
            for fl in cfg["eligibility_flags"]:
                self.assertTrue(fl.get("label_en"))

            # Toggle via API persists language
            code, _, body, _ = handle_api_request(
                "PUT",
                "/api/config",
                json.dumps({"language": "en"}).encode("utf-8"),
                d,
            )
            self.assertEqual(code, 200)
            self.assertEqual(json.loads(body.decode("utf-8"))["language"], "en")

            # English digest generation + lint
            dig = generate_digest(d, cfg, run_report={}, ref_date=date(2027, 2, 15))
            self.assertIn("Summary:", dig["plain_text"])
            self.assertIn("1. Status Changes & Open Signals", dig["plain_text"])
            self.assertIn("4. Faculty & Labs", dig["plain_text"])
            ok, errs = lint_digest(dig["txt_path"], cfg)
            self.assertTrue(ok, f"English digest lint failed: {errs}")

            # English desktop notification payload & test notification
            title, sub, msg = build_digest_notification_payload(dig, cfg=cfg)
            self.assertEqual(title, "OpportunityBot")
            self.assertIn("Daily digest ready", sub)
            self.assertIn("Open the dashboard", msg)

            test_res = send_test_notification(dry_run=True, platform_name="Darwin", cfg=cfg)
            self.assertTrue(test_res["ok"])
            self.assertEqual(test_res["subtitle"], "Notification Test")

            # HTML contains language toggle button and English dictionary
            html_code, _, html_bytes, _ = handle_api_request("GET", "/", b"", d)
            self.assertEqual(html_code, 200)
            html_str = html_bytes.decode("utf-8")
            self.assertIn('id="btnLangToggle"', html_str)
            self.assertIn("toggleLanguage()", html_str)
            self.assertIn("Daily Digests", html_str)


if __name__ == "__main__":
    unittest.main()
