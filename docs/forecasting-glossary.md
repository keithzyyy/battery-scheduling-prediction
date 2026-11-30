# Working forecasting glossary

Last updated: 2026-11-30

This glossary introduces the terms through the project's chronology, then
collects their definitions for reference. The walkthrough explains the accepted
modelling convention and illustrates the trading stages still to be specified.
The [modelling spec](../specs/model-development.md) defines the implemented
procedure; the examples here are not execution evidence.

- **Agreed:** reserve the 2025 operating year for final historical evaluation,
  including the final trading backtest. Development can include both forecast
  and trading backtests.
- **Accepted development split:** use 2022 as initial fitting history, selected
  2023 operating days for parameter tuning, and all 366 operating days of 2024
  for development evaluation. The second HGB iteration is selected for planning
  the final backtest; further model iteration is outside this MVP.
- **Accepted timing assumption:** at operating day D 00:00 in fixed UTC+10,
  assume observations through settlement date D 00:00 are immediately available.
  Treat fitting, forecasting and scheduling as instantaneous at that simulated
  decision point. These are experimental assumptions, not measured publication
  delays or computation guarantees. The development procedure refits daily.

## Worked chronology

### 1. Establish the clock and the meaning of a row

All times below use **NEM market time: fixed AEST, UTC+10, without daylight
saving**. An **operating day** here means midnight to the next midnight on that
clock; this is our scheduling-day convention.

An **observation interval** lasts five minutes. Our normalized
`settlement_date` is its **interval-ending timestamp**: the RRP applies to the
preceding five minutes. Preserve that field and derive the operator-facing start:

$$
\text{interval\_start}=\text{settlement\_date}-5\text{ minutes}.
$$

For operating day D, forecast at D 00:00:

| Physical target interval | `interval_start` | `settlement_date` |
|---|---|---|
| First five minutes | D 00:00 | D 00:05 |
| Next five minutes | D 00:05 | D 00:10 |
| Last five minutes | D 23:55 | D+1 00:00 |

There are **288 intervals**, with either labelling convention. The last row
belongs to operating day D although its settlement date falls on D+1. AEMO
describes the fixed market clock and interval-ending convention in its
[NEM time requirements](https://www.aemo.com.au/-/media/files/initiatives/der/2023/project-edge---data-specification-part-a.pdf?la=en#page=24).

Displayed `+11:00` and `+10:00` offsets may reflect a daylight-saving-aware
timezone. DuckDB displays timezone-aware timestamps in its configured timezone;
the offsets alone do not establish incorrect source instants. Express correct
instants in fixed UTC+10 before deriving operating days, calendar features or
split boundaries. Conversion preserves the instant: `01:05+11:00` becomes
`00:05+10:00`. Simply replacing an offset does not preserve that instant.
[DuckDB timestamp documentation](https://duckdb.org/docs/1.5/sql/data_types/timestamp)

### 2. Separate development from the final historical test

| Population | Operating days | Purpose |
|---|---|---|
| **Development period** | 1 January 2022–31 December 2024 | Initial fitting, sampled 2023 tuning, 2024 development evaluation and design choices; trading simulations remain optional |
| **Final historical test / holdout** | 1 January–31 December 2025 | Evaluate the frozen procedure and report final results |

Using `interval_start`, the boundaries are inclusive at the start and exclusive
at the following midnight, all UTC+10:

- Development: `2022-01-01 <= interval_start < 2025-01-01`.
- Final year: `2025-01-01 <= interval_start < 2026-01-01`.

Equivalently, with $t=\text{settlement\_date}$:

$$
\begin{aligned}
\text{Development: }&2022\text{-}01\text{-}01\ 00{:}00<t
\leq2025\text{-}01\text{-}01\ 00{:}00,\\
\text{Final year: }&2025\text{-}01\text{-}01\ 00{:}00<t
\leq2026\text{-}01\text{-}01\ 00{:}00.
\end{aligned}
$$

The **final historical test** names the protected data period. A **backtest**
names a historical evaluation procedure. These are different concepts.
Deterministic data-quality inspection is distinct from using final-test
patterns or performance to choose the procedure. Learned preprocessing must
still be fitted only on eligible training examples.

### 3. Fit a candidate and replay a development forecast

The implemented workflow starts with a **training window** of eligible 2022
examples and tunes on sampled 2023 origins. At each origin, fit afresh on
expanding eligible actual history. The default schedule uses one three-day
block per month, independent of observed prices. Each **validation fold**
combines its training portion with held-out targets; a **validation block**
can contain several daily forecasts rather than exactly one 24-hour horizon.
The later full-2024 replay is development evaluation of the selected settings.

**Fitting** learns the estimator's trees and any learned preprocessing. A **training
example** combines eligible **features** with historical **targets**; it is not
necessarily one raw five-minute row. Features might use a seven-day **lookback
window**, although the training window spans years. A **lag** must specify its
reference: the forecast origin or the target timestamp. These feature examples
do not select a modelling architecture or a required lookback.

Consider forecasting operating day **7 July 2024**:

| Term | Meaning at this decision |
|---|---|
| **Forecast origin** | 7 July 2024 at 00:00: the simulated reference time from which we forecast |
| **Input cutoff** | Actual observations with settlement dates no later than 7 July 00:00 |
| **Availability time** | Assume an observation becomes usable immediately at its settlement-ending timestamp |
| **Target window** | 7 July 00:00 through 8 July 00:00: one full operating day |
| **Target interval** | One five-minute interval in that window |
| **Forecast resolution** | One price prediction per five-minute target interval |
| **Target labels** | 288 RRP values with **settlement dates** from 7 July 00:05 through 8 July 00:00 |
| **Forecast issuance time** | All 288 predictions are available at 7 July 00:00 under the instantaneous-computation assumption |
| **Scheduling decision time** | Commit the resulting full-day schedule at that same simulated midnight point |

The interval from 6 July 23:55 to 7 July 00:00 has just ended at the origin.
Its actual price, labelled by settlement date 7 July 00:00, is eligible input.
The first prediction is for settlement date 7 July 00:05. Its actual is not
available at the origin; later recursive steps use earlier predicted prices
where required, without waiting for new actuals. No bridging prediction is needed.

The **target-window duration** is 24 hours. Measured from the origin to each
target's settlement date, the first **forecast lead time** is 5 minutes and
the last is 24 hours. The latter is the **maximum forecast horizon**
under this glossary's convention. In five-minute steps, the 288 targets occupy
leads 1 through 288.

**Forecast frequency** and **refitting frequency** are separate concepts; both
are daily in the implemented development workflow. Each origin uses a fresh
estimator fitted on eligible actual history. Predicted prices belong only to
that day's temporary recursive state, not the next day's fitting labels.

### 4. Assess predictions and simulate trades during development

For a trading simulation, feed the predictions into the scheduler. Under the agreed policy, choose one
continuous charging block and one later continuous discharging block, or idle.
The numerical battery setup, block durations and permitted starts still need
decisions. Specify them before a development trading comparison and share
them across the forecast-based approaches being compared.

Commit the actions **at the operating day's midnight decision point**, using
the instantaneous-computation assumption. Once the subsequent
actual prices are revealed in the historical replay, score two outcomes:

| Evaluation | What is replayed and scored? | What does it measure? |
|---|---|---|
| **Forecast backtest** | Eligible inputs → predictions → comparison with actual target prices | Prediction errors, such as MAE, RMSE and errors by lead time |
| **Trading backtest / historical trading simulation** | Eligible inputs → forecasts → fixed battery actions → financial scoring at actual prices | Realised margin and differences from baseline strategies |

The simple historical forecast and ML forecast use the same scheduler. The
non-forecast heuristic has its own action rule. All trading comparisons share
battery constraints, financial accounting and comparison coverage. Precise
trading-baseline definitions and financial metrics remain open. The implemented
forecast comparison uses a previous-day seasonal-naive baseline and scores only
complete days with all 288 actual prices and required baseline inputs available;
excluded days are reported.

Repeat across the requested daily origins: this is **rolling-origin / walk-forward
evaluation**. The term alone does not prescribe refitting; our development
procedure explicitly uses fresh daily fits. The validation
predictions are **out-of-sample** relative to their fitted models, even though
their results can inform development choices.

Results by day help assess **performance stability**. **Prediction stability**
instead compares predictions for the same target across fits or updates;
daily predictions of different target days do not alone measure that. Errors
on fitted training observations are **residuals**, distinct from held-out
forecast errors.

Further chronological folds form **time-series cross-validation**. Our
development refits use an **expanding training window**. A **sliding training
window** is an alternative definition, not the selected procedure.

The **modelling experiment** develops and selects the forecasting procedure.
Development trading backtests connect that work to the business objective.
Prediction quality and trading margin remain separate measures: improving one
need not improve the other. Tuning selects the lowest pooled MAE over observed
actual targets on the fixed 2023 origins, requiring matching scored identities
across candidates; exact ties use declaration order. No baseline is required
for tuning. RMSE is reported but does not select the winner.

### 5. Freeze the complete procedure

Development results can inform changes to features, models, battery assumptions
and comparison rules. Settle those choices before inspecting the final 2025
performance.

The **frozen experiment** here means the complete forecasting-and-trading
procedure: eligibility, features, forecasting method, fitting/refitting rules,
battery setup, scheduling, baselines, missing-data rules and scoring. This is
broader than the modelling experiment alone.

Freezing the procedure need not freeze the learned trees. Refitting can
continue under the declared rules using currently eligible history. It does
not authorize retuning the method in response to final-test results.

### 6. Run the final trading backtest on 2025

For the first final-test operating day:

1. At **1 January 2025, 00:00**, construct eligible inputs under the frozen
   procedure, assuming actual observations through that settlement date are
   immediately available.
2. Predict 288 prices with **settlement dates from 1 January 2025, 00:05 through
   2 January 2025, 00:00**, inclusive at five-minute spacing.
3. Commit the resulting schedule **at that same simulated midnight point**,
   treating fitting, forecasting and scheduling as instantaneous.
4. Reveal actual prices for scoring. Assess forecast errors and compare
   realised trading margin with the baselines.
5. Repeat through operating day **31 December 2025**. Its last target has
   **settlement date 1 January 2026, 00:00**.

This **final historical evaluation** includes the **final trading backtest**
and can report forecast-backtest diagnostics. Neither set of results is used
to retune the experiment.

Already-observed 2025 values can become eligible input history for later days;
they enter refitting only if the frozen policy allows it. This differs from
using future prices or changing the procedure after seeing final-test results.

“Forecast” and “trading” describe **what is assessed**; “development” and
“final” describe **the period and purpose**. Both backtests can occur in both
periods without being duplicate tasks. Use **final trading backtest** for the
agreed 2025 financial simulation; avoid the ambiguous “historical forecast”.

## Definitions for reference

### Clock, intervals and forecast timing

| Term | Meaning we will use |
|---|---|
| **NEM market time** | Fixed AEST, UTC+10, without daylight-saving changes. |
| **Operating day** | Our midnight-to-midnight scheduling window in NEM market time. |
| **Observation interval** | The period represented by one recorded observation—for example, five minutes of market prices. |
| **Settlement date / interval-ending timestamp** | `settlement_date`, the end label for the interval represented by a recorded price. A label of `00:05` represents the preceding five minutes. |
| **Interval start** | A derived start label, five minutes before `settlement_date` for these observations. |
| **Forecast origin** | The simulated time from which we make a forecast and measure how far ahead its targets lie. |
| **Observation/input cutoff** | The latest observation timestamp permitted in the forecast inputs. It may precede the forecast origin. The information must also satisfy the availability rule. |
| **Availability time** | When a particular observation/version becomes usable—not necessarily its interval timestamp or our download time. |
| **Point-in-time eligibility** | Whether information would have been usable at a simulated decision time under the declared availability rules. |
| **Forecast issuance time** | When the generated predictions become available. This can follow the forecast origin if computation takes time. |
| **Scheduling decision time** | When the selected battery schedule is committed and fixed for subsequent scoring. |
| **Target interval** | One future interval whose price we predict. |
| **Target window** | The complete future period covered by the required predictions—for example, tomorrow’s midnight-to-midnight operating day. |
| **Forecast lead time $h$** | The distance from the forecast origin to a particular target, using its interval-ending timestamp in our dataset. |
| **Maximum forecast horizon $H$** | The furthest required lead time from the forecast origin. Authors sometimes use “horizon” more loosely; we will distinguish this from target-window duration. |
| **Forecast resolution** | The granularity of each prediction: five-minute prices versus hourly averages. |
| **Forecast frequency** | How often a new forecast is generated—for example, once daily. |
| **Retraining/refitting frequency** | How often the fitted model is updated. Daily forecasting does not automatically mean daily retraining. |

### Data, fitting and protected periods

| Term | Meaning we will use |
|---|---|
| **Training example** | One supervised input–target example. Depending on the formulation, it might represent a forecast origin with a whole target vector, or an origin–target pair. It is not necessarily one raw five-minute row. |
| **Feature** | An input supplied to the forecasting model, constructed from eligible information. |
| **Target / label** | The outcome the model learns to predict. It is known for eligible historical training examples but unknown when making the corresponding forecast. |
| **Actuals** | Observed target outcomes revealed for subsequent scoring; unavailable to the corresponding forecast and scheduling decision. |
| **Lag** | An earlier observation relative to a specified reference time. We must state whether that reference is the forecast origin or target time. |
| **Lookback window** | The historical span used to construct inputs—for example, the previous seven days. This differs from the training window. |
| **Training window** | The historical examples used for a particular model fit. It may cover months or years even when each example uses a seven-day lookback. |
| **Estimator parameters / hyperparameters** | Constructor settings such as loss, learning rate and maximum leaves; these are the saved parameters selected by tuning. |
| **Fitted estimator** | The model with trees learned from one permitted fitting population; a new daily fit creates another estimator. |
| **Fitting / training** | Learning the estimator's trees or preprocessing from the permitted training examples; distinct from selecting constructor settings. |
| **Refitting / retraining** | Repeating fitting when the permitted training data changes. It need not mean changing the algorithm or hyperparameters. |
| **Development set / period** | The data available for training, validation, exploration and design choices, including development trading comparisons. |
| **Validation set / period** | Held-out development observations used to compare features, models, strategies or settings. These are **not** the final historical test. |
| **Final historical test / final holdout** | The later protected evaluation period: 2025 operating days here. Its outcomes must not guide development choices. |
| **Out-of-sample** | Not used to fit the particular model making a prediction. Development-validation predictions can be out-of-sample without being final-test predictions. |
| **Modelling experiment** | Developing and selecting a forecasting procedure; development trading backtests can inform its business relevance. |
| **Frozen experiment** | A fixed specification of features, algorithms, constructor settings, scheduling, refitting and scoring rules. Learned trees may change through permitted refitting without retuning those rules. |

### Validation procedures, backtesting and interpretation

| Term | Meaning we will use |
|---|---|
| **Data validation** | Checking source structure, types, identity, coverage and quality; distinct from evaluating a predictive model. |
| **Model validation** | Assessing candidate predictive procedures on held-out development observations to support choices. |
| **Validation block** | A contiguous held-out section of development targets; it can contain one or many forecast days. |
| **Validation fold** | One chronological training–validation split: both its training portion and held-out validation block. |
| **Time-series cross-validation** | A collection of chronological development splits used to assess candidate procedures. |
| **Rolling-origin / walk-forward evaluation** | Generate forecasts from successive historical origins, using only information eligible at each origin. We will state the refitting policy separately. |
| **Expanding training window** | Retain earlier eligible training history and add newer examples as time advances. |
| **Sliding training window** | Move the training window forward while retaining a specified length and discarding older examples. |
| **Holdout evaluation** | Evaluate against a reserved later period. This describes the separation of data; it does not, by itself, specify whether the model is refitted within that period. |
| **Forecast backtest** | Replay historical forecasting decisions and evaluate prediction errors against subsequent actuals. |
| **Trading backtest / historical trading simulation** | Replay eligible information → forecasts → fixed battery actions → financial scoring using actual prices. |
| **Final historical evaluation** | Evaluate the frozen procedure on 2025, including forecast diagnostics and the final trading backtest. |
| **Final trading backtest** | The financial simulation on the agreed 2025 operating days under the frozen procedure. |
| **Evaluation protocol** | The complete procedure: origins, cutoffs, targets, training windows, refitting, exclusions and metrics. |
| **Residual** | An error on a fitted training observation; distinguish it from a held-out forecast error. |
| **Forecast error** | A difference between a forecast and its subsequent actual; state the sign convention when reporting signed errors. |
| **MAE / RMSE** | Mean absolute error / root mean squared error: prediction-error summaries, not financial outcomes. |
| **Realised trading margin** | Financial outcome of fixed simulated actions using actual prices and the declared costs and efficiency. |
| **Performance stability** | Variation in assessed prediction errors or financial outcomes across days, leads or other declared groups. |
| **Prediction stability** | Variation in predictions for the same target across different fits or updates. |

## Settled modelling choices and remaining decisions

The [modelling spec](../specs/model-development.md) records the selected features
and null policy, HGB family, recursive prediction strategy, expanding daily
refitting, development populations, tuning selection and forecast-comparison
coverage. The [two-iteration history](../specs/model-development.md#retrospective-development-iteration-history)
explains why development stopped at the second configuration.

Before final trading evaluation, still specify:

- Numerical battery settings, block durations, permitted starts and tie rules.
- Trading baselines, financial metrics and missing-data eligibility for schedules
  and realised outcomes; these are distinct from forecast-comparison coverage.
- Final source/version selection, artifact requirements and the frozen rule for
  incorporating already-observed final-period history into later fits.

The immediate-availability assumption does not reconstruct historical
publication delays or price revisions. Downloading historical actuals now
does not establish which version was available at each past origin. Record
that limitation when interpreting the replay.

The [project reference](project-reference.md) provides the broader scope.
Unresolved items above still need decisions before final evaluation.
