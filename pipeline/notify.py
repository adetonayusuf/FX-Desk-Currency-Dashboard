#!/usr/bin/env python3
"""
Sends alerts to every channel that is set up:

    Windows   a notification on this PC (always on; click it to open the dashboard)
    Telegram  to your phone, when TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID are in .env
    Email     when SMTP_USER, SMTP_PASSWORD and ALERT_EMAIL_TO are in .env
    Webhook   when ALERT_WEBHOOK_URL is in .env (Slack or Teams)

    python pipeline/notify.py --test             # send a test to every channel
    python pipeline/notify.py --find-telegram    # show your chat id after messaging your bot
"""

from __future__ import annotations

import argparse
import base64
import logging
import os
import smtplib
import subprocess
import sys
from email.message import EmailMessage
from pathlib import Path
from xml.sax.saxutils import escape

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "ingest"))
from common import ROOT, explain_network_error, setup_logging, use_windows_certificates  # noqa: E402

DASHBOARD = ROOT / "reports" / "NGN FX Dashboard.html"
log = logging.getLogger("notify")


def setting(name: str) -> str:
    return os.getenv(name, "").strip()


def windows(title: str, lines: list[str], urgent: bool = False) -> str:
    """Return '' on success, else the reason in plain words."""
    if sys.platform != "win32":
        return "only works on Windows"
    link = DASHBOARD.as_uri() if DASHBOARD.exists() else ""
    q = {'"': "&quot;"}
    attrs = f' activationType="protocol" launch="{escape(link, q)}"' if link else ""
    # an urgent notification stays on screen until it is dismissed
    attrs += ' scenario="reminder"' if urgent else ' duration="long"'
    buttons = "<actions>"
    if link:
        buttons += f'<action content="Open dashboard" activationType="protocol" arguments="{escape(link, q)}"/>'
    buttons += '<action content="Dismiss" activationType="system" arguments="dismiss"/></actions>'
    xml = (f'<toast{attrs}><visual><binding template="ToastGeneric"><text>{escape(title)}</text>'
           f'<text>{escape(chr(10).join(lines)[:400])}</text></binding></visual>{buttons}</toast>')
    app = r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe"
    script = f"""
$ErrorActionPreference = 'Stop'
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null
$x = New-Object Windows.Data.Xml.Dom.XmlDocument
$x.LoadXml([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{base64.b64encode(xml.encode()).decode()}')))
$n = [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{app}')
if ($n.Setting -ne 'Enabled') {{ [Console]::Error.Write("SETTING:" + $n.Setting); exit 3 }}
$n.Show([Windows.UI.Notifications.ToastNotification]::new($x))
"""
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand",
                            base64.b64encode(script.encode("utf-16-le")).decode()],
                           capture_output=True, timeout=40, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception as exc:
        return str(exc)[:200]
    if r.returncode == 3:
        return "notifications are turned off in Windows (Settings > System > Notifications)"
    return "" if r.returncode == 0 else r.stderr.decode(errors="replace").strip()[:200]


def telegram(title: str, lines: list[str]) -> str:
    import requests
    token, chat = setting("TELEGRAM_BOT_TOKEN"), setting("TELEGRAM_CHAT_ID")
    text = f"<b>{escape(title)}</b>\n" + "\n".join(escape(x) for x in lines)
    try:
        r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage", timeout=20,
                          json={"chat_id": chat, "text": text[:4000], "parse_mode": "HTML", "disable_web_page_preview": True})
        return "" if r.ok else f"Telegram said: {r.json().get('description', r.status_code)}"
    except (requests.RequestException, ValueError) as exc:
        return explain_network_error(exc).replace(token, "***")       # never write the token to a log


def email(title: str, lines: list[str]) -> str:
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = title, setting("SMTP_USER"), setting("ALERT_EMAIL_TO")
    msg.set_content("\n".join(lines) + "\n\nNGN FX pipeline")
    try:
        with smtplib.SMTP(setting("SMTP_HOST") or "smtp.gmail.com", int(setting("SMTP_PORT") or 587), timeout=30) as s:
            s.starttls()
            s.login(setting("SMTP_USER"), setting("SMTP_PASSWORD"))
            s.send_message(msg)
        return ""
    except smtplib.SMTPAuthenticationError:
        return "the mail server refused the sign-in (Gmail needs an app password, not your normal password)"
    except Exception as exc:
        return explain_network_error(exc)


def webhook(title: str, lines: list[str]) -> str:
    import requests
    try:
        r = requests.post(setting("ALERT_WEBHOOK_URL"), json={"text": f"*{title}*\n" + "\n".join(lines)}, timeout=20)
        return "" if r.ok else f"HTTP {r.status_code}"
    except requests.RequestException as exc:
        return explain_network_error(exc)


def channels() -> dict[str, bool]:
    return {
        "Windows": sys.platform == "win32",
        "Telegram": bool(setting("TELEGRAM_BOT_TOKEN") and setting("TELEGRAM_CHAT_ID")),
        "Email": bool(setting("SMTP_USER") and setting("SMTP_PASSWORD") and setting("ALERT_EMAIL_TO")),
        "Webhook": bool(setting("ALERT_WEBHOOK_URL")),
    }


def send(title: str, lines: list[str], urgent: bool = False, skip_windows: bool = False) -> dict[str, str]:
    """Send to every channel that is set up. Returns {channel: '' or the problem}."""
    use_windows_certificates()
    out = {}
    for name, on in channels().items():
        if not on or (name == "Windows" and skip_windows):
            continue
        if name == "Windows":
            out[name] = windows(title, lines, urgent)
        else:
            out[name] = {"Telegram": telegram, "Email": email, "Webhook": webhook}[name](title, lines)
        if out[name]:
            log.warning("%s alert not sent: %s", name, out[name])
    return out


def find_telegram() -> int:
    import requests
    use_windows_certificates()
    token = setting("TELEGRAM_BOT_TOKEN")
    if not token:
        print("Put TELEGRAM_BOT_TOKEN in .env first.")
        return 1
    try:
        r = requests.get(f"https://api.telegram.org/bot{token}/getUpdates", timeout=20).json()
    except (requests.RequestException, ValueError) as exc:
        print("Could not reach Telegram:", explain_network_error(exc).replace(token, "***"))
        return 1
    if not r.get("ok"):
        print("Telegram did not accept the token:", r.get("description"))
        return 1
    chats = {m["chat"]["id"]: m["chat"].get("first_name") or m["chat"].get("title")
             for u in r.get("result", []) for m in [u.get("message") or {}] if m.get("chat")}
    if not chats:
        print("No messages yet. Open your bot in Telegram, send it any message, then run this again.")
        return 1
    for cid, name in chats.items():
        print(f"TELEGRAM_CHAT_ID={cid}     ({name})")
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description="Send a test alert")
    p.add_argument("--test", action="store_true")
    p.add_argument("--find-telegram", action="store_true")
    a = p.parse_args()
    setup_logging()
    logging.getLogger().setLevel(logging.ERROR)
    if a.find_telegram:
        return find_telegram()
    res = send("NGN FX test alert", ["If you can read this, alerts work on this channel."])
    for name, on in channels().items():
        state = "not set up" if name not in res else ("SENT" if not res[name] else "FAILED - " + res[name])
        print(f"  {name:<9} {state}")
    return 1 if any(res.values()) or not res else 0


if __name__ == "__main__":
    sys.exit(main())
