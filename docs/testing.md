# What the tests validate

This is the detailed test guide for the [project overview](../README.md).
It explains which mistakes the checks are intended to catch; the specifications
contain the exact test matrices and historical execution evidence.

The tests check whether the software follows the agreed data, timing and
accounting rules. They do not require HGB to beat a baseline, guarantee
profitability, or establish that the simulation matches a real trading operation.

Small tests use explicit expected values. Filesystem tests use real temporary
files. Integration tests combine real pipeline functions and small datasets;
external HTTP is controlled, and model integration uses small real estimators
rather than rerunning the annual experiment. This makes failures attributable to
a broken rule rather than to a changing website or an unusually profitable day.

## Ingestion: can we trust what was retrieved and recorded?

- **Requested population and HTTP behavior:** accept the supported region/month
  inputs without rewriting them; preserve month order; forward the intended URL
  and timeout; retain the response body unchanged. Invalid inputs cannot start
  downloads or create a run. A successful HTTP response is retained even if its
  contents later prove invalid.
- **Independent, honest run records:** new runs and requests start in the correct
  state, do not share mutable records, and cannot change a completed outcome.
  Saved and failed attempts retain their identities and available metadata;
  unavailable information is explicit.
- **Partial failures and persistence order:** a recoverable monthly download/save
  failure does not hide earlier successes or prevent later months being tried.
  Records are saved before requests and after outcomes. Setup, manifest-writing
  and unexpected programming failures stop execution rather than fabricate a
  completed run.
- **History preservation:** separate invocations keep separate artifacts, even
  for identical responses. Existing run directories and raw payloads cannot be
  overwritten. End-to-end tests reconcile returned records, manifests, bytes and
  logs, including all-failed and partially successful runs.

## Validation: does a published dataset mean what its report says?

- **Source selection:** choose the newest successfully saved response, including
  one from a partial ingestion run. Newer failures do not replace it. Ambiguous
  selections, broken manifests and unreadable selected files are exposed rather
  than silently resolved by falling back to older data.
- **Content checks:** preserve literal CSV values, detect malformed CSV and
  duplicate headers, require the expected columns/region/period type, and reject
  duplicate observation keys, invalid timestamps and invalid/nonfinite numeric
  text. Only blank numeric fields become null; invalid strings cannot masquerade
  as missing values.
- **Time and coverage:** use fixed UTC+10 interval endings, correct month lengths
  and leap years, and include the next midnight as a completed month's final
  endpoint. Assess an ongoing snapshot using its retrieval context, not today's
  date. Count gaps before filling the grid and preserve existing observations.
- **Publication and reporting:** valid data, matching provenance and the current
  reference agree. Revalidation preserves older versions; invalid months produce
  reports while other months continue. Failures before/after switching the
  current reference respect which version is actually authoritative. A broken
  published pair is an error, not an ordinary unavailable month.

## Modelling: are fitting, recursive inputs and comparisons fair?

- **Configuration and loading:** validate feature choices, convert YAML lists
  without mutating settings, derive a deterministic predictor order, and honor
  disabled feature groups. Default origins expand correctly; manual origins are
  not sorted, deduplicated or expanded silently. Captured input versions remain
  fixed even if `current.json` changes later.
- **Feature arithmetic and leakage:** hand-calculated lags, rolling levels/spreads,
  price-condition fractions, calendars and historical profiles use only permitted
  preceding observations. Null source values do not compress the timeline.
  Midnight calendar labels, threshold equality and minimum profile counts have
  explicit checks. Changing a target or future observation cannot alter its
  earlier historical inputs.
- **Fitting population and representation:** context rows remain available even
  when excluded from fitting. Missing targets are excluded; missing predictors
  survive. Availability reports explain missing-feature causes. Training and
  prediction share selected columns and categorical representations, and daily
  fitting creates fresh estimators with the required settings.
- **Recursive forecasting and refitting:** all 288 targets stay aligned to one
  origin. Earlier predictions update temporary price inputs; demand and frozen
  historical profiles do not acquire future actuals. Later fits include actual
  intervening days, even when requested origins skip dates. Perturbing future
  actuals cannot rewrite an earlier forecast. Invalid model outputs and execution
  errors stop the rollout instead of producing a fabricated complete forecast.
- **Metrics, selection and baseline:** signed errors, MAE, pooled RMSE and coverage
  match independent examples. Missing actuals produce missing errors, not zeros.
  Candidates must score identical target identities; exact ties and undefined
  scores follow the selection rule. Evaluation uses the correct target-relative
  previous-day prices and excludes incomplete days from the paired comparison.
- **Saved workflows and discovery:** real small tuning/evaluation runs preserve
  source versions and parent IDs. Settings, scores, predictions and diagnostics
  round-trip consistently. Completion metadata is written only after required
  evidence; failures retain inspectable work without claiming a selection or
  completed comparison. Listing is read-only and distinguishes usable,
  incomplete and invalid runs without hiding other records.

## Trading: are actions feasible, frozen and scored honestly?

- **Physical quantities:** capacity, both power limits, efficiencies, durations
  and wear use consistent units. Worked cases check energy drawn, energy stored
  and energy delivered, including duration-dependent limits. Invalid physical
  settings or caller-supplied quantities cannot bypass those constraints.
- **Schedule selection:** choose the largest positive total dollar margin across
  allowed window pairs, honor exact tie rules, and allow adjacent blocks and a
  discharge ending at next midnight. Negative prices can be valid opportunities.
  Nonpositive assessed opportunities mean idle; no assessable opportunity means
  unavailable. Missing forecasts outside a candidate's windows do not invalidate
  it. The heuristic keeps its fixed windows without consulting prices.
- **Decision-time information:** predictions are retrieved independently of later
  actuals; all three decisions are frozen before scoring sees actual prices.
  Changing future prices or their availability may change realised outcomes,
  but cannot change an earlier chosen action.
- **Realised accounting and missingness:** retain losses and gains without
  reoptimizing. Every actual price needed inside selected windows must exist;
  unrelated missing prices do not block that trade's accounting. Idle zero,
  unavailable decisions and trades with unknown realised margins remain distinct.
- **Fair comparison and saved evidence:** retain every daily strategy result,
  but include only common days with three known outcomes in primary totals.
  Contradictory records cannot improve coverage. Final input versions inherit
  the selected evaluation's history; saved settings, forecasts, trades and summary
  agree and preserve financial precision. Write failures leave earlier runs
  intact and cannot create a false completion record.
- **Workflow composition and progress:** small real daily fits feed all three
  strategies; entrypoint/source failures remain visible. Progress verbosity does
  not hide final coverage or elapsed-time reporting, and a diagnostic-handler
  failure cannot replace the original business result or exception.

## Forecast diagnostics: are we explaining the same recorded model fairly?

- **Recorded inputs and midnight boundaries:** use the selected trading run's
  recorded source versions even when newer publications exist. Reject invalid
  parent/source metadata, gate fitting history at midnight and reconstruct the
  original recursive forecasts before explaining them.
- **Predict before revealing an actual:** both HGB modes start with the same
  inputs. Recursive mode appends its prediction; actual-fed mode appends the
  observed price only after predicting that target. Null actuals keep their
  positions rather than borrowing predictions or compressing time.
- **Comparable scores and input effects:** align the preceding-actual benchmark,
  distinguish the three-method scoring population from the HGB-only importance
  population, and verify signed errors and metrics with small examples. Fixed
  input shuffles are repeatable, do not refit the model or alter later rows, and
  report shuffle variability separately from sample input spread.
- **Honest unavailable and completed states:** no observed targets preserves
  predictions and feature identities with unavailable scores. Daily results
  stay in memory until combined tables are written; completion is written last.
  Loading, calculation and later write failures retain only the files actually
  published. Entrypoint checks cover configuration, delegation, logging and timing.

These focused tests live in [tests/test_forecast_diagnostics/](../tests/test_forecast_diagnostics/).
The separately executed dashboard interaction checks exercise navigation,
selected-day wording and display behavior; they are not a permanent automated UI
suite. The [diagnostic specification](../specs/forecast-diagnostics.md#verification-status)
records that evidence and its limits.

## Shared entrypoints and file writing: can failures be understood safely?

Pipeline entrypoint tests check that exactly one selected configuration is read,
paths use the intended root, required keys and explicit parent IDs are enforced,
and settings reach source functions without unintended changes. Importing a
module does not execute a pipeline. Invalid logging setup stops execution early;
escaping failures are not silently retried or replaced. Integration checks also
cover success/error log finalization and preservation of the original exception.
Dedicated standalone config-loader/logging-wrapper suites remain deferred; their
covered behavior is exercised through the pipeline tests.

Shared file-writer tests check unchanged raw bytes, create-only raw destinations,
valid JSON, existing-parent requirements and failed-write protection. Readers
see a complete old or new file rather than a partially replaced file. Cleanup
failures must not misreport publication. These are individual-file guarantees;
the tests do not promise a transaction across all artifacts or recovery from a
machine crash.

## Run and interpret the checks

```powershell
python -B -m pytest tests -p no:cacheprovider
```

For a focused check, replace `tests` with, for example, `tests/test_trading` or
`tests/test_forecast_diagnostics`.
Tests create their own temporary inputs and do not require the local historical
datasets or a new annual backtest.

The coverage above describes the implemented suites. The latest focused trading
suite execution on 6 December 2026 passed **213 tests**. The previously executed
focused diagnostics suite passed **63 cases**, covering source and entrypoint
behavior. This documentation reconciliation did not rerun either suite or the
full repository suite. Earlier execution records and detailed test
matrices are in the individual specifications. Passing software tests is separate
from independently validating the source data, forecast quality or financial
assumptions.

## Contracts and test matrices

- [Ingestion](../specs/ingestion.md#5-how-will-we-know-it-is-correct)
- [Validation](../specs/validation.md#5-how-will-we-know-it-is-correct)
- [Model development](../specs/model-development.md#5-how-will-we-know-it-is-correct)
- [Trading](../specs/trading-backtest.md#5-how-will-we-know-it-is-correct)
- [Forecast diagnostics](../specs/forecast-diagnostics.md#5-how-will-we-know-it-is-correct)
- [Entrypoints and logging](../specs/entrypoint.md)

Run the commands above from the repository root.
