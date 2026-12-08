# Trading backtest specification

Status: Draft documentation; battery and trading decisions accepted
Last updated: 2026-12-06

## Decision memo

- **Goal:** Evaluate the frozen forecasting and battery-scheduling procedure on
  the 365 operating days of 2025. Compare the realised margins of HGB-driven
  trading, previous-day-forecast trading and a fixed-time heuristic under the
  same battery and accounting assumptions.
  - The [modelling specification](model-development.md) records model development
    and the two development iterations. This document records the trading and
    final-evaluation decisions; profitability is an outcome, not a correctness
    requirement.
- **Decision status:** the numerical battery configuration, charging-duration
  choices, fixed discharging duration, whole-hour starts, fixed heuristic and
  exact tie-breaking rules below are accepted and frozen for the 2025 final
  backtest. They are no longer open design questions. Earlier planning material
  describing these choices as open predates the decisions recorded here.
  - Explicit configuration supports validation and recording the chosen settings;
    it does not authorize selecting new settings from final-period outcomes.
    Remaining documentation work does not reopen these decisions.
- **Decisions and reasons:**
  - **Development/final separation:** use 2022-2024 as development history and
    reserve 2025 operating days for the final evaluation. Do not change model,
    feature, battery or trading policies in response to final-period outcomes. Its profitability must not guide further policy or model selection.
  - **Selected development result:** supply evaluation ID
    `f4eb7d9fb1464176a86a3294054d2178`, and follow its recorded tuning-run and
    candidate reference automatically. Do not independently supply another
    tuning ID or rerun tuning for the final period.
    - Recover its effective FeatureConfig, resolved estimator parameters and
      fitting-start boundary. Parameters mean estimator constructor settings,
      not a fitted estimator. The evaluation assessed the winning tuning
      candidate; it did not choose a different candidate.
  - **Source versions:** inherit the selected evaluation's recorded 2022-2024
    validation versions, then select current 2025 versions once at final-run
    preparation. Record partition IDs, validation version IDs and exact dataset
    paths for all selected sources.
    - Read those explicit files without substituting newer historical versions
      or rediscovering current references during daily fitting. This preserves
      the development history associated with the chosen settings and identifies
      the added final-period observations.
  - **Prepared observations:** use one region, inherited from the selected
    evaluation, and one prepared `observed_dataset` containing the original
    modelling observations, including region, settlement_date, rrp and
    total_demand. Reuse shared preparation to express timestamps in fixed NEM
    UTC+10 and derive interval_start as settlement_date minus five minutes.
    - Retain null measurements and their chronological positions. Do not use
      the two-column actual-price projection as the training dataset. Preparing
      observations does not require exporting another intermediate dataset.
  - **Decision time and availability:** at operating day D 00:00, assume actual
    observations with settlement dates <= D 00:00 are immediately available.
    Assume fitting, forecasting and scheduling are instantaneous at that
    simulated decision point, allowing charging to start at D 00:00.
    - These are explicit simulation assumptions, not measured publication or
      computation-delay guarantees. Recording a downloaded dataset version does
      not establish that exact source vintage's historical availability.
  - **Target population:** predict 288 five-minute RRP values together, covering
    interval starts D 00:00 through D 23:55 and settlement endings D 00:05
    through D+1 00:00. A block's end timestamp is included among its settlement
    endings; its start timestamp is not.
    - The first 2025 fit includes the interval 31 December 2024 [23:55, 00:00),
      ending at 1 January 2025 00:00. The final 2025 operating day includes the
      interval ending at 1 January 2026 00:00.
  - **Forecasting and daily fitting:** retain HistGradientBoostingRegressor and
    fixed-origin recursive multi-step forecasting. At each requested midnight,
    fit a fresh estimator on expanding eligible actual history, with the
    selected feature/model settings fixed throughout the run.
    - Use the fixed seed, disabled warm start and disabled internal early
      stopping inherited from development. Exclude unobserved fitting targets
      while retaining actual-history rows and permitted predictor NaNs; zero
      remains a legitimate price.
    - Within each rollout, earlier predictions may supply price lags and rolling
      features. Demand uses observed whole-day lags; calendar profiles remain
      frozen from actual history at the origin. Future actuals cannot enter
      forecast features, and predictions never become refitting observations.
    - The complete forecast is required for a schedule chosen at midnight.
      Actual-fed rolling one-step forecasts would require waiting and could not
      supply that full-day decision at the same origin.
  - **Three strategies:** use HGB forecasts plus the scheduler, previous-day
    seasonal-naive forecasts plus the same scheduler, and a fixed-time heuristic.
    - The baseline predicts the price ending at e using the actual price ending
      at e minus one day. All such reference times for the 288 targets are no
      later than the origin. Preserve missing baseline inputs without imputation.
    - Sharing the scheduler isolates differences in forecast inputs. The
      non-forecast heuristic supplies the separate simple business comparator.
  - **Fixed battery:** use usable capacity 2 MWh, maximum charging grid input
    power 1 MW, maximum discharging grid output power 1 MW, charging efficiency
    0.95, discharging efficiency 0.95 and wear cost AUD 10 per MWh actually
    delivered to the grid. Start and finish each operating day with zero stored
    energy; assume constant efficiencies and no loss while waiting.
    - The two power limits are measured at the grid connection; they are not
      four independently chosen powers. Conversion losses determine the
      corresponding changes in stored energy.
  - **Operating blocks:** allow one continuous charging block of 1, 2 or 3 hours,
    followed by one continuous two-hour discharging block, or deliberate idle.
    Both blocks must fit within the operating day. Starts are whole hours;
    charging may finish exactly when discharging begins.
    - Use constant power within each block, so each five-minute interval in that
      block carries an equal energy quantity. The scheduler chooses blocks,
      rather than independently choosing quantities for individual intervals.
  - **Duration-dependent feasible quantity:** for each duration combination,
    compute the largest feasible grid input E once, before comparing windows:

    $$
    E = \min\left(
        \frac{E^{\max}}{\eta_c},\;
        P_c^{\max}\Delta_c,\;
        \frac{P_d^{\max}\Delta_d}{\eta_c\eta_d}
    \right).
    $$

    - The bounds enforce storage capacity, charging power and discharging power,
      respectively. E is grid input, stored energy is $\eta_c E$, and delivered
      energy is $\eta_c\eta_d E$. A full discharge empties storage; conversion
      loss is not residual stored energy.
    - Actual grid-side powers are $E/\Delta_c$ and
      $\eta_c\eta_d E/\Delta_d$. They can be below their maximum limits.
      Different durations can move different quantities; do not use one common
      quantity across every charging-duration choice.
  - **Schedule selection:** enumerate permitted charge/discharge window pairs
    for every charging duration. Rank total predicted margin in AUD using the
    corresponding feasible quantity; choose the highest positive margin.

    $$
    \widehat M = \eta_c\eta_d E\,\overline{\hat p}_d
        - E\,\overline{\hat p}_c - c\eta_c\eta_d E.
    $$

    - Block prices are arithmetic means of their five-minute prices, consistent
      with constant power. Compare total dollars rather than margin per MWh.
    - Use full-precision margins. Exact ties prefer earliest charging start,
      then earliest discharging start, then shortest charging duration. Idle
      when the best assessable margin is zero or negative.
  - **Fixed heuristic:** charge 02:00-04:00 and discharge 18:00-20:00 every day,
    using the same battery and the feasible quantity for two-hour blocks.
    - It does not inspect forecasts to select windows or skip an anticipated
      loss. This makes it a predefined non-forecast strategy.
  - **Forecast missingness:** assess only pairs whose complete charging and
    discharging blocks have finite predictions. Keep original block durations
    and quantities; missing forecasts outside a candidate's blocks do not
    automatically exclude that candidate.
    - If no otherwise permitted pair is assessable because predictions are
      unavailable, mark the decision unavailable. If assessable pairs exist but
      none is profitable, deliberately idle. Missing predictions and choosing
      not to trade are different outcomes.
    - Never use target-day actual prices or their future missingness to filter
      candidate windows. The existing HGB engine still propagates fitting or
      nonfinite-prediction failures; this missing-input policy does not authorize
      swallowing execution errors and manufacturing a partial HGB forecast.
  - **Frozen-action scoring:** select windows and quantities before consulting
    target-day actuals. Substitute actual block-price means into the same margin
    formula to calculate realised charging cost, revenue, wear cost and margin.
    - Preserve realised losses. Do not change a schedule or retrospectively idle.
      If any required actual price in either selected block is absent, null or
      nonfinite, retain the decision with an unknown margin. Do not partially
      average, fill with zero or shorten the block. Missing actuals outside the
      selected blocks do not prevent scoring.
  - **Explicit result meaning:** use `trading_decision` and
    `realised_margin_status`, with the four allowed combinations documented
    below. Keep decision and financial-availability explanations separate and
    descriptive; include unavailable required-actual-price counts.
    - An idle margin is a known zero without requiring actual prices. An
      unavailable decision or unscorable trade is not zero. Preserve one daily
      result per origin and strategy, including unknown outcomes.
  - **Matched comparisons:** return a complete daily-trades table and a separate
    common-day comparison. Include a date in the primary comparison only when
    all three strategies have calculated margins or known zeros from idle.
    - Use identical dates for totals and differences, retaining excluded daily
      results and explanations separately. Calculated losses stay included.
      Report comparison coverage; no eligible dates does not mean zero errors
      or evidence of a zero-margin experiment.
    - This intentionally differs from the complete-day 2024 forecast-error
      comparison. Do not filter trading inputs by that evaluation's is_scored
      flag, or change its forecast-error contract incidentally.
  - **Simple implementation boundaries:** build the proposed
    `src/trading.py` around the existing modelling engine. Reuse
    run_walk_forward for origin-gated daily fits and recursive forecasts; do
    not duplicate its fitting/rollout loop.
    - A thin outer orchestrator loads inputs, generates forecasts, adds the
      previous-day baseline, calls the trading orchestrator and builds comparison
      tables. The trading orchestrator receives prediction_dataset and
      observed_dataset explicitly, with validation in separate helpers.
    - Generate forecasts before the trading stage, retaining a prediction table
      that can later be saved and reused. Each forecast remains origin-safe;
      batch execution does not reveal future observations to its fitted model.
    - The in-memory smoke result should expose predictions, daily trades,
      comparison, forecasting diagnostics and source records. Report total
      elapsed time through module logging and retain daily diagnostics; avoid
      one progress message per five-minute prediction. The caller configures
      handlers/levels. Distinguish simulated origins from real execution time.
  - **Optional saved execution:** keep `run_final_backtest` in memory by default.
    With `save_artifacts=True`, allocate a new final_2025 run and publish resolved
    settings, predictions, daily trades and a completion summary in that order.
    - Preserve earlier evidence on failure, propagate the exception and do not
      retry, resume or roll back. Use common-date totals only; zero comparison
      coverage yields null totals rather than a zero-profit claim.
- **Alternatives/deferred:**
  - Reject the common-quantity shortcut across different durations, choosing
    windows from future actual availability, and treating unknown outcomes as
    deliberate idle. Each would change the agreed physical or information model.
  - Defer rolling actual-fed forecasting, intraday refitting, demand forecasting,
    extra model families, automatic imputation, variable power within blocks,
    multiple daily cycles and detailed operational latency modelling.
  - Defer separate typed dataset exports, checksums, dataset-release registries
    and dedicated reproduction machinery. Recorded source versions and paths
    provide the agreed traceability for this scope.
  - Keep direct notebook/module calls in memory unless saving is requested.
    The configured trading entrypoint explicitly enables artifact saving, using
    the separate configuration binding below.
  - Do not add mandatory saved daily estimators, external experiment tracking or
    a callback framework merely to connect saved forecasts and trading.
- **Open questions:**
  - Complete formal interface documentation for the existing module's public
    signatures, returned table columns/dtypes and failure contracts. These are
    remaining documentation details, not undecided battery, timing, heuristic or
    tie policies.
  - The initial summary measures below are common-date totals and differences;
    additional annual reporting measures remain deferred. Entrypoint arguments
    and configuration are defined below. The current configured range selects
    all 365 operating days of 2025; a single-origin smoke run is an explicit
    configuration choice, not an unresolved trading-policy decision.
  - Permanent trading coverage is implemented in tests/test_trading/ and mapped
    in section 5. Execution evidence and limits are recorded there; temporary
    notebook checks remain separate from that suite.

## Feature walkthrough

```mermaid
flowchart TD
    A["Choose the frozen 2024 evaluation<br/>Recover feature/model settings and historical versions"]
    B["Load recorded 2022–2024 versions<br/>Select current 2025 versions once<br/>Prepare UTC+10 observations"]

    subgraph F["Generate 2025 forecasts — repeat for each midnight"]
        C["Select actual history through this origin"]
        D["Fit a fresh HGB estimator<br/>Keep the selected settings fixed"]
        E["Predict all 288 prices recursively<br/>Future actuals do not enter the forecast"]
        G["Construct previous-day baseline forecasts<br/>Use only history available at the origin"]
        H["Collect and save daily forecasts"]
        C --> D --> E --> G --> H
    end

    subgraph T["Run trading simulation — repeat for each day"]
        I["Read that day's saved forecasts"]
        J["Select HGB and baseline schedules<br/>Construct the fixed-time heuristic"]
        K["Freeze windows and quantities"]
        L["Use actual prices to score those actions"]
        I --> J --> K --> L
    end

    A --> B --> C
    H --> I
    L --> M["Compare realised outcomes<br/>Report common coverage and exclusions"]
```

## Trading decisions and realised-margin availability

- These result conventions are implemented in src/trading.py. The older
  exploratory notebook helpers still use their earlier status fields and values;
  its module-based smoke-test section uses the module contract.
- Keep the decision separate from whether its financial outcome can be established.

| `trading_decision` | `realised_margin_status` | Meaning | Realised margin |
|---|---|---|---|
| `trade` | `calculated` | Every required actual price in the frozen charging and discharging windows is finite. | Calculated value, including losses. |
| `idle` | `zero_from_idle` | Deliberately choose not to trade because no assessable pair has a positive predicted margin. | Zero; actual prices are not required. |
| `trade` | `missing_actual_prices` | A trade was selected, but at least one required actual price is absent, null or nonfinite. | Unknown, not zero or a partial estimate. |
| `unavailable` | `no_trading_decision` | Missing forecasts prevent assessment of any otherwise permitted charging/discharging pair. | Unknown, not deliberate idle. |

- During selection, consider only pairs with finite forecast prices throughout
  both blocks. Keep their original durations and quantities. Never use target-day
  actual values or their later availability to select or reject a candidate.
- After selection, use actual prices only to score the frozen actions. Missing
  actual prices outside the selected blocks do not prevent scoring. Do not
  retrospectively change a losing or unscorable trading decision.
- Preserve all requested days and all three strategies' results, with explanations
  for unavailable decisions and unknown margins.
- For the primary comparison, include a date only when HGB, previous-day baseline
  and fixed-time heuristic each have `realised_margin_status` equal to
  `calculated` or `zero_from_idle`. Use exactly those common dates for all three
  strategies. Preserve excluded results separately and report comparison coverage.
- This trading comparison rule does not change the complete-day forecast-error
  comparison used in the 2024 modelling evaluation.

## Optional run artifacts

- `run_final_backtest(..., save_artifacts=False)` preserves the in-memory return
  contract and creates no run directory. The flag must be a boolean.
- With saving enabled, resolve model_runs_directory against project_root and
  exclusively create `final_2025/<run-id>/`, using a new lowercase UUID hex ID.
  Create it after source loading/validation succeeds and before fitting begins.
  Existing executions are never overwritten or resumed.
- Preserve the existing returned tables/settings. Saved executions additionally
  return run_id, run_directory, artifact_paths (settings, predictions, daily_trades
  and summary Path values), and the published summary mapping.

| Publication order | Artifact | Content and meaning |
|---|---|---|
| 1, before forecasting | settings.json | Resolved execution intent/provenance; not completion. |
| 2, before trading | predictions.parquet | All generated HGB/baseline forecasts and later actuals; retain excluded/unscored rows. |
| 3, after scoring/comparison | daily-trades.parquet | The complete daily-trades table, including unknown margins, explanations and eligibility. |
| 4, last | summary.json | Common-date totals/coverage and completion of required artifact publication. |

- JSON uses schema version 1, strict finite numbers/JSON null, UTF-8 and explicit
  ISO timestamps. UTC lifecycle timestamps describe real execution; origins and
  fitting boundaries use fixed UTC+10. Tuples become arrays and dataclasses become
  mappings; unsupported objects are not converted to repr strings.
- settings.json uses the existing modelling common execution fields:
  schema_version, run_id, stage (`final_2025`), created_at, inherited label,
  region, validation_directory, fitting_start, origin_rule (`explicit`), origins,
  task, feature_config, predictor_columns and source_versions. Add evaluation_id,
  tuning_reference, resolved parameters, battery and policy.
  - Source paths retain the existing project-relative/absolute convention. Do
    not include a raw YAML dump or independently rediscover source selections.
- predictions.parquet uses the combined prediction schema from the modelling
  engine, including baseline_rrp and baseline_error. Its is_scored field remains
  an observed-target forecast-diagnostic flag, not trading eligibility.
- daily-trades.parquet preserves the comparison builder's typed table. Both
  Parquets use PyArrow, Snappy, no serialized index, float64 financial values,
  aware UTC+10 timestamps and preserved nulls. Daily nullable counts remain
  nullable; strings and comparison booleans retain their meanings.
- summary.json contains exactly schema_version, run_id, completed_at,
  evaluation_id, tuning_reference, comparison_status, n_origins_requested,
  n_origins_eligible, n_origins_excluded, total_realised_margin_aud,
  hgb_minus_baseline_aud and hgb_minus_heuristic_aud.
  - comparison_status is `compared` when common dates exist, otherwise
    `no_eligible_days`. Eligible plus excluded equals requested origins.
  - total_realised_margin_aud maps hgb, baseline and heuristic to their sums over
    exactly the common dates. Difference fields sum the corresponding daily
    differences over the same population. Preserve negative totals.
  - With no eligible dates, all three totals and both differences are JSON null.
    This is a normal completed execution, not an error or zero-profit result.
- Use the shared atomic JSON writer and create-only atomic byte writer. These
  publish individual files, not a multi-file transaction. Write summary.json only
  after preceding artifacts succeed; retain earlier files if later work fails.
  A failure after publication can leave that published file present. Do not
  delete evidence or claim rollback. The summary does not certify later logging
  or entrypoint finalization.
- The comparison table is reconstructible from daily trades. Do not add a
  separate comparison artifact, diagnostics files, saved estimators or per-row
  metadata merely for this publication step. Diagnostics remain in the return.

## Logging

- Use the module logger without handler setup, configuration reads or direct
  prints. The notebook or configured entrypoint must configure logging for INFO
  progress to be visible; existing notebook print-oriented descriptions may need
  a later refresh.
- Log selected evaluation/run identity, source counts, stage transitions, artifact
  publication and comparison coverage. Log the complete selected source list once
  at DEBUG. Reuse engine feature/model-setting and per-origin progress records
  rather than repeating those settings or emitting five-minute prediction logs.
- verbose controls detailed progress and engine logging. Start/input selection,
  coverage and final outcome records are independent of that switch; handler
  levels still control visibility.
- Emit one final outcome/elapsed-time record: INFO for completed runs, including
  zero comparison coverage, or ERROR for failures/interruption with the failing
  stage. Re-raise the original exception and leave traceback presentation to the
  caller. Final diagnostic-handler failures must not replace results/exceptions.
- Elapsed seconds measure this workflow call through its artifact writes. Keep
  duration in logging rather than adding a persisted duration field. Do not
  confuse simulated market origins with actual execution timestamps.

## Artifact/logging implementation verification

- Optional publication and module logging are implemented. Temporary checks used
  synthetic observations, controlled forecasting and real atomic JSON/Parquet
  writers; they did not load existing model-run artifacts or real 2025 data.
- Checks passed for in-memory compatibility, publication order, typed Parquet
  round trips, strict JSON, matched-date arithmetic, zero-coverage nulls and
  preservation of earlier executions. Injected stage/writer failures, including
  a failure after summary publication, preserved evidence and propagated errors.
- Logging checks passed for successful/no-coverage outcomes, failure stage and
  elapsed reporting, absence of direct prints and preservation of results/errors
  when the final diagnostic handler fails. Inherited label loading was checked
  through the real metadata readers with controlled source I/O.
- The existing shared-writer regression suite passed: 38 tests. At that milestone,
  no permanent trading test files were added and no real final backtest was
  executed. These temporary implementation checks are not independent validation
  or a permanent trading test suite.

## Configured trading entrypoint

- Binding: `entrypoint.trading.main(*, evaluation_id: str,
  project_root: Path | None = None) -> dict[str, object]`. Return the exact source
  result after the shared logging wrapper finishes.
- CLI usage:

  ```powershell
  python -m entrypoint.trading --evaluation-id f4eb7d9fb1464176a86a3294054d2178
  python -m entrypoint.trading D:\path\to\project --evaluation-id f4eb7d9fb1464176a86a3294054d2178
  ```

- The required evaluation ID is the only pipeline-setting CLI argument. Do not
  infer the latest run, accept a tuning ID independently, or override model,
  feature, battery or origin settings through other switches. Missing IDs and
  unknown arguments fail in argparse before configuration/logging execution.
  Imports and --help perform no configuration reads or pipeline execution.
- Select the module-relative repository root by default, independently of CWD.
  Resolve an explicit relative root against caller CWD. Load exactly that root's
  config.yml once; relative configured directories use the same selected root.
- Reuse root-level model_runs_directory and logging.directory/logging.level.
  Validate shared logging settings before log setup. Validate the stage binding
  and adapt arguments inside run_entrypoint_with_logging, using execution name
  `trading`; preparation failures therefore produce the normal error log.

| Required configuration | Binding |
|---|---|
| trading_backtest.validation_directory | Current 2025 validation-source directory; historical paths remain inherited. |
| trading_backtest.origins.first / last | Inclusive daily UTC+10 midnight bounds within 2025. The current [config.yml](../config.yml) selects `2025-01-01 00:00+10:00` through `2025-12-31 00:00+10:00` (365 origins). Equal bounds explicitly select a single smoke-test day. |
| trading_backtest.battery | All BatteryConfig fields explicitly: capacity_mwh, max_charge_power_mw, max_discharge_power_mw, charge_efficiency, discharge_efficiency, wear_cost_per_mwh. |
| trading_backtest.policy | All TradingPolicy fields explicitly: charge_durations, discharge_duration, start_step_minutes, heuristic_charge_start_hour, heuristic_charge_duration, heuristic_discharge_start_hour. |

- Require the stage keys and nested keys above exactly, with mapping sections
  and nonblank directory strings. Reject missing/unknown keys, including attempted
  feature/model overrides or a duplicate evaluation_id setting. Leave unrelated
  pipeline sections untouched.
- Convert the YAML charge_durations list to a tuple, preserving numeric values
  without coercion. Construct the records and leave physical checks to the source.
- `resolve_backtest_origins(first_origin, last_origin)` is the source's pure
  range adapter. It rejects invalid clocks, reversed bounds and years outside
  2025 before expanding the inclusive range. Equal bounds yield one day; the
  January-to-December full range yields 365 origins. No clipping or implicit
  annual fallback occurs.
- Log the configuration binding once; reuse source logs for resolved source,
  battery and model settings. Call run_final_backtest with the prepared origins,
  records, explicit evaluation ID, save_artifacts=True and verbose=True. This
  entrypoint always saves a fresh execution; direct source calls still default
  to in-memory operation.
- Preserve escaping exceptions. The shared wrapper owns console/file handlers,
  restoration and the single fatal traceback, including its established
  success/error/interruption finalization behavior. Zero comparison coverage
  remains a normal successful run.
- Do not add a second timer or print. The existing source elapsed-time log
  measures the workflow, excluding config loading and log finalization; it is
  not presented as total main() invocation time.

### Entrypoint implementation verification

- Temporary checks passed for default/relative/absolute root selection, exactly
  one selected configuration read, required/unknown nested keys, shared logging
  validation, list-to-tuple adaptation and exact argument/result forwarding.
- Pure range checks passed for equal bounds, the full 365-day range, reversed
  bounds, invalid years and invalid timezone/midnight inputs. Import and CLI
  checks verified help/missing-ID/unknown-option boundaries without config I/O.
- An integrated temporary-project check used real shared logging, trading and
  artifact writers with controlled source loading and forecasts. Successful,
  no-eligible-comparison and escaping-error cases finalized the expected log
  artifacts; logger restoration, original exception identity and one fatal
  traceback were verified.
- The existing utility and modelling-entrypoint regression tests passed: 82
  tests. At that milestone, no permanent test files were added and no working
  configuration or real 2025/model-run data was executed during verification.

## 5. How will we know it is correct?

Correctness means the simulated operator chooses actions from information
available at its midnight decision point, moves a physically feasible quantity,
and keeps those actions fixed when actual prices arrive. The tests must show
that missing forecasts restrict candidate windows without revealing future
actuals, that unknown outcomes remain different from deliberate idle, and that
comparisons use exactly the same dates for all three strategies. Saved files
must agree with returned results and preserve the evidence available before a
failure. Correctness does not require HGB to be profitable or beat a comparator.

- All 30 families below have permanent tests in tests/test_trading/. A family
  contains focused or parameterized cases with separate expected outcomes; it
  is not a Cartesian product of every input. Execution evidence is recorded
  separately below.
- Derive expectations from accepted decisions and small independent examples.
  Inspect production interfaces to arrange calls, not to copy their calculations
  into expected results. Diagnose implementation paths only when a contract
  discrepancy needs investigation.
- Use pytest with short behavioral test docstrings and explicit Arrange/Act/Assert
  comments for non-trivial tests. Capture independent snapshots when observing
  mutable inputs or orchestration events.
- P1 covers the core physical, information, state, publication and comparison
  contracts. Use P2 for supplementary external-path or representation variants.
  Avoid exact generated IDs, wall-clock durations, full diagnostic messages,
  incidental indexes or private helper arrangements.
- Reuse the [modelling suite](../tests/test_model_development/) for estimator,
  feature and recursive-state internals and the
  [shared-writer suite](../tests/test_utils/test_file_utils.py) for the atomic
  algorithm. Trading tests verify their use at public boundaries, without
  duplicating those algorithms. Detailed generic logging restoration/finalization
  fault coverage remains shared-suite work.

### Test organization

```text
tests/test_trading/
|-- __init__.py
|-- conftest.py
|-- unit/
|   |-- __init__.py
|   |-- test_configuration.py
|   |-- test_selection.py
|   |-- test_scoring.py
|   |-- test_comparison.py
|   |-- test_orchestration.py
|   `-- test_entrypoint.py
|-- component/
|   |-- __init__.py
|   |-- test_datasets.py
|   |-- test_artifacts.py
|   `-- test_logging.py
`-- integration/
    |-- __init__.py
    |-- test_trading_engine.py
    `-- test_trading_pipeline.py
```

- Package markers are empty and prevent these basenames colliding with other
  suites under the existing collection mode. Do not change pytest configuration
  to solve that collision.
- conftest.py supplies fresh factories and an autouse guard rejecting live HTTP.
  No fixture reads the working config, ignored datasets, saved model runs or
  production logging directories.
- Run the trading suite or repository regressions from the repository root:

  ```powershell
  python -B -m pytest tests/test_trading -p no:cacheprovider -q
  python -B -m pytest tests -p no:cacheprovider -q
  ```

### Independent fixtures and hand-checkable examples

- **Price-day factory:** construct settlement endings with ordinary datetime
  arithmetic, including the following midnight. Allow explicit prices, absent
  rows, nulls, nonfinite values, unsorted rows and malformed-key variants. Keep
  actuals separate from forecasts. Do not call production grid/selection helpers
  to obtain expected timestamps or margins.
- **Publication factory:** independently write the five-column typed Parquets,
  provenance and current references. Support historical roots different from the
  2024/2025 roots, recorded versions, newer current versions, orphan files and
  corrupt/missing artifacts. Successful complete-loader fixtures provide all 48
  monthly partitions on a continuous 2022-2025 grid; failure cases may arrange
  only what is needed to reach their intended boundary.
- **Evaluation factory:** independently write schema-1 evaluation settings and
  completion metadata, including resolved model/features and the 36 historical
  source records. No production serializer creates these fixtures. Allow missing,
  incomplete and contradictory records; a parent tuning directory need not exist.
- **Temporary-project factory:** write fresh YAML beneath tmp_path with isolated
  validation, model-run and log directories. Support explicit root overrides and
  malformed settings without reading or copying the working configuration.
- **Forecast-result factory:** arrange deterministic 288-row forecasts and
  diagnostics at the engine boundary for filesystem/workflow tests. Derive
  expected previous-day values independently from the explicit source fixtures;
  do not use production baseline or scoring functions to manufacture expectations.
- **Daily-result factory:** independently arrange frozen decision/outcome records
  for comparison arithmetic, including calculated, idle, unavailable and unknown
  margins. Snapshot preservation baselines after fixture arrangement so adding a
  deliberately newer source is not mistaken for mutation by the tested workflow.
- **Small real-engine fixture:** five synthetic days beginning 29 December 2024
  at interval start 00:00, with finite explicit price/demand patterns. Use minimal
  hour/lag-one features, two boosting iterations and fixed fresh-fit controls.
  Origins 1/2 January 2025 have 864/1,152 actual-history rows and 576 target rows
  in total. This deliberately small composition fixture is not a claim that the
  production final run uses less than its recorded three-year initial history.

**Example P: feasible quantities and one profitable day**

- With the accepted battery, charging-duration inputs are 1 MWh for one hour,
  2 MWh for two hours and `2 / 0.95` MWh for three hours. Delivered quantities are
  0.9025, 1.805 and 1.9 MWh respectively; do not assume both operating powers
  equal their limits.
- Give every interval price 70, except intervals starting 02:00-04:00 at 50 and
  18:00-20:00 at 100. With hourly starts, the winning default pair charges
  02:00-04:00 and discharges 18:00-20:00. Input is 2 MWh, output is 1.805 MWh,
  charging cost is 100, revenue is 180.5, wear is 18.05 and margin is 62.45 AUD.
- The charge block uses settlement endings 02:05 through 04:00, not 02:00.
  Use explicit independent arithmetic for variations and suitable floating-point
  tolerances rather than display rounding.

**Example M: common-day comparison**

The following are invented financial outcomes for comparison tests, not observed
2025 results. Each day retains one row for each strategy.

| Day | HGB | Baseline | Heuristic | Primary comparison |
|---|---|---|---|---|
| A | Calculated 50 | Calculated 30 | Calculated -10 | Include all three. |
| B | Trade with missing actual prices; margin unknown | Calculated 20 | Calculated 5 | Exclude all three from the primary comparison; preserve their individual rows. |
| C | Idle; known zero | Calculated -5 | Calculated -10 | Include all three. |

- Expected complete table: nine rows. Expected common dates: A and C only.
- Common-date totals are HGB 50, baseline 25 and heuristic -20 AUD. HGB-minus-
  baseline differences are 20 and 5; HGB-minus-heuristic differences are 60 and
  10. Total differences are 25 and 70 AUD.

### Unit matrix

Assessment/calculation tests use small in-memory tables. Orchestration tests
replace external boundaries and record immutable event snapshots; they assert
required ordering and information flow, not total internal helper-call counts.

| ID/title | Level/target | Category | Preconditions/fixtures | Steps | Test data | Expected result | Priority |
|---|---|---|---|---|---|---|---|
| U01 Validate battery records | Unit: unit/test_configuration.py; BatteryConfig, validate_backtest_inputs | Defaults / physical limits / preservation | Fresh accepted records and valid origins/policy; snapshot inputs. | Check defaults/immutability, then vary one battery setting per case. | Capacity/powers zero or negative; efficiencies zero or above one; negative wear; booleans, numeric text and nonfinite values. | Accepted defaults retain the specified units/values; records cannot be silently mutated. Invalid settings are rejected without changing caller state; no file access occurs. | P1 |
| U02 Validate operating policy | Unit: unit/test_configuration.py; TradingPolicy, validate_backtest_inputs | Durations / alignment / heuristic | Valid battery and fixed UTC+10 origin. | Validate independent policy variants. | Empty/repeated charging choices; nonpositive or off-grid durations; invalid start step; heuristic duration outside choices; overlapping or cross-midnight heuristic; valid five-minute fractional-hour duration. | Reject invalid policies. Valid blocks have whole five-minute populations and permitted aligned starts, with ordered within-day heuristic windows; touching charge/discharge boundaries are permitted. | P1 |
| U03 Resolve decision origins | Unit: unit/test_configuration.py; resolve_backtest_origins, validate_backtest_inputs | Calendar / clock / range | Explicit timestamp strings/Timestamps; no source files. | Expand range bounds and validate explicit origin sequences independently. | Equal 1 January 2025 bounds; 1 January-31 December; explicit 1/4 January; empty/repeated/reversed origins; naive, wrong-offset, non-midnight and out-of-2025 range bounds. | Equal bounds yield one origin; full range yields 365 with inclusive endpoints. Explicit lower-level origins may be nonconsecutive. Invalid schedules/range clocks fail without clipping or an implicit annual run; inputs remain unchanged. | P1 |
| U04 Compute feasible grid input | Unit: unit/test_selection.py; compute_feasible_energy | Independent arithmetic / units | Explicit battery/duration cases; no production calculation in expectations. | Calculate each binding case and the accepted duration choices; derive powers independently. | Capacity 0.95 MWh with three-hour charge; capacity 20 MWh with one-hour charge; capacity 20 and discharge limit 0.45125 MW with three-hour charge/two-hour discharge; otherwise accepted efficiencies/powers. Also example P. | The three isolated cases each bind at 1 MWh. Default choices give 1, 2 and 2/0.95 MWh; output/storage/power calculations obey their distinct limits. Invalid settings/durations cannot yield a usable quantity. | P1 |
| U05 Retrieve forecasts and actuals | Unit: unit/test_orchestration.py; get_predictions, get_actual_prices | Population / boundaries / preservation | Independent combined predictions and prepared observations; multiple origins and extra actual/diagnostic columns. | Extract one origin and its actual-price day; alter source is_scored/actual values and mutate returned copies. | Origin ending, first target 00:05, final next-midnight ending, later row, null price, unsorted actuals and an absent requested origin. | Forecast extraction returns separate narrow HGB/baseline tables without filtering on actuals/is_scored. Actual extraction returns sorted endings in (origin, next midnight], retaining nulls and leaving absent rows absent. No source mutation or shared returned price table; empty selections stay empty. | P1 |
| U06 Select the best feasible trade | Unit: unit/test_selection.py; select_schedule | Optimization / block population | Example P and explicit boundary-day variants; precomputed duration quantities. | Select using forecasts only; hand-check all relevant competing pairs, quantities and accounting. | Three charging durations; hourly starts; adjacent blocks; discharge ending at next midnight; December/January boundary. | Example P selects the specified two-hour pair with margin 62.45. Other winners maximize positive total dollars under ordered within-day blocks; constant interval quantities and ending-label membership remain correct. | P1 |
| U07 Resolve ties and deliberate idle | Unit: unit/test_selection.py; select_schedule | Ranking / precision / price signs | Independent equal/barely different opportunities; small valid policy/battery variants. | Compare exact ties, a small full-precision improvement and nonpositive opportunities. | Equal cheap blocks at 02:00/06:00; equal discharge opportunities; capacity-bound three/four-hour ties; a later block improved below display precision; flat 100; zero prices with zero wear; flat -100. | Exact ties use earliest charge, earliest discharge, shortest charge. A genuinely higher unrounded margin wins. Nonpositive best assessable margins idle with known zero; flat negative prices can yield a positive trade rather than being classified invalid. | P1 |
| U08 Restrict candidates by forecast availability | Unit: unit/test_selection.py; select_schedule | Missingness / availability states | Example P plus independent sparse forecast windows; no actual-price input. | Remove rows or insert null/nonfinite forecast prices at specified locations. | Missing 00:05 outside the best blocks; missing 02:05 within the best charge; all prices unavailable; one finite charge block but no finite permitted discharge pair; finite unprofitable pairs. | Outside gaps retain the 62.45 winner. Missing 02:05 excludes that block; in example P the remaining 03:00-05:00 charge yields 42.45. No assessable pair is unavailable; assessable nonpositive pairs idle. Never shorten a block or average only available forecasts. | P1 |
| U09 Reject ambiguous price/schedule structure | Unit: unit/test_selection.py; validate_schedule_inputs, validate_scoring_inputs | Invalid structure / physical consistency | Valid independent narrow price tables and frozen trade records; snapshots. | Change one key/schema/value or frozen quantity/window per case. | Identical/conflicting duplicate endings; naive/null/off-grid/out-of-day keys; extra/missing columns; text/boolean prices; incomplete/inconsistent energy maps; reversed windows; nonpositive output or inconsistent losses/wear. | Reject structural/physical inconsistencies before returning a trade or calculated margin, without silently deduplicating, coercing or mutating inputs. Null/nonfinite price availability follows U08/U11 rather than a fabricated zero price. | P1 |
| U10 Construct the fixed heuristic | Unit: unit/test_selection.py; select_fixed_schedule | Predefined comparator / forecast independence | Accepted battery/policy and independently checked duration map. | Construct the heuristic without supplying forecasts; inspect windows and quantities. | Default policy, including days when forecast-driven strategies would idle; valid fractional-hour generic policy variant. | Default windows are 02:00-04:00 and 18:00-20:00, with 2 MWh input and 1.805 MWh output. Predicted financial fields remain unknown; no forecast-driven idle/filter is introduced. Window endings stay on the five-minute grid. | P1 |
| U11 Score frozen actions | Unit: unit/test_scoring.py; score_schedule | Realised arithmetic / missing actuals / no hindsight | Independently arranged example-P trade, idle and unavailable decisions; separate actuals. | Substitute actual prices while preserving selected windows/quantities; vary required actual availability. | Matching P actuals; flat 100; flat -100; absent/null/nonfinite required actual; missing actual outside both blocks; no actuals for idle. | Matching margin is 62.45; flat 100 retains loss -37.55 and flat -100 yields 1.45 for the frozen two-hour cycle. Required gaps yield missing_actual_prices and the count, outside gaps do not. Idle is zero_from_idle; unavailable is no_trading_decision with unknown margin/count. No reoptimization or caller mutation. | P1 |
| U12 Build matched comparisons | Unit: unit/test_comparison.py; build_trading_comparison | States / arithmetic / typed results | Example M and independently arranged empty/unknown variants. | Flatten results, compare eligible dates, then exercise contradictory/repeated/incomplete records. | A/B/C; all dates excluded; empty input; missing strategy; duplicate origin; invalid decision/status combination; numeric value for an unknown margin. | Nine rows and two comparison dates in M, with the documented totals/differences. Keep idle zeros, unknown nulls, separate explanations, aware clocks, float64 finances and nullable counts. Empty comparison retains its defined columns. Reject contradictory records without silently dropping strategies. | P1 |
| U13 Coordinate trading without look-ahead | Unit: unit/test_orchestration.py; run_trading_backtest | Ordering / information boundary / failures | Controlled retrieval/selection/scoring boundaries with independent event snapshots. | Run consecutive and nonconsecutive origins; inject a boundary failure. | Fixed battery/policy/forecasts; full observed_dataset containing later actuals; first/second-day outcomes. | Every day's three schedules are frozen before actual retrieval/scoring. Selectors receive forecast-only tables. Explicit datasets/settings are forwarded, all strategies/origins retained, and failure propagates without processing later work or altering earlier decisions. | P1 |
| U14 Compose forecasts and baseline | Unit: unit/test_orchestration.py; generate_backtest_predictions | Engine delegation / temporal lookup | Controlled engine result with independently specified target identities and source history. | Generate and inspect settings forwarding, baseline references, missing inputs and propagated engine failures. | First reference D-1 00:05, last D 00:00; missing previous-day price with observed target; missing target with available forecasts; false is_scored flags. | Reuse the existing engine with fixed settings/origins. Baseline uses actuals exactly one day earlier and never after origin; missing baseline stays null independently of HGB/target availability. Retain all forecasts and diagnostics without trading/whole-day filtering; failures remain failures. | P1 |
| U15 Coordinate the final workflow | Unit: unit/test_orchestration.py; run_final_backtest | Modes / validation / composition / failure | Controlled loading, forecasting, trading and publication boundaries; immutable snapshots. | Run in-memory/saved modes, invalid schedules/flag and injected stage failures. | Default save_artifacts false; explicit true; non-boolean flag; wrong-year origin; normal zero-comparison result. | Validate before source access. Default mode allocates/writes no artifacts and retains in-memory result fields. Saved mode delegates agreed publication stages. Preserve parameters, source records, diagnostics and result tables; propagate failures and stop later work without a fallback run. | P1 |

### Filesystem-component matrix

Use real temporary metadata/Parquet files and real preparation where required.
Inject access failures at a specific read/write boundary instead of relying on
Windows permission tricks. Detailed atomic replacement/cleanup algorithms remain
covered by the shared writer suite.

| ID/title | Level/target | Category | Preconditions/fixtures | Steps | Test data | Expected result | Priority |
|---|---|---|---|---|---|---|---|
| C01 Load pinned history and current 2025 once | Component: component/test_datasets.py; load_backtest_inputs | Files / source selection / provenance | Independent completed evaluation plus full publications; snapshot after arranging newer versions. | Load, change historical current references, observe 2025 reference capture and inspect returned observations/settings. | Recorded 2022-2023 root different from 2024/2025 roots; recorded V1 with current V2; invalid orphan Parquet; project-relative and external paths. | Read the recorded 36 historical files without substitution and capture all twelve current 2025 selections once. Sources, inherited label/features/parameters and prepared UTC+10 data agree; all actual rows/nulls remain. Inputs and old publications are unchanged. External-path variants are P2. | P1 |
| C02 Fail inconsistent selected inputs | Component: component/test_datasets.py; load_backtest_inputs | Metadata / access / data-quality failures | Independent evaluation/publication variants; targeted read-failure injection. | Load each malformed, unfinished or inconsistent selection; arrange a valid completion without a retained parent tuning directory. | Missing/bad settings or summary; unsupported schema; mismatched run/tuning/source identity; missing/corrupt selected Parquet/provenance; wrong region/period/schema or irregular prepared grid; injected OSError. | Valid self-contained evaluation metadata does not require parent tuning files. Invalid/unreadable selected inputs fail contextually and propagate rather than disappearing, falling back to current history, creating a final execution or fitting. | P1 |
| C03 Round-trip saved evidence | Component: component/test_artifacts.py; saved run_final_backtest | Serialization / types / returned-persisted agreement | Real writers, independent expected field sets and controlled forecast boundary. | Save, read strict JSON/Parquet independently and compare with returned results/provenance. | Fractional/negative prices, null outcomes, nullable counts, UTC lifecycle and UTC+10 market clocks; tuple/dataclass settings. | Exactly four agreed artifacts; schema-1 JSON has supported native values/nulls and correct identities. Parquets retain rows, values, float64 finances, aware clocks, nullable counts, strings/booleans, Snappy and no serialized index. is_scored is not reinterpreted as trading eligibility. | P1 |
| C04 Publish evidence in contractual order | Component: component/test_artifacts.py; saved run_final_backtest | Ordering / injected failures / preservation | Real temporary run directories/writers; controlled forecasting; preservation baselines. | Observe stage/file visibility, fail each stage/writer before publication, and inject a failure after final-summary publication; run a second execution. | Settings, forecast, predictions, trading/comparison, daily-trades and summary failures; distinct run IDs. | Settings precede forecasting, predictions precede trading, daily trades precede summary. Errors propagate and earlier files survive without rollback/retry. Before-summary failures leave no premature summary; after-publication failure may leave it present. Fresh executions preserve earlier run bytes. | P1 |
| C05 Report execution without owning handlers | Component: component/test_logging.py; trading module logs | Logging / elapsed scope / diagnostics | Capture records with temporary caller-owned handlers; in-memory and saved boundary-controlled runs. | Exercise verbose modes, normal/no-coverage completion, exceptions/interruption and a failing final diagnostic handler. | INFO/DEBUG selection records; known simulated origins; failed stages; final elapsed seconds. | No direct prints or handler setup. Source list is DEBUG once, progress follows the logging contract, and one final INFO completion or ERROR failure/interruption record carries elapsed scope/stage. Final diagnostics cannot replace an existing result/error. Assert semantic records, not exact wording or time. | P1 |

### Entrypoint matrix

Keep generic YAML parsing and logger internals outside this matrix. These families
check the trading binding and where preparation occurs relative to shared logging.

| ID/title | Level/target | Category | Preconditions/fixtures | Steps | Test data | Expected result | Priority |
|---|---|---|---|---|---|---|---|
| E01 Select one project configuration | Unit: unit/test_entrypoint.py; entrypoint.trading.main | Root / paths / single read | Controlled loader/wrapper/source and temporary roots/CWD. | Invoke default, relative and absolute overrides; inspect selected config/path arguments. | Module-relative root; explicit project root; missing selected config; relative/absolute validation, model-run and logging directories. | Read exactly selected root/config.yml once without fallback or executing the working binding. Relative paths use that root. Load failures precede setup and propagate; prepared source arguments use the intended project. | P1 |
| E02 Adapt explicit trading settings | Unit: unit/test_entrypoint.py; entrypoint.trading.main | Configuration / representation / mandatory saving | Fresh YAML-shaped mappings and controlled source boundary. | Vary nested shapes/keys, inspect prepared records/range and exercise a source domain rejection. | Required battery/policy fields; charge_durations list; missing/unknown keys, duplicate evaluation_id or model override, numeric text/booleans, invalid directories. | Convert the list to a tuple without numeric coercion or silently using missing defaults. Forward the explicit evaluation ID and configured records, save_artifacts=True and verbose=True. Reject invalid bindings; source owns domain validation and inherited model settings. | P1 |
| E03 Preserve execution/logging semantics | Unit: unit/test_entrypoint.py; entrypoint.trading.main | Wrapper boundary / result / exception | Controlled wrapper and source plus independent sentinel result/errors. | Trigger shared-logging and pipeline failures at their proper boundaries; return a normal no-eligible result. | Invalid logging directory/level; stage preparation failure; source/loader/wrapper exception; no_eligible_days. | Shared logging errors precede setup; stage/source work is inside the wrapper. Return the exact result and preserve escaping exceptions. Log the binding once without another timer/print or duplicated fatal traceback; normal zero comparison coverage is not an execution error. | P1 |
| E04 Enforce CLI and import boundaries | Unit: unit/test_entrypoint.py; entrypoint.trading module/CLI | Import safety / argument parsing | Guard config, logging setup and pipeline calls; controlled argv/main. | Import/reload, request help and parse supported/unsupported invocations. | Optional positional root; required --evaluation-id; missing ID; unknown switches or attempted model/origin overrides. | Import/help starts no configuration/logging/backtest. Only documented CLI arguments reach main; parsing failures precede pipeline I/O. The full explicit evaluation ID is forwarded without latest-run inference. | P1 |

### Integration matrix

- **I01-I02:** real HGB fitting/recursive forecasting on the small synthetic
  history, composed with real trading helpers. Do not duplicate the modelling
  suite's internal feature/estimator matrix or require particular learned prices.
- **I03-I06:** real temporary publications, evaluation metadata, preparation,
  entrypoint/config/logging, trading and writers. Replace only the expensive
  run_walk_forward boundary with deterministic full-day forecasts. Full source
  fixtures remain independent; no working project data/configuration is used.
- These two shapes deliberately split model composition from full filesystem
  execution. They do not claim that the four-year real-model entrypoint path has
  been executed. Use the same fixed forecast rule per scenario, not final-price
  outcomes to select dates or improve a strategy's decisions.

| ID/title | Level/target | Category | Preconditions/fixtures | Steps | Test data | Expected result | Priority |
|---|---|---|---|---|---|---|---|
| I01 Compose two real daily fits and trading | Integration: integration/test_trading_engine.py; generate_backtest_predictions and trading/comparison helpers | Real model / temporal population / composition | Small real-engine fixture; accepted battery/policy; snapshots. | Forecast two consecutive origins, then select, score and compare all strategies with real helpers. | 1/2 January 2025; five synthetic days; minimal features and two boosting iterations. | 576 finite HGB forecasts aligned from first origin+5 minutes through 3 January midnight; actual-history counts 864/1,152. Baselines use eligible previous-day observations; six daily strategy rows and two common dates with complete data. No particular learned price, profitability or superiority is required; inputs remain unchanged. | P1 |
| I02 Keep future outcomes out of decisions | Integration: integration/test_trading_engine.py; real forecasting plus selection/scoring | Leakage regression / frozen actions | Two independent small histories identical through first origin; fixed seed/settings. | Change later actual prices/null masks in the second history, forecast and trade, then compare first-origin predictions/actions and scoring. | Same history through midnight; changed target-day RRP/demand and required actual-price availability afterward. | First-origin forecasts and selected windows/quantities agree despite changed future outcomes. Realised values/availability may change. Later fits may use newly available actuals; do not require every later numerical prediction to differ. No actual-fed recursive input or hindsight reselection appears. | P1 |
| I03 Execute the configured saved workflow | Integration: integration/test_trading_pipeline.py; real main and full filesystem collaborators | End-to-end binding / provenance / artifacts | Independent full 2022-2025 publications, completed evaluation and temporary YAML; deterministic engine result. | Run one configured origin, read returned/saved evidence and finalized log; compare preservation baselines. | Recorded historical V1 despite newer current versions; current 2025 selection; example-P prices on previous/target day and HGB forecasts; explicit evaluation ID. | Correct inherited settings/versions and once-captured 2025 sources reach the run. Three strategy rows, eligible comparison, four correctly ordered artifacts and a success log agree with returned values. Effective settings are explicit; earlier publications/runs and caller logging remain intact. | P1 |
| I04 Complete normally without comparable days | Integration: integration/test_trading_pipeline.py; real main with missing outcomes | Availability / unknowns / normal completion | Full temporary source/configuration setup; finite deterministic HGB forecasts and explicit missing actual/baseline variants. | Run, inspect all decisions/outcomes, persisted tables, summary and success log. | Example-P forecasts; either all previous-day prices null so baseline has no assessable pair, or required target-block actuals null with forecasts available; no date with three known outcomes. | Retain all forecasts and strategy rows with the correct independent availability states. Common comparison is empty; no_eligible_days summary has null totals/differences and correct coverage. Idle remains known zero; unavailable/unknown outcomes are not imputed zeros. Execution succeeds. | P1 |
| I05 Preserve integrated source/forecast failure | Integration: integration/test_trading_pipeline.py; real main and shared logging | Escaping error / stage ordering | Full temporary setup and explicit targeted source-read or engine failure; old-run baseline. | Invoke main with one injected failure and inspect files/log outcome. | Failure loading a selected source; failure forecasting after settings publication. | Original exception propagates. Loading failure creates no final run; forecasting failure retains settings without later artifacts. Old evidence is unchanged, no later stage runs, and an error log contains one fatal traceback with caller logging restored. | P1 |
| I06 Preserve evidence on final publication failure | Integration: integration/test_trading_pipeline.py; real main and artifact writers | Finalization / preservation | Same independent setup; only final-summary publication fails before replacement. | Invoke main, then read the retained evidence and finalized error log. | Complete generated forecasts and calculated daily outcomes; injected summary-write error; previous successful run. | Settings, predictions and daily trades remain readable; no premature summary exists for this pre-publication failure. Preserve the earlier successful run, propagate the original exception and finalize an error log. Post-publication behavior is separately covered by C04. | P1 |

### Verification status and interpretation limits

- The directory tree and all 30 matrix families above are implemented, with
  213 parameterized cases across unit, component and integration tests.
- Executed on 2026-12-03: the complete trading suite passed, 213 cases in
  169.47 seconds. This includes 160 unit/entrypoint, 45 component and eight
  integration cases. All 30 matrix IDs, Python syntax, behavioral docstrings
  and empty package markers were also checked.
- The combined repository run passed all 714 existing regression cases. Its
  only failure was a new test's error-wording assertion ("columns" versus
  DuckDB's "column"), not a production failure. After correcting that assertion,
  the affected 20 checks and the complete trading suite passed.
- Verification used the existing Conda interpreter with bytecode and pytest
  cache writes disabled, isolated temporary pytest directories and bounded
  native threads for real-model checks. Fixtures used synthetic observations,
  independent metadata and real temporary Parquets; live HTTP was blocked.
  No working configuration, ignored datasets, existing model runs or real 2025
  backtest was executed. Production code and existing tests were unchanged.
- Implementation and these executed checks were AI-assisted; they are not an
  independent review or evidence of final-period trading performance.
- Earlier temporary implementation checks are recorded in
  [artifact/logging verification](#artifactlogging-implementation-verification)
  and [entrypoint verification](#entrypoint-implementation-verification). The
  reported 38 shared-writer tests and 82 utility/modelling-entrypoint tests are
  earlier regression evidence, not passing cases from this trading matrix. Their
  populations overlap; do not add the counts or relabel them as trading coverage.
- Direct helper/record misuse should verify rejection and unchanged state unless
  the public contract specifies an exception type. Injected boundary exceptions
  should propagate as contracted. Do not invent stronger rollback, file-absence,
  retention, concurrency or logging-finalization guarantees.
- No test should require a model score/profit threshold, use observed final-period
  performance to set expectations or contact AEMO. No live final backtest is part
  of the automated suite. Unexpected production/contract disagreement
  should be reported rather than weakening the independent expectation.
