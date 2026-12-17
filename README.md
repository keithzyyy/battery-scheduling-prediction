# Battery scheduling: from price forecasts to trading decisions

Can electricity-price forecasts help a battery earn more than a simple fixed-time
charging and discharging rule?

[![Project overview: historical Victoria electricity data feeds model development, midnight forecasts, schedule selection, historical scoring and daily refitting, comparing three battery strategies.](<docs/Diagrammic Project Overview.jpeg>)](<docs/Diagrammic Project Overview.jpeg>)

This project follows that question from historical data to simulated trading
decisions:

1. **Prepare the data.** Collect and validate the Australian Energy Market
   Operator's (AEMO) five-minute electricity-price and reported demand
   observations for Victoria (`VIC1`).
2. **Develop one forecasting model.** Use 2022-2024 data to develop a
   histogram-based gradient boosting model (HGB), then freeze its settings before
   the 2025 experiment.
3. **Forecast the coming day.** At midnight, predict all 288 five-minute prices
   recursively: each prediction becomes an input to later predictions.
4. **Choose a trading schedule.** Select one charging block followed by one
   discharging block to maximise predicted margin, or remain idle when assessed
   opportunities have no positive margin.
5. **Measure the outcome.** Calculate the frozen schedule's margin using actual
   prices that subsequently occurred. Compare HGB with yesterday's-price
   forecasts using the same scheduler and a fixed daily schedule.
6. **Refit and repeat.** Before forecasting the next day, retrain on the
   expanding history of actual observations available by that midnight.

**Lower forecast error did not translate into higher trading margin in this
experiment.**

## What was the financial impact?

All three strategies were compared on the same **365 operating days in 2025**:

| Strategy | Trading margin (AUD) | Average price error (AUD/MWh) |
| --- | ---: | ---: |
| HGB forecasts + scheduler | 74,063.40 | 64.70 |
| Yesterday's-price strategy + scheduler | 109,304.47 | 71.75 |
| Fixed-schedule strategy | 77,526.52 | No forecasts |

HGB earned **AUD 35,241.07 less than the yesterday's-price strategy** and **AUD 3,463.12
less than the fixed-schedule strategy**. Its lower average price error (MAE, or mean
absolute error) did not ensure it chose better charging and discharging windows.

**Trading margin = discharge revenue - charging cost - assumed battery wear.**
Energy losses are included. Capital, financing, connection and market-participation
costs are excluded, so these figures are not full investment returns.
[Saved result](model_runs/final_2025/b20f65587d4546d7b951fd7f8a7cd931/summary.json).

## Explore the 2025 trading results

The walkthrough has three views:

- **Follow a trading decision:** reveal one selected day's forecasts, buying and
  selling windows, margin calculation and outcome against the fixed routine.
  Six examples illustrate different trading and idle outcomes.
- **What happened across 2025?** Compare all three strategies' annual margins,
  then examine how HGB's trading/idle outcomes and monthly differences contributed
  to its shortfall against the fixed routine.
- **What changes when HGB receives actual prices?** Compare recursive and
  actual-fed HGB predictions and hypothetical trading margins across June,
  with 12 June as an illustrated example. Actual-fed inputs include prices
  observed after midnight, so these are hindsight diagnostics, not achievable
  midnight decisions or replacements for the recorded trades.

[Hosted dashboard](https://battery-scheduling-prediction-trading-experiment.streamlit.app/)
(previous version; redeployment to the walkthrough entrypoint is pending).

Run locally from the repository root with Python 3.12:

```powershell
python -m pip install -r dashboards/trading_walkthrough/requirements.txt
python -m streamlit run dashboards/trading_walkthrough/app.py
```

The committed snapshot contains four trading-result files and five June
diagnostic files. The walkthrough reads all four trading files and three
diagnostic files, and recalculates candidate schedules and hindsight margins in
memory. It does not train models, download data or change saved results.
Other runs and original datasets remain ignored.
See the [dashboard guide](dashboards/trading_walkthrough/README.md) and
[data sources and AEMO attribution](dashboards/trading_walkthrough/DATA_SOURCES.md).

## How does the experiment work?

![Workflow from configuration and historical data to trading results, with red callouts asking what the tests validate.](docs/project-workflow.svg)

`provenance.json` records
**where a validated dataset came from and which rules produced it**; the report
records **what checks found**; `current.json` identifies **the published version**.
A newly written dataset is published only when that reference switches.

Runs record their input versions. Later stages reuse the preceding run's history
and select the additional year's current validated data once.

The red questions summarize what tests validate. The [test guide](docs/testing.md)
preserves the full explanation and commands. Tests check software rules, not profitability.

### What does one trading day assume?

- At midnight, observations through that instant are available; forecasting and
  scheduling are instantaneous (fixed UTC+10). Future actuals cannot influence decisions.
- The battery starts and ends empty: 2 MWh capacity, 1 MW charging/discharging
  limits, 95% efficiency each way, and AUD 10 wear per MWh delivered.
- The scheduler considers a continuous 1-, 2- or 3-hour charge followed by a
  2-hour discharge, with hourly starts. It chooses the highest positive predicted
  total margin, otherwise idle. The heuristic always charges 02:00-04:00 and
  discharges 18:00-20:00.
- Decisions are fixed before actual prices are used for scoring. Financial
  comparisons use common days with known outcomes; idle is zero, unknown is missing.

The [trading specification](specs/trading-backtest.md) gives the equations and exact rules.

## Run the pipelines

Create the development environment with `conda env create -f environment.yml`,
then `conda activate battery-scheduling-prediction`. Edit [config.yml](config.yml)
and run from the repository root:

```powershell
# Download source snapshots, then validate and publish datasets.
python -m entrypoint.ingestion
python -m entrypoint.validation

# Compare parameter settings, then list runs to select a tuning ID.
python -m entrypoint.tune_forecast
python -m entrypoint.list_model_runs

# Assess that selection on 2024, then use the resulting evaluation ID for 2025.
python -m entrypoint.evaluate_forecast --tuning-run-id YOUR_TUNING_RUN_ID
python -m entrypoint.trading --evaluation-id YOUR_EVALUATION_RUN_ID
```

Replace the placeholders with saved run IDs. The configured ingestion/validation
lists cover **2022 only**; rebuilding the experiment requires
2022-2025 inputs and earlier run metadata, which are not all committed.
Downloading current data again may produce revised inputs, not an identical rerun.
Optional offline diagnostic generation is described in the
[forecast-diagnostics specification](specs/forecast-diagnostics.md#entrypoint-and-configuration-contract);
it requires the original recorded datasets, unlike viewing the saved snapshot.

## Where should I look next?

| Path | What it contains |
| --- | --- |
| [docs/](docs/) | Domain explanation, terminology and project progress. |
| [tests/](tests/) | Calculation, file-handling and workflow checks; [plain-English guide](docs/testing.md). |
| [specs/](specs/) | Accepted decisions, file schemas, behavior and test matrices. |
| [src/](src/) | Reusable data, forecasting, trading and diagnostic logic. |
| [entrypoint/](entrypoint/) | Command-line pipelines that read configuration and establish logging. |
| [docs/results.md](docs/results.md) | Model iterations, trading outcomes and forecast-diagnostic findings. |
| [dashboards/](dashboards/) | Interactive results viewer and its dependencies. |
| [model_runs/](model_runs/) | Saved runs; only the selected trading and June diagnostic snapshot files are exposed to Git. |
| `data/`, `logs/` | Local source/validated datasets and execution logs; excluded from Git. |

**Progress:** pipelines, two model iterations, final backtest, June diagnostics and
the three-view local walkthrough are implemented. Interpretation and documentation
are being refined; fresh-environment reproduction remains unverified and the
walkthrough awaits redeployment. Layout review remains open.
See the [project progress and acceptance checklist](docs/project-reference.md#6-mvp-scope-completion-criteria-and-open-decisions).
Code, tests and documentation were developed with AI assistance; this is not
independent validation of the model or simulation.
