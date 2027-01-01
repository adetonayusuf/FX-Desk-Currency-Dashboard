> **Version 2 note (31 Dec 2026).** The report is now built by script. To rebuild it, close Power BI and run
> `build_model_tables.py`, `build_measures.py` and `build_report.py` in this folder. The steps below describe the original manual build.

# NGN FX Report - Power BI

**The report is already built.** Open `NGN FX Dashboard.pbip` (Power BI Project).
It has 4 pages (Market Today, Trend and Volatility, Other Currencies, Data Health),
77 measures and the NGN FX theme. `NGN FX Dashboard.pbix` is an earlier
snapshot without the report pages.

To change the pages, edit `build_report.py`, close Power BI Desktop, run
`python build_report.py "NGN FX Dashboard.Report"`, then reopen the .pbip.
Old pages are moved to `_to_delete/old_pages`, never deleted.

The manual steps below are kept for reference.

---

# NGN FX Report - Power BI build guide

Files in this folder:

| File | Use |
|---|---|
| `Date.pq` | Power Query for the Date table |
| `measures.tmdl` | All 71 measures, one paste (TMDL view) |
| `measures.dax` | Fallback for the measures (DAX query view) |
| `ngn-fx-theme.json` | Colour theme (colour-blind-safe palette) |
| `build_measures.py` | Regenerates both measure files from one list |

Before you start, apply the latest schema once (adds Lagos-time timestamps and
the data-quality view):

```
venv\Scripts\python.exe ingest\cbn_ingest.py --init-db
```

---

## Step 1 - Load the data

1. Power BI Desktop > **Get data > PostgreSQL database**
   - Server: `localhost`  Database: `ngn_fx`  Mode: **Import**
   - Credentials: **Database** tab, user `postgres` + your password.
   - If asked about an unencrypted connection, click OK (local server).
2. In the Navigator tick these 7 items, then click **Transform Data**:

| Navigator item | Rename query to |
|---|---|
| `gold.v_nfem_daily` | `NFEM` |
| `gold.v_fx_daily_usd` | `FX Daily` |
| `gold.v_cbn_exchange_rate` | `CBN Rates` |
| `gold.v_fx_bid` | `Bids` |
| `gold.v_source_daily_usd` | `Source Quotes` |
| `gold.v_pipeline_status` | `Pipeline Status` |
| `gold.v_dq_recent` | `DQ Issues` |

   The names must match exactly: the measures refer to them.
   Do not rename columns.
3. **New Source > Blank Query > Advanced Editor**, paste `Date.pq`, Done,
   rename the query to `Date`.
4. **Close & Apply**. Bids, Source Quotes and DQ Issues can be empty for now.

## Step 2 - Model

1. **File > Options > Current file > Data Load**: untick
   *Autodetect new relationships after data is loaded*.
2. Model view: delete any relationship Power BI created, then create these
   (all **Many-to-one, single direction**, `Date` on the one side):

| From (many) | To (one) |
|---|---|
| `NFEM[rate_date]` | `Date[date_key]` |
| `FX Daily[rate_date]` | `Date[date_key]` |
| `CBN Rates[rate_date]` | `Date[date_key]` |
| `Bids[bid_date]` | `Date[date_key]` |
| `Source Quotes[rate_date]` | `Date[date_key]` |

   `Pipeline Status` and `DQ Issues` stay unrelated.
3. Select the `Date` table > **Mark as date table** > `date_key`.
4. `Date[month_name]` > **Sort by column** > `month`.
   `Date[day_name]` > **Sort by column** > `day_of_week`.

## Step 3 - Measures

1. Open **TMDL view** (left rail). Click **+** for a new tab.
2. Paste the whole of `measures.tmdl`, click **Apply**.
3. A `_Measures` table appears with 71 measures in 9 folders. Hide its
   `Value` column (right-click > Hide in report view).

If TMDL view is missing or Apply shows an error: create an empty table
named `_Measures` (Home > Enter data > Load), open **DAX query view**, paste
`measures.dax`, click **Run**, then **Update model with changes**. Set
format strings by hand (the intended ones are in `measures.tmdl`).

## Step 4 - Theme

**View > Themes > Browse for themes** > `ngn-fx-theme.json`.

---

## Step 5 - Report pages

Canvas 1280 x 720. Use the **Card (new)** visual for KPI cards (it has
reference labels). Rate up = naira weaker: the colour measures already
return red for weaker and green for stronger, and every coloured value has
a text label next to it, so the meaning never depends on colour alone.

### Page 1 - Market Today

| Visual | Fields / settings |
|---|---|
| Text box or card (full width, top) | `[Data Status]`. Font colour: conditional, field value `[Data Status Colour]` |
| Card (new), 6 tiles | 1 `[NFEM Rate]`, reference label `[NFEM Rate Date]` - 2 `[Naira Change %]`, reference label `[Naira Direction]`, value colour `[Naira Change Colour]` - 3 `[Naira WTD %]` - 4 `[Naira MTD %]` - 5 `[Naira YTD %]`, colour `[Naira YTD Colour]` - 6 `[Turnover Latest (USD)]`, reference label `[Turnover vs 30D Avg %]` |
| Line chart (left, large) | X: `Date[date_key]` (continuous). Y: `NFEM[nfem_rate]` (Max), `NFEM[ma_30td]` (Max). Filter on visual: `Date[date_key]` relative date, last 90 days. Title "NFEM rate and 30-day average, last 90 days". Legend on |
| Card (new), 3 tiles (right) | `[Volatility 30D Annualised]`, `[Intraday Range (NGN)]`, `[NFEM vs 30D Avg %]` |
| Table (bottom) | `NFEM[rate_date]`, `nfem_rate`, `closing_rate`, `highest_rate`, `lowest_rate`, `dod_change_pct`, `nfem_total_turnover_usd`. Filter: Top 10 by Max of `rate_date`. Sort by date descending |

### Page 2 - Trend and Volatility

| Visual | Fields / settings |
|---|---|
| Slicer (top) | `Date[date_key]`, Between. Default: last 12 months |
| Card (new), 5 tiles | `[Period High]`, `[Period Low]`, `[Period Average NFEM]`, `[Trading Days]`, `[Days Moved Over 1%]` |
| Line chart | X `Date[date_key]`. Y `NFEM[nfem_rate]`, `NFEM[ma_30td]`, `NFEM[ma_90td]` (all Max). Optional error bars on `nfem_rate`: upper `highest_rate`, lower `lowest_rate` |
| Column chart | X `Date[date_key]`. Y `NFEM[nfem_total_turnover_usd]` (Sum). Separate chart, never a second axis on the rate chart |
| Line chart | X `Date[date_key]`. Y `NFEM[vol_30td_annualised]` (Max). Title "30-day volatility (annualised)" |

### Page 3 - Other Currencies

| Visual | Fields / settings |
|---|---|
| Slicer | `CBN Rates[currency_code]`. Default USD, GBP, EUR, CNY. Keep to 4 or fewer for the chart |
| Slicer | `Date[date_key]`, Between |
| Line chart | X `Date[date_key]`. Y `[CBN Rebased Index]`. Legend `CBN Rates[currency_code]`. Title "Naira cost of each currency, rebased to 100 at start of period" |
| Matrix | Rows `currency_code`, `currency_name`. Values `[CBN Central Rate]`, `[CBN Change % (Period)]`, `[Naira vs Currency % (Period)]`, `[CBN Buying Rate]`, `[CBN Selling Rate]` |

### Page 4 - Data Health

| Visual | Fields / settings |
|---|---|
| Card (new), 4 tiles | `[Latest CBN Rate Date]`, `[Business Days Behind]`, `[Last Pipeline Run]`, `[Last Run Status]` |
| Card | `[DQ Issues (30 Days)]` |
| Table | `DQ Issues`: `run_started_wat`, `severity`, `check_name`, `rate_date`, `detail`. Sort by `run_started_wat` descending. Conditional font colour on `severity` (error red, warning amber) |

### Later pages (when the manual-entry sheet is built)

- **Spread and Sourcing**: NFEM vs Verto vs parallel median, premiums,
  parallel confidence, source quotes table.
- **Bids and Exposure**: requested vs allocated by bank, fill rate,
  average margin vs NFEM, days to settle, open exposure and the
  per-NGN-10 sensitivity.

The measures for both already exist in folders 6 and 8.

---

## Refreshing

- In Power BI Desktop: **Home > Refresh** after the scheduled ingest runs.
- To refresh in the Power BI Service, publish the report and install the
  **on-premises data gateway (personal mode)** on this computer, because the
  database is on `localhost`.

## Summary page

Matches the browser dashboard. Currency buttons change the figures and the chart; the dollar is chosen when the report opens.
The chart shows the last 120 days, then the likely range for the next 20 trading days as a shaded area, with your executed bids
(diamonds) and the due dates of invoices not fully bought (triangles). It is fed by the calculated table `Outlook`. The date
slider below changes only the rates table under it.
