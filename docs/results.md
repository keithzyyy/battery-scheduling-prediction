# Results and interpretation

Last updated: 2026-12-08

**HGB achieved lower average price error, but earned less simulated trading
margin than both comparison strategies in the 2025 experiment.** This document
explains the two model-development iterations, where the trading shortfalls
occurred, and what the later forecast diagnostics can tell us.

## Scope and evidence

- **Population:** Victoria (VIC1), five-minute electricity prices, with operating
  days defined as midnight to midnight in fixed UTC+10.
- **Development:** 2022 initial fitting history, sampled 2023 tuning origins and
  all 366 operating days of 2024 for forecast evaluation. Because the 2024
  findings informed another iteration, they are development evidence, not an
  untouched final test.
- **Final trading comparison:** all 365 operating days of 2025, with the selected
  model settings and trading rules fixed. Daily refitting uses expanding actual
  history; it does not change those settings or introduce future actuals into
  earlier decisions.
- **Diagnostic investigation:** all 30 June 2025 operating days. June is a
  selected month for investigation, not a representative sample of the year.

The 2024 findings below are preserved from saved local notebook narratives and
outputs. Their evaluation runs were not regenerated for this summary, and the
underlying 2024 run artifacts are not part of the public dashboard snapshot.
The 2025 trading totals, contributions and June scores were recalculated from
the committed result tables when preparing this document. That checks arithmetic
and alignment of saved evidence; it does not independently reproduce training,
forecast generation or the complete historical experiment. The work and checks
were AI-assisted.

## 2024 model development

Each midnight, a fresh HGB estimator produced the next day's 288 prices
recursively: earlier predictions became inputs to later predictions. Both
iterations reported 366 eligible days and 105,408 scored five-minute targets.
The comparison forecast used the previous day's actual price at the matching
time. Lower MAE and RMSE mean smaller forecast errors; RMSE gives more weight
to large errors.

| Forecast | MAE (AUD/MWh) | RMSE (AUD/MWh) |
|---|---:|---:|
| First HGB iteration | 157.97 | 874.20 |
| Second HGB iteration | 65.98 | 375.47 |
| Yesterday's-price baseline | 72.77 | 522.83 |

### First iteration: large overpredictions

The initial search compared 15 and 31 maximum leaves per tree, using
squared-error loss and no L2 regularization. The selected configuration used
31 leaves, learning rate 0.1 and 100 boosting iterations.

- Overpredictions contributed **83.3% of HGB's total absolute error**. This is
  a share of error magnitude, not the percentage of intervals overpredicted.
- The largest 1,055 absolute errors, approximately **1% of targets**, contributed
  **47.4% of total absolute error**. A relatively small number of severe errors
  therefore mattered substantially to the overall score.
- The baseline had smaller errors on 52.8% of intervals and 56.8% of days.
  How often a forecast wins and how much it wins by are different questions.
- An inspected 1 December rollout reproduced the saved forecasts and showed
  earlier predictions entering subsequent lag and rolling features. This
  confirmed the feedback mechanism, but did not identify the cause of the first
  large prediction error.

The next iteration tested absolute-error loss and L2 regularization. It retained
the feature configuration, learning rate, iteration count and 15/31-leaf choices.
Smooth sections alone did not establish that more leaves were needed; increasing
flexibility could also fit rare relationships that produce larger errors.

### Second iteration: lower error, remaining weaknesses

All four candidates used absolute-error loss, combining 15/31 leaves with L2
regularization of 0/0.1. The selected configuration recorded in the final trading
settings uses **31 leaves and L2 regularization 0.1**, with learning rate 0.1,
100 boosting iterations and random seed 42. Daily fits use fresh estimators,
without warm starts or internal early stopping.

The second iteration's MAE was approximately **9.3% below the baseline's**.
However, the baseline still won on **51.3% of individual intervals**. Less
frequent but larger advantages for HGB can outweigh more frequent smaller
disadvantages. For example, yesterday's prices can repeat a historical spike
that does not recur on the target day.

Lower average error did not mean that HGB reliably followed price movements:

| Five-minute direction diagnostic | HGB | Yesterday's-price baseline |
|---|---:|---:|
| Correct down/unchanged/up classification | 29.0% | 43.7% |
| Predicted unchanged fraction | 55.3% | 12.7% |

These scores cover **105,042 adjacent within-day comparisons**, excluding the
first interval of each day. The tolerance is zero, so unchanged means exactly
equal consecutive prices. This measures local direction, not agreement with an
entire day's broad shape or the value of a selected trading window. Large price
changes remained difficult, and smooth predictions alone did not establish
underfitting or prove that recursion caused the failures.

**Stopping decision:** select the second configuration and stop after two
iterations for this MVP. Improved development errors justified proceeding, but
did not establish optimal forecasts or better trading schedules. The loss and
regularization search changed together, so this comparison does not isolate
their separate contributions. Exact source-version equality between iterations
was not independently established in the notebook review.

**Recorded executions:**

- Iteration 1: tuning `54f6d6ee52714a4dbbbe3cebeb35dcfd`, candidate `1`;
  evaluation `1b89a809094240a1b7639adfa969c8a5`.
- Iteration 2: tuning `6d5add59a0c24cc2a7957ae8ec6c7318`, candidate `3`;
  evaluation `f4eb7d9fb1464176a86a3294054d2178`.

The [modelling specification](../specs/model-development.md) defines the fitting,
features, tuning populations and scoring rules. No separate executed 2024 trading
evaluation is claimed by these forecast results.

## 2025 trading outcomes

All three strategies used the same battery: 2 MWh usable capacity, 1 MW charging
and discharging limits, 95% efficiency each way and AUD 10 wear per MWh delivered.
HGB and yesterday's-price forecasts used the same scheduler, choosing a
continuous 1-, 2- or 3-hour charge followed by a two-hour discharge, or idling
when assessed opportunities had no positive predicted margin. The fixed schedule
charged 02:00-04:00 and discharged 18:00-20:00 regardless of forecast profitability.
All decisions were frozen before actual target-day prices were used for scoring.

All **365 requested days were eligible** for the common three-strategy comparison;
none were excluded. Forecast scores use 105,120 matching available intervals.

| Strategy | Total realised margin (AUD) | MAE (AUD/MWh) | RMSE (AUD/MWh) |
|---|---:|---:|---:|
| HGB + scheduler | 74,063.40 | 64.70 | 338.64 |
| Yesterday's-price strategy + scheduler | 109,304.47 | 71.75 | 448.19 |
| Fixed-schedule strategy | 77,526.52 | No forecast | No forecast |

HGB earned **AUD 35,241.07 less than yesterday's-price trading** and **AUD 3,463.12
less than the fixed schedule**. Against yesterday's-price trading, HGB earned
more on 96 days, less on 266 and the same on three. Against the fixed schedule,
it earned more on 212 days and less on 153. Win frequency alone does not determine
the annual margin difference.

Trading margin is sale revenue minus electricity purchases and assumed wear,
including conversion losses. It excludes capital, financing, connection and
market-participation costs; these amounts are not full investment returns.

### Trading and idle contributions

HGB traded on 271 days and idled on 94. Both other strategies traded on every
day. The table adds the daily margin differences within each HGB decision group;
these are group totals, not average daily margins.

| HGB decision | Days | HGB minus yesterday's-price margin (AUD) | HGB minus fixed-schedule margin (AUD) |
|---|---:|---:|---:|
| Idle | 94 | -19,059.37 | -5,608.58 |
| Trade | 271 | -16,181.70 | +2,145.46 |
| Total | 365 | -35,241.07 | -3,463.12 |

Against yesterday's-price trading, the shortfall occurred on both idle days and
trading days. Against the fixed schedule, HGB's advantage on its trading days
was outweighed by its shortfall on idle days. This describes the recorded
decisions; it does **not** establish that forcing HGB to trade would improve
outcomes. That would require specifying and testing a different policy.

### When the differences accumulated

- HGB earned less than yesterday's-price trading in **every month of 2025**.
  Its annual disadvantage was therefore not confined to one month, although
  individual large setbacks also mattered.
- Against the fixed schedule, **June contributed a shortfall of AUD 10,313.50**,
  exceeding the annual net shortfall of AUD 3,463.12. Other months collectively
  offset part of June's disadvantage. A relative shortfall is not the same as
  a negative absolute trading margin.

MAE weights price errors across intervals. Trading depends on which windows
are selected, their quantities and prices, and whether a trade occurs at all.
The lower forecast error and lower trading margin demonstrate that these
objectives differed in this experiment; the decomposition does not identify a
single causal explanation.

**Evidence:** final run `b20f65587d4546d7b951fd7f8a7cd931`, linked to the second
iteration's evaluation and tuning selection. Its committed
[summary](../model_runs/final_2025/b20f65587d4546d7b951fd7f8a7cd931/summary.json),
[daily trades](../model_runs/final_2025/b20f65587d4546d7b951fd7f8a7cd931/daily-trades.parquet)
and [predictions](../model_runs/final_2025/b20f65587d4546d7b951fd7f8a7cd931/predictions.parquet)
support these calculations. The [walkthrough guide](../dashboards/trading_walkthrough/README.md)
explains the annual comparison, monthly HGB-minus-fixed differences and six
selected trading/idle examples. It does not offer arbitrary day or period filters. Exact physical,
scheduling and missing-outcome rules remain in the
[trading specification](../specs/trading-backtest.md).

## Forecast feedback diagnostics

The later diagnostic investigation compares the same model fitted at midnight
under two price-input sequences: recursive predictions versus earlier actual
prices revealed during the day. A third method simply repeats the preceding
actual price. The latter two methods receive information unavailable to the
complete midnight forecast; they are diagnostic only and do not change the
frozen 2025 trades.

The completed June batch retains 30 days and 8,640 targets. All three methods
have scores on the same 8,640 available intervals. The following scores are
pooled across those intervals, not averages of daily RMSE values.

| June 2025 method | MAE (AUD/MWh) | RMSE (AUD/MWh) |
|---|---:|---:|
| Recursive HGB | 183.05 | 1,139.23 |
| Actual-fed HGB | 133.83 | 1,037.11 |
| Repeat the preceding actual price | 52.04 | 470.55 |

Receiving updated actual price inputs reduced HGB's pooled June errors, but
simply repeating the preceding actual price performed better on both measures.
Actual-fed HGB did not improve every day: on 27 June its MAE was 171.36 versus
104.18 for recursion. A selected-day plot must not be presented as a conclusion
for every day in June or for the full year.

Paired permutation plots investigate which inputs the fitted model relies on
when other input columns remain fixed. Price lags were prominent in inspected
examples. Low within-day input variation can limit the effect of shuffling;
correlated lags and rolling summaries can share information, and shuffling can
create unrealistic combinations. These effects are neither causal feature
contributions nor evidence that removing a feature would improve a refitted
model. Later recursive inputs are not rebuilt after each shuffle.

Reconstructed recursive forecasts matched the original saved forecasts exactly
for all June targets. This supports interpreting the recorded forecast sequence;
it does not prove identical internal trees or that recursion alone caused the
observed weaknesses. Actual-fed methods also receive newer information.

**Evidence:** companion run `9f49f330db75492fbd9b7e72ec7d3f56`, linked to the final
trading run. Its [completion summary](../model_runs/forecast_diagnostics/9f49f330db75492fbd9b7e72ec7d3f56/summary.json)
and its other committed artifact tables provide the saved evidence for the
benchmark and permutation findings above. The current
[walkthrough's diagnostic view](../dashboards/trading_walkthrough/README.md#actual-price-inputs-and-trading-margins)
instead connects the two HGB prediction sequences to hypothetical trading
margins across June, with 12 June as a selected example. It does not display
the preceding-price benchmark or permutation importance. These hindsight
calculations leave the recorded annual trades unchanged.
The [diagnostics specification](../specs/forecast-diagnostics.md)
defines scoring populations, fixed-table importance and interpretation limits.

## What remains unresolved

These results apply to one region, one final-test year and the stated battery,
scheduling and information-availability assumptions. Immediate observations and
instantaneous midnight computation are simulation conventions, not measured
operational guarantees. Recorded source versions provide traceability but do
not establish which data vintage was actually available historically.

Possible follow-up work includes comparing recursion with a direct or
horizon-aware whole-day forecast, and comparing MAE selection with a
development-period trading objective under fixed battery rules. These are
proposals, not improvements established by the diagnostic plots. Any experiment
that uses the inspected 2025 outcomes to choose changes would need a genuinely
unexamined later test period; 2025 would no longer be untouched evidence for
those changes.

Independent fresh-environment reproduction and public dashboard deployment
remain unverified. See [project completion](project-reference.md#6-mvp-scope-completion-criteria-and-open-decisions)
for the distinction between completed historical execution and those remaining
checks.
