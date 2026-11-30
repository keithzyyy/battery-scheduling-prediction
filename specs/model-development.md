# Model development specification

Status: Implemented
Last updated: 2026-11-30

The engine, tuning/evaluation orchestration, versioned artifacts and terminal
listing are implemented in [src/model_development.py](../src/model_development.py)
and the entrypoints described in section 3. The
[notebook prototype](../notebooks/model_development.ipynb) remains exploratory.
Permanent engine and workflow tests are implemented; section 5 records their
coverage and verification. Implementation status does not establish predictive quality
or a verified full-year evaluation; section 5 distinguishes the evidence.

## Decision memo

This memo explains accepted choices. Sections 1-5 define their observable
contracts and evidence, without requiring private implementation details.
Use the [forecasting glossary](../docs/forecasting-glossary.md) for terminology
and the [project reference](../docs/project-reference.md) for the wider objective.

- **Goal:** Develop next-operating-day electricity-price forecasts, select
  parameters using sampled 2023 forecasts, and assess them on 2024. Keep final
  2025 forecast/trading evaluation separate from development decisions.
- **Decisions and reasons:**
  - **Calendar separation:** use 2022 as initial fitting history, selected 2023
    operating days for tuning and all 366 operating days of 2024 for development
    evaluation. A limited iteration can follow 2024 error analysis. Freeze the
    procedure before final 2025 evaluation; do not retune from its outcomes.
  - **Time and information:** at D 00:00 in fixed UTC+10, use actual observations
    with settlement dates <= D 00:00. Assume immediate interval-ending
    availability and instantaneous forecasting/scheduling. These are simulation
    assumptions, not publication-delay or runtime guarantees.
  - **Complete forecast:** produce all 288 prices together, for interval starts
    D 00:00 through D 23:55 and settlement endings D 00:05 through D+1 00:00.
    The eventual scheduler needs the whole day's predictions at its decision time.
  - **Recursive strategy:** use preceding predictions when later price features
    require them. Direct/multi-output methods could also supply a complete
    forecast, but recursion is the chosen practical implementation. Actual-fed
    rolling one-step predictions are not all available at midnight.
  - **Fresh daily fitting:** use expanding eligible actual history and a new
    HistGradientBoostingRegressor at each requested origin. Keep its parameters
    fixed within a rollout/replay; use a fixed seed, no warm start and no internal
    early stopping. Avoid the scope and cost of five-minute refitting.
  - **Feature and null policy:** share immutable FeatureConfig and categorical
    representation between fitting/prediction. Exclude unobserved target labels
    from fitting while retaining predictor NaNs and actual history. Zero is a
    legitimate price. Demand uses observed whole-day lags; profiles are frozen
    from actual history at each origin so predictions do not become evidence
    for those observed-history summaries.
  - **Bounded tuning:** use one three-day block per month, rotating the starting
    weekday and anchoring on/after the eighth. Explicit origins can override the
    resulting 36 dates. Select dates independently of observed price outcomes.
    Initial candidates use default FeatureConfig and max_leaf_nodes 15 versus 31,
    with learning_rate 0.1, max_iter 100 and seed 42 otherwise fixed.
  - **Selection:** rank candidates by full-precision pooled MAE over available
    actual target prices. Require the same scored identities across candidates;
    exact ties use declaration order. RMSE is diagnostic. A baseline is not
    required to rank tuning candidates.
  - **Evaluation comparison:** use one previous-day seasonal-naive baseline on
    2024. Compare only whole days with all actual targets and baseline inputs
    available, exposing excluded days. This avoids unequal comparison populations.
  - **Source provenance:** load current 2022-2023 versions once for tuning and
    record their identities/paths. Evaluation inherits those versions and selects
    current 2024 versions once. This preserves the historical observations
    associated with parameter selection, while recording added evaluation data.
  - **Small execution layer:** load/prepare observations once per run; share the
    preparation function with analysis notebooks. Save execution metadata in
    settings.json and outcome metadata in selection.json. Use machine-readable
    run IDs, an optional metadata label and a terminal listing to choose a tuning
    run. Keep full row-level inspection in notebooks and production diagnostics
    compact. Combined evaluation tables make paired errors easy to inspect.
  - **Invocation timing:** report elapsed time at the tuning/evaluation
    entrypoint boundary so a long execution has one understandable total.
    Keep this terminal-only; do not add redundant metadata fields or infer
    total invocation time from overlapping daily phase timings.
- **Alternatives/deferred:**
  - Defer additional model families, demand forecasting, intraday refitting,
    direct/multi-output or rolling actual-fed forecasting, and automatic imputation.
  - Defer extra dataset exports, separate dataset-selection files, checksums,
    dataset-release registries and dedicated reproduction machinery. Recorded
    provenance and contract-based tests serve the current purpose.
  - Defer full per-row production diagnostic files, saved daily estimators,
    external experiment tracking, CSV export from the listing and an interactive
    picker. The notebook's detailed inspection option remains available.
  - Development trading simulations are optional later work. Settle battery and
    scheduling assumptions before any financial comparison that uses them.
- **Open questions outside this contract:**
  - Final-2025 trading artifacts/rules and eligibility of already-observed
    final-period history under that future frozen procedure.
  - Operational publication-delay/computation modelling and any future work
    beyond the bounded development iterations below remain outside this MVP.

### Retrospective development iteration history

- **Iteration 1: diagnose the initial configuration.** The initial search used
  squared-error loss, 15/31-leaf candidates and no L2 penalty. Its 2024 evaluation
  showed higher aggregate error than the previous-day baseline, with large
  overpredictions contributing much of the absolute error. This motivated testing
  absolute-error training and regularization rather than assuming that more
  leaves or new features would solve the problem. The
  [first analysis notebook](../notebooks/model_iteration.ipynb#findings-and-next-iteration)
  records the diagnostics and reasons for retaining other settings.
- **Iteration 2: assess the revised configuration.** All four candidates used
  absolute-error loss, combining the same 15/31 leaf counts with L2 values 0/0.1.
  The selected configuration's saved 2024 results show lower MAE and RMSE than
  both the first HGB iteration and baseline. Local five-minute direction agreement
  remains weaker than baseline, and large price changes remain difficult. The
  [second analysis notebook](../notebooks/model_iteration_v2.ipynb#findings-and-decision-before-the-final-backtest)
  contains the numerical comparison, plots and interpretation limits. These
  results do not isolate the contribution of loss versus regularization, or
  establish equality of recorded source versions between the runs.
- **Accepted stopping decision:** use the second iteration as the selected
  forecasting configuration for planning the final backtest, with no further
  model iteration for this MVP. This bounds development after an improvement;
  it does not establish optimal forecasts or profitable schedules. Fix the
  battery settings, scheduling/comparison rules and final source policy before
  evaluating 2025, without retuning from its outcomes. This history records
  experiment choices; it does not restrict the general configurable interfaces.

## Feature walkthrough

**Illustrative daily replay:** at 1 January 2023 00:00, fit on eligible actual
history through that midnight. Forecast settlement endings 00:05 through the
next midnight recursively. Lag one initially uses actual RRP ending at origin,
then preceding predicted prices. At the next origin, fit afresh from newly
eligible actual history, never from the old prediction buffer. Nonconsecutive
origins include intervening actuals in later fits without forecasting those days.

**Illustrative scoring:** actual prices `[40, missing, 60]` and predictions
`[50, 55, 65]` give tuning MAE `(10 + 5) / 2 = 7.5`. The missing target is excluded
for every candidate, with coverage reported. In 2024 comparison, any missing
actual or required previous-day baseline price excludes its entire operating
day from both methods' scores. Predictions remain available for investigation.
If every comparison day is excluded, return unavailable metrics, not zero errors.

**Source example:** if tuning used January 2023 version V1 and current later
points to V2, evaluation still loads V1 for that historical partition. It selects
current 2024 versions once at startup. These labels are illustrative; actual IDs
and paths are recorded in execution metadata. No dataset copy is required.

**Failure variation:** structural errors, invalid predictions or persistence
failures stop execution. Partial files can remain, but no tuning selection is
published before its required outputs finish. Missing price measurements follow
the scoring/null rules rather than being silently repaired.

The diagram describes the implemented workflow. The examples above are
illustrative; they are not evidence of an executed experiment. See section 5
for permanent tests, temporary checks and user-reported execution.

```mermaid
flowchart TD
    DATA["Tuning: current 2022-2023 versions once<br/>Prepare observations and record provenance"]

    subgraph TUNING["Tuning on selected 2023 operating days"]
        ORIGINS{"Explicit origins supplied?"}
        MANUAL["Use the supplied dates"]
        DEFAULT["Empty list: generate 36 dates<br/>Rotating three-day monthly blocks"]
        subgraph CANDIDATES["Repeat for EACH parameter candidate"]
            REPLAY["Same observations, features and origins<br/>Fresh actual-history fit at each origin"]
            DAILY["Freeze 288 recursive predictions<br/>Advance to the next requested origin"]
            SCORE["Score available actual target intervals<br/>Same scored identities; no tuning baseline"]
            REPLAY --> DAILY --> SCORE
        end
        PICK["Lowest pooled MAE; exact ties use declaration order<br/>No scoreable targets: fail without selection"]
        SAVE["Save required candidate outputs and score table<br/>Write selection.json last"]
        ORIGINS -->|Yes| MANUAL
        ORIGINS -->|No: empty list| DEFAULT
        MANUAL --> REPLAY
        DEFAULT --> REPLAY
        SCORE --> PICK --> SAVE
    end

    LIST["Read-only terminal listing<br/>Choose and copy a full tuning run ID"]
    SOURCES["Evaluation: inherit tuning's 2022-2023 versions<br/>Select current 2024 versions once"]
    subgraph EVALUATION["2024 evaluation with the chosen settings"]
        YEAR["Fresh fits at each configured midnight<br/>Generate model and previous-day baseline predictions"]
        COVERAGE["Compare complete days only<br/>Retain all predictions; report excluded days"]
        RESULTS["Write combined results and diagnostics<br/>Write overall-metrics.json last<br/>No eligible days: null comparison metrics; normal return"]
        YEAR --> COVERAGE --> RESULTS
    end

    DATA --> ORIGINS
    SAVE --> LIST --> SOURCES --> YEAR
```

## 1. What are we building?

- A reusable feature/fitting/recursive replay engine and a small execution layer
  for tuning, chosen-configuration evaluation and terminal run discovery.
- Tuning compares fixed parameter candidates on selected 2023 days. Evaluation
  loads one explicitly selected tuning outcome and assesses it against a baseline
  over 2024; it does not repeat the parameter search.
- Success means origin-safe predictions, correct scoring populations, traceable
  inputs/settings and readable artifacts. Execution success alone establishes
  neither predictive quality nor financial usefulness.

## 2. What do the inputs, outputs and states mean?

### Observations and time boundaries

- An observation represents one region and one five-minute interval, keyed by
  `(region, settlement_date)`. RRP is the price target in AUD/MWh;
  `total_demand` is historical demand context in MW.
- Required source columns are `region`, `settlement_date`, `interval_start`,
  `rrp` and `total_demand`. Additional source/provenance columns may be retained.
- For feature construction and each fitting/forecast history, supply one
  nonempty, non-null region with unique chronologically ordered timestamps
  on a complete five-minute grid in fixed UTC+10. Interval start
  equals settlement date minus five minutes. Measurements must already be real
  numeric values; nulls are allowed, infinite values are not.
- An operating-period split uses interval starts in `[start, end)`. The 2024
  population therefore has settlement dates **after 1 January 2024 00:00 and
  through 1 January 2025 00:00 inclusive**. That last ending label belongs to
  the 2024 operating period, not a 2025 operating interval.
- Origin is the simulated forecast decision time and actual-information cutoff.
  Target settlement date advances during recursion; origin does not.

### History, fitting views and recursive state

| Concept | Required meaning |
|---|---|
| Observed history | All supplied actual rows through origin, including null measurements and rows unsuitable for fitting. |
| Fitting population | Rows with interval start >= fitting_start and settlement date <= origin. Earlier supplied context may still support their features. |
| Fitting eligibility | Fitting-population membership AND observed current RRP target; predictor completeness is diagnostic only. |
| Model inputs X and labels y | Explicitly selected ordered features and eligible actual RRP labels. Source columns are not implicitly all predictors. |
| FittedForecaster | A fitted estimator associated with its feature settings, origin and estimator-only fitting duration. |
| ForecastState | Temporary price context containing actuals then predictions, observed demand, frozen profiles and known future calendar information. Its internal storage layout is not contractual. |
| Frozen predictions | Completed forecast values with origin and target identities that later actuals/refitting cannot alter. |

### FeatureConfig and selected predictors

FeatureConfig is immutable. Defaults below describe the initial feature
configuration, not evidence that these features or model parameters are optimal.

| Setting | Default / meaning |
|---|---|
| `calendar_features` | `("hour", "weekday", "month")` |
| `calendar_interactions` | `("noon_second_half_year", "midyear_evening")` |
| `price_lags` | `(1, 12, 288, 2016)` five-minute steps |
| `price_window`, `price_statistics` | `288`; `("mean", "median", "std", "range", "iqr")` |
| `demand_lags_days` | `(1,)` positive whole days, each 288 intervals |
| `condition_window`, `price_conditions` | `288`; `("zero", "negative", "above_high", "below_low")` |
| `high_price_threshold`, `low_price_threshold` | `1000.0`, `-50.0` AUD/MWh |
| `calendar_profile_keys` | `("month_interval_start", "hour_interval_start")` |
| `calendar_profile_min_observations` | `1` earlier non-null matching price |
| `profile_statistics` | `("mean", "median", "count")` |

- Empty selection tuples exclude a family from model inputs. Empty lag tuples
  disable those lag columns. `calendar_profile_keys=None` disables profiles
  regardless of selected profile statistics; an empty grouping tuple is invalid.
- Calculation settings and predictor selection are distinct: unused calendar
  columns may remain necessary for profile grouping. Generating a column does
  not automatically select it for X.
- `generation_kwargs()` supplies the existing generator's calculation arguments;
  `predictor_columns()` derives deterministic concrete names in family and
  selection order. At least one predictor is required. Reject duplicate or
  unsupported selections, nonpositive counts/lags, boolean counts and nonfinite
  thresholds.
- Base calendar candidates are hour, weekday, weekend flag, month and five-minute
  slot. Weekdays use Monday=0 through Sunday=6. The initial model selection omits
  the full five-minute-slot predictor when using hour.

### Replay outputs and diagnostics

- Each forecast row contains `region`, `forecast_origin`, `step` (1-288),
  `interval_start`, `settlement_date` and finite `predicted_rrp`.
- Evaluated rows additionally contain `actual_rrp`, `actual_row_present`,
  `is_scored` and `error` (prediction minus actual).
- `run_walk_forward` returns a dictionary containing `predictions`,
  `daily_metrics`, `overall_metrics`, `availability_summary`,
  `daily_diagnostics`, `origins`, `feature_config` and a `model_params` copy.
- Daily diagnostics retain fitting/history counts and phase timings. The
  engine API can retain full details through `retain_details`; production
  orchestration uses compact summaries only and exposes no such YAML setting.
  Do not retain a fitted estimator/full training table for every origin.
- Durations are measured results, not simulated information delays. Nested
  timings overlap: estimator fitting is part of factory time and must not be
  added again when interpreting total runtime.

## 3. What behavior is required?

### Historical features and shared model preparation

- Preserve source rows, ordering, index and source measurements. Do not impute,
  clip, drop incomplete rows, repair gaps or deduplicate inside feature generation.
  Generated columns with existing generated names may be replaced.
- Calendar features describe the target's interval start. Selective interactions
  flag July-December hours 11-13 and June-August hours 17-20, respectively; these
  are candidate predictors, not established explanations of price behavior.
- For target settlement date e, price lag k references `e - k * five minutes`.
  Missing lookback or source measurements produce null feature values.
- Rolling level/spread features use the preceding `price_window` intervals,
  excluding the target. Require a full non-null window. Standard deviation is
  population standard deviation; IQR uses linearly interpolated quartiles.
- Condition fractions use the preceding complete `condition_window`: zero,
  negative, strictly above the high threshold and strictly below the low
  threshold. A missing price must not become a known non-event.
- Demand lag d references `e - d days`. Require positive whole-day lag settings;
  do not supply contemporaneous actual demand for future price targets.
- Historical calendar profiles pool strictly earlier non-null prices matching
  the configured calendar keys, across years. Count remains valid below the
  minimum, including zero; mean/median remain null until the minimum is met.
- Model preparation selects only configured predictors in the derived order.
  Hour, weekday and month share fixed categorical domains 0-23, 0-6 and 1-12
  between fitting and prediction. Flags are numeric 0/1; other selected numeric
  values use float64 while preserving NaNs. Reject invalid categories, missing
  selected columns and nonnumeric or infinite non-null predictor values.

### Availability and fitting

- Report per-selected-feature availability in `summary`, missing-cell identities
  and causes in `details`, and source-row fitting flags in `eligibility`.
- Distinguish unavailable lookback, source-null dependencies, insufficient
  comparable profile history and unclassified nulls. Cause flags may overlap;
  their sum is not the number of distinct missing cells. Reports describe
  supplied history; fitting eligibility separately identifies its fitting subset.
- Eligibility contains `region`, `settlement_date`, `in_fitting_population`,
  `target_observed`, `selected_predictors_complete` and `use_for_fit`.
  `use_for_fit = in_fitting_population & target_observed`.
- Fit only observed finite target RRP, retaining selected predictor NaNs.
  Reject empty eligible fitting populations and mismatched row identities/masks.
  Do not lose excluded rows from observed history.
- Create a fresh HGB estimator using a fixed integer random seed,
  `early_stopping=False`, `warm_start=False` and native categorical input
  representation. Keep caller-owned data and settings unchanged.
- **Current implementation limitation:** `fit_forecaster` rejects selected columns
  that are entirely missing within X_fit because the installed estimator failed
  to bin them in synthetic checks. This is distinct from ordinary partial-NaN
  support; it is not a general claim that all estimators require such rejection.

### Recursive forecasting and replay lifecycle

1. Validate a nonempty tuple of distinct increasing UTC+10 midnight origins and
   a fitting start before the first origin. Consecutive dates are not required.
2. At each origin, reveal actual history through that settlement date inclusive.
   Build historical features, report eligibility and fit afresh with the same
   feature settings/parameters used throughout this replay.
3. Initialize isolated forecast state from complete history ending exactly at
   origin. Known future calendar values contain no future actual RRP/demand.
4. For steps 1-288, construct the next feature row, predict one finite RRP and
   append it to temporary price context. Preserve exact five-minute alignment;
   reject skipped/repeated targets, nonfinite predictions and horizon overflow.
5. Price lags/windows/conditions may use earlier predictions. Demand references
   stay in observed history. Profile count/mean/median are looked up from actual
   history frozen at origin; unseen groups have count zero and null mean/median.
6. Freeze the day's forecast before consulting its target actuals. Advancing
   the simulated origin reveals new actuals; it does not make earlier predictions
   into actual labels. Earlier forecasts remain unchanged by later fits/outcomes.
7. At the next requested origin, repeat from actual history, including intervening
   days even if they were not forecast. Do not perform an extra fit after the
   final forecast merely to consume that day's actual observations.
8. Evaluate the frozen forecasts and return result/diagnostic tables. Input,
   estimator and unexpected failures propagate and stop the replay; do not
   silently skip an invalid origin or substitute repaired/imputed data.

The first fit at 1 January 2024 includes completed 2022-2023 operating history.
The last fit at 31 December 2024 excludes that day's future actuals. A fresh fit
at 1 January 2025 can therefore incorporate the completed final 2024 day.

### Scoring, selection and evaluation baseline

- Join actual prices to frozen forecasts using unambiguous region/settlement
  identities. Error is prediction minus actual. Do not alter earlier forecasts
  after seeing outcomes. Absence differs from a present row with null actual RRP.
- **Tuning:** score each interval with an available finite actual RRP; model
  predictions must be finite. Do not discard a whole day for missing actuals.
  Compare exact scored `(forecast_origin, region, settlement_date)` sets across
  candidates, not just counts. Mismatches stop selection.
- Pooled MAE is total absolute error divided by scored intervals; pooled RMSE is
  the square root of pooled mean squared error. Do not average daily RMSE.
  Report coverage and null daily scores with no targets. No additional minimum
  coverage percentage is imposed.
- Select the smallest full-precision pooled MAE. Exact ties choose the earlier
  declared candidate; display rounding does not create a tie. No scoreable
  targets means tuning fails without writing selection.json.
- **2024 baseline:** target ending e uses actual RRP at e minus one day. These
  timestamps remain at/before origin throughout the daily horizon. Missing
  baseline inputs remain unavailable; do not substitute or impute prices.
- **2024 comparison:** include an origin only when all 288 actual RRP values and
  all 288 baseline inputs exist and are non-null/finite. Missing values exclude
  the entire day from both methods' aggregates. Nonfinite model predictions are
  execution errors, not ordinary comparison exclusions.
- Retain excluded-day predictions, report missing counts/reasons, and continue
  normal refitting. Scoring exclusion does not discard actual observations from
  later fitting history.
- With no eligible comparison days, preserve outputs and return normally with
  `comparison_status=no_eligible_days` and null scores, not zero errors.
- The existing finite-model-prediction evaluator uses actual availability only.
  Production comparison must explicitly handle baseline missingness and whole-day
  eligibility; do not present available-interval engine metrics as complete-day
  comparison metrics.

### Principal public interfaces

These engine interfaces are implemented in `src/model_development.py`. The
preceding rules define their observable contracts without prescribing private
helpers or buffer containers. The notebook retains its exploratory prototype.

```python
def generate_feature_table(
    data: pd.DataFrame,
    *,
    price_lags: tuple[int, ...] = (1, 12, 288, 2016),
    price_window: int = 288,
    demand_lags_days: tuple[int, ...] = (1,),
    condition_window: int = 288,
    high_price_threshold: float = 1000.0,
    low_price_threshold: float = -50.0,
    calendar_profile_keys: tuple[str, ...] | None = (
        "month_interval_start", "hour_interval_start"
    ),
    calendar_profile_min_observations: int = 1,
) -> pd.DataFrame:
    """Return source rows plus causal features; reject invalid settings/history.

    Preserve source values/index/order and feature nulls; perform no fitting,
    predictor selection, imputation or filesystem operations.
    """
    ...


def prepare_model_input(
    feature_rows: pd.DataFrame, config: FeatureConfig
) -> pd.DataFrame:
    """Return ordered selected predictors with the shared categorical/numeric schema.

    Preserve input rows and NaNs; reject missing/invalid predictor columns.
    """
    ...


def report_feature_availability(
    history: pd.DataFrame,
    feature_table: pd.DataFrame,
    config: FeatureConfig,
    *,
    fitting_start: pd.Timestamp,
    origin: pd.Timestamp,
) -> dict[str, pd.DataFrame]:
    """Return summary/details/eligibility without filtering or altering history.

    Require corresponding source rows and origin-gated history; reject mismatches.
    """
    ...


def fit_forecaster(
    feature_table: pd.DataFrame,
    eligibility: pd.DataFrame,
    config: FeatureConfig,
    model_params: dict[str, object],
    *,
    origin: pd.Timestamp,
) -> FittedForecaster:
    """Return a fresh fitted estimator with its settings, origin and fit duration.

    Validate eligibility/settings and finite labels; preserve caller inputs and
    propagate fitting failures. Selected partial predictor NaNs remain allowed.
    """
    ...


def run_daily_fit(
    history: pd.DataFrame,
    *,
    origin: pd.Timestamp,
    fitting_start: pd.Timestamp,
    feature_config: FeatureConfig,
    model_params: dict[str, object],
    retain_details: bool = False,
    verbose: bool = True,
) -> tuple[FittedForecaster, dict[str, object]]:
    """Prepare one origin-gated fit and return its model and diagnostic tables/counts.

    Retain full details only when requested; optionally emit INFO progress logs.
    Propagate errors without writing artifacts or obtaining future observations.
    """
    ...


def forecast_operating_day(
    forecaster: FittedForecaster, history: pd.DataFrame
) -> pd.DataFrame:
    """Return 288 ordered fixed-origin recursive forecasts from eligible actual history.

    Preserve actuals/model, obtain no future actuals and reject invalid state or
    nonfinite predictions. Perform no fitting or filesystem operations.
    """
    ...


def evaluate_frozen_predictions(
    predictions: pd.DataFrame, observed_data: pd.DataFrame
) -> dict[str, pd.DataFrame]:
    """Return aligned predictions plus daily/overall metrics for observed actuals.

    Preserve inputs, report missing outcomes, and reject ambiguous keys/invalid
    actual numeric values. This interface expects finite model predictions.
    """
    ...


def run_walk_forward(
    observed_data: pd.DataFrame,
    origins: tuple[str | pd.Timestamp, ...],
    *,
    fitting_start: str | pd.Timestamp,
    feature_config: FeatureConfig,
    model_params: dict[str, object],
    retain_details: bool = False,
    verbose: bool = True,
) -> dict[str, object]:
    """Return replay predictions, metrics, availability and daily diagnostics/settings.

    Validate origins, fit fresh on actual prefixes and freeze each recursive
    forecast. Keep settings fixed, preserve inputs, optionally emit INFO progress,
    and propagate failures. Read/write no files; do not configure logging.
    """
    ...
```

Supporting responsibilities remain separate: `get_history_at_origin` gates
actual observations; `generate_training_features` applies generation settings;
`initialize_forecast_state` prepares isolated context; and
`construct_prediction_features` creates one selected, typed prediction row.
Their responsibilities must not leak future actual observations into forecasting.

### Source module and entrypoint bindings

These components are implemented. The reusable engine and orchestrators live in
the source module; entrypoints adapt configuration and own their CLI bindings.

| Component | Responsibility |
|---|---|
| `src/model_development.py` | Loading/preparation, configuration adaptation, the engine, tuning/evaluation and compact run-summary readers. |
| `load_current_validated_datasets` | Resolve current publications once, load their explicit Parquet paths and return observation/source-version records. |
| `prepare_model_observations` | Convert aware settlement instants to fixed UTC+10, derive starts, sort/check structure and preserve actual values/nulls/context. No fitting or implicit lower cutoff at fitting_start. |
| `feature_config_from_mapping` | Reject unknown/invalid feature settings, convert known YAML list fields to tuples, preserve profile null, and apply FeatureConfig rules. |
| `resolve_tuning_origins` | Validate explicit 2023 origins or expand the empty list into the default 36-date schedule. |
| `run_tuning` | Resolve one experiment, load/prepare once, replay candidates, persist results and select parameters. No baseline or extra final estimator fit. |
| `run_evaluation` | Load an explicit tuning result, inherit settings/history versions, replay configured 2024 origins and persist combined baseline comparison. |
| `list_model_runs` | Return tuning/evaluation summary rows from small metadata files, without reading datasets or prediction tables. |
| `entrypoint.tune_forecast` | Prepare configured arguments and FeatureConfig, then call run_tuning under generic logging. |
| `entrypoint.evaluate_forecast` | Prepare configured evaluation bounds and the explicit CLI tuning ID, then call run_evaluation under generic logging. |
| `entrypoint.list_model_runs` | Print two linked terminal tables and per-run diagnostics; require only the configured run root, without logging setup. |

Tuning/evaluation entrypoints load exactly the selected project root's config.yml
once and reuse the [generic logging lifecycle](entrypoint.md). Keep root discovery,
relative path resolution, handler restoration and exception precedence unchanged.
Source code emits phase-level module logs; the wrapper owns fatal tracebacks.
Imports must not read config, set up logging or execute modelling.

Both execution entrypoints measure elapsed seconds around the complete `main()`
call with a monotonic performance counter. Include configuration preparation,
source execution and logging finalization; exclude imports, CLI parsing and
the timing print itself. Print the total to the terminal in `finally`, after
wrapper finalization when it was entered, on success, failure or interruption.
Terminal output is best-effort: a closed/unavailable output stream must not
replace the source result or escaping exception. This adds no duration field
to settings/selection metadata and does not append to finalized log artifacts.
The read-only listing does not acquire this execution timer.

```powershell
python -m entrypoint.tune_forecast [project_root]
python -m entrypoint.evaluate_forecast [project_root] --tuning-run-id <run-id>
python -m entrypoint.list_model_runs [project_root]
```

Bracketed root notation is illustrative, not literal command text. The required
named tuning-ID argument is a deliberate model-specific exception to the generic
entrypoint convention that all pipeline settings live in YAML. It enables no
other per-setting CLI overrides. The read-only listing is another explicit
binding exception: read the root config's run directory without requiring logging
settings, invoking the wrapper or creating log artifacts. The generic entrypoint
document is unchanged by this model-specific contract.

Evaluation resolves the supplied tuning ID only beneath the configured tuning
root. Reject missing/contradictory required selection metadata before fitting;
never automatically choose a newest/closest run. Parameters mean constructor
settings, not learned trees. First-2024 fitting happens afresh at its first origin.

### Configuration contract

The modelling sections are configured in `config.yml`. Ingestion, validation and
shared logging settings remain separate. The example below records the agreed
initial settings; it is not a claim about which settings a particular run used.
Each execution's settings.json records its resolved inputs.

```yaml
model_runs_directory: model_runs

forecast_tuning:
  validation_directory: data/validation
  region: VIC1
  label: hgb-v1
  fitting_start: "2022-01-01 00:00+10:00"

  # Required list. Empty uses the default 36 dates; otherwise use these origins.
  origins: []

  feature_config:
    calendar_features: [hour, weekday, month]
    calendar_interactions: [noon_second_half_year, midyear_evening]
    price_lags: [1, 12, 288, 2016]
    price_window: 288
    price_statistics: [mean, median, std, range, iqr]
    demand_lags_days: [1]
    condition_window: 288
    price_conditions: [zero, negative, above_high, below_low]
    high_price_threshold: 1000.0
    low_price_threshold: -50.0
    calendar_profile_keys: [month_interval_start, hour_interval_start]
    calendar_profile_min_observations: 1
    profile_statistics: [mean, median, count]

  model_parameters:
    random_state: 42
    early_stopping: false
    warm_start: false
    categorical_features: from_dtype

  candidates:
    - learning_rate: 0.1
      max_iter: 100
      max_leaf_nodes: 15
    - learning_rate: 0.1
      max_iter: 100
      max_leaf_nodes: 31

  # Allowed value: mae. Use pooled observed-interval MAE, then declaration order.
  # RMSE is reported, but is not a selection option in this version.
  selection_metric: mae

forecast_evaluation:
  validation_directory: data/validation
  origins:
    first: "2024-01-01 00:00+10:00"
    last: "2024-12-31 00:00+10:00"
```

- `model_runs_directory` and each applicable `validation_directory` are required
  nonblank directory strings. Resolve relative values against the project root;
  derive stage directories from the shared run root.
- Tuning requires region, fitting_start, origins, feature_config,
  model_parameters, candidates and selection_metric. Region must be supported
  by ingestion. Optional label defaults to null; a supplied non-null value must
  be a nonblank string. It is metadata, not a directory component.
- Missing feature fields use the section-2 defaults; unknown fields fail. YAML
  selections/lags/grouping use lists, not scalar strings. Profile null disables
  the family. Do not silently coerce strings into numbers/booleans. Reject unknown
  stage-level keys while permitting unrelated pipeline sections at the root.
- Tuning origins must be a list. Missing/null is invalid; `[]` selects the default.
  Explicit entries are distinct increasing UTC+10 midnights in 2023. The default
  starts each month's block on weekday `(month - 1) % 7`, Monday=0, choosing its
  first occurrence on/after day 8 and the next two days. Save the expanded dates.
  Never inspect prices to choose origins.
- Fitting start must be a UTC+10 midnight before the first origin. Its agreed
  initial value is 1 January 2022; the pure engine retains its general interface.
- Candidates are a nonempty ordered list of nonempty estimator-parameter mappings.
  Fixed settings and candidate keys must not overlap, avoiding ambiguous overrides.
  Reject unknown constructor parameters or invalid values before candidate fits.
  Fixed controls require nonboolean integer random_state, early_stopping=false,
  warm_start=false and categorical_features=from_dtype. Record full resolved
  constructor parameters, including defaults such as loss, not just differing
  keys. Values must be JSON-compatible.
- Evaluation requires first/last UTC+10 midnight origins in 2024, first <= last;
  expand daily, inclusively. The agreed experiment uses the full example range
  (366 days); shorter ranges permit focused checks. Region, fitting start,
  features and parameters come from tuning and cannot be overridden here.
- Production config has no retain_details, dataset_selection_file,
  selected_tuning_run or per-stage output_directory. Engine APIs still permit
  detailed inspection. Listing exposes no CSV-export option.

### Loading, preparation and source inheritance

- Tuning reads current published references once for the requested region's
  2022-2023 partitions, then loads exact Parquet paths. Reuse references-first
  loading, rather than scanning all historical candidate versions.
- Evaluation loads the tuning settings' exact 2022-2023 sources directly, without
  consulting their changed current references. Select additional current 2024
  versions once at startup. Missing/unreadable recorded versions or inconsistent
  publication identities are fatal; never silently substitute another version.
- Record the complete selection actually used. Version identity/file retention
  are the storage contract; this version adds no hash enforcement or guarantee
  against out-of-band manual modification/deletion.
- Convert aware timestamps by instant to fixed UTC+10; reject naive/uninterpretable
  timestamps rather than guessing. Derive starts, sort, check one-region identity
  and complete five-minute history. Preserve numeric nulls and pre-fitting context.
- Load/prepare once per run and share the table across candidates. Generate
  historical training features at each origin. Do not rediscover current sources
  inside candidate or daily loops.
- Include the closing settlement ending for each operating period: 1 January
  2024 midnight belongs to 2023, and 1 January 2025 midnight belongs to 2024.
  Do not split solely by settlement-ending year.
- Basic error analysis reads saved predictions/actuals/errors; additional analysis
  can read recorded source paths. No dataset-selection sidecar, static export
  or dedicated reproduction workflow is required.

### Artifact layout and serialization conventions

These schemas define the implemented first production artifact version.
Required fields/types are explicit below. Readers
reject unsupported versions and missing/contradictory required fields. JSON key
order and Parquet column order are not contractual. CSV/Parquet schemas inherit
the settings.json schema_version, without extra version columns. CSVs use the
named headers and no implicit index. Do not add undeclared required files to completion checks.

```text
model_runs/
|-- tuning/<run-id>/
|   |-- settings.json
|   |-- candidate-scores.csv
|   |-- selection.json
|   `-- candidates/<candidate-id>/
|       |-- predictions.parquet
|       |-- daily-metrics.csv
|       |-- overall-metrics.json
|       |-- daily-diagnostics.csv
|       `-- availability-summary.csv
|-- evaluation_2024/<run-id>/
|   |-- settings.json
|   |-- predictions.parquet
|   |-- daily-metrics.csv
|   |-- overall-metrics.json
|   |-- daily-diagnostics.csv
|   `-- availability-summary.csv
`-- final_2025/<run-id>/  # Reserved; contents are outside this contract.
```

- Run IDs are UUID hex strings of 32 lowercase hexadecimal characters. Establish
  a unique directory without reusing an existing one. Candidate IDs are zero-based
  decimal strings in declaration order: `"0"`, `"1"`, etc.; candidate_order is the
  corresponding integer. Human-readable labels remain metadata only.
- JSON requires integer schema_version=1, UTF-8 and no NaN/Infinity tokens.
  Optional/unavailable values are explicit null, not omitted. Dataclasses/tuples
  become objects/arrays, not Python repr strings.
- Lifecycle times are UTC ISO 8601 strings with +00:00. Origins, fitting starts
  and targets use ISO strings with +10:00 in JSON/CSV and aware fixed UTC+10
  columns in Parquet. Prices/errors use AUD/MWh.
- Parquet uses float64 predictions/actuals/errors, nullable where permitted,
  string region, integer step and boolean flags. Use Snappy and no DataFrame
  index. UTF-8 CSV uses integer decimal counts, finite numbers, lowercase
  true/false booleans and empty fields for nulls. Never write literal NaN/Infinity
  or zero as an unavailable score. Preserve precision for score comparison;
  display rounding is separate.
- Recorded file paths use forward slashes and are project-root-relative for files
  within it; absolute paths are permitted for configured external files. Internal
  artifacts follow the fixed layout, not arbitrary redirected locations.

### Execution metadata: settings.json

Each settings document requires the common fields plus applicable stage fields.
Tables define names/types. No free-form full YAML copy or separate source-selection
file is required.

| Common field | Type / required meaning |
|---|---|
| `schema_version` | Integer 1. |
| `run_id` | Run ID matching its directory. |
| `stage` | `tuning` or `evaluation_2024`, matching its stage directory. |
| `created_at` | UTC creation timestamp; not a completion claim. |
| `label` | Nonblank string or null; evaluation inherits the tuning label. |
| `region` | The single region used. |
| `validation_directory` | Effective normalized-source root using the path convention above. |
| `fitting_start` | UTC+10 fitting-population boundary. |
| `origin_rule` | `rotating_three_day_monthly_blocks`, `explicit` or `daily_2024`, as applicable. |
| `origins` | Expanded ordered nonempty array of UTC+10 midnight strings. |
| `task` | Object with the fixed fields/values below. |
| `feature_config` | Every section-2 FeatureConfig field with resolved values; tuples become arrays and disabled profiles use null. |
| `predictor_columns` | Derived ordered array of selected names; agrees with feature_config. |
| `source_versions` | Source-record array below, sorted by partition_id, with unique partitions. |

The task object contains exactly:

```json
{
  "market_timezone": "UTC+10",
  "interval_minutes": 5,
  "horizon_steps": 288,
  "forecast_strategy": "recursive",
  "refitting_policy": "expanding_daily_fresh"
}
```

Each source record contains partition_id (YYYY-MM-region), version (published
validation version ID) and dataset_path (the exact selected Parquet path). They
must agree with publication provenance and the run's region. Tuning records
2022-2023; evaluation records the inherited history plus selected 2024 sources.
No fingerprints are required.

Tuning settings additionally require:

| Field | Type / required meaning |
|---|---|
| `candidates` | Ordered array of objects with candidate_id (string), candidate_order (integer) and parameters (complete resolved constructor settings object). |
| `selection_rule` | The fixed object below. |

```json
{
  "metric": "mae",
  "aggregation": "pooled_observed_intervals",
  "tie_break": "candidate_order"
}
```

Evaluation settings instead require:

| Field | Type / required meaning |
|---|---|
| `tuning_reference` | Object with run_id and candidate_id of the explicitly selected tuning result. |
| `parameters` | Complete resolved selected constructor settings, matching tuning selection/candidate metadata. |
| `baseline` | String `previous_day`. |
| `comparison_policy` | String `complete_days`. |

### Prediction schemas: predictions.parquet

There is one table per tuning candidate and one combined model/baseline table per
evaluation. Order rows by forecast_origin then step, with unique
`(forecast_origin, region, settlement_date)` identities and 288 rows per origin.
Do not omit prediction rows merely because they cannot be scored.

| Column | Type / required meaning |
|---|---|
| `region` | Non-null string matching settings. |
| `forecast_origin` | Non-null UTC+10 timestamp from expanded origins. |
| `step` | Non-null integer, 1 through 288. |
| `interval_start` | Non-null UTC+10 start, origin plus (step - 1) five-minute intervals. |
| `settlement_date` | Non-null UTC+10 ending, interval_start plus five minutes. |
| `predicted_rrp` | Finite non-null float64 HGB prediction. |
| `actual_rrp` | Finite float64 or null, after joining target actuals. |
| `actual_row_present` | Non-null boolean distinguishing absent outcome rows from present source-null prices. False requires actual_rrp null. |
| `is_scored` | Non-null boolean with the stage-specific meaning below. |
| `error` | Float64 predicted_rrp minus actual_rrp, or null when actual is unavailable. |

Evaluation adds baseline_rrp (float64 previous-day actual or null) and
baseline_error (float64 baseline_rrp minus actual_rrp, or null if either operand
is unavailable). The baseline source ending is settlement_date minus one day;
missing inputs can be located from these rows and recorded source data.

- In tuning, is_scored means actual_rrp is available. There is no baseline column.
- In evaluation, is_scored is true for every row of an eligible day, otherwise
  false for every row. It matches the day's comparison_eligible flag. Finite row
  errors can remain on excluded days for diagnosis, but do not enter comparison
  aggregates.

### Coverage and score field sets

Expand these named field sets wherever referenced below. They do not introduce
sidecar files or nested objects in CSV.

| Coverage field | Type / definition |
|---|---|
| `n_predictions` | Nonnegative integer: requested rows in the aggregation. |
| `n_scored` | Nonnegative integer: rows entering its aggregate; at most n_predictions. |
| `n_unavailable_actual_rows` | Nonnegative integer: absent actual target rows, including on excluded days. |
| `n_null_actual_rrp` | Nonnegative integer: present target rows with null RRP, including on excluded days. |
| `scored_fraction` | n_scored / n_predictions; defined days/runs here have nonzero n_predictions. |

The score field set is mae and rmse: finite nonnegative numbers when targets are
scored, otherwise null. Convert DataFrame NaN to JSON null explicitly. Scores use
unrounded pooled arithmetic. Missing-actual counts agree with prediction rows and
describe all requested targets, even when complete-day rules exclude additional
rows whose actual prices are valid.

### Tuning score and outcome artifacts

| Artifact | Exact required fields / structure |
|---|---|
| Candidate `daily-metrics.csv` | forecast_origin, coverage field set, score field set. One row per origin, including days with zero observed actuals. |
| Candidate `overall-metrics.json` | schema_version, run_id, candidate_id, completed_at (UTC), metrics (object containing coverage and score field sets). |
| Root `candidate-scores.csv` | candidate_id, candidate_order, parameters_json, coverage field set, score field set, replay_seconds. One row per completed candidate, in declaration order. |
| Root `selection.json` | schema_version, run_id, completed_at (UTC), candidate_id, parameters, selection_rule, scores (object containing coverage and score field sets). |

parameters_json is a valid JSON object encoded in a CSV string field, containing
full resolved parameters matching the settings candidate. replay_seconds is finite
nonnegative wall time around the replay, including its preparation/fitting/
forecasting/scoring but excluding shared loading and artifact writing. It is not
the sum of overlapping phase timings.

Selected ID/parameters/rule/scores agree with settings and the selected candidate
score row. candidate_order determines exact ties. Selected pooled MAE is finite.
All declared candidates must finish, have identical scored identities and have
required outputs written before selection. An undefined pooled score prevents
selection; no run can claim a selected candidate without actual scored targets.

### Combined evaluation metrics and coverage report

Evaluation daily-metrics.csv contains exactly:

- forecast_origin and the coverage field set.
- n_missing_baseline_inputs: integer count of unavailable previous-day prices
  among the 288 targets, including absent/source-null inputs.
- comparison_eligible: boolean, true only when all actuals/baseline inputs exist.
- exclusion_reason: null when eligible, otherwise missing_actual_rrp,
  missing_baseline_inputs, or missing_actual_rrp_and_baseline_inputs.
- model_mae, model_rmse, baseline_mae, baseline_rmse: finite nonnegative numbers
  for eligible days; null for both methods on excluded days.

There is one row per requested origin. n_predictions is 288; n_scored is 288 when
eligible, zero otherwise. Missing-baseline counts include excluded days; no
missing value becomes zero or a known non-event. The two actual-missing counts
retain the distinction between absent and present-null outcomes.

Evaluation overall-metrics.json contains exactly:

| Field | Type / definition |
|---|---|
| `schema_version`, `run_id` | Version 1 and the evaluation directory's ID. |
| `completed_at` | UTC final-summary timestamp. |
| `tuning_reference` | Same run_id/candidate_id object as evaluation settings. |
| `comparison_status` | `scored` if any day is eligible; otherwise `no_eligible_days`. |
| `n_origins_requested` | Number of expanded origins. |
| `n_origins_eligible` | Number of eligible comparison days. |
| `n_origins_excluded` | Requested minus eligible. |
| `coverage` | Object containing coverage fields plus aggregate n_missing_baseline_inputs. |
| `model`, `baseline` | Each an object containing the score field set. |

n_predictions is 288 times requested origins; n_scored is 288 times eligible
origins. Missing counts sum over daily rows. Both pooled method scores use the
same eligible rows. With no eligible days, n_scored/scored_fraction are zero and
all four method scores are null. These are valid zero coverage counts, not zero
errors. Do not manufacture an execution failure for this normal result.

### Compact diagnostic artifacts

Both candidate and evaluation directories contain these CSVs. There are no
serialized estimators or full per-row production diagnostic files.

**daily-diagnostics.csv:** one row per forecast_origin. Required count columns:
history_rows, fitting_population_rows, fitting_rows, missing_targets_excluded.
These describe actual history/label eligibility, not comparison eligibility.
Required timing columns:

- history_selection_seconds
- feature_generation_seconds
- availability_reporting_seconds
- daily_fit_factory_seconds
- estimator_fit_seconds
- daily_fit_total_seconds
- forecast_seconds
- daily_total_seconds

Counts are nonnegative integers; durations are finite nonnegative seconds.
Estimator time is within factory time; features/reporting/factory are within
daily-fit time; origin total includes history and forecasting. Do not add nested
durations as independent phases or prescribe machine-specific timing thresholds.

**availability-summary.csv:** one row per `(forecast_origin, feature)` containing
forecast_origin, feature, n_rows, n_available, n_missing, available_fraction,
lookback_unavailable_count, source_null_dependency_count,
profile_history_insufficient_count, unclassified_null_count. Counts describe all
supplied history for the selected feature, not only fitting rows. Available plus
missing equals n_rows; available_fraction is n_available / n_rows. Cause counts
can overlap and are not disjoint missing totals. Features match the selected
predictor set at every origin.

### Write ordering, failure behavior and run discovery

- Validate settings and selected tuning metadata before fitting. Establish the
  unique stage/run directory without reuse. Once inputs/settings are resolved,
  publish settings.json before fitting: intent/provenance is not completion.
  Source-resolution failure may leave a directory without settings; do not
  fabricate partial provenance.
- Publish whole files atomically using the shared writer contracts. Parquet is
  create-only; JSON replacement and CSV publication must not expose partial
  destinations. No cross-file transaction is promised.
- Tuning writes each candidate's predictions, daily metrics and diagnostics,
  then its overall summary. After all candidates finish, write candidate-scores.csv
  and selection.json last. Never publish selection early.
- Evaluation writes settings, combined predictions, daily metrics and diagnostics,
  then overall-metrics.json last. This is the final comparison summary, including
  normal no_eligible_days results; no extra completion file is required.
- Errors propagate and stop work. Preserve completed/partial artifacts; implement
  no automatic retry, rollback, resume or directory reuse. Failed final-summary
  publication does not erase preceding files.
- Logging finalization retains its independent existing semantics. A valid
  selection/comparison artifact is not proof that the outer wrapper finalized a
  success log. Do not infer source results from log severity.
- Listing reads only small settings/selection/score/final-summary files. Show
  full tuning run ID, created time, optional label, selected candidate, selected
  MAE/RMSE, scored/expected counts, linked 2024 evaluation IDs and selection status.
  Never truncate copyable IDs. Spacing/column widths are not contractual;
  display rounding does not affect selection.
- A valid consistent settings/selection pair plus readable candidate-scores.csv
  with a matching selected row is **selection available**. Settings without
  selection, or an unstarted directory without metadata, is **incomplete**.
  Malformed/unsupported/contradictory required metadata, including selection
  without valid settings/score records, is **unreadable/invalid**.
- Link evaluations through settings.tuning_reference. Final summaries distinguish
  scored, no_eligible_days and unfinished output. Report bad individual metadata
  without crashing the whole listing. Absent stage directories mean no runs, not
  a request to create directories. Listing checks metadata, not every source file;
  missing historical datasets can still cause evaluation to fail later.

### Orchestrator results and implementation conventions

- Tuning returns run_id, run_directory, candidate_scores, selected_candidate_id,
  selected_parameters, feature_config, source_versions. Use Path for directory,
  DataFrame for candidate scores, the existing FeatureConfig for feature_config,
  and source records as in settings.json. Reach detailed files through the fixed
  layout; do not return every candidate's prediction table or one universal model.
- Evaluation returns run_id, run_directory, tuning_run_id, comparison_status,
  predictions_path, daily_metrics, overall_metrics, source_versions. Paths identify
  the run and combined Parquet; daily_metrics is a DataFrame and overall_metrics
  the final-summary dictionary. No-eligible-days uses the same shape with null
  comparison scores.
- Engine results remain as declared; orchestrators map them into these
  contracts without altering their meaning.
- Use docstrings, meaningful numbered stage comments and fuller explanatory
  comments, **including artifact-writing helpers**. Explain what is written,
  why it is needed and why it is published at that stage. Use module logging,
  preserve caller data/settings and perform no execution on import.

## 4. What are we deliberately not building?

- Do not add model families, demand prediction, alternative forecast strategies,
  intraday refitting, repair/imputation or a claim of measured real-time
  availability. Publication/computation delays remain outside the simulation.
- Do not add static exports, standalone dataset-selection files, fingerprints,
  release registries, reproduction/resume machinery, external tracking, full
  per-row production diagnostics or saved daily estimators.
- No interactive picker or listing CSV export is required. The terminal reader
  is sufficient for selecting an exact tuning ID.
- Defer battery/scheduling implementation, development trading simulations and
  final-2025 financial artifact schemas/execution. Reserve its directory without
  inventing contents or permitting development from its outcomes.

## 5. How will we know it is correct?

Correctness means origin-safe forecasts, consistent feature definitions, exact
source/settings traceability and scores calculated on the intended populations.
Candidates must share observations/origins, later actuals must not alter earlier
predictions, and exclusions must remain visible. Distinguish complete publication
from incomplete work, without treating unavailable scores as zero or successful
execution as predictive/financial usefulness.

### Engine-first scope and status

The matrices below are **implemented** in `tests/test_model_development/`. They
cover the eight declarations in section 3 plus supporting FeatureConfig/state
behavior. Tests import the extracted interfaces from `src/model_development.py`.
They do not execute notebook cells, extract notebook AST into permanent tests,
or treat saved notebook results as expected outputs. Execution evidence is
recorded below, separately from the matrix's behavioral requirements.

- Unit tests exercise explicit in-memory inputs; replace estimator or
  orchestration boundaries only where needed to observe fitting/rollout behavior.
- Integration tests keep real feature generation, shared model-input preparation,
  HGB fits, recursive forecasts and scoring. A non-substituting spy may capture
  independent X/y/model snapshots while still performing the real operation.
- Fixtures and expected values come from this contract and hand arithmetic.
  Production generators, profile helpers and scorers must not manufacture the
  expected tables for their own tests.
- Use pytest and Arrange, Act, Assert (AAA). Give test functions behavioral
  docstrings and non-trivial tests explicit AAA comments. P1 identifies principal
  behavior/failure regressions; P2 identifies additional calendar permutations.
- Each row is a stable family ID scoped to this engine matrix. Parameterize only
  where each variation has a stated result; do not multiply independent cases
  into an unnecessary cross-product. Priority is not execution status.
- Assert public results, identities, types and preservation. Avoid private buffer
  containers, exact exception classes where unspecified, total internal call
  counts, exact timings, generated IDs, log text or model-quality thresholds.

### Test organization and commands

```text
tests/
`-- test_model_development/
    |-- __init__.py
    |-- conftest.py
    |-- unit/
    |   |-- __init__.py
    |   |-- test_config.py
    |   |-- test_features.py
    |   |-- test_model_input.py
    |   |-- test_availability.py
    |   |-- test_fitting.py
    |   |-- test_forecasting.py
    |   |-- test_metrics.py
    |   |-- test_replay.py
    |   |-- test_application_settings.py
    |   |-- test_tuning.py
    |   |-- test_evaluation.py
    |   `-- test_entrypoints.py
    |-- component/
    |   |-- __init__.py
    |   |-- test_datasets.py
    |   |-- test_run_artifacts.py
    |   `-- test_run_listing.py
    `-- integration/
        |-- __init__.py
        |-- test_modeling_engine.py
        `-- test_model_workflows.py
```

This tree is implemented. Package markers prevent duplicate basenames across suites
from colliding during collection. Matrix filenames are relative to this suite's
unit/, component/ or integration/ directory. Run these commands from the repository root:

```powershell
python -m pytest tests/test_model_development
python -m pytest tests
```

Engine integration composes fitting/forecasting in memory. Filesystem components
and workflow integration below additionally cover loading, configuration and
saved artifacts using temporary projects.

### Fixtures and independent reference data

Factories in conftest.py supply fresh data per test. Invalid cases vary an
otherwise valid input so a failure is attributable to the intended rule.

| Fixture / boundary | Responsibility | Independence and constraints |
|---|---|---|
| `history_factory` | Build one-region, typed numeric observations with aware UTC+10 settlement endings, starts five minutes earlier and optional source/provenance columns. Allow explicit dates, measurements, nulls, repeated index labels and deliberately invalid structural variants. | Generate dates with ordinary date arithmetic; never call production history/grid/feature helpers. Preserve a baseline after fixture arrangement. |
| `feature_rows_factory` | Arrange small source/feature tables with named values for preparation, availability and fitting checks. Permit invalid masks or mismatched identities explicitly. | Write expected feature values and eligibility flags directly; do not derive their expected values from generate_feature_table or report_feature_availability. |
| Controlled estimator boundaries | Capture independent copies of X/y and estimator identity for fitting-unit cases; use a transparent predictor such as lag-one plus one for recursive cases. | Replace only the external estimator boundary. Do not freeze private helper structure or assert a total constructor/helper-call count. |
| `prediction_factory` | Arrange explicit origins, target timestamps, finite predictions and actual outcomes, including absent actual rows and present-null prices. | Expected scores use hand arithmetic, not production evaluation or its conversion helpers. |
| `small_engine_history` | Base integration source: five complete operating days starting 29 December 2022, ending at settlement date 3 January 2023 00:00; 1,440 rows. First origins are 1 and 2 January 2023 00:00, with 864 and 1,152 context rows respectively. | Use finite, nonconstant deterministic price/demand values and independent datetime arithmetic. Extend through 5 January only for the nonconsecutive-origin case. No real datasets or working config are read. |
| `small_engine_settings` | Explicit FeatureConfig with price lags (1, 12, 288), four-interval price/condition windows, one-day demand lag and month/hour profiles. Use fitting_start 1 January 2022 00:00 UTC+10, 2-3 boosting iterations, seed 42 and the agreed fresh-fit controls. | Short history must contain usable fitting values for every selected column. Defaults are tested separately; do not require 2,016 history rows or a year merely for integration setup. |
| `monkeypatch` / capture resources | Restore controlled replacements; capture optional progress output only when needed. Real-fit spies delegate to the original estimator operation. | Do not use permissions tricks, network calls, production directories or a working notebook kernel. In-memory engine tests need no project filesystem. |

Explicit arithmetic references:

- Prices [10, 20, 30, 40] before a target give four-slot mean/median 25,
  population standard deviation sqrt(125), range 30 and linearly interpolated
  IQR 15. Before four prior valid slots exist, the full-window feature is null.
- With high=50 and low=-50, prior prices [-60, -50, 0, 50, 60] give zero fraction
  1/5, negative fraction 2/5, above-high 1/5 and below-low 1/5. Equality to a
  threshold is not an event; an input null makes the complete-window fractions null.
- In one matching calendar group with prices [10, 20, null, 30] and minimum two,
  prior valid counts are [0, 1, 2, 2] and means/medians [null, null, 15, 15].
- Metric references include the accepted [40, missing, 60] example. An unequal-day
  example with one error 10 on day A and two errors 0 on day B has daily MAE/RMSE
  10 and 0, pooled MAE 10/3 and pooled RMSE sqrt(100/3).

### Unit matrix

| ID/title | Level/target | Category | Preconditions/fixtures | Steps | Test data | Expected result | Priority |
|---|---|---|---|---|---|---|---|
| U01 Select immutable feature settings | Unit: `unit/test_config.py`; FeatureConfig | Happy path / boundaries | Fresh explicit configs; retain original values. | Inspect defaults, vary selection order, disable families and attempt a setting mutation. | Default config; calendar selection (month, hour), price lags (12, 1); empty family tuples; profile keys None with nonempty profile statistics. | Defaults agree with section 2; concrete predictor order follows family/selection order without duplicates; disabled groups are absent from X selection, while internal calendar calculations may remain. generation_kwargs supplies accepted generator settings. Mutation is rejected and values remain unchanged. | P1 |
| U02 Reject invalid feature settings | Unit: `unit/test_config.py`; FeatureConfig and generation settings | Negative / boundaries | Otherwise valid minimal config or valid history. | Change one setting at a time; construct config or call the declared generator with that invalid argument. | Unsupported/repeated selections; all groups disabled; zero/negative/fractional/boolean lag or window counts; wrong tuple types; duplicate lags; nonfinite thresholds; empty/unsupported/repeated profile keys; zero profile minimum. | Reject the invalid setting without changing caller data/settings. Empty selection tuples and profile None retain their explicitly valid meanings. Do not invent narrower exception classes than the contract. | P1 |
| U03 Validate the observation population | Unit: `unit/test_features.py`; generate_feature_table | Negative / structural boundaries | history_factory provides a valid short grid; vary one property per case. | Generate features for each valid/invalid frame. | Valid numeric nulls; empty frame; missing/duplicate columns; null/multiple regions; duplicate or unordered times; one missing grid row; off-grid ending; wrong interval_start; naive/UTC/wrong-offset timestamps; numeric strings, complex values or infinities. | Valid typed nulls remain accepted. Reject malformed structure, non-real/untyped measurements or invalid market-time/grid semantics; do not sort, reindex, coerce or repair inside feature generation. Additional source columns are permitted. | P1 |
| U04 Respect calendar and interaction boundaries | Unit: `unit/test_features.py`; generate_feature_table | Calendar boundaries | Independent short valid frames around each boundary, with explicit interval starts. | Inspect calendar and interaction values for each target. | Ending 1 January 2023 00:00 versus 00:05; 29 February 2024; July hours 11, 13, 14 versus June noon; August hour 20 versus September hour 17. | The midnight ending describes 31 December 23:55: hour 23, weekday 5, month 12, slot 287; the next describes Sunday 1 January: hour/slot 0, weekday 6, month 1. Leap day is valid. Noon flag is true for July 11/13, false for July 14/June noon; evening flag is true for August 20 and false for September 17. No daylight-saving shift is introduced. | P2 |
| U05 Align historical price and demand lags | Unit: `unit/test_features.py`; generate_feature_table | Happy path / warm-up / nulls | Short explicit price history plus a separately extended complete grid for day lags. | Generate with price lags (1, 2), demand day lags (1, 2), then disabled lag tuples and source nulls. | Distinct adjacent prices; 288/576-step demand history; target ending 3 January 00:05; null at one lag source position. | Price lag k references exactly k prior five-minute slots, with 1/2 prefix nulls for lags 1/2. Day lags reference 2/1 January 00:05, with 288/576 prefix nulls. Source nulls propagate at their shifted positions; no valid-value compression or contemporaneous demand. Empty lag tuples omit those columns. | P1 |
| U06 Calculate full-window statistics and conditions | Unit: `unit/test_features.py`; generate_feature_table | Arithmetic / boundaries / missingness | Independent arithmetic references above; include a target value distinguishable from history. | Generate rolling statistics/fractions with sufficient, short and null-containing history. | Prior prices [10, 20, 30, 40], window 4; conditions [-60, -50, 0, 50, 60], high 50/low -50; window 1; one null inside a required window. | Mean/median 25, std sqrt(125), range 30, IQR 15. Fractions are 1/5, 2/5, 1/5, 1/5; threshold equality is excluded. Target is not included. Warm-up or any required source null makes the feature null; window-one std/range/IQR are zero once one prior value exists. | P1 |
| U07 Build causal comparable-calendar profiles | Unit: `unit/test_features.py`; generate_feature_table | Arithmetic / grouping / nulls | Complete short grids with explicit group keys and prices; no sparse year-long fixture. | Generate profiles with minimum two, multiple groups, key changes and profiles disabled. | Matching prices [10, 20, null, 30]; hour-only groups spanning 31 December and 1 January; month/hour groups on the same boundary; profile keys None. | Prior counts [0, 1, 2, 2], mean/median [null, null, 15, 15]. The current target is excluded. Hour-only grouping includes earlier matching hours across the year boundary; adding month separates December/January. Group cold starts remain count zero/null statistics. Disabled profiles generate no profile columns. | P1 |
| U08 Preserve source rows and causal history | Unit: `unit/test_features.py`; generate_feature_table | Preservation / leakage regression | Snapshot source with unique time keys but repeated DataFrame index labels, extra provenance and a pre-existing generated column. | Generate; perturb a target RRP and all later measurements in a second independent input. | Repeated index labels; unrelated filename/version values; changed current/future RRP and demand; existing rrp_lag_1 values. | Caller source remains unchanged; output preserves source index/order/measurements/provenance and retains incomplete rows. Generated columns may be replaced. Historical features at the changed target do not depend on that target or later measurements; positional alignment remains correct despite repeated index labels. | P1 |
| U09 Prepare the shared predictor representation | Unit: `unit/test_model_input.py`; prepare_model_input | Happy path / invalid inputs | feature_rows_factory with extra source columns and explicit selection order. | Prepare fitting-like and future-like rows, then vary invalid columns/values. | Hour/weekday/month values covering their domains, training rows with only a subset of categories, boolean flags, numeric NaNs, explicit five-minute slot 287; missing/duplicate selected columns, out-of-domain calendars, text/infinite numerics. | Only selected columns appear in derived order; hour/weekday/month use fixed 24/7/12-category domains in both contexts. Flags become numeric 0/1, other numerics float64, NaNs remain; explicit slot stays numeric. Target RRP/contemporaneous demand are not implicitly selected. Reject invalid inputs; preserve source/index. | P1 |
| U10 Explain missing features and fitting eligibility | Unit: `unit/test_availability.py`; report_feature_availability | Arithmetic / overlapping causes / boundaries | Independently arranged corresponding source/features; explicit fitting start/origin. | Assess warm-up, source nulls, profile cold starts, no-null tables and mismatched rows. | A three-slot rolling feature with only two preceding rows including a null; prior profile count below minimum; observed target with missing predictors; missing target; context before fitting_start; an unexplained feature null. | Missing-cell causes and summary counts agree, including overlapping lookback/source-null flags. Count zero is a valid profile count. Eligibility uses population AND observed target only; predictor completeness is diagnostic. Context rows stay present. Unknown nulls are unclassified; empty details retain the defined fields. Identity/index/measurement mismatch or history after origin is rejected. | P1 |
| U11 Guard fitting inputs and compatibility limits | Unit: `unit/test_fitting.py`; fit_forecaster | Negative / compatibility | Small explicit table and eligibility; controlled estimator boundary; snapshot inputs. | Vary invalid masks, labels, settings and selected-column availability independently. | Missing/misaligned eligibility; incorrect target_observed/use_for_fit; future rows; no eligible labels; infinite labels; missing seed or enabled early stopping/warm start; selected column entirely NaN. | Reject invalid fitting inputs without altering caller state or silently complete-case filtering. An entirely missing selected column produces the documented actionable compatibility rejection; ordinary partial NaNs remain valid. This checks the current guard, not scikit-learn's private binning algorithm or all estimators' behavior. | P1 |
| U12 Fit fresh estimators on eligible labels | Unit: `unit/test_fitting.py`; fit_forecaster and FittedForecaster | Happy path / preservation | Controlled estimator captures independent X/y/settings for two valid calls; rows include warm-up predictors, missing target and earlier context. | Fit twice with fixed configuration/settings; inspect received fitting population and returned association. | Observed eligible targets with partial predictor NaNs; one missing target; a row before fitting_start; fixed seed and native categorical settings. | Each fit uses a fresh estimator and only eligible observed finite labels, in the correct row order; predictor NaNs and fixed categories survive. Returned forecaster records the configuration/origin and nonnegative fitting duration. Actual history, source features, eligibility and parameter mappings remain unchanged. | P1 |
| U13 Coordinate one daily fit | Unit: `unit/test_fitting.py`; run_daily_fit | Orchestration / diagnostics / failures | Replace preparation/report/fitting boundaries as needed; use explicit expected reports and independent event snapshots. | Run normal compact/detailed cases and inject a failure at one stage per case. | Valid gated history; retain_details false/true; preparation, reporting or fit exception. | Feature/report information reaches fitting without substituted future data. Return forecaster plus correct history/population/fitting/excluded-label counts and finite nonnegative phase timings. Compact mode omits full details; notebook detailed mode includes them. Failures propagate before later stages; no file operation, imputation or mutation is introduced. Do not freeze total helper-call counts or print wording. | P1 |
| U14 Initialize isolated, origin-gated rollout context | Unit: `unit/test_forecasting.py`; forecast state and prediction-feature responsibilities | State / availability / preservation | Complete history ending at origin; explicit observed demand and matching profile prices; two independently initialized states. | Construct the first row, append one synthetic predicted price in one state, and inspect subsequent rows. | Historical profile prices [10, 20, 30]; one-day demand lag; unseen target group; origin row retained even if excluded from fitting. | Initial lag one uses the actual ending at origin. Later price features may use the appended prediction; the other state and caller history stay unchanged. Demand references each target minus one day through origin, not a repeated midnight value. Profiles remain frozen actual-history count/mean/median; unseen group count is zero and statistics null. No dependence on private buffer containers. | P1 |
| U15 Generate one transparent recursive operating day | Unit: `unit/test_forecasting.py`; forecast_operating_day | Happy path / target alignment | Controlled predictor returns lag-one plus one; final actual RRP is 50; valid history/settings. | Forecast one complete operating day and inspect first, second and final rows. | Origin 1 January 2023 00:00 UTC+10; complete observed demand/profile context. | Return 288 rows/steps with one unchanged origin, starts 1 January 00:00 through 23:55 and endings 00:05 through 2 January 00:00. Predictions are 51, 52 through 338, proving recursive use rather than actual-fed advancement. Input schema matches fitting; no future actual table, refit or caller mutation is used. | P1 |
| U16 Reject invalid rollout progress and predictions | Unit: `unit/test_forecasting.py`; state/forecast guards | Negative / boundaries | Valid history/state or a predictor configured to fail on a selected step; preserve a reference state. | Attempt invalid initialization/progress, then construct the still-valid next row; exercise prediction failures separately. | Stale or gapped history; target skipped/repeated; append after 288 steps; NaN/infinite/non-scalar predictions; injected estimator error. | Reject invalid initialization or transition before mutating observable next-step features. Stop on invalid prediction/estimator error without continuing later steps or returning a fabricated complete forecast. Preserve caller actuals/model settings; do not require a particular state attribute layout or narrower unspecified exception type. | P1 |
| U17 Score frozen forecasts on the correct targets | Unit: `unit/test_metrics.py`; evaluate_frozen_predictions | Arithmetic / joining / missingness / failures | prediction_factory with explicit finite forecasts and independent actual outcomes; snapshot inputs. | Join/score each arrangement, including unequal day counts and all-unavailable actuals. | Actuals [40, null, 60] with predictions [50, 55, 65]; a missing actual row; day A error 10 and day B two zero errors; all actuals null; duplicate actual/forecast keys or invalid actual numeric data. | First example has errors +10/null/+5, n_scored 2 and MAE 7.5. Absent and present-null counts remain distinct. Unequal-day pooled MAE is 10/3 and RMSE sqrt(100/3), not equal-day averaging. No actuals gives zero coverage and unavailable metrics normally. Reject ambiguous identities/invalid actual values; preserve inputs. Only finite supplied model predictions are within this interface's contract. | P1 |
| U18 Coordinate an origin-safe replay | Unit: `unit/test_replay.py`; run_walk_forward | Orchestration / validation / failures | Controlled daily-fit/forecast boundaries; explicit actual observations; independent origin/history snapshots. | Exercise consecutive/nonconsecutive origins, invalid schedules and one injected failure per case. | Empty, repeated, reversed, naive or wrong-offset/non-midnight origins; fitting_start not before first origin; valid 1/4 January origins; null targets and prior context; failure at first requested origin. | Reject invalid schedules. Valid fits receive all actual rows through their own cutoff, including intervening days/context and retained null rows, with unchanged feature/parameter settings. Earlier frozen forecasts are not replaced by later outcomes; expose documented result keys and compact/detailed diagnostics. On failure propagate and do not process later origins. No extra post-final-day fit, filesystem operations or fixed total helper-call assertions. | P1 |

### Engine integration matrix

All four families target `integration/test_modeling_engine.py`. Use the real
engine collaborators and real HGB fits with small_engine_settings, not a mock
model or a full-year source. Where fitting-input capture is required, a spy must
forward to the real estimator fit; it is observational, not a substituted fit.
Assert structural/numerical contracts, never a minimum accuracy or runtime.

| ID/title | Level/target | Category | Preconditions/fixtures | Steps | Test data | Expected result | Priority |
|---|---|---|---|---|---|---|---|
| I01 Compose two real consecutive daily fits | Integration: `integration/test_modeling_engine.py`; run_walk_forward and all engine collaborators | Happy path / temporal boundaries | small_engine_history/settings; snapshot actuals/config/parameters; observe real fitted-estimator identities without replacing fitting. | Run origins 1 and 2 January 2023 midnight; inspect returned forecasts, diagnostics, categories and coverage. | 1,440 source rows ending 3 January midnight; three initial context days; short lags/windows and 2-3 boosting iterations. | Two fresh fitted estimators and 576 finite predictions. First forecast endings are 1 January 00:05 through 2 January 00:00; second are 2 January 00:05 through 3 January 00:00. History counts are 864 then 1,152; complete-source targets score 288 per day. Shared selected/category representation survives composition. Recorded timings are nonnegative and counts agree; no exact fitted price, score threshold, clock value or index metadata is prescribed. Inputs remain unchanged. | P1 |
| I02 Include intervening actuals at nonconsecutive origins | Integration: `integration/test_modeling_engine.py`; actual-history refitting | Nonconsecutive boundary / preservation | Extend the independent grid through settlement date 5 January 2023 00:00; real-fit spy captures independent X/y/estimator snapshots. | Run origins 1 and 4 January; inspect fitted labels/history counts and frozen output identities. | First history has 864 rows; second has 1,728. Actual prices on 1-3 January are distinct from their potential forecast values. | Produce 576 predictions only for the two requested operating days, with no 2/3 January forecast origins. The second fit includes actuals from all intervening days through 4 January midnight, not any previous prediction buffer. Settings remain fixed and fitted estimators fresh; first-origin predictions remain frozen. Source values and caller settings are preserved. | P1 |
| I03 Preserve null semantics across real fitting and scoring | Integration: `integration/test_modeling_engine.py`; native-NaN fitting, recursive inputs and actual joining | Missingness / scoring boundaries | Independent variants of the small history; retain adequate non-null fitting values for each selected column. Keep a complete fitting/forecast history in every variant. | Run two origins for the null-measurement case and one origin for absent/all-null future-outcome cases. | One historical RRP null plus one first-day target null; separately remove one future actual row without a later fit across that gap; separately make all 288 first-day target actuals null. | Normal native-NaN fitting/forecasting retains finite predictions and history positions. In the two-origin case, fitting rows are 863 then 1,150, with one then two missing labels excluded; first day scores 287 targets. The absent-row variant scores 287 with unavailable-row count 1; the all-null-outcome variant scores zero with null-actual count 288 and unavailable MAE/RMSE, returning normally. No imputation, complete-case fitting or whole-day baseline comparison is introduced. | P1 |
| I04 Keep earlier forecasts independent of later outcomes | Integration: `integration/test_modeling_engine.py`; causality and frozen results | Leakage regression / actual-only updates | Two independent source copies identical through first origin; fixed settings; real engine/estimator. Snapshot observations and the first result's forecast columns. | Run consecutive origins on the first source; change actual RRP/demand strictly after the first origin in the second source and run again. | Initial origin 1 January 2023 00:00; deliberately different later actual measurements on the same unchanged timestamp grid. | First-origin predicted_rrp and forecast identities agree between executions despite changed future actuals. Compare forecast columns, not later-joined actual/error columns. Second-origin fitting inputs/labels use each execution's actual prefix; no requirement that every later prediction numerically differ. Frozen first-run forecasts and all caller data/settings remain unchanged. Real fits use the same selected representation and fixed seed. | P1 |

### Loading, tuning/evaluation, saved artifacts and command-line tests

These tests cover the existing application code around the in-memory engine.
Earlier discussion called this the "production layer": that meant dataset
loading, configuration adaptation, orchestrators, saved artifacts and entrypoints.
It does not mean deployment, a new architectural layer, live retrieval or tests
against working datasets. Correctness here means selecting the recorded inputs,
comparing candidates fairly, preserving complete-day comparison rules, and
publishing evidence before outcome metadata.

Extend the existing test directory with `unit/test_application_settings.py`,
`unit/test_tuning.py`, `unit/test_evaluation.py`, `unit/test_entrypoints.py`,
`component/__init__.py`, `component/test_datasets.py`,
`component/test_run_artifacts.py`, `component/test_run_listing.py`, and
`integration/test_model_workflows.py`. The original engine matrices remain
separate; the same repository-root pytest commands run both sets.

Additional factories in `conftest.py` arrange independent normalized Parquets,
publication provenance/current references, fresh project YAML, version-one run
metadata, and explicit replay responses. Expected fields and values come from
sections 1-4 and ordinary date arithmetic, not production conversion/scoring
helpers. Filesystem cases use `tmp_path`; orchestration cases replace I/O/replay
boundaries and capture independent snapshots. Orchestrator tests may retain real
temporary writers; component cases additionally examine serialization, ordering
and injected publication failures. Integration uses real entrypoints,
configuration, logging, DuckDB, Parquet, HGB and writers, with two candidates,
one tuning origin and two evaluation origins. Native threads are temporarily
bounded and restored; no timing or predictive-quality threshold is imposed.

The following matrix is implemented permanent coverage; execution evidence is
recorded separately below. P1/P2 and AAA follow the engine matrix.

| ID/title | Level/target | Category | Preconditions/fixtures | Steps | Test data | Expected result | Priority |
|---|---|---|---|---|---|---|---|
| W01 Adapt feature settings | Unit: test_application_settings.py; feature_config_from_mapping | Configuration / preservation | Fresh YAML-shaped mappings | Adapt defaults, lists, disabled groups and invalid values | Empty mapping; list selections; profile null; unknown keys; invalid types/domains | Defaults and ordered predictors agree with FeatureConfig; known lists become tuples without input mutation; invalid settings rejected without coercion | P1 |
| W02 Resolve tuning origins | Unit: test_application_settings.py; resolve_tuning_origins | Calendar / boundaries | Explicit independent 2023 block starts | Resolve empty and explicit lists; reject invalid schedules | Twelve three-day blocks; nonconsecutive explicit dates; missing/duplicate/reversed/naive/wrong-year/nonmidnight values | Default 36 dates match stated rule; explicit order preserved; invalid choices rejected rather than repaired | P1 |
| W03 Read selected publications | Component: test_datasets.py; load_current_validated_datasets | Files / provenance / failure | Independent publication factory and old invalid Parquet | Load selected months; change references after capture; inject missing/corrupt files | Current V1; orphan/bad older files; unavailable month; contradictory provenance/schema/region/period | Only selected explicit files read after all references captured; sorted observations/source records agree; failures contextual and no fallback or writes | P1 |
| W04 Prepare observation clock/grid | Component: test_datasets.py; prepare_model_observations | Transformation / boundaries | Independent typed tables and provenance columns | Prepare unsorted aware instants and invalid structures | UTC/DST-aware timestamps; null values; naive/off-grid/duplicate/gapped/nonfinite cases | Instants converted to fixed UTC+10; interval starts derived; history/context/index preserved; invalid structures rejected without repair or input mutation | P1 |
| W05 Validate tuning before fits | Unit: test_tuning.py; run_tuning | Input / failures | Temporary root; rejecting replay boundary | Exercise invalid fixed/candidate/domain settings | Empty/overlapping/unknown candidates; unsupported metric; bad seed/flags/origins/start/label | Invalid settings stop before fitting; no selection is published; caller settings preserved | P1 |
| W06 Compare candidate replays | Unit: test_tuning.py; run_tuning | Selection / missingness / fairness | Independent replay factory and source boundary | Replay two candidates; compare full-precision scores and identities | Different MAEs; exact tie; display-rounded near tie; missing/all-null outcomes; mismatched scored keys | Shared loaded/prepared data and fixed origins; smallest pooled MAE wins, exact ties choose first; zero/undefined scores or differing keys cannot produce selection; no baseline/extra fit | P1 |
| W07 Publish tuning outcomes last | Component: test_run_artifacts.py; run_tuning | Ordering / artifact protection | Real temporary writers; controlled replay and failure injections | Observe files at each publication; fail replay or output boundaries | First/second candidate failures; settings/details/summary/scores/selection failures | Intent precedes replay; candidate details precede summary; scores and all required candidate outputs precede selection; errors propagate, earlier bytes remain, later work stops | P1 |
| W08 Require explicit valid tuning result | Unit: test_evaluation.py; run_evaluation | Metadata / input failures | Independent tuning metadata factory | Select valid and invalid IDs/settings/selection/scores | Missing/unsupported/contradictory metadata; invalid dates/IDs; nonwinning selection | Exact supplied run used; invalid required metadata rejected before fitting; no newest-run fallback or override of inherited settings | P1 |
| W09 Inherit history and capture 2024 | Component: test_datasets.py; run_evaluation | Versions / reproducibility | Valid selected tuning plus independent monthly publications | Change historical current references; select new 2024 versions; remove inherited file | Recorded 2022-2023 V1; newer historical V2; current 2024 V2 | Historical V1 reused directly and 2024 current versions captured once; complete selection/settings recorded; missing/mismatched inherited files fail without substitution | P1 |
| W10 Compare only complete days | Unit: test_evaluation.py; run_evaluation | Baseline / coverage / arithmetic | Explicit replay and independently arranged baseline actuals | Evaluate eligible, excluded and zero-eligible days | 288 targets; missing actual/baseline/both; absent versus null outcomes; unequal daily errors | Previous-day baseline is target-relative; one missing input excludes whole day for both; rows/errors retained; counts/reasons and pooled arithmetic correct; no eligible days returns null metrics normally | P1 |
| W11 Finalize evaluation evidence | Component: test_run_artifacts.py; run_evaluation | Ordering / failures | Real temporary files and controlled replay | Observe final summary; inject writes and source/replay failures | Settings, predictions, daily metrics, diagnostics and final-summary failures | Evidence precedes overall summary; errors propagate without rollback/retry; previous files preserved and no premature comparison completion | P1 |
| W12 Round-trip persisted records | Component: test_run_artifacts.py; both orchestrators | Serialization / results | Independent expected schema fields | Read JSON/CSV/Parquet and compare returned results | Null errors, fractional prices, UTC lifecycle and UTC+10 targets, relative/external paths | Schemas/types/identities and provenance agree; float64/no index; strict JSON null, CSV blanks/lowercase flags; unavailable scores never become zero | P1 |
| W13 Summarize run statuses | Component: test_run_listing.py; list_model_runs | Discovery / corruption / ordering | Independent complete/incomplete/invalid metadata | List mixed tuning and evaluation runs | Selection available; zero-target incomplete; orphan completion; invalid schema; scored/no-eligible/incomplete evaluation | Bad individual metadata remains visible without hiding valid runs; links use tuning ID; known creation times newest first and full IDs retained; empty stages return empty lists | P1 |
| W14 Keep listing read-only | Component: test_run_listing.py; list_model_runs | Boundaries / failures | Metadata-only fixtures and read guards | List without datasets; inject access/unexpected enumeration failures | Missing source files; absent root; protected prediction paths | No detailed dataset/prediction/config/log reads or directory creation; caller logging/files unchanged; enumeration/unexpected errors propagate | P1 |
| W15 Bind tuning configuration | Unit: test_entrypoints.py; tune_forecast.main | Root / arguments / exceptions | Isolated loader/wrapper/source with fresh YAML-shaped settings | Exercise roots, required/unknown settings, logging and results | Default/relative/absolute root; relative paths; empty origins; source result/error | Exactly selected config loaded once; shared logging checked before wrapper; pipeline validation inside wrapper; adapted arguments/effective settings forwarded once; result/exception preserved | P1 |
| W16 Bind evaluation configuration | Unit: test_entrypoints.py; evaluate_forecast.main | Root / arguments / exceptions | Isolated loader/wrapper/source | Exercise explicit tuning ID and evaluation-only settings | Inclusive bounds; missing/unknown fields; attempted feature override | Exact tuning ID forwarded; inherited settings not overridden; path/config/logging/result/exception behavior matches contract | P1 |
| W17 Check CLI/import/listing boundaries | Unit: test_entrypoints.py; three modules | CLI / presentation / import safety | Controlled CLI main boundaries; metadata-only temporary project | Import modules, invoke CLI parsing and list records | Optional root; required evaluation ID; unknown flags; long IDs and missing scores | Import performs no config/logging/modelling; only documented CLI accepted; listing requires run root only, prints copyable linked IDs/statuses without writes, returns source result unchanged | P1 |
| W18 Run real tuning and evaluation | Integration: test_model_workflows.py; real entrypoints | Composition / artifact preservation | Independent full monthly 2022-2024 publications and project YAML | Tune two small real candidates; change current versions; evaluate two origins; list | Minimal features; two boosting iterations; one 2023 and two 2024 origins | Real Parquet/results/provenance/scores agree; historical sources pinned, 2024 current sources selected; fresh daily fits and correct target windows; earlier artifacts unchanged; finalized success logs | P1 |
| W19 Preserve real workflow failures | Integration: test_model_workflows.py; real entrypoints | Failure / missingness | Same isolated project; specific output failure injection | Exercise no-eligible comparison and failed final publication | Missing 2024 outcomes; final selection/comparison write failure | Normal no-eligible result preserves rows/null scores and success log; escaping publication error preserves earlier evidence, omits completion artifact and produces finalized error log | P1 |

Use P2 parameter variants for additional timestamp representations, external-path
formatting and terminal presentation. Reuse shared
atomic-writer tests rather than testing their private algorithm again. A valid
contract assertion exposing a source mismatch remains a failing regression and
is reported separately; this test change does not authorize a source fix.

### Verification status and limits

- **Saved annual evaluation evidence reviewed on 2026-11-30:** the two
  [iteration notebooks](../notebooks/model_iteration.ipynb) and
  [v2 comparison](../notebooks/model_iteration_v2.ipynb) identify their tuning
  and evaluation runs and record 366 eligible 2024 operating days and 105,408
  scored targets per evaluation. Their summaries report the forecast metrics
  underlying the retrospective history above. This is saved-output evidence,
  not a new execution, an inspection of ignored run artifacts, a source-version
  equality check or independent validation of predictive/trading performance.
- **User-reported execution on 2026-11-26:** the user reported running a tuning
  execution and its corresponding evaluation. This task did not
  inspect those working run artifacts, completion status, configured origins or results. It
  does not claim a completed 36-origin search, a full-2024 replay or model quality.
- **Permanent workflow tests executed on 2026-11-26:** all 19 workflow families
  W01-W19 are implemented, with **179 new cases**: 175 unit/filesystem-component
  cases and four real-workflow integration cases. The combined repository suite
  passed **714 cases in 246.83 seconds**, including **336 modelling cases**
  (the original 157 engine cases plus 179 workflow cases). After strengthening
  the file-read ordering and no-historical-current-reference guards, four
  selected source-boundary cases passed again; these are repeated checks, not
  additional cases. No source-contract discrepancy was found or production fix
  made. Checks used the existing Conda interpreter with `-B`,
  `-p no:cacheprovider -q`, and exclusively created temporary pytest base
  directories. Real workflow fits used two boosting iterations and temporarily
  bounded native threads, restored afterward. All data/configuration/logs/run
  artifacts were synthetic and temporary; no working data/configuration,
  notebook execution, network access or package installation was used.
- **Permanent tests executed on 2026-11-25:** the combined suite passed all
  **535 cases**, including **157 engine cases** (151 unit and six integration
  cases across the 22 matrix families). The real engine checks cover consecutive
  and nonconsecutive daily refitting, native predictor nulls, absent/null target
  outcomes and independence from future actuals. No production-contract mismatch
  was found. No predictive-quality or runtime acceptance threshold was imposed.
  Execution used the existing project Conda interpreter with `-B`, pytest's
  `-p no:cacheprovider -q`, and exclusively created temporary pytest base
  directories. Real-fit tests temporarily limited native threads to one and
  restored the prior limits. No production data/configuration or notebook cells
  were executed, and no dependencies were installed.
- **Prior agent-executed synthetic checks, not rerun for this revision:** nine
  groups covered configuration, availability/eligibility, shared inputs, real
  single fits, origin gating and the single-fit invocation. A further nine groups
  covered real two-origin replay/576 targets, manual recursion, feature parity,
  frozen profiles/demand, nulls, future-actual independence, scoring, state/origin
  failures, exact invocation and input/notebook preservation. These were temporary
  in-memory checks with synthetic data, not a permanent test suite.
- **Saved notebook evidence inspected, not freshly executed:** the three-origin
  replay for 1, 4 and 7 January 2023 records 864/864 targets scored, pooled
  MAE 819.114 and RMSE 1918.923. Estimator-only fits took about 1.55-1.92 seconds;
  combined feature/report/fit about 4.23-6.26 seconds; recursive forecasting
  about 12.36-13.93 seconds per day. These are exploratory observations for that
  execution, not performance acceptance thresholds or annual runtime guarantees.
- **Limits of these suites:** workflow tests now cover loading, tuning selection,
  complete-day comparison, saved artifacts and command-line behavior. Their
  synthetic short replays do not demonstrate a real 36-origin tuning search,
  a full-2024 evaluation, final-2025 evaluation, predictive quality or financial
  performance. Earlier temporary checks remain historical evidence rather than
  additional permanent tests.
- **Documentation verification for the 2026-11-26 test revision:** the original 22 engine
  matrix rows and Mermaid diagram remain unchanged. The new 19 rows have unique
  IDs, eight fields and corresponding test-module responsibilities. Source,
  configuration, dependencies, notebooks and pre-existing unrelated changes
  were preserved; only tests and test/status documentation were changed.
- Test/fixture implementation and verification were AI-assisted. Passing these
  contract tests and the saved notebook evidence do not establish independent
  validation of predictive quality or financial usefulness.
