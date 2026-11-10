# Monthly AEMO ingestion contract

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
