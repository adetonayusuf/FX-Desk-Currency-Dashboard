"""Unit tests for the parsing and transform logic (no database or network needed).

    venv\\Scripts\\python.exe -m pytest tests -q
"""

import sys
from datetime import date, time
from decimal import Decimal
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "ingest"))

import cbn_ingest as ci  # noqa: E402
import load_manual_quotes as mq  # noqa: E402


# ----------------------------------------------------------------- cbn_ingest
@pytest.mark.parametrize("text,expected", [
    ("2026-12-18", date(2026, 12, 18)),
    ("2026-12-18T00:00:00", date(2026, 12, 18)),
    ("December-18-2026", date(2026, 12, 18)),
    ("Dec-18-2026", date(2026, 12, 18)),
    ("12/18/2026", date(2026, 12, 18)),
    ("", None),
    (None, None),
    ("not a date", None),
])
def test_parse_date(text, expected):
    assert ci.parse_date(text) == expected


@pytest.mark.parametrize("value,expected", [
    ("1,396.9884", Decimal("1396.9884")),
    (1396.99, Decimal("1396.99")),
    ("", None), ("null", None), (None, None), ("-", None), ("abc", None),
])
def test_to_decimal(value, expected):
    assert ci.to_decimal(value) == expected


def test_normalise_label():
    assert ci.normalise_label("  us   dollar ") == "US DOLLAR"


def _payload(records, dataset="nfem"):
    return ci.Payload(dataset, "CBN_NFEM", "test://", 200, records, "[]")


def test_transform_nfem_keeps_latest_duplicate_and_warns():
    recs = [
        {"id": 1, "ratedate": "December-18-2026", "weightedAvgRate": "1396.99", "closingrate": 1399},
        {"id": 2, "ratedate": "December-18-2026", "weightedAvgRate": "1397.50", "closingrate": 1399},
    ]
    res = ci.RunResult()
    rows = ci.transform_nfem(_payload(recs), res)
    assert len(rows) == 1 and rows[0]["weighted_avg_rate"] == Decimal("1397.50")
    assert any(i.check_name == "duplicate_date" for i in res.issues)


def test_transform_nfem_case_insensitive_fields():
    recs = [{"ID": 5, "RATEDATE": "2026-12-17", "WEIGHTEDAVGRATE": "1396.71", "NFEM_TOTAL_TURNOVER": "531142975.38"}]
    rows = ci.transform_nfem(_payload(recs), ci.RunResult())
    assert rows[0]["nfem_total_turnover_usd"] == Decimal("531142975.38")


def test_schema_change_is_an_error():
    res = ci.RunResult()
    rows = ci.transform_nfem(_payload([{"id": 1, "date": "2026-12-18", "rate": 1}]), res)
    assert rows == [] and res.has_errors
    assert any(i.check_name == "schema_change" for i in res.issues)


def test_empty_payload_is_an_error():
    res = ci.RunResult()
    assert ci.transform_nfem(_payload([]), res) == [] and res.has_errors


def test_transform_xr():
    recs = [{"id": 9, "currency": "us dollar", "ratedate": "2026-12-18",
             "buyingrate": "1395.9884", "centralrate": "1396.4884", "sellingrate": "1396.9884"}]
    rows = ci.transform_xr(ci.Payload("xr", "CBN_XR", "test://", 200, recs, "[]"), ci.RunResult())
    assert rows[0]["cbn_label"] == "US DOLLAR" and rows[0]["central_rate"] == Decimal("1396.4884")


# ----------------------------------------------------------------- manual quotes
@pytest.mark.parametrize("text,expected", [
    ("2026-12-20", date(2026, 12, 20)), ("20/12/2026", date(2026, 12, 20)),
    ("20-12-2026", date(2026, 12, 20)), ("20 Dec 2026", date(2026, 12, 20)), ("31/02/2026", None),
])
def test_quote_dates(text, expected):
    assert mq.parse_date(text) == expected


@pytest.mark.parametrize("text,expected", [
    ("", time(9, 0)), ("09:30", time(9, 30)), ("2:15 PM", time(14, 15)), ("25:00", None),
])
def test_quote_times(text, expected):
    assert mq.parse_time(text) == expected


def test_quote_rates():
    assert mq.parse_rate("1,480") == Decimal("1480")
    assert mq.parse_rate("₦1,480.50") == Decimal("1480.50")
    assert mq.parse_rate("") is None
    with pytest.raises(ValueError):
        mq.parse_rate("-5")
    with pytest.raises(ValueError):
        mq.parse_rate("abc")
