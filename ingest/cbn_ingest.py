#!/usr/bin/env python3
"""
CBN FX ingest - NFEM (official USD/NGN) and exchange rates by currency.

Pulls the open JSON that powers the CBN "Exchange Rates" page, stores the raw
payload (bronze), upserts clean rows (silver), runs data-quality checks and
logs every run to ops.pipeline_run / ops.data_quality_issue.

Modes
  daily     small endpoints (about the last 4 weeks), for the scheduled runs
  backfill  full-history endpoints (several MB), run once or to repair history

Examples
  python ingest/cbn_ingest.py --init-db                 # create/upgrade schema
  python ingest/cbn_ingest.py --mode backfill           # load all history
  python ingest/cbn_ingest.py                           # daily run
  python ingest/cbn_ingest.py --dry-run                 # fetch + parse only, no DB
  python ingest/cbn_ingest.py --nfem-file nfem.json --xr-file xr.json
                                                        # load saved payloads instead
                                                        # of calling the CBN

Exit codes
  0 success (warnings allowed)   1 failed (fetch error or data-quality error)
  2 configuration error

Environment
  DATABASE_URL       postgresql://user:password@host:5432/dbname  (required)
  CBN_API_BASE       default https://www.cbn.gov.ng/api
  ALERT_WEBHOOK_URL  optional Slack-compatible webhook for warnings/errors
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import sys
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import psycopg
import requests
from psycopg.types.json import Jsonb
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:  # python-dotenv is optional
    pass

try:
    from zoneinfo import ZoneInfo

    WAT = ZoneInfo("Africa/Lagos")
except Exception:  # tzdata missing (some Windows installs)
    WAT = timezone(timedelta(hours=1))

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import explain_network_error, setup_logging, use_windows_certificates  # noqa: E402

use_windows_certificates()

PIPELINE_NAME = "cbn_ingest"
CBN_API_BASE = os.getenv("CBN_API_BASE", "https://www.cbn.gov.ng/api").rstrip("/")

ENDPOINTS = {
    "daily": {"nfem": "GetAllNFEM_RatesGRAPH", "xr": "GetAllExchangeRatesGRAPH"},
    "backfill": {"nfem": "GetAllNFEM_Rates", "xr": "GetAllExchangeRates"},
}

# Field names as published by the CBN (matched case-insensitively)
NFEM_FIELDS = {
    "rate_date": "ratedate",
    "weighted_avg_rate": "weightedavgrate",
    "closing_rate": "closingrate",
    "highest_rate": "highestrate",
    "lowest_rate": "lowestrate",
    "simple_avg_rate": "simpleavgrate",
    "nfem_total_turnover_usd": "nfem_total_turnover",
    "interbank_turnover_usd": "interbank_total_turnover",
    "no_of_deals": "noofdeals",
    "no_of_deals_interbank": "noofdeals_interbank",
    "cbn_record_id": "id",
}
NFEM_REQUIRED = ("ratedate", "weightedavgrate")

XR_FIELDS = {
    "rate_date": "ratedate",
    "cbn_label": "currency",
    "buying_rate": "buyingrate",
    "central_rate": "centralrate",
    "selling_rate": "sellingrate",
    "cbn_record_id": "id",
}
XR_REQUIRED = ("ratedate", "currency", "centralrate")

DATE_FORMATS = ("%Y-%m-%d", "%B-%d-%Y", "%b-%d-%Y", "%m/%d/%Y", "%d-%b-%Y", "%Y/%m/%d")

log = logging.getLogger(PIPELINE_NAME)


# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------
@dataclass
class Issue:
    check_name: str
    severity: str  # info | warning | error
    detail: str
    rate_date: date | None = None


@dataclass
class Payload:
    dataset: str  # nfem | xr
    source_code: str
    endpoint_url: str
    http_status: int | None
    records: list[dict[str, Any]]
    raw_text: str

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.raw_text.encode("utf-8")).hexdigest()


@dataclass
class RunResult:
    issues: list[Issue] = field(default_factory=list)
    inserted: int = 0
    updated: int = 0

    def add(self, check_name: str, severity: str, detail: str, rate_date: date | None = None) -> None:
        self.issues.append(Issue(check_name, severity, detail, rate_date))
        level = {"info": logging.INFO, "warning": logging.WARNING, "error": logging.ERROR}[severity]
        log.log(level, "[%s] %s%s", check_name, f"{rate_date} " if rate_date else "", detail)

    @property
    def has_errors(self) -> bool:
        return any(i.severity == "error" for i in self.issues)

    @property
    def has_warnings(self) -> bool:
        return any(i.severity == "warning" for i in self.issues)


# ---------------------------------------------------------------------------
# Parsing helpers
# ---------------------------------------------------------------------------
def parse_date(value: Any) -> date | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if len(text) >= 10 and text[4] == "-" and text[7] == "-":  # ISO, possibly with time part
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            pass
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def to_decimal(value: Any) -> Decimal | None:
    if value is None:
        return None
    text = str(value).strip().replace(",", "")
    if text == "" or text.lower() in {"null", "none", "nan", "-"}:
        return None
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


def to_int(value: Any) -> int | None:
    dec = to_decimal(value)
    return int(dec) if dec is not None else None


def normalise_label(value: Any) -> str:
    return " ".join(str(value or "").upper().split())


def lower_keys(record: dict[str, Any]) -> dict[str, Any]:
    return {str(k).lower(): v for k, v in record.items()}


# ---------------------------------------------------------------------------
# Fetching
# ---------------------------------------------------------------------------
def http_session() -> requests.Session:
    retry = Retry(
        total=4,
        backoff_factor=2,  # 2s, 4s, 8s, 16s
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=("GET",),
        raise_on_status=False,
    )
    session = requests.Session()
    session.mount("https://", HTTPAdapter(max_retries=retry))
    session.mount("http://", HTTPAdapter(max_retries=retry))
    session.headers.update(
        {
            "User-Agent": "ngn-fx-pipeline/1.0 (+data pipeline for internal FX reporting)",
            "Accept": "application/json, text/plain, */*",
        }
    )
    return session


def fetch_payload(session: requests.Session, dataset: str, endpoint: str, timeout: int) -> Payload:
    url = f"{CBN_API_BASE}/{endpoint}"
    log.info("Fetching %s", url)
    resp = session.get(url, timeout=(15, timeout))
    if resp.status_code != 200:
        raise RuntimeError(f"{url} returned HTTP {resp.status_code}")
    try:
        data = resp.json()
    except ValueError as exc:
        raise RuntimeError(f"{url} did not return JSON (first 200 chars: {resp.text[:200]!r})") from exc
    if not isinstance(data, list):
        raise RuntimeError(f"{url} returned {type(data).__name__}, expected a JSON list")
    source = "CBN_NFEM" if dataset == "nfem" else "CBN_XR"
    return Payload(dataset, source, url, resp.status_code, data, resp.text)


def load_payload_file(dataset: str, path: Path) -> Payload:
    text = path.read_text(encoding="utf-8-sig")
    data = json.loads(text)
    if not isinstance(data, list):
        raise RuntimeError(f"{path} does not contain a JSON list")
    source = "CBN_NFEM" if dataset == "nfem" else "CBN_XR"
    return Payload(dataset, source, f"file://{path.resolve().as_posix()}", None, data, text)


# ---------------------------------------------------------------------------
# Transform: raw records -> clean rows
# ---------------------------------------------------------------------------
def check_required(payload: Payload, required: tuple[str, ...], result: RunResult) -> bool:
    if not payload.records:
        result.add("empty_payload", "error", f"{payload.endpoint_url} returned 0 records")
        return False
    keys = set(lower_keys(payload.records[0]).keys())
    missing = [k for k in required if k not in keys]
    if missing:
        result.add(
            "schema_change",
            "error",
            f"{payload.endpoint_url}: missing fields {missing}; fields present: {sorted(keys)}",
        )
        return False
    return True


def transform_nfem(payload: Payload, result: RunResult) -> list[dict[str, Any]]:
    if not check_required(payload, NFEM_REQUIRED, result):
        return []
    rows: dict[date, dict[str, Any]] = {}
    bad_dates = 0
    for raw in payload.records:
        rec = lower_keys(raw)
        rate_date = parse_date(rec.get("ratedate"))
        if rate_date is None:
            bad_dates += 1
            continue
        row = {
            "rate_date": rate_date,
            "weighted_avg_rate": to_decimal(rec.get(NFEM_FIELDS["weighted_avg_rate"])),
            "closing_rate": to_decimal(rec.get(NFEM_FIELDS["closing_rate"])),
            "highest_rate": to_decimal(rec.get(NFEM_FIELDS["highest_rate"])),
            "lowest_rate": to_decimal(rec.get(NFEM_FIELDS["lowest_rate"])),
            "simple_avg_rate": to_decimal(rec.get(NFEM_FIELDS["simple_avg_rate"])),
            "nfem_total_turnover_usd": to_decimal(rec.get(NFEM_FIELDS["nfem_total_turnover_usd"])),
            "interbank_turnover_usd": to_decimal(rec.get(NFEM_FIELDS["interbank_turnover_usd"])),
            "no_of_deals": to_int(rec.get(NFEM_FIELDS["no_of_deals"])),
            "no_of_deals_interbank": to_int(rec.get(NFEM_FIELDS["no_of_deals_interbank"])),
            "cbn_record_id": to_int(rec.get(NFEM_FIELDS["cbn_record_id"])),
        }
        existing = rows.get(rate_date)
        if existing is not None:
            if existing["weighted_avg_rate"] != row["weighted_avg_rate"]:
                result.add(
                    "duplicate_date",
                    "warning",
                    f"NFEM has two different rows ({existing['weighted_avg_rate']} vs "
                    f"{row['weighted_avg_rate']}); keeping the higher CBN id",
                    rate_date,
                )
            if (row["cbn_record_id"] or 0) < (existing["cbn_record_id"] or 0):
                continue
        rows[rate_date] = row
    if bad_dates:
        result.add("unparsed_date", "warning", f"NFEM: {bad_dates} record(s) with unreadable dates skipped")
    log.info("NFEM: %d records -> %d clean rows", len(payload.records), len(rows))
    return sorted(rows.values(), key=lambda r: r["rate_date"])


def transform_xr(payload: Payload, result: RunResult) -> list[dict[str, Any]]:
    if not check_required(payload, XR_REQUIRED, result):
        return []
    rows: dict[tuple[date, str], dict[str, Any]] = {}
    bad_dates = 0
    for raw in payload.records:
        rec = lower_keys(raw)
        rate_date = parse_date(rec.get("ratedate"))
        label = normalise_label(rec.get("currency"))
        if rate_date is None or not label:
            bad_dates += 1
            continue
        row = {
            "rate_date": rate_date,
            "cbn_label": label,
            "buying_rate": to_decimal(rec.get(XR_FIELDS["buying_rate"])),
            "central_rate": to_decimal(rec.get(XR_FIELDS["central_rate"])),
            "selling_rate": to_decimal(rec.get(XR_FIELDS["selling_rate"])),
            "cbn_record_id": to_int(rec.get(XR_FIELDS["cbn_record_id"])),
        }
        key = (rate_date, label)
        existing = rows.get(key)
        if existing is not None:
            if existing["central_rate"] != row["central_rate"]:
                result.add(
                    "duplicate_date",
                    "warning",
                    f"{label} has two different rows ({existing['central_rate']} vs "
                    f"{row['central_rate']}); keeping the higher CBN id",
                    rate_date,
                )
            if (row["cbn_record_id"] or 0) < (existing["cbn_record_id"] or 0):
                continue
        rows[key] = row
    if bad_dates:
        result.add("unparsed_date", "warning", f"Exchange rates: {bad_dates} record(s) with unreadable date/currency skipped")
    log.info("Exchange rates: %d records -> %d clean rows", len(payload.records), len(rows))
    return sorted(rows.values(), key=lambda r: (r["rate_date"], r["cbn_label"]))


# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------
def connect() -> psycopg.Connection:
    url = os.getenv("DATABASE_URL")
    if not url:
        log.error("DATABASE_URL is not set (see .env.example)")
        sys.exit(2)
    return psycopg.connect(url, autocommit=False)


def init_db(conn: psycopg.Connection, schema_path: Path) -> None:
    sql = schema_path.read_text(encoding="utf-8")
    log.info("Applying schema from %s", schema_path)
    with conn.cursor() as cur:
        cur.execute(sql)
    conn.commit()
    log.info("Schema applied")


def start_run(conn: psycopg.Connection, mode: str) -> int:
    with conn.cursor() as cur:
        cur.execute(
            "insert into ops.pipeline_run (pipeline, mode) values (%s, %s) returning run_id",
            (PIPELINE_NAME, mode),
        )
        run_id = cur.fetchone()[0]
    conn.commit()
    return run_id


def finish_run(conn: psycopg.Connection, run_id: int, result: RunResult, message: str) -> str:
    status = "failed" if result.has_errors else ("warning" if result.has_warnings else "success")
    with conn.cursor() as cur:
        for issue in result.issues:
            cur.execute(
                """insert into ops.data_quality_issue (run_id, check_name, severity, rate_date, detail)
                   values (%s, %s, %s, %s, %s)""",
                (run_id, issue.check_name, issue.severity, issue.rate_date, issue.detail[:4000]),
            )
        cur.execute(
            """update ops.pipeline_run
                  set finished_at = now(), status = %s, rows_inserted = %s, rows_updated = %s, message = %s
                where run_id = %s""",
            (status, result.inserted, result.updated, message[:4000], run_id),
        )
    conn.commit()
    return status


def save_bronze(conn: psycopg.Connection, payload: Payload) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """insert into bronze.raw_payload
                   (source_code, endpoint_url, http_status, record_count, payload_sha256, payload)
               values (%s, %s, %s, %s, %s, %s)
               on conflict (endpoint_url, payload_sha256) do nothing""",
            (
                payload.source_code,
                payload.endpoint_url,
                payload.http_status,
                len(payload.records),
                payload.sha256,
                Jsonb(payload.records),
            ),
        )


def upsert_nfem(conn: psycopg.Connection, rows: list[dict[str, Any]], result: RunResult) -> list[date]:
    if not rows:
        return []
    cols = list(NFEM_FIELDS.keys())
    value_cols = [c for c in cols if c != "rate_date"]
    with conn.cursor() as cur:
        cur.execute(
            "create temp table tmp_nfem (like silver.cbn_nfem_daily including defaults) on commit drop"
        )
        with cur.copy(f"copy tmp_nfem ({', '.join(cols)}) from stdin") as copy:
            for r in rows:
                copy.write_row([r[c] for c in cols])
        set_clause = ", ".join(f"{c} = excluded.{c}" for c in value_cols)
        old_tuple = ", ".join(f"t.{c}" for c in value_cols if c != "cbn_record_id")
        new_tuple = ", ".join(f"excluded.{c}" for c in value_cols if c != "cbn_record_id")
        cur.execute(
            f"""
            with up as (
                insert into silver.cbn_nfem_daily as t ({', '.join(cols)})
                select {', '.join(cols)} from tmp_nfem
                on conflict (rate_date) do update
                   set {set_clause}, updated_at = now()
                 where ({old_tuple}) is distinct from ({new_tuple})
                returning t.rate_date, (xmax = 0) as inserted
            )
            select rate_date, inserted from up
            """
        )
        changed = cur.fetchall()
    ins = sum(1 for _, i in changed if i)
    upd = len(changed) - ins
    result.inserted += ins
    result.updated += upd
    log.info("silver.cbn_nfem_daily: %d inserted, %d updated, %d unchanged", ins, upd, len(rows) - len(changed))
    if upd:
        dates = sorted(d for d, i in changed if not i)
        result.add(
            "revised_history",
            "info",
            f"CBN revised NFEM for {upd} existing date(s): {', '.join(str(d) for d in dates[:10])}"
            + (" ..." if upd > 10 else ""),
        )
    return [d for d, _ in changed]


def upsert_xr(conn: psycopg.Connection, rows: list[dict[str, Any]], result: RunResult) -> None:
    if not rows:
        return
    cols = list(XR_FIELDS.keys())
    value_cols = [c for c in cols if c not in ("rate_date", "cbn_label")]
    with conn.cursor() as cur:
        # register any label the CBN starts publishing that we have not mapped yet
        labels = sorted({r["cbn_label"] for r in rows})
        cur.executemany(
            "insert into ref.currency_label (cbn_label) values (%s) on conflict (cbn_label) do nothing",
            [(lbl,) for lbl in labels],
        )
        cur.execute(
            "select cbn_label from ref.currency_label where iso_code is null and not is_ignored and cbn_label = any(%s)",
            (labels,),
        )
        for (lbl,) in cur.fetchall():
            result.add(
                "unmapped_currency",
                "warning",
                f"CBN label '{lbl}' has no ISO code; set it in ref.currency_label",
            )

        cur.execute(
            "create temp table tmp_xr (like silver.cbn_exchange_rate including defaults) on commit drop"
        )
        with cur.copy(f"copy tmp_xr ({', '.join(cols)}) from stdin") as copy:
            for r in rows:
                copy.write_row([r[c] for c in cols])
        set_clause = ", ".join(f"{c} = excluded.{c}" for c in value_cols)
        old_tuple = ", ".join(f"t.{c}" for c in value_cols if c != "cbn_record_id")
        new_tuple = ", ".join(f"excluded.{c}" for c in value_cols if c != "cbn_record_id")
        cur.execute(
            f"""
            with up as (
                insert into silver.cbn_exchange_rate as t ({', '.join(cols)})
                select {', '.join(cols)} from tmp_xr
                on conflict (rate_date, cbn_label) do update
                   set {set_clause}, updated_at = now()
                 where ({old_tuple}) is distinct from ({new_tuple})
                returning (xmax = 0) as inserted
            )
            select count(*) filter (where inserted), count(*) filter (where not inserted) from up
            """
        )
        ins, upd = cur.fetchone()
    result.inserted += ins
    result.updated += upd
    log.info("silver.cbn_exchange_rate: %d inserted, %d updated, %d unchanged", ins, upd, len(rows) - ins - upd)


# ---------------------------------------------------------------------------
# Data-quality checks (run against the database after loading)
# ---------------------------------------------------------------------------
def load_settings(conn: psycopg.Connection) -> dict[str, Decimal]:
    with conn.cursor() as cur:
        cur.execute("select setting_key, setting_value from ref.app_setting")
        return {k: v for k, v in cur.fetchall()}


def business_days_between(conn: psycopg.Connection, start: date, end: date) -> int:
    """Number of business days strictly after `start` up to and including `end`."""
    if end <= start:
        return 0
    with conn.cursor() as cur:
        cur.execute("select holiday_date from ref.ng_public_holiday where holiday_date > %s and holiday_date <= %s", (start, end))
        holidays = {r[0] for r in cur.fetchall()}
    count, d = 0, start + timedelta(days=1)
    while d <= end:
        if d.weekday() < 5 and d not in holidays:
            count += 1
        d += timedelta(days=1)
    return count


def infer_holidays(conn: psycopg.Connection, nfem_rows: list[dict[str, Any]], result: RunResult) -> None:
    """Record weekdays the CBN skipped as holidays.

    If the CBN's own list has rates before AND after a weekday but none for the
    day itself, the market was closed (Eid, observed holidays, declared public
    holidays). Recording it stops false "business days behind" warnings and
    keeps the business-day calendar right without yearly manual updates.
    Only looks at the last 45 days, and only at gaps at least 3 days old in
    case the CBN publishes late.
    """
    dates = {r["rate_date"] for r in nfem_rows}
    if len(dates) < 5:
        return
    today = datetime.now(WAT).date()
    start = max(min(dates), today - timedelta(days=45))
    end = min(max(dates), today - timedelta(days=3))
    gaps = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    gaps = [d for d in gaps if d.weekday() < 5 and d not in dates]
    if not gaps:
        return
    with conn.cursor() as cur:
        added = []
        for d in gaps:
            cur.execute(
                """insert into ref.ng_public_holiday (holiday_date, holiday_name)
                   values (%s, 'Market closed (no CBN rate published)')
                   on conflict (holiday_date) do nothing returning holiday_date""", (d,))
            if cur.fetchone():
                added.append(d)
        if added:
            cur.execute("select gold.refresh_dim_date(%s, %s)", (min(added), max(added)))
            result.add("holiday_added", "info",
                       "Market closed, recorded as holiday: " + ", ".join(str(d) for d in added))


def run_checks(conn: psycopg.Connection, result: RunResult, check_days: int) -> None:
    s = load_settings(conn)
    today_wat = datetime.now(WAT).date()
    window_start = today_wat - timedelta(days=check_days)

    with conn.cursor() as cur:
        # 1. Freshness: latest NFEM date vs the last business day before today
        cur.execute("select max(rate_date) from silver.cbn_nfem_daily")
        latest = cur.fetchone()[0]
        if latest is None:
            result.add("freshness", "error", "silver.cbn_nfem_daily is empty")
            return
        yesterday = today_wat - timedelta(days=1)
        lag_days = business_days_between(conn, latest, yesterday)
        if lag_days >= int(s.get("stale_error_business_days", 3)):
            result.add("freshness", "error", f"Latest NFEM date is {latest}: {lag_days} business day(s) behind", latest)
        elif lag_days >= int(s.get("stale_warn_business_days", 1)):
            result.add("freshness", "warning", f"Latest NFEM date is {latest}: {lag_days} business day(s) behind", latest)
        else:
            result.add("freshness", "info", f"Latest NFEM date is {latest}", latest)

        # 2. Missing / non-positive NFEM rate
        cur.execute(
            """select rate_date from silver.cbn_nfem_daily
                where rate_date >= %s and (weighted_avg_rate is null or weighted_avg_rate <= 0)""",
            (window_start,),
        )
        for (d,) in cur.fetchall():
            result.add("nfem_missing_rate", "error", "NFEM weighted average rate is missing or not positive", d)

        # 3. Large day-on-day move
        cur.execute(
            """select rate_date, prev_rate, nfem_rate, dod_change_pct
                 from gold.v_nfem_daily
                where rate_date >= %s and abs(dod_change_pct) > %s""",
            (window_start, s.get("dod_move_alert_pct", Decimal("0.05"))),
        )
        for d, prev, cur_rate, pct in cur.fetchall():
            result.add(
                "large_move",
                "warning",
                f"NFEM moved {pct:.2%} ({prev} -> {cur_rate}). Confirm before using.",
                d,
            )

        # 4. Rates outside the day's high-low range
        cur.execute(
            """select rate_date, weighted_avg_rate, closing_rate, lowest_rate, highest_rate
                 from silver.cbn_nfem_daily
                where rate_date >= %s and lowest_rate is not null and highest_rate is not null
                  and (weighted_avg_rate not between lowest_rate - 0.01 and highest_rate + 0.01
                       or closing_rate not between lowest_rate - 0.01 and highest_rate + 0.01
                       or lowest_rate > highest_rate)""",
            (window_start,),
        )
        for d, wa, close, low, high in cur.fetchall():
            result.add(
                "outside_range",
                "warning",
                f"NFEM {wa} / close {close} outside low-high {low}-{high}",
                d,
            )

        # 5. Buying rate above selling rate
        cur.execute(
            """select rate_date, cbn_label, buying_rate, selling_rate
                 from silver.cbn_exchange_rate
                where rate_date >= %s and buying_rate > selling_rate""",
            (window_start,),
        )
        for d, lbl, buy, sell in cur.fetchall():
            result.add("buy_above_sell", "error", f"{lbl}: buying {buy} > selling {sell}", d)

        # 6. CBN USD central rate vs NFEM weighted average
        cur.execute(
            """select x.rate_date, x.central_rate, n.weighted_avg_rate,
                      abs(x.central_rate / n.weighted_avg_rate - 1) as gap
                 from silver.cbn_exchange_rate x
                 join ref.currency_label c on c.cbn_label = x.cbn_label and c.iso_code = 'USD'
                 join silver.cbn_nfem_daily n on n.rate_date = x.rate_date
                where x.rate_date >= %s and n.weighted_avg_rate > 0
                  and abs(x.central_rate / n.weighted_avg_rate - 1) > %s""",
            (window_start, s.get("xr_vs_nfem_divergence_pct", Decimal("0.02"))),
        )
        for d, central, wa, gap in cur.fetchall():
            result.add("usd_divergence", "warning", f"CBN USD central {central} vs NFEM {wa} ({gap:.2%} apart)", d)

        # CBN rows that look like another currency's rate (kept, but not used)
        cur.execute(
            """select rate_date, cbn_label, central_rate from silver.cbn_exchange_rate
                where rate_date >= %s and is_suspect order by rate_date""", (window_start,))
        for d, lbl, rate in cur.fetchall():
            result.add("suspect_rate", "warning",
                       f"{lbl} published at {rate}, out of line with the days around it - not used", d)

        cur.execute("select rate_date, weighted_avg_rate from silver.cbn_nfem_daily where rate_date >= %s and is_suspect order by 1", (window_start,))
        for d, rate in cur.fetchall():
            result.add("suspect_rate", "warning", f"NFEM published at {rate}, over 15% from the days around it and not confirmed by the "
                       "CBN exchange rate table - not used", d)

        # 7. Flat rate (same NFEM for N consecutive published days = possible republished/stale data)
        n_flat = int(s.get("flat_rate_business_days", 5))
        cur.execute(
            """select rate_date, weighted_avg_rate from silver.cbn_nfem_daily
                where weighted_avg_rate is not null
                order by rate_date desc limit %s""",
            (n_flat,),
        )
        last_n = cur.fetchall()
        if len(last_n) == n_flat and len({r[1] for r in last_n}) == 1:
            result.add(
                "flat_rate",
                "warning",
                f"NFEM unchanged at {last_n[0][1]} for the last {n_flat} published days",
                last_n[0][0],
            )


# ---------------------------------------------------------------------------
# Alerts
# ---------------------------------------------------------------------------
def send_alert(result: RunResult, status: str, run_id: int | None) -> None:
    url = os.getenv("ALERT_WEBHOOK_URL")
    if not url or status == "success":
        return
    important = [i for i in result.issues if i.severity in ("warning", "error")]
    lines = [f"*NGN FX pipeline: {status.upper()}* (run {run_id})"]
    for i in important[:15]:
        lines.append(f"- [{i.severity}] {i.check_name} {i.rate_date or ''}: {i.detail}")
    if len(important) > 15:
        lines.append(f"... and {len(important) - 15} more")
    try:
        requests.post(url, json={"text": "\n".join(lines)}, timeout=15)
    except requests.RequestException as exc:
        log.warning("Alert webhook failed: %s", exc)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Ingest CBN NFEM and exchange rates into PostgreSQL")
    p.add_argument("--mode", choices=("daily", "backfill"), default="daily")
    p.add_argument("--init-db", action="store_true", help="apply sql/schema.sql and exit")
    p.add_argument(
        "--schema",
        type=Path,
        default=Path(__file__).resolve().parent.parent / "sql" / "schema.sql",
        help="path to schema.sql",
    )
    p.add_argument("--dry-run", action="store_true", help="fetch and parse only; no database writes")
    p.add_argument("--nfem-file", type=Path, help="load NFEM JSON from a file instead of the CBN")
    p.add_argument("--xr-file", type=Path, help="load exchange-rate JSON from a file instead of the CBN")
    p.add_argument("--skip-xr", action="store_true", help="skip exchange rates by currency")
    p.add_argument("--check-days", type=int, default=30, help="how many days back the data checks look")
    p.add_argument("--fail-on-warning", action="store_true", help="exit 1 on warnings as well as errors")
    p.add_argument("--timeout", type=int, default=180, help="read timeout in seconds per request")
    p.add_argument("-v", "--verbose", action="store_true")
    return p.parse_args()


def main() -> int:
    args = parse_args()
    setup_logging(args.verbose)

    if args.init_db:
        with connect() as conn:
            init_db(conn, args.schema)
        return 0

    result = RunResult()
    endpoints = ENDPOINTS[args.mode]
    session = http_session()
    payloads: dict[str, Payload] = {}

    # ---- Extract -----------------------------------------------------------
    datasets = ["nfem"] + ([] if args.skip_xr else ["xr"])
    for ds in datasets:
        file_arg = args.nfem_file if ds == "nfem" else args.xr_file
        try:
            if file_arg:
                payloads[ds] = load_payload_file(ds, file_arg)
            else:
                payloads[ds] = fetch_payload(session, ds, endpoints[ds], args.timeout)
        except Exception as exc:  # network, HTTP, JSON
            result.add("fetch_failed", "error", f"CBN {ds}: {explain_network_error(exc)}")

    # ---- Transform ---------------------------------------------------------
    nfem_rows = transform_nfem(payloads["nfem"], result) if "nfem" in payloads else []
    xr_rows = transform_xr(payloads["xr"], result) if "xr" in payloads else []

    if args.dry_run:
        if nfem_rows:
            first, last = nfem_rows[0], nfem_rows[-1]
            log.info(
                "DRY RUN NFEM: %s to %s, latest rate %s",
                first["rate_date"], last["rate_date"], last["weighted_avg_rate"],
            )
        if xr_rows:
            latest = max(r["rate_date"] for r in xr_rows)
            labels = sorted({r["cbn_label"] for r in xr_rows if r["rate_date"] == latest})
            log.info("DRY RUN exchange rates: latest %s, currencies: %s", latest, ", ".join(labels))
        return 1 if result.has_errors else 0

    # ---- Load + check ------------------------------------------------------
    with connect() as conn:
        run_id = start_run(conn, args.mode)
        try:
            for p in payloads.values():
                save_bronze(conn, p)
            upsert_nfem(conn, nfem_rows, result)
            upsert_xr(conn, xr_rows, result)
            infer_holidays(conn, nfem_rows, result)
            with conn.cursor() as cur:
                cur.execute("select silver.flag_suspect_usd()")
                cur.execute("select silver.flag_suspect_rates()")
            conn.commit()
            run_checks(conn, result, args.check_days)
        except Exception as exc:
            conn.rollback()
            result.add("load_failed", "error", f"{type(exc).__name__}: {exc}")
            log.exception("Load failed")

        msg = (
            f"{args.mode}: {result.inserted} inserted, {result.updated} updated, "
            f"{sum(i.severity == 'warning' for i in result.issues)} warning(s), "
            f"{sum(i.severity == 'error' for i in result.issues)} error(s)"
        )
        status = finish_run(conn, run_id, result, msg)

    log.info("Run %s finished: %s - %s", run_id, status.upper(), msg)
    send_alert(result, status, run_id)

    if result.has_errors or (args.fail_on_warning and result.has_warnings):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
