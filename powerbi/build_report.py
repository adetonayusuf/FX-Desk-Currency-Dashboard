#!/usr/bin/env python3
"""
Writes the NGN FX report pages (PBIR format) into the Power BI project.

    python powerbi/build_report.py "powerbi/NGN FX Dashboard.Report"

Replaces every page in the report with the seven pages defined below and
registers the NGN FX theme. Close Power BI Desktop before running it, then
reopen "NGN FX Dashboard.pbip".
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sys
from pathlib import Path

VISUAL_SCHEMA = "https://developer.microsoft.com/json-schemas/fabric/item/report/definition/visualContainer/2.16.0/schema.json"
PAGE_SCHEMA = "https://developer.microsoft.com/json-schemas/fabric/item/report/definition/page/2.2.0/schema.json"
PAGES_SCHEMA = "https://developer.microsoft.com/json-schemas/fabric/item/report/definition/pagesMetadata/1.1.0/schema.json"

AVG = 1  # Power BI aggregation function codes: 0 Sum, 1 Average


def uid(*parts: str) -> str:
    return hashlib.sha1("|".join(parts).encode()).hexdigest()[:20]


def lit(value: str) -> dict:
    return {"expr": {"Literal": {"Value": value}}}


# ---------------------------------------------------------------- field helpers
def col(entity: str, prop: str) -> dict:
    return {"Column": {"Expression": {"SourceRef": {"Entity": entity}}, "Property": prop}}


def meas(prop: str) -> dict:
    return {"Measure": {"Expression": {"SourceRef": {"Entity": "_Measures"}}, "Property": prop}}


def agg(entity: str, prop: str, fn: int = AVG) -> dict:
    return {"Aggregation": {"Expression": col(entity, prop), "Function": fn}}


def proj(field: dict, display: str | None = None) -> dict:
    if "Measure" in field:
        ref = f"_Measures.{field['Measure']['Property']}"
        native = field["Measure"]["Property"]
    elif "Aggregation" in field:
        c = field["Aggregation"]["Expression"]["Column"]
        ent = c["Expression"]["SourceRef"]["Entity"]
        name = "Avg" if field["Aggregation"]["Function"] == AVG else "Sum"
        ref = f"{name}({ent}.{c['Property']})"
        native = f"Average of {c['Property']}"
    else:
        c = field["Column"]
        ref = f"{c['Expression']['SourceRef']['Entity']}.{c['Property']}"
        native = c["Property"]
    p = {"field": field, "queryRef": ref, "nativeQueryRef": native}
    if display:
        p["displayName"] = display
    return p


def m(name: str, display: str | None = None) -> dict:
    return proj(meas(name), display)


def c(entity: str, prop: str, display: str | None = None) -> dict:
    return proj(col(entity, prop), display)


def a(entity: str, prop: str, display: str | None = None) -> dict:
    return proj(agg(entity, prop), display)


def title_objects(text: str) -> dict:
    return {"title": [{"properties": {"show": lit("true"), "text": lit(f"'{text}'")}}]}


def last_n_days_filter(name: str, days: int) -> dict:
    """Visual/page filter: Date[date_key] in the last N days (relative, includes today)."""
    date_col = {"Column": {"Expression": {"SourceRef": {"Source": "d"}}, "Property": "date_key"}}
    return {
        "name": name,
        "field": col("Date", "date_key"),
        "type": "RelativeDate",
        "filter": {
            "Version": 2,
            "From": [{"Name": "d", "Entity": "Date", "Type": 0}],
            "Where": [{
                "Condition": {
                    "Between": {
                        "Expression": date_col,
                        "LowerBound": {"DateSpan": {"Expression": {"DateAdd": {
                            "Expression": {"DateAdd": {"Expression": {"Now": {}}, "Amount": 1, "TimeUnit": 0}},
                            "Amount": -days, "TimeUnit": 0}}, "TimeUnit": 0}},
                        "UpperBound": {"DateSpan": {"Expression": {"Now": {}}, "TimeUnit": 0}},
                    }
                }
            }],
        },
    }


def in_filter(name: str, entity: str, prop: str, values: list[str]) -> dict:
    return {
        "name": name,
        "field": col(entity, prop),
        "type": "Categorical",
        "filter": {
            "Version": 2,
            "From": [{"Name": "t", "Entity": entity, "Type": 0}],
            "Where": [{
                "Condition": {
                    "In": {
                        "Expressions": [{"Column": {"Expression": {"SourceRef": {"Source": "t"}}, "Property": prop}}],
                        "Values": [[{"Literal": {"Value": f"{v}L" if isinstance(v, int) else f"'{v}'"}}] for v in values],
                    }
                }
            }],
        },
    }


# ---------------------------------------------------------------- visual builders
class Page:
    def __init__(self, key: str, display: str, height: int = 1080):
        self.key = key
        self.height = height
        self.name = uid("page", key)
        self.display = display
        self.visuals: list[dict] = []
        self.filters: list[dict] = []
        self.interactions: list[dict] = []

    def _add(self, key: str, x, y, w, h, visual: dict, filters: list[dict] | None = None,
             container_objects: dict | None = None) -> None:
        z = len(self.visuals)
        v = {
            "$schema": VISUAL_SCHEMA,
            "name": uid(self.key, key),
            "position": {"x": x, "y": y, "z": z * 1000, "height": h, "width": w, "tabOrder": z * 1000},
            "visual": visual,
        }
        if container_objects:
            v["visual"]["visualContainerObjects"] = container_objects
        if filters:
            v["filterConfig"] = {"filters": filters}
        self.visuals.append(v)

    def text(self, key, x, y, w, h, text, size="22pt", bold=True, colour="#14202B"):
        style = {"fontSize": size, "color": colour}
        if bold:
            style["fontWeight"] = "bold"
        self._add(key, x, y, w, h, {
            "visualType": "textbox",
            "objects": {"general": [{"properties": {"paragraphs": [
                {"textRuns": [{"value": text, "textStyle": style}]}
            ]}}]},
            "drillFilterOtherVisuals": True,
        })

    def cards(self, key, x, y, w, h, projections, title=None, size=24, label=True, wrap=False, bold=True, colours=None, columns=None):
        """Plain figures with a small label above: no boxes."""
        d = {"id": "default"}
        value = {"fontSize": lit(f"{size}D"), "fontFamily": lit("'Segoe UI Semibold'" if bold else "'Segoe UI'"),
                 "horizontalAlignment": lit("'left'"), "textWrap": lit("true" if wrap else "false")}
        objects = {
            "value": [{"properties": value, "selector": d}],
            "label": [{"properties": {"show": lit("true" if label else "false"), "fontSize": lit("12D"), "position": lit("'aboveValue'"),
                                      "textWrap": lit("true"), "fontColor": {"solid": {"color": lit("'#566470'")}}}, "selector": d}],
            "outline": [{"properties": {"show": lit("false")}, "selector": d}],
            "layout": [{"properties": {"cellPadding": lit("12L"), "columnCount": lit(f"{columns or len(projections)}L")}}],
        }
        for ref, measure in (colours or {}).items():
            objects["value"].append({"properties": {"fontColor": {"solid": {"color": {"expr": meas(measure)}}}},
                                     "selector": {"metadata": f"_Measures.{ref}"}})
        self._add(key, x, y, w, h, {
            "visualType": "cardVisual",
            "query": {"queryState": {"Data": {"projections": projections}}},
            "objects": objects,
            "drillFilterOtherVisuals": True,
        }, container_objects=title_objects(title) if title else None)

    def line(self, key, x, y, w, h, title, category, ys, series=None, filters=None):
        qs = {"Category": {"projections": [dict(category, active=True)]}, "Y": {"projections": ys}}
        if series:
            qs["Series"] = {"projections": [series]}
        self._add(key, x, y, w, h, {
            "visualType": "lineChart",
            "query": {
                "queryState": qs,
                "sortDefinition": {"sort": [{"field": category["field"], "direction": "Ascending"}],
                                   "isDefaultSort": True},
            },
            "drillFilterOtherVisuals": True,
        }, filters=filters, container_objects=title_objects(title))

    def columns(self, key, x, y, w, h, title, category, ys, filters=None):
        self._add(key, x, y, w, h, {
            "visualType": "clusteredColumnChart",
            "query": {
                "queryState": {"Category": {"projections": [dict(category, active=True)]},
                               "Y": {"projections": ys}},
                "sortDefinition": {"sort": [{"field": category["field"], "direction": "Ascending"}],
                                   "isDefaultSort": True},
            },
            "drillFilterOtherVisuals": True,
        }, filters=filters, container_objects=title_objects(title))

    def bars(self, key, x, y, w, h, title, category, ys):
        self._add(key, x, y, w, h, {
            "visualType": "clusteredBarChart",
            "query": {"queryState": {"Category": {"projections": [dict(category, active=True)]},
                                     "Y": {"projections": ys}}},
            "drillFilterOtherVisuals": True,
        }, container_objects=title_objects(title))

    def table(self, key, x, y, w, h, title, values, sort_field=None, descending=True, filters=None):
        q = {"queryState": {"Values": {"projections": values}}}
        if sort_field:
            q["sortDefinition"] = {"sort": [{"field": sort_field,
                                             "direction": "Descending" if descending else "Ascending"}]}
        # share the full width between the columns, so no table ends in empty space
        weight = [WIDE.get(v["nativeQueryRef"], max(8, 0.8 * len(v.get("displayName") or v["nativeQueryRef"]))) for v in values]
        room = w - 44
        widths = [{"properties": {"value": lit(f"{room * k / sum(weight):.0f}D")}, "selector": {"metadata": v["queryRef"]}}
                  for k, v in zip(weight, values)]
        self._add(key, x, y, w, h, {"visualType": "tableEx", "query": q,
                                    "objects": {"total": [{"properties": {"totals": lit("false")}}],
                                                "columnHeaders": [{"properties": {"autoSizeColumnWidth": lit("false")}}],
                                                "columnWidth": widths,
                                                "columnFormatting": [
                                                    {"properties": {"alignment": lit("'Left'" if v["nativeQueryRef"] in WORDS else "'Right'"),
                                                                    "styleHeader": lit("true"), "styleValues": lit("true")},
                                                     "selector": {"metadata": v["queryRef"]}} for v in values]},
                                    "drillFilterOtherVisuals": True},
                  filters=filters, container_objects=title_objects(title))

    def matrix(self, key, x, y, w, h, title, rows, values, columns=None, sort_field=None,
               descending=False, filters=None):
        qs = {"Rows": {"projections": rows}, "Values": {"projections": values}}
        if columns:
            qs["Columns"] = {"projections": columns}
        q = {"queryState": qs}
        if sort_field:
            q["sortDefinition"] = {"sort": [{"field": sort_field,
                                             "direction": "Descending" if descending else "Ascending"}]}
        self._add(key, x, y, w, h, {
            "visualType": "pivotTable",
            "query": q,
            "objects": {"columnHeaders": [{"properties": {"alignment": lit("'Right'")}}],
                        "subTotals": [{"properties": {"rowSubtotals": lit("false"),
                                                      "columnSubtotals": lit("false")}}]},
            "drillFilterOtherVisuals": True,
        }, filters=filters, container_objects=title_objects(title))

    def currency_buttons(self, key, x, y, w, h):
        """One button per currency, dollar chosen when the report opens."""
        sel = lambda i: {"id": i}                                                  # noqa: E731
        self._add(key, x, y, w, h, {
            "visualType": "advancedSlicerVisual",
            "query": {"queryState": {"Values": {"projections": [dict(c("Currency", "iso_code", "Currency"), active=True)]}},
                      "sortDefinition": {"sort": [{"field": col("Currency", "iso_code"), "direction": "Ascending"}]}},
            "objects": {
                "general": [{"properties": {"filter": {"filter": {
                    "Version": 2, "From": [{"Name": "c", "Entity": "Currency", "Type": 0}],
                    "Where": [{"Condition": {"In": {
                        "Expressions": [{"Column": {"Expression": {"SourceRef": {"Source": "c"}}, "Property": "iso_code"}}],
                        "Values": [[{"Literal": {"Value": "'USD'"}}]]}}}]}}}}],
                "selection": [{"properties": {"strictSingleSelect": lit("true"), "singleSelect": lit("true")}}],
                "layout": [{"properties": {"rowCount": lit("1L"), "columnCount": lit("6L"), "cellPadding": lit("4L")}}],
                "outline": [{"properties": {"show": lit("false")}, "selector": sel("default")}],
                "value": [{"properties": {"fontSize": lit("14D"), "horizontalAlignment": lit("'center'")}, "selector": sel("default")},
                          {"properties": {"bold": lit("true"), "fontColor": {"solid": {"color": lit("'#14202B'")}}}, "selector": sel("selection:selected")}],
                "fillCustom": [{"properties": {"show": lit("true"), "fillColor": {"solid": {"color": lit("'#FFFFFF'")}}}, "selector": sel("default")},
                               {"properties": {"show": lit("true"), "fillColor": {"solid": {"color": lit("'#E8F0FB'")}}},
                                "selector": sel("selection:selected")}],
            },
            "drillFilterOtherVisuals": True,
        }, container_objects={"title": [{"properties": {"show": lit("false")}}]})

    def outlook(self, key, x, y, w, h, title):
        """Past rates, then the likely range as a shaded band, with bids and due dates as markers."""
        solid = lambda v: {"solid": {"color": lit(f"'{v}'")}}                       # noqa: E731
        ref = lambda n: {"metadata": f"_Measures.{n}"}                              # noqa: E731
        style = lambda n, **k: {"properties": dict(showSeries=lit("true"), **k), "selector": ref(n)}      # noqa: E731
        blue, orange, ink = "#1F6FD6", "#D9601A", "#14202B"
        names = [("Chart Official", "Official"), ("Chart Street", "Street, you buy"), ("Chart Range Middle", "Likely range"),
                 ("Chart Bids", "Your bids"), ("Chart Invoices Due", "Invoice due")]
        paint = {"Chart Official": blue, "Chart Street": orange, "Chart Range Middle": "#A9C8F0", "Chart Bids": ink, "Chart Invoices Due": "#B3261E"}
        self._add(key, x, y, w, h, {
            "visualType": "lineChart",
            "query": {
                "queryState": {"Category": {"projections": [dict(c("Outlook", "chart_date", "Date"), active=True)]},
                               "Y": {"projections": [m(a_, b_) for a_, b_ in names]},
                               "Tooltips": {"projections": [m("Chart Range Low", "Likely low"), m("Chart Range High", "Likely high"),
                                                            m("Amount Due", "Amount due")]}},
                "sortDefinition": {"sort": [{"field": col("Outlook", "chart_date"), "direction": "Ascending"}], "isDefaultSort": True},
            },
            "objects": {
                "dataPoint": [{"properties": {"fill": solid(v)}, "selector": ref(k)} for k, v in paint.items()],
                "lineStyles": [
                    {"properties": {"lineChartType": lit("'linear'")}},
                    style("Chart Official", strokeWidth=lit("3L"), showMarker=lit("false")),
                    style("Chart Street", strokeWidth=lit("3L"), showMarker=lit("false")),
                    style("Chart Range Middle", strokeShow=lit("false"), showMarker=lit("false")),
                    style("Chart Bids", strokeShow=lit("false"), showMarker=lit("true"), markerShape=lit("'diamond'"), markerSize=lit("10L")),
                    style("Chart Invoices Due", strokeShow=lit("false"), showMarker=lit("true"), markerShape=lit("'triangle'"), markerSize=lit("11L")),
                ],
                "error": [
                    {"properties": {"enabled": lit("true"), "errorRange": {"kind": "ErrorRange", "explicit": {
                        "isRelative": lit("false"), "upperBound": {"expr": meas("Chart Range High")}, "lowerBound": {"expr": meas("Chart Range Low")}}}},
                     "selector": {"data": [{"dataViewWildcard": {"matchingOption": 0}}], "metadata": "_Measures.Chart Range Middle", "highlightMatching": 1}},
                    {"properties": {"enabled": lit("true"), "barShow": lit("false"), "markerShow": lit("false"), "shadeShow": lit("true"),
                                    "shadeMatchSeriesColor": lit("false"), "shadeColor": solid(blue), "shadeTransparency": lit("80D"),
                                    "tooltipShow": lit("false")},
                     "selector": ref("Chart Range Middle")},
                ],
                "valueAxis": [{"properties": {"showAxisTitle": lit("false"), "fontSize": lit("12D"), "gridlineStyle": lit("'solid'")}}],
                "categoryAxis": [{"properties": {"showAxisTitle": lit("false"), "fontSize": lit("12D")}}],
                "legend": [{"properties": {"show": lit("true"), "position": lit("'Top'"), "fontSize": lit("12D"), "showTitle": lit("false")}}],
            },
            "drillFilterOtherVisuals": True,
        }, container_objects=title_objects(title))

    def ignore(self, source: str, targets: list[str]) -> None:
        """The slicer `source` does not filter these visuals."""
        self.interactions += [{"source": uid(self.key, source), "target": uid(self.key, t), "type": "NoFilter"} for t in targets]

    def date_slicer(self, key, x, y, w, h, title="Date range"):
        self._add(key, x, y, w, h, {
            "visualType": "slicer",
            "query": {"queryState": {"Values": {"projections": [dict(c("Date", "date_key"), active=True)]}}},
            "objects": {"data": [{"properties": {"mode": lit("'Between'")}}],
                        "header": [{"properties": {"show": lit("false")}}]},
            "drillFilterOtherVisuals": True,
        }, container_objects=title_objects(title))


# columns that hold words need more room than their heading suggests
WIDE = {"display_name": 24, "supplier_name": 20, "detail": 90, "title": 40, "Lowest Parallel Source (As At)": 28, "Parallel Quote Date (As At)": 15, "CBN Rate Date (As At)": 15, "Rate Basis": 30,
        "bank_name": 16, "week_label": 23, "check_name": 16, "due_date": 12, "bid_date": 12, "rate_date": 13, "run_started_wat": 16,
        "turnover_usd": 15, "nfem_total_turnover_usd": 15, "currency_name": 24, "year_month": 14, "invoice_number": 13}
# columns of words and dates: headings and values on the left; everything else is a number, on the right
WORDS = {"display_name", "supplier_name", "invoice_number", "currency", "detail", "title", "severity", "check_name", "bank_name", "week_label", "year_month",
         "row_key", "status", "linked_payable", "due_date", "bid_date", "rate_date", "alert_date", "run_started_wat", "currency_code", "currency_name",
         "Lowest Parallel Source (As At)", "Rate Basis", "Parallel Quote Date (As At)", "CBN Rate Date (As At)"}

# ---------------------------------------------------------------- the report
W = 1920
L, GAP = 24, 16
FULL = W - 2 * L

DATE = c("Date", "date_key", "Date")


def build_pages() -> list[Page]:
    pages = []

    # ------------------------------------------------------------ 0 Summary
    p = Page("summary", "Summary", height=1530)
    p.text("title", L, 14, 260, 56, "Naira FX", size="22pt")
    p.currency_buttons("ccy", L + 250, 8, 760, 72)
    p.cards("updated", W - L - 360, 6, 360, 72, [m("Last Pipeline Run", "Updated")], size=13, bold=False)
    p.cards("sentence", L, 92, 1120, 150, [m("Summary Sentence", "Summary")], size=20, label=False, wrap=True, bold=False)
    p.cards("attention", L + 1160, 92, FULL - 1160, 150, [m("Needs Attention", "Needs attention")], size=14, wrap=True, bold=False)
    p.cards("official", L, 262, 520, 130, [m("Official Rate (Selected)", "Official rate, naira per 1 unit")], size=44)
    moves = {"Naira Day (Selected)": "Day", "Naira Week (Selected)": "Week", "Naira Month (Selected)": "Month", "Naira Year (Selected)": "Year"}
    p.cards("moves", L + 540, 292, 640, 100, [m(k, v) for k, v in moves.items()], size=17,
            colours={k: k.replace("(Selected)", "Colour") for k in moves})
    p.cards("street", L + 1220, 278, 360, 114, [m("Street Rate (Selected)", "Street, you buy")], size=28)
    p.cards("gap", L + 1600, 278, FULL - 1600, 114, [m("Street Gap (Selected)", "Street gap")], size=28)
    p.outlook("chart", L, 408, FULL, 520, "Naira per 1 unit: a rising line means a weaker naira")
    p.date_slicer("slicer", L + 1420, 936, FULL - 1420, 124, title="Show rates as at (end of range)")
    p.table("summary", L, 1064, FULL, 380, "Rates by currency, naira per 1 unit", [
        c("CCY Daily", "display_name", "Currency"),
        m("CBN Buying (As At)", "Official buying"),
        m("CBN Selling (As At)", "Official selling"),
        m("Lowest Parallel Sell (As At)", "Street, you buy"),
        m("Best Parallel Buy (As At)", "Street, you sell"),
        m("Parallel Premium vs CBN % (As At)", "Street gap"),
        m("Lowest Parallel Source (As At)", "Street source"),
        m("Parallel Quote Date (As At)", "Street date"),
        m("CBN Rate Date (As At)", "Official date"),
    ], sort_field=col("CCY Daily", "display_name"), descending=False)
    p.text("note", L, 1456, FULL, 60,
           "Street rates are indicative quotes from Aboki Forex and your own dealers, not bank rates. The CBN does not publish CAD: it is worked out from "
           "the dollar rate and the ECB USD/CAD rate. The shaded area is where 9 in 10 moves of the past year would end. It is not a forecast.",
           size="11pt", bold=False, colour="#566470")
    p.ignore("ccy", ["summary", "slicer", "sentence", "attention", "updated"])
    p.ignore("slicer", ["updated", "sentence", "attention", "official", "moves", "street", "gap", "chart", "ccy"])
    pages.append(p)

    # ------------------------------------------------------------ 0a Payables and Bids
    p = Page("payables", "Payables and Bids")
    p.text("title", L, 12, 1400, 50, "Payables and bank bids")
    p.cards("need", L, 66, FULL, 118, [
        m("Still to Bid (Display)", "Still to bid"),
        m("On Bid (Display)", "On bid with the banks"),
        m("Bought (Display)", "Bought"),
        m("Next Invoice (Display)", "Next invoice due"),
    ])
    p.cards("kpis", L, 192, FULL, 118, [
        m("Bank Cost of What Is Left (Display)", "Cost of what is left (NGN)"),
        m("Against Budget (Display)", "Against budget (NGN)"),
        m("Extra at 1-in-20 High (Display)", "Extra at the 1-in-20 high (NGN)"),
        m("Pending Bids", "Pending bids"),
    ])
    p.table("payables", L, 326, FULL, 330, "Open supplier invoices", [
        c("FX Payables", "supplier_name", "Supplier"),
        c("FX Payables", "invoice_number", "Invoice"),
        c("FX Payables", "currency", "Currency"),
        c("FX Payables", "amount", "Amount"),
        c("FX Payables", "amount_bought", "Bought"),
        c("FX Payables", "amount_on_bid", "On bid"),
        c("FX Payables", "amount_to_bid", "Still to bid"),
        c("FX Payables", "due_date", "Due"),
        c("FX Payables", "days_to_due", "Days"),
        c("FX Payables", "cost_bank_ngn", "Cost through your bank"),
        c("FX Payables", "budget_rate", "Budget rate"),
        c("FX Payables", "over_budget_ngn", "Over budget (NGN)"),
        c("FX Payables", "extra_if_adverse_ngn", "Extra at 1-in-20 high"),
    ], sort_field=col("FX Payables", "due_date"), descending=False)
    p.table("bids", L, 672, FULL, 320, "Bank bids", [
        c("Bids", "row_key", "Ref"),
        c("Bids", "bid_date", "Bid date"),
        c("Bids", "bank_name", "Bank"),
        c("Bids", "currency", "Currency"),
        c("Bids", "amount_requested", "Requested"),
        c("Bids", "amount_allocated", "Allocated"),
        c("Bids", "nfem_rate_at_bid", "Official rate on bid date"),
        c("Bids", "executed_rate", "Executed rate"),
        c("Bids", "margin_vs_nfem_ngn", "Margin (NGN)"),
        c("Bids", "all_in_rate", "All-in rate"),
        c("Bids", "linked_payable", "For invoice"),
        c("Bids", "status", "Status"),
        c("Bids", "days_pending", "Days pending"),
    ], sort_field=col("Bids", "bid_date"))
    p.text("note", L, 1004, FULL, 60,
           "Enter invoices and bids in data/manual/NGN FX Inputs.xlsx. A bid linked to an invoice is taken off it. Bank cost is the official rate plus your "
           "usual margin. The 1-in-20 high is given up to 60 trading days ahead. It is a guide to risk, not a forecast.",
           size="11pt", bold=False, colour="#566470")
    pages.append(p)

    # ------------------------------------------------------------ 0b Weekly Summary
    p = Page("weekly", "Weekly and Monthly", height=1980)
    p.text("title", L, 12, 1400, 50, "Weekly and monthly summary")
    p.text("note", L, 62, FULL, 34,
           "Monday-Friday weeks, last 13 weeks (narrow with the slider). CBN figures use published days only. "
           "Naira change: positive means the naira strengthened. Street rates are indicative quotes.",
           size="11pt", bold=False, colour="#566470")
    p.date_slicer("slicer", L, 96, 420, 124, title="Weeks starting in")
    p.cards("kpis", L + 420 + GAP, 96, FULL - 420 - GAP, 124, [
        m("Latest Week", "Latest week (Mon-Fri)"),
        m("Week Close (Display)", "NFEM close"),
        m("Naira Week Change %", "Naira vs prev. week"),
        m("Week Low (Display)", "Week low"),
        m("Week High (Display)", "Week high"),
        m("Week Turnover (Display)", "Week turnover"),
    ])
    wk_filter = lambda k: [last_n_days_filter(uid("weekly", k), 91)]
    p.table("nfem", L, 226, FULL, 420, "Official NFEM rate by week (NGN per USD)", [
        c("NFEM Weekly", "week_label", "Week"),
        c("NFEM Weekly", "trading_days", "Days"),
        c("NFEM Weekly", "open_rate", "Open"),
        c("NFEM Weekly", "close_rate", "Close"),
        c("NFEM Weekly", "naira_wow_pct", "Naira vs prev week"),
        c("NFEM Weekly", "high_rate", "High"),
        c("NFEM Weekly", "low_rate", "Low"),
        c("NFEM Weekly", "range_ngn", "Range"),
        c("NFEM Weekly", "avg_rate", "Average"),
        c("NFEM Weekly", "turnover_usd", "Turnover (USD)"),
        c("NFEM Weekly", "deals", "Deals"),
        c("NFEM Weekly", "vol_annualised", "Volatility (ann.)"),
    ], sort_field=col("NFEM Weekly", "week_label"), filters=wk_filter("t1"))
    half = (FULL - GAP) // 2
    p.matrix("cbnclose", L, 662, half, 420, "CBN selling rate at week close (NGN per unit)",
             [c("CCY Weekly", "week_label", "Week")], [m("Week Close (Official)", "Close")],
             columns=[c("CCY Weekly", "iso_code", "Currency")],
             sort_field=col("CCY Weekly", "week_label"), descending=True, filters=wk_filter("m1"))
    p.matrix("nairachg", L + half + GAP, 662, half, 420, "Naira change vs previous week, by currency",
             [c("CCY Weekly", "week_label", "Week")], [a("CCY Weekly", "naira_wow_pct", "Change")],
             columns=[c("CCY Weekly", "iso_code", "Currency")],
             sort_field=col("CCY Weekly", "week_label"), descending=True, filters=wk_filter("m2"))
    p.matrix("parlow", L, 1098, half, 400, "Lowest street rate in the week (NGN per unit)",
             [c("CCY Weekly", "week_label", "Week")], [m("Week Low (Street)", "Lowest")],
             columns=[c("CCY Weekly", "iso_code", "Currency")],
             sort_field=col("CCY Weekly", "week_label"), descending=True, filters=wk_filter("m3"))
    p.matrix("parprem", L + half + GAP, 1098, half, 400, "Average street gap over the official selling rate, by week",
             [c("CCY Weekly", "week_label", "Week")], [a("CCY Weekly", "par_avg_premium_pct", "Premium")],
             columns=[c("CCY Weekly", "iso_code", "Currency")],
             sort_field=col("CCY Weekly", "week_label"), descending=True, filters=wk_filter("m4"))
    p.table("monthly", L, 1514, FULL, 440, "Official NFEM rate by month (use the average for month-average translation)", [
        c("NFEM Monthly", "year_month", "Month"),
        c("NFEM Monthly", "trading_days", "Days"),
        c("NFEM Monthly", "open_rate", "Open"),
        c("NFEM Monthly", "close_rate", "Close"),
        c("NFEM Monthly", "naira_mom_pct", "Naira vs prev month"),
        c("NFEM Monthly", "high_rate", "High"),
        c("NFEM Monthly", "low_rate", "Low"),
        c("NFEM Monthly", "avg_rate", "Average"),
        c("NFEM Monthly", "turnover_usd", "Turnover (USD)"),
    ], sort_field=col("NFEM Monthly", "year_month"))
    pages.append(p)

    # ------------------------------------------------------------ 1 Market Today
    p = Page("market", "Market Today")
    p.text("title", L, 12, 1200, 50, "Market today")
    p.cards("status", L, 62, FULL, 74, [m("Data Status", "Data status")], size=15, bold=False)
    p.cards("kpis", L, 148, FULL, 150, [
        m("NFEM Rate (Display)", "NFEM rate (NGN per USD)"),
        m("Naira Change %", "Naira, day"),
        m("Naira WTD %", "Naira, week to date"),
        m("Naira MTD %", "Naira, month to date"),
        m("Naira YTD %", "Naira, year to date"),
        m("Turnover Latest (Display)", "NFEM turnover, latest full day"),
    ])
    p.line("trend90", L, 314, 1240, 430, "NFEM rate and 30-day average, last 90 days", DATE,
           [a("NFEM", "nfem_rate", "NFEM rate"), a("NFEM", "ma_30td", "30-day average")],
           filters=[last_n_days_filter(uid("market", "f90"), 90)])
    side_x = L + 1240 + GAP
    side_w = FULL - 1240 - GAP
    p.cards("side1", side_x, 330, side_w, 120, [
        m("Naira Direction", "Naira today"),
        m("NFEM vs 30D Avg %", "Rate vs 30-day average"),
    ], size=22)
    p.cards("side2", side_x, 470, side_w, 120, [
        m("Volatility 30D Annualised", "30-day volatility"),
        m("Intraday Range (NGN)", "Intraday range (NGN)"),
        m("Turnover vs 30D Avg %", "Turnover vs 30-day avg"),
    ], size=22)
    p.table("range", L + 1240 + GAP, 616, FULL - 1240 - GAP, 300, "USD: likely range (9 in 10 past moves)", [
        c("FX Range", "horizon_days", "Trading days ahead"),
        c("FX Range", "range_low", "Low"),
        c("FX Range", "range_high", "High"),
    ], sort_field=col("FX Range", "horizon_days"), descending=False, filters=[
        in_filter(uid("market", "usd"), "FX Range", "iso_code", ["USD"]),
        in_filter(uid("market", "hz"), "FX Range", "horizon_days", [1, 5, 10, 20]),
    ])
    p.table("last14", L, 760, 1240, 300, "Last 14 days (official NFEM)", [
        c("NFEM", "rate_date", "Date"),
        c("NFEM", "nfem_rate", "NFEM rate"),
        c("NFEM", "closing_rate", "Close"),
        c("NFEM", "highest_rate", "High"),
        c("NFEM", "lowest_rate", "Low"),
        c("NFEM", "dod_change_pct", "Rate change"),
        c("NFEM", "nfem_total_turnover_usd", "Turnover (USD)"),
        c("NFEM", "no_of_deals", "Deals"),
    ], sort_field=col("NFEM", "rate_date"), filters=[last_n_days_filter(uid("market", "f14"), 14)])
    pages.append(p)

    # ------------------------------------------------------------ 2 Trend and Volatility
    p = Page("trend", "Trend and Volatility")
    p.text("title", L, 12, 1200, 50, "Trend and volatility")
    p.date_slicer("slicer", L, 66, 600, 110)
    p.cards("kpis", L + 600 + GAP, 66, FULL - 600 - GAP, 110, [
        m("Period High (Display)", "Period high"), m("Period Low (Display)", "Period low"),
        m("Period Average (Display)", "Period average"),
        m("Trading Days"), m("Days Moved Over 1%", "Days moved over 1%"),
    ])
    p.line("trend", L, 192, FULL, 440, "NFEM rate with 30-day and 90-day averages", DATE, [
        a("NFEM", "nfem_rate", "NFEM rate"),
        a("NFEM", "ma_30td", "30-day average"),
        a("NFEM", "ma_90td", "90-day average"),
    ])
    half = (FULL - GAP) // 2
    p.columns("turnover", L, 648, half, 412, "Daily NFEM turnover (USD)", DATE,
              [a("NFEM", "nfem_total_turnover_usd", "Turnover (USD)")])
    p.line("vol", L + half + GAP, 648, half, 412, "30-day volatility (annualised)", DATE,
           [m("Volatility 30D Annualised", "Volatility")])
    pages.append(p)

    # ------------------------------------------------------------ 3 Other Currencies
    p = Page("currencies", "Other Currencies")
    p.text("title", L, 12, 1400, 50, "Naira against other currencies (CBN)")
    p.text("note", L, 62, 1400, 34,
           "Showing USD, GBP, EUR and CNY. Change the currencies in the Filters pane (keep to 4 or fewer).",
           size="11pt", bold=False, colour="#566470")
    p.date_slicer("slicer", L, 100, 600, 100)
    p.line("rebased", L, 216, FULL, 470,
           "Naira cost of each currency, rebased to 100 at the start of the period", DATE,
           [m("CBN Rebased Index", "Index (start = 100)")],
           series=c("CBN Rates", "currency_code", "Currency"))
    p.table("matrix", L, 702, FULL, 358, "Period summary by currency", [
        c("CBN Rates", "currency_code", "Code"),
        c("CBN Rates", "currency_name", "Currency"),
        m("Official Buying", "Official buying"),
        m("Official Central", "Official central"),
        m("Official Selling", "Official selling"),
        m("CBN Change % (Period)", "Rate change in period"),
        m("Naira vs Currency % (Period)", "Naira change in period"),
    ], sort_field=col("CBN Rates", "currency_code"), descending=False)
    p.filters.append(in_filter(uid("currencies", "ccy"), "CBN Rates", "currency_code",
                               ["USD", "GBP", "EUR", "CNY"]))
    pages.append(p)

    # ------------------------------------------------------------ 4 Data Health
    p = Page("health", "Data Health")
    p.text("title", L, 12, 1200, 50, "Data health")
    p.cards("kpis", L, 66, FULL, 120, [
        m("Latest CBN Rate Date", "Latest CBN rate"),
        m("Business Days Behind", "Business days behind"),
        m("Last Pipeline Run", "CBN pipeline last ran"),
        m("Last Run Status", "CBN run status"),
    ])
    p.cards("kpis2", L, 196, FULL, 120, [
        m("Parallel Last Run", "Street rates last loaded"),
        m("Parallel Run Status", "Street rates run status"),
        m("DQ Issues (30 Days)", "Open data issues (30 days)"),
    ])
    p.table("alerts", L, 332, FULL, 260, "Alerts, last 60 days", [
        c("Alerts", "alert_date", "Date"),
        c("Alerts", "severity", "Severity"),
        c("Alerts", "title", "Alert"),
        c("Alerts", "detail", "Detail"),
    ], sort_field=col("Alerts", "alert_date"))
    p.table("issues", L, 608, FULL, 452, "Data-quality warnings and errors, last 30 days (excludes the one-off history load and fixed issues)", [
        c("DQ Issues", "run_started_wat", "Run started"),
        c("DQ Issues", "severity", "Severity"),
        c("DQ Issues", "check_name", "Check"),
        c("DQ Issues", "rate_date", "Rate date"),
        c("DQ Issues", "detail", "Detail"),
    ], sort_field=col("DQ Issues", "run_started_wat"))
    pages.append(p)

    return pages


# ---------------------------------------------------------------- writing
def write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def register_theme(report_dir: Path, theme_file: Path) -> None:
    res_dir = report_dir / "StaticResources" / "RegisteredResources"
    res_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(theme_file, res_dir / theme_file.name)

    rj_path = report_dir / "definition" / "report.json"
    rj = json.loads(rj_path.read_text(encoding="utf-8"))
    base = rj["themeCollection"]["baseTheme"]
    rj["themeCollection"]["customTheme"] = {
        "name": theme_file.name,
        "reportVersionAtImport": base.get("reportVersionAtImport", {}),
        "type": "RegisteredResources",
    }
    packages = [p for p in rj.get("resourcePackages", []) if p.get("type") != "RegisteredResources"]
    packages.append({
        "name": "RegisteredResources",
        "type": "RegisteredResources",
        "items": [{"name": theme_file.name, "path": theme_file.name, "type": "CustomTheme"}],
    })
    rj["resourcePackages"] = packages
    write_json(rj_path, rj)


def fold_filter_pane(report_dir: Path) -> None:
    p = report_dir / "definition" / "report.json"
    rj = json.loads(p.read_text(encoding="utf-8"))
    rj.setdefault("objects", {})["outspacePane"] = [{"properties": {"expanded": lit("false")}}]
    write_json(p, rj)


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    report_dir = Path(sys.argv[1])
    pages_dir = report_dir / "definition" / "pages"
    if not pages_dir.is_dir():
        print(f"Not a PBIR report folder: {report_dir}")
        return 2

    # move existing pages out of the report (kept in _to_delete beside the
    # project, so nothing is deleted without you deciding to)
    trash = report_dir.parent / "_to_delete" / "old_pages"
    for child in list(pages_dir.iterdir()):
        if child.is_dir():
            target = trash / child.name
            n = 1
            while target.exists():
                target = trash / f"{child.name}_{n}"
                n += 1
            trash.mkdir(parents=True, exist_ok=True)
            shutil.move(str(child), str(target))

    pages = build_pages()
    for p in pages:
        page_dir = pages_dir / p.name
        page = {"$schema": PAGE_SCHEMA, "name": p.name, "displayName": p.display,
                "displayOption": "FitToPage" if p.height == 1080 else "FitToWidth",
                "height": p.height, "width": W}
        if p.interactions:
            page["visualInteractions"] = p.interactions
        if p.filters:
            page["filterConfig"] = {"filters": p.filters}
        write_json(page_dir / "page.json", page)
        for v in p.visuals:
            write_json(page_dir / "visuals" / v["name"] / "visual.json", v)

    write_json(pages_dir / "pages.json", {
        "$schema": PAGES_SCHEMA,
        "pageOrder": [p.name for p in pages],
        "activePageName": pages[0].name,
    })

    theme = Path(__file__).resolve().parent / "ngn-fx-theme.json"
    if theme.exists():
        register_theme(report_dir, theme)

    fold_filter_pane(report_dir)
    print(f"Wrote {len(pages)} pages, {sum(len(p.visuals) for p in pages)} visuals to {report_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
