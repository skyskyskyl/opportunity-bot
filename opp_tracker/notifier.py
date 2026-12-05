"""Zero-dependency native OS desktop notifications (macOS osascript, Windows PowerShell, Linux notify-send)."""

from __future__ import annotations

import platform
import re
import subprocess
from typing import Any, Callable

RunnerFn = Callable[..., Any]


def _clean_text(text: str, max_len: int = 240) -> str:
    """Collapse control characters and newlines into single spaces to prevent script injection."""
    cleaned = re.sub(r"[\r\n\t\x00-\x1f]+", " ", str(text or "")).strip()
    return cleaned[:max_len]


def _escape_applescript(text: str) -> str:
    """Escape text for safe inclusion inside an AppleScript double-quoted string."""
    return _clean_text(text).replace("\\", "\\\\").replace('"', '\\"')


def _escape_powershell_single(text: str) -> str:
    """Escape text for safe inclusion inside a PowerShell single-quoted string."""
    return _clean_text(text).replace("'", "''")


def build_macos_command(title: str, subtitle: str, message: str) -> list[str]:
    t = _escape_applescript(title)
    st = _escape_applescript(subtitle)
    m = _escape_applescript(message)
    script = f'display notification "{m}" with title "{t}" subtitle "{st}"'
    return ["osascript", "-e", script]


def build_windows_command(title: str, subtitle: str, message: str) -> list[str]:
    full_title = _escape_powershell_single(f"{title} - {subtitle}" if subtitle else title)
    body = _escape_powershell_single(message)
    ps_script = (
        "Add-Type -AssemblyName System.Windows.Forms; "
        "$n = New-Object System.Windows.Forms.NotifyIcon; "
        "$n.Icon = [System.Drawing.SystemIcons]::Information; "
        "$n.Visible = $true; "
        f"$n.ShowBalloonTip(5000, '{full_title}', '{body}', [System.Windows.Forms.ToolTipIcon]::Info); "
        "Start-Sleep -Milliseconds 300; "
        "$n.Dispose()"
    )
    return ["powershell", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", ps_script]


def build_linux_command(title: str, subtitle: str, message: str) -> list[str]:
    head = _clean_text(f"{title} - {subtitle}" if subtitle else title)
    body = _clean_text(message)
    return ["notify-send", head, body]


def send_desktop_notification(
    title: str,
    subtitle: str,
    message: str,
    dry_run: bool = False,
    platform_name: str | None = None,
    runner: RunnerFn = subprocess.run,
) -> dict[str, Any]:
    """Send a native desktop notification using OS built-in tools."""
    sys_name = (platform_name or platform.system()).lower()
    if sys_name == "darwin":
        cmd = build_macos_command(title, subtitle, message)
        os_tag = "macos"
    elif sys_name == "windows":
        cmd = build_windows_command(title, subtitle, message)
        os_tag = "windows"
    else:
        cmd = build_linux_command(title, subtitle, message)
        os_tag = "linux"

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "platform": os_tag,
            "command": cmd,
            "title": title,
            "subtitle": subtitle,
            "message": f"[模拟通知] {title} | {subtitle} | {message}",
        }

    try:
        proc = runner(cmd, capture_output=True, text=True, timeout=10, check=False)
        rc = getattr(proc, "returncode", 0)
        if rc == 0:
            return {
                "ok": True,
                "platform": os_tag,
                "title": title,
                "subtitle": subtitle,
                "message": "已发送系统桌面通知",
            }
        err_txt = (getattr(proc, "stderr", "") or "").strip()[:160]
        return {
            "ok": False,
            "platform": os_tag,
            "message": f"桌面通知返回错误码 {rc}: {err_txt}",
        }
    except FileNotFoundError:
        return {
            "ok": False,
            "platform": os_tag,
            "message": f"当前系统缺少通知命令 ({cmd[0]})",
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "platform": os_tag,
            "message": f"桌面通知失败：{exc}",
        }


def build_digest_notification_payload(dig: dict[str, Any], cfg: dict[str, Any] | None = None) -> tuple[str, str, str]:
    """Create concise (title, subtitle, message) for a generated daily digest."""
    en = bool(cfg and str(cfg.get("language") or "").lower().startswith("en"))
    date_str = str(dig.get("date") or "")
    counts = dig.get("counts") or {}
    changed = int(counts.get("changed", 0))
    upcoming = int(counts.get("upcoming", 0))
    opps = int(counts.get("opportunities", 0))
    people = int(counts.get("people_lab", 0))

    title = "OpportunityBot"
    if en:
        subtitle = f"Daily digest ready ({date_str})"
        parts = []
        if changed:
            parts.append(f"{changed} updated/open")
        if upcoming:
            parts.append(f"{upcoming} upcoming deadlines")
        if opps:
            parts.append(f"{opps} opportunities")
        if people:
            parts.append(f"{people} faculty/labs")
        if not parts:
            body = "No new changes today. Open the dashboard for details."
        else:
            body = ", ".join(parts) + ". Open the dashboard for details."
        return title, subtitle, body

    subtitle = f"今日日报已生成（{date_str}）"
    parts = []
    if changed:
        parts.append(f"发现 {changed} 项更新/疑似开放")
    if upcoming:
        parts.append(f"{upcoming} 项即将截止")
    if opps:
        parts.append(f"{opps} 项机会")
    if people:
        parts.append(f"{people} 项教授/实验室")
    if not parts:
        body = "今日暂无新增变更，点击网页查看详情"
    else:
        body = "，".join(parts) + "，点击网页查看详情"
    return title, subtitle, body


def notify_digest(
    dig: dict[str, Any],
    cfg: dict[str, Any],
    dry_run: bool = False,
    platform_name: str | None = None,
    runner: RunnerFn = subprocess.run,
) -> dict[str, Any]:
    en = str(cfg.get("language") or "").lower().startswith("en")
    if not cfg.get("desktop_notify_enabled", True):
        return {"ok": True, "skipped": True, "message": "Desktop notifications disabled" if en else "已关闭桌面通知"}
    title, subtitle, body = build_digest_notification_payload(dig, cfg=cfg)
    return send_desktop_notification(
        title=title,
        subtitle=subtitle,
        message=body,
        dry_run=dry_run,
        platform_name=platform_name,
        runner=runner,
    )


def send_test_notification(
    dry_run: bool = False,
    platform_name: str | None = None,
    runner: RunnerFn = subprocess.run,
    cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    en = bool(cfg and str(cfg.get("language") or "").lower().startswith("en"))
    return send_desktop_notification(
        title="OpportunityBot",
        subtitle="Notification Test" if en else "桌面通知测试",
        message="Desktop notifications are working." if en else "通知功能正常，每日日报生成后将自动提醒您。",
        dry_run=dry_run,
        platform_name=platform_name,
        runner=runner,
    )
