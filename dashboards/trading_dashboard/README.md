# Battery trading results dashboard

Explore the saved 2025 Victoria (VIC1) battery-trading backtest, comparing a
machine-learning model (HGB), yesterday's prices and a fixed charging/discharging
schedule for the same battery.

The dashboard displays saved results. It does not train models, generate new
forecasts or select new schedules. The existing notebook-based EDA viewer is
independent.

The **Trading results** tab contains the original trading overview. The
**Forecast feedback diagnostics** tab compares recursive HGB predictions with
actual-fed HGB predictions and the preceding-actual-price benchmark for prepared
June 2025 days. Actual-fed methods use later information and are diagnostic only;
they do not replace the midnight forecasts or change the original trades.

## Run locally

From the repository root, using Python 3.12:

```powershell
python -m pip install -r dashboards/trading_dashboard/requirements.txt
python -m streamlit run dashboards/trading_dashboard/app.py --server.address 127.0.0.1 --browser.gatherUsageStats false
```

The dashboard requires these files under
`model_runs/final_2025/b20f65587d4546d7b951fd7f8a7cd931/`:

- `settings.json`
- `summary.json`
- `predictions.parquet`
- `daily-trades.parquet`

The diagnostic tab reads five files from the explicit companion snapshot
`model_runs/forecast_diagnostics/9f49f330db75492fbd9b7e72ec7d3f56/`:
`settings.json`, `summary.json`, `predictions.parquet`, `daily-metrics.parquet`
and `importance.parquet`. The loader checks linkage, inherited settings and
original forecasts against the displayed trading run. Missing or incompatible
companion files show a message in that tab; trading results remain usable.
These five files and the four parent trading files are the selected dashboard
snapshot. Narrow `.gitignore` exceptions allow their inclusion in Git; other
runs, original datasets and generated caches remain ignored. Remote deployment
has not yet been verified.

Original source downloads, training datasets and fitted estimators are not
required to display the results. The loader checks saved identities, coverage
and totals; missing or inconsistent artifacts produce an error rather than
substituting a different run.

## Generate diagnostics offline

This is optional and separate from viewing the dashboard. To generate a new
diagnostic run, use the development environment and the selected trading run's
original recorded validated datasets. The dashboard's dependency list and nine
snapshot files alone are not sufficient to regenerate daily fits.

Configure `forecast_diagnostics.origins` and `forecast_diagnostics.permutation`
in the root [config.yml](../../config.yml), then run from the repository root:

```powershell
python -m entrypoint.forecast_diagnostics --trading-run-id b20f65587d4546d7b951fd7f8a7cd931
```

The offline workflow refits the recorded model, checks its recursive predictions
against the saved originals, and writes a new UUID directory under
`model_runs/forecast_diagnostics/`. It does not overwrite the selected snapshot
or automatically switch the dashboard to that new run. The
[diagnostics specification](../../specs/forecast-diagnostics.md) defines the
interfaces, five artifact schemas, scoring populations and failure behavior.

## Explore the results

- Read the project introduction and fixed full-year finding first. Their annual
  figures do not change when the overview date range changes.
- Choose a date range for the period overview.
- Compare total realised margins and HGB-minus-comparator differences.
- Inspect contributions from HGB's trading and idle decisions, monthly changes
  and daily/cumulative differences.
- Open a suggested top/bottom day, choose a date manually using the calendar,
  or use previous/next navigation between saved days. Suggestions reflect the
  chosen comparator and period; overlapping dates appear only once.
- Examine that day's prices, frozen trading windows, realised margins and
  forecast-margin errors. A date without saved results shows a message while
  leaving the overview available.
- Choose MAE or RMSE separately for the period and daily accuracy charts.

Expand **How this backtest works** for the strategy, margin formula and simulation
assumptions. Detailed tables and execution provenance are available in expanders.

In **Forecast feedback diagnostics**, choose one of the prepared dates, inspect
the three-method accuracy bars ranked by MAE or RMSE and the compact price/error
plots, then expand feature importance for paired fixed-input shuffles and input
spread. Green interpretation boxes describe the selected day, not a trend across
all June days. The optional **Why might recursive forecasts flatten?** section
contains the toy example; **How to interpret these importance scores** retains
the method and limitations. Exact scores and technical execution details remain
expandable. Diagnostic dates
are independent of the trading overview controls; both views retain selections
when switching tabs. Only the active tab renders its charts.

## Interpret the figures

Financial amounts are AUD; prices and forecast-error metrics are AUD/MWh. All
market times use fixed UTC+10. Date boundaries include whole operating days.

A positive HGB-minus-comparator difference means HGB earned more or lost less.
Financial comparisons use identical days with known outcomes for all three
strategies. Idle is zero; unknown outcomes remain missing. Highest/lowest
suggested dates describe ranking, while more/less describes the signed margin
difference: a top-ranked day can still have earned less than the comparator.

Forecast accuracy uses matching intervals with actual prices and both forecasts
available. This scoring population differs from financial-comparison eligibility.
Pooled RMSE is calculated across interval errors, not by averaging daily RMSE.

The selected-window breakdown instead explains **predicted minus realised margin**
for each forecast-driven strategy's frozen action. A small total can hide offsetting
charging and discharging errors. Idle has no selected-window breakdown; the fixed
schedule has no forecast-margin error.

For diagnostics, all three accuracy bars use matching targets with both HGB
predictions, actual prices and the preceding actual price available. Importance
needs only the two HGB predictions and actual target; its scored count can differ.
Actual-fed inputs receive newer prices during the day, while the estimator stays
fixed. Better actual-fed scores do not establish recursion as the sole cause of
errors, nor demonstrate a replacement whole-day forecast available at midnight.

These are simulated trading margins under the stated assumptions, not full
battery investment returns.

## Implementation and verification

`app.py` manages controls, caching and layout; `helpers.py` loads trading artifacts,
calculates summaries and constructs Altair and Matplotlib charts.
`diagnostic_helpers.py` reads and plots saved companion diagnostics without
importing the modelling engine. Trading loading is cached using the selected
directory and four files' modification times/sizes; diagnostic caching also
tracks its five files and the parent fingerprint. Matplotlib uses the
noninteractive Agg backend. Runtime caches remain ignored by Git.

The dependency pins record the working local environment. Local prototype verification
covered numerical summaries, artifact consistency, missing outcomes, metric
selection and navigation, using synthetic fixtures and the selected saved run.
Checks were AI-assisted and do not constitute independent validation of model
quality or profitability. The project owner reports a successful local smoke
test after moving the dashboard to this directory. A clean Linux/Streamlit Cloud
deployment remains unverified; the pins are not a full transitive lockfile.
Source/entrypoint test evidence and the separate diagnostic-tab interaction
checks are recorded in the
[diagnostics specification](../../specs/forecast-diagnostics.md#verification-status).
No permanent automated dashboard suite is claimed by those interaction checks.

For Streamlit Community Cloud, select `dashboards/trading_dashboard/app.py` as the
entrypoint. The adjacent `requirements.txt` supplies this app's dependencies.
Deployment itself is a separate step.

See [DATA_SOURCES.md](DATA_SOURCES.md) for attribution, coverage and provenance,
and the [trading specification](../../specs/trading-backtest.md) for the trading
contract and [diagnostics specification](../../specs/forecast-diagnostics.md) for
the offline diagnostic contract. The [public results summary](../../docs/results.md)
preserves the model-development findings, trading-margin breakdown and
forecast-diagnostic interpretation; the dashboard retains interactive inspection.
