-- =====================================================================
-- NGN FX Pipeline - PostgreSQL schema
-- ---------------------------------------------------------------------
-- Layers
--   ref     : reference data (sources, currency label mapping, holidays,
--             alert settings)
--   bronze  : raw API payloads exactly as received
--   silver  : cleaned, typed, de-duplicated tables
--   ops     : pipeline runs, data-quality issues, your own FX bids
--   gold    : reporting views that Power BI connects to
--
-- The script is idempotent: safe to run again after changes.
--   psql "$DATABASE_URL" -f sql/schema.sql
--   (or: python ingest/cbn_ingest.py --init-db)
--
-- Rate convention for USD/NGN observations (all sources):
--   buy  = naira the dealer PAYS you for 1 USD   (you sell dollars)
--   sell = naira you PAY the dealer for 1 USD    (you buy dollars)
--   mid  = midpoint / central rate
--   close, vwap = market closing rate / volume-weighted average
-- =====================================================================

create schema if not exists ref;
create schema if not exists bronze;
create schema if not exists silver;
create schema if not exists ops;
create schema if not exists gold;

-- ---------------------------------------------------------------------
-- REF: rate sources
-- ---------------------------------------------------------------------
create table if not exists ref.source (
    source_code     text primary key,
    source_name     text not null,
    market_segment  text not null
        check (market_segment in ('official', 'bank', 'fintech', 'parallel', 'global')),
    priority        int  not null default 100,     -- lower = preferred within a segment
    is_executable   boolean not null default false, -- can you actually deal at this rate?
    url             text,
    notes           text,
    is_active       boolean not null default true
);

insert into ref.source (source_code, source_name, market_segment, priority, is_executable, url, notes) values
    ('CBN_NFEM',     'CBN NFEM daily rate (volume-weighted average)', 'official', 1,  false, 'https://www.cbn.gov.ng/rates/ExchRateByCurrency.html', 'Official rate of the day. Banks quote NAFEM = NFEM.'),
    ('CBN_XR',       'CBN exchange rates by currency',                'official', 2,  false, 'https://www.cbn.gov.ng/rates/ExchRateByCurrency.html', 'Buying / central / selling for ~13 currencies.'),
    ('FMDQ',         'FMDQ NAFEM / FX spot closing rate',             'official', 3,  false, 'https://fmdqgroup.com/exchange/',                       'Secondary check on the official close. Manual or subscription.'),
    ('BANK_QUOTE',   'Commercial bank quote (manual entry)',          'bank',     10, true,  null,                                                    'Quotes received from your banks.'),
    ('VERTO',        'Verto FX marketplace rate',                     'fintech',  20, true,  'https://www.verto.co',                                  'Dealable fintech/marketplace rate. Manual entry or client API.'),
    ('ABOKI_FOREX',  'Aboki Forex tracker',                           'parallel', 30, false, null,                                                    'Indicative street rate.'),
    ('NGNRATES',     'NgnRates (user-submitted average)',             'parallel', 31, false, null,                                                    'Indicative street rate.'),
    ('NAIRAMETRICS', 'Nairametrics trader survey',                    'parallel', 32, false, null,                                                    'Indicative street rate.'),
    ('MANUAL_BDC',   'Own BDC quote (manual entry)',                  'parallel', 33, true,  null,                                                    'Quote from a BDC you actually deal with.'),
    ('TWELVEDATA',   'Global mid-market rate (Twelve Data)',          'global',   40, false, 'https://twelvedata.com',                                'Cross-check only.'),
    ('NAIRATODAYRATES', 'Naira Today Rates (nairatodayrates.com)',      'parallel', 34, false, 'https://nairatodayrates.com',                          'Indicative street rate, updated hourly. USD, GBP, EUR, CAD. Collected automatically.')
on conflict (source_code) do nothing;

-- Licensed API, used only when MONIERATE_API_KEY is set in .env. Publishes one
-- mid-point per currency, so it cross-checks the street rate but never sets the
-- "lowest sell" or "best buy".
insert into ref.source (source_code, source_name, market_segment, priority, is_executable, url, notes) values
    ('MONIERATE', 'Monierate parallel mid (licensed API)', 'parallel', 35, false, 'https://monierate.com/api',
     'Parallel-market mid-point from the official API. Cross-check only.')
on conflict (source_code) do nothing;

-- Naira Today Rates: collection stopped 31 Dec 2026. Its terms of service do not
-- allow scraping, and its rates had not been updated since 23 Dec 2026.
-- Quotes already stored keep their history.
update ref.source
   set is_active = false,
       notes = 'Retired 31 Dec 2026: terms do not allow scraping; not updated since 23 Dec 2026.'
 where source_code = 'NAIRATODAYRATES';

-- Parallel sources collected automatically by ingest/parallel_rates_ingest.py
update ref.source
   set source_name = 'Aboki Forex (abokiforex.app)',
       url = 'https://abokiforex.app',
       notes = 'Indicative street rate. Dealer buy/sell, updated hourly. Collected automatically.'
 where source_code = 'ABOKI_FOREX';

-- ---------------------------------------------------------------------
-- REF: CBN currency labels -> ISO codes
-- The CBN publishes text labels ("US DOLLAR", "YUAN/RENMINBI" ...).
-- Unknown labels are auto-inserted by the ingest with iso_code NULL and
-- raised as a data-quality warning, so you can map them here.
-- ---------------------------------------------------------------------
create table if not exists ref.currency_label (
    cbn_label      text primary key,
    iso_code       text,
    currency_name  text,
    first_seen     timestamptz not null default now()
);

insert into ref.currency_label (cbn_label, iso_code, currency_name) values
    ('US DOLLAR',          'USD',  'US dollar'),
    ('POUNDS STERLING',    'GBP',  'Pound sterling'),
    ('EURO',               'EUR',  'Euro'),
    ('SWISS FRANC',        'CHF',  'Swiss franc'),
    ('YEN',                'JPY',  'Japanese yen'),
    ('CFA',                'XOF',  'West African CFA franc'),
    ('WAUA',               'WAUA', 'West African Unit of Account'),
    ('YUAN/RENMINBI',      'CNY',  'Chinese yuan renminbi'),
    ('DANISH KRONA',       'DKK',  'Danish krone'),
    ('RIYAL',              'SAR',  'Saudi riyal'),
    ('SOUTH AFRICAN RAND', 'ZAR',  'South African rand'),
    ('SDR',                'XDR',  'Special Drawing Rights'),
    ('CANADIAN DOLLAR',    'CAD',  'Canadian dollar'),
    ('UAE DIRHAM',         'AED',  'UAE dirham'),
    -- older spellings the CBN has used in its history
    ('POUND STERLING',     'GBP',  'Pound sterling'),
    ('JAPANESE YEN',       'JPY',  'Japanese yen'),
    ('DANISH KRONER',      'DKK',  'Danish krone')
on conflict (cbn_label) do update
    set iso_code      = excluded.iso_code,
        currency_name = excluded.currency_name
  where ref.currency_label.iso_code is null;

-- Labels that are not foreign currencies (or are unreadable) are ignored, not mapped.
alter table ref.currency_label add column if not exists is_ignored boolean not null default false;
insert into ref.currency_label (cbn_label, iso_code, currency_name, is_ignored) values
    ('NAIRA', null, 'Naira (not a foreign currency)', true),
    ('POESO', null, 'Unreadable historical label', true)
on conflict (cbn_label) do update set is_ignored = true, currency_name = excluded.currency_name;

-- ---------------------------------------------------------------------
-- REF: Nigerian public holidays (non-business days)
-- Fixed-date holidays are seeded for 2015-2030, plus Easter for 2024-2027.
-- ADD the Islamic holidays (Eid-el-Fitr, Eid-el-Kabir, Eid-el-Maulud)
-- and any ad-hoc FG-declared holidays each year once announced.
-- ---------------------------------------------------------------------
create table if not exists ref.ng_public_holiday (
    holiday_date  date primary key,
    holiday_name  text not null
);

insert into ref.ng_public_holiday (holiday_date, holiday_name)
select make_date(y, m, d), n
from generate_series(2015, 2030) as y
cross join (values
    (1, 1,  'New Year''s Day'),
    (5, 1,  'Workers'' Day'),
    (6, 12, 'Democracy Day'),
    (10, 1, 'Independence Day'),
    (12, 25, 'Christmas Day'),
    (12, 26, 'Boxing Day')
) as h(m, d, n)
on conflict (holiday_date) do nothing;

insert into ref.ng_public_holiday (holiday_date, holiday_name) values
    ('2024-03-29', 'Good Friday'), ('2024-04-01', 'Easter Monday'),
    ('2025-04-18', 'Good Friday'), ('2025-04-21', 'Easter Monday'),
    ('2026-04-03', 'Good Friday'), ('2026-04-06', 'Easter Monday'),
    ('2027-03-26', 'Good Friday'), ('2027-03-29', 'Easter Monday')
on conflict (holiday_date) do nothing;

-- Holidays confirmed by CBN non-publication (found by quality/audit_report.py).
-- Add each year's Islamic holidays here once the Federal Government declares them.
insert into ref.ng_public_holiday (holiday_date, holiday_name) values
    ('2025-03-31', 'Eid-el-Fitr'), ('2025-04-01', 'Eid-el-Fitr holiday'),
    ('2025-06-06', 'Eid-el-Kabir'), ('2025-06-09', 'Eid-el-Kabir holiday'),
    ('2025-07-15', 'National mourning day'),
    ('2025-09-05', 'Eid-el-Maulud'),
    ('2026-03-19', 'Eid-el-Fitr holiday'), ('2026-03-20', 'Eid-el-Fitr'),
    ('2026-05-27', 'Eid-el-Kabir'), ('2026-05-28', 'Eid-el-Kabir holiday'),
    ('2026-08-25', 'Eid-el-Maulud'),
    ('2026-12-28', 'Boxing Day holiday (observed)')
on conflict (holiday_date) do nothing;

-- ---------------------------------------------------------------------
-- REF: alert / data-quality thresholds (edit values, no code change)
-- ---------------------------------------------------------------------
create table if not exists ref.app_setting (
    setting_key    text primary key,
    setting_value  numeric not null,
    description    text
);

insert into ref.app_setting (setting_key, setting_value, description) values
    ('dod_move_alert_pct',          0.05, 'Warn when NFEM moves more than this fraction day-on-day (0.05 = 5%)'),
    ('xr_vs_nfem_divergence_pct',   0.02, 'Warn when CBN USD central rate differs from NFEM rate by more than this fraction'),
    ('premium_alert_pct',           0.05, 'Parallel premium over NFEM that triggers an alert flag'),
    ('parallel_high_conf_band_ngn', 10,   'Max NGN spread across parallel sources for HIGH confidence (needs 3+ sources)'),
    ('parallel_med_conf_band_ngn',  25,   'Max NGN spread across parallel sources for MEDIUM confidence (needs 2+ sources)'),
    ('stale_warn_business_days',    1,    'Warn when the latest NFEM date is this many business days behind'),
    ('stale_error_business_days',   3,    'Fail the run when the latest NFEM date is this many business days behind'),
    ('flat_rate_business_days',     5,    'Warn when NFEM is identical for this many consecutive published days'),
    ('bid_pending_alert_days',      14,   'Flag bank bids still pending after this many days'),
    ('alert_day_move_pct',          0.01, 'Alert when NFEM moves this much in a day (0.01 = 1%; happened on 23 of 515 days, Dec 2024 - Dec 2026)'),
    ('alert_week_move_pct',         0.02, 'Alert when NFEM moves this much over 5 trading days'),
    ('alert_premium_change_pts',    0.02, 'Alert when the street premium changes this much within 7 days (0.02 = 2 percentage points)'),
    ('payable_due_alert_days',      14,   'Alert when an uncovered payable falls due within this many days'),
    ('street_stale_hours',          48,   'Alert when no fresh street rate has been collected for this many hours')
on conflict (setting_key) do nothing;

-- ---------------------------------------------------------------------
-- BRONZE: raw payloads
-- ---------------------------------------------------------------------
create table if not exists bronze.raw_payload (
    payload_id      bigserial primary key,
    source_code     text not null references ref.source (source_code),
    endpoint_url    text not null,
    fetched_at      timestamptz not null default now(),
    http_status     int,
    record_count    int,
    payload_sha256  text not null,
    payload         jsonb not null,
    unique (endpoint_url, payload_sha256)
);

-- ---------------------------------------------------------------------
-- SILVER: CBN NFEM daily (official USD/NGN)
-- ---------------------------------------------------------------------
create table if not exists silver.cbn_nfem_daily (
    rate_date                 date primary key,
    weighted_avg_rate         numeric(18,4),   -- the NFEM rate (official rate of the day)
    closing_rate              numeric(18,4),
    highest_rate              numeric(18,4),
    lowest_rate               numeric(18,4),
    simple_avg_rate           numeric(18,4),
    nfem_total_turnover_usd   numeric(20,2),
    interbank_turnover_usd    numeric(20,2),
    no_of_deals               int,
    no_of_deals_interbank     int,
    cbn_record_id             bigint,
    loaded_at                 timestamptz not null default now(),
    updated_at                timestamptz not null default now()
);

-- ---------------------------------------------------------------------
-- SILVER: CBN exchange rates by currency (NGN per 1 unit of currency)
-- ---------------------------------------------------------------------
create table if not exists silver.cbn_exchange_rate (
    rate_date       date not null,
    cbn_label       text not null references ref.currency_label (cbn_label),
    buying_rate     numeric(18,4),
    central_rate    numeric(18,4),
    selling_rate    numeric(18,4),
    cbn_record_id   bigint,
    loaded_at       timestamptz not null default now(),
    updated_at      timestamptz not null default now(),
    primary key (rate_date, cbn_label)
);

-- ---------------------------------------------------------------------
-- SILVER: generic rate observations for every non-CBN source
-- (FMDQ, Verto, bank quotes, parallel trackers, own BDC quotes, global)
-- Load by script or by a manual-entry sheet.
-- ---------------------------------------------------------------------
create table if not exists silver.fx_rate_observation (
    obs_id        bigserial primary key,
    rate_date     date not null,
    observed_at   timestamptz not null default now(),
    source_code   text not null references ref.source (source_code),
    base_ccy      text not null default 'USD',
    quote_ccy     text not null default 'NGN',
    rate_type     text not null check (rate_type in ('buy', 'sell', 'mid', 'close', 'vwap')),
    rate          numeric(18,4) not null check (rate > 0),
    location      text not null default '',     -- e.g. 'Lagos', 'Abuja', 'Kano'
    entered_by    text,
    notes         text,
    loaded_at     timestamptz not null default now(),
    unique (source_code, base_ccy, quote_ccy, rate_date, observed_at, rate_type, location)
);

create index if not exists ix_fx_obs_date_source
    on silver.fx_rate_observation (rate_date, source_code);

-- ---------------------------------------------------------------------
-- OPS: your own FX bids through commercial banks
-- ---------------------------------------------------------------------
create table if not exists ops.fx_bid (
    bid_id             bigserial primary key,
    bid_date           date not null,
    bank_name          text not null,
    ecd_reference      text,
    form_m_number      text,
    supplier_name      text,
    invoice_number     text,
    purpose            text default 'Raw materials import',
    currency           text not null default 'USD',
    amount_requested   numeric(18,2) not null check (amount_requested > 0),
    bid_rate           numeric(18,4),
    amount_allocated   numeric(18,2) check (amount_allocated >= 0),
    executed_rate      numeric(18,4),
    bank_charges_ngn   numeric(18,2) default 0,
    settlement_date    date,
    status             text not null default 'pending'
        check (status in ('pending', 'allocated', 'partial', 'rejected', 'cancelled')),
    notes              text,
    created_at         timestamptz not null default now(),
    updated_at         timestamptz not null default now(),
    check (settlement_date is null or settlement_date >= bid_date)
);

create index if not exists ix_fx_bid_date on ops.fx_bid (bid_date);

-- row_key links a bid to its row in data/manual/NGN FX Inputs.xlsx (NULL = entered by SQL)
alter table ops.fx_bid add column if not exists row_key text;
create unique index if not exists ux_fx_bid_row_key on ops.fx_bid (row_key);
-- which invoice the dollars are for: the Ref of a row in Payables (optional)
alter table ops.fx_bid add column if not exists payable_ref text;

-- ---------------------------------------------------------------------
-- OPS: foreign-currency payables (supplier invoices still to be paid)
-- ---------------------------------------------------------------------
create table if not exists ops.fx_payable (
    row_key         text primary key,            -- the Ref column in the workbook
    supplier_name   text not null,
    invoice_number  text,
    currency        text not null default 'USD',
    amount          numeric(18,2) not null check (amount > 0),
    amount_covered  numeric(18,2) not null default 0 check (amount_covered >= 0),
    due_date        date not null,
    budget_rate     numeric(18,4) check (budget_rate > 0),
    form_m_number   text,
    status          text not null default 'open' check (status in ('open', 'paid', 'cancelled')),
    notes           text,
    created_at      timestamptz not null default now(),
    updated_at      timestamptz not null default now()
);

-- ---------------------------------------------------------------------
-- OPS: alerts raised by pipeline/alerts.py (one per code per day)
-- ---------------------------------------------------------------------
create table if not exists ops.alert (
    alert_id     bigserial primary key,
    alert_date   date not null,
    alert_code   text not null,
    severity     text not null check (severity in ('info', 'warning', 'critical')),
    title        text not null,
    detail       text,
    created_at   timestamptz not null default now(),
    notified_at  timestamptz,
    unique (alert_date, alert_code)
);

-- What has already been sent, so the same thing is not sent twice.
create table if not exists ops.alert_sent (
    sent_key  text primary key,
    sent_at   timestamptz not null default now()
);

-- Your own target rates (Rate alerts sheet of the inputs workbook).
-- hit_at is set when the target is reached and cleared when the rate moves back,
-- so each crossing is notified once.
create table if not exists ops.rate_target (
    row_key      text primary key,
    currency     text not null,
    market       text not null default 'official' check (market in ('official', 'street')),
    direction    text not null check (direction in ('above', 'below')),
    target_rate  numeric(18,4) not null check (target_rate > 0),
    is_active    text not null default 'yes' check (is_active in ('yes', 'no')),
    notes        text,
    hit_at       timestamptz,
    created_at   timestamptz not null default now(),
    updated_at   timestamptz not null default now()
);

-- Which version of this file the database was last built from (run_pipeline.py
-- compares it and re-applies the schema automatically after an update).
create table if not exists ops.schema_state (
    id          int primary key default 1 check (id = 1),
    sha256      text not null,
    applied_at  timestamptz not null default now()
);

-- ---------------------------------------------------------------------
-- OPS: pipeline runs and data-quality issues
-- ---------------------------------------------------------------------
create table if not exists ops.pipeline_run (
    run_id          bigserial primary key,
    pipeline        text not null,
    mode            text not null,
    started_at      timestamptz not null default now(),
    finished_at     timestamptz,
    status          text not null default 'running'
        check (status in ('running', 'success', 'warning', 'failed')),
    rows_inserted   int default 0,
    rows_updated    int default 0,
    message         text
);

create table if not exists ops.data_quality_issue (
    issue_id     bigserial primary key,
    run_id       bigint references ops.pipeline_run (run_id),
    check_name   text not null,
    severity     text not null check (severity in ('info', 'warning', 'error')),
    rate_date    date,
    detail       text not null,
    created_at   timestamptz not null default now()
);

create index if not exists ix_dq_run on ops.data_quality_issue (run_id);

-- ---------------------------------------------------------------------
-- REF + SILVER: summary currencies and global reference rates
-- The CBN does not publish CAD. CAD is derived as a cross rate:
--   CBN USD rate / ECB USD-CAD reference rate (via frankfurter.dev).
-- ---------------------------------------------------------------------
insert into ref.source (source_code, source_name, market_segment, priority, is_executable, url, notes) values
    ('ECB_REF', 'ECB reference rate (Frankfurter API)', 'global', 41, false, 'https://frankfurter.dev', 'Used to derive CBN-equivalent rates for currencies the CBN does not publish (CAD).')
on conflict (source_code) do nothing;

create table if not exists ref.summary_currency (
    iso_code      text primary key,
    display_name  text not null,
    sort_order    int  not null,
    derive_from   text,          -- NULL = CBN publishes it; 'USD' = cross rate via USD
    is_active     boolean not null default true
);

insert into ref.summary_currency (iso_code, display_name, sort_order, derive_from) values
    ('USD', 'USD - US dollar',               1, null),
    ('GBP', 'GBP - Pound sterling',          2, null),
    ('EUR', 'EUR - Euro',                    3, null),
    ('CNY', 'CNY - Chinese yuan (RMB)',      4, null),
    ('XOF', 'XOF - West African CFA franc',  5, null),
    ('CAD', 'CAD - Canadian dollar',         6, 'USD')
on conflict (iso_code) do nothing;

create table if not exists silver.global_fx_rate (
    rate_date    date not null,
    base_ccy     text not null,
    quote_ccy    text not null,
    rate         numeric(18,6) not null check (rate > 0),   -- quote units per 1 base
    source_code  text not null references ref.source (source_code),
    loaded_at    timestamptz not null default now(),
    primary key (rate_date, base_ccy, quote_ccy, source_code)
);

-- The CBN sometimes publishes one currency's rate under another's name (CFA at
-- 1,958.95 on 27 Nov 2025, yuan at 85.19 on 6 Oct 2025). Such rows are kept as
-- published but marked, and every gold view skips them and carries the previous
-- rate forward. A row is marked when its rate against the dollar is more than
-- 6% away from the median of the 5 published days on each side. Real moves of
-- that size in a day do not happen in these currencies; the genuine ones since
-- Dec 2024 are 5.2% or less, the errors 7.1% or more. The dollar itself is
-- checked against NFEM separately.
alter table silver.cbn_exchange_rate add column if not exists is_suspect boolean not null default false;

-- The dollar. The CBN publishes it twice: in the NFEM series and in the exchange
-- rate table. A figure more than 15% away from the published days around it is
-- held back ONLY when the other table does not agree with it within 5%. A real
-- devaluation shows in both, so it is never hidden; a typing error is.
alter table silver.cbn_nfem_daily add column if not exists is_suspect boolean not null default false;

create or replace function silver.flag_suspect_usd() returns int
language sql
as $$
    with x as materialized (
        select n.rate_date, n.weighted_avg_rate as nfem, e.cbn_label, e.central_rate as xr,
               row_number() over (order by n.rate_date) as rn
        from silver.cbn_nfem_daily n
        left join (silver.cbn_exchange_rate e join ref.currency_label l on l.cbn_label = e.cbn_label and l.iso_code = 'USD')
               on e.rate_date = n.rate_date and e.central_rate > 0
        where n.weighted_avg_rate > 0
    ),
    m as (
        select x.rate_date, x.nfem, x.xr, x.cbn_label, percentile_cont(0.5) within group (order by y.nfem) as mid
        from x join x y on y.rn between x.rn - 5 and x.rn + 5 and y.rn <> x.rn
        group by x.rate_date, x.nfem, x.xr, x.cbn_label
        having count(*) >= 4
    ),
    f as (
        select rate_date, cbn_label,
               abs(nfem / mid - 1) > 0.15 and coalesce(abs(xr / nfem - 1) > 0.05, true)          as nfem_bad,
               coalesce(abs(xr / mid - 1) > 0.15 and abs(xr / nfem - 1) > 0.05, false)            as xr_bad
        from m
    ),
    u1 as (
        update silver.cbn_nfem_daily n set is_suspect = f.nfem_bad from f
        where n.rate_date = f.rate_date and n.is_suspect is distinct from f.nfem_bad returning 1
    ),
    u2 as (
        update silver.cbn_exchange_rate e set is_suspect = f.xr_bad from f
        where e.rate_date = f.rate_date and e.cbn_label = f.cbn_label and e.is_suspect is distinct from f.xr_bad returning 1
    )
    select ((select count(*) from u1) + (select count(*) from u2))::int;
$$;

create or replace function silver.flag_suspect_rates() returns int
language sql
as $$
    with x as materialized (
        select e.cbn_label, e.rate_date,
               e.buying_rate / n.weighted_avg_rate  as b,
               e.central_rate / n.weighted_avg_rate as c,
               e.selling_rate / n.weighted_avg_rate as s,
               row_number() over (partition by e.cbn_label order by e.rate_date) as rn
        from silver.cbn_exchange_rate e
        join silver.cbn_nfem_daily n on n.rate_date = e.rate_date and n.weighted_avg_rate > 0
        join ref.currency_label l on l.cbn_label = e.cbn_label and l.iso_code is not null and l.iso_code <> 'USD'
        where e.central_rate > 0 and not n.is_suspect
    ),
    m as (
        select x.cbn_label, x.rate_date, x.b, x.c, x.s,
               percentile_cont(0.5) within group (order by y.c) as mid
        from x join x y on y.cbn_label = x.cbn_label and y.rn between x.rn - 5 and x.rn + 5 and y.rn <> x.rn
        group by x.cbn_label, x.rate_date, x.b, x.c, x.s
        having count(*) >= 4
    ),
    f as (
        select cbn_label, rate_date,
               greatest(abs(b / mid - 1), abs(c / mid - 1), abs(s / mid - 1)) > 0.06 as bad
        from m
    ),
    u as (
        update silver.cbn_exchange_rate e set is_suspect = coalesce(f.bad, false)
        from f
        where e.cbn_label = f.cbn_label and e.rate_date = f.rate_date and e.is_suspect is distinct from coalesce(f.bad, false)
        returning 1
    )
    select count(*)::int from u;
$$;

create index if not exists ix_cbn_xr_label_date on silver.cbn_exchange_rate (cbn_label, rate_date);

-- ---------------------------------------------------------------------
-- GOLD: date dimension (table, refreshed by function)
-- ---------------------------------------------------------------------
create table if not exists gold.dim_date (
    date_key              date primary key,
    year                  int not null,
    quarter               int not null,
    month                 int not null,
    month_name            text not null,
    year_month            text not null,     -- '2026-12'
    week_of_year          int not null,      -- ISO week
    day_of_week           int not null,      -- ISO: 1 = Monday ... 7 = Sunday
    day_name              text not null,
    is_weekend            boolean not null,
    is_ng_public_holiday  boolean not null,
    holiday_name          text,
    is_business_day       boolean not null
);

create or replace function gold.refresh_dim_date(p_start date, p_end date)
returns int
language sql
as $$
    with ins as (
        insert into gold.dim_date (
            date_key, year, quarter, month, month_name, year_month, week_of_year,
            day_of_week, day_name, is_weekend, is_ng_public_holiday, holiday_name, is_business_day
        )
        select
            d::date,
            extract(year from d)::int,
            extract(quarter from d)::int,
            extract(month from d)::int,
            trim(to_char(d, 'Month')),
            to_char(d, 'YYYY-MM'),
            extract(week from d)::int,
            extract(isodow from d)::int,
            trim(to_char(d, 'Day')),
            extract(isodow from d) in (6, 7),
            h.holiday_date is not null,
            h.holiday_name,
            extract(isodow from d) not in (6, 7) and h.holiday_date is null
        from generate_series(p_start, p_end, interval '1 day') as d
        left join ref.ng_public_holiday h on h.holiday_date = d::date
        on conflict (date_key) do update set
            is_ng_public_holiday = excluded.is_ng_public_holiday,
            holiday_name         = excluded.holiday_name,
            is_business_day      = excluded.is_business_day
        returning 1
    )
    select count(*)::int from ins;
$$;

select gold.refresh_dim_date('2015-01-01', '2030-12-31');

-- ---------------------------------------------------------------------
-- GOLD: views (dropped and recreated so column changes never block)
-- ---------------------------------------------------------------------
drop view if exists silver.v_nfem cascade;
drop view if exists gold.v_ccy_weekly cascade;
drop view if exists gold.v_nfem_weekly cascade;
drop view if exists gold.v_alert cascade;
drop view if exists gold.v_fx_payable cascade;
drop view if exists gold.v_fx_range cascade;
drop view if exists gold.v_nfem_monthly cascade;
drop view if exists gold.v_ccy_daily cascade;
drop view if exists gold.v_dq_recent cascade;
drop view if exists gold.v_pipeline_status cascade;
drop view if exists gold.v_fx_bid cascade;
drop view if exists gold.v_fx_bid_link cascade;
drop view if exists gold.v_fx_daily_usd cascade;
drop view if exists gold.v_parallel_daily cascade;
drop view if exists gold.v_source_daily_usd cascade;
drop view if exists gold.v_cbn_exchange_rate cascade;
drop view if exists gold.v_nfem_daily cascade;

select silver.flag_suspect_usd();
select silver.flag_suspect_rates();

-- NFEM rows accepted as plausible (see silver.flag_suspect_usd)
create view silver.v_nfem as select * from silver.cbn_nfem_daily where not is_suspect;

-- NFEM daily with changes, moving averages and volatility.
-- Windows count PUBLISHED trading days (ma_30td = last 30 trading days).
create view gold.v_nfem_daily as
with base as (
    select
        n.*,
        lag(n.weighted_avg_rate) over (order by n.rate_date) as prev_rate,
        lag(n.rate_date)         over (order by n.rate_date) as prev_rate_date
    from silver.v_nfem n
    where n.weighted_avg_rate is not null and n.weighted_avg_rate > 0
),
r as (
    select
        b.*,
        b.weighted_avg_rate - b.prev_rate                 as dod_change_ngn,
        round(b.weighted_avg_rate / nullif(b.prev_rate, 0) - 1, 10) as dod_change_pct,
        round(ln(b.weighted_avg_rate / nullif(b.prev_rate, 0)), 10) as log_return
    from base b
)
select
    rate_date,
    weighted_avg_rate                     as nfem_rate,
    closing_rate,
    highest_rate,
    lowest_rate,
    simple_avg_rate,
    highest_rate - lowest_rate            as intraday_range_ngn,
    nullif(nfem_total_turnover_usd, 0)    as nfem_total_turnover_usd,   -- 0 = not yet published by the CBN
    nullif(interbank_turnover_usd, 0)     as interbank_turnover_usd,
    nullif(no_of_deals, 0)                as no_of_deals,
    nullif(no_of_deals_interbank, 0)      as no_of_deals_interbank,
    prev_rate_date,
    prev_rate,
    dod_change_ngn,
    dod_change_pct,
    log_return,
    round(avg(weighted_avg_rate) over w7, 4)          as ma_7td,
    round(avg(weighted_avg_rate) over w30, 4)         as ma_30td,
    round(avg(weighted_avg_rate) over w90, 4)         as ma_90td,
    round(stddev_samp(log_return) over w30, 10)       as vol_30td_daily,
    round(stddev_samp(log_return) over w30 * sqrt(252::numeric), 10) as vol_30td_annualised,
    round(avg(nullif(nfem_total_turnover_usd, 0)) over w30, 2) as avg_turnover_30td_usd
from r
window
    w7  as (order by rate_date rows between 6 preceding and current row),
    w30 as (order by rate_date rows between 29 preceding and current row),
    w90 as (order by rate_date rows between 89 preceding and current row);

-- CBN rates by currency with ISO codes.
create view gold.v_cbn_exchange_rate as
select
    x.rate_date,
    x.cbn_label,
    coalesce(c.iso_code, x.cbn_label) as currency_code,
    c.currency_name,
    x.buying_rate,
    x.central_rate,
    x.selling_rate,
    x.selling_rate - x.buying_rate    as spread_ngn,
    (c.iso_code is null)              as is_unmapped
from silver.cbn_exchange_rate x
left join ref.currency_label c on c.cbn_label = x.cbn_label
where not x.is_suspect;

-- Latest observation of the day per source / rate type / location (USD/NGN).
create view gold.v_source_daily_usd as
select distinct on (o.rate_date, o.source_code, o.rate_type, o.location)
    o.rate_date,
    o.source_code,
    s.source_name,
    s.market_segment,
    s.is_executable,
    o.rate_type,
    o.location,
    o.rate,
    o.observed_at
from silver.fx_rate_observation o
join ref.source s on s.source_code = o.source_code
where o.base_ccy = 'USD' and o.quote_ccy = 'NGN'
order by o.rate_date, o.source_code, o.rate_type, o.location, o.observed_at desc;

-- Parallel market triangulation: median across sources, range, confidence.
create view gold.v_parallel_daily as
with per_source as (
    select rate_date, source_code, rate_type, avg(rate) as rate
    from gold.v_source_daily_usd
    where market_segment = 'parallel'
    group by rate_date, source_code, rate_type
),
agg as (
    select
        rate_date,
        (percentile_cont(0.5) within group (order by rate) filter (where rate_type = 'sell'))::numeric(18,4) as parallel_sell_median,
        min(rate) filter (where rate_type = 'sell')                                        as parallel_sell_min,
        max(rate) filter (where rate_type = 'sell')                                        as parallel_sell_max,
        (percentile_cont(0.5) within group (order by rate) filter (where rate_type = 'buy'))::numeric(18,4)  as parallel_buy_median,
        min(rate) filter (where rate_type = 'buy')                                         as parallel_buy_min,
        max(rate) filter (where rate_type = 'buy')                                         as parallel_buy_max,
        count(distinct source_code) filter (where rate_type = 'sell')                      as n_sell_sources,
        count(distinct source_code)                                                        as n_sources
    from per_source
    group by rate_date
)
select
    a.*,
    a.parallel_sell_max - a.parallel_sell_min as parallel_sell_band_ngn,
    case
        when a.n_sell_sources >= 3
         and a.parallel_sell_max - a.parallel_sell_min <= (select setting_value from ref.app_setting where setting_key = 'parallel_high_conf_band_ngn')
            then 'high'
        when a.n_sell_sources >= 2
         and a.parallel_sell_max - a.parallel_sell_min <= (select setting_value from ref.app_setting where setting_key = 'parallel_med_conf_band_ngn')
            then 'medium'
        when a.n_sell_sources >= 1 then 'low'
        else 'none'
    end as parallel_confidence
from agg a;

-- One row per CALENDAR day: the main table for Power BI.
-- *_cf columns carry the last published rate forward over weekends and
-- holidays (use these for revaluation and "rate as at" lookups).
create view gold.v_fx_daily_usd as
with bounds as (
    select min(rate_date) as start_date from silver.v_nfem
),
fmdq as (
    select rate_date, avg(rate) as fmdq_close
    from gold.v_source_daily_usd
    where source_code = 'FMDQ' and rate_type in ('close', 'vwap')
    group by rate_date
),
verto as (
    select rate_date,
           avg(rate) filter (where rate_type = 'buy')  as verto_buy,
           avg(rate) filter (where rate_type = 'sell') as verto_sell
    from gold.v_source_daily_usd
    where source_code = 'VERTO'
    group by rate_date
),
bank as (
    select rate_date,
           avg(rate) filter (where rate_type = 'sell') as bank_sell_avg
    from gold.v_source_daily_usd
    where market_segment = 'bank'
    group by rate_date
),
usd_xr as (
    select x.rate_date, x.buying_rate, x.central_rate, x.selling_rate
    from silver.cbn_exchange_rate x
    join ref.currency_label c on c.cbn_label = x.cbn_label
    where c.iso_code = 'USD'
)
select
    d.date_key                     as rate_date,
    d.is_business_day,
    d.is_weekend,
    d.is_ng_public_holiday,
    n.weighted_avg_rate            as nfem_rate,              -- NULL when not published that day
    nf.rate_date                   as nfem_rate_date_used,
    nf.weighted_avg_rate           as nfem_rate_cf,
    n.closing_rate                 as nfem_closing_rate,
    n.highest_rate                 as nfem_highest_rate,
    n.lowest_rate                  as nfem_lowest_rate,
    nullif(n.nfem_total_turnover_usd, 0) as nfem_total_turnover_usd,
    u.buying_rate                  as cbn_usd_buying,
    u.central_rate                 as cbn_usd_central,
    u.selling_rate                 as cbn_usd_selling,
    f.fmdq_close,
    v.verto_buy,
    v.verto_sell,
    b.bank_sell_avg,
    p.parallel_sell_median,
    p.parallel_buy_median,
    p.parallel_sell_min,
    p.parallel_sell_max,
    p.n_sell_sources,
    coalesce(p.parallel_confidence, 'none') as parallel_confidence,
    p.parallel_sell_median - nf.weighted_avg_rate              as parallel_premium_ngn,
    round(p.parallel_sell_median / nullif(nf.weighted_avg_rate, 0) - 1, 10) as parallel_premium_pct,
    v.verto_sell - nf.weighted_avg_rate                        as verto_premium_ngn,
    round(v.verto_sell / nullif(nf.weighted_avg_rate, 0) - 1, 10) as verto_premium_pct,
    (p.parallel_sell_median / nullif(nf.weighted_avg_rate, 0) - 1)
        > (select setting_value from ref.app_setting where setting_key = 'premium_alert_pct')
                                                               as premium_alert
from gold.dim_date d
cross join bounds
left join silver.v_nfem n on n.rate_date = d.date_key
left join lateral (
    select x.rate_date, x.weighted_avg_rate
    from silver.v_nfem x
    where x.rate_date <= d.date_key and x.weighted_avg_rate is not null
    order by x.rate_date desc
    limit 1
) nf on true
left join usd_xr u on u.rate_date = d.date_key
left join fmdq   f on f.rate_date = d.date_key
left join verto  v on v.rate_date = d.date_key
left join bank   b on b.rate_date = d.date_key
left join gold.v_parallel_daily p on p.rate_date = d.date_key
where d.date_key >= bounds.start_date
  and d.date_key <= current_date;

-- Data freshness and health card for the report.
-- Timestamps are converted to Lagos time (WAT) so Power BI shows local times.
create view gold.v_pipeline_status as
with last_run as (
    select distinct on (pipeline) *
    from ops.pipeline_run
    order by pipeline, run_id desc
)
select
    (select max(rate_date) from silver.v_nfem)                       as latest_nfem_date,
    (select max(rate_date) from silver.cbn_exchange_rate)                    as latest_cbn_xr_date,
    (select max(rate_date) from silver.fx_rate_observation o
       join ref.source s using (source_code) where s.market_segment = 'parallel') as latest_parallel_date,
    (select max(rate_date) from silver.fx_rate_observation where source_code = 'VERTO') as latest_verto_date,
    (select max(rate_date) from silver.global_fx_rate)                      as latest_cross_rate_date,
    c.run_id                                          as last_run_id,
    (c.started_at  at time zone 'Africa/Lagos')       as last_run_started_wat,
    (c.finished_at at time zone 'Africa/Lagos')       as last_run_finished_wat,
    c.status                                          as last_run_status,
    c.message                                         as last_run_message,
    (select count(*) from ops.data_quality_issue i where i.run_id = c.run_id and i.severity = 'warning') as last_run_warnings,
    (select count(*) from ops.data_quality_issue i where i.run_id = c.run_id and i.severity = 'error')   as last_run_errors,
    ((select max(finished_at) from ops.pipeline_run
       where pipeline = 'cbn_ingest' and status in ('success', 'warning'))
        at time zone 'Africa/Lagos')                  as last_good_run_wat,
    g.status                                          as cross_rates_status,
    (g.finished_at at time zone 'Africa/Lagos')       as cross_rates_finished_wat,
    q.status                                          as quotes_status,
    (q.finished_at at time zone 'Africa/Lagos')       as quotes_finished_wat,
    pr.status                                         as parallel_status,
    (pr.finished_at at time zone 'Africa/Lagos')      as parallel_finished_wat,
    pr.message                                        as parallel_message
from (select 1) one
left join last_run c  on c.pipeline  = 'cbn_ingest'
left join last_run g  on g.pipeline  = 'global_rates'
left join last_run q  on q.pipeline  = 'manual_quotes'
left join last_run pr on pr.pipeline = 'parallel_rates';

-- Data-quality issues from the last 30 days (warnings and errors), newest first.
create view gold.v_dq_recent as
select
    i.issue_id,
    i.run_id,
    (r.started_at at time zone 'Africa/Lagos') as run_started_wat,
    r.mode,
    r.status as run_status,
    i.check_name,
    i.severity,
    i.rate_date,
    i.detail
from ops.data_quality_issue i
join ops.pipeline_run r on r.run_id = i.run_id
where i.severity in ('warning', 'error')
  and i.created_at >= now() - interval '30 days'
  -- the one-off history load reports CBN anomalies from past years
  -- (duplicate rows, buy > sell); they are kept in ops.data_quality_issue and
  -- in the audit report, but are not open operational issues
  and r.mode <> 'backfill'
  and (i.rate_date is null or i.rate_date >= (i.created_at at time zone 'Africa/Lagos')::date - 60)
  -- sources that have been retired
  and not exists (select 1 from ref.source rs where not rs.is_active and i.detail like rs.source_code || ' %')
  -- an unmapped CBN label that has since been mapped (or ignored) is fixed
  and not (
      i.check_name = 'unmapped_currency'
      and exists (
          select 1 from ref.currency_label c
          where (c.iso_code is not null or c.is_ignored)
            and i.detail like 'CBN label ''' || c.cbn_label || '''%'
      )
  );

-- One row per calendar day per summary currency (USD, GBP, EUR, CNY, XOF, CAD).
-- CBN rates are carried forward over weekends and holidays (cbn_rate_date says
-- which day they come from). Parallel and Verto values are only filled on days
-- with quotes; the report looks back up to 7 days for the latest quote.
create view gold.v_ccy_daily as
with bounds as (
    select min(rate_date) as start_date from silver.v_nfem
),
cal as (
    select d.date_key as rate_date
    from gold.dim_date d cross join bounds
    where d.date_key >= bounds.start_date and d.date_key <= current_date
),
quotes as (   -- latest quote of the day per source / currency / side (any location)
    select distinct on (o.rate_date, o.base_ccy, o.source_code, o.rate_type)
           o.rate_date, o.base_ccy, o.source_code, s.source_name, s.market_segment, o.rate_type, o.rate
    from silver.fx_rate_observation o
    join ref.source s on s.source_code = o.source_code
    where o.quote_ccy = 'NGN' and o.rate_type in ('buy', 'sell')
    order by o.rate_date, o.base_ccy, o.source_code, o.rate_type, o.observed_at desc
),
par_sell as (
    select distinct on (rate_date, base_ccy)
           rate_date, base_ccy, rate as par_sell_min, source_name as par_sell_min_source
    from quotes where market_segment = 'parallel' and rate_type = 'sell'
    order by rate_date, base_ccy, rate asc
),
par_buy as (
    select distinct on (rate_date, base_ccy)
           rate_date, base_ccy, rate as par_buy_max, source_name as par_buy_max_source
    from quotes where market_segment = 'parallel' and rate_type = 'buy'
    order by rate_date, base_ccy, rate desc
),
par_n as (
    select rate_date, base_ccy, count(distinct source_code)::int as par_sources
    from quotes where market_segment = 'parallel'
    group by rate_date, base_ccy
),
verto as (
    select rate_date, base_ccy,
           max(rate) filter (where rate_type = 'buy')  as verto_buy,
           max(rate) filter (where rate_type = 'sell') as verto_sell
    from quotes where source_code = 'VERTO'
    group by rate_date, base_ccy
),
base as (
    select
        cal.rate_date,
        sc.iso_code,
        sc.display_name,
        sc.sort_order,
        (sc.derive_from is not null)                          as is_derived,
        cb.rate_date                                          as cbn_rate_date,
        gx.rate_date                                          as cross_rate_date,
        gx.rate                                               as cross_rate,
        case when sc.derive_from is null then cb.buying_rate  else cb.buying_rate  / nullif(gx.rate, 0) end as cbn_buying_raw,
        case when sc.derive_from is null then cb.central_rate else cb.central_rate / nullif(gx.rate, 0) end as cbn_central_raw,
        case when sc.derive_from is null then cb.selling_rate else cb.selling_rate / nullif(gx.rate, 0) end as cbn_selling_raw
    from cal
    cross join ref.summary_currency sc
    left join lateral (
        select x.rate_date, x.buying_rate, x.central_rate, x.selling_rate
        from silver.cbn_exchange_rate x
        join ref.currency_label c on c.cbn_label = x.cbn_label
        where c.iso_code = coalesce(sc.derive_from, sc.iso_code)
          and not x.is_suspect
          and x.rate_date <= cal.rate_date
        order by x.rate_date desc
        limit 1
    ) cb on true
    left join lateral (
        select g.rate_date, g.rate
        from silver.global_fx_rate g
        where sc.derive_from is not null
          and g.base_ccy = sc.derive_from and g.quote_ccy = sc.iso_code
          and g.rate_date <= cal.rate_date
        order by g.rate_date desc
        limit 1
    ) gx on true
    where sc.is_active
)
select
    b.rate_date,
    b.iso_code,
    b.display_name,
    b.sort_order,
    b.is_derived,
    b.cbn_rate_date,
    b.cross_rate_date,
    b.cross_rate,
    round(b.cbn_buying_raw, 4)                                      as cbn_buying,
    round(b.cbn_central_raw, 4)                                     as cbn_central,
    round(b.cbn_selling_raw, 4)                                     as cbn_selling,
    ps.par_sell_min,
    ps.par_sell_min_source,
    pb.par_buy_max,
    pb.par_buy_max_source,
    pn.par_sources,
    round(ps.par_sell_min / nullif(b.cbn_selling_raw, 0) - 1, 10)   as par_premium_pct,
    v.verto_buy,
    v.verto_sell,
    round(v.verto_sell / nullif(b.cbn_selling_raw, 0) - 1, 10)      as verto_premium_pct
from base b
left join par_sell ps on ps.rate_date = b.rate_date and ps.base_ccy = b.iso_code
left join par_buy  pb on pb.rate_date = b.rate_date and pb.base_ccy = b.iso_code
left join par_n    pn on pn.rate_date = b.rate_date and pn.base_ccy = b.iso_code
left join verto    v  on v.rate_date  = b.rate_date and v.base_ccy  = b.iso_code;

-- Weekly summary of the official NFEM rate (Monday-Friday weeks, published days only).
-- week_label sorts chronologically as text: "2026-W51 | 14 Dec to 18 Dec".
create view gold.v_nfem_weekly as
with d as (
    select
        n.rate_date,
        date_trunc('week', n.rate_date)::date                               as week_start,
        n.weighted_avg_rate                                                 as r,
        n.highest_rate,
        n.lowest_rate,
        nullif(n.nfem_total_turnover_usd, 0)                                as turnover,
        nullif(n.no_of_deals, 0)                                            as deals,
        ln(n.weighted_avg_rate / lag(n.weighted_avg_rate) over (order by n.rate_date)) as lr
    from silver.v_nfem n
    where n.weighted_avg_rate > 0
),
w as (
    select
        week_start,
        min(rate_date)                                   as first_date,
        max(rate_date)                                   as last_date,
        count(*)::int                                    as trading_days,
        (array_agg(r order by rate_date))[1]             as open_rate,
        (array_agg(r order by rate_date desc))[1]        as close_rate,
        max(highest_rate)                                as high_rate,
        min(lowest_rate)                                 as low_rate,
        avg(r)                                           as avg_rate,
        sum(turnover)                                    as turnover_usd,
        sum(deals)::int                                  as deals,
        count(turnover)::int                             as turnover_days,
        stddev_samp(lr)                                  as vol_daily
    from d
    group by week_start
)
select
    week_start,
    (week_start + 4)                                                        as week_end,
    to_char(week_start, 'IYYY-"W"IW') || ' | ' || to_char(week_start, 'DD Mon')
        || ' to ' || to_char(week_start + 4, 'DD Mon')                      as week_label,
    first_date,
    last_date,
    trading_days,
    round(open_rate, 4)                                                     as open_rate,
    round(close_rate, 4)                                                    as close_rate,
    round(lag(close_rate) over (order by week_start), 4)                    as prev_close_rate,
    round(close_rate / nullif(lag(close_rate) over (order by week_start), 0) - 1, 10) as wow_change_pct,
    round(lag(close_rate) over (order by week_start) / nullif(close_rate, 0) - 1, 10) as naira_wow_pct,
    round(high_rate, 4)                                                     as high_rate,
    round(low_rate, 4)                                                      as low_rate,
    round(high_rate - low_rate, 4)                                          as range_ngn,
    round(avg_rate, 4)                                                      as avg_rate,
    round(turnover_usd, 2)                                                  as turnover_usd,
    deals,
    turnover_days,
    case when trading_days >= 3 then round(vol_daily * sqrt(252::numeric), 10) end as vol_annualised
from w;

-- Weekly summary per summary currency: CBN (published days only) and parallel / Verto quotes.
create view gold.v_ccy_weekly as
with d as (
    select *, date_trunc('week', rate_date)::date as week_start
    from gold.v_ccy_daily
),
cbn as (
    select
        iso_code, week_start,
        count(*)::int                                          as cbn_days,
        max(rate_date)                                         as last_date,
        (array_agg(cbn_selling order by rate_date))[1]         as open_sell,
        (array_agg(cbn_selling order by rate_date desc))[1]    as close_sell,
        (array_agg(cbn_central order by rate_date desc))[1]    as close_central,
        max(cbn_selling)                                       as high_sell,
        min(cbn_selling)                                       as low_sell,
        avg(cbn_central)                                       as avg_central
    from d
    where cbn_rate_date = rate_date and cbn_selling is not null
    group by iso_code, week_start
),
par as (
    select
        iso_code, week_start,
        min(par_sell_min)                                      as par_low_sell,
        avg(par_sell_min)                                      as par_avg_sell,
        max(par_buy_max)                                       as par_best_buy,
        count(par_sell_min)::int                               as par_days,
        avg(par_premium_pct)                                   as par_avg_premium,
        avg(verto_sell)                                        as verto_avg_sell
    from d
    where par_sell_min is not null or verto_sell is not null
    group by iso_code, week_start
)
select
    sc.iso_code,
    sc.display_name,
    sc.sort_order,
    c.week_start,
    (c.week_start + 4)                                                      as week_end,
    to_char(c.week_start, 'IYYY-"W"IW') || ' | ' || to_char(c.week_start, 'DD Mon')
        || ' to ' || to_char(c.week_start + 4, 'DD Mon')                    as week_label,
    c.last_date,
    c.cbn_days,
    round(c.open_sell, 4)                                                   as cbn_open_sell,
    round(c.close_sell, 4)                                                  as cbn_close_sell,
    round(c.close_central, 4)                                               as cbn_close_central,
    round(c.high_sell, 4)                                                   as cbn_high_sell,
    round(c.low_sell, 4)                                                    as cbn_low_sell,
    round(c.avg_central, 4)                                                 as cbn_avg_central,
    round(c.close_sell / nullif(lag(c.close_sell) over w, 0) - 1, 10)       as cbn_wow_pct,
    round(lag(c.close_sell) over w / nullif(c.close_sell, 0) - 1, 10)       as naira_wow_pct,
    round(p.par_low_sell, 4)                                                as par_low_sell,
    round(p.par_avg_sell, 4)                                                as par_avg_sell,
    round(p.par_best_buy, 4)                                                as par_best_buy,
    p.par_days,
    round(p.par_avg_premium, 10)                                            as par_avg_premium_pct,
    round(p.verto_avg_sell, 4)                                              as verto_avg_sell
from cbn c
join ref.summary_currency sc on sc.iso_code = c.iso_code
left join par p on p.iso_code = c.iso_code and p.week_start = c.week_start
window w as (partition by c.iso_code order by c.week_start);


-- Monthly summary of the official NFEM rate.
create view gold.v_nfem_monthly as
with m as (
    select
        date_trunc('month', rate_date)::date                       as month_start,
        count(*)::int                                              as trading_days,
        (array_agg(weighted_avg_rate order by rate_date))[1]       as open_rate,
        (array_agg(weighted_avg_rate order by rate_date desc))[1]  as close_rate,
        max(highest_rate)                                          as high_rate,
        min(lowest_rate)                                           as low_rate,
        avg(weighted_avg_rate)                                     as avg_rate,
        sum(nullif(nfem_total_turnover_usd, 0))                    as turnover_usd
    from silver.v_nfem
    where weighted_avg_rate > 0
    group by 1
)
select
    month_start,
    to_char(month_start, 'YYYY-MM')                                as year_month,
    trading_days,
    round(open_rate, 4)                                            as open_rate,
    round(close_rate, 4)                                           as close_rate,
    round(high_rate, 4)                                            as high_rate,
    round(low_rate, 4)                                             as low_rate,
    round(avg_rate, 4)                                             as avg_rate,    -- use for month-average translation
    round(turnover_usd, 2)                                         as turnover_usd,
    round(lag(close_rate) over (order by month_start) / nullif(close_rate, 0) - 1, 10) as naira_mom_pct
from m;

-- How far each CBN rate has actually moved over 1 to 60 trading days, from the
-- last 250 published days (historical simulation; overlapping windows).
--   move_p95 : the size of move, up or down, that 9 in 10 past moves stayed within
--   move_p05 : the same size, downwards
--   range_low / range_high : the latest rate with those moves applied
-- The size is applied both ways on purpose. Separate 5th and 95th percentiles build
-- last year's trend into the range: after a year of a firming naira the high side came
-- out too low, and USD ended above it 9.0% of the time at 20 days and 21.3% at 40.
-- Back-test on CBN selling rates, Dec 2024 - Dec 2026, only from days with a full 250 days
-- of history behind them. Share of days the rate ended ABOVE / BELOW the range (target 5%):
--            1 day      5 days     10 days    20 days    40 days    60 days
--   USD   3.4 / 5.3  6.2 / 5.4  3.9 / 5.5  2.0 / 6.9  0.0 / 6.2  0.0 / 1.5
--   GBP   3.1 / 4.2  1.9 / 5.0  0.8 / 3.6  0.4 / 1.2  0.0 / 0.0  0.0 / 0.0
--   EUR   3.5 / 3.5  3.1 / 4.7  0.4 / 2.8  0.0 / 2.5  0.0 / 0.0  0.0 / 0.0
--   CNY   5.0 / 4.3  6.3 / 4.3  5.6 / 3.6  5.4 / 5.0  6.4 / 1.4 12.6 / 0.0
-- Over 20 days there are too few separate periods to judge it: treat as indicative only.
-- It describes the recent past. It is not a forecast and cannot anticipate a
-- devaluation or policy change.
create view gold.v_fx_range as
with base as (
    select c.iso_code, x.rate_date, x.selling_rate as rate
    from silver.cbn_exchange_rate x
    join ref.currency_label c on c.cbn_label = x.cbn_label
    join ref.summary_currency sc on sc.iso_code = c.iso_code and sc.derive_from is null and sc.is_active
    where x.selling_rate > 0 and not x.is_suspect
      and x.rate_date >= (select min(rate_date) from silver.v_nfem)
    union all
    select sc.iso_code, x.rate_date, x.selling_rate / g.rate
    from ref.summary_currency sc
    join ref.currency_label c on c.iso_code = sc.derive_from
    join silver.cbn_exchange_rate x on x.cbn_label = c.cbn_label and x.selling_rate > 0 and not x.is_suspect
    join lateral (
        select gg.rate from silver.global_fx_rate gg
        where gg.base_ccy = sc.derive_from and gg.quote_ccy = sc.iso_code and gg.rate_date <= x.rate_date
        order by gg.rate_date desc limit 1
    ) g on true
    where sc.derive_from is not null and sc.is_active
      and x.rate_date >= (select min(rate_date) from silver.v_nfem)
),
s as (
    select iso_code, rate_date, rate,
           row_number() over (partition by iso_code order by rate_date desc) as rn
    from base
),
moves as (
    select e.iso_code, h.h as horizon_days, e.rate / b.rate - 1 as mv
    from generate_series(1, 60) as h(h)
    join s e on e.rn <= 250
    join s b on b.iso_code = e.iso_code and b.rn = e.rn + h.h
),
q as (
    select iso_code, horizon_days, count(*)::int as n_moves,
           percentile_cont(0.90) within group (order by abs(mv))::numeric as size
    from moves
    group by iso_code, horizon_days
)
select
    q.iso_code,
    q.horizon_days,
    q.n_moves,
    l.rate_date                               as rate_date,
    round(l.rate, 4)                          as rate_now,
    round(-q.size, 10)                         as move_p05,
    round(q.size, 10)                          as move_p95,
    round(l.rate * (1 - q.size), 4)           as range_low,
    round(l.rate * (1 + q.size), 4)           as range_high,
    (q.horizon_days <= 20 and q.n_moves >= 200 and q.iso_code <> 'CAD') as is_backtested
from q
join s l on l.iso_code = q.iso_code and l.rn = 1;

-- Which payable each bid is for: its Payable ref, else the one open or paid invoice with
-- the same supplier, invoice number and currency. No match or two matches = no link.
create view gold.v_fx_bid_link as
select b.bid_id, coalesce(e.row_key, m.row_key) as payable_key
from ops.fx_bid b
left join ops.fx_payable e
       on lower(trim(e.row_key)) = lower(trim(b.payable_ref)) and e.currency = b.currency
left join lateral (
    select min(p.row_key) as row_key
    from ops.fx_payable p
    where nullif(trim(b.payable_ref), '') is null
      and p.currency = b.currency and p.status <> 'cancelled'
      and lower(trim(p.supplier_name)) = lower(trim(b.supplier_name))
      and lower(trim(p.invoice_number)) = lower(trim(b.invoice_number))
    having count(*) = 1
) m on true;

-- Your bank bids enriched with NFEM on bid and settlement dates.
-- The official rate on the bid date is NFEM for dollars and the CBN selling rate for
-- other currencies, latest published on or before that date.
create view gold.v_fx_bid as
select
    b.bid_id,
    b.bid_date,
    b.bank_name,
    b.ecd_reference,
    b.form_m_number,
    b.supplier_name,
    b.invoice_number,
    b.purpose,
    b.currency,
    b.status,
    b.amount_requested,
    b.amount_allocated,
    coalesce(b.amount_requested, 0) - coalesce(b.amount_allocated, 0) as amount_unallocated,
    b.amount_allocated / nullif(b.amount_requested, 0)                 as fill_rate,
    b.bid_rate,
    b.executed_rate,
    b.bank_charges_ngn,
    b.settlement_date,
    b.settlement_date - b.bid_date                                     as days_to_settle,
    case when b.status = 'pending' then current_date - b.bid_date end  as days_pending,
    case when b.status = 'pending'
          and current_date - b.bid_date > (select setting_value from ref.app_setting where setting_key = 'bid_pending_alert_days')
         then true else false end                                      as pending_alert,
    ob.rate_date                                                       as nfem_date_at_bid,
    ob.rate                                                            as nfem_rate_at_bid,
    ns.weighted_avg_rate                                               as nfem_rate_at_settlement,
    nl.weighted_avg_rate                                               as nfem_rate_latest,
    b.executed_rate - ob.rate                                          as margin_vs_nfem_ngn,
    b.executed_rate / nullif(ob.rate, 0) - 1                           as margin_vs_nfem_pct,
    b.amount_allocated * b.executed_rate                               as naira_cost,
    b.amount_allocated * (b.executed_rate - ob.rate)                   as margin_cost_ngn,
    (b.amount_allocated * b.executed_rate + coalesce(b.bank_charges_ngn, 0))
        / nullif(b.amount_allocated, 0)                                as all_in_rate,
    case when b.status in ('pending', 'partial') and b.currency = 'USD'
         then (coalesce(b.amount_requested, 0) - coalesce(b.amount_allocated, 0)) * nl.weighted_avg_rate
    end                                                                as open_exposure_ngn_at_latest_nfem,
    b.row_key,
    b.payable_ref,
    k.payable_key                                                      as linked_payable
from ops.fx_bid b
left join gold.v_fx_bid_link k on k.bid_id = b.bid_id
left join lateral (
    select z.rate_date, z.rate from (
        select x.rate_date, x.weighted_avg_rate as rate from silver.v_nfem x
        where b.currency = 'USD' and x.rate_date <= b.bid_date and x.weighted_avg_rate is not null
        union all
        select c.cbn_rate_date, c.cbn_selling from gold.v_ccy_daily c
        where b.currency <> 'USD' and c.iso_code = b.currency and c.rate_date <= b.bid_date and c.rate_date >= b.bid_date - 14
          and c.cbn_selling is not null
    ) z order by z.rate_date desc limit 1
) ob on true
left join lateral (
    select x.weighted_avg_rate from silver.v_nfem x
    where b.settlement_date is not null and x.rate_date <= b.settlement_date and x.weighted_avg_rate is not null
    order by x.rate_date desc limit 1
) ns on true
left join lateral (
    select x.weighted_avg_rate from silver.v_nfem x
    where x.weighted_avg_rate is not null
    order by x.rate_date desc limit 1
) nl on true;

-- Open supplier invoices: what is bought, what is on bid, what is still to buy, and what it costs.
--   amount_bought   allocated on bids linked to this invoice
--   amount_covered  "Already covered" typed in the workbook: cover from anywhere else
--   amount_open     invoice less both. If the typed cover repeats the linked bids (same figure, or
--                   together more than the invoice) the larger of the two is used, not the sum, so
--                   the need is never understated.
--   amount_on_bid   requested on linked bids still pending
--   cost_bank_ngn   amount_open at the official rate plus your usual margin (last 10 executed bids
--                   in that currency, past 180 days; zero when there are none)
--   over_budget_ngn the bought part at the all-in rate paid, the rest at the bank cost, less budget
-- The 1-in-20 case is given only up to 60 trading days ahead: past that there is too little history.
create view gold.v_fx_payable as
with latest as (
    select distinct on (iso_code) iso_code, cbn_selling, cbn_rate_date
    from gold.v_ccy_daily
    where cbn_selling is not null and rate_date >= current_date - 30
    order by iso_code, rate_date desc
),
street as (
    select distinct on (iso_code) iso_code, par_sell_min, rate_date as street_date
    from gold.v_ccy_daily
    where par_sell_min is not null and rate_date >= current_date - 7
    order by iso_code, rate_date desc
),
margin as (
    select currency, round(sum(margin_vs_nfem_ngn * amt) / nullif(sum(amt), 0), 4) as usual_margin
    from (select currency, margin_vs_nfem_ngn, amount_allocated as amt,
                 row_number() over (partition by currency order by bid_date desc, bid_id desc) as rn
          from gold.v_fx_bid
          where executed_rate is not null and margin_vs_nfem_ngn is not null and amount_allocated > 0
            and status not in ('rejected', 'cancelled') and bid_date >= current_date - 180) z
    where rn <= 10
    group by currency
),
bids as (
    select b.linked_payable as row_key,
           sum(coalesce(b.amount_allocated, case when b.status = 'allocated' then b.amount_requested end))       as bought,
           sum(coalesce(b.amount_allocated, case when b.status = 'allocated' then b.amount_requested end)
               * coalesce(b.all_in_rate, b.executed_rate, b.nfem_rate_at_bid))                                   as bought_ngn,
           sum(case when b.status = 'pending' then b.amount_requested - coalesce(b.amount_allocated, 0) end)      as on_bid
    from gold.v_fx_bid b
    where b.linked_payable is not null and b.status not in ('rejected', 'cancelled')
    group by b.linked_payable
),
base as (
    select p.*, coalesce(b.bought, 0) as bought, b.bought_ngn, coalesce(b.on_bid, 0) as on_bid,
           (p.amount_covered > 0 and coalesce(b.bought, 0) > 0
            and (p.amount_covered = b.bought or p.amount_covered + b.bought > p.amount)) as cover_repeats
    from ops.fx_payable p left join bids b using (row_key)
    where p.status = 'open'
),
o as (
    select base.*,
           greatest(amount - case when cover_repeats then greatest(amount_covered, bought) else amount_covered + bought end, 0) as open_amt
    from base
)
select
    p.row_key,
    p.supplier_name,
    p.invoice_number,
    p.form_m_number,
    p.currency,
    p.amount,
    p.amount_covered,
    p.open_amt                                                              as amount_open,
    p.due_date,
    p.due_date - current_date                                               as days_to_due,
    case when p.open_amt = 0 then 'Covered'
         when p.due_date < current_date then 'Overdue'
         when p.due_date <= current_date + 14 then 'Due in 14 days'
         when p.due_date <= current_date + 30 then 'Due in 15-30 days'
         else 'Due after 30 days' end                                       as due_bucket,
    bd.n                                                                    as trading_days_to_due,
    p.budget_rate,
    l.cbn_rate_date,
    l.cbn_selling                                                           as official_rate,
    st.par_sell_min                                                         as street_rate,
    r.range_high                                                            as adverse_rate,
    round(p.open_amt * l.cbn_selling, 2)                                    as cost_official_ngn,
    round(p.open_amt * st.par_sell_min, 2)                                  as cost_street_ngn,
    round(p.open_amt * p.budget_rate, 2)                                    as cost_budget_ngn,
    round(p.open_amt * (l.cbn_selling + coalesce(g.usual_margin, 0) - p.budget_rate)
          + case when p.bought > 0 then coalesce(p.bought_ngn, 0) - p.bought * p.budget_rate else 0 end, 2) as over_budget_ngn,
    round(p.open_amt * r.range_high, 2)                                     as cost_adverse_ngn,
    case when r.range_high is not null
         then round(p.open_amt * greatest(r.range_high - l.cbn_selling, 0), 2) end as extra_if_adverse_ngn,
    p.notes,
    p.bought                                                                as amount_bought,
    least(p.on_bid, p.open_amt)                                             as amount_on_bid,
    p.open_amt - least(p.on_bid, p.open_amt)                                as amount_to_bid,
    round(p.bought_ngn / nullif(p.bought, 0), 4)                            as avg_rate_paid,
    coalesce(g.usual_margin, 0)                                             as usual_margin,
    round(p.open_amt * (l.cbn_selling + coalesce(g.usual_margin, 0)), 2)    as cost_bank_ngn,
    p.cover_repeats
from o p
left join latest l  on l.iso_code  = p.currency
left join street st on st.iso_code = p.currency
left join margin g  on g.currency  = p.currency
left join lateral (
    select count(*)::int as n from gold.dim_date d
    where d.is_business_day and d.date_key > current_date and d.date_key <= p.due_date
) bd on true
left join gold.v_fx_range r
       on r.iso_code = p.currency and r.horizon_days = greatest(bd.n, 1) and bd.n <= 60;

-- Alerts from the last 60 days, newest first.
create view gold.v_alert as
select alert_date, severity, alert_code, title, detail,
       (created_at at time zone 'Africa/Lagos') as created_wat
from ops.alert
where alert_date >= current_date - 60;
