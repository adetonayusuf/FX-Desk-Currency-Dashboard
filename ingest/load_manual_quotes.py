#!/usr/bin/env python3
"""
Load manually entered FX quotes (parallel market, Verto, bank quotes, your own
BDC) from a CSV into silver.fx_rate_observation.

Default file: data/manual/parallel_quotes.csv. Open it in Excel, add one row per
quote, save as CSV. Columns:

    date        2026-12-20 or 20/12/2026
    time        09:30 (optional; 24-hour, Lagos time; default 09:00)
    source      ABOKI_FOREX, NGNRATES, NAIRAMETRICS, MANUAL_BDC, VERTO,
                BANK_QUOTE (codes from ref.source)
    currency    USD, GBP, EUR, CNY, XOF (CFA), CAD
    buy         naira the dealer PAYS you for 1 unit (you sell FX); optional
    sell        naira you PAY the dealer for 1 unit (you buy FX); optional
    location    e.g. Lagos (optional)
    entered_by  your name or initials (optional)
    notes       optional

Re-running is safe: the same date/time/source/currency/location row updates in
place. Rows with problems are skipped and reported; the rest still load.

    python ingest/load_manual_quotes.py
    python ingest/load_manual_quotes.py --file path/to/quotes.csv --dry-run

Exit codes: 0 loaded (warnings allowed), 1 errors, 2 configuration error.
"""

from __future__ import annotations

import argparse
import csv
import logging
import os
import sys
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from pathlib import Path

import psycopg

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import WAT, setup_logging  # noqa: E402

PIPELINE_NAME = "manual_quotes"
DEFAULT_FILE = Path(__file__).resolve().parent.parent / "data" / "manual" / "parallel_quotes.csv"
COLUMNS = ["date", "time", "source", "currency", "buy", "sell", "location", "entered_by", "notes"]
CURRENCY_ALIASES = {"CFA": "XOF", "RMB": "CNY", "YUAN": "CNY", "POUNDS": "GBP", "GBP£": "GBP", "EURO": "EUR",
                    "DOLLAR": "USD", "US$": "USD"}
MAX_DEVIATION = Decimal("0.50")   # warn when a quote is more than 50% away from the CBN rate

log = logging.getLogger(PIPELINE_NAME)


def parse_date(text: str) -> date | None:
    text = (text or "").strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d/%m/%y", "%d %b %Y", "%d-%b-%Y", "%d-%b-%y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def parse_time(text: str) -> time | None:
    text = (text or "").strip()
    if not text:
        return time(9, 0)
    for fmt in ("%H:%M", "%H:%M:%S", "%I:%M %p", "%I:%M%p", "%H.%M"):
        try:
            return datetime.strptime(text.upper(), fmt).time()
        except ValueError:
            continue
    return None


def parse_rate(text: str) -> Decimal | None:
    text = (text or "").strip().replace(",", "").replace("₦", "").replace("N", "")
    if not text:
        return None
    try:
        v = Decimal(text)
    except InvalidOperation:
        raise ValueError(f"'{text}' is not a number")
    if v <= 0:
        raise ValueError(f"rate {v} must be positive")
    return v


def main() -> int:
    p = argparse.ArgumentParser(description="Load manual FX quotes from CSV")
    p.add_argument("--file", type=Path, default=DEFAULT_FILE)
    p.add_argument("--dry-run", action="store_true", help="validate only, no database writes")
    args = p.parse_args()
    setup_logging()

    if not args.file.exists():
        log.info("No quotes file at %s - nothing to load", args.file)
        return 0

    url = os.getenv("DATABASE_URL")
    if not url:
        log.error("DATABASE_URL is not set (see .env.example)")
        return 2

    with psycopg.connect(url, autocommit=False) as conn:
        with conn.cursor() as cur:
            cur.execute("select source_code from ref.source where is_active")
            sources = {r[0] for r in cur.fetchall()}
            cur.execute("""select iso_code from ref.currency_label where iso_code is not null
                           union select iso_code from ref.summary_currency""")
            currencies = {r[0] for r in cur.fetchall()}

        rows, issues = [], []
        with args.file.open(encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            header = [h.strip().lower() for h in (reader.fieldnames or [])]
            missing = [c for c in ("date", "source", "currency") if c not in header]
            if missing:
                log.error("Quotes file is missing column(s): %s. Expected: %s", missing, ", ".join(COLUMNS))
                return 1
            for line_no, raw in enumerate(reader, start=2):
                rec = {(k or "").strip().lower(): (v or "").strip() for k, v in raw.items()}
                if not any(rec.values()):
                    continue
                where = f"line {line_no}"
                try:
                    d = parse_date(rec.get("date", ""))
                    if d is None:
                        raise ValueError(f"date '{rec.get('date')}' not understood (use 2026-12-20 or 20/12/2026)")
                    t = parse_time(rec.get("time", ""))
                    if t is None:
                        raise ValueError(f"time '{rec.get('time')}' not understood (use 09:30)")
                    src = rec.get("source", "").upper().replace(" ", "_")
                    if src not in sources:
                        raise ValueError(f"source '{rec.get('source')}' unknown; use one of {sorted(sources)}")
                    ccy = rec.get("currency", "").upper()
                    ccy = CURRENCY_ALIASES.get(ccy, ccy)
                    if ccy not in currencies:
                        raise ValueError(f"currency '{rec.get('currency')}' unknown")
                    buy = parse_rate(rec.get("buy", ""))
                    sell = parse_rate(rec.get("sell", ""))
                    if buy is None and sell is None:
                        raise ValueError("needs a buy rate, a sell rate, or both")
                    if d > datetime.now(WAT).date():
                        raise ValueError(f"date {d} is in the future")
                    if buy is not None and sell is not None and buy > sell:
                        issues.append(("warning", d, f"{where}: {src} {ccy} buy {buy} is above sell {sell} - check the columns"))
                    observed = datetime.combine(d, t, tzinfo=WAT)
                    loc = rec.get("location", "")
                    for rate_type, rate in (("buy", buy), ("sell", sell)):
                        if rate is not None:
                            rows.append((d, observed, src, ccy, rate_type, rate, loc,
                                         rec.get("entered_by") or None, rec.get("notes") or None))
                except ValueError as exc:
                    issues.append(("error", None, f"{where}: {exc} - row skipped"))

        # sanity check against the CBN central rate for the same currency
        with conn.cursor() as cur:
            for d, _, src, ccy, rate_type, rate, *_ in rows:
                cur.execute(
                    """select cbn_central from gold.v_ccy_daily where rate_date = %s and iso_code = %s""",
                    (d, ccy))
                r = cur.fetchone()
                if r and r[0]:
                    dev = abs(rate / r[0] - 1)
                    if dev > MAX_DEVIATION:
                        issues.append(("warning", d, f"{src} {ccy} {rate_type} {rate} is {dev:.0%} away from CBN {r[0]} - check the number"))

        for sev, _, msg in issues:
            (log.error if sev == "error" else log.warning)(msg)
        log.info("%d valid quote value(s) read from %s", len(rows), args.file)

        if args.dry_run:
            return 1 if any(s == "error" for s, *_ in issues) else 0

        with conn.cursor() as cur:
            cur.execute("insert into ops.pipeline_run (pipeline, mode) values (%s, %s) returning run_id",
                        (PIPELINE_NAME, "manual"))
            run_id = cur.fetchone()[0]
            changed = 0
            for row in rows:
                cur.execute(
                    """insert into silver.fx_rate_observation
                           (rate_date, observed_at, source_code, base_ccy, quote_ccy, rate_type, rate, location, entered_by, notes)
                       values (%s, %s, %s, %s, 'NGN', %s, %s, %s, %s, %s)
                       on conflict (source_code, base_ccy, quote_ccy, rate_date, observed_at, rate_type, location)
                       do update set rate = excluded.rate, entered_by = excluded.entered_by,
                                     notes = excluded.notes, loaded_at = now()
                       where (silver.fx_rate_observation.rate, silver.fx_rate_observation.notes)
                             is distinct from (excluded.rate, excluded.notes)""",
                    (row[0], row[1], row[2], row[3], row[4], row[5], row[6], row[7], row[8]))
                changed += cur.rowcount
            for sev, d, msg in issues:
                cur.execute(
                    """insert into ops.data_quality_issue (run_id, check_name, severity, rate_date, detail)
                       values (%s, 'manual_quote', %s, %s, %s)""", (run_id, sev, d, msg[:4000]))
            status = "failed" if any(s == "error" for s, *_ in issues) else ("warning" if issues else "success")
            cur.execute(
                """update ops.pipeline_run set finished_at = now(), status = %s, rows_inserted = %s, message = %s
                    where run_id = %s""",
                (status, changed, f"{len(rows)} quote value(s) read, {changed} new or changed, {len(issues)} issue(s)", run_id))
        conn.commit()
        log.info("Run %s finished: %s - %d new or changed", run_id, status.upper(), changed)
        return 1 if status == "failed" else 0


if __name__ == "__main__":
    sys.exit(main())
