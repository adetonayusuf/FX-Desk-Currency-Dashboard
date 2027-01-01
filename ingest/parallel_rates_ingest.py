#!/usr/bin/env python3
"""
Collect parallel-market (black market / BDC street) naira rates and load them
into silver.fx_rate_observation.

Sources:

    ABOKI_FOREX  abokiforex.app - dealer buy/sell, updated hourly.
                 USD, GBP, EUR, CAD, CNY, XOF (quoted per 1,000 CFA).
                 Free public pages; robots.txt allows crawling and the terms of
                 use (19 Mar 2026) do not restrict automated reading. The same
                 company sells a JSON API (abokiforex.app/api).
    MONIERATE    api.monierate.com - licensed API, OFF until you put
                 MONIERATE_API_KEY in .env. Gives one parallel mid-point per
                 currency, used to cross-check Aboki Forex. One call per
                 currency, once a day (default USD, GBP, EUR). The first 100
                 calls are free, then about $0.01 each (Dec 2026).

Sites checked and NOT used because their terms do not allow it:
nairatodayrates.com, monierate.com pages, forexnaira.com (no scraping);
oluboba.com, nnn.ng (personal, non-commercial use only).

Your own dealer quotes go in data/manual/NGN FX Inputs.xlsx.

Parallel rates are indicative street quotes, not dealable bank rates.

How the numbers are read
    buy  = naira the dealer PAYS you for 1 unit (you sell FX)
    sell = naira you PAY the dealer for 1 unit (you buy FX)
    mid  = mid-point only (Monierate); never used as the lowest sell
    rate_date / observed_at = the source's own "updated" time, in Lagos time

Checks before anything is stored (failures go to ops.data_quality_issue and the
Data Health page):
    - buy and sell present and positive, buy <= sell
    - spread (sell - buy) / sell not above 20%   (warning above 12%)
    - sell within -25% / +60% of the CBN central rate
    - source updated within the last 3 days (older = REJECTED, not stored)
    - Monierate mid within 5% of the Aboki mid (else warning)

    python ingest/parallel_rates_ingest.py
    python ingest/parallel_rates_ingest.py --dry-run      # fetch and check, no writes

Exit codes: 0 at least one source loaded (warnings allowed), 1 every source
failed, 2 configuration error.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import logging
import os
import re
import sys
import time as _time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Callable

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (WAT, connect, database_url, explain_network_error, setup_logging,  # noqa: E402
                    use_windows_certificates)

use_windows_certificates()

PIPELINE_NAME = "parallel_rates"
USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/124.0 Safari/537.36 ngn-fx-pipeline/1.0 (personal treasury dashboard)")
TIMEOUT = 25
RETRIES = 2
PAUSE_SECONDS = 1.5          # polite gap between page requests

MAX_SPREAD = Decimal("0.20")         # reject above this
WARN_SPREAD = Decimal("0.12")        # warn above this
MIN_VS_CBN = Decimal("-0.25")        # sell vs CBN central, lower bound
MAX_VS_CBN = Decimal("0.60")         # sell vs CBN central, upper bound
MAX_SOURCE_GAP = Decimal("0.05")     # warn when the two sources' mid-points differ by more
STALE_AFTER = timedelta(days=3)

log = logging.getLogger(PIPELINE_NAME)


# ---------------------------------------------------------------------------
# data structures
# ---------------------------------------------------------------------------
@dataclass
class Quote:
    source: str
    ccy: str
    buy: Decimal | None
    sell: Decimal | None
    observed_at: datetime | None
    url: str
    note: str = ""
    mid: Decimal | None = None        # set instead of buy/sell for mid-only sources

    @property
    def mid_point(self) -> Decimal | None:
        if self.mid is not None:
            return self.mid
        return (self.buy + self.sell) / 2 if self.buy and self.sell else None

    @property
    def rate_date(self) -> date | None:
        return self.observed_at.astimezone(WAT).date() if self.observed_at else None


@dataclass
class SourceResult:
    source: str
    quotes: list[Quote] = field(default_factory=list)
    issues: list[tuple[str, date | None, str]] = field(default_factory=list)   # (severity, date, text)
    pages_ok: int = 0
    pages_failed: int = 0


# ---------------------------------------------------------------------------
# parsing helpers (pure functions - covered by tests/test_parallel_parsers.py)
# ---------------------------------------------------------------------------
_NUM = r"([0-9][0-9,]*(?:\.[0-9]+)?)"
_NAIRA = r"(?:&#8358;|&#x20a6;|&#X20A6;|₦|N)?\s*"


def to_decimal(text: str | None) -> Decimal | None:
    if text is None:
        return None
    t = text.replace(",", "").strip()
    if not t:
        return None
    try:
        v = Decimal(t)
    except InvalidOperation:
        return None
    return v if v > 0 else None


def parse_iso_ts(text: str | None) -> datetime | None:
    if not text:
        return None
    t = text.strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(t)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=WAT)


def meta_description(page: str) -> str:
    for tag in re.findall(r"<meta\s[^>]*>", page, re.I):
        if not re.search(r"name\s*=\s*[\"']description[\"']", tag, re.I):
            continue
        m = re.search(r'content\s*=\s*"([^"]*)"', tag, re.I) or re.search(r"content\s*=\s*'([^']*)'", tag, re.I)
        if m:
            return html.unescape(m.group(1))
    return ""


def parse_aboki(page: str) -> tuple[Decimal | None, Decimal | None, int, datetime | None, str]:
    """Return (buy, sell, unit, observed_at, how) for one abokiforex.app currency page.

    The 'Today's Rates Side by Side' table has rows
        Black market — dealers buy (you sell ...)   ₦1,525
        Black market — dealers sell (you buy ...)   ₦1,530
    and a header 'Naira per 1 USD' or 'Naira per 1,000 CFA'.
    Falls back to the page's meta description if the table is missing.
    """
    unit = 1
    mu = re.search(r"Naira per\s*" + _NUM + r"\s", page)
    if mu:
        u = to_decimal(mu.group(1))
        if u and u >= 1:
            unit = int(u)

    vals: dict[str, Decimal | None] = {}
    for side in ("buy", "sell"):
        m = re.search(
            r"<td[^>]*>\s*Black market\s*(?:&mdash;|&#8212;|—|-|–)\s*dealers\s+" + side +
            r"\b[^<]*</td>\s*<td[^>]*>\s*" + _NAIRA + _NUM,
            page, re.I)
        vals[side] = to_decimal(m.group(1)) if m else None
    how = "table"

    if vals["buy"] is None or vals["sell"] is None:
        desc = meta_description(page)
        patterns = [
            r"dealers buy at\s*₦\s*" + _NUM + r",?\s*sell at\s*₦\s*" + _NUM,
            r"₦\s*" + _NUM + r"\s*buy,\s*₦\s*" + _NUM + r"\s*sell",
        ]
        for pat in patterns:
            m = re.search(pat, desc, re.I)
            if m:
                vals["buy"] = vals["buy"] or to_decimal(m.group(1))
                vals["sell"] = vals["sell"] or to_decimal(m.group(2))
                how = "description"
                break

    ts = None
    mt = re.search(r"Rates updated\s*<time[^>]*datetime=[\"']([^\"']+)[\"']", page, re.I)
    if mt:
        ts = parse_iso_ts(mt.group(1))
    if ts is None:
        mt = re.search(r'"dateModified"\s*:\s*"([^"]+)"', page)
        ts = parse_iso_ts(mt.group(1)) if mt else None
    return vals["buy"], vals["sell"], unit, ts, how


# ---------------------------------------------------------------------------
# collectors
# ---------------------------------------------------------------------------
ABOKI_PAGES = {
    "USD": "https://abokiforex.app/dollar-to-naira-black-market",
    "GBP": "https://abokiforex.app/pounds-to-naira-black-market",
    "EUR": "https://abokiforex.app/euro-to-naira-black-market",
    "CAD": "https://abokiforex.app/canadian-dollar-to-naira-black-market",
    "CNY": "https://abokiforex.app/yuan-to-naira-black-market",
    "XOF": "https://abokiforex.app/cfa-xof-to-naira-black-market",
}

MONIERATE_URL = "https://api.monierate.com/core/rates/latest.json"


def fetch(session: requests.Session, url: str) -> tuple[int | None, str | None, str]:
    """Return (status, page, error). Certificate errors are not retried: they
    mean the network is intercepting traffic, and the next page would fail too."""
    err = ""
    for attempt in range(1, RETRIES + 2):
        try:
            r = session.get(url, timeout=TIMEOUT)
            if r.status_code == 200 and r.text:
                r.encoding = r.encoding or "utf-8"
                return r.status_code, r.text, ""
            err = f"HTTP {r.status_code}"
            if r.status_code in (403, 404, 410):
                break
        except requests.exceptions.SSLError as exc:
            err = explain_network_error(exc)
            if "CERTIFICATE_VERIFY_FAILED" in str(exc):
                return None, None, err
        except requests.RequestException as exc:
            err = explain_network_error(exc)
        _time.sleep(2 * attempt)
    return None, None, err


def collect_aboki(session: requests.Session, currencies: set[str]) -> SourceResult:
    res = SourceResult("ABOKI_FOREX")
    for ccy, url in ABOKI_PAGES.items():
        if ccy not in currencies:
            continue
        status, page, err = fetch(session, url)
        _time.sleep(PAUSE_SECONDS)
        if page is None:
            res.pages_failed += 1
            res.issues.append(("warning", None, f"ABOKI_FOREX {ccy}: page not read - {err}"))
            if "certificate" in err or "no internet" in err:
                break          # the other pages would fail the same way
            continue
        buy, sell, unit, ts, how = parse_aboki(page)
        if buy is None or sell is None:
            res.pages_failed += 1
            res.issues.append(("warning", None,
                               f"ABOKI_FOREX {ccy}: buy/sell not found on page - the site layout may have changed ({url})"))
            continue
        note = f"abokiforex.app {how}"
        if unit != 1:
            buy, sell = buy / unit, sell / unit
            note += f"; quoted per {unit:,} {ccy}, stored per 1"
        res.pages_ok += 1
        res.quotes.append(Quote("ABOKI_FOREX", ccy, buy, sell, ts, url, note))
    return res


def parse_monierate(payload: dict) -> tuple[Decimal | None, datetime | None, str]:
    """Return (mid, observed_at, error) from a latest.json?quote=NGN&market=parallel reply."""
    if payload.get("status") != "success":
        return None, None, str(payload.get("description") or payload.get("message") or "unknown error")
    data = payload.get("data") or {}
    if data.get("market") != "parallel":
        return None, None, f"expected the parallel market, got {data.get('market')!r}"
    rates = data.get("rates")
    if isinstance(rates, dict):
        rates = rates.get("NGN")
    mid = to_decimal(str(rates)) if rates is not None else None
    ts = None
    try:
        ts = datetime.fromtimestamp(float(data["timestamp"]) / 1000, tz=timezone.utc)
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        pass
    return mid, ts, "" if mid else "no rate in the reply"


def collect_monierate(session: requests.Session, currencies: set[str]) -> SourceResult:
    res = SourceResult("MONIERATE")
    key = os.getenv("MONIERATE_API_KEY", "").strip()
    wanted = [c.strip().upper() for c in os.getenv("MONIERATE_CURRENCIES", "USD,GBP,EUR").split(",")]
    for ccy in [c for c in wanted if c in currencies]:
        try:
            r = session.get(MONIERATE_URL, params={"base": ccy, "quote": "NGN", "market": "parallel"},
                            headers={"api_key": key, "Accept": "application/json"}, timeout=TIMEOUT)
            mid, ts, err = parse_monierate(r.json())
        except (requests.RequestException, ValueError) as exc:
            mid, ts, err = None, None, explain_network_error(exc)
        if mid is None:
            res.pages_failed += 1
            res.issues.append(("warning", None, f"MONIERATE {ccy}: {err}"))
            continue
        res.pages_ok += 1
        res.quotes.append(Quote("MONIERATE", ccy, None, None, ts, MONIERATE_URL, "parallel mid-point", mid=mid))
    return res


COLLECTORS: dict[str, Callable[[requests.Session, set[str]], SourceResult]] = {
    "ABOKI_FOREX": collect_aboki,
    "MONIERATE": collect_monierate,
}


# ---------------------------------------------------------------------------
# validation (pure - covered by tests)
# ---------------------------------------------------------------------------
def validate_quote(q: Quote, cbn_central: Decimal | None, now: datetime) -> tuple[bool, list[tuple[str, str]]]:
    """Return (keep, [(severity, message)])."""
    msgs: list[tuple[str, str]] = []
    tag = f"{q.source} {q.ccy}"
    if q.mid is None:
        if q.buy is None or q.sell is None:
            return False, [("error", f"{tag}: missing buy or sell")]
        if q.buy > q.sell:
            return False, [("error", f"{tag}: buy {q.buy} above sell {q.sell} - rejected")]
        spread = (q.sell - q.buy) / q.sell
        if spread > MAX_SPREAD:
            return False, [("error", f"{tag}: spread {spread:.1%} (buy {q.buy}, sell {q.sell}) above {MAX_SPREAD:.0%} - rejected")]
        if spread > WARN_SPREAD:
            msgs.append(("warning", f"{tag}: wide spread {spread:.1%} (buy {q.buy}, sell {q.sell})"))
    level = q.mid if q.mid is not None else q.sell
    if cbn_central:
        gap = level / cbn_central - 1
        if gap < MIN_VS_CBN or gap > MAX_VS_CBN:
            return False, msgs + [("error", f"{tag}: rate {level} is {gap:+.1%} vs CBN {cbn_central} - outside "
                                            f"{MIN_VS_CBN:+.0%}/{MAX_VS_CBN:+.0%}, rejected as a likely reading error")]
    else:
        msgs.append(("info", f"{tag}: no CBN rate to compare against"))
    if q.observed_at is None:
        msgs.append(("warning", f"{tag}: source gives no update time - collection time used"))
    elif now - q.observed_at > STALE_AFTER:
        return False, msgs + [("warning", f"{tag}: source last updated {q.observed_at.astimezone(WAT):%d %b %Y %H:%M} "
                                          f"- too old, not stored")]
    return True, msgs


def cross_check(quotes: list[Quote]) -> list[tuple[str, date | None, str]]:
    """Warn when sources disagree on the mid-point of a currency."""
    out = []
    by_ccy: dict[str, list[Quote]] = {}
    for q in quotes:
        if q.mid_point:
            by_ccy.setdefault(q.ccy, []).append(q)
    for ccy, qs in sorted(by_ccy.items()):
        if len(qs) < 2:
            continue
        lo, hi = min(qs, key=lambda x: x.mid_point), max(qs, key=lambda x: x.mid_point)
        gap = hi.mid_point / lo.mid_point - 1
        if gap > MAX_SOURCE_GAP:
            out.append(("warning", hi.rate_date,
                        f"{ccy}: sources disagree by {gap:.1%} on the mid rate "
                        f"({lo.source} {lo.mid_point:.4f} vs {hi.source} {hi.mid_point:.4f})"))
    return out


def fmt(v: Decimal | None) -> str:
    return f"{v:,.4f}".rstrip("0").rstrip(".") if v is not None else "-"


def monierate_due(conn) -> tuple[bool, str]:
    """The API is metered, so call it once a day at most."""
    if not os.getenv("MONIERATE_API_KEY", "").strip():
        return False, "no API key set (optional second source)"
    if conn is not None:
        with conn.cursor() as cur:
            cur.execute("""select 1 from silver.fx_rate_observation
                            where source_code = 'MONIERATE' and loaded_at::date = current_date limit 1""")
            if cur.fetchone():
                return False, "already collected today"
    return True, ""


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------
def main() -> int:
    p = argparse.ArgumentParser(description="Collect parallel-market naira rates")
    p.add_argument("--dry-run", action="store_true", help="fetch and check only, no database writes")
    p.add_argument("--source", choices=sorted(COLLECTORS), action="append",
                   help="collect only this source (repeatable); default all")
    args = p.parse_args()
    setup_logging()

    url = database_url()
    if not url and not args.dry_run:
        log.error("DATABASE_URL is not set (see .env.example)")
        return 2

    conn = connect() if url else None
    try:
        currencies = {"USD", "GBP", "EUR", "CAD", "CNY", "XOF"}
        cbn: dict[str, Decimal] = {}
        if conn:
            with conn.cursor() as cur:
                cur.execute("select iso_code from ref.summary_currency where is_active")
                rows = cur.fetchall()
                if rows:
                    currencies = {r[0] for r in rows}
                cur.execute("""select distinct on (iso_code) iso_code, cbn_central
                                 from gold.v_ccy_daily
                                where cbn_central is not null
                                order by iso_code, rate_date desc""")
                cbn = {r[0]: Decimal(r[1]) for r in cur.fetchall()}

        session = requests.Session()
        session.headers.update({"User-Agent": USER_AGENT,
                                "Accept": "text/html,application/xhtml+xml",
                                "Accept-Language": "en-NG,en;q=0.9"})

        now = datetime.now(timezone.utc)
        results: list[SourceResult] = []
        for name in (args.source or list(COLLECTORS)):
            if name == "MONIERATE":
                due, why = monierate_due(conn)
                if not due:
                    log.info("Skipping MONIERATE: %s", why)
                    continue
            log.info("Collecting %s ...", name)
            results.append(COLLECTORS[name](session, currencies))

        kept: list[Quote] = []
        issues: list[tuple[str, date | None, str]] = []
        for res in results:
            issues.extend(res.issues)
            for q in res.quotes:
                if q.observed_at is None:
                    q.observed_at = now.replace(minute=0, second=0, microsecond=0)
                ok, msgs = validate_quote(q, cbn.get(q.ccy), now)
                for sev, m in msgs:
                    issues.append((sev, q.rate_date, m))
                if ok:
                    kept.append(q)
        issues.extend(cross_check(kept))

        for q in sorted(kept, key=lambda x: (x.ccy, x.source)):
            level = q.mid if q.mid is not None else q.sell
            gap = f"{level / cbn[q.ccy] - 1:+.1%} vs CBN" if q.ccy in cbn else ""
            log.info("  %-12s %s  buy %9s  sell %9s  mid %9s  %s  (%s)", q.source, q.ccy, fmt(q.buy), fmt(q.sell),
                     fmt(q.mid), gap, q.observed_at.astimezone(WAT).strftime("%d %b %H:%M WAT"))
        for sev, _, m in issues:
            {"error": log.error, "warning": log.warning}.get(sev, log.info)(m)

        any_source_ok = any(r.pages_ok for r in results) and bool(kept)
        if args.dry_run or conn is None:
            log.info("Dry run: %d quote(s) passed checks, nothing written", len(kept))
            return 0 if any_source_ok else 1

        with conn.cursor() as cur:
            cur.execute("insert into ops.pipeline_run (pipeline, mode) values (%s, %s) returning run_id",
                        (PIPELINE_NAME, "scrape"))
            run_id = cur.fetchone()[0]

            changed = 0
            for q in kept:
                for rate_type, rate in (("buy", q.buy), ("sell", q.sell), ("mid", q.mid)):
                    if rate is None:
                        continue
                    cur.execute(
                        """insert into silver.fx_rate_observation
                               (rate_date, observed_at, source_code, base_ccy, quote_ccy, rate_type, rate,
                                location, entered_by, notes)
                           values (%s, %s, %s, %s, 'NGN', %s, %s, 'Lagos', 'parallel_rates_ingest', %s)
                           on conflict (source_code, base_ccy, quote_ccy, rate_date, observed_at, rate_type, location)
                           do update set rate = excluded.rate, notes = excluded.notes, loaded_at = now()
                           where silver.fx_rate_observation.rate is distinct from excluded.rate""",
                        (q.rate_date, q.observed_at, q.source, q.ccy, rate_type,
                         rate.quantize(Decimal("0.0001")), f"{q.note}; {q.url}"[:500]))
                    changed += cur.rowcount

            # keep a small, auditable copy of what was parsed (not the whole HTML page)
            payload = [{"source": q.source, "ccy": q.ccy, "buy": fmt(q.buy), "sell": fmt(q.sell), "mid": fmt(q.mid),
                        "observed_at": q.observed_at.isoformat(), "url": q.url, "note": q.note} for q in kept]
            if payload:
                body = json.dumps(payload, sort_keys=True)
                cur.execute(
                    """insert into bronze.raw_payload (source_code, endpoint_url, http_status, record_count,
                                                       payload_sha256, payload)
                       values ('ABOKI_FOREX', 'parallel_rates_ingest', 200, %s, %s, %s::jsonb)
                       on conflict (endpoint_url, payload_sha256) do nothing""",
                    (len(payload), hashlib.sha256(body.encode()).hexdigest(), body))

            for sev, d, msg in issues:
                cur.execute(
                    """insert into ops.data_quality_issue (run_id, check_name, severity, rate_date, detail)
                       values (%s, 'parallel_rate', %s, %s, %s)""", (run_id, sev, d, msg[:4000]))

            failed_sources = [r.source for r in results if r.pages_ok == 0]
            if not any_source_ok:
                status = "failed"
            elif failed_sources or any(s in ("warning", "error") for s, *_ in issues):
                status = "warning"
            else:
                status = "success"
            msg = (f"{len(kept)} quote(s) from {len(results) - len(failed_sources)} of {len(results)} source(s), "
                   f"{changed} new or changed value(s), {sum(1 for s, *_ in issues if s != 'info')} issue(s)")
            if failed_sources:
                msg += f"; no data from {', '.join(failed_sources)}"
            cur.execute("""update ops.pipeline_run set finished_at = now(), status = %s, rows_inserted = %s, message = %s
                            where run_id = %s""", (status, changed, msg, run_id))
        conn.commit()
        log.info("Run %s finished: %s - %s", run_id, status.upper(), msg)
        return 1 if status == "failed" else 0
    finally:
        if conn is not None:
            conn.close()


if __name__ == "__main__":
    sys.exit(main())
