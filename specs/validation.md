# Monthly AEMO validation and normalization specification

Status: Implemented
Last updated: 2026-12-06

## Decision memo

This specification records the decisions agreed during validation planning, using the
[specification template](spec-template.md). The walkthrough describes intended
behavior; sections 1-4 define its observable contract. The implementation is in
[the source module](../src/validation.py) and
[the configured entrypoint](../entrypoint/validation.py). The
[ingestion contract](ingestion.md) defines the saved source artifacts consumed here.

- **Goal:** Turn retained monthly price/demand responses into traceable, typed
  datasets and actionable quality reports for the offline experiment. Make
  unavailable months, missing observations and missing fields visible without
  requiring the user to coordinate ingestion run IDs. Typed output is not model
  encoding or a guarantee that every observation is usable for modelling.

- **Decisions and reasons:**
  - Keep validation and normalization separate from ingestion. Work from saved
    payloads, preserve the raw bytes, and allow checks to be rerun without
    downloading the data again.
  - Accept requested months and a region as the user-facing selection. Discover
    ingestion manifests across runs and select the most recently retrieved,
    successfully saved payload for each month/region. A saved request from a
    partial run is eligible; a newer failed request does not replace a saved
    payload. Report a month as unavailable when no eligible saved payload exists.
  - Assess the selected request's payload without merging snapshots or falling
    back after a quality failure. Stop if manifests cannot be interpreted;
    otherwise latest-source selection would be unreliable. A tie between distinct
    latest requests skips that month rather than inventing a chronological order.
  - Require exactly the five known source columns, the requested region and
    `TRADE` in observed rows. Reject both identical and conflicting duplicate
    observation keys. These rules define one series without silent filtering
    or repair.
  - Produce the five explicitly mapped output columns. Store price and demand
    as `float64` without intentional rounding; accept finite numeric text and
    treat only blank/whitespace numeric fields as null. Interpret settlement
    labels as timezone-aware fixed UTC+10 interval endings, avoiding daylight
    saving shifts. Retrieval and validation lifecycle times remain UTC.
    An observed interval ending after response retrieval blocks publication.
  - For a month that had ended when the selected payload was retrieved, assess
    coverage against the full five-minute interval-ending grid: from 00:05 on
    its first day through 00:00 on the first day of the following month. Use the
    snapshot's retrieval context, not the later validation execution time, to
    interpret its coverage. For an ongoing-month snapshot, assess only through
    its latest observed timestamp and mark the assessment as partial-month.
    Record the boundaries, observed maximum and retrieval context.
  - Treat a missing expected row within an available month, and a present row
    with a null price, as missing prices for normalized output. These findings
    alone permit publication, including when all observed prices are null.
    Align observations to the grid and retain the distinction between absent
    rows and source-null fields in the report, not an extra dataset column.
    Empty/header-only payloads instead skip publication.
  - A gap means absent from this snapshot, not proof of why it is absent. For
    example, a December snapshot retrieved just after New Year may lack the final
    day's observations. Report that missing tail without claiming whether it is
    a publication delay or another source problem. A fixed retrieval schedule
    or freshness deadline is unnecessary for this MVP.
  - Decide publication independently for each month. Expected source-data
    problems produce a skipped report and processing continues. Setup,
    discovery, output/report persistence and unexpected programming failures
    propagate; work cannot continue without reliable provenance.
  - Persist Parquet datasets by month/region and retain a report for every
    processed month whose reporting completes, even if no dataset is published.
    Use the invocation ID as the version ID within each partition. Prepare the
    dataset, matching provenance and a `prepared` report before atomically
    switching `current.json`; finalize the report as `published` afterward.
    This prevents readers pairing a new dataset with old provenance.
  - Treat the current reference as authoritative. Publication may have succeeded
    even if subsequent report finalization fails. Reports retain validation
    time, source identity and normalization provenance independently of whether
    old normalized datasets are eventually retained.
  - Use explicit nested report/provenance JSON with schema version `1`, and
    record normalization rules separately as `RULES_VERSION = "1"`. Keep settings
    in the selected project's configuration; reuse the existing execution-logging
    wrapper without interpreting monthly outcomes as execution failures.
  - If publication is skipped and an older normalized dataset remains, explicitly
    report that no replacement was published and identify the existing dataset's
    provenance. Do not imply that it represents the newly selected source.

- **Alternatives/deferred:**
  - Validating every historical snapshot and periodically comparing snapshots
    for source revisions are deferred. Counting requests does not establish
    whether their observations conflict.
  - Automatic fallback to an older snapshot, combining snapshots, imputing
    prices and resolving conflicting observations are outside the selected
    approach. They require separate policies rather than silent repair.
  - Ingestion-time validation/deduplication and continuous refreshing remain
    deferred. The priority is sufficient historical data for a bounded offline
    experiment, rather than an ongoing data platform.
  - Numeric feature encoding and model-specific missing-value treatment belong
    to downstream modelling work.
  - Replacing a dataset and its provenance independently is not the publication
    approach. A separate current reference selects a complete version. Automatic
    cleanup and interrupted-run recovery remain deferred; there is no fixed
    two-version retention limit.

- **Open questions:**
  - **Demand lineage:** The exact upstream meaning of `TOTALDEMAND` remains to
    be verified. Preserve the reported series without equating it to all consumer
    usage or imposing unverified physical bounds.
  - **Retention:** Decide future cleanup policy and reader coordination before
    removing old versions. Retention of every historical dataset is not required,
    but no automatic deletion is part of this contract. Section 5 records the
    implemented permanent test coverage and its verification evidence.

## Feature walkthrough

The caller supplies months, a region, a raw-data directory and a validation-output
directory. One invocation ID identifies this execution. Validation discovers
saved responses, selects one source per requested month, and reads any existing
current-output provenance. It then writes either a report-only outcome or a new
dataset version. The same invocation can publish one month and skip another.

The first diagram shows normal month-level outcomes. Its writes must succeed
before processing continues. Expected data problems follow the skipped branch;
execution failures follow the second diagram. In particular, quality checks
must not be interpreted as exceptions that always stop the invocation.

```mermaid
---
config:
    layout: dagre
    themeVariables:
        fontSize: '16.5px'
---
flowchart TD
    START["Start invocation V<br/>Validate inputs and create reports/V/"]
    START --> MORE{"Another requested month?"}
    MORE -- No --> DONE["Return per-month outcomes"]
    MORE -- Yes --> CONTEXT["Select latest saved payload<br/>Read any existing output provenance"]
    CONTEXT --> FOUND{"Saved payload available?"}

    FOUND -- No --> UNAVAILABLE["Write reports/V/month-region.json<br/>Outcome: unavailable"]
    FOUND -- Yes --> CHECK["Parse and check source data"]
    CHECK --> BLOCKED{"Invalid CSV/schema, region/type,<br/>timestamps or numeric values,<br/>or duplicate keys?"}

    BLOCKED -- Yes --> SKIPPED["Write reports/V/month-region.json<br/>Outcome: skipped<br/>Include findings and selected source"]

    UNAVAILABLE --> KEEP["Create no new dataset partition/version<br/>Keep any existing current output<br/>Report retained output provenance, if any"]
    SKIPPED --> KEEP
    KEEP --> NEXT["Continue to next month"]
    NEXT --> MORE

    BLOCKED -- No --> NORMALIZE["Assess coverage and normalize<br/>Missing observations/null prices permitted"]
    NORMALIZE --> CREATE["Create partition if absent<br/>Create datasets/month-region/versions/V/"]
    CREATE --> DATA["1. Write dataset.parquet"]
    DATA --> PROVENANCE["2. Write provenance.json"]
    PROVENANCE --> PREPARED["3. Write assessment report<br/>Outcome: prepared"]
    PREPARED --> PUBLISH["4. Atomically create/replace current.json<br/>Point to V — PUBLICATION POINT"]
    PUBLISH --> FINALIZE["5. Finalize report<br/>Outcome: published"]
    FINALIZE --> NEXT

  classDef report fill:#e8f1fc,stroke:#2563eb,color:#172554;
  classDef dataset fill:#f1eafa,stroke:#7c3aed,color:#3b0764;
  classDef publication fill:#e6f4ea,stroke:#16803c,color:#14532d;
  classDef failure fill:#fde8e8,stroke:#dc2626,color:#7f1d1d;
  classDef retained fill:#fff4db,stroke:#b77900,color:#713f12;

    class UNAVAILABLE,SKIPPED,PREPARED,FINALIZE report;
    class CREATE,DATA,PROVENANCE dataset;
    class PUBLISH publication;
```

**Execution failure or interruption.** A version directory alone is not evidence
of publication. The current reference determines which version readers use,
including when an error prevents the report from being finalized.

```mermaid
flowchart TD
    FAILURE["Setup/write failure, unexpected exception<br/>or execution interrupted"]
    FAILURE --> SWITCHED{"Does current.json now point to the new version?"}

    SWITCHED -- No --> BEFORE["Previous version remains current<br/>or no current version exists<br/>Unpublished candidate files may remain"]
    SWITCHED -- Yes --> AFTER["New version is current. Report remains prepared if finalization did not complete; otherwise published."]

    BEFORE --> STOP["Stop execution and propagate<br/>Preserve earlier published months"]
    AFTER --> STOP

  classDef failure fill:#fde8e8,stroke:#dc2626,color:#7f1d1d;
  classDef retained fill:#fff4db,stroke:#b77900,color:#713f12;

    class FAILURE,STOP failure;
    class BEFORE,AFTER retained;
```


**Worked example:** A synthetic invocation `V2` requests February, March and
April 2024 for VIC1. February has a selected saved response with a missing
interval and a null price; its other checks pass. Validation measures coverage,
creates the normalized Parquet and matching provenance, writes a prepared report,
switches February's current reference from `V1` to `V2`, and finalizes its report.
March has duplicate observation keys: its report is skipped and any existing
current output remains. April has no eligible saved response: its report is
unavailable and no new dataset partition is created. Normal completion returns
three reports in requested order. These dates, IDs and outcomes are illustrative.

**Failure variation:** February's reference switches to `V2`, but writing its
final published report fails. The error propagates and later months are not
processed. February's new dataset/provenance remain current, its saved report
may still say prepared, and earlier publications are preserved. This is not a
rollback or a normally completed three-month result.

The examples explain the contract; they are not evidence of actual historical
data retrieval or validation. Section 5 defines the matrix and records execution
of the permanent validation tests against synthetic temporary projects.

## 1. What are we building?

Validate and normalize saved monthly AEMO price/demand responses for the
[offline battery-scheduling experiment](../docs/project-reference.md). Produce
typed monthly Parquet datasets, explain their quality, and retain the source
and publication provenance needed to understand each output.

The user requests months and a region, not ingestion run IDs. An available
monthly response may still be incomplete. Unavailable months and blocked
publications remain visible through reports; they must not silently disappear
from the result. Publication decisions are independent across months.

Completion of this feature means the behavior below is implemented, not that
every source observation is valid for modelling. Formal acceptance remains the
user's decision; section 5 records permanent tests and their verification.

## 2. What do the inputs, outputs and states mean?

### Inputs, identity and clocks

One invocation accepts an ordered, nonempty list of distinct strict `YYYY-MM`
calendar months, one region, and caller-selected raw/output directories. Month
and region type/value rules match the [ingestion input contract](ingestion.md#2-what-do-the-inputs-outputs-and-states-mean):
supported regions are exactly `NSW1`, `QLD1`, `SA1`, `TAS1` and `VIC1`, with no
case normalization. Requesting a future month does not itself establish a
validation error; an eligible saved payload must still be discovered and checked.

An invocation ID identifies one call. The same ID identifies any dataset versions
it prepares within separate month/region partitions. There is no two-version
limit, and different partitions may have different current invocation IDs.
Normalization-rule identity is recorded separately.

The selected payload's retrieval time is its ingestion `response_received_at`,
the time a complete response body was received. It is not the request start,
file-save completion or source publication time. Retrieval and validation
lifecycle timestamps are timezone-aware UTC values. Settlement labels and grid
boundaries use timezone-aware fixed UTC+10 NEM market time, without daylight
saving. Convert retrieval time to that clock when determining month boundaries.

### Observation population and normalized fields

The source has exactly the five columns below, each once. Column order is
incidental. Each observed row must identify the requested region and `TRADE`.
The observation key is `(region, settlement_date)`; within a partition it is
equivalent to the timestamp because the region and period type are fixed.

| Source column | Normalized column | Meaning and representation |
|---|---|---|
| `REGION` | `region` | Readable string identifying the requested region; required in observed rows. |
| `SETTLEMENTDATE` | `settlement_date` | Interval-ending datetime parsed from `YYYY/MM/DD HH:MM:SS`, stored with fixed UTC+10 timezone awareness. |
| `TOTALDEMAND` | `total_demand` | Reported demand series, stored as `float64`; null permitted, exact upstream lineage unresolved. |
| `RRP` | `rrp` | Regional price in AUD/MWh, stored as `float64`; null permitted. |
| `PERIODTYPE` | `period_type` | Readable string `TRADE`; required in observed rows. |

The normalized dataset has these five columns, not an additional row-presence
flag or model encodings. Price/demand values are not intentionally rounded or
limited to five decimal places. No unverified demand bounds are imposed.

For price and demand, only originally empty/whitespace fields mean null.
Nonblank text must represent a finite number. For example, `50.25` is numeric,
whereas literal `NULL`, `NA` or `NaN` is not an accepted missing-value marker.
A parser must not silently convert those tokens into permitted blanks.

### Coverage and missingness

Coverage is assessed against the selected source before inserting grid rows.
Distinguish these conditions:

| Condition | Meaning |
|---|---|
| No eligible saved response | Month unavailable, not a table full of missing observations. |
| Expected interval absent from an available response | Missing source observation. |
| Observed row with blank price or demand | Missing source field; retain other observed fields. |
| Interval outside an ongoing snapshot's assessed endpoint | Not assessed; do not count the remainder of the month as missing historical data. |

A completed-month snapshot is one retrieved at or after the following month's
00:00 in market time. Its expected grid runs from the requested month's first
day at 00:05 through the following month's first day at 00:00, inclusive, at
five-minute spacing. Calendar generation must account for month lengths and leap
years. A snapshot retrieved while the month was ongoing uses the same start
through its latest valid observed timestamp; label that assessment partial-month.

Determine this using retrieval context, not the later validation date. Record
grid start/end, observed minimum/maximum, retrieval time and the gap between
retrieval and observed maximum, without an invented freshness deadline. A missing
tail is absent from that snapshot; its cause is not established by coverage.

### Artifacts and publication states

All paths below are relative to the caller's validation-output directory.

```text
<output_directory>/
├── reports/
│   └── <invocation_id>/
│       └── <YYYY-MM>-<region>.json
└── datasets/
    └── <YYYY-MM>-<region>/
        ├── current.json
        └── versions/
            └── <invocation_id>/
                ├── dataset.parquet
                └── provenance.json
```

Reports are independent of dataset partitions. An unavailable/skipped month
creates neither a new dataset partition nor a version. An existing partition
remains unchanged. `current.json` contains a version reference, for example
`{"version": "V2"}`, selecting that partition's complete dataset/provenance pair.
Readers resolve the reference once and use both files from that version; they
must not infer publication from directory names or modification times.

**What each file is for:**

- `dataset.parquet` contains the typed price/demand observations, aligned to the
  assessed five-minute grid. Missing measurements remain null.
- `provenance.json` records **where this particular dataset came from and how it
  was produced**: the selected ingestion run/request and raw payload, retrieval
  time, validation/version ID, normalization-rule version, interval/timezone
  conventions, and associated file paths. It lets a reader trace an output back
  to its source even after a newer version becomes current. It contains metadata,
  not another copy of the observations or a guarantee that every price exists.
- The month report records **what was checked and found**, including coverage,
  missing rows/fields, blocking problems and publication outcome. It is retained
  even when a month cannot produce a new dataset.
- `current.json` records **which version readers should use now**. Dataset and
  provenance files are written before this reference switches; writing those
  files alone does not publish a version. If later report finalization fails,
  the switched reference still identifies the published version.

| Report status | Meaning |
|---|---|
| `unavailable` | No eligible saved request was discovered; no replacement published. |
| `skipped` | Selection is ambiguous or selected content blocks normalization/publication; no replacement published. |
| `prepared` | Candidate dataset/provenance and this report have been written; the report does not establish that the current reference switched. |
| `published` | The current reference switched and the report was finalized successfully. |

`prepared` is an intermediate persisted state, not a normal returned outcome.
It may remain after failure, including failure after publication. The current
reference remains authoritative. A later successful invocation can supersede
a formerly published version without changing that older report's historical
meaning. A finished report does not imply a complete or model-ready dataset.

### Required record information

These names describe the records exposed by the API and reporting boundary.
They do not mandate dataclass constructors, private fields, methods or a class
hierarchy. The persisted schemas are defined below.

| Record | Required information |
|---|---|
| `SavedPayload` | Month/region, ingestion run/request identity, manifest and payload references, and complete-response retrieval time. |
| `ValidationFinding` | Identifiable check/code, actionable explanation, whether publication is blocked, and affected counts/locations where they can be established. |
| `CoverageSummary` | Assessment boundaries and full-/partial-month designation; source row and unique in-grid interval counts; expected/missing/out-of-range counts; observed minimum/maximum; missing-interval details and separate source-null price/demand findings. |
| `DatasetVersion` | Invocation/version ID, month/region, selected source provenance, validation/creation time, normalization-rule identity, and dataset/provenance references. |
| `MonthValidationReport` | Invocation ID, month/region, validation timing, status, selected source or tied candidates where applicable, checks performed/skipped, findings, coverage when assessable, candidate/published output reference, and any retained previous output's provenance. |

Unavailable information remains explicitly unavailable rather than fabricated.
An unperformed coverage check is not a passing check with zero missing rows.
Persist enough source/rule information in historical reports to retain provenance
after an old normalized dataset is removed; a link to a deletable version alone
is insufficient. Serialize timestamps with their timezone offsets and absent
metadata as JSON null, not invented timestamps or nonfinite JSON numbers.

### Persisted schema version 1

Reports and provenance are UTF-8 JSON objects with `schema_version: 1`.
`RULES_VERSION = "1"` identifies the normalization rules in this implementation;
change that identifier when their meaning changes. It is independent of both the
JSON schema version and the unique invocation ID. The datasets use PyArrow
Parquet with Snappy compression and no serialized DataFrame index; the pinned
backend is declared in [environment.yml](../environment.yml).

Artifact path strings use the validation-output directory as their base. Source
references may therefore contain `..` to reach the raw-data directory. On Windows,
paths on another drive remain absolute. JSON path strings use forward slashes.
Readers resolve the same base, rather than the report file's parent directory.

| Record | Fields |
|---|---|
| Report root | `schema_version`, `validation_id`, `month`, `region`, `validated_at`, `finished_at`, `rules_version`, `status`, `source`, `selection_candidates`, `findings`, `coverage`, `checks_performed`, `checks_skipped`, `previous_version`, `output_version` |
| Source object | `month`, `region`, `run_id`, `request_id`, `url`, `manifest_path`, `payload_path`, `retrieved_at`, `byte_count` |
| Finding object | `code`, `message`, `blocks_publication`, `affected_count`, `details` |
| Version object | `validation_id`, `month`, `region`, `created_at`, `rules_version`, `source`, `directory`, `dataset_path`, `provenance_path`, `report_path` |
| Provenance root | `schema_version`, all version-object fields, `market_timezone: "UTC+10"`, `interval_minutes: 5`, `interval_label: "end"` |
| Current reference | `version`, containing the selected invocation ID |

`source`, `coverage`, `previous_version` and `output_version` are objects or JSON
null. `selection_candidates` is an array of source objects for an ambiguous
latest selection, otherwise empty. Findings are an array. `checks_performed` is
an ordered array of check names; `checks_skipped` maps a check name to its reason.
`details` is a JSON object containing diagnostic information, not an exception
object or a raw DataFrame.

`validated_at` records the month's assessment start in UTC. `finished_at` is null
in a prepared report and a UTC timestamp for finalized outcomes. Source receipt
and version creation times are UTC. Coverage timestamps retain fixed UTC+10.
The source `byte_count` is the ingestion manifest's recorded size, not a claim
that this feature has performed a content-hash reconciliation.

Coverage contains `grid_start`, `grid_end`, `full_month_assessment`,
`observed_min`, `observed_max`, `retrieval_lag_seconds`, `observed_row_count`,
`unique_interval_count`, `expected_interval_count`, `missing_interval_count`,
`missing_intervals`, `out_of_range_count`, `source_null_rrp_count`,
`source_null_rrp_intervals`, `source_null_total_demand_count` and
`source_null_total_demand_intervals`. Interval arrays retain the complete
assessment details. The unique count describes distinct in-grid intervals;
source-null counts describe original row occurrences, before grid insertion.

Finding codes are `source_unavailable`, `source_ambiguous`, `payload_read_error`,
`empty_payload`, `columns_invalid`, `region_invalid`, `period_type_invalid`,
`timestamp_invalid`, `timestamp_off_grid`, `timestamp_out_of_range`,
`timestamp_future`, `duplicate_key`, `numeric_invalid`, `null_rrp`,
`null_total_demand` and `missing_intervals`. The last three are nonblocking.
Affected counts cover all detected cases; malformed-value examples are limited
to five logical data rows and identify `data_row` separately from physical CSV
line numbers. Duplicate findings count excess occurrences beyond the first
observation for each repeated key.

## 3. What behavior is required?

### Public interface

```python
def validate_months(
    months: list[str],
    region: str,
    raw_data_directory: str | Path,
    output_directory: str | Path,
) -> list[MonthValidationReport]:
    """Assess selected saved monthly responses and publish permitted outputs.

    Accept the ordered month/region inputs defined in section 2 without
    mutating them. Use caller-supplied directories; do not download data or
    read configuration. Return one finalized report per requested month in
    input order, with unavailable/skipped/published outcomes.

    Raise TypeError or ValueError for invalid input types/values before
    creating artifacts. Report expected monthly selection/data failures and
    continue only after persisting the outcome. Propagate execution failures
    under the rules below; preserve completed earlier work.
    """
    ...
```

Paths are supplied by the caller; relative directories are interpreted against
the caller's working directory. Project-root discovery and configuration
binding belong to a future entrypoint, not this API. Importing a validation
module must not read configuration, start validation or configure logging.

### Discovery and source selection

Discover saved request information from the raw directory's ingestion manifests.
Do not require the enclosing run to have completed successfully. A saved request
from a partial or unfinished run is eligible if its required saved-response
metadata can be interpreted. Failed/in-progress requests are not candidates.

For each requested month/region, select the unique candidate with greatest
`response_received_at`. Equal latest times on distinct requests are ambiguous:
record the candidates, skip publication for that month and continue after its
report is persisted. Do not invent an order from UUIDs, filenames or save times.
No candidates means unavailable.

Unreadable/malformed manifests or metadata that cannot be interpreted stop
discovery with context; silently excluding them would make latest selection
unreliable. Do not discard a selected saved record merely because its referenced
payload is missing/unreadable, then fall back to an older source. Record that
selected-payload problem as a skipped month instead.

Read existing current references and their provenance without creating dataset
partitions. No current reference means no currently published version, even if
unreferenced version directories exist. If an existing current reference cannot
be interpreted or resolved to its required provenance, stop execution rather
than inventing retained-output information.

### Assessment and normalization

Read UTF-8 CSV with optional BOM and preserve literal field strings; physically
empty lines are ignored. Reject unequal record widths or invalid quoted CSV.
Reject empty/header-only or malformed CSV, missing/duplicate/unexpected column
names, wrong/null region or period type, and invalid required timestamps. Check
the five-column population before treating the data as a single series. Do not
silently filter unexpected rows/categories, skip malformed CSV rows or repair
duplicate observations. Reject identical and conflicting duplicates of the
observation key separately from coverage membership checks.

Timestamps must parse to the declared format, lie on the five-minute clock and
belong to the requested month's interval-ending population. In particular, the
following month's first midnight is included, while the requested month's opening
midnight is not. Invalid/off-grid/out-of-population observations block publication
rather than being silently discarded during alignment. Source order is not a
coverage requirement.

An observed interval ending later than the selected response's retrieval time
also blocks publication. Do not use a future-dated TRADE observation to extend
the historical grid or silently clip it away.

Convert price/demand under section 2's numeric/null rules. Invalid nonblank text,
infinity and values that cannot be represented as finite `float64` block
publication. Missing price/demand values alone do not. Preserve reported values
subject to the selected numeric representation; do not zero-fill or intentionally
round them.

When prerequisites permit, measure source coverage against the expected grid
before inserting rows. Record checks that cannot run and why; do not equate a
source row count with completeness. Missing observations, including prefix,
interior and completed-month tail gaps, remain reportable but nonblocking.

Produce a table aligned to the assessed grid, sorted by settlement timestamp.
Inserted observations use the requested region and `TRADE` as known population
labels, with null `rrp` and `total_demand`; they are not claimed as observed
source rows. Retain other observed fields when only one numeric field is null.
The report preserves missing-interval information separately from source-null
fields. Do not use an older snapshot to fill either kind of gap.

### Reporting and publication ordering

Use a new invocation ID and report directory; do not reuse another invocation's
identity or overwrite its historical reports. The same ID is used within each
month's version directory. The prepared-to-published update replaces only that
invocation/month's report.

For unavailable/skipped outcomes, persist the status, explanation, source or
ambiguity details where available, and retained-output provenance before moving
to another month. Explicitly state no replacement was published. Create no new
dataset partition/version and do not change an existing current reference.

For each publishable month, perform these observable stages in order:

1. Prepare a new version directory, creating its partition only if needed.
2. Publish a complete `dataset.parquet` with the typed normalized observations.
3. Publish matching `provenance.json` identifying the dataset's source and rules.
4. Persist the month's report as `prepared`, identifying the candidate version
   and any previously current output.
5. Atomically create/replace `current.json` to select the new version. This is
   publication; merely writing the version directory or prepared report is not.
6. Persist the report as `published`, then proceed to the next month.

Dataset and provenance contents are not subsequently edited within a published
version. Keep the previous current version usable until reference replacement
succeeds. Readers must never be directed to an incomplete new pair. Per-file
publication exposes complete files; a failure before a destination's publication
preserves its previous contents, if any. No particular temporary-file API or
private writer algorithm is required.

The version's presence, report status and current reference have distinct roles.
This ordering does not provide a transaction over all files, automatic rollback,
or a power-loss recovery guarantee. A partial candidate version or prepared report
may remain after interruption. Do not automatically delete them in this feature.

### Failure and continuation rules

| Condition | Required behavior |
|---|---|
| Invalid input type/value | Raise `TypeError`/`ValueError` before creating validation artifacts. |
| No eligible saved payload | Persist unavailable report; leave current output unchanged; continue. |
| Distinct requests tied for latest retrieval | Persist skipped report identifying ambiguity; do not choose a fallback; continue. |
| Selected payload missing/unreadable, malformed CSV, or blocking schema/identity/time/numeric/duplicate findings | Persist skipped report with actionable findings; leave current output unchanged; continue. |
| Missing expected observations or null numeric fields, including an all-null price series | Report findings and permit publication when other checks pass. |
| Raw-directory discovery or manifest interpretation fails | Propagate a contextual error; do not claim discovery was complete. |
| Existing current-output metadata cannot be interpreted/resolved | Propagate the error; do not fabricate previous provenance. |
| Setup, dataset/provenance/report writing or current-reference publication fails | Propagate immediately; do not process later months or claim normal completion. |
| Unexpected programming error or interruption | Propagate, preserving already published work; unfinished artifacts/reports may remain. |

Before the current reference switches, failure leaves that month's previous
current version unchanged, or no current version on first publication. After a
successful switch, report-finalization failure leaves the new version current
even if its persisted report still says prepared. Do not claim no replacement
was published, attempt an implicit rollback, or mask that failure with another
report-write error. A fatal/interrupted invocation need not have reports for
unprocessed months and does not return a normal completed report list.

### Responsibility boundaries

Separate discovery/selection, source reading and assessment, coverage/alignment,
report conversion/persistence, version preparation and reference publication.
Records describe information; filesystem operations belong to the responsible
functions. Reuse shared atomic-writing guarantees where applicable. Private
helper names/signatures and object arrangements are implementation choices, not
additional public contracts. The API does not require callers to coordinate
run IDs, inspect mutable intermediate records or configure logging handlers.

### Validation entrypoint binding

The implemented binding is [entrypoint/validation.py](../entrypoint/validation.py),
following the [generic execution/logging contract](entrypoint.md). Run:

```text
python -m entrypoint.validation
python -m entrypoint.validation <project_root>
```

The optional positional argument selects only the project root. With no override,
locate the repository root relative to the entrypoint module. Resolve an override
against the terminal's working directory and load exactly `<root>/config.yml`
once, without search/fallback. `-h`/`--help` displays usage without execution;
unsupported options or extra positional arguments are rejected. Importing the
module and calling its Python API do not parse process arguments.

```python
def main(*, project_root: Path | None = None) -> list[MonthValidationReport]:
    """Load selected-root settings and return the source reports unchanged.

    Validate logging configuration before wrapper setup. Prepare validation
    settings inside the wrapped callable, resolve directories against the root,
    and delegate month/region validation to validate_months. Preserve returned
    result and escaping exception identity under the generic logging contract.
    """
    ...
```

| Required configuration | Binding |
|---|---|
| `validation.months` | Pass unchanged as `validate_months(months=...)`. |
| `validation.region` | Pass unchanged as `validate_months(region=...)`. |
| `validation.raw_data_directory` | Require a nonblank string; resolve relative to the selected root. |
| `validation.output_directory` | Require a nonblank string; resolve relative to the selected root. |
| `logging.directory` | Require a nonblank string; resolve relative to the selected root and pass explicitly to the wrapper. |
| `logging.level` | Require a standard string level, accepted case-insensitively and normalized to uppercase. |

Absolute directory values are kept as configured. Missing sections/keys or invalid
directory/logging structure produce contextual configuration errors. Log effective
root, config location, months, region, directories and logging settings once,
preserving configured relative representations in that message. Source functions
receive prepared filesystem paths.

Config-read and shared-logging failures occur before logging setup. Preparation
of validation settings and source failures occur inside the callable supplied to
`run_entrypoint_with_logging`, with entrypoint name `validation`. The wrapper owns
fatal traceback reporting and execution finalization. A normal result containing
skipped/unavailable months remains execution success; neither the entrypoint nor
wrapper creates exceptions from those summaries or changes their contents.

## 4. What are we deliberately not building?

This feature excludes live HTTP retrieval, ingestion-time quality checks,
automatic refresh scheduling, per-setting CLI overrides, and changes to generic
execution logging. The validation binding above is included; ingestion and the
generic wrapper remain governed by their own contracts.

It also excludes validating every old snapshot, periodic reconciliation,
snapshot merging/fallback, identical-duplicate repair, interpolation/imputation,
model feature encoding and a promise that published data meets a model's
training/evaluation coverage needs. No extra categories beyond `TRADE` are
silently accepted or given separate coverage populations.

Concurrent/nested publication, a cross-file transaction, automatic interrupted-run
recovery and version cleanup/retention limits are outside this contract. Old
versions may accumulate until a separate retention policy is selected. Section 5
documents planned tests and fixtures; implementing them remains separate work.

## 5. How will we know it is correct?

We will know validation meets its contract when **the data is transformed
correctly, and every path through the flowcharts leaves the correct reports,
files and current-version reference**.

The tests check that:

- **The right source is selected:** use the latest eligible saved response,
  with no silent fallback or merging across runs.
- **Publishable data is normalized correctly:** produce the expected five-minute
  grid and typed values, preserve observed information, and distinguish missing
  rows from missing fields in the report.
- **Unavailable or blocked months are explained:** write the appropriate report,
  create no new dataset version, preserve any existing current output, and
  continue.
- **Publication happens in the right order:** the new dataset, matching
  provenance and prepared report exist before `current.json` points to the new
  version.
- **Execution failures preserve the right state:** stop processing; before
  publication, keep the previous current version; after publication, keep the
  new version even if report finalization fails.

We exercise these paths using synthetic inputs with known expected results and
controlled failures. We compare returned results with the actual artifacts, and
verify that raw inputs and earlier published versions remain unchanged.

This section specifies the permanent coverage implemented in
[`tests/test_validation/`](../tests/test_validation/) and records its execution
evidence below. Derive expected results from sections 2-3 and the
worked examples. Use source inspection to locate boundaries and arrange inputs,
not to replace the contract with the current implementation's behavior.

Keep the initial matrix bounded: twelve unit families, four filesystem-component
families, four focused entrypoint families and six integration scenarios. A row
may represent parameterized cases, provided each input has an explicit expected
outcome. Do not multiply every source variation by every previous-output state.

Use pytest and Arrange, Act, Assert (AAA). P1 covers principal behavior, artifact
protection and failure regressions; P2 covers additional calendar/formatting
permutations. Priority is separate from implementation or execution status.

### Test organization and commands

```text
tests/
└── test_validation/
    ├── __init__.py
    ├── conftest.py
    ├── unit/
    │   ├── __init__.py
    │   ├── test_selection.py
    │   ├── test_coverage.py
    │   ├── test_assessment.py
    │   ├── test_records.py
    │   ├── test_orchestration.py
    │   └── test_entrypoint.py
    ├── component/
    │   ├── __init__.py
    │   ├── test_saved_sources.py
    │   ├── test_csv.py
    │   └── test_current_version.py
    └── integration/
        ├── __init__.py
        └── test_validation_pipeline.py
```

The tree above is implemented. The empty package markers prevent test modules
with the same basename in other suites from colliding during collection.
Run the following from the repository root:

```powershell
python -m pytest tests/test_validation
python -m pytest tests
```

In the matrices, filenames are relative to the indicated `unit/`, `component/`
or `integration/` directory under `tests/test_validation/`. IDs are scoped to
this validation matrix and should remain stable when cases are implemented.

- Unit tests exercise selection, grid construction, coverage, normalization,
  records and conversion with explicit in-memory inputs. Assessment cases
  replace CSV reading with small DataFrames; they do not need every check
  extracted into a separate production function.
- Orchestrator unit tests replace filesystem/assessment/publication boundaries
  as needed to observe coordination. Capture independent snapshots of mutable
  report state. Check persistence before continuation and publication ordering,
  not a fixed total number of calls or a private helper arrangement.
- Filesystem-component tests use real temporary files for discovery, CSV and
  current-version behavior. Inject access failures narrowly rather than relying
  on platform-specific permission changes.
- Integration tests retain the real entrypoint, config loader, logging wrapper,
  validation logic, serialization and writers. There is no live HTTP dependency
  to supply; a guard rejects accidental network access. Failure scenarios
  replace only the particular writing boundary needed to cause the failure.

### Fixtures and named data

Factories live in `conftest.py`. Each test receives independent
settings, records and temporary files. Unit cases can construct source records
in memory rather than invoking a filesystem factory.

| Fixture / resource | Responsibility | Isolation and independence |
|---|---|---|
| `saved_source_factory` | Arrange explicit ingestion runs, schema-1 manifests and synthetic CSV bytes; vary request outcomes, receipt times, headers and values. Include overlaps only when the case requests them. | Write metadata directly from the documented contract, not `manifest_to_dict` or validation serializers. Do not download data or execute ingestion. |
| `project_factory` | Create a fresh temporary project with UTF-8 `config.yml`: validation months October/November/December 2026, region `VIC1`, `data/raw`, `data/validation`, `logs`, and `INFO`. Allow explicit setting changes/removals. | Use `tmp_path`; never read/change the repository config or use its runtime directories. |
| `previous_publication_factory` | Independently arrange a valid current reference, Parquet dataset, matching schema-1 provenance and historical report for a requested partition. | Do not call the publication function under test to arrange its own expected state. I03/I04 instead arrange history through a real first invocation before exercising a second invocation. |
| `tmp_path` and `monkeypatch` | Supply temporary storage, controlled working-directory changes, spies and targeted failures. | Restore replacements afterward; keep all created config, source, output and log artifacts in temporary resources. |
| Network guard | Reject accidental Requests network calls throughout the validation suite. | No URL responses, credentials or connection to AEMO are required. |

**Base scenario B:** One synthetic partial ingestion run `R1` requests all three
months for VIC1. Its October and November requests are saved; December's request
fails and has no saved payload. The fixed receipt instant for saved responses is
`2026-11-08T00:20:00+10:00`, represented in ingestion metadata as
`2026-11-07T14:20:00+00:00`. Failed requests retain only their available metadata.
These are test dates, not selected training/evaluation populations.

| Month | Source data in B | Independent expected result |
|---|---|---|
| `2026-10` | Complete valid five-minute series; `TOTALDEMAND` is `100` and `RRP` is `50` in each row; region/type are `VIC1`/`TRADE`. | 8,928 expected intervals, from `2026-10-01 00:05` through `2026-11-01 00:00` in fixed UTC+10; no gaps or source-null fields. |
| `2026-11` | Only the two rows shown below, in the same five-column schema. | Three expected intervals through observed maximum `00:15`; one absent source row and one source-null price. Assessment is partial-month even if validation occurs later. |
| `2026-12` | Failed request; no eligible saved response. | Unavailable report, not an all-null dataset. Its calendar position alone is not the availability rule. |

The November observations are:

| SETTLEMENTDATE | REGION | TOTALDEMAND | RRP | PERIODTYPE |
|---|---|---|---|---|
| `2026/11/01 00:05:00` | `VIC1` | `100` | `50` | `TRADE` |
| `2026/11/01 00:15:00` | `VIC1` | `101` | blank | `TRADE` |

Its normalized row at `00:10` has null price and demand; its observed `00:15`
row retains demand `101` and null price. Missing-interval details identify
`00:10`, while source-null price details identify `00:15`. No freshness deadline
is inferred from this intentionally small snapshot's receipt lag.

Generate fixture timestamps independently, using ordinary calendar/date tools if
helpful. Never derive expected counts, endpoints or normalized results by calling
production grid/normalization helpers. The October count and November three-slot
example are explicit reference expectations.

**Selection extensions:** Add a second run `R2` only in relevant cases, with a
saved October response received at `2026-11-09T00:20:00+10:00`. A valid replacement
can change the first price from `50` to `75`; an invalid replacement can change
it to `bad`. Additional parameterized discovery cases may add a still-later
failed request or a distinct saved request tied with R2's receipt time. None of
these extensions belongs to every default fixture.

### Unit matrix

| ID/title | Level/target | Category | Preconditions/fixtures | Steps | Test data | Expected result | Priority |
|---|---|---|---|---|---|---|---|
| U01 Select the latest saved candidate | Unit: `test_selection.py`; selection | Happy path / boundary | Explicit in-memory saved-source records; retain their original collection. | Select for each candidate arrangement. | No matching candidate; one candidate; R1 plus newer R2; two distinct latest candidates tied by receipt time. | No candidate means unavailable; one/newer candidate is selected; a latest tie is ambiguous with both candidates identified; no ID/filename tie-break or input mutation. Failed-request filtering belongs to C01. | P1 |
| U02 Use snapshot context for the grid | Unit: `test_coverage.py`; grid construction | Happy path / boundary | Fixed receipt instants and observed maxima, independent of the wall clock. | Construct completed and ongoing assessment grids. | B's October and November; repeat with validation considered after November ends while keeping receipt context unchanged. | October has 8,928 endpoints including next-month midnight; November has exactly `00:05`, `00:10`, `00:15` and is partial-month. Later validation does not extend the saved snapshot's coverage. | P1 |
| U03 Respect calendar and market-time boundaries | Unit: `test_coverage.py`; grid construction | Boundary | Valid explicit source endpoints. | Exercise leap/non-leap February and the instant when October becomes completed. | February 2024 and 2026; October receipt `2026-10-31T13:59:00Z` versus `14:00:00Z`, with observed maximum `2026-10-31 23:55+10:00`. | February counts are 8,352 and 8,064. The first October receipt is ongoing through `23:55` with 8,927 endpoints; the second is completed through November midnight with 8,928. Fixed UTC+10 is used without Sydney daylight-saving shifts. | P2 |
| U04 Measure membership separately from row counts and null fields | Unit: `test_coverage.py`; coverage | Happy path / quality findings | Explicit grid `00:05`, `00:10`, `00:15`; literal observed timestamps/null masks. | Assess complete and incomplete arrangements before filling. | Complete set; observations only at `00:10` (prefix/tail gaps); `00:05`/`00:15` (interior gap); repeated `00:05` plus `00:15`; B's blank price at `00:15`. | Missing lists/counts match the supplied grid. Three observed rows with a repeated key still have two unique intervals and a missing `00:10`. Source-null counts refer to original rows, not inserted gaps; membership alone does not approve duplicates. | P1 |
| U05 Normalize without losing observed information | Unit: `test_coverage.py`; normalization | Happy path / preservation | Small valid unsorted observations and a declared grid; snapshot inputs. | Normalize and compare explicit rows/types. | November B in reverse order; a blank price with non-null demand; six-decimal values. | Sorted five-column table; aware UTC+10 settlement times; `float64` numerics without intentional rounding; inserted rows use known identity labels and null numeric values; existing other fields and supplied inputs preserved. | P1 |
| U06 Enforce the exact source schema | Unit: `test_assessment.py`; monthly assessment | Invalid input / boundary | Replace CSV reading with independent small DataFrames; other values valid. | Assess each header arrangement and an empty population. | Valid five columns reordered; missing/extra/duplicate or wrongly named columns; zero-row table with valid headers. | Reordering remains acceptable. Invalid column sets produce a skipped assessment with `columns_invalid`; header-only content produces `empty_payload`. No publishable table is returned for blocked cases; dependent skipped checks explain why. | P1 |
| U07 Check the selected population's identity | Unit: `test_assessment.py`; monthly assessment | Invalid input | Valid schema/time/numeric fields; source expects VIC1. | Change one observed identity field at a time. | Correct `VIC1`/`TRADE`; wrong region, blank region, non-TRADE value or blank period type. | Correct identity permits further assessment; other cases skip with the relevant `region_invalid` or `period_type_invalid` finding. No silent filtering, case normalization or replacement of observed identity. | P1 |
| U08 Reject invalid or unavailable-in-time observations | Unit: `test_assessment.py`; timestamps | Invalid input / boundary | Small frames; fixed receipt; companion fields valid. | Assess each timestamp variation. | Wrong format; impossible calendar date; off-grid minute/second; requested-month opening midnight; following-month `00:05`; interval later than receipt; valid following-month midnight for a completed snapshot. | Invalid cases skip with the relevant timestamp finding; future observations do not extend the grid. The valid final midnight is accepted. Unreliable coverage is not reported as a zero-gap success; independent numeric checks may still run. | P1 |
| U09 Distinguish numeric text, permitted blanks and invalid values | Unit: `test_assessment.py`; numeric typing | Happy path / invalid input | Valid schema, identity and timestamps. | Assess each price/demand variation independently. | Finite strings `50.25`, `-20`, `1e2`, `50.123456`; empty/whitespace fields; all prices null; all demand null; `bad`, `NULL`, `NA`, `NaN`, infinity and overflowing numeric text. | Finite strings become `float64`; blanks remain null and all-null numeric series alone permit publication. Other nonblank invalid/nonfinite values skip with `numeric_invalid`. No zero filling, five-decimal ceiling or unverified demand bounds. Coverage can still be measured when its prerequisites pass. | P1 |
| U10 Reject repeated keys without repair | Unit: `test_assessment.py`; duplicate handling | Quality failure | Valid identity/time population; explicit repeated timestamps. | Assess identical and conflicting duplicate rows separately. | Two equal rows for one key; same key with different price/demand; comparable distinct-key rows. | Both duplicate variants skip with `duplicate_key`, counting excess occurrences and producing no candidate table. Distinct keys remain eligible. Coverage membership does not hide the duplicate or repair its values. | P1 |
| U11 Preserve record meaning and report conversion | Unit: `test_records.py`; record lifecycle and JSON conversion | State / preservation | Independent representative reports, sources, coverage and versions. | Exercise allowed/disallowed transitions; serialize representative persisted states; inspect original records. | Unavailable/skipped terminal reports; prepared then published; unfinished internal report; UTC lifecycle and UTC+10 coverage times; missing metadata and previous version. | Collections are independent; terminal/invalid transitions cannot silently change outcomes. Unfinished state is not persistable. JSON matches section 2, retains nulls, complete coverage details and previous-source provenance without mutating records. Exact exception types for direct record/helper misuse are not prescribed here. | P1 |
| U12 Coordinate continuation and persistence safely | Unit: `test_orchestration.py`; `validate_months` | Happy path / failure handling | Replace I/O/assessment boundaries; record events and independent report snapshots. | Exercise normal mixtures, invalid input and one injected fatal failure per case. | Published/skipped/unavailable sequence; invalid month/region values or types and wrong-type/blank directory arguments; setup/discovery/staging/report/reference failures; unexpected exception and controlled interruption. | Preserve requested order/inputs. Persist every normal outcome before the next month; persist prepared before reference publication and published afterward. Input type/value errors precede artifacts; directory-access failures follow setup/discovery rules. Fatal errors/interruptions propagate without later processing, fabricated skipped outcomes or rollback; snapshots identify the state at each boundary. | P1 |

### Filesystem-component matrix

| ID/title | Level/target | Category | Preconditions/fixtures | Steps | Test data | Expected result | Priority |
|---|---|---|---|---|---|---|---|
| C01 Discover eligible saved requests across runs | Component: `test_saved_sources.py`; discovery/selection | Happy path / boundary | Synthetic schema-1 manifests and files from `saved_source_factory`. | Discover records, then select requested months. | Successful, partial and unfinished runs containing saved requests; failed/in-progress requests; R1/R2; still-later failed October request; selected saved record whose payload file is absent. | Eligible saved requests retain their identity, paths and receipt times regardless of overall run completeness. Failed/in-progress requests are excluded. Newer saved wins; later failure does not replace it. A missing referenced payload remains the selected candidate for monthly assessment rather than causing fallback. | P1 |
| C02 Fail unreliable source discovery explicitly | Component: `test_saved_sources.py`; manifest interpretation | Failure handling | Real temporary manifest files; targeted read-failure injection. | Discover each corrupt/inaccessible metadata variant. | Malformed JSON; unsupported schema; required selection metadata missing/inconsistent; invalid or timezone-naive receipt time; known access error. | Contextual error propagates rather than excluding the manifest and claiming complete discovery. No dataset publication occurs. A setup report directory may remain; no promise of an artifact-free failed invocation is invented. | P1 |
| C03 Preserve literal CSV content and expose malformed records | Component: `test_csv.py`; payload reading | Happy path / parsing failure | Real temporary CSV bytes; no model or publication fixture. | Read each body and inspect fields/headers, or its parsing failure. | UTF-8 with/without BOM; physically empty lines; blank and literal `NULL`/`NaN` fields; duplicate headers; unequal field counts; invalid quoting; empty/header-only content. | Literal field strings and duplicate headers remain available to assessment; named tokens are not silently converted to permitted nulls. Malformed quoting/width fails reading; empty/header-only data cannot become a publishable population. Raw bytes remain unchanged. | P1 |
| C04 Resolve only an explicitly published, consistent version | Component: `test_current_version.py`; current-output reading | Happy path / artifact protection | `previous_publication_factory`; independently seeded reference/provenance; real temporary paths. | Read valid, absent and broken current-output states. | Valid current pair; absent current reference with orphan candidate directories; invalid JSON; missing provenance/dataset; mismatched ID, partition or artifact reference. | Valid pair resolves with its producing source/rules and documented path base. No current reference means no current publication, even with orphan versions. Broken referenced metadata/pair fails contextually, not as unavailable data. Reading creates no partition or replacement and changes no artifacts. | P1 |

### Focused entrypoint matrix

| ID/title | Level/target | Category | Preconditions/fixtures | Steps | Test data | Expected result | Priority |
|---|---|---|---|---|---|---|---|
| E01 Select one root and load one configuration | Unit: `test_entrypoint.py`; `main` root/config selection | Happy path / boundary | Controlled loader/wrapper boundaries; temporary roots/CWD. | Invoke omitted, relative and absolute root choices; make the selected config unavailable. | Module-relative default root; explicit root; missing selected `config.yml`. | Select exactly root/config.yml once without fallback. Default selection is CWD-independent; relative override uses caller CWD. Read failure propagates before execution. Do not run the default binding against the working repository configuration. | P1 |
| E02 Prepare settings at the correct execution boundary | Unit: `test_entrypoint.py`; configuration binding | Invalid input / preparation | Fresh config variants; wrapper/source call recorders. | Vary shared and validation settings, then inspect forwarded arguments. | Missing/non-mapping sections; absent four validation keys; blank/non-string directories; invalid logging level; relative/absolute paths; lowercase `info`. | Invalid shared logging prevents wrapper setup. Validation-setting errors occur inside its callable with dotted-key context. Resolve relative paths against the root, keep absolute values, normalize the level and pass month/region values unchanged to source-owned validation. | P1 |
| E03 Preserve results/exceptions and explain effective inputs once | Unit: `test_entrypoint.py`; wrapper/source binding | Preservation / diagnostics | Explicit source result or known exception; capture wrapper arguments and effective-settings record. | Invoke with normal mixed reports, then a source exception. | Unavailable/skipped/published report list; known error; configured relative directories. | Wrapper name is validation; same result or exception is preserved without interpreting monthly outcomes. Log effective root/config, months, region, directories and logging settings once, retaining configured relative representations. Do not assert complete diagnostic text. | P1 |
| E04 Keep CLI parsing and imports separate from execution | Unit: `test_entrypoint.py`; module boundary | Happy path / invalid input / isolation | Isolate config/pipeline boundaries so module checks cannot use working data. | Import modules and exercise CLI argument arrangements. | Ordinary import; zero/one root; extra root/unknown option; help. | Import performs no pipeline/config/log setup or process-argument parsing. CLI accepts only the optional root selector; help exits without execution and invalid extra arguments are rejected before execution. No HTTP or working-project artifact changes. | P1 |

### Integration matrix

All rows belong to `integration/test_validation_pipeline.py` and invoke the real
`main(project_root=temporary_root)`. Keep normal collaborators real; I05/I06
inject only their specific JSON write failure. Known exception objects must
propagate unchanged. No source or output is taken from the working project.

| ID/title | Level/target | Category | Preconditions/fixtures | Steps | Test data | Expected result | Priority |
|---|---|---|---|---|---|---|---|
| I01 Publish the base historical and ongoing snapshots | Integration: `main` | Happy path / permitted missingness | B; fresh temporary project, no previous validation output. | Invoke once; read returned reports, saved JSON, current references, provenance, Parquet and finalized log artifact. | October/November/December in that order. | Return/persist published, published, unavailable in order under one invocation ID. October has 8,928 normalized rows; November has the explicit three-row result with distinct missingness findings. Both Parquets have five columns, numeric `float64`, UTC+10 times, Snappy and no extra index column. December has a report but no partition. Current references and source provenance agree; raw/config bytes unchanged; success log finalized. | P1 |
| I02 Continue after an invalid selected payload | Integration: `main` | Quality failure / continuation | B in a fresh project; no previous validation output. | Replace one November numeric field before execution, invoke, and inspect all month outcomes. | November first price becomes `bad`; October remains valid; December remains unavailable. | Published, skipped, unavailable in requested order. November's report identifies `numeric_invalid` and selected source; November/December create no partitions or versions. October remains published; raw inputs are unchanged by validation; execution finalizes a success log. | P1 |
| I03 Publish a newer saved source without altering history | Integration: repeated `main` calls | Versioning / provenance | B; first real invocation publishes October. Retain snapshots of its artifacts, then add valid R2. | Invoke again for October only; compare current and historical records. | R2's later receipt and first price `75` instead of `50`. | Distinct invocation/version ID; October current selects the new complete pair and Parquet contains the changed price. Report source is R2 and previous-version provenance identifies the first output/source. Earlier dataset, provenance and finalized report bytes remain unchanged; each execution has a success log. | P1 |
| I04 Retain the old output when the newest source is invalid | Integration: repeated `main` calls | Quality failure / no fallback | First real invocation publishes October from R1; then add invalid newer R2. | Validate October again; inspect selected versus retained provenance and unchanged current artifacts. | R2's first price is `bad`; older R1 remains readable and valid. | New report is skipped, identifies selected R2 and retained previous R1-derived output, and states no replacement. No new candidate version is created; current reference/old files unchanged. Do not fall back to R1 and publish a new version. Normal completion has a success log. | P1 |
| I05 Fail before the current-reference publication point | Integration: `main` plus targeted current-reference write failure | Persistence failure / artifact protection | Valid saved October/November sources; previous October publication arranged independently. | Validate October then November; inject an error before replacing October current.json. | Known write exception for current.json; other operations real. | Same error propagates; October's old reference and published files remain intact. New complete candidate pair and prepared report may remain, without a published claim or automatic cleanup. November has no report/new partition from this invocation. Execution finalizes an error log. | P1 |
| I06 Fail after publication but before report finalization | Integration: `main` plus targeted published-report write failure | Persistence failure / committed output | Same input/history shape as I05. | Allow October reference replacement, then fail its published-report write before replacement. | Known write exception when finalizing the month's report; prepared report already saved. | Same error propagates. October current points to the new complete dataset/provenance; saved report remains prepared and previous historical artifacts remain intact. No implicit rollback or false no-replacement claim. November is not processed. Execution finalizes an error log. | P1 |

Integration log checks cover the appropriate finalized `.success.log` or
`.error.log` for each execution, not exact generated filenames or every message.
Normal skipped/unavailable reports are not execution failures. Generic logging
restoration, competing finalization failures and YAML-loader internals remain
separate generic-suite work; shared atomic-writer algorithms remain covered by
their own suite rather than duplicated here.

Across cases, assert requested inputs/order and raw/config bytes are preserved,
and that published historical artifacts are not modified. Do not freeze UUIDs,
wall-clock timestamp values, incidental dictionary ordering or temporary file
names. Interpret row counts alongside unique membership and null findings, not
as a substitute for coverage.

### Verification status and remaining limits

The tree and factories are implemented, and all 26 matrix families are covered
by 180 parameterized cases. The tests were drafted with AI assistance from this
contract, using independent synthetic artifacts and expected results. Production
interfaces were inspected to arrange calls; test failures were diagnosed without
changing production behavior or deriving expectations from function bodies.

On 2026-11-12, the project Python 3.12.16 interpreter executed:

```powershell
python -B -m pytest tests/test_validation -p no:cacheprovider -q
# 180 passed
python -B -m pytest tests -p no:cacheprovider -q
# 378 passed: 180 validation cases plus 198 ingestion/shared-writer cases
```

The sandboxed attempt encountered fixture setup errors and was stopped; completed
runs used approved access to pytest's temporary directory. Checks used temporary
projects only, with a guard rejecting live HTTP. No working-project dataset or
pipeline was used. Earlier temporary implementation checks and the earlier
198-test regression result are historical evidence, separate from these permanent
test-suite results; execution is not independent human acceptance.

Expected results remain governed by sections 2-3. Exact exception classes for
direct helper/record misuse are not fixed by this matrix; assert rejection and
state preservation without inventing a narrower requirement. If another missing
requirement emerges, flag it rather than copying implementation behavior into
the expected result. Cleanup/recovery/concurrency, demand-lineage research and
model-readiness thresholds remain outside this test plan's feature scope.
