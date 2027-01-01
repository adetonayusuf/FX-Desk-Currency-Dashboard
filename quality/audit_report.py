#!/usr/bin/env python3
"""
NGN FX - data audit and reconciliation report.

Independent checks of the whole pipeline. Writes a dated Markdown report to
audit/ and prints a summary. Nothing is changed in the database.

  A  Source reconciliation   database vs the live CBN feed (last ~4 weeks)
  B  Independent recompute   headline figures recomputed in plain Python from
                             the raw (silver) tables and compared with the views
  C  Completeness            missing business days, missing currency rows
  D  Consistency             buy <= central <= sell, low <= rate <= high,
                             USD cross-check, extreme moves
  E  Summary view            CBN values, CAD cross rate, lowest parallel quote
  F  Weekly views            open / close / high / low / average per week
  G  Pipeline health         last run per pipeline, failures, log files
  H  Range and payables      expected range recomputed and back-tested, payables re-added

    venv\\Scripts\\python.exe quality\\audit_report.py
    venv\\Scripts\\python.exe quality\\audit_report.py --offline     (skip section A)

Exit code 1 when any check FAILS, else 0.
"""

from __future__ import annotations

import argparse
import math
import os
import statistics
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import psycopg

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "ingest"))
import cbn_ingest as ci  # noqa: E402  (reuses the exact fetch and parse code)

try:
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")
except ImportError:
    pass

TOL_RATE = Decimal("0.0001")   # 4 decimal places, as published
TOL_PCT = 1e-6


@dataclass
class Check:
    section: str
    name: str
    status: str          # PASS | WARN | FAIL | INFO
    detail: str
    rows: list[list] = field(default_factory=list)
    headers: list[str] = field(default_factory=list)


class Audit:
    def __init__(self) -> None:
        self.checks: list[Check] = []

    def add(self, section, name, status, detail, rows=None, headers=None):
        self.checks.append(Check(section, name, status, detail, rows or [], headers or []))
        print(f"[{status:4}] {section} {name}: {detail}")

    @property
    def failed(self) -> bool:
        return any(c.status == "FAIL" for c in self.checks)


def q(conn, sql, params=None):
    with conn.cursor() as cur:
        cur.execute(sql, params or ())
        return cur.fetchall()


def d4(v) -> Decimal | None:
    return None if v is None else Decimal(str(v)).quantize(TOL_RATE)


def close_enough(a, b, tol=TOL_PCT) -> bool:
    if a is None and b is None:
        return True
    if a is None or b is None:
        return False
    return abs(float(a) - float(b)) <= tol


# ------------------------------------------------------------------ A. source reconciliation
def section_a(conn, audit: Audit) -> None:
    res = ci.RunResult()
    session = ci.http_session()
    try:
        nfem = ci.transform_nfem(ci.fetch_payload(session, "nfem", ci.ENDPOINTS["daily"]["nfem"], 120), res)
        xr = ci.transform_xr(ci.fetch_payload(session, "xr", ci.ENDPOINTS["daily"]["xr"], 120), res)
    except Exception as exc:
        audit.add("A", "CBN feed reachable", "FAIL", f"could not read the CBN feed: {exc}")
        return
    audit.add("A", "CBN feed reachable", "PASS", f"{len(nfem)} NFEM days and {len(xr)} currency rows read live")

    db = {r[0]: r[1:] for r in q(conn, """select rate_date, weighted_avg_rate, closing_rate, highest_rate, lowest_rate,
                                                  nfem_total_turnover_usd, no_of_deals from silver.cbn_nfem_daily""")}
    missing, diffs = [], []
    fields = ["weighted_avg_rate", "closing_rate", "highest_rate", "lowest_rate", "nfem_total_turnover_usd", "no_of_deals"]
    for r in nfem:
        row = db.get(r["rate_date"])
        if row is None:
            missing.append([r["rate_date"]])
            continue
        for f, dbv in zip(fields, row):
            src = r[f]
            if (src is None) != (dbv is None) or (src is not None and d4(src) != d4(dbv)):
                diffs.append([r["rate_date"], f, src, dbv])
    if missing or diffs:
        audit.add("A", "NFEM matches CBN", "FAIL",
                  f"{len(missing)} day(s) missing, {len(diffs)} value(s) different",
                  missing + diffs, ["date", "field", "CBN", "database"])
    else:
        audit.add("A", "NFEM matches CBN", "PASS",
                  f"all {len(nfem)} live days match the database exactly (rate, close, high, low, turnover, deals)")

    dbx = {(r[0], r[1]): r[2:] for r in q(conn, """select rate_date, cbn_label, buying_rate, central_rate, selling_rate
                                                    from silver.cbn_exchange_rate""")}
    xmiss, xdiff = [], []
    for r in xr:
        row = dbx.get((r["rate_date"], r["cbn_label"]))
        if row is None:
            xmiss.append([r["rate_date"], r["cbn_label"]])
            continue
        for f, dbv in zip(["buying_rate", "central_rate", "selling_rate"], row):
            if d4(r[f]) != d4(dbv):
                xdiff.append([r["rate_date"], r["cbn_label"], f, r[f], dbv])
    if xmiss or xdiff:
        audit.add("A", "Currency rates match CBN", "FAIL", f"{len(xmiss)} row(s) missing, {len(xdiff)} different",
                  (xmiss + xdiff)[:50], ["date", "currency", "field", "CBN", "database"])
    else:
        audit.add("A", "Currency rates match CBN", "PASS", f"all {len(xr)} live currency rows match exactly")

    latest_src = max(nfem, key=lambda r: r["rate_date"])
    v = q(conn, "select rate_date, nfem_rate from gold.v_nfem_daily order by rate_date desc limit 1")[0]
    ok = v[0] == latest_src["rate_date"] and d4(v[1]) == d4(latest_src["weighted_avg_rate"])
    audit.add("A", "Dashboard latest rate = CBN latest", "PASS" if ok else "FAIL",
              f"CBN {latest_src['rate_date']} {latest_src['weighted_avg_rate']} vs view {v[0]} {v[1]}")


# ------------------------------------------------------------------ B. independent recompute
def prior_end(rows, before: date):
    vals = [(d, r) for d, r in rows if d < before]
    return vals[-1][1] if vals else None


def section_b(conn, audit: Audit) -> dict:
    rows = [(d, float(r)) for d, r in q(conn, """select rate_date, weighted_avg_rate from silver.v_nfem
                                                where weighted_avg_rate > 0 order by rate_date""")]
    turn = {d: (float(t) if t else None) for d, t in q(conn, "select rate_date, nullif(nfem_total_turnover_usd,0) from silver.v_nfem")}
    rng = {d: (float(h) - float(lo)) if h is not None and lo is not None else None
           for d, h, lo in q(conn, "select rate_date, highest_rate, lowest_rate from silver.v_nfem")}
    if len(rows) < 31:
        audit.add("B", "Enough history", "FAIL", f"only {len(rows)} days")
        return {}
    d_last, r_last = rows[-1]
    r_prev = rows[-2][1]
    week_start = d_last - timedelta(days=d_last.weekday())
    wk, mo, yr = prior_end(rows, week_start), prior_end(rows, d_last.replace(day=1)), prior_end(rows, date(d_last.year, 1, 1))
    logs = [math.log(rows[i][1] / rows[i - 1][1]) for i in range(1, len(rows))]
    vol = statistics.stdev(logs[-30:]) * math.sqrt(252)
    ma30 = sum(r for _, r in rows[-30:]) / 30
    t_days = [d for d, _ in rows if turn.get(d)]
    t_date = t_days[-1] if t_days else None
    idx = [d for d, _ in rows].index(t_date) if t_date else None
    window = [turn.get(d) for d, _ in rows[max(0, idx - 29): idx + 1]] if idx is not None else []
    window = [t for t in window if t]
    t_avg = sum(window) / len(window) if window else None

    exp = {
        "NFEM rate": r_last, "Rate date": d_last, "Naira, day": r_prev / r_last - 1,
        "Naira, week to date": (wk / r_last - 1) if wk else None,
        "Naira, month to date": (mo / r_last - 1) if mo else None,
        "Naira, year to date": (yr / r_last - 1) if yr else None,
        "30-day average": ma30, "Rate vs 30-day average": r_last / ma30 - 1,
        "30-day volatility (annualised)": vol, "Intraday range": rng.get(d_last),
        "Turnover, latest full day": turn.get(t_date) if t_date else None, "Turnover date": t_date,
        "Turnover vs 30-day average": (turn[t_date] / t_avg - 1) if t_date and t_avg else None,
    }
    audit.add("B", "Expected dashboard values", "INFO",
              "recomputed in Python from the raw table; compare with Market Today",
              [[k, f"{v:.2%}" if isinstance(v, float) and abs(v) < 1 and k not in ("NFEM rate", "30-day average", "Intraday range")
                else (f"{v:,.2f}" if isinstance(v, float) else v)] for k, v in exp.items()], ["figure", "value"])

    vw = q(conn, """select ma_30td, dod_change_pct, avg_turnover_30td_usd from gold.v_nfem_daily
                    where rate_date = %s""", (d_last,))[0]
    problems = []
    if not close_enough(vw[0], ma30, 1e-3):
        problems.append(["ma_30td", vw[0], ma30])
    if not close_enough(vw[1], r_last / r_prev - 1):
        problems.append(["dod_change_pct", vw[1], r_last / r_prev - 1])
    tv = q(conn, "select avg_turnover_30td_usd from gold.v_nfem_daily where rate_date = %s", (t_date,))[0][0] if t_date else None
    if t_avg and not close_enough(tv, t_avg, 0.01):
        problems.append(["avg_turnover_30td_usd", tv, t_avg])
    audit.add("B", "Views agree with recompute", "FAIL" if problems else "PASS",
              f"{len(problems)} difference(s)" if problems else "30-day average, daily change and turnover average match",
              problems, ["column", "view", "recomputed"])
    return exp


# ------------------------------------------------------------------ C. completeness
def section_c(conn, audit: Audit) -> None:
    first, last = q(conn, "select min(rate_date), max(rate_date) from silver.cbn_nfem_daily")[0]
    have = {r[0] for r in q(conn, "select rate_date from silver.cbn_nfem_daily")}
    hol = {r[0] for r in q(conn, "select holiday_date from ref.ng_public_holiday")}
    missing, d = [], first
    while d <= last:
        if d.weekday() < 5 and d not in hol and d not in have:
            missing.append([d, d.strftime("%A")])
        d += timedelta(days=1)
    audit.add("C", "No missing business days (NFEM)", "WARN" if missing else "PASS",
              f"{len(missing)} weekday(s) with no CBN rate between {first} and {last}"
              + (" - usually public holidays not yet in ref.ng_public_holiday (e.g. Eid dates)" if missing else ""),
              missing[:40], ["date", "day"])
    gaps = q(conn, """select n.rate_date from silver.cbn_nfem_daily n
                      where n.rate_date >= %s and not exists (
                        select 1 from silver.cbn_exchange_rate x join ref.currency_label c using (cbn_label)
                        where c.iso_code = 'USD' and x.rate_date = n.rate_date)""", (first,))
    audit.add("C", "Every NFEM day has CBN currency rates", "WARN" if gaps else "PASS",
              f"{len(gaps)} NFEM day(s) without a USD row in the currency table", [[g[0]] for g in gaps[:30]], ["date"])
    unm = q(conn, "select cbn_label from ref.currency_label where iso_code is null and not is_ignored")
    audit.add("C", "All CBN currencies mapped", "WARN" if unm else "PASS",
              f"unmapped: {', '.join(r[0] for r in unm)}" if unm else "every CBN currency label has an ISO code")


# ------------------------------------------------------------------ D. consistency
def section_d(conn, audit: Audit) -> None:
    bad = q(conn, """select rate_date, cbn_label, buying_rate, central_rate, selling_rate from silver.cbn_exchange_rate
                     where not (buying_rate <= central_rate and central_rate <= selling_rate)
                     order by rate_date desc""")
    audit.add("D", "Buying <= central <= selling", "WARN" if bad else "PASS",
              f"{len(bad)} historical row(s) break the order - errors in the CBN's own published data, kept as published"
              if bad else "holds for every row",
              [list(r) for r in bad[:20]], ["date", "currency", "buying", "central", "selling"])
    bad = q(conn, """select rate_date, weighted_avg_rate, lowest_rate, highest_rate from silver.cbn_nfem_daily
                     where lowest_rate is not null and highest_rate is not null
                       and not (weighted_avg_rate between lowest_rate - 0.01 and highest_rate + 0.01)
                     order by rate_date desc""")
    audit.add("D", "Low <= NFEM rate <= high", "WARN" if bad else "PASS",
              f"{len(bad)} day(s) outside the day's range - CBN published data, kept as published"
              if bad else "holds for every day",
              [list(r) for r in bad[:20]], ["date", "rate", "low", "high"])
    div = q(conn, """select x.rate_date, x.central_rate, n.weighted_avg_rate,
                            round(abs(x.central_rate / n.weighted_avg_rate - 1) * 100, 2)
                     from silver.cbn_exchange_rate x join ref.currency_label c using (cbn_label)
                     join silver.cbn_nfem_daily n on n.rate_date = x.rate_date
                     where c.iso_code = 'USD' and abs(x.central_rate / n.weighted_avg_rate - 1) > 0.02
                     order by x.rate_date desc""")
    audit.add("D", "CBN USD central vs NFEM within 2%", "WARN" if div else "PASS",
              f"{len(div)} day(s) more than 2% apart" if div else "agree within 2% on every day",
              [list(r) for r in div[:20]], ["date", "USD central", "NFEM", "gap %"])
    moves = q(conn, """select rate_date, prev_rate, nfem_rate, round(dod_change_pct * 100, 2) from gold.v_nfem_daily
                       where abs(dod_change_pct) > 0.03 order by abs(dod_change_pct) desc limit 10""")
    audit.add("D", "Largest daily moves (> 3%)", "INFO", f"{len(moves)} day(s); check against news if unexpected",
              [list(r) for r in moves], ["date", "previous", "rate", "change %"])
    odd = q(conn, """select rate_date, cbn_label, buying_rate, central_rate, selling_rate from silver.cbn_exchange_rate
                      where is_suspect order by rate_date desc""")
    audit.add("D", "CBN rates out of line (not used)", "INFO",
              f"{len(odd)} row(s) look like another currency's rate; kept as published, left out of every dashboard figure",
              [list(r) for r in odd], ["date", "currency", "buying", "central", "selling"])


# ------------------------------------------------------------------ E. summary view
def section_e(conn, audit: Audit) -> None:
    rows = q(conn, """select iso_code, is_derived, cbn_rate_date, cbn_buying, cbn_central, cbn_selling, cross_rate,
                             par_sell_min, par_sell_min_source
                      from gold.v_ccy_daily where rate_date = (select max(rate_date) from gold.v_ccy_daily)""")
    problems, table = [], []
    for iso, derived, cdate, buy, cen, sell, cross, pmin, psrc in rows:
        if cdate is None:
            problems.append([iso, "no CBN rate", "", ""])
            continue
        if derived:
            usd = q(conn, """select buying_rate, central_rate, selling_rate from silver.cbn_exchange_rate x
                             join ref.currency_label c using (cbn_label) where c.iso_code = 'USD' and x.rate_date = %s""", (cdate,))
            if not usd or cross is None:
                problems.append([iso, "cross rate inputs missing", "", ""])
            else:
                exp = [d4(Decimal(u) / Decimal(cross)) for u in usd[0]]
                for f, got, e in zip(("buying", "central", "selling"), (buy, cen, sell), exp):
                    if d4(got) != e:
                        problems.append([iso, f, got, e])
        else:
            src = q(conn, """select buying_rate, central_rate, selling_rate from silver.cbn_exchange_rate x
                             join ref.currency_label c using (cbn_label) where c.iso_code = %s and x.rate_date = %s""", (iso, cdate))
            if not src:
                problems.append([iso, "silver row missing", "", ""])
            else:
                for f, got, e in zip(("buying", "central", "selling"), (buy, cen, sell), src[0]):
                    if d4(got) != d4(e):
                        problems.append([iso, f, got, e])
        table.append([iso, cdate, d4(sell), "derived" if derived else "CBN", pmin, psrc])
    audit.add("E", "Summary CBN values match source", "FAIL" if problems else "PASS",
              f"{len(problems)} problem(s)" if problems else f"{len(rows)} currencies checked, including the CAD cross rate",
              problems, ["currency", "field", "view", "expected"])
    audit.add("E", "Summary as at latest date", "INFO", "what the Summary page shows with no date filter", table,
              ["currency", "CBN date", "CBN selling", "basis", "lowest parallel", "source"])

    # lowest parallel recomputed from raw quotes
    raw = q(conn, """select o.rate_date, o.base_ccy, o.source_code, o.rate, o.observed_at from silver.fx_rate_observation o
                     join ref.source s using (source_code)
                     where s.market_segment = 'parallel' and o.rate_type = 'sell' and o.quote_ccy = 'NGN'""")
    latest = {}
    for d, ccy, src, rate, ts in raw:
        k = (d, ccy, src)
        if k not in latest or ts > latest[k][1]:
            latest[k] = (rate, ts)
    lows = defaultdict(lambda: None)
    for (d, ccy, _), (rate, _) in latest.items():
        lows[(d, ccy)] = rate if lows[(d, ccy)] is None else min(lows[(d, ccy)], rate)
    view = {(d, c): v for d, c, v in q(conn, "select rate_date, iso_code, par_sell_min from gold.v_ccy_daily where par_sell_min is not null")}
    mism = [[d, c, view.get((d, c)), v] for (d, c), v in lows.items() if d4(view.get((d, c))) != d4(v)
            and (d, c) in {(r[0], r[1]) for r in q(conn, "select rate_date, iso_code from gold.v_ccy_daily")}]
    audit.add("E", "Lowest parallel = minimum of raw quotes", "FAIL" if mism else ("PASS" if lows else "INFO"),
              f"{len(mism)} mismatch(es)" if mism else (f"{len(lows)} currency-day(s) verified" if lows else "no parallel quotes loaded yet"),
              mism[:20], ["date", "currency", "view", "recomputed"])
    xd = q(conn, "select max(rate_date) from silver.global_fx_rate")[0][0]
    stale = xd is None or (date.today() - xd).days > 5
    audit.add("E", "USD/CAD reference rate fresh", "WARN" if stale else "PASS",
              f"latest ECB USD/CAD date: {xd}")


# ------------------------------------------------------------------ F. weekly
def section_f(conn, audit: Audit) -> None:
    rows = q(conn, """select rate_date, weighted_avg_rate, highest_rate, lowest_rate from silver.cbn_nfem_daily
                      where weighted_avg_rate > 0 order by rate_date""")
    weeks = defaultdict(list)
    for d, r, h, lo in rows:
        weeks[d - timedelta(days=d.weekday())].append((d, r, h, lo))
    view = {r[0]: r[1:] for r in q(conn, """select week_start, open_rate, close_rate, high_rate, low_rate, avg_rate, trading_days
                                            from gold.v_nfem_weekly""")}
    problems = []
    for ws in sorted(weeks)[-8:]:
        w = weeks[ws]
        exp = [w[0][1], w[-1][1], max(x[2] for x in w if x[2] is not None), min(x[3] for x in w if x[3] is not None),
               sum(x[1] for x in w) / len(w), len(w)]
        got = view.get(ws)
        if got is None:
            problems.append([ws, "week missing", "", ""])
            continue
        for name, g, e in zip(("open", "close", "high", "low", "average", "days"), got, exp):
            if (name == "days" and g != e) or (name != "days" and d4(g) != d4(e)):
                problems.append([ws, name, g, e])
    audit.add("F", "NFEM weekly figures (last 8 weeks)", "FAIL" if problems else "PASS",
              f"{len(problems)} difference(s)" if problems else "open, close, high, low, average and day count all match",
              problems, ["week", "field", "view", "recomputed"])
    cw = q(conn, """select w.week_start, w.cbn_close_sell, x.selling_rate
                    from gold.v_ccy_weekly w
                    join silver.cbn_exchange_rate x on x.rate_date = w.last_date
                    join ref.currency_label c on c.cbn_label = x.cbn_label and c.iso_code = 'USD'
                    where w.iso_code = 'USD' order by w.week_start desc limit 8""")
    bad = [list(r) for r in cw if d4(r[1]) != d4(r[2])]
    audit.add("F", "Currency weekly close = last published CBN rate (USD)", "FAIL" if bad else "PASS",
              f"{len(bad)} difference(s)" if bad else f"{len(cw)} weeks checked", bad, ["week", "view", "CBN"])


# ------------------------------------------------------------------ G. pipeline health
def section_g(conn, audit: Audit) -> None:
    runs = q(conn, """select distinct on (pipeline) pipeline, status, finished_at at time zone 'Africa/Lagos', message
                      from ops.pipeline_run order by pipeline, run_id desc""")
    audit.add("G", "Last run per pipeline", "INFO", f"{len(runs)} pipeline(s)", [list(r) for r in runs],
              ["pipeline", "status", "finished (WAT)", "message"])
    cbn = [r for r in runs if r[0] == "cbn_ingest"]
    if not cbn or cbn[0][1] == "failed":
        audit.add("G", "CBN load healthy", "FAIL", "last CBN load failed or never ran")
    else:
        audit.add("G", "CBN load healthy", "PASS", f"last CBN load: {cbn[0][1]} at {cbn[0][2]:%d %b %Y %H:%M}")
    fails = q(conn, """select pipeline, count(*) from ops.pipeline_run
                       where status = 'failed' and started_at > now() - interval '7 days' group by pipeline""")
    audit.add("G", "Failed runs in last 7 days", "WARN" if fails else "PASS",
              ", ".join(f"{p}: {n}" for p, n in fails) if fails else "none", [list(r) for r in fails], ["pipeline", "failures"])
    logs = sorted((ROOT / "logs").glob("run_*.log"))
    if logs:
        tail = logs[-1].read_text(encoding="utf-8", errors="replace").strip().splitlines()[-1:]
        audit.add("G", "Scheduled task log", "INFO", f"latest log {logs[-1].name}; last line: {tail[0] if tail else ''}")
    else:
        audit.add("G", "Scheduled task log", "WARN", "no log files yet - has the scheduled task run?")


# ------------------------------------------------------------------ H. range and payables
def percentile(values: list[float], share: float) -> float:
    b = sorted(values)
    k = share * (len(b) - 1)
    f = int(k)
    return b[f] + (k - f) * (b[min(f + 1, len(b) - 1)] - b[f])


def section_h(conn, audit: Audit) -> None:
    """Recompute the expected range in Python, back-test it, and re-add the payables."""
    view = {(c, h): (float(lo), float(hi)) for c, h, lo, hi in
            q(conn, "select iso_code, horizon_days, range_low, range_high from gold.v_fx_range")}
    bad, table = [], []
    for ccy in ("USD", "GBP", "EUR", "CNY", "XOF"):
        r = [float(x[0]) for x in q(conn, """select x.selling_rate from silver.cbn_exchange_rate x
                                              join ref.currency_label c using (cbn_label)
                                              where c.iso_code = %s and x.selling_rate > 0 and not x.is_suspect
                                                and x.rate_date >= (select min(rate_date) from silver.cbn_nfem_daily)
                                              order by x.rate_date""", (ccy,))]
        n = len(r)
        for h in (1, 5, 20):
            if (ccy, h) not in view or n < 60 + h:
                continue
            mv = [r[i] / r[i - h] - 1 for i in range(max(h, n - 250), n)]
            size = percentile([abs(m) for m in mv], .90)
            exp = (r[-1] * (1 - size), r[-1] * (1 + size))
            tol = r[-1] * 1e-6 + 0.0001
            if any(abs(a - b) > tol for a, b in zip(view[(ccy, h)], exp)):
                bad.append([ccy, h, str(view[(ccy, h)]), f"({exp[0]:.4f}, {exp[1]:.4f})"])
            above = below = tests = 0
            for t in range(min(250, n // 2), n - h):
                past = [abs(r[i] / r[i - h] - 1) for i in range(max(h, t - 249), t + 1)]
                move = r[t + h] / r[t] - 1
                tests += 1
                size = percentile(past, .90)
                above += move > size
                below += move < -size
            if tests:
                table.append([ccy, h, tests, f"{above / tests:.1%}", f"{below / tests:.1%}"])
    audit.add("H", "Expected range matches recompute", "FAIL" if bad else "PASS",
              f"{len(bad)} mismatch(es)" if bad else "low and high agree for every currency at 1, 5 and 20 days",
              bad, ["currency", "days", "view", "recomputed"])
    worst = max((float(t[3].rstrip("%")) for t in table), default=0)
    audit.add("H", "Expected range back-test", "WARN" if worst > 10 else "PASS",
              f"rate ended above the band at most {worst:.1f}% of the time (target 5%, warning above 10%)", table,
              ["currency", "days ahead", "tests", "above the band", "below the band"])
    # payables: repeat the arithmetic here from the raw rows, without using the view's own figures
    pay = q(conn, """select row_key, supplier_name, invoice_number, currency, amount, amount_covered, budget_rate
                       from ops.fx_payable where status = 'open'""")
    bids = q(conn, """select b.payable_ref, b.supplier_name, b.invoice_number, b.currency, b.status, b.amount_requested, b.amount_allocated,
                             b.executed_rate, b.bank_charges_ngn, v.nfem_rate_at_bid, v.margin_vs_nfem_ngn, b.bid_date, b.bid_id
                        from ops.fx_bid b join gold.v_fx_bid v using (bid_id) where b.status not in ('rejected', 'cancelled')""")
    got = {r[0]: r[1:] for r in q(conn, "select row_key, amount_open, cost_official_ngn, over_budget_ngn from gold.v_fx_payable")}
    rates = {c: d for c, d in q(conn, """select distinct on (iso_code) iso_code, cbn_selling from gold.v_ccy_daily
                                          where cbn_selling is not null order by iso_code, rate_date desc""")}
    low = lambda x: (x or "").strip().lower()                                           # noqa: E731
    everyone = q(conn, "select row_key, supplier_name, invoice_number, currency from ops.fx_payable where status <> 'cancelled'")

    def bid_target(b):
        if low(b[0]):
            return low(b[0])
        same = [k for k, sup, inv, c in everyone if inv and (low(sup), low(inv), c) == (low(b[1]), low(b[2]), b[3])]
        return low(same[0]) if len(same) == 1 else None

    bad = []
    for key, _, _, ccy, amount, covered, budget in pay:
        bought = paid = Decimal(0)
        for b in bids:
            if b[3] == ccy and bid_target(b) == low(key):
                got_amt = b[6] if b[6] is not None else (b[5] if b[4] == "allocated" else Decimal(0))
                bought += got_amt
                if got_amt:
                    paid += got_amt * (b[7] if b[7] is not None else b[9]) + ((b[8] or 0) if b[7] is not None and b[6] else 0)
        both = covered + bought
        if covered > 0 and bought > 0 and (covered == bought or both > amount):
            both = max(covered, bought)
        left = max(amount - both, Decimal(0))
        recent = sorted((b for b in bids if b[3] == ccy and b[7] is not None and b[10] is not None and b[6]
                         and (datetime.now().date() - b[11]).days <= 180), key=lambda b: (b[11], b[12]), reverse=True)[:10]
        margin = sum(b[10] * b[6] for b in recent) / sum(b[6] for b in recent) if recent else Decimal(0)
        cost = left * rates[ccy]
        over = left * (rates[ccy] + margin - budget) + paid - bought * budget if budget else None
        g = got.get(key)
        if g is None or abs(g[0] - left) > 1 or abs(g[1] - cost) > 1 or (over is not None and abs(g[2] - over) > 100):
            bad.append([key, str(g), f"{left:.2f}", f"{cost:.2f}", str(over)])
    audit.add("H", "Payables, bids and cost match recompute", "FAIL" if bad else ("PASS" if pay else "INFO"),
              f"{len(bad)} mismatch(es)" if bad else (f"{len(pay)} open payable(s) verified" if pay else "no payables entered yet"),
              bad, ["ref", "view", "still to buy", "cost", "against budget"])


# ------------------------------------------------------------------ report
def write_report(audit: Audit, path: Path) -> None:
    n = lambda s: sum(c.status == s for c in audit.checks)
    out = [f"# NGN FX audit report - {datetime.now():%d %b %Y %H:%M}", "",
           f"**Result: {'FAIL' if audit.failed else 'PASS'}**  |  {n('PASS')} passed, {n('WARN')} warnings, "
           f"{n('FAIL')} failed, {n('INFO')} information", "",
           "| Section | Check | Result | Detail |", "|---|---|---|---|"]
    for c in audit.checks:
        out.append(f"| {c.section} | {c.name} | {c.status} | {c.detail.replace('|', '/')} |")
    for c in audit.checks:
        if c.rows:
            out += ["", f"## {c.section} - {c.name}", "", "| " + " | ".join(c.headers) + " |",
                    "|" + "---|" * len(c.headers)]
            out += ["| " + " | ".join("" if v is None else str(v) for v in r) + " |" for r in c.rows]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(out) + "\n", encoding="utf-8")


def main() -> int:
    p = argparse.ArgumentParser(description="NGN FX data audit")
    p.add_argument("--offline", action="store_true", help="skip the live CBN comparison")
    args = p.parse_args()
    url = os.getenv("DATABASE_URL")
    if not url:
        print("DATABASE_URL is not set (see .env.example)")
        return 2
    audit = Audit()
    with psycopg.connect(url) as conn:
        if not args.offline:
            section_a(conn, audit)
        section_b(conn, audit)
        section_c(conn, audit)
        section_d(conn, audit)
        section_e(conn, audit)
        section_f(conn, audit)
        section_g(conn, audit)
        section_h(conn, audit)
    path = ROOT / "audit" / f"audit_{datetime.now():%Y-%m-%d_%H%M}.md"
    write_report(audit, path)
    print(f"\nReport written to {path}")
    print("RESULT:", "FAIL" if audit.failed else "PASS")
    return 1 if audit.failed else 0


if __name__ == "__main__":
    sys.exit(main())
