#!/usr/bin/env python3
"""
Build reports/NGN FX Dashboard.html from the database.

One self-contained file: opens in any browser, works offline, needs no Power BI
and can be emailed or printed. Rebuilt at the end of every pipeline run.

    python pipeline/build_dashboard.py
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "ingest"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from alerts import PIPELINES  # noqa: E402
from common import ROOT, WAT, connect, setup_logging  # noqa: E402

TEMPLATE = Path(__file__).resolve().parent / "dashboard_template.html"
OUTPUT = ROOT / "reports" / "NGN FX Dashboard.html"
log = logging.getLogger("dashboard")


def rows(cur, sql, params=()):
    cur.execute(sql, params)
    names = [d.name for d in cur.description]
    return [dict(zip(names, r)) for r in cur.fetchall()]


def plain(o):
    if isinstance(o, Decimal):
        return float(o)
    if isinstance(o, datetime):
        return o.strftime("%Y-%m-%d %H:%M")
    if isinstance(o, date):
        return o.isoformat()
    raise TypeError(type(o))


def reference_rates(series: list[tuple[date, float]]) -> dict:
    """Naira change (positive = stronger) since the previous day, week, month and year end."""
    d0, r0 = series[-1]
    starts = {"day": d0, "week": d0 - timedelta(days=d0.weekday()), "month": d0.replace(day=1), "year": d0.replace(month=1, day=1)}
    out = {}
    for name, start in starts.items():
        prior = [r for d, r in series if d < start]
        out[name] = prior[-1] / r0 - 1 if prior else None
    return out


def word(pct: float, flat: float = 0.00005) -> str:
    if abs(pct) < flat:
        return "unchanged"
    return f"{abs(pct):.2%} {'stronger' if pct > 0 else 'weaker'}"


def headline(usd: dict, today: date) -> str:
    d = usd["date"]
    s = f"The naira was {word(usd['chg']['day'])} against the dollar on {d:%A %d %B}" if usd["chg"]["day"] is not None else f"Latest rate: {d:%A %d %B}"
    if usd["chg"]["month"] is not None:
        s += f" and is {word(usd['chg']['month'])} for the month"
    s += "."
    if usd["street_sell"]:
        gap = usd["street_sell"] - usd["selling"]
        s += (f" A street dollar costs ₦{gap:,.0f} more than the official rate, a premium of {usd['premium']:.1%}." if gap > 0
              else f" A street dollar costs ₦{-gap:,.0f} less than the official rate.")
    return s


def need_line(payables: list[dict]) -> str:
    left: dict[str, float] = {}
    for p in payables:
        if p["amount_open"] > 0:
            left[p["currency"]] = left.get(p["currency"], 0) + float(p["amount_open"])
    if not left:
        return ""
    parts = [f"{c} {v:,.0f}" for c, v in left.items()]
    return " You still need to buy " + (parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]) + "."


def world(cur) -> dict | None:
    """ECB reference rates per 1 EUR, for showing the app in a home currency other than the naira."""
    found = rows(cur, """select rate_date, quote_ccy, rate from silver.global_fx_rate
                          where base_ccy = 'EUR' and source_code = 'ECB_REF' order by rate_date""")
    by_day: dict = {}
    for r in found:
        by_day.setdefault(r["rate_date"], {})[r["quote_ccy"]] = float(r["rate"])
    codes = sorted({r["quote_ccy"] for r in found})
    days = [d for d, v in by_day.items() if len(v) == len(codes)]      # only days on which every currency was published
    if len(days) < 80:                                                  # too short for the 60-day range
        return None
    return {"source": "European Central Bank reference rates", "dates": days,
            "per_eur": {c: [by_day[d][c] for d in days] for c in codes}}


def collect(cur, now: datetime) -> dict:
    today = now.date()
    daily = rows(cur, """select iso_code, display_name, rate_date, cbn_rate_date, cbn_buying, cbn_central, cbn_selling,
                                par_sell_min, par_sell_min_source, par_buy_max, verto_sell, is_derived
                           from gold.v_ccy_daily where cbn_selling is not null or par_sell_min is not null
                          order by sort_order, rate_date""")
    ccys: dict[str, dict] = {}
    for r in daily:
        c = ccys.setdefault(r["iso_code"], {"code": r["iso_code"], "name": r["display_name"].split(" - ", 1)[-1],
                                            "derived": r["is_derived"], "pub": [], "series": []})
        published = r["cbn_rate_date"] == r["rate_date"]
        if published:
            c["pub"].append((r["rate_date"], float(r["cbn_selling"])))
            c["last"] = r
        if published or r["par_sell_min"] is not None:
            c["series"].append([r["rate_date"], r["cbn_selling"] if published else None, r["par_sell_min"], r["par_buy_max"]])
        if r["par_sell_min"] is not None and (today - r["rate_date"]).days <= 7:
            c["street"] = r
        if r["verto_sell"] is not None and (today - r["rate_date"]).days <= 7:
            c["verto"] = r
    out = []
    for c in ccys.values():
        if not c["pub"]:
            continue
        last, st, ve = c["last"], c.get("street"), c.get("verto")
        sell = float(last["cbn_selling"])
        street = float(st["par_sell_min"]) if st else None
        out.append({
            "code": c["code"], "name": c["name"], "derived": c["derived"], "date": last["rate_date"],
            "buying": last["cbn_buying"], "central": last["cbn_central"], "selling": sell,
            "street_sell": street, "street_buy": float(st["par_buy_max"]) if st and st["par_buy_max"] else None,
            "street_source": st["par_sell_min_source"] if st else None, "street_date": st["rate_date"] if st else None,
            "verto_sell": ve["verto_sell"] if ve else None,
            "premium": street / sell - 1 if street else None,
            "chg": reference_rates(c["pub"]), "series": c["series"],
        })
    if not out:
        raise RuntimeError("No CBN rates in the database yet - run the CBN step first")

    ranges = rows(cur, """select iso_code, horizon_days, range_low, range_high, is_backtested from gold.v_fx_range
                           order by iso_code, horizon_days""")
    rng: dict[str, dict] = {}
    for r in ranges:
        rng.setdefault(r["iso_code"], {})[r["horizon_days"]] = [r["range_low"], r["range_high"], r["is_backtested"]]

    usd = next(c for c in out if c["code"] == "USD")
    lag = rows(cur, """select count(*) as n from gold.dim_date where is_business_day and date_key > %s and date_key < %s""",
               (usd["date"], today))[0]["n"]
    street_at = rows(cur, """select max(observed_at) as t from silver.fx_rate_observation o join ref.source s using (source_code)
                              where s.market_segment = 'parallel' and rate_type in ('buy', 'sell')""")[0]["t"]
    runs = rows(cur, """select distinct on (pipeline) pipeline, status, finished_at at time zone 'Africa/Lagos' as finished, message
                          from ops.pipeline_run where finished_at is not null and pipeline = any(%s)
                         order by pipeline, run_id desc""", (list(PIPELINES),))
    order = list(PIPELINES)
    runs.sort(key=lambda r: order.index(r["pipeline"]))
    for r in runs:
        r["label"] = PIPELINES[r["pipeline"]]
    payables = rows(cur, "select * from gold.v_fx_payable order by (amount_open = 0), due_date, row_key")
    return {
        "built": now.strftime("%Y-%m-%d %H:%M"), "today": today, "headline": headline(usd, today) + need_line(payables),
        "holidays": [r["d"] for r in rows(cur, "select holiday_date as d from ref.ng_public_holiday where holiday_date between %s and %s order by 1",
                                          (today - timedelta(days=10), today + timedelta(days=120)))],
        "days_behind": lag, "street_at": street_at.astimezone(WAT) if street_at else None,
        "ccys": out,
        "world": world(cur),
        "ranges": rng,
        "alerts": rows(cur, """select severity, title, detail from ops.alert where alert_date = %s
                                order by case severity when 'critical' then 0 when 'warning' then 1 else 2 end, alert_id""", (today,)),
        "targets": rows(cur, """select row_key, currency, market, direction, target_rate, hit_at is not null as reached
                                  from ops.rate_target where is_active = 'yes' order by row_key"""),
        "payables": payables,
        "bids": rows(cur, """select coalesce(row_key, bid_id::text) as ref, bid_date, bank_name, currency, amount_requested, amount_allocated,
                                    fill_rate, executed_rate, bid_rate, nfem_rate_at_bid, margin_vs_nfem_ngn, all_in_rate, status,
                                    days_to_settle, days_pending, pending_alert, linked_payable
                               from gold.v_fx_bid order by bid_date desc, bid_id desc limit 25"""),
        "weekly": rows(cur, """select week_start, week_end, open_rate, close_rate, naira_wow_pct, high_rate, low_rate, avg_rate, turnover_usd
                                 from gold.v_nfem_weekly order by week_start desc limit 13"""),
        "monthly": rows(cur, """select month_start, close_rate, avg_rate, high_rate, low_rate, naira_mom_pct, turnover_usd
                                  from gold.v_nfem_monthly order by month_start desc limit 13"""),
        "margins": {r["currency"]: r["m"] for r in rows(cur, """
            select currency, round(sum(margin_vs_nfem_ngn * amount_allocated) / nullif(sum(amount_allocated), 0), 2) as m
              from (select *, row_number() over (partition by currency order by bid_date desc, bid_id desc) as rn from gold.v_fx_bid
                     where executed_rate is not null and margin_vs_nfem_ngn is not null and amount_allocated > 0
                       and status not in ('rejected', 'cancelled') and bid_date >= current_date - 180) z
             where rn <= 10 group by currency""")},
        "skipped": [r["detail"] for r in rows(cur, """
            select detail from ops.data_quality_issue where run_id = (select max(run_id) from ops.pipeline_run
             where pipeline = 'inputs' and finished_at is not null) and detail like 'Payables row %%' order by issue_id""", ())],
        "runs": runs,
        "issues": rows(cur, """select run_started_wat as at, severity, check_name, detail from gold.v_dq_recent
                                where run_started_wat >= now() - interval '7 days' order by issue_id desc limit 12"""),
    }


def main() -> int:
    now = datetime.now(WAT)
    with connect() as conn, conn.cursor() as cur:
        data = collect(cur, now)
    payload = json.dumps(data, default=plain, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    page = TEMPLATE.read_text(encoding="utf-8").replace("__DATA__", payload)
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    tmp = OUTPUT.with_suffix(".tmp")
    tmp.write_text(page, encoding="utf-8")
    tmp.replace(OUTPUT)
    log.info("Dashboard written: %s (%d KB)", OUTPUT.relative_to(ROOT), len(page) // 1024)
    return 0


if __name__ == "__main__":
    setup_logging()
    sys.exit(main())
