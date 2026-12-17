# Forecast diagnostics specification

Status: Implemented offline workflow; June snapshot committed; replacement walkthrough with hindsight trading comparisons implemented locally; redeployment and layout acceptance pending
Last updated: 2026-12-18

## Decision memo

- **Goal:** Investigate weaknesses in recursive forecasting and identify questions
  worth testing in a future experiment. Explain the completed experiment without
  changing its forecasts, trading decisions or financial results.
- **Decisions and reasons:**
  - For each selected operating day, refit once at midnight using the recorded
    model settings and actual history. Compare recursive and actual-fed price
    predictions from that same fitted estimator.
  - Actual-fed predictions receive earlier actual prices during the day. They
    are diagnostic only: those inputs were unavailable for the complete day's
    trading schedule at midnight. This is not an alternative realised trading
    result under the original policy.
  - Include the immediately preceding actual price as a diagnostic benchmark.
    This checks whether HGB adds much beyond receiving recent information.
    It is different from the previous-day baseline in the trading experiment.
  - Inherit every recorded 2022-2025 source version from the selected final
    trading run. Never select current publications or override inherited feature
    settings, estimator parameters or the fitting-start boundary.
  - Check reconstructed recursive forecasts against the original saved forecasts
    before interpreting the newly fitted estimator. Numerical agreement is a
    prerequisite, not proof of identical internal trees or historical data vintages.
  - Explain feature reliance with ordinary permutation importance on fixed
    prediction-time feature tables. Calculate each mode separately using common
    observed targets, ten shuffles and seed 42 by default. Do not propagate a
    shuffled prediction into later feature rows.
  - Report numeric input sample SD alongside importance. A nearly constant input
    may change little when shuffled; different importance values do not imply
    that the fitted estimator changed between the two modes.
  - Accumulate compact daily results in memory. Publish combined tables only
    after all requested days finish, and write the completion summary last.
    This keeps the first implementation simple but does not recover completed
    days after an interrupted calculation.
- **Investigated population:** All 30 June 2025 operating days in the completed
  initial batch. This is a selected investigative month,
  not a representative sample of the year. Selection must be disclosed in any
  dashboard or interpretation.
- **Dashboard and distribution:** The read-only walkthrough compares the two
  saved HGB prediction sequences and recalculates their hypothetical trading
  margins under the recorded battery rules. It neither refits models nor changes
  the original recorded trades. Include only
  its five compact artifact files in the dashboard snapshot through narrow Git
  exceptions; other diagnostic runs, original datasets and runtime caches remain
  ignored. Redeployment of this replacement walkthrough remains unverified.
- **Alternatives/deferred:** Daily checkpoints/resume, saved estimators/full
  feature tables, propagated perturbation experiments,
  forecasting-strategy changes and trading-based model selection.
- **Open questions:** None blocking this bounded workflow. A future experiment's
  development/test periods and selection objective need a separate decision.

The [modelling specification](model-development.md) defines the reused fitting
and recursive engine. The [trading specification](trading-backtest.md) defines
the original final experiment. Exploratory June 2024 calculations informed this
implementation. The [public results summary](../docs/results.md#forecast-feedback-diagnostics)
records the findings and distinguishes the completed June 2025 diagnostic
evidence from that earlier exploratory background. The 2024 examples do not
establish diagnostic performance on 2025; the dashboard guide below explains
how to inspect the saved June 2025 results.

## Feature walkthrough

Load the selected final run's recorded inputs and saved forecasts. For each
requested day, fit once, reconstruct recursion and verify agreement, then make
the actual-fed sequence and preceding-actual benchmark. Score the agreed common
populations and explain the two fixed feature tables. Keep small output tables
and release the day's estimator and full feature tables before the next fit.

```mermaid
flowchart TD
    A["Validate request; load recorded settings, sources and saved forecasts"] --> B["Create separate diagnostic run; write settings.json"]
    B --> C["For each requested origin"]
    C --> D["Gate history at midnight; fit one fresh estimator"]
    D --> E["Capture recursive predictions and feature rows"]
    E --> F{"Match original saved forecasts within tolerance?"}
    F -- No --> X["Stop; preserve published files; no summary.json"]
    F -- Yes --> G["Same estimator: actual-fed sequence and preceding-actual benchmark"]
    G --> H["Common-population scores; fixed-table importance and input SD"]
    H --> I["Retain compact daily tables; release estimator and feature tables"]
    I --> J{"More requested days?"}
    J -- Yes --> C
    J -- No --> K["Write predictions, daily metrics and importance tables"]
    K --> L["Write summary.json last; return tables and artifact locations"]
    L --> M["Read-only dashboard: inspect saved days, scores and input effects"]
```

**Worked example: 1-3 June 2025.** These are illustrative execution states,
not measured performance or a completed diagnostic run.

| Point in execution | Files in the new diagnostic directory |
|---|---|
| Request and inputs validated/loaded | No directory yet. |
| Diagnostic run created | `settings.json`, recording intent rather than completion. |
| 1 June completes | Only settings; compact daily results are in memory. |
| 2 June completes | Only settings; both days' compact results are in memory. |
| 3 June completes | Only settings; all daily results are in memory. |
| Combined tables published | Settings plus the three Parquet tables. |
| Completion published | All five files, including `summary.json`. |

- **Missing outcomes on 2 June:** If all 288 target actuals are null, retain its
  predictions but report zero scored targets and unavailable scores/importance.
  Continue to 3 June. A completed run includes all three days and reports the
  coverage shortfall. Completion does not mean every diagnostic was calculable.
- **Reconstruction disagreement on 2 June:** Stop before its actual-fed and
  importance calculations. Only settings remains. The completed 1 June tables
  were not published and are lost when execution ends; the error log identifies
  the failing origin. Do not silently relax tolerance or continue with another model.
- **Importance-file write failure:** If predictions and daily metrics have
  already been published, preserve them. Propagate the error and do not write
  the completion summary. A multi-file publication is not a transaction.
- Fitting, prediction, source-reading and other unexpected failures stop the
  workflow similarly. Missing target outcomes are an expected data condition;
  nonfinite model predictions are an execution failure.

This illustrative example explains the publication contract. The actual completed
June batch and executed checks are recorded under Verification status below.

## 1. What are we building?

- A reusable offline module, `src/forecast_diagnostics.py`, and a thin
  `entrypoint/forecast_diagnostics.py` wrapper.
- The offline artifacts preserve three prediction sequences, their errors and
  coverage, and each input's fixed-table importance/spread for each operating day.
- Success means the reconstructed model agrees with the saved recursive forecast,
  temporal boundaries and common scoring populations are respected, and compact
  diagnostic evidence is saved separately. Improved accuracy is not a correctness
  requirement and does not authorize changing the original experiment.
- A Streamlit diagnostic view reads the saved HGB predictions and recalculates
  hypothetical schedules/margins without training or shuffling. Its display
  contract is below; the
  [dashboard guide](../dashboards/trading_walkthrough/README.md) owns viewing and
  deployment instructions. The entrypoint contract below owns offline generation.

## 2. What do the inputs, outputs and states mean?

### Recorded experiment and observations

- The caller supplies a complete final trading-run ID under
  `model_runs/final_2025/<trading-run-id>/`. The initial parent is
  `b20f65587d4546d7b951fd7f8a7cd931`.
- Require valid, mutually consistent parent `settings.json`, `summary.json` and
  `predictions.parquet`. Read evaluation/tuning references from parent settings;
  do not require separately supplied IDs or reopen those upstream runs.
- Parent settings supply region, fitting_start, FeatureConfig, ordered predictor
  columns, resolved estimator parameters, origins and source_versions. Parameters
  mean constructor settings, not a serialized fitted model.
- Require the 48 unique monthly 2022-2025 source records in partition order,
  each containing `partition_id`, `version`, `dataset_path`. Validate paths and
  recorded publication provenance using existing modelling readers. Read explicit
  files; do not scan current references, substitute versions or add fingerprints.
- Reuse shared observation preparation: one region; unique chronological
  settlement dates on the five-minute grid; aware timestamps converted to fixed
  UTC+10; finite-or-null numeric `rrp` and `total_demand`; derive interval_start.
  Preserve historical context, null measurements and source columns. Do not
  repair structural gaps, deduplicate or impute inside this workflow.
- Recorded versions identify the files used; they do not prove immutable bytes
  or the source vintage actually available at a historical midnight. Missing or
  invalid recorded files fail clearly rather than falling back to current data.
- Validate the parent forecast table's identities and numerical structure before
  fitting. For requested targets, loaded actual availability and values must
  agree with saved parent actuals (same tolerance for finite prices). A differing
  actual series is not an explanation of the recorded experiment.

### Times, methods and scoring populations

- An origin is operating day D at 00:00 UTC+10. Requested origins are nonempty,
  strictly increasing, unique, within 2025 and present in the parent's origins.
  Nonconsecutive requested days are allowed; each fit still uses all eligible
  actual history through its own origin.
- Each day retains 288 target endings from D 00:05 through D+1 00:00, inclusive.
  Target interval_start is settlement_date minus five minutes. The final midnight
  target belongs to the preceding operating day.
- **Recursive:** the complete sequence is calculated at the midnight origin,
  appending each prediction to the price buffer for subsequent targets.
- **Actual-fed:** the model is fixed at midnight, but later feature rows use
  earlier target actuals. Predict ending e before appending actual RRP ending e.
  Thus the effective price-information cutoff for that prediction is e minus
  five minutes; its fitted-model origin remains D 00:00.
- **Previous actual:** predict RRP ending e with actual RRP ending e minus five
  minutes. Reindex original observations, rather than shifting the target-only
  table, so the first prediction uses the actual ending at midnight.
- First HGB input rows and predictions must agree between modes. Demand day-lags
  and calendar profiles remain frozen from origin-gated actual history in both.
  Actual-fed mode changes price-history inputs, not all input availability.
- Actual-fed buffer updates preserve null actuals in their exact positions.
  Do not replace an unknown actual with a recursive prediction or skip the slot.
- `is_pfi_scored` means actual RRP and both HGB predictions are finite. Both HGB
  importance calculations use exactly these same target identities.
- `is_benchmark_scored` additionally requires a finite preceding actual price.
  All three daily MAE/RMSE values use exactly this three-method population.
  Importance's original MAE may therefore use a larger population than the
  three-method score; retain both counts explicitly.
- Errors are prediction minus actual, in AUD/MWh; positive means overprediction.
  Null actuals do not become zero and do not remove prediction rows.

### Artifact layout and common encoding

```text
model_runs/forecast_diagnostics/<diagnostic-run-id>/
|-- settings.json
|-- predictions.parquet
|-- daily-metrics.parquet
|-- importance.parquet
`-- summary.json
```

- Each invocation creates a new UUID-hex run directory. Never resume, overwrite
  another execution or write into the parent final run.
- All five files use schema version 1 as described by settings/summary. JSON is
  UTF-8 with finite numbers or null, never literal NaN/Infinity. Market timestamps
  use ISO +10:00; lifecycle timestamps use UTC +00:00.
- Parquet uses Snappy, no stored DataFrame index, aware fixed UTC+10 timestamp
  columns, strings, booleans, integer counts and float64 values. Nullable numeric
  values mean unavailable; numerical zero remains an observed result.
- Paths within the project are project-relative with forward slashes; configured
  external paths may be absolute. Resolve relative directories from project_root.
- Tables are compact evidence, not serialized estimators or full predictor rows.

### Execution metadata: settings.json

| Field | Type and meaning |
|---|---|
| `schema_version` | Integer 1. |
| `run_id`, `stage` | Directory ID; stage is `forecast_diagnostics`. |
| `created_at` | UTC creation timestamp, not a completion claim. |
| `parent_trading_run_id` | Explicit selected final_2025 run ID. |
| `evaluation_id`, `tuning_reference`, `label` | Inherited parent references/label; tuning_reference contains run_id and candidate_id; label may be null. |
| `region`, `fitting_start` | Inherited single region and UTC+10 fitting boundary. |
| `feature_config`, `predictor_columns`, `parameters` | Complete inherited feature settings, derived ordered predictor names and resolved estimator constructor settings. Tuples become JSON arrays. |
| `source_versions` | All 48 recorded source records, unchanged in identity and partition order. |
| `origins` | Expanded ordered requested UTC+10 midnights. |
| `permutation` | Object with integer n_repeats and random_state. |
| `reconstruction_tolerance` | Object with rtol=1e-8 and atol=1e-6; fixed, not YAML/CLI overrides. |
| `software_versions` | String versions keyed by python, numpy, pandas, scikit_learn and pyarrow for this diagnostic execution; not a claim of matching the original environment. |

### Target evidence: predictions.parquet

Order by forecast_origin then step. Unique key is
`(forecast_origin, region, settlement_date)`; exactly 288 rows per requested origin.

| Column | Type and meaning |
|---|---|
| `region`, `forecast_origin` | Non-null parent region and midnight fitted-model origin. |
| `step` | Integer 1-288. |
| `interval_start`, `settlement_date` | Non-null UTC+10 interval boundaries. |
| `actual_rrp` | Finite float64 or null, aligned from recorded observations. |
| `actual_row_present` | Boolean distinguishing present-null prices from absent target rows at source coverage boundaries; false requires actual_rrp null. Internal structural gaps are rejected during preparation. |
| `recursive_rrp`, `actual_fed_rrp` | Finite non-null HGB float64 predictions. |
| `previous_actual_rrp` | Finite float64 or null, actual lookup at settlement_date minus five minutes. |
| `actual_fed_information_cutoff` | UTC+10 settlement_date minus five minutes; does not change forecast_origin. |
| `recursive_error`, `actual_fed_error`, `previous_actual_error` | Prediction minus actual; null if either operand unavailable. |
| `is_pfi_scored`, `is_benchmark_scored` | Non-null booleans with the population meanings above. |

### Daily evidence: daily-metrics.parquet

One row per requested `forecast_origin`, sorted chronologically. Columns below
are required. Naming expansions define actual flat columns, not nested objects.

| Column or expansion | Type and meaning |
|---|---|
| `forecast_origin` | Unique non-null UTC+10 origin. |
| `n_expected` | Integer 288. |
| `n_missing_actual`, `n_missing_previous_actual` | Integer null-price counts over all 288 targets, independently counted. |
| `n_pfi_scored`, `n_benchmark_scored` | Integer population sizes; benchmark count cannot exceed PFI count. |
| `metrics_status` | `calculated` when n_benchmark_scored > 0; otherwise `no_common_targets`. |
| `importance_status` | `calculated` when n_pfi_scored > 0; otherwise `no_observed_targets`. |
| `{method}_mae_aud_per_mwh`, `{method}_rmse_aud_per_mwh` | Six float64 columns, method in recursive, actual_fed, previous_actual. All use is_benchmark_scored; all null when no common targets. |
| `reconstruction_matched`, `reconstruction_n_compared` | Boolean true and integer 288 for every returned day; disagreement raises instead of producing a failed day row. |
| `reconstruction_max_abs_difference_aud_per_mwh` | Finite maximum absolute difference from saved recursive forecasts. |
| `estimator_fit_seconds`, `daily_fit_total_seconds` | Existing daily-fit timings; estimator fit is included in daily-fit total. |
| `recursive_rollout_seconds`, `actual_fed_rollout_seconds`, `importance_seconds`, `daily_total_seconds` | Nonnegative wall-clock durations measured with perf_counter. Daily total includes fit, both sequences, checks and calculations; timings overlap and must not be summed as independent costs. |

MAE is mean(abs(error)); RMSE is sqrt(mean(error squared)). Never average daily
RMSE values to describe a pooled score. This first artifact set requires daily
scores, not a new overall performance-selection metric.

### Feature evidence: importance.parquet

One row per `(forecast_origin, mode, feature)` for every selected predictor,
including constant/categorical features and days without observed targets.
Order by origin, then mode (recursive before actual_fed), then predictor_columns
order. Plotting a top-feature subset must not discard rows from this table.

| Column | Type and meaning |
|---|---|
| `forecast_origin` | Non-null UTC+10 origin. |
| `mode`, `feature` | Mode is recursive or actual_fed; feature is an ordered selected predictor name. |
| `importance_status` | calculated or no_observed_targets. |
| `importance_explanation` | Null when calculated; otherwise a short explanation that no observed targets permit importance calculation. Exact prose is not contractual. |
| `n_scored`, `n_repeats`, `random_state` | Integers: PFI population, effective repeat count and seed. |
| `original_mae_aud_per_mwh` | Unshuffled MAE on the PFI population for this mode. |
| `mean_mae_increase_aud_per_mwh`, `std_mae_increase_aud_per_mwh` | Mean and population SD (ddof=0) across shuffle repetitions of shuffled MAE minus original MAE, matching ordinary sklearn permutation importance. Negative means are allowed. |
| `input_is_numeric` | Boolean: numeric feature rather than categorical codes. |
| `input_nonmissing_count`, `input_missing_count` | Counts within the same PFI population, summing to n_scored. |
| `input_std` | Numeric feature sample SD, ddof=1, excluding nulls; null for categorical inputs or fewer than two observed values. A constant numeric input with enough observations has zero SD. |
| `constant_on_scored_rows` | Nullable boolean using distinct values including null as a distinct value; null for no scored rows, otherwise true if at most one distinct value. |

With zero scored targets, keep rows, feature type, repeat settings and zero input
counts. Importance values/original MAE/input SD/constant flag are null, status is
no_observed_targets, and no shuffle is attempted. Categorical SD is always null,
even though categorical permutation importance can be calculated.

Importance holds the estimator and other feature columns fixed. Correlated
predictors can share information, and shuffling can create unrealistic feature
combinations. Within-day constant month/weekday columns cannot reveal seasonal
importance. Shuffle SD describes variation across shuffles, not confidence
across independent days. Input SD is in each feature's units; compare modes for
the same feature rather than ranking differently scaled features by raw SD.

### Completion metadata: summary.json

Required fields are schema_version=1, run_id, stage=forecast_diagnostics,
parent_trading_run_id, status=completed, completed_at (UTC), n_requested_days,
n_completed_days, n_days_with_metrics, n_days_with_importance, n_prediction_rows,
n_pfi_scored, n_benchmark_scored and total_elapsed_seconds.

- Counts summarize published tables; completed days equals requested days on a
  normal return. All-zero scoring coverage is still a completed execution.
- total_elapsed_seconds is source-workflow wall time from function entry through
  completed table publication, sampled before writing summary. It excludes the
  summary write itself and entrypoint logging finalization. The entrypoint
  separately reports its full main-call duration.
- No summary exists on a calculation/table-write failure. A summary write failure
  propagates; do not claim normal return. Missing summary means completion has
  not been published, without inferring the precise failure from its absence.

## 3. What behavior is required?

### Source interfaces

These public interfaces define the implemented source contract. Use existing
FeatureConfig/FittedForecaster contracts rather than creating another model type.
Returned dictionaries are described below; private helper boundaries are flexible.

```python
def load_recorded_diagnostic_inputs(
    *, project_root: Path, trading_run_id: str,
    model_runs_directory: str | Path = "model_runs",
) -> dict[str, object]:
    """Read checked parent settings, explicit recorded observations and forecasts.

    Return parent_settings, observations, saved_predictions, feature_config,
    parameters, fitting_start, allowed_origins and source_versions. Write nothing;
    do not read config.yml or select current publications.
    """
    ...


def diagnose_operating_day(
    inputs: Mapping[str, object], origin: str | pd.Timestamp, *,
    n_repeats: int = 10, random_state: int = 42,
) -> dict[str, pd.DataFrame]:
    """Fit once, verify reconstruction and return one day's three output tables.

    Return predictions, daily_metrics and importance with the schemas above.
    Keep estimator and full feature tables local; write nothing. Missing actual
    outcomes produce unavailable diagnostics, not an execution failure.
    """
    ...


def run_forecast_diagnostics(
    *, project_root: Path, trading_run_id: str,
    origins: Sequence[str | pd.Timestamp],
    model_runs_directory: str | Path = "model_runs",
    n_repeats: int = 10, random_state: int = 42,
) -> dict[str, object]:
    """Run explicit dates and publish a new, separate diagnostic execution.

    Return run_id, run_directory, artifact_paths, settings, predictions,
    daily_metrics, importance and summary. Preserve original files/data/settings;
    propagate failures without retry, rollback or premature completion metadata.
    """
    ...
```

- Validate origins and permutation settings before fitting or allocating output.
  Reject booleans as integer settings; n_repeats is a positive integer, and
  random_state is an integer in [0, 2**32). Do not coerce malformed values.
- Validate parent metadata and load observations/forecasts before creating the
  new directory. A later allocation/settings-write failure may leave an empty
  directory, but no completion claim. Imports perform no execution or file I/O.
- Reuse get_history_at_origin, run_daily_fit, forecast_operating_day and shared
  model-input preparation. Do not copy or modify the production fitting engine.
  Capturing exact X through a temporary prediction recorder is permitted; keep
  the original estimator for importance and use isolated state for each mode.
- Predictions regenerated from captured X must reproduce the sequential values
  within the fixed reconstruction tolerance. Verify identical first feature rows
  and first predictions across modes. Never let the recorder change categories,
  column order or values.
- Compare against parent predictions by exact origin/region/target identities,
  not row position alone. All 288 original and reconstructed recursive prices
  must be finite; no missing-value equality may hide an invalid prediction.
- For each original price p and reconstruction q, require
  `abs(q - p) <= 1e-6 + 1e-8 * abs(p)`. Report maximum absolute difference.
  For example, original 100 and reconstructed 100.000001 pass (bound 0.000002);
  reconstructed 100.000100 fails. Do not refit/retry until agreement is obtained.
- Fit and feature errors, nonfinite model predictions and identity/reconstruction
  disagreement stop execution with origin/context in the error. Missing source
  files and existing reader exceptions propagate; never manufacture partial HGB
  forecasts or silently skip an unsuccessful day.
- Calculate original/shuffled scores with one shared target mask across modes.
  Keep all other rows/features fixed, use n_jobs=1 and the same integer seed per
  mode/day. No fits occur during shuffling. The shuffle operation must not mutate
  captured features, observations or the fitted model.
- Keep only the three compact daily tables across days. Per-day estimators,
  recorders and full X are not returned by the batch or serialized.
- Write settings, then (after all daily calculations) predictions, daily metrics,
  importance, then summary. Reuse atomic file utilities for per-file publication;
  readers must not see a partially written final file. Preserve earlier complete
  files if a later write fails. No multi-file rollback or transaction is required.

### Entrypoint and configuration contract

```python
def main(
    *, trading_run_id: str, project_root: Path | None = None,
) -> dict[str, object]:
    """Read one config, establish shared logging and return the source result.

    Default project root is module-relative; preserve escaping errors and report
    full main-call elapsed time on success, failure or interruption.
    """
    ...
```

```powershell
python -m entrypoint.forecast_diagnostics --trading-run-id b20f65587d4546d7b951fd7f8a7cd931
```

- Support the existing optional positional project_root argument. CLI requires
  --trading-run-id; no implicit latest-run choice or model/date overrides.
- Read exactly the selected root's config.yml once. Reuse shared logging.directory,
  logging.level and model_runs_directory. Validate shared logging before opening
  the logging wrapper; validate stage settings inside the wrapper.
- The forecast_diagnostics section contains exactly origins and permutation;
  origins contains exactly first and last, permutation exactly n_repeats and
  random_state. Reject unknown/missing stage keys. Expand the inclusive daily
  date range, reject reversed bounds, and delegate semantic validation to source.

```yaml
forecast_diagnostics:
  origins:
    first: "2025-06-01 00:00+10:00"
    last: "2025-06-30 00:00+10:00"
  permutation:
    n_repeats: 10       # Positive integer; repeats for each feature and mode.
    random_state: 42   # Integer shuffle seed; inherited model seed is separate.
```

- Source functions do not load YAML, install handlers or print. Use module logging
  and daily progress/phase summaries, with simulated origin labelled as such.
  Real log timestamps and perf_counter durations describe execution time.
- Log effective parent ID, dates and shuffle settings once; one daily summary
  reports fit/rollout/importance time and coverage. Do not log every prediction
  or shuffle. Retain contextual errors through the shared wrapper.
- Entrypoint duration includes configuration and logging finalization but excludes
  imports/CLI parsing; timing reporting must not replace an existing exception.
  The source result is returned unchanged.

### Dashboard integration

- `dashboards/trading_walkthrough/app.py` provides a six-step selected-day
  walkthrough, annual results and a June forecast-to-trading diagnostic view.
  Helpers read saved artifacts without importing the modelling engine, fitting
  models, shuffling inputs or modifying source artifacts.
- The selected companion is `9f49f330db75492fbd9b7e72ec7d3f56`, linked to parent
  `b20f65587d4546d7b951fd7f8a7cd931`. Validate completion, parent linkage,
  inherited settings/source identities, target coverage and agreement with the
  parent's saved recursive forecasts/actuals before displaying diagnostics.
- Compare recursive and actual-fed HGB across all 30 June operating days using
  the same observed target intervals for pooled MAE and the same days for margins.
  June was selected after observing the largest monthly HGB shortfall against
  the fixed routine; disclose that it is not a representative annual sample.
- Reconstruct the best candidate from each HGB prediction sequence under the
  recorded battery, duration, start-alignment, wear and strict-positive-margin
  rules. Score accepted windows on actual prices; deliberate idle remains zero.
  Recursive decisions and financial outcomes must reproduce the recorded run.
  Actual-fed whole-day schedules are hindsight calculations using information
  unavailable at midnight, not another deployable strategy or a revised backtest.
- Show monthly margin and MAE comparisons, with the fixed routine as the margin
  reference and counts of days where actual-fed margin is higher/lower/equal.
  Illustrate 12 June with focused buying/selling price slices, paired-window
  highlighting and the revenue/cost explanation. Label that day as a selected
  example of improvement, not evidence that every day improves.
- Preserve selections across view switches and calculate comparisons only in
  the active diagnostic view. Highlighting changes presentation, not schedules.
  Benchmark scores, signed-error plots and permutation importance are retained
  in offline artifacts but are not displayed by this replacement walkthrough.
- Separate measured results from hypotheses and explicitly labelled synthetic
  examples. Actual-fed inputs include actual prices observed after midnight;
  better tracking or margins do not establish recursion as the sole cause or
  guarantee that another forecasting approach will improve results.
- Missing/incompatible diagnostic artifacts produce a message confined to that
  view. Trading results remain usable; do not discover a different/latest run,
  refit models or modify source artifacts as a fallback.
- Five files from this companion and four files from its parent form the
  selected dashboard snapshot. `.gitignore` exceptions expose only those files.
  Original observations are needed to regenerate diagnostics offline, but are
  not needed to view the saved snapshot. The current diagnostic view reads only
  settings, summary and predictions; daily metrics and importance remain committed
  as offline evidence. No runtime fitting, source downloads or shuffling occurs.
  See the [data-source note](../dashboards/trading_walkthrough/DATA_SOURCES.md) for attribution
  and the distinction between observations and project-generated evidence.

## 4. What are we deliberately not building?

- No new model family, retuning, feature selection or changes to frozen trades.
- No use of actual-fed forecasts to choose a complete schedule at midnight.
- No causal feature attribution, propagated perturbations, or proof that recursion
  reaches fixed points. Better actual-fed scores show benefit from later inputs,
  not the benefit of an implementable replacement midnight strategy.
- No annual representativeness claim from June or new test-period selection
  policy. The dashboard's in-memory hindsight comparison does not replace the
  original trading backtest or publish new source-workflow artifacts.
- No separate source-selection files, hash registry, dependency installation,
  serialized estimators, saved full feature tables, retries or resumable batches.
- No runtime model fitting/shuffling in the dashboard, automatic selection of
  other diagnostic runs, or inclusion of every run/source dataset in Git. Remote
  publication and clean-platform deployment verification remain separate work.

## 5. How will we know it is correct?

Correctness means explaining the recorded experiment with aligned data and
origin-safe fits, intentionally later price inputs only in the diagnostic mode,
common scoring populations, reproducible fixed-table perturbations and honest
artifact completion states. It does not require a particular MAE or feature rank.

### Test organization and fixtures

- Implemented tests live under tests/test_forecast_diagnostics/ with calculation,
  recorded-loading, workflow and entrypoint groups. Targeted command:
  `python -m pytest tests/test_forecast_diagnostics`.
- Pure calculations use explicit small X/y tables, including nulls and categorical
  dtypes. Use predictable test estimators for rollout order, plus a small real HGB
  integration fixture with short features and a few boosting iterations.
- Recorded-source tests create minimal real temporary publications using existing
  validation conventions; no gitignored historical datasets or network calls are
  needed. Controlled future/current publications test that recorded paths prevail.
- Source orchestration tests replace fitting/daily boundaries as appropriate,
  while filesystem tests use real temporary writes and inspect final files.
  Entrypoint tests use temporary YAML and replace the source call; keep shared
  logger utility tests separate from this module's delegation contract.
- Every test has a behavioral docstring; nontrivial cases use Arrange/Act/Assert.
  Do not freeze private helper arrangements, UUID values, exact log prose, full
  estimator predictions or measured runtimes. Verify inputs are not mutated.

### Test matrix

The matrix defines the intended engine/entrypoint coverage. Implemented focused
tests exercise these contracts; a passing test count is not a claim that every
matrix variation or dashboard interaction has a permanent automated test.

| ID/title | Level/target | Category | Preconditions/fixtures | Steps | Test data | Expected result | Priority |
|---|---|---|---|---|---|---|---|
| D01 Recorded experiment inputs | Filesystem / loader | Provenance | Temporary parent settings/summary, saved forecasts and recorded publications | Load; publish a newer current reference; load again | Distinct old/current prices; all required partition records | Recorded versions/settings/ordered predictors retained; current references not read; no output written | P1 |
| D02 Invalid or unavailable parent | Unit/filesystem / loader | Failure | Independent malformed parent/source fixtures | Attempt load | Missing summary/file, wrong stage/ID, duplicate source, inconsistent paths/region, stale provenance, changed saved actual availability/value | Clear failure without fallback, fitting or diagnostic directory; original files unchanged | P1 |
| D03 Request validation | Unit / orchestrator | Boundaries | No expensive collaborators needed | Submit valid/invalid schedules and settings | Empty, duplicate, reversed, naive/wrong-offset/non-midnight/out-of-parent dates; zero/bool repeats, invalid seed; valid nonconsecutive dates | Invalid requests rejected before fit/output allocation; valid requests keep ordered identities and inherited settings | P1 |
| D04 Midnight fitting boundary | Unit/integration / daily calculation | Leakage | History spanning origin and target day | Observe fit input across two dates | Actual at origin, future target actuals, intervening unrequested days | One fresh fit per requested origin; all eligible history and no future observations; settings fixed; predictions never refitting labels | P1 |
| D05 Actual-fed reveal order | Unit / daily calculation | Temporal state | Predictable lag-one estimator and captured X | Run both 288-step modes | Initial actual 10; target actuals 20, 30; estimator predicts lag one plus 1 | Recursive first values 11, 12; actual-fed 11, 21; first X equal; current target actual enters only later rows; original state untouched | P1 |
| D06 Frozen inputs and null positions | Unit / daily calculation | Missingness | Calendar/profile/demand fixtures; null price within day | Capture both modes' features | Null target actual; whole-day demand lags and profiles | Null kept at its position, no prediction substitution; price summaries follow feature config; demand/profiles frozen and categorical order preserved | P1 |
| D07 Reconstruction gate | Unit / daily calculation | Identity/tolerance | Controlled saved and reconstructed forecasts | Compare and inject mismatch before actual-fed/PFI | Exact agreement; original 100 with q=100.000001 or 100.000100; missing/duplicate/wrong target; NaN prediction | Accepted differences satisfy fixed rule; mismatch/nonfinite/identity failure prevents later analysis and summary; record count/max difference on success | P1 |
| D08 Benchmark alignment and metrics | Unit / scoring | Arithmetic | Explicit outcomes and predictions | Build masks and independently calculate errors | First target's predecessor is origin; unknown target and a separately unknown preceding price; signed errors -3 and +4 | Midnight value supplies first benchmark; PFI/common masks differ correctly; common MAE=3.5 and RMSE=sqrt(12.5) for those two errors; null metrics for empty population | P1 |
| D09 Fixed-table importance | Unit/integration / importance | Reproducibility | Tiny real fitted estimator and two captured X tables | Shuffle with same seed/repeats; repeat run | Numeric/categorical and constant columns; correlated inputs | Correct shuffled-MAE-minus-original sign, deterministic results and ddof=0 shuffle SD; no refits/propagation/input mutation; all predictors retained | P1 |
| D10 Input spread population | Unit / importance | Arithmetic | Small paired X tables and explicit mask | Calculate spread/counts | Values 1, 3 plus excluded extreme; constant numeric; one observed; category and nulls | Sample SD=sqrt(2) for 1,3; unscored extreme excluded; categorical/insufficient SD null; genuine constant SD zero; counts sum to n_scored | P1 |
| D11 No observed targets | Unit / daily calculation | Expected unavailability | All 288 target actuals null, valid fit history | Run daily calculation then another day | No targets for one day; valid following day | Retain predictions and feature identities; null metrics/importance with explicit statuses and zero counts; no shuffle attempted; next day processed normally | P1 |
| D12 Orchestrate compact days | Unit / batch | Responsibility | Controlled daily result tables | Run two origins; inspect return and collaborators | Consecutive/nonconsecutive requested origins | Same effective settings, correct order, combined schemas; no per-day writes, estimator/full-X retention, extra final fit or source mutation | P1 |
| D13 Publish complete evidence | Filesystem / batch writers | Lifecycle | Real temp directory and controlled daily calculations | Observe files during days and after normal return | Two daily results, including an unavailable diagnostic | Only settings during calculation; predictions then metrics then importance then summary; five coherent files and matching counts/IDs; new invocation leaves prior run intact | P1 |
| D14 Preserve incomplete evidence | Filesystem / batch | Failure | Inject failures independently | Fail load, daily reconstruction, each table write and summary write | Failure on second origin or later publication | No run on load failure; settings only on calculation failure; earlier complete tables survive later failures; no premature summary or normal return; no retry/rollback | P1 |
| D15 Compose real diagnostic day | Integration / source workflow | Composition | Small prepared history, real HGB, saved forecast from same settings | Fit/reconstruct/capture/score/shuffle and publish | 288 targets, categories, null target; small feature set | Finite aligned sequences, equal first X, exact table identities, correct masks/types/counts, readable real artifacts and unchanged parent; no performance threshold | P1 |
| D16 Entrypoint delegation | Entrypoint / main | Config/logging | Temporary config, controlled wrapper/source | Invoke main/CLI, inject failures | Inclusive one-day/month range; wrong/missing/unknown keys; explicit root/ID; error/interruption | Config read once, proper root resolution, shared logging lifecycle, exact source arguments/result, no import-time effects, preserved exception and best-effort main duration | P1 |

### Verification status

- Documentation checks executed on 2026-12-07: local links resolve, Python
  declaration blocks parse, test IDs are unique, Markdown tables have consistent
  column counts, and the worked example follows the Mermaid diagram. These are
  document checks, not evidence that the planned workflow tests pass.
- Reconciliation checks executed on 2026-12-08: local document links/anchors and
  Python declarations resolve/parse, D01-D16 remain unique with consistent table
  columns, and Git ignore checks expose exactly the five selected diagnostic
  files while keeping extra files, other runs, source data and caches ignored.
- Implemented: source module, entrypoint, configuration section, focused tests,
  and dashboard display helpers/tab. The previously executed focused suite
  passed **63 cases** (32 source cases and 31 entrypoint cases). These checks do
  not establish complete coverage of every matrix variation; the full repository
  suite was not rerun for this documentation reconciliation.
- Completed recorded batch: `9f49f330db75492fbd9b7e72ec7d3f56`, completed at
  `2026-12-07T12:07:49.462145+00:00`, covers all 30 June 2025 operating days.
  Artifact inspection on 2026-12-08 confirmed 8,640 prediction rows, 30 daily
  records, 1,320 feature-importance rows, and 8,640 scored targets in each scoring
  population. All reconstructed recursive forecasts matched their saved parent
  values exactly (largest absolute difference 0 AUD/MWh). Recorded source-workflow
  duration is 2,641.42 seconds; it is not the complete entrypoint duration.
- Previous-dashboard checks executed locally through the Streamlit agent API covered both
  tabs, date and metric selection, benchmark/top/all-feature views and selected-day
  interpretations. Separate AppTest and loader checks exercised missing-companion
  handling, continued trading-tab access and invalid parent linkage. The full-year
  trading summary remained unchanged when filtering the overview. Later wording
  checks confirmed renamed strategies, direct financial differences and optional
  explanations. These were AI-assisted interaction checks, not a permanent
  automated dashboard suite or a fresh browser-layout review.
- June 2024 notebook examples remain exploratory background. The June 2025
  batch is diagnostic evidence for the completed experiment, not new tuning or
  independent validation of forecasting quality. No frozen trades were changed.
- The replacement walkthrough's checks and outstanding layout limitations are
  recorded in its [verification history](../dashboards/trading_walkthrough/README.md#verification-status).
  The previous two-tab interaction checks above do not verify the replacement UI.
- The selected snapshot files are committed. The previous dashboard was deployed;
  replacement-walkthrough deployment and clean-environment reproduction remain
  unverified. This documentation update does not execute either workflow.
