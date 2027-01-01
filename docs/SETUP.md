# Setup and daily use

Collects Nigerian naira exchange rates every day, checks them, and turns them
into a dashboard for buying foreign currency and paying suppliers.

- **Official rates:** CBN NFEM (the rate banks call NAFEM) with high, low, close
  and turnover, and CBN buying and selling rates for 13 currencies.
- **Street rates:** dealer buy and sell quotes for USD, GBP, EUR, CNY, CFA and CAD.
- **Your own data:** supplier payables, bank bids and dealer quotes, from one
  Excel workbook.
- **Risk:** how far each rate could move by the date you have to pay.

## Everyday use

| To do this | Do this |
|---|---|
| See today's rates | Double-click `Open dashboard.bat` |
| Load the latest rates now | Double-click `Update now.bat` |
| Add a payable, bid or dealer quote | Edit `data\manual\NGN FX Inputs.xlsx` and save |
| Set a rate you want to be told about | Add it to the Rate alerts sheet of the same workbook |
| Check that alerts reach you | Double-click `Test alert.bat` |
| Use the Power BI report | Open `powerbi\NGN FX Dashboard.pbip`, then Home > Refresh |

The dashboard (`reports\NGN FX Dashboard.html`) is one file. It rebuilds itself
after every run, works offline and can be emailed. Power BI Desktop only shows
new data after you press Refresh.

## What runs, and when

| Scheduled task | When | What it does |
|---|---|---|
| NGN FX - CBN daily ingest | 18:15 Mon-Fri, 08:00 Tue-Sat | Everything: `run_pipeline.py daily` |
| NGN FX - parallel rates | 10:30 and 14:30 every day | Street rates: `run_pipeline.py street` |

If the PC was off or asleep, the run starts when it is next on. Each run waits
for the internet, retries a failed download once, saves a CSV backup and
rebuilds the dashboard even when a download failed. Only one run works at a
time. Once a week it also audits the database against the CBN.

New alerts appear as a Windows notification; click it to open the dashboard. They can also go to your phone or
email: see Alerts below. To change a limit, for example the daily move to 1.5%:

```sql
update ref.app_setting set setting_value = 0.015 where setting_key = 'alert_day_move_pct';
```

## The app

The dashboard is an app with five screens: Today, Invoices, Price it, Rates and History (keys 1 to 5). Double-click
**Install app.bat** once to put **Naira FX** on the desktop and in the Start menu, in its own window. It needs Edge or Chrome.
It is rebuilt after each run, so open it again, or press F5, to see new rates. It works without internet.

**I pay in** sets the home currency. Naira uses the CBN rate, the street rate and your bids. The other ten use European Central
Bank reference rates, so they show no street rate, gap, bids or budget. Your choice is remembered on that computer.

**Buy today, or wait?** on Price it puts the cost today beside the cost at each end of the range for the day you slide to. It shows
the size of the risk, not which way the rate will go.

## Alerts

The dashboard lists everything that needs attention now. A message is sent only when something is new:

| Alert | Sent |
|---|---|
| Dollar moves 1% in a day, or 2% over 5 trading days | once, and again if a weekly move grows by another 2% or turns |
| A rate reaches your target (Rate alerts sheet, e.g. official USD below 1,350) | once each time it crosses |
| An invoice is due and not fully bought | 14, 7, 3 and 1 days before, on the day, then weekly |
| A row in your workbook could not be read, or the workbook is missing | once a day until fixed |
| CBN dollar rate looks wrong and was held back | once |
| CBN or street rates late, a load or the weekly audit failed | once a day until fixed |

Change the limits in the table `ref.app_setting`. Double-click **Test alert.bat** to check that messages arrive.

### Alerts on your phone (Telegram, free)

1. In Telegram, open **BotFather** (the one with the blue tick), send `/newbot` and follow the steps. It gives you a token.
2. Open `.env` in Notepad and add a line `TELEGRAM_BOT_TOKEN=` followed by the token. Do not share it.
3. Open your new bot in Telegram and send it any message.
4. In a terminal in this folder run `venv\Scripts\python pipeline\notify.py --find-telegram`. Add the line it prints to `.env`.
5. Double-click **Test alert.bat**.

Email works the same way with `SMTP_USER`, `SMTP_PASSWORD` and `ALERT_EMAIL_TO` (Gmail needs an app password). Add
`ALERT_DAILY_BRIEF=yes` for a short summary after each new CBN rate. Only rates, supplier names and amounts are sent, and
only to the addresses you set.

## Payables and bids

Give each bid the **Payable ref** of its invoice, or the same supplier, invoice number and currency. What the bank allocates is
taken off the invoice, and the dashboard shows owed, bought, on bid and still to bid. **Already covered** is only for currency
from elsewhere: if it repeats the bids it is counted once and you are told. If the workbook goes missing or a sheet is suddenly
empty, the last loaded data is kept. Daily copies of the workbook are in `backups/inputs`.

## Street rate sources

| Source | Currencies | Status |
|---|---|---|
| Aboki Forex (abokiforex.app) | USD, GBP, EUR, CAD, CNY, XOF | On. Free public pages. |
| Your own dealers | any | On. `Quotes` sheet of the inputs workbook, source `MANUAL_BDC`. |
| Monierate API | USD, GBP, EUR by default | Off until you add `MONIERATE_API_KEY` to `.env`. Licensed API; mid-point only, used as a cross-check. |
| Naira Today Rates | - | Retired 31 Dec 2026: its terms do not allow scraping, and it stopped updating on 23 Dec 2026. |

A quote is stored only if buy is not above sell, the spread is at most 20%, the
rate is within -25% / +60% of the CBN rate and the source updated it in the last
3 days. Street rates are indicative, not bank rates.

## The expected range

For each currency, the range is today's rate plus and minus the size of move that
9 in 10 moves stayed within over the last 250 trading days. Back-tested on CBN data
from December 2024 to December 2026, using only days with a full year of history
behind them, the dollar finished above the range 2.0% to 6.2% of the time for periods
up to 20 trading days (target 5%). Longer periods are marked less reliable. The
earlier version used separate 5th and 95th percentiles. It carried last year's trend
forward and set the high too low: 9.0% at 20 days and 21.3% at 40. The weekly audit repeats
the back-test. It describes the recent past and is not a forecast.

## Structure

```
run_pipeline.py                  runs everything in order (the scheduled tasks call this)
Update now.bat, Open dashboard.bat
ingest/   common.py              settings, certificates, plain error messages
          cbn_ingest.py          CBN rates, data checks, holiday detection
          global_rates_ingest.py ECB USD/CAD for the derived CAD rate, and EUR against 11 currencies for "I pay in"
          parallel_rates_ingest.py  street rates
          load_inputs.py         payables, bids and quotes from the workbook
          load_manual_quotes.py  the older CSV quotes sheet (still works)
pipeline/ alerts.py, notify.py   alerts, and sending them to Windows, Telegram or email
          backup.py              CSV copies of data that cannot be re-downloaded
          build_dashboard.py     reports/NGN FX Dashboard.html
sql/schema.sql                   tables, seed data and views (safe to re-apply)
powerbi/                         Power BI project and the scripts that build it
quality/audit_report.py          full audit -> audit/audit_<date>.md
tests/                           unit and database tests
backups/YYYY-MM/                 monthly CSV backups
logs/run_YYYY-MM-DD.log          one log per day, kept 90 days
```

Updating: replace the files. The next run installs new packages and updates the
database structure by itself.

## First-time setup on Windows

1. Install PostgreSQL and Python 3.10 or later.
2. In PowerShell, in this folder:
   `powershell -ExecutionPolicy Bypass -File .\setup.ps1`
   The first run opens `.env`: put your PostgreSQL password in `DATABASE_URL`,
   save and close, then run it again.
3. `powershell -ExecutionPolicy Bypass -File .\schedule_task.ps1`

## CBN endpoints used

| Mode     | NFEM                     | Exchange rates by currency  |
|----------|--------------------------|-----------------------------|
| daily    | `GetAllNFEM_RatesGRAPH`  | `GetAllExchangeRatesGRAPH`  |
| backfill | `GetAllNFEM_Rates`       | `GetAllExchangeRates`       |

Base URL: `https://www.cbn.gov.ng/api/`. These are the open JSON endpoints behind
the CBN Exchange Rates page; they are not a documented public API and may change.
The script stops with a `schema_change` error if expected fields disappear.

If the CBN is unreachable, save the JSON from the endpoint in a browser and
load it from file:
`python ingest/cbn_ingest.py --nfem-file nfem.json --xr-file xr.json`

## Data checks

| Check | Severity |
|---|---|
| Fetch failed, empty payload, expected fields missing | error |
| NFEM rate missing or not positive | error |
| Latest NFEM >= 3 business days old (configurable) | error |
| Latest NFEM >= 1 business day old | warning |
| Day-on-day move > 5% | warning |
| NFEM or close outside the day's high-low range | warning |
| CBN buying > selling | error |
| CBN USD central vs NFEM > 2% apart | warning |
| NFEM unchanged for 5 published days | warning |
| CBN published another currency's rate by mistake (over 6% out of line): row kept, not used | warning |
| New CBN currency label with no ISO mapping | warning |
| Same date published twice with different values | warning |
| CBN revised an existing date | info |

Thresholds live in `ref.app_setting`; change them there, not in code.
Errors raise an alert.

## Power BI: connect to these views

| View | Use |
|---|---|
| `gold.v_fx_daily_usd` | Main table, one row per calendar day: NFEM (published and carried forward), CBN USD, FMDQ, Verto, bank, parallel median/range/confidence, premiums, alert flag |
| `gold.v_nfem_daily` | Trading-day analytics: changes, 7/30/90-day averages, volatility, turnover |
| `gold.v_cbn_exchange_rate` | All CBN currencies with ISO codes |
| `gold.v_parallel_daily` | Parallel triangulation detail |
| `gold.v_source_daily_usd` | Latest quote per source per day |
| `gold.v_fx_bid` | Bids: margin vs NFEM, fill rate, days to settle, all-in rate, open exposure |
| `gold.v_fx_payable` | Open payables: official, street, budget and bad-case cost |
| `gold.v_fx_range` | Expected range per currency, 1 to 60 trading days |
| `gold.v_nfem_monthly` | Official rate by month |
| `gold.v_alert` | Alerts, last 60 days |
| `gold.v_pipeline_status` | Freshness and last-run health card |
| `gold.dim_date` | Date table with Nigerian business days |

Use `nfem_rate` for "published that day" and `nfem_rate_cf` for revaluation and
"rate as at" lookups on weekends and holidays.

## Maintenance

- Public holidays: weekdays the CBN skips are recorded as holidays automatically
  once it publishes the next rate. Nothing to maintain.
- Parallel and Verto rates are indicative/dealable quotes, not official rates.
  Keep accounting revaluations on NFEM.

## Report pages

| Page | What it answers |
|---|---|
| Summary | Rates as at any date for the six currencies, street premium, likely range, alerts |
| Payables and Bids | Owed, bought, on bid and still to bid; cost against budget and in the bad case; margin on each bank bid |
| Weekly and Monthly | Official rate and each currency by week; official rate by month with averages |
| Market Today | Latest rate, period changes, 90-day trend, last 14 days, likely range |
| Trend and Volatility | Any period: high, low, average, turnover, volatility |
| Other Currencies | CBN currencies rebased to 100 |
| Data Health | Freshness, last runs, alerts, data-quality warnings |

CAD is not published by the CBN; it is derived as CBN USD / ECB USD-CAD
(`ingest/global_rates_ingest.py`).

## Tests and audit

```
venv\Scripts\python.exe -m pip install -r requirements-dev.txt
venv\Scripts\python.exe -m pytest tests -q
venv\Scripts\python.exe quality\audit_report.py
```

The database tests are skipped unless `TEST_DATABASE_URL` points at an empty
throwaway database. Never point it at `ngn_fx`.
