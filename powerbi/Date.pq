// Power Query (M) for the 'Date' table.
// Power BI Desktop: Transform data > New Source > Blank Query > Advanced Editor,
// paste everything below, Done, then rename the query to: Date
//
// Keeps dates from the first CBN rate up to today, so slicers never show
// empty future years.

let
    Source     = PostgreSQL.Database("localhost", "ngn_fx"),
    DimDate    = Source{[Schema = "gold", Item = "dim_date"]}[Data],
    NfemDaily  = Source{[Schema = "silver", Item = "cbn_nfem_daily"]}[Data],
    FirstRate  = List.Min(NfemDaily[rate_date]),
    Today      = Date.From(DateTime.LocalNow()),
    Filtered   = Table.SelectRows(DimDate, each [date_key] >= FirstRate and [date_key] <= Today),
    Typed      = Table.TransformColumnTypes(
                    Filtered,
                    {
                        {"date_key", type date},
                        {"year", Int64.Type},
                        {"quarter", Int64.Type},
                        {"month", Int64.Type},
                        {"week_of_year", Int64.Type},
                        {"day_of_week", Int64.Type},
                        {"is_weekend", type logical},
                        {"is_ng_public_holiday", type logical},
                        {"is_business_day", type logical}
                    }
                 )
in
    Typed
