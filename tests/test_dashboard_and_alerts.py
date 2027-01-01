"""Tests for the figures and wording behind the dashboard and alerts."""

import json
import re
from datetime import date

import alerts
import build_dashboard as bd
import common


def test_reference_rates_use_the_last_rate_before_each_period():
    s = [(date(2025, 12, 31), 1435.7571), (date(2026, 11, 30), 1381.2885), (date(2026, 12, 24), 1397.46),
         (date(2026, 12, 29), 1390.8991), (date(2026, 12, 30), 1387.1127), (date(2026, 12, 31), 1381.51)]
    r = bd.reference_rates(s)
    assert round(r["day"], 6) == round(1387.1127 / 1381.51 - 1, 6)
    assert round(r["week"], 6) == round(1397.46 / 1381.51 - 1, 6)      # week starts Mon 28 Dec
    assert round(r["month"], 6) == round(1381.2885 / 1381.51 - 1, 6)
    assert round(r["year"], 6) == round(1435.7571 / 1381.51 - 1, 6)
    assert r["day"] > 0 > r["month"]                                    # fewer naira per dollar = stronger


def test_first_day_of_history_has_no_changes():
    assert set(bd.reference_rates([(date(2026, 1, 5), 1400.0)]).values()) == {None}


def test_headline_wording():
    usd = {"date": date(2026, 12, 31), "selling": 1381.51, "street_sell": 1505.0, "premium": 1505 / 1381.51 - 1,
           "chg": {"day": 0.0041, "week": 0.01, "month": -0.0002, "year": 0.04}}
    h = bd.headline(usd, date(2026, 12, 31))
    assert "0.41% stronger against the dollar on Thursday 31 December" in h and "0.02% weaker for the month" in h
    assert "₦123 more" in h and "8.9%" in h
    usd.update(street_sell=None, premium=None)
    assert "street" not in bd.headline(usd, date(2026, 12, 31)).lower()


def test_strength_direction():
    assert alerts.strength(0.01) == "weaker"        # more naira per dollar
    assert alerts.strength(-0.01) == "stronger"


def test_money_units():
    assert alerts.money(276_302_000) == "₦276.3m" and alerts.money(1_250_000_000) == "₦1.2bn" and alerts.money(950) == "₦950"


def test_network_errors_are_plain():
    assert "certificate" in common.explain_network_error("[SSL: CERTIFICATE_VERIFY_FAILED] self-signed")
    assert "no internet" in common.explain_network_error("NameResolutionError: getaddrinfo failed")


def test_template_is_self_contained():
    t = bd.TEMPLATE.read_text(encoding="utf-8")
    assert t.count("__DATA__") == 1
    assert not re.findall(r'(?:src|href)=["\']https?://', t)            # must work offline
    json.dumps({"x": "</script>"}).replace("</", "<\\/")
