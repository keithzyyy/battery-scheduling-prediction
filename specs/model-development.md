# Model development specification

Status: Draft
Last updated: 2026-11-20

## Decision memo

- **Goal:** Develop electricity-price forecasts and assess their predictive
  performance through forecast backtests on development data. Optionally
  simulate the resulting battery trades during development to connect prediction
  quality to the project's business objective. Use the shared terminology in the
  [forecasting glossary](../docs/forecasting-glossary.md) and the broader scope in
  the [project reference](../docs/project-reference.md).
- **Decisions and reasons:**
  - Reserve operating days **1 January–31 December 2025** for final historical
    evaluation, including the **final trading backtest**. Its outcomes must not
    guide model or strategy selection; final forecast diagnostics may accompany
    financial results without being used for retuning.
  - Use history before 2025 for development. **2022–2024 is the candidate
    development period**, not a commitment to use all of it. The actual start
    date and internal training/validation splits remain open.
  - Adopt **D 00:00 as the forecast origin and input cutoff** for operating day D.
    - Use actual observations with **settlement dates ≤ D 00:00**, including
      the observation for **[D−1 23:55, D 00:00)**.
    - Assume observations are immediately available at their interval endings.
      The settlement date labels the interval; it does not establish actual
      publication timing.
    - Treat prediction generation and schedule selection as **instantaneous at
      D 00:00**, so actions can cover the full operating day. Computation delays
      are outside this simulation assumption; this is not a measured
      publication-delay or runtime guarantee.
  - Predict **288 five-minute RRP values** for **operating day D, from D 00:00
    to D+1 00:00**. Their **settlement dates run from D 00:05 through D+1 00:00**.
    Use fixed NEM market time, **UTC+10**, without daylight saving.
  - Preserve the interval-ending `settlement_date` and derive
    `interval_start = settlement_date - 5 minutes`. Assign operating days and
    period boundaries using that interpretation. UTC+10 conversion and interval
    start creation are data transformations; they do not require another saved
    intermediate dataset.
  - Distinguish the **modelling experiment** from the complete frozen
    forecasting-and-trading procedure. Forecast backtests assess prediction
    errors; trading backtests assess realised financial outcomes. Development
    results may inform choices, while the 2025 evaluation uses the frozen rules.
- **Alternatives/deferred:**
  - Development trading backtests are optional. Numerical battery settings,
    operating-block durations, permitted starts, tie rules and trading baselines
    can wait until before the first trading comparison that needs them, whether
    during development or on the final period.
  - Refitting policy is a technical modelling choice, separate from daily
    forecasting. Settle it before the forecast backtests that depend on it.
  - Defer downstream dataset exports, including a separate typed final-test
    dataset. A reusable transformation module under `src` is an implementation
    option, not an agreed interface or a requirement to build another layer.
  - Defer feature design, model algorithm and prediction-construction strategy
    until development work establishes their requirements. No direct, recursive
    or multi-output forecasting strategy is selected here.
- **Open questions:**
  - Actual development start, required history and internal chronological folds.
  - Training-window and fitting/refitting policies, including eligibility of
    already-observed final-period history under the eventual frozen procedure.
  - Missing-data treatment, eligible forecast days and matched comparison
    coverage. Published typed rows are not automatically usable model examples.
  - Precise forecasting baselines, metrics and selection criteria; whether to
    include development trading backtests and how to assess them.
  - How selected source dataset versions and split rules will be recorded for
    reproducible experiments, without requiring additional dataset exports.

## Feature walkthrough

[Explain the overall process in a short, coherent narrative.]

[Include a small flow diagram (e.g. inline mermaid `.mmd` diagrams) when it clarifies sequence, state or branching.
Use interactive HTML only when interaction materially improves understanding.]

**Worked example:** [Follow concrete inputs through the process to its outputs.]

**Failure variation:** [Show how a relevant failure changes the outcome.]

Before implementation, this walkthrough describes intended behavior.
After implementation, check that it matches the implemented behavior.
Detailed rules belong in the numbered sections below.

## 1. What are we building?

[Describe the problem, intended user and value.]

[State what successful completion demonstrates.]

## 2. What do the inputs, outputs and states mean?

[Define the relevant inputs, outputs, artifacts, identifiers and lifecycle states.]

[For data features, clarify grain, keys, units, timestamps, missing values
and provenance where applicable.]

[Define terms before using them in behavioral requirements.]

## 3. What behavior is required?

[Describe public interfaces using declaration stubs and concise behavioral
docstrings, without implementation bodies.]

For each interface, specify:
- Accepted inputs and returned results.
- Observable side effects and preservation guarantees.
- Failure conditions and exception behavior.
- Required ordering or state transitions.

[Describe responsibility boundaries and interactions between components.]

[Keep requirements independent of private helpers or incidental algorithms.]

## 4. What are we deliberately not building?

[List exclusions and deferred extensions that keep this feature bounded.]

## 5. How will we know it is correct?

[Derive expected results from the contract above.]

### Test organization and fixtures

[Document test locations, commands and necessary fixture responsibilities.]

[Specify which collaborators remain real and which boundaries are replaced.
Keep shared utility tests separate where appropriate.]

### Test matrix

A row may represent a parameterized family when each input's expected result
is explicit. Cover happy paths, invalid inputs, relevant boundaries and failures.

| ID/title | Level/target | Category | Preconditions/fixtures | Steps | Test data | Expected result | Priority |
|---|---|---|---|---|---|---|---|
| [Stable ID and behavior] | [Level and public interface] | [Category] | [Initial conditions] | [Action] | [Explicit inputs] | [Observable outcome] | [Priority] |

Use Arrange, Act, Assert when implementing tests. Avoid freezing private
helper arrangements, generated values or complete diagnostic wording.

### Verification status

[Record what was actually executed, its outcome and remaining limitations.
Keep intended coverage distinct from passing results.]

[Flag missing requirements rather than inventing expected behavior.]
