"""Tests for ingest/parallel_rates_ingest.py parsers and checks.

Fixtures in tests/fixtures are trimmed copies of the real pages captured on
20 Dec 2026 (rate table, timestamp and meta description only).

    python -m pytest tests -q
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path


import parallel_rates_ingest as pr  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures"


def read(name: str) -> str:
    return (FIX / name).read_text(encoding="utf-8")


def test_aboki_usd_table():
    buy, sell, unit, ts, how = pr.parse_aboki(read("aboki_usd.html"))
    assert (buy, sell, unit, how) == (Decimal("1525"), Decimal("1530"), 1, "table")
    assert ts == datetime(2026, 12, 20, 10, 6, 0, 559000, tzinfo=timezone.utc)


def test_aboki_xof_per_thousand():
    buy, sell, unit, ts, how = pr.parse_aboki(read("aboki_xof.html"))
    assert (buy, sell, unit) == (Decimal("2300"), Decimal("2350"), 1000)
    assert ts.astimezone(pr.WAT).date() == date(2026, 12, 20)


def test_aboki_falls_back_to_description_when_table_missing():
    page = read("aboki_usd.html").split("<section")[0]
    buy, sell, unit, ts, how = pr.parse_aboki(page)
    assert (buy, sell, how) == (Decimal("1525"), Decimal("1530"), "description")


def test_aboki_layout_change_returns_none():
    buy, sell, *_ = pr.parse_aboki("<html><body>maintenance</body></html>")
    assert buy is None and sell is None


def test_monierate_scalar_and_errors():
    ok = {"status": "success", "data": {"timestamp": 1798725600000, "base": "USD", "market": "parallel", "rates": 1492.5}}
    mid, ts, err = pr.parse_monierate(ok)
    assert mid == Decimal("1492.5") and err == "" and ts.tzinfo is not None
    ok["data"]["rates"] = {"NGN": 1492.5}
    assert pr.parse_monierate(ok)[0] == Decimal("1492.5")
    ok["data"]["market"] = "mid"                      # never accept the wrong market
    assert pr.parse_monierate(ok)[0] is None
    mid, _, err = pr.parse_monierate({"status": "error", "message": "invalid_api_key", "description": "Bad key"})
    assert mid is None and err == "Bad key"


def test_certificate_error_is_plain_and_stops_early(monkeypatch):
    calls = []

    class S:
        def get(self, url, timeout):
            calls.append(url)
            raise pr.requests.exceptions.SSLError("[SSL: CERTIFICATE_VERIFY_FAILED] self-signed certificate")

    monkeypatch.setattr(pr, "PAUSE_SECONDS", 0)
    res = pr.collect_aboki(S(), {"USD", "GBP", "EUR"})
    assert len(calls) == 1 and res.pages_ok == 0
    assert "certificate was not trusted" in res.issues[0][2]


NOW = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)


def q(ccy="USD", buy="1525", sell="1530", ts=NOW, src="ABOKI_FOREX"):
    return pr.Quote(src, ccy, Decimal(buy) if buy else None, Decimal(sell) if sell else None, ts, "u")


def test_validate_good_quote():
    ok, msgs = pr.validate_quote(q(), Decimal("1396.99"), NOW)
    assert ok and not [m for s, m in msgs if s != "info"]


def test_validate_rejects_buy_above_sell():
    ok, _ = pr.validate_quote(q(buy="1540", sell="1530"), Decimal("1396.99"), NOW)
    assert not ok


def test_validate_rejects_far_from_cbn():
    # a CFA quote left per 1,000 (2,350) against a CBN rate of 2.28 per 1
    ok, msgs = pr.validate_quote(q("XOF", "2300", "2350"), Decimal("2.28"), NOW)
    assert not ok and "reading error" in msgs[-1][1]


def test_validate_wide_spread_warns_and_extreme_rejects():
    ok, msgs = pr.validate_quote(q("CAD", "900", "1050"), Decimal("967.64"), NOW)   # 14.3%
    assert ok and any(s == "warning" and "spread" in m for s, m in msgs)
    ok, _ = pr.validate_quote(q("CAD", "800", "1050"), Decimal("967.64"), NOW)      # 23.8%
    assert not ok


def test_validate_stale_is_rejected():
    ok, msgs = pr.validate_quote(q(ts=NOW - timedelta(days=5)), Decimal("1396.99"), NOW)
    assert not ok and any("too old" in m for _, m in msgs)


def test_cross_check_uses_mid_points():
    mon = pr.Quote("MONIERATE", "USD", None, None, NOW, "u", mid=Decimal("1650"))
    issues = pr.cross_check([q(), mon])
    assert len(issues) == 1 and "disagree" in issues[0][2]
    mon.mid = Decimal("1528")
    assert pr.cross_check([q(), mon]) == []


def test_mid_only_quote_is_validated_against_cbn():
    mon = pr.Quote("MONIERATE", "USD", None, None, NOW, "u", mid=Decimal("1492"))
    assert pr.validate_quote(mon, Decimal("1381"), NOW)[0]
    mon.mid = Decimal("149200")
    assert not pr.validate_quote(mon, Decimal("1381"), NOW)[0]
