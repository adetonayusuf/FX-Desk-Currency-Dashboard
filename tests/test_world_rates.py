"""The reference rates behind the app's "I pay in" choice."""
import importlib.util
import json
import os
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Reply:
    status_code = 200
    text = ""

    def json(self):
        return {"rates": {"2026-12-30": {"USD": 1.0597, "GBP": 0.83448}, "2026-12-31": {"USD": 1.0585}}}


class Session:
    def __init__(self):
        self.calls = []

    def get(self, url, params=None, timeout=None):
        self.calls.append(params)
        return Reply()


def test_several_quotes_come_from_one_request_and_gaps_stay_gaps():
    g, s = load("gri", "ingest/global_rates_ingest.py"), Session()
    got = g.fetch(s, "EUR", ["USD", "GBP"], date(2026, 12, 30), date(2026, 12, 31))
    assert s.calls == [{"from": "EUR", "to": "USD,GBP"}]
    assert got["USD"][date(2026, 12, 31)] == Decimal("1.0585")
    assert list(got["GBP"]) == [date(2026, 12, 30)]


def test_default_pairs_keep_the_cad_cross():
    g = load("gri", "ingest/global_rates_ingest.py")
    assert "USD:CAD" in g.DEFAULT_PAIRS and "EUR:JPY" in g.DEFAULT_PAIRS


@pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="needs TEST_DATABASE_URL")
def test_world_keeps_only_days_with_every_currency():
    import psycopg

    b = load("bd", "pipeline/build_dashboard.py")
    with psycopg.connect(os.environ["TEST_DATABASE_URL"]) as conn, conn.cursor() as cur:
        cur.execute("delete from silver.global_fx_rate where base_ccy = 'EUR'")
        first = date(2026, 1, 1)
        for i in range(90):
            for q, r in (("USD", 1.05), ("GBP", 0.83)):
                if not (q == "GBP" and i == 10):
                    cur.execute("insert into silver.global_fx_rate (rate_date, base_ccy, quote_ccy, rate, source_code) values (%s,'EUR',%s,%s,'ECB_REF')",
                                (first + timedelta(i), q, r))
        w = b.world(cur)
        assert len(w["dates"]) == 89 and first + timedelta(10) not in w["dates"]
        assert len(w["per_eur"]["USD"]) == 89
        json.dumps(w, default=str)
        cur.execute("delete from silver.global_fx_rate where base_ccy = 'EUR' and rate_date > %s", (first + timedelta(30),))
        assert b.world(cur) is None
        conn.rollback()
