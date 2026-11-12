# Monthly AEMO ingestion contract

Status: Implemented
Last updated: 2026-11-11

## Decision memo

This is a retrospective summary of decisions already made, recorded following
[the ingestion workflow review](../.agents/review/2026-11-11-ingestion.md).
It explains the rationale; sections 1-5 define the required behavior.

- **Goal:** Obtain traceable monthly source responses for the offline experiment
  while keeping acquisition understandable and bounded.
- **Decisions and reasons:**
  - Preserve raw response bytes and every saved copy, including duplicate
    content, so retrieval provenance is retained without CSV reserialization.
  - Separate validation from retrieval so extraction and quality checks can be
    understood and rerun independently. Saved content is not accepted data.
  - Continue after expected monthly download/save failures because other saved
    months remain useful. Stop on setup or manifest failure because subsequent
    work must not proceed without recorded provenance.
  - Distinguish the run's saved-month outcome from generic execution success.
    The source decides when to raise; the logging wrapper remains reusable.
- **Alternatives/deferred:** Ingestion-time deduplication, reconciliation and
  interleaved quality validation are deferred. Duplicate storage and a separate
  validation pass are accepted trade-offs for the MVP; continuous operation is
  outside scope.
- **Open questions:** Validation discovery, data eligibility and quality reports
  belong to the later validation contract. Exact exceptions for direct
  record-method misuse remain unspecified as noted in section 5.

## Feature walkthrough

The implemented flow starts with a list of months, one region and a raw-data
root. Ingestion creates a new run directory and persists its initial manifest.
For each month it records an attempt before requesting the response, saves a
complete HTTP-200 body, and persists either a saved or expected failed outcome
before attempting the next month. It then persists and returns the run outcome.

When used through the configured entrypoint, root/config preparation and generic
execution logging surround this flow. The diagram below describes ingestion
itself; the [entrypoint walkthrough](entrypoint.md#feature-walkthrough) explains
that surrounding lifecycle.

**Execution flow.** The dates and identifiers are illustrative. Expected monthly
failures continue only after their outcome is persisted; setup and unexpected
errors propagate, including where those paths are not individually drawn.

```mermaid
---
config:
    layout: elk
    themeVariables:
        fontSize: '26px'
---
flowchart TD
    A["Start ingestion run R1<br/>Region: VIC1<br/>Months: October and November 2026"]
    A --> B["Validate inputs<br/>Create a unique run directory"]
    B -- Failure --> STOP["Stop and propagate exception<br/>Keep previously saved artifacts"]
    B -- Success --> C["Initialize run manifest in memory<br/>Run status: in_progress"]
    C --> P0["Persist initial manifest"]

    P0 -- Success --> NEXT{"Any requested months left?"}
    P0 -- Failure --> STOP

    NEXT -- Yes --> START["Select next month<br/>Add request record: in_progress"]
    START --> P1["Persist manifest before requesting"]
    P1 -- Failure --> STOP
    P1 -- Success --> REQUEST["Request the monthly payload"]

    REQUEST --> DOWNLOADED{"Complete HTTP-200 response?"}
    DOWNLOADED -- "RequestException or non-200" --> DOWNLOADFAIL["Record request outcome<br/>failed; stage: download<br/>Preserve available HTTP metadata"]

    DOWNLOADED -- Yes --> SAVE["Publish complete response bytes<br/>Never overwrite an existing raw payload"]
    SAVE --> SAVED{"Payload publication succeeded?"}

    SAVED -- "No: OSError" --> SAVEFAIL["Record request outcome<br/>failed; stage: save<br/>Include error details"]
    SAVED -- Yes --> SUCCESS["Record request outcome<br/>saved; include payload path,<br/>retrieval metadata and byte count"]

    DOWNLOADFAIL --> P2["Persist manifest with request outcome"]
    SAVEFAIL --> P2
    SUCCESS --> P2

    P2 -- Failure --> STOP
    P2 -- Success --> NEXT

    NEXT -- No --> FINISH["Set completion time and final run status<br/>All saved: succeeded<br/>Some saved: partial<br/>None saved: failed"]
    FINISH --> P3["Persist final manifest"]
    P3 -- Failure --> STOP
    P3 -- Success --> RETURN["Return RunManifest<br/>Validation is started separately"]
```

**Worked example:** A synthetic run requests October and November 2026 for
VIC1. Each response is fully received with HTTP 200 and saved as unchanged bytes
under its request ID. Both request records are `saved`, and the final manifest
and returned `RunManifest` are `succeeded`.

**Failure variation:** October is saved but November returns HTTP 404. Ingestion
records November's download failure and available HTTP metadata, then persists
and returns `partial`. October's payload remains available. When the configured
entrypoint completes normally, including log finalization, it produces a success
execution log even though this run is partial.

These dates and outcomes are illustrative, not evidence of actual retrieval.
Saved HTTP-200 content may still be malformed CSV. Data validation is a later
operation. A setup, manifest-persistence or unexpected failure instead propagates
under the rules in section 3; no cross-file rollback is promised.

This walkthrough describes implemented behavior checked by static source review.
Detailed interfaces, state meanings and failure guarantees follow below.

## 1. What are we building?

Collect monthly AEMO price-and-demand responses for the
[offline battery-scheduling experiment](../docs/project-reference.md). Preserve
the downloaded bytes and enough provenance to identify what was requested, when
it was retrieved, where it was saved, and which requests failed.

A failed monthly request must not invalidate earlier saved responses or prevent
later months from being attempted, provided outcomes can still be recorded.
CSV parsing and data validation happen separately. A saved response is evidence
of retrieval, not evidence that its observations are suitable for modelling.

For example, a run requesting October and November may save October and fail to
retrieve November. October remains available, the November failure is recorded,
and the completed run is `partial`. These months are illustrative, not selected
training or evaluation periods.

This document defines observable requirements. The linked source files implement
the contract; private algorithms and helper arrangements are not requirements.

## 2. What do the inputs, outputs and states mean?

**Inputs.** A run accepts a nonempty list of distinct month strings in strict
`YYYY-MM` form, one region, and a raw-data root directory. Valid calendar years
are `0001` through `9999`. Preserve the supplied month order. Future months are
allowed; source availability is determined by the response, not by rejecting the
date in advance. Supported regions are exactly `NSW1`, `QLD1`, `SA1`, `TAS1`,
and `VIC1`, without case normalization.

**Run and request.** One run is one ingestion invocation for that month list and
region. One request is one attempt to retrieve one month's response. Attempt
each requested month once per run; retries require a later invocation. Run IDs
identify separate invocations, and request IDs distinguish attempts within a run.

**Artifacts.** Each invocation owns a new run directory; an existing run must
never be reused or overwritten. The raw-data root may already exist.

```text
<raw_data_directory>/<run_id>/
├── manifest.json
└── payloads/
    └── <request_id>.csv
```

Retain each successfully retrieved and published response, including content
identical to an earlier response. Preserve the bytes exposed by the HTTP client
without text conversion, row sorting, or CSV reserialization. This does not
require archiving the compressed network stream. A `.csv` filename does not
guarantee valid CSV: HTTP-200 bodies may be empty, malformed, or unexpected HTML.

**Manifest information.** `RunManifest` is the public run summary, containing
`RequestRecord` entries. Its persisted JSON representation has schema version
`1` and retains the following information:

| Scope | Required information |
|---|---|
| Run identity and inputs | `schema_version`, `run_id`, `region`, ordered `requested_months` |
| Run lifecycle | `started_at`, `finished_at`, `status`, and the `requests` collection |
| Request identity and inputs | `request_id`, `month`, `region`, requested `url` |
| Request lifecycle | `started_at`, `response_received_at`, `finished_at`, `status` |
| Retrieval and publication | `http_status`, `payload_path`, `byte_count` |
| Failure explanation | `failure_stage`, `error_type`, `error_message` |

Record lifecycle times as timezone-aware UTC values, serialized as ISO timestamp
strings. They describe the retrieval process, not market intervals inside the
payload. Request `started_at` marks the attempt beginning; `response_received_at`
marks receipt of a complete response body; `finished_at` marks the terminal
download/save outcome. Run completion time is available only when processing
finishes normally. Metadata not available for an outcome is `None` in the public
record and `null` in JSON. A transport failure may have no HTTP status or response
receipt time. Preserve available HTTP metadata for a non-200 response.

A saved record includes its byte count and payload path relative to its run
directory. Failure records identify `download` or `save` as the stage and retain
an error type and message. They do not claim that a payload was successfully
published. These requirements define the information exposed, not a private
object layout or update mechanism.

| Request status | Meaning |
|---|---|
| `in_progress` | An attempt has started but no terminal outcome has been recorded. |
| `saved` | A complete HTTP-200 response was received and its payload was published successfully. |
| `failed` | An expected download or save failure was recorded. |

New request records start `in_progress`. Each transitions once to `saved` or
`failed`; terminal outcomes cannot be changed to another outcome for that attempt.

| Run status | Meaning |
|---|---|
| `in_progress` | No completed run outcome has been recorded. |
| `succeeded` | Every requested month was saved. |
| `partial` | At least one requested month was saved and at least one failed. |
| `failed` | Every requested month failed. |

The three completed statuses describe normal results. Returning a `failed`
manifest is distinct from raising an exception. An `in_progress` artifact may
remain after interruption; it is not proof that a process is still running.

## 3. What behavior is required?

**Retrieval and persistence.** Validate inputs before creating artifacts or
issuing requests. Persist the initial run manifest before the first request.
Persist an `in_progress` request record before issuing that request, and persist
its terminal outcome before proceeding to the next month. After all attempts,
persist the completed run outcome before returning the corresponding
`RunManifest`. Saved months remain usable independently of other request outcomes.

**Failure handling.** Apply these rules without swallowing unexpected errors:

| Condition | Required behavior |
|---|---|
| Invalid input type or value | Raise `TypeError` or `ValueError`; create no ingestion artifacts and issue no requests. |
| Download raises `requests.RequestException`, or the response status is not exactly 200 | Record a `download` failure and available response metadata; persist the outcome and continue. |
| Payload publication raises `OSError` | Record a `save` failure; persist the outcome and continue. |
| Run-directory setup fails | Propagate the error; do not start monthly requests. A partial setup directory may remain. |
| Any manifest persistence fails | Propagate the error immediately; do not issue further requests or report normal completion. |
| Any other unexpected exception | Propagate it; do not relabel it as an expected monthly failure. |

Preserve available HTTP status information from exception-attached responses as
well as returned responses. A status alone does not prove that the complete body
was received: leave `response_received_at` unavailable unless complete receipt
is known. Preserve any receipt time already recorded for a complete response.

Record request failures in the manifest with month, region, run and request
identity. Log `run_id` once at ingestion start. Subsequent ingestion messages
identify month/region or report the run outcome without repeated `run_id` or
`request_id` fields; artifact paths may naturally contain those identifiers.
Emit start, save and completion events at `INFO`, partial completion at `WARNING`,
and handled monthly failures at `ERROR` with exception context.
Logging configuration belongs to the caller; importing ingestion must not start
a run, configure handlers, or create artifacts.

**File-publication guarantees.** Readers of a destination must not observe a
partially published file. Raw destinations are create-only: an existing payload
must remain unchanged and the attempted overwrite must fail. JSON manifests may
be replaced, but a failure before publication must preserve the previous version.
Writers require existing parent directories and propagate publication errors.
Temporary artifacts, if used, should be cleaned up where possible; cleanup errors
must not mask the original failure or turn successful publication into a false
save failure. Ordinary failures while emitting cleanup diagnostics must not
change the publication result or replace its original exception either.

These are per-file guarantees, not a transaction spanning the payload and
manifest. Interruption can leave an incomplete run directory, a payload without
a persisted successful reference, or an unfinished manifest. Automatic recovery
is outside this contract. No particular publication algorithm is required.

**Public function contracts.** The declarations below specify externally visible
behavior. Implementations live in [the ingestion module](../src/ingestion.py).

```python
def validate_ingestion_inputs(months: list[str], region: str) -> None:
    """Accept the month/region inputs defined in section 2 without modifying them.

    Return None for valid inputs. Raise TypeError for incorrect argument/entry
    types and ValueError for invalid values or duplicates. Perform no I/O.
    """
    ...


def request_aemo_data(
    year: int,
    month: int,
    region: str,
    *,
    timeout: tuple[float, float] = (10.0, 60.0),
) -> requests.Response:
    """Retrieve the complete monthly response for a valid year/month and region.

    Return an unparsed Response, including non-200 responses so callers can
    record their metadata. Propagate input and transport errors. Timeout values
    are connect/read limits in seconds, not an overall download deadline.
    Do not save files, parse CSV, or retry the request.
    """
    ...


def create_run_directory(raw_data_directory: Path, run_id: str) -> Path:
    """Create and return a new run directory with its payloads subdirectory.

    Create missing root parents. Require a nonempty run ID that identifies one
    directory beneath the supplied root; reject path traversal/absolute IDs.
    Raise TypeError for a non-string ID, ValueError for an invalid ID,
    FileExistsError for an existing run path, or OSError for other setup errors.
    Never reuse existing data.
    """
    ...


def manifest_to_dict(manifest: RunManifest) -> dict[str, object]:
    """Return the version-1 JSON-compatible information defined in section 2.

    Serialize timestamps with their timezone offset, retain unavailable values
    as None, and preserve request/month order. Do not mutate the manifest or
    perform I/O. Changing the returned containers must not change the manifest.
    """
    ...


def persist_manifest(manifest: RunManifest, path: Path) -> None:
    """Publish the manifest's JSON-compatible representation at path.

    Require an existing parent. Expose only a complete new version, preserving
    the previous one if conversion or pre-publication writing fails. Propagate
    errors so the caller stops rather than continuing without provenance.
    """
    ...


def ingest(
    months: list[str],
    region: str,
    raw_data_directory: str | Path,
) -> RunManifest:
    """Collect one response per requested month and preserve every saved copy.

    Enforce the validation, publication, persistence and failure rules above.
    Perform real HTTP/filesystem operations and return the persisted completed
    RunManifest, including partial or failed results. Propagate fatal failures.
    Do not parse or validate payload contents.
    """
    ...
```

**Shared writer dependencies.** These interfaces are provided by
[the file utilities](../src/utils/file_utils.py); their guarantees apply wherever
they are used, independently of ingestion.

```python
def write_bytes_atomic(path: Path, payload: bytes) -> None:
    """Publish bytes unchanged at a new destination with an existing parent.

    Expose only complete content. Reject non-bytes input with TypeError and an
    existing destination with FileExistsError; never overwrite it. Propagate
    other filesystem errors. Return None after successful publication.
    """
    ...


def write_json_atomic(path: Path, data: dict[str, object]) -> None:
    """Publish UTF-8 JSON at a destination with an existing parent.

    Permit replacement, exposing only a complete new version. Reject values
    that cannot be represented as standard JSON; preserve the old destination
    on conversion or pre-publication failure. Propagate errors and return None
    after successful publication.
    """
    ...
```

### Ingestion entrypoint binding

[entrypoint/ingestion.py](../entrypoint/ingestion.py) connects configuration to
the callable ingestion contract. Run it with zero or one positional project-root
argument; pipeline and logging settings remain in YAML:

```text
python -m entrypoint.ingestion
python -m entrypoint.ingestion temp/root-ingestion-smoke-test-v2
```

Its default configuration is repository-root `config.yml`, located relative to
the entrypoint module, independently of the terminal's working directory. The
optional CLI argument or Python `project_root` keyword selects exactly
`<project_root>/config.yml` and supplies the base for relative directory values.
Resolve a relative supplied root against the caller's working directory; use an
absolute root directly. There is no config search or fallback. Read the file
once per execution. Reject additional positional arguments and unsupported
options before execution. Standard `-h`/`--help` displays usage without loading
configuration. Parse CLI arguments only at the module-invocation boundary.

```python
def main(*, project_root: Path | None = None) -> RunManifest:
    """Read the selected root's config.yml and execute ingestion under logging.

    Default to the repository root; an explicit root is resolved. Require the
    settings below, pass explicit arguments to source, and return its manifest
    unchanged. Configuration, setup, and unhandled execution errors propagate.
    Importing the module must not read config, configure logging, or ingest.
    """
    ...
```

| Required config key | Binding |
|---|---|
| `logging.directory` | Wrapper `log_dir`, resolved against the selected root when relative. |
| `logging.level` | Wrapper `level`, normalized to uppercase. |
| `ingestion.months` | Source `months`, passed unchanged for domain validation. |
| `ingestion.region` | Source `region`, passed unchanged for domain validation. |
| `ingestion.raw_data_directory` | Source `raw_data_directory`, resolved against the selected root when relative. |

Require mapping-valued `logging` and `ingestion` sections and every listed key.
Directory settings must be nonblank strings; absolute directory values are used
as supplied. Require a supported standard string logging level, accepted
case-insensitively, without falling back to the wrapper defaults.

File/YAML failures and invalid shared logging settings occur before invoking the
logging wrapper. They propagate without guaranteeing a finalized execution log.
Check the ingestion section, required ingestion keys, and raw-directory string
inside the wrapped callable. Missing/invalid configuration structure raises a
`ValueError` identifying the section or dotted key and config file. Delegate
month/region value rules to `ingest()`; do not duplicate them in the entrypoint.

The wrapped callable emits effective settings once at `INFO`: resolved project
root, config location, months, region, raw-data directory, logging directory,
and normalized level.
Display configured relative paths against the selected root, while passing
resolved directories to filesystem operations. Then invoke `ingest()` and return
the same `RunManifest`, including `partial` or `failed` results, without changing
the outcome or turning it into an exception or process exit code. Domain errors
can produce an execution log without producing ingestion artifacts.

The wrapper name is `ingestion`. Logging lifecycle, exception precedence and
handler cleanup follow the [generic entrypoint contract](entrypoint.md); the
entrypoint must not duplicate fatal traceback reporting. Live smoke execution
is separate from creating or importing the entrypoint.

**Execution flow.** See the [feature walkthrough](#feature-walkthrough) for
the ingestion diagram and worked example. The requirements above define its
persistence boundaries and failure policy.

## 4. What are we deliberately not building?

- CSV parsing, schema/value/coverage validation, timestamp transformation,
  modelling preparation, or acceptance of observations for an experiment.
- Deduplication, comparison of source revisions, reconciliation, or a canonical
  latest-month dataset. Preserve copies and provenance for a later stage.
- Automatic retries, resuming an interrupted run, orphan-file reconciliation,
  or a transaction combining multiple artifacts.
- Continuous refresh, scheduling infrastructure, cloud operation, or live
  trading integration.
- Per-setting CLI overrides beyond the optional project-root selector,
  alternative config discovery, or a generic execution logging
  implementation. The ingestion entrypoint binding above uses the separate
  generic entrypoint contract.

## 5. How will we know it is correct?

### Strategy and status

The test suites and fixtures below are implemented in
[tests/test_ingestion/](../tests/test_ingestion/) and
[tests/test_utils/](../tests/test_utils/). The matrices define expected behavior
and coverage; they are not an execution-results report. Expected behavior comes
from sections 2-3 and the execution flow above. Source inspection can help arrange
a case, but must not substitute current implementation behavior for the contract.

Use pytest and Arrange, Act, Assert (AAA): establish explicit inputs and controlled
dependencies, invoke the public interface, then check the agreed outcomes. A row
may represent a parameterized family when each input's expected result is clear.
Use stable row IDs when naming or documenting the tests.

- Unit tests of orchestration check coordination and state, with HTTP and disk
  boundaries replaced. Ordinary records and pure helpers can remain real.
  Capture persisted state snapshots, not references to a manifest that continues
  changing. Check contractual persistence ordering rather than private helper
  arrangements or a fixed total number of internal calls.
- Filesystem-component tests use real temporary directories and public writer
  or directory interfaces. Inject particular failures where required; do not
  depend on operating-system permission tricks or mandate a publication algorithm.
- Representative integration tests call the real `main(project_root=...)` with
  real config loading, logging, ingestion, serialization and writers. Replace
  only HTTP. Assert that returned results, saved JSON and payloads agree.
- Preserve supplied month contents/order, configuration values and downloaded
  bytes. Record lifecycle state intentionally changes; blanket immutability is
  not an expectation. Do not freeze UUID values, full log text, timestamps,
  private helper names or temporary filenames.

P1 identifies principal behavior, artifact protection and failure regressions.
P2 identifies additional formatting/calendar permutations. These priorities
describe coverage importance, not implementation or execution status.

### Directory layout and commands

```text
tests/
├── test_ingestion/
│   ├── conftest.py
│   ├── unit/
│   │   ├── test_inputs.py
│   │   ├── test_http.py
│   │   ├── test_records.py
│   │   ├── test_manifest.py
│   │   ├── test_orchestration.py
│   │   └── test_entrypoint.py
│   ├── component/
│   │   └── test_run_directory.py
│   └── integration/
│       └── test_ingestion_pipeline.py
└── test_utils/
    └── test_file_utils.py
```

Run these commands from the repository root:

```powershell
python -m pytest tests/test_ingestion
python -m pytest tests/test_utils
python -m pytest tests/test_ingestion tests/test_utils
```

In the matrices, unit and component filenames are relative to their respective
folders under `tests/test_ingestion/`. Integration rows belong to
`integration/test_ingestion_pipeline.py`. Shared writer rows belong to
`tests/test_utils/test_file_utils.py`; writer tests do not import ingestion's
fixtures. Generic YAML-loader and logging-wrapper suites remain separate future
work under the generic execution contract, not additional requirements here.

### Fixtures and test data

Custom ingestion fixtures live in `tests/test_ingestion/conftest.py`. Each case
receives fresh mutable settings and independent records; fixture reuse must not
share run state between tests.

| Fixture / resource | Responsibility and relevant inputs | Isolation boundary |
|---|---|---|
| `project_factory` | Create a project beneath `tmp_path` with UTF-8 `config.yml`. Defaults: months `['2026-09', '2026-10']`, region `VIC1`, raw directory `data/raw`, logging directory `logs`, level `INFO`. Allow explicit changes/removal of settings for negative cases. | Never read or change the repository config or use its runtime directories. |
| `response_factory` | Produce a complete response with explicit status, URL and exact body bytes. Allow a response to be attached to a download exception without claiming complete receipt. | Supply opaque synthetic bytes; no CSV parser or real dataset is required. |
| `http_stub` | Map expected URLs to responses or exceptions, record requests and supplied timeouts, and reject any unexpected URL without network access. | Replace the HTTP boundary; keep downstream collaborators real in integration tests. |
| `manifest_factory` | Construct independent request/run states with explicit IDs and timezone-aware UTC times, covering in-progress, saved and failed records. | In-memory setup for lifecycle and conversion tests; no filesystem effects. |
| `tmp_path` | Provide per-test temporary roots and real artifact locations. | All test-created config, payload and log files remain inside temporary resources. |
| `monkeypatch` | Temporarily replace external boundaries, inject faults or change the working directory for a root-resolution case. | Restore replacements and working-directory changes afterward. |

Writer tests use their own `tmp_path` and controlled fault setup; they do not need
a project config, HTTP response or ingestion manifest fixture.

Named data used below:

- `M2`: `['2026-09', '2026-10']`; `M3`: `['2026-08', '2026-09', '2026-10']`.
  All default regions are `VIC1` unless the row varies them. These are synthetic
  test choices, not selected training/evaluation dates.
- `P_A`: `b'REGION,RRP\r\nVIC1,12.50\r\n'`; `P_B`:
  `b'REGION,RRP\r\nVIC1,-5.00\r\n'`. These small bodies do not claim to be full
  AEMO datasets. Empty bytes and HTML are also deliberate retention cases.
- Missing HTTP metadata is `None` in records and `null` in JSON. For timestamps
  generated by ingestion, check timezone-aware UTC representation and presence
  appropriate to the outcome, not an exact wall-clock value.

### Ingestion unit and filesystem-component matrix

| ID/title | Level/target | Category | Preconditions/fixtures | Steps | Test data | Expected result | Priority |
|---|---|---|---|---|---|---|---|
| V01 Accept valid inputs | Unit: `test_inputs.py`; `validate_ingestion_inputs` | Happy path | Retain original month-list contents. | Validate each region with one/multiple months and an unsorted list. | `M2`, `['2026-10', '2026-09']`; each of `NSW1`, `QLD1`, `SA1`, `TAS1`, `VIC1`. | Return `None`; contents/order unchanged; no I/O. | P1 |
| V02 Reject empty, repeated or unsupported values | Unit: `test_inputs.py`; validator | Invalid input | Companion arguments valid. | Validate each case separately. | `[]`; repeated `2026-09`; regions `VIC`, `vic1`, empty string. | `ValueError`; supplied contents unchanged; no I/O. | P1 |
| V03 Reject wrong argument/entry types | Unit: `test_inputs.py`; validator | Invalid input | Companion arguments valid. | Validate each type variation. | Months `None`, a string or tuple; list containing `None` or an integer; region `None` or an integer. | `TypeError`; supplied mutable values unchanged; no I/O. | P1 |
| V04 Enforce strict formatting/calendar values | Unit: `test_inputs.py`; validator | Invalid input / boundary | Valid region. | Validate each malformed month. | `2026-9`, `26-09`, `2026-00`, `2026-13`, `0000-01`, `10000-01`, surrounding whitespace. | `ValueError`; no normalization or input mutation. | P2 |
| V05 Accept calendar extremes and future months | Unit: `test_inputs.py`; validator | Boundary | Valid region; no source availability assumption. | Validate each list without making requests. | `['0001-01']`, `['9999-12']`; the latter also exercises a future month. | Return `None`; future availability is not an input-validation decision. | P2 |
| H01 Construct monthly request and forward timeout | Unit: `test_http.py`; `request_aemo_data` | Happy path | HTTP boundary records arguments and returns a response. | Request a month with default and explicit timeouts. | Year `2026`, month `9`, `VIC1`; default `(10.0, 60.0)` and explicit `(1.0, 2.0)`. | Request `https://www.aemo.com.au/aemo/data/nem/priceanddemand/PRICE_AND_DEMAND_202609_VIC1.csv` with the selected timeout; no retries or saving. | P1 |
| H02 Return unparsed responses, including non-200 | Unit: `test_http.py`; request helper | Happy path / boundary | `response_factory`; HTTP stub. | Call helper and inspect returned response/body. | Statuses `200`, `204`, `404`, `503`; `P_A` or HTML body. | Return the response without parsing/changing status or bytes; non-200 alone does not raise. | P1 |
| H03 Propagate transport exceptions | Unit: `test_http.py`; request helper | Failure handling | HTTP boundary raises a known exception object. | Call helper once. | `requests.Timeout`, `requests.ConnectionError`. | Same exception propagates; no retry or artifact writing. | P1 |
| H04 Reject invalid request inputs before HTTP | Unit: `test_http.py`; request helper | Invalid input | HTTP call recorder. | Call with one invalid input at a time. | Wrong year/month types; year `0`; month `0`/`13`; unsupported region. | Input error propagates before any HTTP call; values are not normalized. Apply the documented type/value distinction where specified. | P1 |
| R01 Start independent records in progress | Unit: `test_records.py`; records | Happy path / isolation | `manifest_factory`; two independent runs. | Create runs, add a request to one, inspect both. | Distinct IDs; valid month/region/time inputs. | New records/runs start `in_progress`; request inputs and identity retained; adding to one run does not affect the other. | P1 |
| R02 Preserve terminal request outcomes | Unit: `test_records.py`; request lifecycle | Happy path / failure handling | One complete HTTP-200 response and one download failure. | Finish requests as saved/failed, then attempt another terminal transition. | `P_A` byte count; known failure details. | Saved/failed information matches its outcome; subsequent terminal change is rejected without altering the recorded outcome; lifecycle methods perform no disk I/O. | P1 |
| R03 Derive completed run statuses | Unit: `test_records.py`; run lifecycle | Happy path / failure handling | Requested months and independent request records. | Attempt completion with complete and incomplete request outcomes. | All saved; saved/failed; all failed; missing attempt; in-progress attempt. | Complete sets derive `succeeded`, `partial`, `failed`; incomplete sets cannot claim a completed run. | P1 |
| R04 Protect one-attempt identity | Unit: `test_records.py`; run lifecycle | Invalid state | Run with an existing request. | Attempt another request for the same month or using the same ID; attempt an unrequested month. | Repeated month, repeated ID across different months, month outside requested list. | Reject the invalid addition without adding/changing records; preserve one attempt per requested month. | P1 |
| M01 Convert agreed manifest information | Unit: `test_manifest.py`; `manifest_to_dict` | Happy path | `manifest_factory` with explicit expected field values. | Convert representative in-progress and completed manifests. | Version `1`, UTC times, ordered months/requests, saved/failed metadata and unavailable fields. | JSON-compatible dictionaries expose section-2 information, ISO offsets and `None` values in the agreed order; original records unchanged. | P1 |
| M02 Return independent containers | Unit: `test_manifest.py`; conversion | Preservation | Manifest with at least one request. | Convert, then modify returned month/request lists and nested dictionaries. | Replace a returned field and append/remove a returned item. | Original manifest and record information unchanged. | P1 |
| M03 Delegate publication and propagate failures | Unit: `test_manifest.py`; `persist_manifest` | Happy path / failure handling | Capture JSON-writing boundary; retain original manifest. | Persist normally, then inject a known writing error. | Explicit manifest/path; known `OSError`. | Supply the agreed information and destination to the writer without mutating records; return normally on success and propagate the writing exception unchanged on failure. | P1 |
| O01 Return each completed run outcome | Unit: `test_orchestration.py`; `ingest` | Happy path / failure handling | Real records; controlled HTTP, payload-save and manifest boundaries. | Ingest each response arrangement. | `M2`; `[200, 200]`, `[200, 404]`, `[404, 503]`. | Return `succeeded`, `partial`, `failed` respectively; every requested month attempted once in supplied order; inputs unchanged; returned state matches final persisted snapshot. | P1 |
| O02 Continue after recoverable monthly failures | Unit: `test_orchestration.py`; ingestion | Failure handling | Three requested months; first/last succeed. | Fail the middle month separately at download and save stages. | `M3`; non-200, `Timeout`, payload-save `OSError`. | Earlier saved outcome retained; middle failure stage/details recorded and persisted; later month attempted; run returns `partial`. | P1 |
| O03 Preserve status without inventing receipt | Unit: `test_orchestration.py`; ingestion | Failure regression | Download exception with optional attached response; capture state snapshots. | Ingest each metadata arrangement. | No response; attached status `302` or falsey error response `404`; separately, a complete returned `404`. | Missing response leaves status/time unavailable; attached response retains status without an invented complete-receipt time; complete returned response retains status and its recorded receipt time. | P1 |
| O04 Observe persistence boundaries | Unit: `test_orchestration.py`; ingestion | Coordination | Event recorder with independent manifest snapshots. | Ingest successful and failed requests; inspect state at each outgoing request and normal return. | `M3`; success/failure/success. | Initial manifest precedes HTTP; each request is persisted `in_progress` before issuing it; each outcome is persisted before the next request; completed run state is persisted before return. Assert these guarantees, not an exact total helper-call count. | P1 |
| O05 Stop on setup or manifest failure | Unit: `test_orchestration.py`; ingestion | Failure handling | Inject one known failure per parameterized case. | Fail setup or the selected persistence boundary. | Setup; initial manifest; pre-request manifest; outcome manifest; final manifest. | Same exception propagates; no requests after failure; no HTTP for setup/initial/pre-first-request failure; final-persistence failure occurs after attempted months but prevents normal return. Previously saved artifacts are not rolled back. | P1 |
| O06 Propagate unexpected failures | Unit: `test_orchestration.py`; ingestion | Failure handling | Monthly boundary raises an unexpected exception. | Ingest with a `RuntimeError` during download or payload saving. | `M3`; known exception on the middle month. | Same exception propagates; later month not requested; do not relabel unexpected errors as recoverable download/save failures. Unfinished state may remain. | P1 |
| O07 Reject invalid inputs before setup | Unit: `test_orchestration.py`; ingestion | Invalid input | Record setup, HTTP and writing boundary use. | Call ingestion with invalid month/region arguments. | Representative V02/V03 inputs. | Documented `ValueError`/`TypeError` propagates; no run creation, HTTP or ingestion artifact writing; inputs unchanged. Detailed formatting variations remain in validator tests. | P1 |
| D01 Create fresh run layout | Component: `test_run_directory.py`; `create_run_directory` | Happy path | Real `tmp_path`; missing or existing raw root. | Create a run with a new ID. | Nested missing root; existing root; simple nonempty run ID. | Return the run path beneath the supplied root; create missing root parents and `payloads/`; existing root contents retained. | P1 |
| D02 Refuse run-path reuse | Component: `test_run_directory.py`; directory creation | Artifact protection | Existing run directory with sentinel bytes. | Create the same run again. | Same root and run ID. | `FileExistsError`; sentinel and existing artifacts unchanged; no reuse or overwrite. | P1 |
| D03 Reject invalid IDs without setup | Component: `test_run_directory.py`; directory creation | Invalid input / boundary | Absent candidate raw root. | Attempt creation for each invalid ID. | `None`/integer; empty/blank string; `.`/`..`; traversal, slash/backslash and absolute-path IDs. | Non-string IDs raise `TypeError`; invalid string IDs raise `ValueError`; create no run/root artifacts and do not escape the supplied root. | P1 |

### Entrypoint and integration matrix

Focused entrypoint unit cases may replace the wrapper/source boundaries to
inspect argument preparation. This is different from the integration rows,
which retain those real collaborators and replace only HTTP.

| ID/title | Level/target | Category | Preconditions/fixtures | Steps | Test data | Expected result | Priority |
|---|---|---|---|---|---|---|---|
| E01 Select exactly one config root | Unit: `test_entrypoint.py`; `main` | Happy path / boundary | Controlled config loader and execution boundary; temporary working directory for relative cases. | Invoke each root choice, then make selected config unavailable. | Omitted root; relative root; absolute root; missing selected `config.yml`. | Default root is module-relative regardless of CWD; relative override uses caller CWD; absolute override selects that root; load exactly root/config.yml once with no fallback; missing-file error propagates before pipeline execution. | P1 |
| E02 Reject invalid shared logging settings | Unit: `test_entrypoint.py`; preparation | Invalid input | Config variations; wrapper/source call recorders. | Prepare each invalid configuration. | Missing/non-mapping `logging`; absent, non-string or blank directory/level; unsupported level. | Contextual `ValueError` identifies section/key and config; wrapper/pipeline not invoked and no logging artifacts created. | P1 |
| E03 Check ingestion settings inside execution | Unit: `test_entrypoint.py`; wrapped preparation | Invalid input | Valid logging configuration; controlled wrapper that invokes its callable. | Invoke with each pipeline configuration variation. | Missing/non-mapping `ingestion`; absent `months`, `region` or `raw_data_directory`; non-string/blank raw directory. | Configuration failure occurs inside wrapped preparation, before source invocation; contextual `ValueError`; month/region domain-value rules remain source-owned. | P1 |
| E04 Forward prepared inputs and preserve outcomes | Unit: `test_entrypoint.py`; binding | Happy path / failure handling | Capture wrapper/source arguments; retain original config values. | Invoke with relative/absolute directories and configured values; vary source result/error. | `M2`; `info`; relative or absolute directories; partial/failed result objects; known source exception. | Use wrapper name `ingestion` and normalized `INFO`; resolve relative directories against selected root; pass month/region unchanged for domain validation; preserve config, result identity and exception identity without interpreting run status. | P1 |
| E05 Log effective settings once | Unit: `test_entrypoint.py`; binding | Diagnostics | Prepared valid settings; record INFO calls from the wrapped preparation. | Invoke once and inspect the effective-settings record. | Selected root, `M2`, `VIC1`, `data/raw`, `logs`, `INFO`. | One effective-settings record contains resolved root, config location and prepared values; configured relative paths retain their representation. Do not assert the entire message text or every wrapper/source message. | P1 |
| E06 Respect module CLI boundary | Unit: `test_entrypoint.py`; module invocation | Happy path / invalid input | Isolate pipeline/config boundary so CLI checks cannot perform ingestion. | Invoke with each argument arrangement. | Zero/one positional root; two roots; unknown option; `-h`/`--help`. | Zero/one root selects default/override behavior; extra roots/unknown options rejected before execution; help displays usage without config loading, logging or ingestion. | P1 |
| E07 Keep imports free of execution | Unit: `test_entrypoint.py`; module imports | Isolation | Config, logging-setup, HTTP and artifact operations observable. | Import ingestion source and entrypoint without module execution. | Ordinary imports; no CLI invocation. | No config read, logging setup, pipeline execution, HTTP or filesystem artifact creation; importing does not parse process arguments. | P1 |
| I01 Save two configured months | Integration: `main` | Happy path | `project_factory`, real collaborators, HTTP stub. | Invoke real main; read returned manifest, JSON, raw files and finalized log names. | Default config; HTTP `200` with `P_A`/`P_B` for `M2`. | Two saved requests in supplied order; `succeeded`; exact bytes/counts and valid relative payload references; manifest inputs, identity, UTC metadata, unavailable values and outcomes agree with returned records; one finalized success log for this execution. | P1 |
| I02 Retain successes around a failed month | Integration: `main` | Failure handling | Temporary project requesting `M3`; only HTTP replaced. | Invoke with a failure between successful responses; inspect artifacts and request history. | Success/failure/success; middle failure separately returned `404` or network exception. | All three months attempted once; first/last payloads retained; middle download failure and available metadata recorded without a successful payload claim; returned/persisted `partial`; one finalized success log. | P1 |
| I03 Complete an all-failed run normally | Integration: `main` | Failure handling | Default temporary project; HTTP stub. | Invoke and inspect summary, manifest and artifacts. | `M2`; all requests return non-200 or raise network errors. | Returned/persisted run is `failed`; all failures represented; no saved payloads; execution returns normally with one finalized success log. | P1 |
| I04 Propagate domain input errors | Integration: `main` | Invalid input | Valid temporary logging config; invalid region. | Invoke real main and inspect effects. | Region `VIC`. | Source `ValueError` propagates; no HTTP or ingestion run/raw artifacts; wrapper creates one finalized error log for the execution. | P1 |
| I05 Stop invalid logging config before execution | Integration: `main` | Invalid input | Temporary config with an invalid shared setting. | Invoke real main and inspect effects. | Unsupported logging level. | Contextual `ValueError` before wrapper/pipeline execution; no HTTP, ingestion artifacts or execution log. This checks entrypoint ordering, not generic YAML-parser behavior. | P1 |
| I06 Retain identical responses across runs | Integration: `main` | Artifact protection | Same temporary project; snapshot artifacts from first run. | Invoke twice with identical content; compare both runs. | `M2`; `P_A` for both months in both invocations. | Distinct run identities/directories; each run retains both monthly payloads; previous manifests/bytes unchanged; each invocation has its own finalized success log. | P1 |
| I07 Retain opaque HTTP-200 bodies | Integration: `main` | Boundary / preservation | Temporary project; HTTP stub; no data validator. | Invoke with each body and inspect saved bytes. | One requested month; empty bytes, HTML, or bytes containing CRLF and a non-text byte. | Save the HTTP-200 body unchanged with the correct byte count and a saved outcome, regardless of CSV suitability; normal success execution log. | P1 |

For integration rows, check the appropriate single finalized `.success.log` or
`.error.log` per execution, not every log message or exact generated name. A
normal return with partial/failed run status is still execution success. Errors
before logging setup do not generally guarantee a finalized log. Detailed
logging restoration, interruptions, competing failures and finalization-failure
tests belong to the generic logging suite described in the entrypoint contract.

### Shared atomic-writer matrix

Every row below maps to `tests/test_utils/test_file_utils.py`. These public
dependency contracts are specified here because ingestion relies on them, but
the tests are owned by the shared-utilities suite. Use real temporary files for
artifact behavior and narrow fault injection for deterministic failure cases.
Publication visibility assertions concern the destination, not an exact staging
API, hard-link implementation, temporary filename or multi-file transaction.

| ID/title | Level/target | Category | Preconditions/fixtures | Steps | Test data | Expected result | Priority |
|---|---|---|---|---|---|---|---|
| W01 Publish exact raw bytes | Component: `write_bytes_atomic` | Happy path / boundary | Existing temporary parent; absent destination. | Write and read the destination. | `P_A`, empty bytes, CRLF and non-text bytes. | Return `None`; destination contains exactly the supplied bytes with no text/CSV conversion; only complete content is published. | P1 |
| W02 Reject raw overwrites and wrong types | Component: `write_bytes_atomic` | Invalid input / artifact protection | Existing sentinel destination for collision cases. | Attempt overwrite; separately submit non-bytes payloads. | Existing path with different new bytes; string, bytearray or `None`. | Existing destination raises `FileExistsError` and retains sentinel bytes; non-bytes raise `TypeError` without publishing/changing a destination. | P1 |
| W03 Publish and replace JSON | Component: `write_json_atomic` | Happy path | Temporary parent; absent or existing valid JSON destination. | Publish nested data and read as UTF-8 JSON; replace an existing version. | Nested dictionaries/lists, Unicode text, numbers, booleans and `None`. | Return `None`; decoded JSON matches supplied representable values; existing version replaced only by complete new content; input data unchanged. | P1 |
| W04 Reject non-JSON data without replacement | Component: `write_json_atomic` | Invalid input / artifact protection | Existing sentinel destination; repeat with absent destination. | Attempt serialization of each unsupported value. | Unsupported object/set, non-finite floats and a circular container. | Serialization error propagates; existing bytes unchanged and absent destination remains unpublished. Do not prescribe a more specific exception type than the writer contract. | P1 |
| W05 Preserve destinations on pre-publication faults | Component: both writers | Failure handling | Raw destination absent; JSON destination holds old bytes; controlled fault. | Fail writing or publication before successful publication. | Known `OSError`; test each writer separately. | Original exception propagates; raw destination remains unpublished; old JSON remains unchanged; no partial destination is exposed. | P1 |
| W06 Expose complete versions at publication | Component: both writers | Visibility / artifact protection | Controlled pause before publication; existing JSON version where applicable. | Inspect destination before allowing publication, then inspect afterward. | Distinct old/new bytes; absent raw destination. | Before publication, raw destination is absent and JSON retains the complete old version; afterward, complete new content is visible. No particular private staging mechanism is required. | P1 |
| W07 Keep cleanup diagnostics subordinate | Component: both writers | Failure regression | Inject cleanup `OSError`; vary successful/failed publication and working/failing diagnostic logging. | Invoke each writer with the selected fault arrangement. | Publication succeeds or raises a known exception; cleanup warning itself may raise an ordinary exception. | Successful publication remains success; original publication failure remains the same exception; cleanup/diagnostic failure cannot replace the result. Do not require removal of an artifact whose cleanup failed. | P1 |
| W08 Require an existing parent | Component: both writers | Failure handling | Missing destination parent beneath `tmp_path`. | Invoke each writer with valid payload data. | Bytes for raw writer; representable dictionary for JSON writer. | Filesystem error propagates; writers do not create the missing parent or publish a destination. | P1 |

### Contract limits and review checks

The matrices do not introduce recovery, retries, CSV validation, deduplication,
strict cross-file transactions, or crash/power-loss durability. In particular,
fatal persistence failure can leave saved payloads or an unfinished manifest;
tests must not invent rollback or recovery requirements.

Sections 2-3 define lifecycle semantics but do not fix exception classes/messages
for every direct record-method misuse. R02-R04 should verify rejected operations
and preserved state without copying incidental exception text/type from source.
If implementing those tests requires a more specific public error contract,
record that as an open requirement for review first. Similarly, exact HTTP-input
error classes not specified by the contract must not be inferred from current
implementation alone. Writer operation assumes the local filesystem supports
the required per-file publication guarantees; unsupported operations are errors,
not permission to overwrite raw files or silently weaken the contract.

Before adding or changing a test, confirm its expected result against sections 2-3 and
the generic execution contract where referenced. Keep fixture and case changes
traceable to the stable IDs. A passing suite establishes the tested
contracts under its controlled conditions, not data quality, live-source
availability, production readiness or the battery experiment's validity.

### Verification status

The ingestion and shared-writer suites are implemented. Prior implementation
verification reported 198 passing cases across the combined suites; this is
historical execution evidence, not a result from this documentation rewrite.

This restructuring was checked statically against the contracts and source.
No tests or live ingestion were executed for it. The matrix describes the
required coverage; passing these controlled tests does not establish live-source
availability or data-quality acceptance.
