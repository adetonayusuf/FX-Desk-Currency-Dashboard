"""Shared helpers for every NGN FX pipeline script."""

from __future__ import annotations

import logging
import os
import socket
import sys
from datetime import timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

try:
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")
except ImportError:
    pass

try:
    from zoneinfo import ZoneInfo

    WAT = ZoneInfo("Africa/Lagos")
except Exception:  # tzdata missing (some Windows installs)
    WAT = timezone(timedelta(hours=1))


def use_windows_certificates() -> bool:
    """Verify HTTPS against the operating system's certificate store.

    Antivirus and office networks that inspect HTTPS add their own root
    certificate to Windows but not to Python, which then refuses every site
    ("self-signed certificate in certificate chain"). Certificates are still
    fully verified; only the list of trusted issuers changes.
    """
    try:
        import truststore

        truststore.inject_into_ssl()
        return True
    except Exception:
        return False


def setup_logging(verbose: bool = False) -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")   # naira sign on Windows consoles
        except Exception:
            pass
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(message)s")


def database_url() -> str | None:
    return os.getenv("DATABASE_URL") or None


def connect():
    import psycopg

    url = database_url()
    if not url:
        logging.getLogger("db").error("DATABASE_URL is not set (see .env.example)")
        sys.exit(2)
    return psycopg.connect(url, autocommit=False, connect_timeout=15)


def explain_network_error(exc: BaseException | str) -> str:
    """Turn a long requests/urllib3 message into one plain sentence."""
    t = str(exc)
    if "CERTIFICATE_VERIFY_FAILED" in t:
        return ("the site's security certificate was not trusted - usually a Wi-Fi login or data-expired page, "
                "or antivirus inspecting HTTPS")
    if any(k in t for k in ("NameResolutionError", "getaddrinfo", "Failed to resolve")):
        return "the site's address could not be found - no internet connection"
    if any(k in t for k in ("ConnectTimeout", "Read timed out", "ReadTimeout", "timed out")):
        return "the site took too long to answer"
    if any(k in t for k in ("UNEXPECTED_EOF", "ConnectionReset", "RemoteDisconnected", "Connection aborted")):
        return "the connection dropped"
    return t[:200]


def online(hosts=(("www.cbn.gov.ng", 443), ("abokiforex.app", 443), ("api.frankfurter.dev", 443)), timeout=6) -> bool:
    """True if at least one of the data sites accepts a connection."""
    for host, port in hosts:
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True
        except OSError:
            continue
    return False
