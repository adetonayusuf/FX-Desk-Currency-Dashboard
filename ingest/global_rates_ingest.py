#!/usr/bin/env python3
"""
Global reference rates (ECB, via the free Frankfurter API) for currencies the
CBN does not publish. Used to derive CBN-equivalent cross rates, e.g.

    CAD rate (NGN per CAD) = CBN USD rate / ECB USD-CAD rate

Loads USD -> CAD, plus EUR -> eleven major currencies. The EUR rates feed the
app's "I pay in" choice: any two of them cross through the euro, e.g.

    GBP per USD = (GBP per EUR) / (USD per EUR)

Incremental: starts 7 days before the latest date already loaded (or at the
first NFEM date on the first run), up to today. Quotes that share a base and a
start date are fetched in one request.

    python ingest/global_rates_ingest.py
    python ingest/global_rates_ingest.py --start 2024-12-01     # reload a range
    python ingest/global_rates_ingest.py --pairs USD:CAD USD:CHF

Exit codes: 0 success, 1 failed, 2 configuration error.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import psycopg
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import explain_network_error, setup_logging, use_windows_certificates  # noqa: E402

use_windows_certificates()

PIPELINE_NAME = "global_rates"
SOURCE_CODE = "ECB_REF"
API_BASE = os.getenv("FRANKFURTER_API_BASE", "https://api.frankfurter.dev/v1").rstrip("/")
WORLD_QUOTES = ("USD", "GBP", "CAD", "AUD", "CHF", "CNY", "INR", "ZAR", "BRL", "SGD", "JPY")   # per 1 EUR
DEFAULT_PAIRS = ["USD:CAD", *(f"EUR:{q}" for q in WORLD_QUOTES)]

log = logging.getLogger(PIPELINE_NAME)


def http_session() -> requests.Session:
    retry = Retry(total=4, backoff_factor=2, status_forcelist=(429, 500, 502, 503, 504),
                  allowed_methods=("GET",), raise_on_status=False)
    s = requests.Session()
    s.mount("https://", HTTPAdapter(max_retries=retry))
    s.headers.update({"User-Agent": "ngn-fx-pipeline/1.0", "Accept": "application/json"})
    return s


def connect() -> psycopg.Connection:
    url = os.getenv("DATABASE_URL")
    if not url:
        log.error("DATABASE_URL is not set (see .env.example)")
        sys.exit(2)
    return psycopg.connect(url, autocommit=False)


def start_date_for(conn: psycopg.Connection, base: str, quote: str) -> date:
    with conn.cursor() as cur:
        cur.execute(
            """select max(rate_date) from silver.global_fx_rate
                where base_ccy = %s and quote_ccy = %s and source_code = %s""",
            (base, quote, SOURCE_CODE),
        )
        latest = cur.fetchone()[0]
        if latest:
            return latest - timedelta(days=7)
        cur.execute("select min(rate_date) from silver.cbn_nfem_daily")
        first = cur.fetchone()[0]
    return first or date(2024, 1, 1)


def fetch(session: requests.Session, base: str, quotes: list[str], start: date, end: date) -> dict[str, dict[date, Decimal]]:
    """Daily rates for several quote currencies, as {quote: {date: rate}}."""
    url = f"{API_BASE}/{start.isoformat()}..{end.isoformat()}"
    log.info("Fetching %s %s->%s", url, base, ",".join(quotes))
    resp = session.get(url, params={"from": base, "to": ",".join(quotes)}, timeout=(15, 60))
    if resp.status_code != 200:
        raise RuntimeError(f"{url} returned HTTP {resp.status_code}: {resp.text[:200]}")
    data = resp.json()
    rates = data.get("rates") or {}
    out: dict[str, dict[date, Decimal]] = {q: {} for q in quotes}
    for d, values in rates.items():
        for q in quotes:
            v = values.get(q)
            if v is not None and Decimal(str(v)) > 0:
                out[q][date.fromisoformat(d)] = Decimal(str(v))
    return out


def main() -> int:
    p = argparse.ArgumentParser(description="Load ECB reference rates for cross-rate currencies")
    p.add_argument("--pairs", nargs="+", default=DEFAULT_PAIRS, help="BASE:QUOTE pairs, e.g. USD:CAD")
    p.add_argument("--start", type=date.fromisoformat, help="first date to load (YYYY-MM-DD)")
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args()
    setup_logging(args.verbose)

    session = http_session()
    end = datetime.now(timezone.utc).date()
    total, errors = 0, []

    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute("insert into ops.pipeline_run (pipeline, mode) values (%s, %s) returning run_id",
                        (PIPELINE_NAME, "daily"))
            run_id = cur.fetchone()[0]
        conn.commit()

        groups: dict[tuple[str, date], list[str]] = {}
        for pair in args.pairs:
            try:
                base, quote = (x.strip().upper() for x in pair.split(":"))
            except ValueError:
                errors.append(f"{pair}: expected BASE:QUOTE")
                continue
            groups.setdefault((base, args.start or start_date_for(conn, base, quote)), []).append(quote)

        for (base, start), quotes in groups.items():
            try:
                found = fetch(session, base, quotes, start, end)
                with conn.cursor() as cur:
                    cur.executemany(
                        """insert into silver.global_fx_rate (rate_date, base_ccy, quote_ccy, rate, source_code)
                           values (%s, %s, %s, %s, %s)
                           on conflict (rate_date, base_ccy, quote_ccy, source_code)
                           do update set rate = excluded.rate, loaded_at = now()
                           where silver.global_fx_rate.rate is distinct from excluded.rate""",
                        [(d, base, q, r, SOURCE_CODE) for q in quotes for d, r in sorted(found[q].items())],
                    )
                conn.commit()
                for q in quotes:
                    total += len(found[q])
                    if not found[q]:
                        errors.append(f"{base}:{q}: no rates returned")
                log.info("%s->%s: %d daily rates loaded from %s", base, ",".join(quotes), sum(map(len, found.values())), start)
            except Exception as exc:
                conn.rollback()
                errors.append(f"{base}:{','.join(quotes)}: {explain_network_error(exc)}")
                log.error("%s:%s failed: %s", base, ",".join(quotes), exc)

        status = "failed" if errors else "success"
        with conn.cursor() as cur:
            for e in errors:
                cur.execute(
                    """insert into ops.data_quality_issue (run_id, check_name, severity, detail)
                       values (%s, 'fetch_failed', 'error', %s)""", (run_id, e[:4000]))
            cur.execute(
                """update ops.pipeline_run set finished_at = now(), status = %s, rows_inserted = %s, message = %s
                    where run_id = %s""",
                (status, total, f"{total} rate(s) loaded; {len(errors)} error(s)", run_id))
        conn.commit()

    log.info("Run %s finished: %s", run_id, status.upper())
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
