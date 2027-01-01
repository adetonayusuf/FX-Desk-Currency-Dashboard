#!/usr/bin/env python3
"""
Adds the tables introduced in version 2 to the Power BI semantic model (TMDL):
FX Payables, FX Range, Alerts and NFEM Monthly, plus Bids[row_key].

    python powerbi/build_model_tables.py "powerbi/NGN FX Dashboard.SemanticModel"

Safe to run again: tables that are already in the model are left unchanged.
"""

from __future__ import annotations

import sys
import uuid
from pathlib import Path

NS = uuid.UUID("5f0b8a52-6a0e-4b0f-9d0a-0f4b7c1f2a10")
RATE, MONEY, PCT, INT, DATE = "#,##0.00##", "#,##0", "0.00%", "0", "dd mmm yyyy"

# column: (name, TMDL type, format)
S = lambda *n: [(x, "string", None) for x in n]                       # noqa: E731
N = lambda f, *n: [(x, "double", f) for x in n]                       # noqa: E731
I = lambda *n: [(x, "int64", INT) for x in n]                         # noqa: E731,E741
D = lambda *n: [(x, "dateTime", DATE) for x in n]                     # noqa: E731

TABLES = {
    "FX Payables": ("v_fx_payable", S("row_key", "supplier_name", "invoice_number", "form_m_number", "currency")
                    + N(MONEY, "amount", "amount_covered", "amount_open") + D("due_date") + I("days_to_due")
                    + S("due_bucket") + I("trading_days_to_due") + N(RATE, "budget_rate") + D("cbn_rate_date")
                    + N(RATE, "official_rate", "street_rate", "adverse_rate")
                    + N(MONEY, "cost_official_ngn", "cost_street_ngn", "cost_budget_ngn", "over_budget_ngn",
                        "cost_adverse_ngn", "extra_if_adverse_ngn") + S("notes")
                    + N(MONEY, "amount_bought", "amount_on_bid", "amount_to_bid") + N(RATE, "avg_rate_paid", "usual_margin")
                    + N(MONEY, "cost_bank_ngn")),
    "FX Range": ("v_fx_range", S("iso_code") + I("horizon_days", "n_moves") + D("rate_date") + N(RATE, "rate_now")
                 + N(PCT, "move_p05", "move_p95") + N(RATE, "range_low", "range_high")
                 + [("is_backtested", "boolean", None)]),
    "Alerts": ("v_alert", D("alert_date") + S("severity", "alert_code", "title", "detail")
               + [("created_wat", "dateTime", "dd mmm yyyy hh:nn")]),
    "NFEM Monthly": ("v_nfem_monthly", D("month_start") + S("year_month") + I("trading_days")
                     + N(RATE, "open_rate", "close_rate", "high_rate", "low_rate", "avg_rate")
                     + N(MONEY, "turnover_usd") + N(PCT, "naira_mom_pct")),
}


# Worked out inside Power BI, so no database change is needed for them.
#   Currency  the six currencies, for the buttons on the Summary page
#   Outlook   one line per day for the Summary chart: the last 120 days, then 20 trading days of likely
#             range (weekends skipped), your executed bids and the due dates of invoices not fully bought
CALC_TABLES = {
    "Currency": ([("iso_code", "string", None), ("currency_name", "string", None), ("sort_order", "int64", "0")], """
DATATABLE ( "iso_code", STRING, "currency_name", STRING, "sort_order", INTEGER,
    { { "USD", "US dollar", 1 }, { "GBP", "Pound sterling", 2 }, { "EUR", "Euro", 3 },
      { "CNY", "Chinese yuan (RMB)", 4 }, { "XOF", "West African CFA franc", 5 }, { "CAD", "Canadian dollar", 6 } } )"""),
    "Outlook": ([("iso_code", "string", None), ("chart_date", "dateTime", "d mmm yyyy")]
                + [(x, "double", "#,##0.00##") for x in ("official", "street", "range_low", "range_high", "bid_rate", "due_amount")], """
VAR _last = MAX ( 'CCY Daily'[rate_date] )
VAR _hist =
    SELECTCOLUMNS (
        FILTER ( 'CCY Daily', 'CCY Daily'[rate_date] >= _last - 120 ),
        "iso_code", 'CCY Daily'[iso_code],
        "chart_date", 'CCY Daily'[rate_date],
        "official", IF ( 'CCY Daily'[cbn_rate_date] = 'CCY Daily'[rate_date], 'CCY Daily'[cbn_selling] ),
        "street", 'CCY Daily'[par_sell_min],
        "range_low", BLANK (), "range_high", BLANK (), "bid_rate", BLANK (), "due_amount", BLANK () )
VAR _ahead =
    SELECTCOLUMNS (
        FILTER ( 'FX Range', 'FX Range'[horizon_days] <= 20 ),
        "iso_code", 'FX Range'[iso_code],
        "chart_date", 'FX Range'[rate_date] + 'FX Range'[horizon_days]
            + 2 * INT ( ( WEEKDAY ( 'FX Range'[rate_date], 2 ) + 'FX Range'[horizon_days] - 1 ) / 5 ),
        "official", BLANK (), "street", BLANK (),
        "range_low", 'FX Range'[range_low], "range_high", 'FX Range'[range_high], "bid_rate", BLANK (), "due_amount", BLANK () )
VAR _today =
    SELECTCOLUMNS (
        FILTER ( 'FX Range', 'FX Range'[horizon_days] = 1 ),
        "iso_code", 'FX Range'[iso_code], "chart_date", 'FX Range'[rate_date], "official", BLANK (), "street", BLANK (),
        "range_low", 'FX Range'[rate_now], "range_high", 'FX Range'[rate_now], "bid_rate", BLANK (), "due_amount", BLANK () )
VAR _bids =
    SELECTCOLUMNS (
        FILTER ( Bids, Bids[bid_date] >= _last - 120 && NOT ISBLANK ( Bids[executed_rate] ) ),
        "iso_code", Bids[currency], "chart_date", Bids[bid_date], "official", BLANK (), "street", BLANK (),
        "range_low", BLANK (), "range_high", BLANK (), "bid_rate", Bids[executed_rate], "due_amount", BLANK () )
VAR _due =
    SELECTCOLUMNS (
        FILTER ( 'FX Payables', 'FX Payables'[amount_open] > 0 && 'FX Payables'[due_date] >= _last && 'FX Payables'[due_date] <= _last + 28 ),
        "iso_code", 'FX Payables'[currency], "chart_date", 'FX Payables'[due_date], "official", BLANK (), "street", BLANK (),
        "range_low", BLANK (), "range_high", BLANK (), "bid_rate", BLANK (), "due_amount", 'FX Payables'[amount_open] )
RETURN UNION ( _hist, _ahead, _today, _bids, _due )"""),
}
RELATIONS = [("rel_ccydaily_currency", "'CCY Daily'.iso_code", "Currency.iso_code"),
             ("rel_outlook_currency", "Outlook.iso_code", "Currency.iso_code")]


def calc_table_tmdl(name: str, columns, dax: str) -> str:
    out = [f"table {name}", f"\tlineageTag: {tag(name)}", ""]
    for col, dtype, fmt in columns:
        out += [f"\tcolumn {col}"] + ([f"\t\tformatString: {fmt}"] if fmt else [])
        out += [f"\t\tlineageTag: {tag(name, col)}", "\t\tsummarizeBy: none", "\t\tisNameInferred", f"\t\tsourceColumn: [{col}]"]
        if name == "Currency" and col == "iso_code":
            out += ["\t\tsortByColumn: sort_order"]
        out += ["", "\t\tannotation SummarizationSetBy = User", ""]
    out += [f"\tpartition {name} = calculated", "\t\tmode: import", "\t\tsource ="]
    out += ["\t\t\t\t" + ln for ln in dax.strip().splitlines()]
    return "\r\n".join(out + ["", ""])


def tag(*parts: str) -> str:
    return str(uuid.uuid5(NS, "|".join(parts)))


def column(table: str, name: str, dtype: str, fmt: str | None) -> list[str]:
    out = [f"\tcolumn {name}", f"\t\tdataType: {dtype}"]
    if dtype == "boolean":
        fmt = '"""TRUE"";""TRUE"";""FALSE"""'
    if fmt:
        out.append(f"\t\tformatString: {fmt}")
    out += [f"\t\tlineageTag: {tag(table, name)}", "\t\tsummarizeBy: none", f"\t\tsourceColumn: {name}", "",
            "\t\tannotation SummarizationSetBy = User", ""]
    if dtype == "dateTime" and fmt == DATE:
        out += ["\t\tannotation UnderlyingDateTimeDataType = Date", ""]
    return out


def table_tmdl(name: str, view: str, columns) -> str:
    out = [f"table '{name}'" if " " in name else f"table {name}", f"\tlineageTag: {tag(name)}", ""]
    for c in columns:
        out += column(name, *c)
    q = f"'{name}'" if " " in name else name
    out += [f"\tpartition {q} = m", "\t\tmode: import", "\t\tsource =", "\t\t\t\tlet",
            '\t\t\t\t    Source = PostgreSQL.Database("localhost", "ngn_fx"),',
            f'\t\t\t\t    Nav = Source{{[Schema="gold",Item="{view}"]}}[Data]', "\t\t\t\tin", "\t\t\t\t    Nav", "",
            "\tannotation PBI_NavigationStepName = Navigation", "", "\tannotation PBI_ResultType = Table", ""]
    return "\r\n".join(out) + "\r\n"


def read(p: Path) -> str:
    return p.open(encoding="utf-8", newline="").read()


def write(p: Path, s: str) -> None:
    with p.open("w", encoding="utf-8", newline="") as f:
        f.write(s)


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    d = Path(sys.argv[1]) / "definition"
    model = read(d / "model.tmdl")
    added = []
    for name, (view, cols) in TABLES.items():
        q = f"'{name}'" if " " in name else name
        path = d / "tables" / f"{name}.tmdl"
        if not path.exists():
            write(path, table_tmdl(name, view, cols))
            added.append(name)
        else:                                   # columns added since the table was first written
            text, new = read(path), []
            for cdef in cols:
                if f"\tcolumn {cdef[0]}\r\n" not in text:
                    new += column(name, *cdef)
                    added.append(f"{name}[{cdef[0]}]")
            if new:
                write(path, text.replace(f"\tpartition {q} = m\r\n", "\r\n".join(new) + f"\r\n\tpartition {q} = m\r\n", 1))
        if f"ref table {q}\r\n" not in model:
            model = model.replace("\r\nref cultureInfo", f"ref table {q}\r\n\r\nref cultureInfo", 1)
        if f'"{name}"' not in model:
            model = model.replace(',"Date"]', f',"{name}","Date"]', 1)
    for name, (cols, dax) in CALC_TABLES.items():
        path = d / "tables" / f"{name}.tmdl"
        text = calc_table_tmdl(name, cols, dax)
        if not path.exists():
            write(path, text)
            added.append(name)
        if f"ref table {name}\r\n" not in model:
            model = model.replace("\r\nref cultureInfo", f"ref table {name}\r\n\r\nref cultureInfo", 1)
    rel = read(d / "relationships.tmdl")
    for key, many, one in RELATIONS:
        if key not in rel and f"fromColumn: {many}\r\n" not in rel:
            rel = rel.rstrip("\r\n") + f"\r\n\r\nrelationship {key}\r\n\tfromColumn: {many}\r\n\ttoColumn: {one}\r\n\r\n"
            added.append(key)
    write(d / "relationships.tmdl", rel)
    write(d / "model.tmdl", model)
    bids = read(d / "tables" / "Bids.tmdl")
    if "column row_key" not in bids:
        bids = bids.replace("\tpartition Bids = m\r\n",
                            "\r\n".join(column("Bids", "row_key", "string", None)) + "\r\n\tpartition Bids = m\r\n", 1)
        write(d / "tables" / "Bids.tmdl", bids)
        added.append("Bids[row_key]")
    if "column linked_payable" not in bids:
        bids = bids.replace("\tpartition Bids = m\r\n",
                            "\r\n".join(column("Bids", "linked_payable", "string", None)) + "\r\n\tpartition Bids = m\r\n", 1)
        write(d / "tables" / "Bids.tmdl", bids)
        added.append("Bids[linked_payable]")
    print("Added: " + (", ".join(added) or "nothing (already up to date)"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
