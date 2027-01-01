#!/usr/bin/env python3
"""
Load your own inputs from data/manual/NGN FX Inputs.xlsx:

    Payables  supplier invoices still to be paid in foreign currency
    Bids      your FX bids through commercial banks
    Quotes    rates you were quoted (own BDC, bank, Verto, any other source)
    Rate alerts   rates you want to be told about

The workbook is the master copy: each run makes the database match it. Change a
row and the change is loaded; delete a row and it is removed. A row with a
problem is reported (alert, dashboard and log); for Payables and Bids its previous
version, if any, is kept. Rows added to the database another way are never touched.
If the workbook is missing, or a sheet that held several rows is suddenly empty,
nothing is removed.

    python ingest/load_inputs.py
    python ingest/load_inputs.py --create     # write a blank workbook if missing

Exit codes: 0 loaded (warnings allowed), 1 errors, 2 configuration error.
"""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import ROOT, WAT, connect, setup_logging  # noqa: E402

PIPELINE_NAME = "inputs"
WORKBOOK = ROOT / "data" / "manual" / "NGN FX Inputs.xlsx"
CURRENCIES = ["USD", "GBP", "EUR", "CNY", "XOF", "CAD"]
QUOTE_SOURCES = ["MANUAL_BDC", "BANK_QUOTE", "VERTO", "FMDQ", "NAIRAMETRICS", "NGNRATES"]
BID_STATUS = ["pending", "allocated", "partial", "rejected", "cancelled"]
PAY_STATUS = ["open", "paid", "cancelled"]
MARKETS = ["official", "street"]
DIRECTIONS = ["below", "above"]
YES_NO = ["yes", "no"]
MAX_BELOW, MAX_ABOVE = Decimal("0.25"), Decimal("0.60")      # a quote against the official rate
ALIASES = {"CFA": "XOF", "RMB": "CNY", "YUAN": "CNY", "POUND": "GBP", "POUNDS": "GBP", "EURO": "EUR", "DOLLAR": "USD"}

# header text -> (field, type, required)
SHEETS = {
    "Payables": [
        ("Ref", "row_key", "text", True), ("Supplier", "supplier_name", "text", True),
        ("Invoice no", "invoice_number", "text", False), ("Currency", "currency", "ccy", True),
        ("Amount", "amount", "money", True), ("Already covered", "amount_covered", "money0", False),
        ("Due date", "due_date", "date", True), ("Budget rate", "budget_rate", "money", False),
        ("Form M no", "form_m_number", "text", False), ("Status", "status", "pay_status", False),
        ("Notes", "notes", "text", False),
    ],
    "Bids": [
        ("Ref", "row_key", "text", True), ("Bid date", "bid_date", "date", True),
        ("Bank", "bank_name", "text", True), ("Currency", "currency", "ccy", False),
        ("Amount requested", "amount_requested", "money", True), ("Bid rate", "bid_rate", "money", False),
        ("Amount allocated", "amount_allocated", "money0", False), ("Executed rate", "executed_rate", "money", False),
        ("Bank charges (NGN)", "bank_charges_ngn", "money0", False), ("Settlement date", "settlement_date", "date", False),
        ("Status", "status", "bid_status", False), ("Supplier", "supplier_name", "text", False),
        ("Invoice no", "invoice_number", "text", False), ("Form M no", "form_m_number", "text", False),
        ("ECD ref", "ecd_reference", "text", False), ("Notes", "notes", "text", False),
        ("Payable ref", "payable_ref", "text", False),
    ],
    "Quotes": [
        ("Date", "rate_date", "date", True), ("Time", "time", "time", False),
        ("Source", "source_code", "source", True), ("Currency", "currency", "ccy", True),
        ("Buy (they pay you)", "buy", "money", False), ("Sell (you pay them)", "sell", "money", False),
        ("Location", "location", "text", False), ("Notes", "notes", "text", False),
    ],
    "Rate alerts": [
        ("Ref", "row_key", "text", True), ("Currency", "currency", "ccy", True),
        ("Market", "market", "market", False), ("Tell me when it goes", "direction", "direction", True),
        ("Rate", "target_rate", "money", True), ("Active", "is_active", "yes_no", False),
        ("Notes", "notes", "text", False),
    ],
}
CHOICES = {"pay_status": PAY_STATUS, "bid_status": BID_STATUS, "market": MARKETS, "direction": DIRECTIONS, "yes_no": YES_NO}

log = logging.getLogger(PIPELINE_NAME)


# ------------------------------------------------------------------ converting
def convert(value, kind: str):
    """Convert one cell. Raises ValueError with a message a person can act on."""
    if isinstance(value, str):
        value = value.strip()
    if value in (None, ""):
        return {"pay_status": "open", "bid_status": "pending", "market": "official", "yes_no": "yes"}.get(kind)
    if kind == "text":
        if isinstance(value, float) and value.is_integer():
            value = int(value)          # invoice numbers typed as numbers
        return str(value)
    if kind == "ccy":
        v = str(value).upper()
        v = ALIASES.get(v, v)
        if v not in CURRENCIES:
            raise ValueError(f"currency '{value}' is not one of {', '.join(CURRENCIES)}")
        return v
    if kind in ("money", "money0"):
        try:
            v = Decimal(str(value).replace(",", "").replace("₦", "").replace("$", "").strip())
        except InvalidOperation:
            raise ValueError(f"'{value}' is not a number") from None
        if v < 0 or (kind == "money" and v == 0):
            raise ValueError(f"{value} must be {'zero or more' if kind == 'money0' else 'more than zero'}")
        return v
    if kind == "date":
        if isinstance(value, datetime):
            return value.date()
        if isinstance(value, date):
            return value
        for f in ("%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y", "%d %b %Y", "%d-%b-%Y", "%d/%m/%y", "%d-%b-%y"):
            try:
                return datetime.strptime(str(value), f).date()
            except ValueError:
                continue
        raise ValueError(f"date '{value}' not understood (use 31/12/2026)")
    if kind == "time":
        if isinstance(value, datetime):
            return value.time()
        if isinstance(value, time):
            return value
        for f in ("%H:%M", "%H:%M:%S", "%I:%M %p", "%I:%M%p"):
            try:
                return datetime.strptime(str(value).upper(), f).time()
            except ValueError:
                continue
        raise ValueError(f"time '{value}' not understood (use 09:30)")
    if kind == "source":
        v = str(value).upper().replace(" ", "_")
        if v not in QUOTE_SOURCES:
            raise ValueError(f"source '{value}' is not one of {', '.join(QUOTE_SOURCES)}")
        return v
    allowed = CHOICES[kind]
    v = str(value).lower()
    if v not in allowed:
        raise ValueError(f"'{value}' is not one of {', '.join(allowed)}")
    return v


def check_row(sheet: str, r: dict, today: date) -> None:
    if sheet == "Payables" and (r["amount_covered"] or 0) > r["amount"]:
        raise ValueError("Already covered is more than Amount")
    if sheet == "Bids":
        if r["settlement_date"] and r["settlement_date"] < r["bid_date"]:
            raise ValueError("Settlement date is before Bid date")
        if (r["amount_allocated"] or 0) > r["amount_requested"]:
            raise ValueError("Amount allocated is more than Amount requested")
        if r["bid_date"] > today:
            raise ValueError("Bid date is in the future")
    if sheet == "Quotes":
        if r["buy"] is None and r["sell"] is None:
            raise ValueError("needs a buy rate, a sell rate, or both")
        if r["buy"] and r["sell"] and r["buy"] > r["sell"]:
            raise ValueError("Buy is above Sell - the two columns look swapped")
        if r["rate_date"] > today:
            raise ValueError("Date is in the future")


def read_sheet(ws, sheet: str, today: date) -> tuple[list[dict], list[str], set[str]]:
    """Return (good rows, problems, keys of rows that had problems)."""
    spec = SHEETS[sheet]
    rows_iter = ws.iter_rows(values_only=True)
    header = None
    header_no = 0
    for header_no, raw in enumerate(rows_iter, start=1):
        cells = [str(c).strip().rstrip("*").strip().lower() if c is not None else "" for c in raw]
        if spec[0][0].lower() in cells and spec[1][0].lower() in cells:
            header = cells
            break
        if header_no >= 15:
            break
    if header is None:
        return [], [f"{sheet}: heading row not found - nothing loaded from this sheet"], set()
    idx = {}
    missing = []
    for title, name, _, required in spec:
        if title.lower() in header:
            idx[name] = header.index(title.lower())
        elif required:
            missing.append(title)
    if missing:
        return [], [f"{sheet}: column(s) missing: {', '.join(missing)}"], set()

    good, problems, bad_keys, seen = [], [], set(), set()
    for n, raw in enumerate(rows_iter, start=header_no + 1):
        if all(c is None or str(c).strip() == "" for c in raw):
            continue
        rec = {}
        try:
            key_val = raw[idx["row_key"]] if "row_key" in idx else None
            for title, name, kind, required in spec:
                val = raw[idx[name]] if name in idx and idx[name] < len(raw) else None
                try:
                    rec[name] = convert(val, kind)
                except ValueError as exc:
                    raise ValueError(f"{title}: {exc}") from None
                if required and rec[name] is None:
                    raise ValueError(f"{title} is empty")
            check_row(sheet, rec, today)
            if "row_key" in rec:
                if rec["row_key"] in seen:
                    raise ValueError(f"Ref '{rec['row_key']}' is used twice")
                seen.add(rec["row_key"])
            good.append(rec)
        except ValueError as exc:
            problems.append(f"{sheet} row {n}: {exc}")
            if key_val not in (None, ""):
                bad_keys.add(str(convert(key_val, "text")))
    return good, problems, bad_keys


# ------------------------------------------------------------------ database
def sync_keyed(cur, table: str, rows: list[dict], fields: list[str], keep: set[str], defaults: dict) -> tuple[int, int]:
    changed = 0
    for r in rows:
        vals = {f: (r[f] if r[f] is not None else defaults.get(f)) for f in fields}
        updates = [f for f in fields if f != "row_key"]
        cur.execute(
            f"""insert into {table} as t ({', '.join(fields)}) values ({', '.join(['%s'] * len(fields))})
                on conflict (row_key) do update set {', '.join(f'{f} = excluded.{f}' for f in updates)}, updated_at = now()
                where ({', '.join('t.' + f for f in updates)}) is distinct from
                      ({', '.join('excluded.' + f for f in updates)})""",
            [vals[f] for f in fields])
        changed += cur.rowcount
    keys = [r["row_key"] for r in rows] + sorted(keep)
    cur.execute(f"delete from {table} where row_key is not null and not (row_key = any(%s))", (keys,))
    return changed, cur.rowcount


def sync_quotes(cur, rows: list[dict]) -> tuple[int, int]:
    cur.execute("delete from silver.fx_rate_observation where entered_by = 'workbook'")
    removed = cur.rowcount
    n = 0
    for r in rows:
        observed = datetime.combine(r["rate_date"], r["time"] or time(9, 0), tzinfo=WAT)
        for side in ("buy", "sell"):
            if r[side] is None:
                continue
            cur.execute(
                """insert into silver.fx_rate_observation
                       (rate_date, observed_at, source_code, base_ccy, quote_ccy, rate_type, rate, location, entered_by, notes)
                   values (%s, %s, %s, %s, 'NGN', %s, %s, %s, 'workbook', %s)
                   on conflict (source_code, base_ccy, quote_ccy, rate_date, observed_at, rate_type, location)
                   do update set rate = excluded.rate, notes = excluded.notes, entered_by = 'workbook', loaded_at = now()""",
                (r["rate_date"], observed, r["source_code"], r["currency"], side, r[side], r["location"] or "", r["notes"]))
            n += 1
    return max(n - removed, 0), max(removed - n, 0)


# ------------------------------------------------------------------ blank workbook
# guidance added after the first version; older workbooks get these lines too
NEW_GUIDE = [
    ("Payable ref (Bids)", "The Ref of the invoice the bid is for. What the bank allocates is then taken off that invoice for you. If you leave it "
                           "blank, the bid is matched by supplier, invoice number and currency."),
    ("Already covered", "Only currency you got for this invoice from somewhere else. Do not repeat what is on the Bids sheet."),
    ("Rate alerts", "Rates you want to be told about, e.g. official USD below 1,350. You are told once each time the rate crosses the line."),
]


def add_input_sheet(wb, sheet: str) -> None:
    """Add one blank, formatted input sheet with drop-down lists."""
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.datavalidation import DataValidation

    ink, head, last = "1F2933", PatternFill("solid", fgColor="E4ECF5"), 1000
    spec = SHEETS[sheet]
    widths = {"text": 18, "ccy": 10, "money": 16, "money0": 18, "date": 14, "time": 9, "source": 16,
              "pay_status": 12, "bid_status": 12, "market": 12, "direction": 22, "yes_no": 9}
    lists = {"ccy": CURRENCIES, "source": QUOTE_SOURCES, **CHOICES}
    ws = wb.create_sheet(sheet)
    ws.freeze_panes = "C2"
    ws.row_dimensions[1].height = 32
    for i, (title, name, kind, required) in enumerate(spec, start=1):
        col = get_column_letter(i)
        c = ws.cell(1, i, title + (" *" if required else ""))
        c.font = Font(name="Segoe UI", size=11, bold=True, color=ink)
        c.fill = head
        c.alignment = Alignment(wrap_text=True, vertical="center",
                                horizontal="right" if kind.startswith("money") else "left")
        ws.column_dimensions[col].width = 34 if name in ("notes", "supplier_name") else widths[kind]
        fmt = {"money": "#,##0.00##", "money0": "#,##0.00", "date": "dd/mm/yyyy", "time": "hh:mm"}.get(kind)
        if fmt:
            for row in range(2, last + 1):
                ws.cell(row, i).number_format = fmt
        if kind in lists:
            dv = DataValidation(type="list", formula1='"' + ",".join(lists[kind]) + '"', allow_blank=True)
            dv.error, dv.errorTitle = "Choose a value from the list.", title
            ws.add_data_validation(dv)
            dv.add(f"{col}2:{col}{last}")
        elif kind == "date":
            dv = DataValidation(type="date", operator="greaterThan", formula1="DATE(2015,1,1)", allow_blank=True)
            dv.error, dv.errorTitle = "Enter a date, day first: 31/12/2026.", title
            ws.add_data_validation(dv)
            dv.add(f"{col}2:{col}{last}")
        elif kind.startswith("money"):
            dv = DataValidation(type="decimal", operator="greaterThanOrEqual", formula1="0", allow_blank=True)
            dv.error, dv.errorTitle = "Enter a number, without a currency sign.", title
            ws.add_data_validation(dv)
            dv.add(f"{col}2:{col}{last}")


def add_missing_sheets(path: Path) -> list[str]:
    """Give a workbook made by an older version its new sheets and columns. What is already there is not touched."""
    from openpyxl import load_workbook
    from openpyxl.styles import Alignment, Font
    wb = load_workbook(path)
    missing = [x for x in SHEETS if x not in wb.sheetnames]
    if "Payables" not in wb.sheetnames:
        return []
    new_col = None
    if "Bids" in wb.sheetnames:
        heads = [str(c.value or "").strip().rstrip("*").strip().lower() for c in wb["Bids"][1]]
        if "bid date" in heads and "payable ref" not in heads:
            new_col = max(i for i, h in enumerate(heads, start=1) if h) + 1
    if not missing and new_col is None:
        return []
    keep = ROOT / "backups" / f"NGN FX Inputs before {date.today():%Y-%m-%d}.xlsx"
    keep.parent.mkdir(exist_ok=True)
    if not keep.exists():
        keep.write_bytes(path.read_bytes())
    for x in missing:
        add_input_sheet(wb, x)
    if new_col:
        from copy import copy
        from openpyxl.utils import get_column_letter
        ws = wb["Bids"]
        head, model = ws.cell(1, new_col, "Payable ref"), ws.cell(1, 1)
        head.font, head.fill, head.alignment = copy(model.font), copy(model.fill), copy(model.alignment)
        ws.column_dimensions[get_column_letter(new_col)].width = 18
        missing.append("Bids column 'Payable ref'")
    if "Read me" in wb.sheetnames:
        guide = wb["Read me"]
        known = {str(guide.cell(r, 1).value or "") for r in range(1, guide.max_row + 1)}
        for title, note in NEW_GUIDE:
            if title not in known:
                r = guide.max_row + 1
                for c, text in ((1, title), (2, note)):
                    cell = guide.cell(r, c, text)
                    cell.font = Font(name="Segoe UI", size=11, bold=c == 1, color="1F2933")
                    cell.alignment = Alignment(wrap_text=True, vertical="top")
    wb.save(path)
    return missing


def create_workbook(path: Path) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font

    wb = Workbook()
    ink = "1F2933"
    ws = wb.active
    ws.title = "Read me"
    ws.sheet_view.showGridLines = False
    ws.column_dimensions["A"].width = 24
    ws.column_dimensions["B"].width = 100
    lines = [
        ("NGN FX inputs", None),
        (None, "Fill in the other sheets and save. The next pipeline run loads them, or double-click 'Update now.bat' to load them straight away."),
        (None, None),
        ("Payables", "One row per supplier invoice still to be paid. The dashboard shows what each costs at today's official and street rates, "
                     "against your budget rate, and in a 1-in-20 bad case by the due date."),
        ("Bids", "One row per FX bid with a bank. The dashboard shows the margin over the NFEM rate, the fill rate and the all-in cost per dollar."),
        *NEW_GUIDE[:2],
        ("Quotes", "Rates you were actually quoted: your BDC (MANUAL_BDC), your bank (BANK_QUOTE) or VERTO. "
                   "MANUAL_BDC quotes count towards the lowest street rate."),
        (None, None),
        NEW_GUIDE[2],
        ("Ref", "Any short code you choose, used once per sheet, e.g. PAY-001 or BID-001. It is how a row is recognised when you edit it."),
        ("Columns with *", "Must be filled in."),
        ("Dates", "Day first: 31/12/2026."),
        ("Budget rate", "Naira per 1 unit of the invoice currency."),
        ("When an invoice is paid", "Change Status to paid. Delete a row only if it was entered by mistake."),
        ("Mistakes", "A row with a problem is skipped and listed on the Data Health page with its sheet and row number."),
    ]
    for i, (a, b) in enumerate(lines, start=1):
        ws.cell(i, 1, a).font = Font(name="Segoe UI", size=16 if i == 1 else 11, bold=True, color=ink)
        c = ws.cell(i, 2, b)
        c.font = Font(name="Segoe UI", size=11, color=ink)
        c.alignment = Alignment(wrap_text=True, vertical="top")
        ws.cell(i, 1).alignment = Alignment(vertical="top")
    for sheet in SHEETS:
        add_input_sheet(wb, sheet)
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)


def on_record() -> bool:
    with connect() as conn, conn.cursor() as cur:
        cur.execute("select exists (select 1 from ops.fx_payable) or exists (select 1 from ops.fx_bid where row_key is not null)")
        return cur.fetchone()[0]


def check_quotes(cur, rows: list[dict]) -> tuple[list[dict], list[str]]:
    """Leave out a quote far from the official rate (150.2 typed for 1502), with the limits used for collected quotes."""
    good, problems = [], []
    for r in rows:
        cur.execute("""select cbn_selling from gold.v_ccy_daily where iso_code = %s and cbn_selling is not null
                         and rate_date between %s and %s order by rate_date desc limit 1""",
                    (r["currency"], r["rate_date"] - timedelta(days=14), r["rate_date"]))
        ref = cur.fetchone()
        far = [r[k] for k in ("buy", "sell") if r[k] is not None and ref and not -MAX_BELOW <= r[k] / ref[0] - 1 <= MAX_ABOVE]
        if far:
            problems.append(f"Quotes: {r['currency']} {far[0]} on {r['rate_date']:%d/%m/%Y} is too far from the official rate "
                            f"{ref[0]:,.2f} and was left out. Check the figure.")
        else:
            good.append(r)
    return good, problems


def check_links(cur) -> list[str]:
    """Bids and cover that may not add up. Never changes anything."""
    out = []
    cur.execute("""select b.row_key, b.payable_ref from gold.v_fx_bid b
                    where nullif(trim(b.payable_ref), '') is not null and b.linked_payable is null order by 1""")
    out += [f"Bids {k}: Payable ref '{ref}' is not a Ref on the Payables sheet in the same currency, so it is not taken off any invoice"
            for k, ref in cur.fetchall()]
    cur.execute("select row_key, amount_covered, amount_bought, currency from gold.v_fx_payable where cover_repeats order by 1")
    out += [f"Payables {k}: Already covered ({c:,.0f}) looks like it repeats the bids linked to it ({b:,.0f} {ccy}). "
            "Counted once. Clear Already covered if it is the same money." for k, c, b, ccy in cur.fetchall()]
    return out


def main() -> int:
    p = argparse.ArgumentParser(description="Load payables, bids and quotes from the inputs workbook")
    p.add_argument("--file", type=Path, default=WORKBOOK)
    p.add_argument("--create", action="store_true", help="write a blank workbook if there is none, then exit")
    args = p.parse_args()
    setup_logging()

    if args.create:
        if args.file.exists():
            log.info("%s already exists - left as it is", args.file.name)
        else:
            create_workbook(args.file)
            log.info("Created %s", args.file)
        return 0
    missing_file = False
    if not args.file.exists():
        if on_record():
            missing_file = True          # moved or deleted: keep the data, do not start a blank one
        else:
            create_workbook(args.file)
            log.info("Created a blank %s in data/manual", args.file.name)

    from openpyxl import load_workbook

    problems: list[str] = []
    summary: list[str] = []
    wb = None
    if missing_file:
        problems.append(f"{args.file.name} is not in data/manual. Your payables and bids are kept as last loaded. Put the file back, "
                        "or copy the newest one from the backups folder.")
    try:
        added = [] if missing_file else add_missing_sheets(args.file)
        if added:
            log.info("Added to the workbook: %s", ", ".join(added))
    except OSError:
        log.info("The workbook is open in Excel - new sheets will be added next time")
    except Exception as exc:
        log.info("New sheets not added: %s", exc)
    try:
        wb = None if missing_file else load_workbook(args.file, read_only=True, data_only=True)
    except Exception as exc:
        problems.append(f"{args.file.name} could not be opened ({type(exc).__name__}). Close it in Excel and run again.")

    with connect() as conn, conn.cursor() as cur:
        cur.execute("insert into ops.pipeline_run (pipeline, mode) values (%s, 'workbook') returning run_id", (PIPELINE_NAME,))
        run_id = cur.fetchone()[0]
        conn.commit()
        changed = 0
        if wb is not None:
            today = datetime.now(WAT).date()
            for sheet in SHEETS:
                if sheet not in wb.sheetnames:
                    if sheet != "Rate alerts":
                        problems.append(f"Sheet '{sheet}' is missing from {args.file.name}")
                    continue
                rows, issues, bad = read_sheet(wb[sheet], sheet, today)
                problems += issues
                if any("heading row" in i or "column(s) missing" in i for i in issues):
                    continue            # never delete data because a heading was changed
                table = {"Payables": "ops.fx_payable", "Bids": "ops.fx_bid"}.get(sheet)
                if table and not rows and not bad:
                    cur.execute(f"select count(*) from {table} where row_key is not null")
                    held = cur.fetchone()[0]
                    if held > 1:
                        problems.append(f"{sheet}: the sheet is empty but {held} rows are on record. They are kept. "
                                        "To clear them on purpose, leave one row and delete the rest.")
                        continue
                if sheet == "Quotes":
                    rows, more = check_quotes(cur, rows)
                    problems += more
                if sheet == "Payables":
                    c, d = sync_keyed(cur, "ops.fx_payable", rows, [f for _, f, _, _ in SHEETS[sheet]], bad, {"amount_covered": 0})
                elif sheet == "Bids":
                    c, d = sync_keyed(cur, "ops.fx_bid", rows, [f for _, f, _, _ in SHEETS[sheet]], bad,
                                      {"currency": "USD", "bank_charges_ngn": 0})
                elif sheet == "Rate alerts":
                    # a changed target starts fresh, so it can be reached again
                    for t in rows:
                        cur.execute("""update ops.rate_target set hit_at = null where row_key = %s
                                       and (target_rate, direction, market, currency) is distinct from (%s, %s, %s, %s)""",
                                    (t["row_key"], t["target_rate"], t["direction"], t["market"], t["currency"]))
                    c, d = sync_keyed(cur, "ops.rate_target", rows, [f for _, f, _, _ in SHEETS[sheet]], bad, {})
                else:
                    c, d = sync_quotes(cur, rows)
                changed += c + d
                summary.append(f"{sheet} {len(rows)}")
                log.info("%s: %d row(s), %d new or changed, %d removed", sheet, len(rows), c, d)
            problems += check_links(cur)
        for msg in problems:
            log.warning(msg)
            cur.execute("""insert into ops.data_quality_issue (run_id, check_name, severity, detail)
                           values (%s, 'inputs_workbook', 'warning', %s)""", (run_id, msg[:4000]))
        status = "failed" if wb is None else ("warning" if problems else "success")
        cur.execute("""update ops.pipeline_run set finished_at = now(), status = %s, rows_inserted = %s, message = %s
                        where run_id = %s""",
                    (status, changed, f"{', '.join(summary) or 'nothing read'}; {len(problems)} problem(s)", run_id))
        conn.commit()
    log.info("Run %s finished: %s", run_id, status.upper())
    return 1 if status == "failed" else 0


if __name__ == "__main__":
    sys.exit(main())
