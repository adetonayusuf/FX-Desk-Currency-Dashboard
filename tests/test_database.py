"""End-to-end checks against a real PostgreSQL. Skipped unless TEST_DATABASE_URL
points at an EMPTY throwaway database (never use ngn_fx: it is written to)."""

import os
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

URL = os.getenv("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")
SCHEMA = (Path(__file__).resolve().parent.parent / "sql" / "schema.sql")
TODAY = date.today()


@pytest.fixture(scope="module")
def cur():
    import psycopg
    conn = psycopg.connect(URL)
    c = conn.cursor()
    sql = SCHEMA.read_text(encoding="utf-8")
    c.execute(sql)
    c.execute(sql)                     # must be safe to apply twice
    d, r, n = TODAY, 1400.0, 0
    while n < 330:                     # a rate that rises by exactly 1 naira a day
        if d.weekday() < 5:
            rate = r - n
            c.execute("insert into silver.cbn_nfem_daily (rate_date, weighted_avg_rate, highest_rate, lowest_rate) values (%s,%s,%s,%s)",
                      (d, rate, rate + 5, rate - 5))
            c.execute("insert into silver.cbn_exchange_rate (rate_date, cbn_label, buying_rate, central_rate, selling_rate) "
                      "values (%s,'US DOLLAR',%s,%s,%s)", (d, rate - 1, rate - .5, rate))
            n += 1
        d -= timedelta(days=1)
    yield c
    conn.rollback()
    conn.close()


def test_range_matches_a_hand_calculation(cur):
    cur.execute("select n_moves, range_low, range_high from gold.v_fx_range where iso_code = 'USD' and horizon_days = 5")
    n, low, high = cur.fetchone()
    moves = sorted(abs((1400 - i) / (1395 - i) - 1) for i in range(250))

    def pct(q):
        k = q * (len(moves) - 1)
        f = int(k)
        return moves[f] + (k - f) * (moves[f + 1] - moves[f])

    assert n == 250
    assert abs(float(low) - 1400 * (1 - pct(.90))) < .001 and abs(float(high) - 1400 * (1 + pct(.90))) < .001


def test_swapped_cbn_rate_is_skipped_everywhere(cur):
    cur.execute("""insert into silver.cbn_exchange_rate (rate_date, cbn_label, buying_rate, central_rate, selling_rate)
                   select rate_date, 'CFA', weighted_avg_rate * .0016, weighted_avg_rate * .00161, weighted_avg_rate * .00162
                   from silver.cbn_nfem_daily""")
    cur.execute("select rate_date from silver.cbn_nfem_daily order by rate_date desc offset 20 limit 1")
    bad = cur.fetchone()[0]
    cur.execute("update silver.cbn_exchange_rate set buying_rate = 1958, central_rate = 1959, selling_rate = 1960 "
                "where cbn_label = 'CFA' and rate_date = %s", (bad,))
    cur.execute("select silver.flag_suspect_rates()")
    cur.execute("select rate_date from silver.cbn_exchange_rate where is_suspect")
    assert cur.fetchall() == [(bad,)]                         # the bad day only, not its neighbours
    cur.execute("select cbn_selling, cbn_rate_date < rate_date from gold.v_ccy_daily where iso_code = 'XOF' and rate_date = %s", (bad,))
    rate, carried = cur.fetchone()
    assert rate < 3 and carried
    cur.execute("select max(range_high) from gold.v_fx_range where iso_code = 'XOF'")
    assert cur.fetchone()[0] < 3


def test_payable_arithmetic(cur):
    cur.execute("""insert into ops.fx_payable (row_key, supplier_name, currency, amount, amount_covered, due_date, budget_rate)
                   values ('T1', 'X', 'USD', 1000, 400, %s, 1350)""", (TODAY + timedelta(days=9),))
    cur.execute("""select amount_open, cost_official_ngn, over_budget_ngn, cost_adverse_ngn - cost_official_ngn = extra_if_adverse_ngn,
                          due_bucket from gold.v_fx_payable where row_key = 'T1'""")
    amount_open, cost, over, ties, bucket = cur.fetchone()
    assert (amount_open, cost, over, ties, bucket) == (600, 840000, 30000, True, "Due in 14 days")


def test_mid_only_source_never_sets_the_lowest_sell(cur):
    now = datetime.now(timezone.utc)
    for src, kind, rate in (("ABOKI_FOREX", "sell", 1505), ("ABOKI_FOREX", "buy", 1495), ("MONIERATE", "mid", 1400)):
        cur.execute("""insert into silver.fx_rate_observation (rate_date, observed_at, source_code, rate_type, rate)
                       values (%s, %s, %s, %s, %s)""", (TODAY, now, src, kind, rate))
    cur.execute("select par_sell_min, par_buy_max from gold.v_ccy_daily where iso_code = 'USD' and rate_date = %s", (TODAY,))
    assert cur.fetchone() == (1505, 1495)


def payable(cur, key):
    cur.execute("select amount_open, amount_bought, amount_on_bid, amount_to_bid, over_budget_ngn, avg_rate_paid from gold.v_fx_payable where row_key = %s", (key,))
    return [None if v is None else float(v) for v in cur.fetchone()]


def test_bids_are_taken_off_the_invoice(cur):
    """The fault this guards against: dollars already bought still shown as needed."""
    cur.execute("savepoint s")
    cur.execute("""insert into ops.fx_payable (row_key, supplier_name, invoice_number, currency, amount, due_date, budget_rate)
                   values ('L1', 'Chem Co', '2201', 'USD', 200000, %s, 1390)""", (TODAY + timedelta(days=8),))
    bid = """insert into ops.fx_bid (row_key, bid_date, bank_name, currency, amount_requested, amount_allocated, executed_rate, status,
                                     supplier_name, invoice_number, payable_ref) values (%s, %s, 'Bank', 'USD', %s, %s, %s, %s, %s, %s, %s)"""
    d = TODAY - timedelta(days=1)
    cur.execute(bid, ("LB1", d, 120000, 120000, 1405, "allocated", " chem co ", "2201", None))       # matched by supplier + invoice
    cur.execute(bid, ("LB2", d, 50000, None, None, "pending", None, None, "l1"))                     # matched by Payable ref
    cur.execute(bid, ("LB3", d, 9999, 9999, 1405, "rejected", None, None, "L1"))                     # rejected: ignored
    open_, bought, on_bid, to_bid, over, paid = payable(cur, "L1")
    assert (open_, bought, on_bid, to_bid, paid) == (80000, 120000, 50000, 30000, 1405)
    cur.execute("select usual_margin, official_rate from gold.v_fx_payable where row_key = 'L1'")
    margin, official = map(float, cur.fetchone())
    assert margin > 0 and abs(over - (120000 * (1405 - 1390) + 80000 * (official + margin - 1390))) < 10
    cur.execute("update ops.fx_payable set amount_covered = 120000 where row_key = 'L1'")            # same money typed twice
    assert payable(cur, "L1")[0] == 80000
    cur.execute("update ops.fx_payable set amount_covered = 10000 where row_key = 'L1'")             # cover from elsewhere
    assert payable(cur, "L1")[0] == 70000
    cur.execute("update ops.fx_bid set amount_requested = 200000, amount_allocated = 200000 where row_key = 'LB1'")
    assert payable(cur, "L1")[0] == 0
    import alerts
    assert not [a for a in alerts.evaluate(cur, datetime.now(common_wat())) if "Chem Co" in a.detail]
    cur.execute("rollback to savepoint s")


def test_no_1_in_20_case_beyond_60_trading_days(cur):
    cur.execute("savepoint s")
    cur.execute("insert into ops.fx_payable (row_key, supplier_name, currency, amount, due_date) values ('FAR', 'X', 'USD', 1, %s)", (TODAY + timedelta(days=200),))
    cur.execute("select adverse_rate, extra_if_adverse_ngn from gold.v_fx_payable where row_key = 'FAR'")
    assert cur.fetchone() == (None, None)
    cur.execute("rollback to savepoint s")


def test_wrong_dollar_rate_is_held_but_a_devaluation_is_not(cur):
    last = "select nfem_rate from gold.v_nfem_daily order by rate_date desc limit 1"
    cur.execute("savepoint s")
    cur.execute("select max(rate_date) from silver.cbn_nfem_daily")
    d = cur.fetchone()[0]
    cur.execute("update silver.cbn_nfem_daily set weighted_avg_rate = 140 where rate_date = %s", (d,))
    cur.execute("select silver.flag_suspect_usd()")
    cur.execute(last)
    assert float(cur.fetchone()[0]) == 1399                    # the last good one
    import alerts
    assert [a for a in alerts.evaluate(cur, datetime.now(common_wat())) if a.code == "RATE_HELD"]
    cur.execute("update silver.cbn_nfem_daily set weighted_avg_rate = 2000 where rate_date = %s", (d,))
    cur.execute("update silver.cbn_exchange_rate set buying_rate = 1999, central_rate = 2000, selling_rate = 2001 where rate_date = %s and cbn_label = 'US DOLLAR'", (d,))
    cur.execute("select silver.flag_suspect_usd()")
    cur.execute(last)
    assert float(cur.fetchone()[0]) == 2000                    # both CBN tables agree: shown at once
    cur.execute("rollback to savepoint s")


def test_mistyped_workbook_quote_is_left_out(cur):
    import load_inputs as li
    from decimal import Decimal
    row = {"currency": "USD", "rate_date": TODAY, "buy": None, "sell": Decimal("150.2")}
    good, problems = li.check_quotes(cur, [row, {**row, "sell": Decimal("1502")}])
    assert len(good) == 1 and "150.2" in problems[0]


def test_payable_alert_is_sent_once_per_stage(cur):
    import alerts
    now = datetime.now(common_wat())
    due = [a for a in alerts.evaluate(cur, now) if a.code == "PAYABLES_DUE"]
    assert len(due) == 1 and due[0].keys[0].endswith("|14")
    assert alerts.save(cur, due, now.date()) == due
    alerts.mark_sent(cur, due[0].keys)
    assert alerts.save(cur, due, now.date()) == []                      # same stage: quiet
    cur.execute("select count(*) from ops.alert where alert_code = 'PAYABLES_DUE'")
    assert cur.fetchone()[0] == 1                                       # but still on the dashboard
    cur.execute("update ops.fx_payable set due_date = %s where row_key = 'T1'", (TODAY + timedelta(days=2),))
    due = [a for a in alerts.evaluate(cur, now) if a.code == "PAYABLES_DUE"]
    assert alerts.save(cur, due, now.date()) == due                     # closer: sent again


def test_rate_target_fires_once_per_crossing(cur):
    import alerts
    now = datetime.now(common_wat())
    cur.execute("insert into ops.rate_target (row_key, currency, direction, target_rate) values ('R1', 'USD', 'above', 1390)")

    def fired(at):
        return [a for a in alerts.save(cur, [x for x in alerts.evaluate(cur, at) if x.code == "TARGET_R1"], at.date())]

    first = fired(now)
    assert len(first) == 1 and "above your ₦1,390.00 target" in first[0].title
    alerts.mark_sent(cur, first[0].keys)
    assert fired(now) == []
    cur.execute("update ops.rate_target set target_rate = 1500")        # no longer reached
    assert fired(now) == []
    cur.execute("update ops.rate_target set target_rate = 1390")        # crossed again
    assert len(fired(now + timedelta(minutes=5))) == 1


def common_wat():
    from common import WAT
    return WAT
