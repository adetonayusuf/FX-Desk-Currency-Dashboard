"""Tests for ingest/load_inputs.py: reading and checking the inputs workbook."""

from datetime import date, datetime, time
from decimal import Decimal

import load_inputs as li
import pytest
from openpyxl import load_workbook

TODAY = date(2026, 12, 31)


@pytest.fixture
def book(tmp_path):
    path = tmp_path / "in.xlsx"
    li.create_workbook(path)
    return load_workbook(path)


def fill(ws, *rows):
    for r, values in enumerate(rows, start=2):
        for c, v in enumerate(values, start=1):
            ws.cell(r, c, v)
    return ws


def test_blank_workbook_reads_as_empty(book):
    for sheet in li.SHEETS:
        assert li.read_sheet(book[sheet], sheet, TODAY) == ([], [], set())


def test_payable_types_and_defaults(book):
    ws = fill(book["Payables"], ["P1", "Chem Co", 2201.0, "rmb", "250,000", None, datetime(2027, 1, 8), 1390])
    rows, problems, _ = li.read_sheet(ws, "Payables", TODAY)
    assert problems == []
    r = rows[0]
    assert (r["invoice_number"], r["currency"], r["amount"], r["due_date"], r["status"]) == (
        "2201", "CNY", Decimal("250000"), date(2027, 1, 8), "open")


def test_text_dates_are_day_first(book):
    ws = fill(book["Payables"], ["P1", "A", "1", "USD", 10, 0, "03/02/2027"])
    assert li.read_sheet(ws, "Payables", TODAY)[0][0]["due_date"] == date(2027, 2, 3)


def test_problems_name_the_row_and_keep_the_key(book):
    ws = fill(book["Payables"],
              ["P1", "A", "1", "USD", "abc", 0, date(2027, 1, 1)],
              ["P2", "A", "1", "USD", 10, 20, date(2027, 1, 1)],
              ["P3", "A", "1", "USD", 10, 0, date(2027, 1, 1)],
              ["P3", "A", "1", "USD", 10, 0, date(2027, 1, 1)])
    rows, problems, bad = li.read_sheet(ws, "Payables", TODAY)
    assert [r["row_key"] for r in rows] == ["P3"]
    assert problems[0] == "Payables row 2: Amount: 'abc' is not a number"
    assert "Already covered" in problems[1] and "used twice" in problems[2]
    assert {"P1", "P2"} <= bad


def test_renamed_heading_loads_nothing(book):
    ws = book["Payables"]
    ws.cell(1, 5, "Value")
    rows, problems, _ = li.read_sheet(ws, "Payables", TODAY)
    assert rows == [] and "column(s) missing: Amount" in problems[0]


def test_bid_rules(book):
    ws = fill(book["Bids"],
              ["B1", date(2026, 12, 10), "Bank", None, 100, 1400, 120],
              ["B2", date(2026, 12, 10), "Bank", None, 100, 1400, 50, 1401, 0, date(2026, 12, 1)],
              ["B3", date(2026, 12, 10), "Bank", None, 100])
    rows, problems, _ = li.read_sheet(ws, "Bids", TODAY)
    assert [r["row_key"] for r in rows] == ["B3"] and rows[0]["status"] == "pending"
    assert len(problems) == 2


def test_quote_rules(book):
    ws = fill(book["Quotes"],
              [date(2026, 12, 31), "10:15", "manual bdc", "USD", 1490, 1502],
              [date(2026, 12, 31), None, "VERTO", "USD", 1510, 1502],
              [date(2027, 1, 5), None, "VERTO", "USD", 1500, 1502])
    rows, problems, _ = li.read_sheet(ws, "Quotes", TODAY)
    assert rows[0]["time"] == time(10, 15) and rows[0]["source_code"] == "MANUAL_BDC"
    assert "swapped" in problems[0] and "future" in problems[1]


def test_older_workbook_gains_the_new_parts_and_keeps_its_data(tmp_path, monkeypatch):
    monkeypatch.setattr(li, "ROOT", tmp_path)
    path = tmp_path / "in.xlsx"
    li.create_workbook(path)
    wb = load_workbook(path)
    del wb["Rate alerts"]
    ws = wb["Bids"]
    ws.delete_cols(len(li.SHEETS["Bids"]))
    fill(ws, ["B1", date(2026, 12, 10), "Bank", "USD", 100])
    fill(wb["Payables"], ["P1", "A", "1", "USD", 10, 0, date(2027, 1, 1)])
    wb.save(path)
    assert li.read_sheet(load_workbook(path)["Bids"], "Bids", TODAY)[1] == []       # the column is optional
    assert li.add_missing_sheets(path) == ["Rate alerts", "Bids column 'Payable ref'"]
    wb = load_workbook(path)
    assert wb["Payables"]["A2"].value == "P1" and wb["Bids"]["A2"].value == "B1"
    assert wb["Bids"].cell(1, len(li.SHEETS["Bids"])).value == "Payable ref"
    assert li.add_missing_sheets(path) == [] and list((tmp_path / "backups").glob("*.xlsx"))


def test_missing_or_emptied_workbook_never_wipes_the_data(tmp_path):
    """Runs the real loader against a throwaway database."""
    import os
    import subprocess
    import sys
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL not set")
    import psycopg
    from pathlib import Path
    root = Path(li.__file__).resolve().parent.parent
    path = tmp_path / "in.xlsx"

    def run():
        return subprocess.run([sys.executable, "-B", str(root / "ingest" / "load_inputs.py"), "--file", str(path)],
                              env={**os.environ, "DATABASE_URL": url}, capture_output=True, text=True)

    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute((root / "sql" / "schema.sql").read_text(encoding="utf-8"))
        count = lambda: conn.execute("select count(*) from ops.fx_payable").fetchone()[0]      # noqa: E731
        try:
            li.create_workbook(path)
            wb = load_workbook(path)
            fill(wb["Payables"], *[[f"P{i}", "A", str(i), "USD", 10, 0, date(2027, 1, 1)] for i in range(3)])
            wb.save(path)
            assert run().returncode == 0 and count() == 3
            path.unlink()
            assert run().returncode == 1 and count() == 3 and not path.exists()
            li.create_workbook(path)
            assert run().returncode == 0 and count() == 3
        finally:
            conn.execute("delete from ops.fx_payable; delete from ops.data_quality_issue; delete from ops.pipeline_run")
