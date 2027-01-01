# FX Desk: a daily currency app for importers

**Buy dollars today, or wait?** An end-to-end data project that collects exchange rates twice a day, checks them, and turns them into a decision screen for a finance team that pays suppliers in foreign currency.

`Python` → `PostgreSQL` → `App (HTML)` and `Power BI`

![Cover](images/01-cover.png)

> The rates are real. The suppliers, invoices and bank bids in the demo and images are **made up**.

## Try it

- **Live demo:** download [`demo/index.html`](demo/index.html) and open it in any browser. It is one file, works offline, and is frozen at 31 December 2026.
- **Video:** [watch the demo (MP4, 39 seconds)](media/fx-desk-demo.mp4)

## The idea in plain English

An importer earns in its own currency and pays suppliers in dollars, euros or yuan. Every morning someone asks the same three questions:

1. **What does a dollar cost today?**
2. **How much do we still have to buy, and by when?**
3. **What could waiting cost us?**

It was built first for Nigeria, where the question is hardest: the official and parallel market rates can be far apart, and banks do not always fill an order in full.

## What it does

![Buy today, or wait](images/05-price-it.png)

- **Opens with the decision.** Which invoice is due, what it costs today, and how much more it could cost.
- **Buy today, or wait?** Slide to a date and see what waiting could save and what it could cost.
- **Takes what is already bought off the invoice.** Each bank bid is matched to its supplier invoice.
- **Works in 11 home currencies.** Naira uses Central Bank of Nigeria and parallel market rates. The other ten use European Central Bank reference rates.
- **Sends an alert** when a target rate is reached, an invoice is close, the naira moves hard, or the data is late.

| | |
|---|---|
| ![One chart](images/03-chart.png) | ![Invoices](images/04-payables.png) |
| ![Home currencies](images/06-your-currency.png) | ![Phone](images/08-phone.png) |

## How it works

![How it runs](images/09-how-it-runs.png)

```
ingest/      CBN, ECB and parallel market rates, plus an Excel workbook of invoices, bids and targets
sql/         one schema: silver (cleaned), gold (views the app and Power BI read), ops (runs, alerts, issues)
pipeline/    alerts, notifications, backup, and the builder that writes the app as a single HTML file
quality/     weekly audit that compares stored rates with the central bank again
powerbi/     seven-page report and over 100 DAX measures, stored as text (PBIP)
tests/       75 tests, including the range and invoice arithmetic recomputed by hand
```

## Can the numbers be trusted?

![Data checks](images/10-data-checks.png)

- A rate more than 6% out of line with the days around it is held back and logged. In October 2025 the source table listed the yuan twice on two days, once at about ₦206 and once at about ₦85. Both days were left out.
- A wrong dollar figure is held back only when the central bank's other table disagrees with it, so a real devaluation is never hidden.
- The **likely range** is today's rate plus and minus the size of move that 9 in 10 moves stayed within over the last 250 trading days.

Back-test on central bank rates, using only days with a full year of history behind them. Share of days USD/NGN finished **above** the range (target 5%):

| Method | 1 day | 5 days | 10 days | 20 days |
|---|---|---|---|---|
| First version: separate 5th and 95th percentiles | 5.7% | 8.8% | 5.9% | 9.0% |
| **Current version: size of move, both ways** | 3.4% | 6.2% | 3.9% | 2.0% |

The first version carried last year's trend forward and set the high too low for a buyer, so it was replaced. Beyond 20 days there is too little separate history to judge, and the app says so. The range describes the recent past. It is not a forecast, and this is not financial advice.

## Power BI

![Power BI](images/11-power-bi.png)

## Run it yourself

Windows, Python 3.11 or later, PostgreSQL, and Power BI Desktop if you want the report.

```powershell
git clone https://github.com/adetonayusuf/FX-Desk-Currency-Dashboard.git
cd FX-Desk-Currency-Dashboard
powershell -ExecutionPolicy Bypass -File setup.ps1
```

Setup, alerts, scheduling and troubleshooting are in [docs/SETUP.md](docs/SETUP.md). Passwords and keys live only in `.env`, which is never committed.

## My role

I set the finance rules, the calculations and the design direction, and built it end to end with AI-assisted coding. Self-initiated project.

**Adetona Yusuf**, chartered accountant and data professional · [GitHub](https://github.com/adetonayusuf)

Licensed under [MIT](LICENSE). The embedded Public Sans font is under the SIL Open Font License 1.1.
