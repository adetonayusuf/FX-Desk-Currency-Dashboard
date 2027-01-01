#!/usr/bin/env python3
"""
Work out what needs attention, save it for the dashboard, and send what is new.

The dashboard always lists everything that is true now. A message is sent only
when something is new: a market move once per rate date, a target rate once per
crossing, a payable at 14, 7, 3, 1 and 0 days before it is due and then weekly,
late data and failed loads once a day. If no channel could be reached, it is
sent on the next run instead.

Thresholds are rows in ref.app_setting. Channels are set up in .env: see
pipeline/notify.py. With ALERT_DAILY_BRIEF=yes, Telegram and email also get a
short summary after each new CBN rate.

    python pipeline/alerts.py              # evaluate, save, send
    python pipeline/alerts.py --no-notify  # evaluate and save only
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "ingest"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import notify  # noqa: E402
from common import ROOT, WAT, connect, setup_logging  # noqa: E402

PAYABLE_STAGES = (0, 1, 3, 7, 14)        # days before the due date
log = logging.getLogger("alerts")

PIPELINES = {
    "cbn_ingest": "CBN rates",
    "global_rates": "ECB reference rates",
    "parallel_rates": "Street rates",
    "inputs": "Inputs workbook",
}


@dataclass
class Alert:
    code: str
    severity: str       # info | warning | critical
    title: str
    detail: str
    keys: list[str] = field(default_factory=list)      # what "already sent" is judged on; empty = once a day


def one(cur, sql, params=()):
    cur.execute(sql, params)
    return cur.fetchone()


def money(v) -> str:
    v = float(v)
    for unit, name in ((1e9, "bn"), (1e6, "m")):
        if abs(v) >= unit:
            return f"₦{v / unit:,.1f}{name}"
    return f"₦{v:,.0f}"


def strength(rate_change: float) -> str:
    """A higher naira-per-dollar rate means a weaker naira."""
    return "weaker" if rate_change > 0 else "stronger"


def evaluate(cur, now: datetime) -> list[Alert]:
    today: date = now.astimezone(WAT).date()
    cur.execute("select setting_key, setting_value from ref.app_setting")
    s = {k: float(v) for k, v in cur.fetchall()}
    out: list[Alert] = []

    # ---- market moves (only when the rate is from the last 4 days: no old news)
    cur.execute("""select rate_date, weighted_avg_rate from silver.v_nfem
                    where weighted_avg_rate > 0 order by rate_date desc limit 64""")
    rows = [(d, float(r)) for d, r in cur.fetchall()]
    if len(rows) > 5 and (today - rows[0][0]).days <= 4:
        d0, r0 = rows[0]
        day = r0 / rows[1][1] - 1
        if abs(day) >= s.get("alert_day_move_pct", 0.01):
            out.append(Alert(f"DAY_MOVE_{d0}", "warning",
                             f"Naira {abs(day):.1%} {strength(day)} on {d0:%a %d %b}",
                             f"The official rate went from ₦{rows[1][1]:,.2f} to ₦{r0:,.2f} per dollar.", [f"DAY_MOVE_{d0}"]))
        week = r0 / rows[5][1] - 1
        if abs(week) >= s.get("alert_week_move_pct", 0.02):
            out.append(Alert(f"WEEK_MOVE_{d0:%G-W%V}", "warning",
                             f"Naira {abs(week):.1%} {strength(week)} over 5 trading days",
                             f"₦{rows[5][1]:,.2f} on {rows[5][0]:%d %b}, ₦{r0:,.2f} on {d0:%d %b}.", [f"WEEK_{d0:%G-W%V}|{'up' if week > 0 else 'down'}|{int(abs(week) / s.get('alert_week_move_pct', 0.02))}"]))
        if len(rows) >= 60:
            prev = [r for _, r in rows[1:60]]
            if r0 > max(prev):
                out.append(Alert(f"HIGH_60D_{d0:%G-W%V}", "info", "Dollar at its highest official rate in 60 trading days",
                                 f"₦{r0:,.2f} on {d0:%d %b}; the previous high was ₦{max(prev):,.2f}.", [f"HIGH_{d0:%G-W%V}"]))
            elif r0 < min(prev):
                out.append(Alert(f"LOW_60D_{d0:%G-W%V}", "info", "Dollar at its lowest official rate in 60 trading days",
                                 f"₦{r0:,.2f} on {d0:%d %b}; the previous low was ₦{min(prev):,.2f}.", [f"LOW_{d0:%G-W%V}"]))

    held = one(cur, """select rate_date, weighted_avg_rate from silver.cbn_nfem_daily
                        where is_suspect and rate_date >= %s order by rate_date desc limit 1""", (today - timedelta(days=5),))
    if held:
        out.append(Alert("RATE_HELD", "critical", f"The CBN dollar rate for {held[0]:%a %d %b} looks wrong and is not used",
                         f"It was published as ₦{float(held[1]):,.2f}. The last good rate is shown until the CBN corrects it.", [f"RATE_HELD|{held[0]}"]))

    # ---- your target rates
    cur.execute("""select t.row_key, t.currency, t.market, t.direction, t.target_rate, t.hit_at,
                          case when t.market = 'official' then o.rate else st.rate end,
                          case when t.market = 'official' then o.d else st.d end
                     from ops.rate_target t
                     left join lateral (select cbn_selling as rate, cbn_rate_date as d from gold.v_ccy_daily
                                         where iso_code = t.currency and cbn_selling is not null and rate_date >= %s
                                         order by rate_date desc limit 1) o on true
                     left join lateral (select par_sell_min as rate, rate_date as d from gold.v_ccy_daily
                                         where iso_code = t.currency and par_sell_min is not null and rate_date >= %s
                                         order by rate_date desc limit 1) st on true
                    where t.is_active = 'yes' order by t.row_key""", (today - timedelta(days=5), today - timedelta(days=3)))
    for ref, ccy, market, direction, target, hit, rate_, d in cur.fetchall():
        if rate_ is None:
            continue
        reached = rate_ <= target if direction == "below" else rate_ >= target
        if reached and hit is None:
            cur.execute("update ops.rate_target set hit_at = %s where row_key = %s returning hit_at", (now, ref))
            hit = cur.fetchone()[0]
        elif not reached and hit is not None:
            cur.execute("update ops.rate_target set hit_at = null where row_key = %s", (ref,))
        if reached:
            dp = 4 if ccy == "XOF" else 2
            out.append(Alert(f"TARGET_{ref}", "warning",
                             f"{market.capitalize()} {ccy} is {direction} your ₦{float(target):,.{dp}f} target",
                             f"It was ₦{float(rate_):,.{dp}f} on {d:%a %d %b}.", [f"TARGET|{ref}|{hit:%Y-%m-%d %H:%M:%S}"]))

    # ---- street premium, USD
    cur.execute("""select rate_date, par_premium_pct from gold.v_ccy_daily
                    where iso_code = 'USD' and par_premium_pct is not null and rate_date >= %s
                    order by rate_date""", (today - timedelta(days=7),))
    prem = [(d, float(p)) for d, p in cur.fetchall()]
    if len(prem) >= 2 and (today - prem[-1][0]).days <= 2:
        chg = prem[-1][1] - prem[0][1]
        if abs(chg) >= s.get("alert_premium_change_pts", 0.02):
            out.append(Alert(f"PREMIUM_{today:%G-W%V}", "warning",
                             f"Street dollar premium {'up' if chg > 0 else 'down'} to {prem[-1][1]:.1%}",
                             f"It was {prem[0][1]:.1%} on {prem[0][0]:%d %b}.", [f"PREMIUM_{today:%G-W%V}|{'up' if chg > 0 else 'down'}|{int(abs(chg) / s.get('alert_premium_change_pts', 0.02))}"]))

    # ---- data freshness
    if rows:
        lag = one(cur, """select count(*) from gold.dim_date
                           where is_business_day and date_key > %s and date_key < %s""", (rows[0][0], today))[0]
        if lag >= s.get("stale_warn_business_days", 1):
            sev = "critical" if lag >= s.get("stale_error_business_days", 3) else "warning"
            out.append(Alert("CBN_LATE", sev, f"Official rate is {lag} business day{'s' if lag != 1 else ''} old",
                             f"The latest CBN rate loaded is for {rows[0][0]:%a %d %b}."))
    last = one(cur, """select max(o.observed_at) from silver.fx_rate_observation o
                        join ref.source src using (source_code)
                        where src.market_segment = 'parallel' and o.rate_type in ('buy', 'sell')""")[0]
    hours = (now - last).total_seconds() / 3600 if last else None
    if hours is None or hours > s.get("street_stale_hours", 48):
        out.append(Alert("STREET_LATE", "warning", "No fresh street rate",
                         f"The last one is from {last.astimezone(WAT):%a %d %b %H:%M}." if last else "None collected yet."))
    cur.execute("""select distinct on (pipeline) pipeline, status, message from ops.pipeline_run
                    where finished_at is not null and pipeline = any(%s) order by pipeline, run_id desc""", (list(PIPELINES),))
    for pipe, status, msg in cur.fetchall():
        if pipe == "inputs" and status == "warning":
            cur.execute("""select detail from ops.data_quality_issue where run_id =
                             (select max(run_id) from ops.pipeline_run where pipeline = 'inputs' and finished_at is not null)
                           order by issue_id""")
            found = [x[0] for x in cur.fetchall()]
            if found:
                pay = any(x.startswith("Payables") for x in found)
                out.append(Alert("INPUTS_PROBLEM", "critical" if pay else "warning",
                                 f"{len(found)} thing{'s' if len(found) != 1 else ''} to fix in your inputs workbook",
                                 "; ".join(found[:3]) + (f"; and {len(found) - 3} more" if len(found) > 3 else "")))
        if status == "failed":
            why = one(cur, """select detail from ops.data_quality_issue i join ops.pipeline_run r using (run_id)
                               where r.pipeline = %s and i.severity in ('error', 'warning')
                               order by i.issue_id desc limit 1""", (pipe,))
            out.append(Alert(f"FAILED_{pipe}", "critical" if pipe == "cbn_ingest" else "warning",
                             f"{PIPELINES[pipe]} did not load", (why[0] if why else msg) or ""))

    reports = sorted((ROOT / "audit").glob("audit_*.md"))
    if reports:
        text = reports[-1].read_text(encoding="utf-8", errors="replace")
        if "**Result: FAIL**" in text:
            failed = [ln.split("|")[2].strip() for ln in text.splitlines() if "| FAIL |" in ln]
            out.append(Alert("AUDIT_FAILED", "critical", "The weekly audit found a problem", "; ".join(failed[:4])))

    # ---- payables and bids
    cur.execute("""select row_key, supplier_name, currency, amount_open, days_to_due, cost_bank_ngn, due_date
                     from gold.v_fx_payable where amount_open > 0 and days_to_due <= %s order by due_date""",
                (int(s.get("payable_due_alert_days", 14)),))
    due = cur.fetchall()
    for code, items, sev, label in (
            ("PAYABLES_OVERDUE", [x for x in due if x[4] < 0], "critical", "overdue"),
            ("PAYABLES_DUE", [x for x in due if x[4] >= 0], "warning", f"due within {int(s.get('payable_due_alert_days', 14))} days")):
        if items:
            total = sum(float(x[5] or 0) for x in items)
            names = "; ".join(f"{x[1]} {x[2]} {float(x[3]):,.0f} ({x[6]:%d %b})" for x in items[:3]) + (" and more" if len(items) > 3 else "")
            keys = [f"PAYABLE|{x[0]}|{x[6]}|" + (f"late{-x[4] // 7}" if x[4] < 0 else str(next((n for n in PAYABLE_STAGES if x[4] <= n), "far")))
                    for x in items]
            out.append(Alert(code, sev, f"{len(items)} invoice{'s' if len(items) != 1 else ''} {label} and not fully bought, {money(total)}", names, keys))
    n = one(cur, "select count(*) from gold.v_fx_bid where pending_alert")[0]
    if n:
        out.append(Alert("BIDS_PENDING", "warning", f"{n} bank bid{'s' if n != 1 else ''} still pending",
                         f"Pending for more than {int(s.get('bid_pending_alert_days', 14))} days.", [f"BIDS_PENDING_{today:%G-W%V}"]))
    return out


def save(cur, alerts: list[Alert], today: date) -> list[Alert]:
    """Make today's rows in ops.alert match what is true now; return the alerts with something not sent yet."""
    new = []
    for a in alerts:
        a.keys = a.keys or [f"{a.code}|{today}"]
        cur.execute(
            """insert into ops.alert (alert_date, alert_code, severity, title, detail) values (%s, %s, %s, %s, %s)
               on conflict (alert_date, alert_code) do update
                  set severity = excluded.severity, title = excluded.title, detail = excluded.detail""",
            (today, a.code, a.severity, a.title, a.detail))
        cur.execute("select count(*) from ops.alert_sent where sent_key = any(%s)", (a.keys,))
        if cur.fetchone()[0] < len(set(a.keys)):
            new.append(a)
    cur.execute("delete from ops.alert where alert_date = %s and not (alert_code = any(%s))", (today, [a.code for a in alerts]))
    return new


def mark_sent(cur, keys: list[str]) -> None:
    cur.executemany("insert into ops.alert_sent (sent_key) values (%s) on conflict do nothing", [(k,) for k in keys])


def brief(cur, today: date) -> tuple[str, list[str], str] | None:
    """A short daily summary: (title, lines, key), once per CBN rate date."""
    cur.execute("""select distinct on (sort_order) iso_code, cbn_rate_date, cbn_selling, par_sell_min from gold.v_ccy_daily
                    where rate_date between %s and %s and cbn_selling is not null order by sort_order, rate_date desc""",
                (today - timedelta(days=6), today))
    rates = cur.fetchall()
    if not rates or rates[0][1] < today - timedelta(days=1):
        return None
    d = rates[0][1]
    prev = one(cur, "select weighted_avg_rate from silver.v_nfem where rate_date < %s order by rate_date desc limit 1", (d,))
    lines = []
    if prev:
        chg = float(prev[0]) / float(rates[0][2]) - 1
        lines.append("Naira unchanged on the day." if abs(chg) < 0.00005 else f"Naira {abs(chg):.2%} {'stronger' if chg > 0 else 'weaker'} on the day.")
    for ccy, _, official, street in rates:
        dp = 4 if ccy == "XOF" else 2
        lines.append(f"{ccy}  official {float(official):,.{dp}f}" + (f", street {float(street):,.{dp}f}" if street else ""))
    rng = one(cur, "select range_low, range_high from gold.v_fx_range where iso_code = 'USD' and horizon_days = 5")
    if rng:
        lines.append(f"USD, likely range over a week: {float(rng[0]):,.0f} to {float(rng[1]):,.0f}")
    pay = one(cur, "select count(*), sum(cost_bank_ngn) from gold.v_fx_payable where amount_open > 0 and days_to_due <= 14")
    if pay and pay[0]:
        lines.append(f"{pay[0]} payable{'s' if pay[0] != 1 else ''} due within 14 days: {money(pay[1])}")
    return f"Naira FX, {d:%a %d %b}", lines, f"BRIEF|{d}"


def main(send: bool = True) -> int:
    with connect() as conn, conn.cursor() as cur:
        now = datetime.now(WAT)
        alerts = evaluate(cur, now)
        new = [a for a in save(cur, alerts, now.date()) if a.severity != "info"]
        conn.commit()
        for a in alerts:
            log.info("[%s] %s - %s", a.severity, a.title, a.detail)
        if not alerts:
            log.info("No alerts")
        if send and new:
            new.sort(key=lambda a: a.severity != "critical")
            title = new[0].title if len(new) == 1 else f"NGN FX: {len(new)} things need attention"
            lines = [new[0].detail] if len(new) == 1 else [f"{a.title}. {a.detail}" for a in new]
            result = notify.send(title, lines, urgent=new[0].severity == "critical")
            if any(problem == "" for problem in result.values()):
                mark_sent(cur, [k for a in new for k in a.keys])
                cur.execute("update ops.alert set notified_at = now() where alert_date = %s and alert_code = any(%s)",
                            (now.date(), [a.code for a in new]))
                conn.commit()
                log.info("Sent by: %s", ", ".join(k for k, v in result.items() if v == ""))
        if send and os.getenv("ALERT_DAILY_BRIEF", "").strip().lower() in ("yes", "true", "1"):
            b = brief(cur, now.date())
            if b and not one(cur, "select 1 from ops.alert_sent where sent_key = %s", (b[2],)):
                if any(v == "" for v in notify.send(b[0], b[1], skip_windows=True).values()):
                    mark_sent(cur, [b[2]])
                    conn.commit()
                    log.info("Daily summary sent")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Evaluate and send NGN FX alerts")
    ap.add_argument("--no-notify", action="store_true")
    a_ = ap.parse_args()
    setup_logging()
    sys.exit(main(not a_.no_notify))
