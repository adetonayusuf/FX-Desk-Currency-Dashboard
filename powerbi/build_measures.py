#!/usr/bin/env python3
"""
Generates the Power BI measure scripts from one list, so both stay identical:

  measures.tmdl  - paste into Power BI Desktop TMDL view, click Apply
                   (creates the _Measures table with formats and folders)
  measures.dax   - fallback: paste into DAX query view, Run, then
                   "Update model with changes" (formats must be set by hand)

    python powerbi/build_measures.py
"""

from pathlib import Path

PCT = "0.00%;-0.00%;0.00%"
RATE = "#,##0.00"
USD = r'\$#,##0'
NGN = "#,##0"
INT = "#,##0"
DATE = "ddd d mmm yyyy"

# formats worked out per currency: 4 decimals for the CFA franc, 2 for the rest
DYNAMIC = {
    "CCYFMT": "IF ( SELECTEDVALUE ( 'CCY Weekly'[iso_code] ) = \"XOF\", \"#,##0.0000\", \"#,##0.00\" )",
    "XRFMT": "IF ( MAX ( 'CBN Rates'[currency_code] ) IN { \"XOF\", \"CFA\" }, \"#,##0.0000\", \"#,##0.00\" )",
}

# (folder, name, format, expression)
MEASURES = [
    # ----------------------------------------------------------------- summary (as at a date)
    ("0 Summary", "As At Date", "ddd d mmm yyyy", "MAX ( 'Date'[date_key] )"),
    ("0 Summary", "CBN Rate Date (As At)", "d mmm yyyy", """
VAR _d = [As At Date]
RETURN CALCULATE ( MAX ( 'CCY Daily'[cbn_rate_date] ), REMOVEFILTERS ( 'Date' ), 'CCY Daily'[rate_date] = _d )"""),
    ("0 Summary", "CBN Buying (As At)", "#,##0.00##", """
VAR _d = [As At Date]
RETURN CALCULATE ( MAX ( 'CCY Daily'[cbn_buying] ), REMOVEFILTERS ( 'Date' ), 'CCY Daily'[rate_date] = _d )"""),
    ("0 Summary", "CBN Central (As At)", "#,##0.00##", """
VAR _d = [As At Date]
RETURN CALCULATE ( MAX ( 'CCY Daily'[cbn_central] ), REMOVEFILTERS ( 'Date' ), 'CCY Daily'[rate_date] = _d )"""),
    ("0 Summary", "CBN Selling (As At)", "#,##0.00##", """
VAR _d = [As At Date]
RETURN CALCULATE ( MAX ( 'CCY Daily'[cbn_selling] ), REMOVEFILTERS ( 'Date' ), 'CCY Daily'[rate_date] = _d )"""),
    ("0 Summary", "Rate Basis", None, """
SWITCH (
    SELECTEDVALUE ( 'CCY Daily'[is_derived] ),
    TRUE (), "Derived: CBN USD / ECB USD-CAD",
    FALSE (), "CBN published"
)"""),
    ("0 Summary", "Parallel Quote Date (As At)", "d mmm yyyy", """
VAR _d = [As At Date]
VAR _pd =
    CALCULATE (
        MAX ( 'CCY Daily'[rate_date] ),
        REMOVEFILTERS ( 'Date' ),
        'CCY Daily'[rate_date] <= _d,
        NOT ISBLANK ( 'CCY Daily'[par_sell_min] )
    )
RETURN IF ( NOT ISBLANK ( _pd ) && _d - _pd <= 7, _pd )"""),
    ("0 Summary", "Lowest Parallel Sell (As At)", "#,##0.00##", """
VAR _pd = [Parallel Quote Date (As At)]
RETURN
    IF (
        NOT ISBLANK ( _pd ),
        CALCULATE ( MIN ( 'CCY Daily'[par_sell_min] ), REMOVEFILTERS ( 'Date' ), 'CCY Daily'[rate_date] = _pd )
    )"""),
    ("0 Summary", "Lowest Parallel Source (As At)", None, """
VAR _pd = [Parallel Quote Date (As At)]
RETURN
    IF (
        ISBLANK ( _pd ),
        "No quote in last 7 days",
        CALCULATE ( SELECTEDVALUE ( 'CCY Daily'[par_sell_min_source], "Several" ), REMOVEFILTERS ( 'Date' ), 'CCY Daily'[rate_date] = _pd )
    )"""),
    ("0 Summary", "Best Parallel Buy (As At)", "#,##0.00##", """
VAR _pd = [Parallel Quote Date (As At)]
RETURN
    IF (
        NOT ISBLANK ( _pd ),
        CALCULATE ( MAX ( 'CCY Daily'[par_buy_max] ), REMOVEFILTERS ( 'Date' ), 'CCY Daily'[rate_date] = _pd )
    )"""),
    ("0 Summary", "Parallel Premium vs CBN % (As At)", "+0.00%;-0.00%;0.00%", """
VAR _p = [Lowest Parallel Sell (As At)]
VAR _c = [CBN Selling (As At)]
RETURN IF ( NOT ISBLANK ( _p ), DIVIDE ( _p - _c, _c ) )"""),
    ("0 Summary", "Verto Sell (As At)", "#,##0.00##", """
VAR _d = [As At Date]
VAR _vd =
    CALCULATE (
        MAX ( 'CCY Daily'[rate_date] ),
        REMOVEFILTERS ( 'Date' ),
        'CCY Daily'[rate_date] <= _d,
        NOT ISBLANK ( 'CCY Daily'[verto_sell] )
    )
RETURN
    IF (
        NOT ISBLANK ( _vd ) && _d - _vd <= 7,
        CALCULATE ( MAX ( 'CCY Daily'[verto_sell] ), REMOVEFILTERS ( 'Date' ), 'CCY Daily'[rate_date] = _vd )
    )"""),
    ("0 Summary", "Verto Premium vs CBN % (As At)", "+0.00%;-0.00%;0.00%", """
VAR _v = [Verto Sell (As At)]
VAR _c = [CBN Selling (As At)]
RETURN IF ( NOT ISBLANK ( _v ), DIVIDE ( _v - _c, _c ) )"""),
    # ----------------------------------------------------------------- official rate
    ("1 Official rate (NFEM)", "NFEM Rate Date", "d mmm yyyy", "MAX ( NFEM[rate_date] )"),
    ("1 Official rate (NFEM)", "NFEM Rate", RATE,
     "LASTNONBLANKVALUE ( NFEM[rate_date], MAX ( NFEM[nfem_rate] ) )"),
    ("1 Official rate (NFEM)", "NFEM Rate (Display)", None,
     'FORMAT ( [NFEM Rate], "#,##0.00" )'),
    ("1 Official rate (NFEM)", "NFEM Closing Rate", RATE,
     "LASTNONBLANKVALUE ( NFEM[rate_date], MAX ( NFEM[closing_rate] ) )"),
    ("1 Official rate (NFEM)", "NFEM Previous Rate", RATE, """
VAR _d = [NFEM Rate Date]
RETURN
    CALCULATE (
        LASTNONBLANKVALUE ( NFEM[rate_date], MAX ( NFEM[nfem_rate] ) ),
        REMOVEFILTERS ( 'Date' ),
        NFEM[rate_date] < _d
    )"""),
    ("1 Official rate (NFEM)", "NFEM Change (NGN)", "+#,##0.00;-#,##0.00;0.00",
     "IF ( NOT ISBLANK ( [NFEM Previous Rate] ), [NFEM Rate] - [NFEM Previous Rate] )"),
    ("1 Official rate (NFEM)", "NFEM Change %", PCT,
     "DIVIDE ( [NFEM Change (NGN)], [NFEM Previous Rate] )"),
    ("1 Official rate (NFEM)", "Naira Change %", "+0.00%;-0.00%;0.00%",
     "IF ( NOT ISBLANK ( [NFEM Previous Rate] ), DIVIDE ( [NFEM Previous Rate], [NFEM Rate] ) - 1 )"),
    ("1 Official rate (NFEM)", "Naira Direction", None, """
VAR _c = [Naira Change %]
RETURN
    SWITCH (
        TRUE (),
        ISBLANK ( _c ), BLANK (),
        _c > 0, UNICHAR ( 9650 ) & " Stronger",
        _c < 0, UNICHAR ( 9660 ) & " Weaker",
        "No change"
    )"""),
    ("1 Official rate (NFEM)", "Naira Change Colour", None, """
VAR _c = [Naira Change %]
RETURN IF ( _c > 0, "#0aac23", IF ( _c < 0, "#dc3c3d", "#666666" ) )"""),

    # ----------------------------------------------------------------- period changes
    ("2 Period changes", "NFEM Rate Prior Week End", RATE, """
VAR _d = [NFEM Rate Date]
VAR _start = _d - WEEKDAY ( _d, 2 ) + 1
RETURN
    CALCULATE (
        LASTNONBLANKVALUE ( NFEM[rate_date], MAX ( NFEM[nfem_rate] ) ),
        REMOVEFILTERS ( 'Date' ),
        NFEM[rate_date] < _start
    )"""),
    ("2 Period changes", "NFEM Rate Prior Month End", RATE, """
VAR _d = [NFEM Rate Date]
VAR _start = DATE ( YEAR ( _d ), MONTH ( _d ), 1 )
RETURN
    CALCULATE (
        LASTNONBLANKVALUE ( NFEM[rate_date], MAX ( NFEM[nfem_rate] ) ),
        REMOVEFILTERS ( 'Date' ),
        NFEM[rate_date] < _start
    )"""),
    ("2 Period changes", "NFEM Rate Prior Year End", RATE, """
VAR _d = [NFEM Rate Date]
VAR _start = DATE ( YEAR ( _d ), 1, 1 )
RETURN
    CALCULATE (
        LASTNONBLANKVALUE ( NFEM[rate_date], MAX ( NFEM[nfem_rate] ) ),
        REMOVEFILTERS ( 'Date' ),
        NFEM[rate_date] < _start
    )"""),
    ("2 Period changes", "NFEM WTD %", PCT,
     "DIVIDE ( [NFEM Rate] - [NFEM Rate Prior Week End], [NFEM Rate Prior Week End] )"),
    ("2 Period changes", "NFEM MTD %", PCT,
     "DIVIDE ( [NFEM Rate] - [NFEM Rate Prior Month End], [NFEM Rate Prior Month End] )"),
    ("2 Period changes", "NFEM YTD %", PCT,
     "DIVIDE ( [NFEM Rate] - [NFEM Rate Prior Year End], [NFEM Rate Prior Year End] )"),
    ("2 Period changes", "Naira WTD %", "+0.00%;-0.00%;0.00%",
     "IF ( NOT ISBLANK ( [NFEM Rate Prior Week End] ), DIVIDE ( [NFEM Rate Prior Week End], [NFEM Rate] ) - 1 )"),
    ("2 Period changes", "Naira MTD %", "+0.00%;-0.00%;0.00%",
     "IF ( NOT ISBLANK ( [NFEM Rate Prior Month End] ), DIVIDE ( [NFEM Rate Prior Month End], [NFEM Rate] ) - 1 )"),
    ("2 Period changes", "Naira YTD %", "+0.00%;-0.00%;0.00%",
     "IF ( NOT ISBLANK ( [NFEM Rate Prior Year End] ), DIVIDE ( [NFEM Rate Prior Year End], [NFEM Rate] ) - 1 )"),
    ("2 Period changes", "Naira YTD Colour", None, """
VAR _c = [Naira YTD %]
RETURN IF ( _c > 0, "#0aac23", IF ( _c < 0, "#dc3c3d", "#666666" ) )"""),

    # ----------------------------------------------------------------- range, trend, volatility
    ("3 Range and volatility", "Period High", RATE, "MAX ( NFEM[highest_rate] )"),
    ("3 Range and volatility", "Period Low", RATE, "MIN ( NFEM[lowest_rate] )"),
    ("3 Range and volatility", "Period Average NFEM", RATE, "AVERAGE ( NFEM[nfem_rate] )"),
    ("3 Range and volatility", "Period High (Display)", None, 'FORMAT ( [Period High], "#,##0.00" )'),
    ("3 Range and volatility", "Period Low (Display)", None, 'FORMAT ( [Period Low], "#,##0.00" )'),
    ("3 Range and volatility", "Period Average (Display)", None, 'FORMAT ( [Period Average NFEM], "#,##0.00" )'),
    ("3 Range and volatility", "Trading Days", INT, "COUNTROWS ( NFEM )"),
    ("3 Range and volatility", "Days Moved Over 1%", INT,
     "COALESCE ( COUNTROWS ( FILTER ( NFEM, ABS ( NFEM[dod_change_pct] ) > 0.01 ) ), 0 )"),
    ("3 Range and volatility", "NFEM 7D Avg", RATE,
     "LASTNONBLANKVALUE ( NFEM[rate_date], MAX ( NFEM[ma_7td] ) )"),
    ("3 Range and volatility", "NFEM 30D Avg", RATE,
     "LASTNONBLANKVALUE ( NFEM[rate_date], MAX ( NFEM[ma_30td] ) )"),
    ("3 Range and volatility", "NFEM 90D Avg", RATE,
     "LASTNONBLANKVALUE ( NFEM[rate_date], MAX ( NFEM[ma_90td] ) )"),
    ("3 Range and volatility", "NFEM vs 30D Avg %", "+0.00%;-0.00%;0.00%",
     "DIVIDE ( [NFEM Rate] - [NFEM 30D Avg], [NFEM 30D Avg] )"),
    ("3 Range and volatility", "Volatility 30D Annualised", PCT, """
VAR _d = [NFEM Rate Date]
VAR _window =
    TOPN (
        30,
        FILTER (
            ALL ( NFEM[rate_date], NFEM[log_return] ),
            NFEM[rate_date] <= _d && NOT ISBLANK ( NFEM[log_return] )
        ),
        NFEM[rate_date], DESC
    )
RETURN
    IF ( COUNTROWS ( _window ) >= 10, STDEVX.S ( _window, NFEM[log_return] ) * SQRT ( 252 ) )"""),
    ("3 Range and volatility", "Intraday Range (NGN)", RATE,
     "LASTNONBLANKVALUE ( NFEM[rate_date], MAX ( NFEM[intraday_range_ngn] ) )"),

    # ----------------------------------------------------------------- turnover
    ("4 Turnover", "Turnover Latest (USD)", USD,
     "CALCULATE ( LASTNONBLANKVALUE ( NFEM[rate_date], SUM ( NFEM[nfem_total_turnover_usd] ) ), NFEM[nfem_total_turnover_usd] > 0 )"),
    ("4 Turnover", "Turnover Latest (Display)", None,
     'IF ( NOT ISBLANK ( [Turnover Latest (USD)] ), "$" & FORMAT ( [Turnover Latest (USD)] / 1000000, "#,##0.0" ) & "m" )'),
    ("4 Turnover", "Turnover Date", DATE,
     "CALCULATE ( MAX ( NFEM[rate_date] ), NFEM[nfem_total_turnover_usd] > 0 )"),
    ("4 Turnover", "Turnover Total (USD)", USD, "SUM ( NFEM[nfem_total_turnover_usd] )"),
    ("4 Turnover", "Avg Daily Turnover (USD)", USD, "AVERAGE ( NFEM[nfem_total_turnover_usd] )"),
    ("4 Turnover", "Turnover vs 30D Avg %", "+0.0%;-0.0%;0.0%", """
VAR _td = [Turnover Date]
VAR _avg = CALCULATE ( MAX ( NFEM[avg_turnover_30td_usd] ), NFEM[rate_date] = _td )
RETURN DIVIDE ( [Turnover Latest (USD)] - _avg, _avg )"""),
    ("4 Turnover", "Deals Latest", INT,
     "CALCULATE ( LASTNONBLANKVALUE ( NFEM[rate_date], SUM ( NFEM[no_of_deals] ) ), NFEM[no_of_deals] > 0 )"),

    # ----------------------------------------------------------------- calendar / as-at
    ("5 As at date", "NFEM Rate As At", RATE,
     "LASTNONBLANKVALUE ( 'FX Daily'[rate_date], MAX ( 'FX Daily'[nfem_rate_cf] ) )"),
    ("5 As at date", "NFEM Rate Date Used", DATE,
     "LASTNONBLANKVALUE ( 'FX Daily'[rate_date], MAX ( 'FX Daily'[nfem_rate_date_used] ) )"),

    # ----------------------------------------------------------------- parallel, Verto
    ("6 Parallel and Verto", "Parallel Sell (Median)", RATE,
     "LASTNONBLANKVALUE ( 'FX Daily'[rate_date], MAX ( 'FX Daily'[parallel_sell_median] ) )"),
    ("6 Parallel and Verto", "Parallel Buy (Median)", RATE,
     "LASTNONBLANKVALUE ( 'FX Daily'[rate_date], MAX ( 'FX Daily'[parallel_buy_median] ) )"),
    ("6 Parallel and Verto", "Parallel Premium (NGN)", RATE,
     "LASTNONBLANKVALUE ( 'FX Daily'[rate_date], MAX ( 'FX Daily'[parallel_premium_ngn] ) )"),
    ("6 Parallel and Verto", "Parallel Premium %", PCT,
     "LASTNONBLANKVALUE ( 'FX Daily'[rate_date], MAX ( 'FX Daily'[parallel_premium_pct] ) )"),
    ("6 Parallel and Verto", "Parallel Sources", INT,
     "LASTNONBLANKVALUE ( 'FX Daily'[rate_date], MAX ( 'FX Daily'[n_sell_sources] ) )"),
    ("6 Parallel and Verto", "Parallel Confidence", None, """
VAR _d =
    CALCULATE ( MAX ( 'FX Daily'[rate_date] ), NOT ISBLANK ( 'FX Daily'[parallel_sell_median] ) )
RETURN
    CALCULATE ( SELECTEDVALUE ( 'FX Daily'[parallel_confidence] ), 'FX Daily'[rate_date] = _d )"""),
    ("6 Parallel and Verto", "Verto Sell", RATE,
     "LASTNONBLANKVALUE ( 'FX Daily'[rate_date], MAX ( 'FX Daily'[verto_sell] ) )"),
    ("6 Parallel and Verto", "Verto Premium %", PCT,
     "LASTNONBLANKVALUE ( 'FX Daily'[rate_date], MAX ( 'FX Daily'[verto_premium_pct] ) )"),

    # ----------------------------------------------------------------- other currencies
    ("7 Other currencies (CBN)", "CBN Central Rate", "#,##0.0000",
     "LASTNONBLANKVALUE ( 'CBN Rates'[rate_date], AVERAGE ( 'CBN Rates'[central_rate] ) )"),
    ("7 Other currencies (CBN)", "CBN Buying Rate", "#,##0.0000",
     "LASTNONBLANKVALUE ( 'CBN Rates'[rate_date], AVERAGE ( 'CBN Rates'[buying_rate] ) )"),
    ("7 Other currencies (CBN)", "CBN Selling Rate", "#,##0.0000",
     "LASTNONBLANKVALUE ( 'CBN Rates'[rate_date], AVERAGE ( 'CBN Rates'[selling_rate] ) )"),
    ("7 Other currencies (CBN)", "CBN Start Rate", "#,##0.0000", """
VAR _minDate = CALCULATE ( MIN ( 'Date'[date_key] ), ALLSELECTED ( 'Date' ) )
VAR _first =
    CALCULATE (
        MIN ( 'CBN Rates'[rate_date] ),
        REMOVEFILTERS ( 'Date' ),
        'CBN Rates'[rate_date] >= _minDate
    )
RETURN
    CALCULATE (
        AVERAGE ( 'CBN Rates'[central_rate] ),
        REMOVEFILTERS ( 'Date' ),
        'CBN Rates'[rate_date] = _first
    )"""),
    ("7 Other currencies (CBN)", "CBN Change % (Period)", PCT,
     "DIVIDE ( [CBN Central Rate] - [CBN Start Rate], [CBN Start Rate] )"),
    ("7 Other currencies (CBN)", "Naira vs Currency % (Period)", "+0.00%;-0.00%;0.00%",
     "IF ( NOT ISBLANK ( [CBN Start Rate] ), DIVIDE ( [CBN Start Rate], [CBN Central Rate] ) - 1 )"),
    ("7 Other currencies (CBN)", "CBN Rebased Index", "0.0",
     "IF ( NOT ISBLANK ( [CBN Start Rate] ), DIVIDE ( [CBN Central Rate], [CBN Start Rate] ) * 100 )"),

    # ----------------------------------------------------------------- bank bids
    ("8 Bank bids", "USD Requested", USD, "SUM ( Bids[amount_requested] )"),
    ("8 Bank bids", "USD Allocated", USD, "SUM ( Bids[amount_allocated] )"),
    ("8 Bank bids", "Fill Rate", "0.0%", "DIVIDE ( [USD Allocated], [USD Requested] )"),
    ("8 Bank bids", "Avg Executed Rate", RATE,
     "DIVIDE ( SUM ( Bids[naira_cost] ), SUM ( Bids[amount_allocated] ) )"),
    ("8 Bank bids", "Margin Cost (NGN)", NGN, "SUM ( Bids[margin_cost_ngn] )"),
    ("8 Bank bids", "Avg Margin vs NFEM (NGN)", "+#,##0.00;-#,##0.00;0.00",
     "DIVIDE ( [Margin Cost (NGN)], CALCULATE ( SUM ( Bids[amount_allocated] ), NOT ISBLANK ( Bids[margin_cost_ngn] ) ) )"),
    ("8 Bank bids", "Avg Days to Settle", "0.0", "AVERAGE ( Bids[days_to_settle] )"),
    ("8 Bank bids", "Open Exposure (USD)", USD,
     'CALCULATE ( SUM ( Bids[amount_unallocated] ), Bids[status] IN { "pending", "partial" } )'),
    ("8 Bank bids", "Open Exposure (NGN)", NGN, "SUM ( Bids[open_exposure_ngn_at_latest_nfem] )"),
    ("8 Bank bids", "Pending Bids", INT,
     'COALESCE ( CALCULATE ( COUNTROWS ( Bids ), Bids[status] = "pending" ), 0 )'),
    ("8 Bank bids", "Overdue Bids", INT,
     "COALESCE ( CALCULATE ( COUNTROWS ( Bids ), Bids[pending_alert] = TRUE () ), 0 )"),
    ("8 Bank bids", "Exposure Impact per NGN 10 Move", NGN, "[Open Exposure (USD)] * 10"),

    # ----------------------------------------------------------------- payables, range, alerts
    ("11 Payables and risk", "Open Payables", INT, "COALESCE ( COUNTROWS ( 'FX Payables' ), 0 )"),
    ("11 Payables and risk", "Payables Cost (Display)", None, """
VAR _v = SUM ( 'FX Payables'[cost_official_ngn] )
RETURN IF ( NOT ISBLANK ( _v ), FORMAT ( _v / 1000000, "#,##0.0;-#,##0.0" ) & "m" )"""),
    ("11 Payables and risk", "Payables Over Budget (Display)", None, """
VAR _v = SUM ( 'FX Payables'[over_budget_ngn] )
RETURN IF ( NOT ISBLANK ( _v ), FORMAT ( _v / 1000000, "#,##0.0;-#,##0.0" ) & "m" )"""),
    ("11 Payables and risk", "Payables Extra in Bad Case (Display)", None, """
VAR _v = SUM ( 'FX Payables'[extra_if_adverse_ngn] )
RETURN IF ( NOT ISBLANK ( _v ), FORMAT ( _v / 1000000, "#,##0.0;-#,##0.0" ) & "m" )"""),
    ("11 Payables and risk", "Still to Bid (Display)", None, """
VAR _t = FILTER ( ADDCOLUMNS ( VALUES ( 'FX Payables'[currency] ), "@a", CALCULATE ( SUM ( 'FX Payables'[amount_to_bid] ) ) ), [@a] > 0 )
RETURN
    IF ( COUNTROWS ( 'FX Payables' ) = 0, "No invoices",
        IF ( COUNTROWS ( _t ) = 0, "Nothing",
            CONCATENATEX ( _t, 'FX Payables'[currency] & " " & FORMAT ( [@a], "#,##0" ), ", ", [@a], DESC ) ) )"""),
    ("11 Payables and risk", "Bought (Display)", None, """
VAR _t = FILTER ( ADDCOLUMNS ( VALUES ( 'FX Payables'[currency] ), "@a", CALCULATE ( SUM ( 'FX Payables'[amount_bought] ) ) ), [@a] > 0 )
RETURN
    IF ( COUNTROWS ( 'FX Payables' ) = 0, "No invoices",
        IF ( COUNTROWS ( _t ) = 0, "Nothing",
            CONCATENATEX ( _t, 'FX Payables'[currency] & " " & FORMAT ( [@a], "#,##0" ), ", ", [@a], DESC ) ) )"""),
    ("11 Payables and risk", "On Bid (Display)", None, """
VAR _t = FILTER ( ADDCOLUMNS ( VALUES ( 'FX Payables'[currency] ), "@a", CALCULATE ( SUM ( 'FX Payables'[amount_on_bid] ) ) ), [@a] > 0 )
RETURN
    IF ( COUNTROWS ( 'FX Payables' ) = 0, "No invoices",
        IF ( COUNTROWS ( _t ) = 0, "Nothing",
            CONCATENATEX ( _t, 'FX Payables'[currency] & " " & FORMAT ( [@a], "#,##0" ), ", ", [@a], DESC ) ) )"""),
    ("11 Payables and risk", "Bank Cost of What Is Left (Display)", None, """
VAR _v = SUM ( 'FX Payables'[cost_bank_ngn] )
RETURN IF ( NOT ISBLANK ( _v ), FORMAT ( _v / 1000000, "#,##0.0" ) & "m", "-" )"""),
    ("11 Payables and risk", "Against Budget (Display)", None, """
VAR _v = SUM ( 'FX Payables'[over_budget_ngn] )
RETURN IF ( NOT ISBLANK ( _v ), FORMAT ( ABS ( _v ) / 1000000, "#,##0.0" ) & IF ( _v > 0, "m over", "m under" ), "-" )"""),
    ("11 Payables and risk", "Extra at 1-in-20 High (Display)", None, """
VAR _v = SUM ( 'FX Payables'[extra_if_adverse_ngn] )
RETURN IF ( NOT ISBLANK ( _v ), FORMAT ( _v / 1000000, "#,##0.0" ) & "m", "-" )"""),
    ("0 Summary", "Street Dollar (Display)", None, """
VAR _s = CALCULATE ( [Lowest Parallel Sell (As At)], 'CCY Daily'[iso_code] = "USD" )
RETURN IF ( ISBLANK ( _s ), "No quote", FORMAT ( _s, "#,##0.00" ) )"""),
    ("0 Summary", "Street Gap, Dollar", "+0.0%;-0.0%;0.0%",
     "CALCULATE ( [Parallel Premium vs CBN % (As At)], 'CCY Daily'[iso_code] = \"USD\" )"),
    ("11 Payables and risk", "Next Payable Due", "d mmm yyyy", "MIN ( 'FX Payables'[due_date] )"),
    ("11 Payables and risk", "USD Range 1 Month (Display)", None, """
VAR _lo = CALCULATE ( MAX ( 'FX Range'[range_low] ), 'FX Range'[iso_code] = "USD", 'FX Range'[horizon_days] = 20 )
VAR _hi = CALCULATE ( MAX ( 'FX Range'[range_high] ), 'FX Range'[iso_code] = "USD", 'FX Range'[horizon_days] = 20 )
RETURN IF ( NOT ISBLANK ( _lo ), FORMAT ( _lo, "#,##0" ) & " to " & FORMAT ( _hi, "#,##0" ) )"""),
    ("11 Payables and risk", "Alerts Today", INT,
     "COALESCE ( CALCULATE ( COUNTROWS ( Alerts ), Alerts[alert_date] = TODAY (), Alerts[severity] <> \"info\" ), 0 )"),
    ("0 Summary", "Headline", None, """
VAR _d = [As At Date]
VAR _rd = CALCULATE ( MAX ( NFEM[rate_date] ), REMOVEFILTERS ( 'Date' ), NFEM[rate_date] <= _d )
VAR _r = CALCULATE ( MAX ( NFEM[nfem_rate] ), REMOVEFILTERS ( 'Date' ), NFEM[rate_date] = _rd )
VAR _p = CALCULATE ( MAX ( NFEM[prev_rate] ), REMOVEFILTERS ( 'Date' ), NFEM[rate_date] = _rd )
VAR _chg = DIVIDE ( _p, _r ) - 1
VAR _sd = CALCULATE ( MAX ( 'CCY Daily'[rate_date] ), REMOVEFILTERS ( 'Date' ), 'CCY Daily'[iso_code] = "USD",
    'CCY Daily'[rate_date] <= _d, 'CCY Daily'[rate_date] >= _d - 7, NOT ISBLANK ( 'CCY Daily'[par_sell_min] ) )
VAR _s = CALCULATE ( MAX ( 'CCY Daily'[par_sell_min] ), REMOVEFILTERS ( 'Date' ), 'CCY Daily'[iso_code] = "USD", 'CCY Daily'[rate_date] = _sd )
RETURN
    "Official dollar " & FORMAT ( _r, "#,##0.00" ) & " on " & FORMAT ( _rd, "d mmm" ) & ", naira "
        & IF ( ABS ( _chg ) < 0.00005, "unchanged", FORMAT ( ABS ( _chg ), "0.00%" ) & IF ( _chg > 0, " stronger", " weaker" ) ) & " on the day."
        & IF ( NOT ISBLANK ( _s ), " Street dollar " & FORMAT ( _s, "#,##0" ) & ", "
            & FORMAT ( ABS ( DIVIDE ( _s, _r ) - 1 ), "0.0%" ) & IF ( _s >= _r, " above", " below" ) & " official." )"""),

    # ----------------------------------------------------------------- one rate format per currency
    ("10 Weekly", "Week Close (Official)", "CCYFMT", "AVERAGE ( 'CCY Weekly'[cbn_close_sell] )"),
    ("10 Weekly", "Week Low (Street)", "CCYFMT", "AVERAGE ( 'CCY Weekly'[par_low_sell] )"),
    ("7 Other currencies (CBN)", "Official Central", "XRFMT", "[CBN Central Rate]"),
    ("7 Other currencies (CBN)", "Official Buying", "XRFMT", "[CBN Buying Rate]"),
    ("7 Other currencies (CBN)", "Official Selling", "XRFMT", "[CBN Selling Rate]"),
    ("11 Payables and risk", "Next Invoice (Display)", None, """
VAR _d = CALCULATE ( MIN ( 'FX Payables'[due_date] ), 'FX Payables'[amount_open] > 0 )
RETURN IF ( ISBLANK ( _d ), "None", FORMAT ( _d, "d mmm yyyy" ) )"""),
    # ----------------------------------------------------------------- summary page
    ("12 Summary page", "Official Rate (Selected)", None, """
VAR _c = SELECTEDVALUE ( 'Currency'[iso_code], "USD" )
VAR _d = CALCULATE ( MAX ( 'CCY Daily'[cbn_rate_date] ), 'CCY Daily'[iso_code] = _c )
VAR _v = CALCULATE ( MAX ( 'CCY Daily'[cbn_selling] ), 'CCY Daily'[iso_code] = _c, 'CCY Daily'[rate_date] = _d )
RETURN UNICHAR ( 8358 ) & FORMAT ( _v, IF ( _c = "XOF", "#,##0.0000", "#,##0.00" ) )"""),
    ("12 Summary page", "Official Label (Selected)", None, """
VAR _c = SELECTEDVALUE ( 'Currency'[iso_code], "USD" )
RETURN "Official " & _c & ", " & FORMAT ( CALCULATE ( MAX ( 'CCY Daily'[cbn_rate_date] ), 'CCY Daily'[iso_code] = _c ), "ddd d mmm" )"""),
    ("12 Summary page", "Naira Day (Selected)", "\u25b2 0.00%;\u25bc 0.00%;0.00%", """
VAR _c = SELECTEDVALUE ( 'Currency'[iso_code], "USD" )
VAR _d = CALCULATE ( MAX ( 'CCY Daily'[cbn_rate_date] ), 'CCY Daily'[iso_code] = _c )
VAR _now = CALCULATE ( MAX ( 'CCY Daily'[cbn_selling] ), 'CCY Daily'[iso_code] = _c, 'CCY Daily'[rate_date] = _d )
VAR _was = CALCULATE ( MAX ( 'CCY Daily'[cbn_selling] ), 'CCY Daily'[iso_code] = _c, 'CCY Daily'[rate_date] = _d - 1 )
RETURN IF ( NOT ISBLANK ( _was ), DIVIDE ( _was, _now ) - 1 )"""),
    ("12 Summary page", "Naira Day Colour", None, """IF ( ABS ( [Naira Day (Selected)] ) < 0.01, "#14202B", IF ( [Naira Day (Selected)] > 0, "#0B7A3E", "#B3261E" ) )"""),
    ("12 Summary page", "Naira Week (Selected)", "\u25b2 0.00%;\u25bc 0.00%;0.00%", """
VAR _c = SELECTEDVALUE ( 'Currency'[iso_code], "USD" )
VAR _d = CALCULATE ( MAX ( 'CCY Daily'[cbn_rate_date] ), 'CCY Daily'[iso_code] = _c )
VAR _now = CALCULATE ( MAX ( 'CCY Daily'[cbn_selling] ), 'CCY Daily'[iso_code] = _c, 'CCY Daily'[rate_date] = _d )
VAR _was = CALCULATE ( MAX ( 'CCY Daily'[cbn_selling] ), 'CCY Daily'[iso_code] = _c, 'CCY Daily'[rate_date] = ( _d - WEEKDAY ( _d, 2 ) + 1 ) - 1 )
RETURN IF ( NOT ISBLANK ( _was ), DIVIDE ( _was, _now ) - 1 )"""),
    ("12 Summary page", "Naira Week Colour", None, """IF ( ABS ( [Naira Week (Selected)] ) < 0.01, "#14202B", IF ( [Naira Week (Selected)] > 0, "#0B7A3E", "#B3261E" ) )"""),
    ("12 Summary page", "Naira Month (Selected)", "\u25b2 0.00%;\u25bc 0.00%;0.00%", """
VAR _c = SELECTEDVALUE ( 'Currency'[iso_code], "USD" )
VAR _d = CALCULATE ( MAX ( 'CCY Daily'[cbn_rate_date] ), 'CCY Daily'[iso_code] = _c )
VAR _now = CALCULATE ( MAX ( 'CCY Daily'[cbn_selling] ), 'CCY Daily'[iso_code] = _c, 'CCY Daily'[rate_date] = _d )
VAR _was = CALCULATE ( MAX ( 'CCY Daily'[cbn_selling] ), 'CCY Daily'[iso_code] = _c, 'CCY Daily'[rate_date] = DATE ( YEAR ( _d ), MONTH ( _d ), 1 ) - 1 )
RETURN IF ( NOT ISBLANK ( _was ), DIVIDE ( _was, _now ) - 1 )"""),
    ("12 Summary page", "Naira Month Colour", None, """IF ( ABS ( [Naira Month (Selected)] ) < 0.01, "#14202B", IF ( [Naira Month (Selected)] > 0, "#0B7A3E", "#B3261E" ) )"""),
    ("12 Summary page", "Naira Year (Selected)", "\u25b2 0.00%;\u25bc 0.00%;0.00%", """
VAR _c = SELECTEDVALUE ( 'Currency'[iso_code], "USD" )
VAR _d = CALCULATE ( MAX ( 'CCY Daily'[cbn_rate_date] ), 'CCY Daily'[iso_code] = _c )
VAR _now = CALCULATE ( MAX ( 'CCY Daily'[cbn_selling] ), 'CCY Daily'[iso_code] = _c, 'CCY Daily'[rate_date] = _d )
VAR _was = CALCULATE ( MAX ( 'CCY Daily'[cbn_selling] ), 'CCY Daily'[iso_code] = _c, 'CCY Daily'[rate_date] = DATE ( YEAR ( _d ), 1, 1 ) - 1 )
RETURN IF ( NOT ISBLANK ( _was ), DIVIDE ( _was, _now ) - 1 )"""),
    ("12 Summary page", "Naira Year Colour", None, """IF ( ABS ( [Naira Year (Selected)] ) < 0.01, "#14202B", IF ( [Naira Year (Selected)] > 0, "#0B7A3E", "#B3261E" ) )"""),
    ("12 Summary page", "Street Rate (Selected)", None, """
VAR _c = SELECTEDVALUE ( 'Currency'[iso_code], "USD" )
VAR _last = CALCULATE ( MAX ( 'CCY Daily'[rate_date] ), 'CCY Daily'[iso_code] = _c )
VAR _d = CALCULATE ( MAX ( 'CCY Daily'[rate_date] ), 'CCY Daily'[iso_code] = _c, NOT ISBLANK ( 'CCY Daily'[par_sell_min] ), 'CCY Daily'[rate_date] >= _last - 7 )
VAR _s = CALCULATE ( MIN ( 'CCY Daily'[par_sell_min] ), 'CCY Daily'[iso_code] = _c, 'CCY Daily'[rate_date] = _d )
RETURN IF ( ISBLANK ( _d ), "No quote", UNICHAR ( 8358 ) & FORMAT ( _s, IF ( _c = "XOF", "#,##0.0000", "#,##0.00" ) ) )"""),
    ("12 Summary page", "Street Gap (Selected)", "+0.0%;-0.0%;0.0%", """
VAR _c = SELECTEDVALUE ( 'Currency'[iso_code], "USD" )
VAR _last = CALCULATE ( MAX ( 'CCY Daily'[rate_date] ), 'CCY Daily'[iso_code] = _c )
VAR _d = CALCULATE ( MAX ( 'CCY Daily'[rate_date] ), 'CCY Daily'[iso_code] = _c, NOT ISBLANK ( 'CCY Daily'[par_sell_min] ), 'CCY Daily'[rate_date] >= _last - 7 )
VAR _s = CALCULATE ( MIN ( 'CCY Daily'[par_sell_min] ), 'CCY Daily'[iso_code] = _c, 'CCY Daily'[rate_date] = _d )
VAR _o = CALCULATE ( MAX ( 'CCY Daily'[cbn_selling] ), 'CCY Daily'[iso_code] = _c, 'CCY Daily'[rate_date] = _last )
RETURN IF ( NOT ISBLANK ( _d ), DIVIDE ( _s, _o ) - 1 )"""),
    ("12 Summary page", "Summary Sentence", None, """
VAR _d = CALCULATE ( MAX ( 'CCY Daily'[cbn_rate_date] ), REMOVEFILTERS ( 'Currency' ), 'CCY Daily'[iso_code] = "USD" )
VAR _day = CALCULATE ( [Naira Day (Selected)], REMOVEFILTERS ( 'Currency' ), 'Currency'[iso_code] = "USD" )
VAR _mon = CALCULATE ( [Naira Month (Selected)], REMOVEFILTERS ( 'Currency' ), 'Currency'[iso_code] = "USD" )
VAR _gap = CALCULATE ( [Street Gap (Selected)], REMOVEFILTERS ( 'Currency' ), 'Currency'[iso_code] = "USD" )
VAR _need = [Still to Bid (Display)]
RETURN
    "The naira was " & IF ( ABS ( _day ) < 0.00005, "unchanged", FORMAT ( ABS ( _day ), "0.00%" ) & IF ( _day > 0, " stronger", " weaker" ) )
        & " against the dollar on " & FORMAT ( _d, "dddd d mmmm" )
        & IF ( ISBLANK ( _mon ), "", " and is " & IF ( ABS ( _mon ) < 0.00005, "unchanged", FORMAT ( ABS ( _mon ), "0.00%" ) & IF ( _mon > 0, " stronger", " weaker" ) ) & " for the month" ) & "."
        & IF ( ISBLANK ( _gap ), "", " A street dollar costs " & FORMAT ( ABS ( _gap ), "0.0%" ) & IF ( _gap >= 0, " more", " less" ) & " than the official rate." )
        & IF ( _need IN { "No invoices", "Nothing" }, "", " You still need to bid for " & _need & "." )"""),
    ("12 Summary page", "Needs Attention", None, """
VAR _t = FILTER ( Alerts, Alerts[alert_date] = MAX ( 'CCY Daily'[rate_date] ) && Alerts[severity] <> "info" )
RETURN
    IF ( COUNTROWS ( _t ) = 0, "Nothing needs attention today.",
        CONCATENATEX ( TOPN ( 4, _t, Alerts[severity], ASC ), Alerts[title], UNICHAR ( 10 ), Alerts[severity], ASC ) )"""),
    ("12 Summary page", "Chart Official", RATE, """
MAX ( Outlook[official] )"""),
    ("12 Summary page", "Chart Street", RATE, """
MAX ( Outlook[street] )"""),
    ("12 Summary page", "Chart Range Low", RATE, """
MIN ( Outlook[range_low] )"""),
    ("12 Summary page", "Chart Range High", RATE, """
MAX ( Outlook[range_high] )"""),
    ("12 Summary page", "Chart Range Middle", RATE, """
DIVIDE ( [Chart Range Low] + [Chart Range High], 2 )"""),
    ("12 Summary page", "Chart Bids", RATE, """
MAX ( Outlook[bid_rate] )"""),
    ("12 Summary page", "Chart Invoices Due", RATE, """
VAR _c = SELECTEDVALUE ( 'Currency'[iso_code], "USD" )
VAR _d = CALCULATE ( MAX ( 'CCY Daily'[cbn_rate_date] ), 'CCY Daily'[iso_code] = _c )
RETURN IF ( SUM ( Outlook[due_amount] ) > 0, CALCULATE ( MAX ( 'CCY Daily'[cbn_selling] ), 'CCY Daily'[iso_code] = _c, 'CCY Daily'[rate_date] = _d ) )"""),
    ("12 Summary page", "Amount Due", "#,##0", """
SUM ( Outlook[due_amount] )"""),

    # ----------------------------------------------------------------- weekly
    ("10 Weekly", "Latest Week Start", "d mmm yyyy", "MAX ( 'NFEM Weekly'[week_start] )"),
    ("10 Weekly", "Latest Week", None, """
VAR _w = [Latest Week Start]
VAR _e = _w + 4
RETURN
    IF (
        NOT ISBLANK ( _w ),
        IF (
            MONTH ( _w ) = MONTH ( _e ),
            FORMAT ( _w, "d" ) & "-" & FORMAT ( _e, "d mmm" ),
            FORMAT ( _w, "d mmm" ) & "-" & FORMAT ( _e, "d mmm" )
        )
    )"""),
    ("10 Weekly", "Week Close (Display)", None, """
VAR _w = [Latest Week Start]
RETURN FORMAT ( CALCULATE ( MAX ( 'NFEM Weekly'[close_rate] ), 'NFEM Weekly'[week_start] = _w ), "#,##0.00" )"""),
    ("10 Weekly", "Naira Week Change %", "+0.00%;-0.00%;0.00%", """
VAR _w = [Latest Week Start]
RETURN CALCULATE ( MAX ( 'NFEM Weekly'[naira_wow_pct] ), 'NFEM Weekly'[week_start] = _w )"""),
    ("10 Weekly", "Week Turnover (Display)", None, """
VAR _w = [Latest Week Start]
VAR _t = CALCULATE ( MAX ( 'NFEM Weekly'[turnover_usd] ), 'NFEM Weekly'[week_start] = _w )
RETURN IF ( NOT ISBLANK ( _t ), "$" & FORMAT ( _t / 1000000, "#,##0.0" ) & "m" )"""),
    ("10 Weekly", "Week Range (Display)", None, """
VAR _w = [Latest Week Start]
VAR _lo = CALCULATE ( MAX ( 'NFEM Weekly'[low_rate] ), 'NFEM Weekly'[week_start] = _w )
VAR _hi = CALCULATE ( MAX ( 'NFEM Weekly'[high_rate] ), 'NFEM Weekly'[week_start] = _w )
RETURN IF ( NOT ISBLANK ( _lo ), FORMAT ( _lo, "#,##0.00" ) & " - " & FORMAT ( _hi, "#,##0.00" ) )"""),
    ("10 Weekly", "Week High (Display)", None, """
VAR _w = [Latest Week Start]
RETURN FORMAT ( CALCULATE ( MAX ( 'NFEM Weekly'[high_rate] ), 'NFEM Weekly'[week_start] = _w ), "#,##0.00" )"""),
    ("10 Weekly", "Week Low (Display)", None, """
VAR _w = [Latest Week Start]
RETURN FORMAT ( CALCULATE ( MAX ( 'NFEM Weekly'[low_rate] ), 'NFEM Weekly'[week_start] = _w ), "#,##0.00" )"""),

    # ----------------------------------------------------------------- data health
    ("9 Data health", "Latest CBN Rate Date", DATE,
     "CALCULATE ( MAX ( NFEM[rate_date] ), REMOVEFILTERS ( NFEM ), REMOVEFILTERS ( 'Date' ) )"),
    ("9 Data health", "Business Days Behind", INT, """
VAR _latest = [Latest CBN Rate Date]
RETURN
    COALESCE (
        CALCULATE (
            COUNTROWS ( 'Date' ),
            REMOVEFILTERS ( 'Date' ),
            'Date'[date_key] > _latest,
            'Date'[date_key] < TODAY (),
            'Date'[is_business_day] = TRUE ()
        ),
        0
    )"""),
    ("9 Data health", "Last Pipeline Run", "d mmm yyyy h:mm AM/PM",
     "MAX ( 'Pipeline Status'[last_run_finished_wat] )"),
    ("9 Data health", "Last Run Status", None, "SELECTEDVALUE ( 'Pipeline Status'[last_run_status] )"),
    ("9 Data health", "Parallel Last Run", "d mmm yyyy h:mm AM/PM",
     "MAX ( 'Pipeline Status'[parallel_finished_wat] )"),
    ("9 Data health", "Parallel Run Status", None,
     'COALESCE ( SELECTEDVALUE ( \'Pipeline Status\'[parallel_status] ), "not run yet" )'),
    ("9 Data health", "Data Status", None, """
"CBN rate as at " & FORMAT ( [Latest CBN Rate Date], "ddd d mmm yyyy" )
    & "   |   Pipeline last ran " & FORMAT ( [Last Pipeline Run], "d mmm yyyy h:mm AM/PM" )
    & " (" & [Last Run Status] & ")\""""),
    ("9 Data health", "Data Status Colour", None, """
IF ( [Business Days Behind] >= 1 || [Last Run Status] = "failed", "#dc3c3d", "#0aac23" )"""),
    ("9 Data health", "DQ Issues (30 Days)", INT, "COALESCE ( COUNTROWS ( 'DQ Issues' ), 0 )"),
]


def tmdl_quote(name: str) -> str:
    return f"'{name}'" if any(c in name for c in " ()%-.") else name


def merge_into_model(path: Path) -> list[str]:
    """Add measures that are missing from the Power BI project (existing ones are left as they are)."""
    text = path.open(encoding="utf-8", newline="").read()
    blocks, added = [], []
    for folder, name, fmt, expr in MEASURES:
        q = tmdl_quote(name)
        if f"\tmeasure {q} =" in text:
            continue
        expr = expr.strip()
        if "\n" in expr:
            blocks.append(f"\tmeasure {q} =")
            blocks += [f"\t\t\t{ln}" if ln.strip() else "" for ln in expr.splitlines()]
        else:
            blocks.append(f"\tmeasure {q} = {expr}")
        if fmt and fmt not in DYNAMIC:
            blocks.append(f"\t\tformatString: {fmt}")
        blocks += [f"\t\tdisplayFolder: {folder}", ""]
        if fmt in DYNAMIC:
            blocks += [f"\t\tformatStringDefinition = {DYNAMIC[fmt]}", ""]
        added.append(name)
    if added:
        anchor = "\tcolumn Value\r\n"
        assert text.count(anchor) == 1, "unexpected _Measures.tmdl layout"
        text = text.replace(anchor, "\r\n".join(blocks) + "\r\n" + anchor)
        with path.open("w", encoding="utf-8", newline="") as f:
            f.write(text)
    return added


def build_tmdl() -> str:
    t1, t2, t3, t4 = "\t", "\t\t", "\t\t\t", "\t\t\t\t"
    lines = [
        "createOrReplace",
        "",
        f"{t1}table _Measures",
        "",
    ]
    for folder, name, fmt, expr in MEASURES:
        expr = expr.strip()
        if "\n" in expr:
            lines.append(f"{t2}measure {tmdl_quote(name)} = ```")
            for ln in expr.splitlines():
                lines.append(f"{t4}{ln}" if ln.strip() else "")
            lines.append(f"{t4}```")
        else:
            lines.append(f"{t2}measure {tmdl_quote(name)} = {expr}")
        if fmt and fmt not in DYNAMIC:
            lines.append(f"{t3}formatString: {fmt}")
        lines.append(f"{t3}displayFolder: {folder}")
        lines.append("")
    lines += [
        f"{t2}partition _Measures = calculated",
        f"{t3}mode: import",
        f"{t3}source = {{ BLANK () }}",
        "",
    ]
    return "\n".join(lines)


def build_dax() -> str:
    lines = [
        "// NGN FX - measures (fallback if TMDL view is not available).",
        "// 1) Create an empty table named _Measures (Home > Enter data > name it _Measures > Load).",
        "// 2) Paste this into DAX query view, click Run, then 'Update model with changes'.",
        "// 3) Set format strings by hand (see measures.tmdl for the intended formats).",
        "",
        "DEFINE",
    ]
    current = None
    for folder, name, fmt, expr in MEASURES:
        if folder != current:
            lines.append(f"\n    // ===== {folder} =====")
            current = folder
        expr = expr.strip()
        if "\n" in expr:
            lines.append(f"    MEASURE '_Measures'[{name}] =")
            for ln in expr.splitlines():
                lines.append(f"        {ln}" if ln.strip() else "")
        else:
            lines.append(f"    MEASURE '_Measures'[{name}] = {expr}")
    lines += [
        "",
        "EVALUATE",
        "    ROW (",
        '        "NFEM rate", [NFEM Rate],',
        '        "As at", [NFEM Rate Date],',
        '        "Naira change %", [Naira Change %],',
        '        "Naira YTD %", [Naira YTD %],',
        '        "Volatility 30D", [Volatility 30D Annualised],',
        '        "Status", [Data Status]',
        "    )",
        "",
    ]
    return "\n".join(lines)


if __name__ == "__main__":
    here = Path(__file__).resolve().parent
    (here / "measures.tmdl").write_text(build_tmdl(), encoding="utf-8")
    (here / "measures.dax").write_text(build_dax(), encoding="utf-8")
    print(f"{len(MEASURES)} measures written to measures.tmdl and measures.dax")
    model = here / "NGN FX Dashboard.SemanticModel" / "definition" / "tables" / "_Measures.tmdl"
    if model.exists():
        print("Added to the model: " + (", ".join(merge_into_model(model)) or "nothing (already up to date)"))
