from app.models import InventoryItem, DependencyRef

FX_EXPOSURE_INVENTORY: list[InventoryItem] = [
    InventoryItem(
        id="inv-tbl-trades", name="TradePositions_Live", type="table",
        subType="Database Link (Snowflake ODBC)", sourceContainer="Data Canvas: Ingestion Layer",
        dataType="Tabular (3.4M rows)", complexityScore=3, upstreamCount=0, downstreamCount=3,
        upstreamDependencies=[],
        downstreamDependencies=[
            DependencyRef(id="inv-calc-mtm", name="Calc_MtM_BaseCurrency", type="calculation"),
            DependencyRef(id="inv-calc-cum-pnl", name="Calc_Cumulative_Realized_PnL", type="calculation"),
        ],
        notes="Primary transactional fact table connecting to Snowflake Treasury schema.",
    ),
    InventoryItem(
        id="inv-tbl-fxrates", name="SpotAndForward_Rates", type="table",
        subType="REST Data Function (Bloomberg API)", sourceContainer="Data Canvas: Market Data Provider",
        dataType="Tabular (12,000 rows)", complexityScore=5, upstreamCount=0, downstreamCount=1,
        upstreamDependencies=[],
        downstreamDependencies=[DependencyRef(id="inv-calc-mtm", name="Calc_MtM_BaseCurrency", type="calculation")],
        notes="Contains EOD and live intraday FX curves with forward point tenors.",
    ),
    InventoryItem(
        id="inv-calc-mtm", name="Calc_MtM_BaseCurrency", type="calculation",
        subType="Calculated Column", sourceContainer="Table: TradePositions_Live",
        expressionOrCode="Sum([Notional]) * First([Rate]) OVER (Intersect([CurrencyPair], [TenorDate]))",
        dataType="Real / Currency", complexityScore=6, upstreamCount=2, downstreamCount=0,
        upstreamDependencies=[
            DependencyRef(id="inv-tbl-trades", name="TradePositions_Live", type="table"),
            DependencyRef(id="inv-tbl-fxrates", name="SpotAndForward_Rates", type="table"),
        ],
        downstreamDependencies=[],
        notes="Complex Spotfire OVER expression with Intersect across CurrencyPair and Tenor.",
    ),
    InventoryItem(
        id="inv-calc-cum-pnl", name="Calc_Cumulative_Realized_PnL", type="calculation",
        subType="Calculated Column", sourceContainer="Table: TradePositions_Live",
        expressionOrCode="Sum([RealizedGainLoss]) OVER (AllPrevious([SettlementDate]))",
        dataType="Currency", complexityScore=4, upstreamCount=1, downstreamCount=0,
        upstreamDependencies=[DependencyRef(id="inv-tbl-trades", name="TradePositions_Live", type="table")],
        downstreamDependencies=[],
        notes="Standard running cumulative calculation over chronological order.",
    ),
    InventoryItem(
        id="inv-script-shock", name="Script_SimulateFXShock", type="script",
        subType="IronPython 2.7", sourceContainer="Action Control Button: Execute Scenario",
        expressionOrCode=(
            "shockBps = Document.Properties[\"FXShockMagnitudeBps\"]\n"
            "table.Columns[\"ShockMultiplier\"].RowValues.SetCurrentValue(1.0 + (shockBps / 10000.0))"
        ),
        complexityScore=9, upstreamCount=1, downstreamCount=1,
        upstreamDependencies=[DependencyRef(id="inv-param-shock", name="FXShockMagnitudeBps", type="parameter")],
        downstreamDependencies=[DependencyRef(id="inv-tbl-fxrates", name="SpotAndForward_Rates", type="table")],
        notes="Direct IronPython DOM manipulation modifying memory row values. Cannot directly auto-transpile.",
    ),
    InventoryItem(
        id="inv-vis-heatmap", name="FX Exposure Heatmap Matrix", type="visual",
        subType="TIBCO Spotfire Heatmap Visualization", sourceContainer="Tab: Regional Breakdown",
        complexityScore=5, upstreamCount=2, downstreamCount=0,
        upstreamDependencies=[
            DependencyRef(id="inv-tbl-trades", name="TradePositions_Live", type="table"),
            DependencyRef(id="inv-calc-mtm", name="Calc_MtM_BaseCurrency", type="calculation"),
        ],
        downstreamDependencies=[],
        notes="Color gradient based on Net Exposure threshold deviation.",
    ),
    InventoryItem(
        id="inv-param-shock", name="FXShockMagnitudeBps", type="parameter",
        subType="Document Property (Integer Slider)", sourceContainer="Text Area: Scenario Simulation Filters",
        expressionOrCode="Default = 50, Range = [-500, 500]", complexityScore=2, upstreamCount=0, downstreamCount=1,
        upstreamDependencies=[],
        downstreamDependencies=[DependencyRef(id="inv-script-shock", name="Script_SimulateFXShock", type="script")],
        notes="User-facing slider for basis point market shock.",
    ),
]