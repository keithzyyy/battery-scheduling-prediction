# Config-driven entrypoint and logging contract

Status: Implemented
Last updated: 2026-11-11

## Decision memo

This is a retrospective summary of decisions already made, recorded following
[the ingestion workflow review](../.agents/review/2026-11-11-ingestion.md).
It explains the rationale; sections 1-5 retain the execution contract.

- **Goal:** Provide a consistent config-driven way to run a pipeline, observe its
  execution and preserve its result or primary exception.
- **Decisions and reasons:**
  - Keep pipeline/logging settings in YAML for a simple invocation. Select one
    root deterministically, with an optional explicit override for alternative
    projects, so configuration and relative paths share a predictable base.
  - Give the generic wrapper explicit arguments and a callable. Entrypoints
    prepare settings; source functions retain their domain decisions.
  - Classify execution from ordinary exceptions escaping the callable or the
    wrapper's start/completion logging after setup. Returned summaries and
    handled error records cannot reliably represent generic execution failure.
  - Temporarily own execution handlers and restore caller logging so reusable
    modules, tests and interactive callers retain their logging configuration.
- **Alternatives/deferred:** Per-setting CLI overrides, config search/fallback,
  outcome inference from log severity and mandatory full YAML snapshots were
  not adopted. Concurrent/nested wrappers and continuous operation remain
  outside this contract.
- **Open questions:** Dedicated standalone config-loader and logging-wrapper
  test matrices/suites remain deferred. Pipeline-specific inputs and acceptance
  policy belong to each pipeline's binding and source contract.

## Feature walkthrough

The implemented entrypoint selects a root and reads exactly its `config.yml`.
It checks shared logging settings before starting the wrapper. The wrapper then
establishes console and file logging with a unique running log; its callable
prepares pipeline settings, logs effective values and invokes source logic.

On normal completion, the wrapper releases its handlers, restores caller logging,
finalizes a success log and returns the same result. An ordinary execution
exception follows the error path, preserving the original exception. The diagram
also shows setup failures, competing finalization failures and interruptions;
section 3 defines their exact precedence.

**Execution flow.** The diagram distinguishes configuration/setup failure,
callable and wrapper-owned logging outcomes, competing failures, and interruption. Labels state
required behavior rather than internal mechanisms.

```mermaid
---
config:
    layout: elk
    themeVariables:
        fontSize: '23px'
---
flowchart TD
    A["Run python -m entrypoint.pipeline [project_root]<br/>Use the default repository root or one supplied root"]
    A --> B["Read selected-root config.yml once without fallback<br/>Check safe YAML structure"]
    B -- Failure --> EARLY["Surface exception in terminal<br/>A finalized file log is not guaranteed"]

    B -- Success --> C["Require logging.directory and logging.level<br/>Check values and relative-path base"]
    C -- Invalid settings --> EARLY
    C -- Valid settings --> D

    subgraph WRAPPER["Generic logging wrapper"]
        D["Establish console and file logging<br/>Create a unique .running.log"]
        D -- Setup failure --> EARLY
        D -- Success --> E["Log execution start<br/>Prepare and log effective settings<br/>Display project-relative paths"]

        E -- Success --> F["Invoke selected source function<br/>Source owns domain validation and failure policy"]
        E -- "Escaping Exception" --> K
        E -- Interruption --> Q
        F --> G{"How did the callable finish?"}

        G -- Normal return --> H["Log normal completion"]
        H -- Success --> I["Release execution handlers and restore caller logging<br/>Finalize .success.log"]
        H -- "Escaping Exception" --> K
        H -- Interruption --> Q
        I -- Success --> J["Return the same result"]

        G -- "Escaping Exception" --> K["Report fatal traceback once<br/>Preserve the original execution exception"]
        K --> L["Release execution handlers and restore caller logging<br/>Attempt .error.log finalization"]
        L -- Success --> M["Re-raise the original exception"]

        I -- Finalization failure --> N["Propagate finalization error<br/>Log may remain unfinalized"]
        L -- Finalization failure --> O["Attach finalization details to original exception<br/>Re-raise the original exception"]

        G -- "KeyboardInterrupt or SystemExit" --> Q["Release execution handlers and restore caller logging<br/>Keep .running.log<br/>Attach any cleanup-failure context"]
        Q --> R["Re-raise the original interruption"]
    end
```

**Worked example:** An illustrative configured pipeline returns the summary
`{"status": "partial"}` normally. If wrapper start/completion logging and
finalization also succeed, the result is returned unchanged and the running log
becomes a success log. The wrapper does not interpret `partial` as execution
failure. The concrete ingestion binding returns a `RunManifest` rather than
this illustrative dictionary.

**Failure variation:** The callable raises a `ValueError` after logging starts.
The wrapper reports the fatal traceback once, attempts error-log finalization
and re-raises the same exception. A failure in wrapper-owned start/completion
logging is also an execution failure. If error finalization also fails, its
details are attached while the original execution exception remains primary.

Configuration or setup failure need not leave a finalized log. Interruptions
such as `KeyboardInterrupt` are cleaned up and propagated with the running
filename left unfinished; that name is not evidence that the process is active.

This walkthrough describes implemented behavior checked by static source review.
The responsibilities, interfaces and detailed guarantees follow below.

## 1. What are we building?

Provide a reusable way to execute a project's pipeline with configuration,
console output, a per-execution log file, and visible failure propagation. The
intended invocation from the project root is:

```text
python -m entrypoint.<pipeline> [project_root]
```

Replace `<pipeline>` with the selected entrypoint module. Square brackets denote
an optional positional argument and are not typed literally. The entrypoint
accepts zero or one project-root argument, reads execution settings from that
root's `config.yml`, and passes explicit arguments to the source functions.
For ingestion, for example:

```text
python -m entrypoint.ingestion
python -m entrypoint.ingestion temp/root-ingestion-smoke-test-v2
```

The argument selects only the configuration/path base. Pipeline and logging
settings remain in YAML.

This is a generic contract, not an ingestion-specific wrapper. The config loader
and logging wrapper are available as utilities; the implemented ingestion
entrypoint is described by its [ingestion binding](ingestion.md#ingestion-entrypoint-binding).
Its domain behavior belongs to the [ingestion contract](ingestion.md).

The requirements below describe observable behavior. They do not require a
particular private helper structure or handler-configuration algorithm.

## 2. What do the inputs, outputs and states mean?

**Configuration.** [config.yml](../config.yml) is the execution-settings source.
It contains a nonempty top-level mapping with string keys. An entrypoint selects
the settings relevant to its pipeline and the shared `logging` settings; the
required pipeline-specific fields are defined by that pipeline's contract.

**Project root.** With no CLI argument, use the actual repository root located
relative to the entrypoint module, independently of the terminal's working
directory. With one argument, resolve a relative root against the terminal's
working directory; an absolute root selects that location directly. The selected
root determines both the configuration file and the base for paths inside it.

Every config-driven entrypoint requires these shared settings:

```yaml
logging:
  directory: logs
  level: INFO
```

`logging.directory` is a nonempty directory string. `logging.level` is one of
`NOTSET`, `DEBUG`, `INFO`, `WARNING`, `ERROR`, or `CRITICAL`, accepted
case-insensitively. Both keys must be present. The logging wrapper's defaults
for direct Python calls do not supply missing YAML settings.

Relative paths in the configuration use the project root as their base, rather
than a different base for each pipeline. Effective-settings messages preserve
project-relative representations. A config path identifies where settings were
loaded; recording that path alone does not preserve the values used after the
file changes.

**Execution inputs.** The entrypoint name is a nonempty, filename-safe label.
The wrapped callable accepts a usable `logging.Logger` and may return any result
`T`. It contains the entrypoint-specific preparation and source invocation. The
logging wrapper receives this callable and explicit logging arguments; it does
not discover configuration or interpret pipeline settings itself.

**Artifacts and results.** Logging provides console output and a UTF-8 file per
execution. Filenames identify the entrypoint and distinguish executions, even
when started close together. Timestamps use UTC. The callable's returned object
is preserved unchanged by the wrapper.

| Log suffix | Meaning |
|---|---|
| `.running.log` | The file lifecycle has not finalized. It may belong to active, interrupted, or unsuccessfully finalized execution. |
| `.success.log` | The callable and wrapper-owned start/completion logging finished normally, and success-log finalization completed. |
| `.error.log` | An ordinary `Exception` escaped the callable or wrapper-owned start/completion logging after setup, and error-log finalization completed. |

Execution success is independent of pipeline-specific completeness or quality.
A callable may handle an error, emit an `ERROR` message, or return a partial or
failed summary and still complete normally. A running filename is not proof
that a process is active. Logs are diagnostics; they do not replace the
pipeline's data artifacts or provenance records.

An execution failure can originate in the callable or in the wrapper's own
start/completion logging after setup. For example, a completion-message failure
can prevent execution success even after the callable returned normally. Setup
and file-finalization failures have the separate propagation rules below.

## 3. What behavior is required?

**Responsibility boundaries.** Each layer has a separate contract:

| Component | Required responsibility |
|---|---|
| `config.yml` | Supply the selected execution's pipeline and shared logging settings. |
| Generic config loader | Safely parse YAML and check its common root structure without domain-specific transformations or defaults. |
| Pipeline entrypoint | Select project-root configuration, prepare the applicable settings and paths, validate shared logging options, and pass explicit arguments to the wrapper/source functions. |
| Generic logging wrapper | Establish execution logging, invoke the callable, preserve its result or the primary execution exception, and finalize/clean up logging. |
| Pipeline source functions | Validate domain inputs, produce pipeline artifacts, handle recoverable problems, and decide which failures must propagate. |

**Configuration handling.** Read the configuration once per execution before
invoking pipeline logic, so the execution uses one loaded set of settings.
Read exactly `<selected_root>/config.yml`; do not search or fall back to another
configuration if it is missing. Accept at most one positional root argument and
reject extra positional arguments or unsupported options before pipeline
execution. Standard `-h`/`--help` displays usage without loading configuration or
starting execution. Parse arguments only at the module-invocation boundary;
importing the module and calling its Python API must not parse the process CLI.
The ingestion Python API remains `main(*, project_root: Path | None = None)`.

Use safe YAML parsing and reject empty documents, non-mapping roots, and
non-string top-level keys. File-access, decoding, and parsing errors must
propagate with the supplied config path as diagnostic context.

Missing or invalid `logging.directory` or `logging.level` must produce a
configuration error identifying the relevant setting before pipeline execution.
Do not silently use wrapper defaults. Validate the entrypoint label and logging
arguments before creating log artifacts. If configuration fails before logging
setup, surface the exception in the terminal; a finalized file log is not
guaranteed.

The entrypoint emits the effective execution settings once after preparation,
including the selected pipeline inputs and logging settings. These are the
values actually passed onward, with paths displayed relative to the project
root. Normal message-level filtering still applies. Copying the entire YAML
file for every execution is not required. Loading configuration must not itself
configure logging, execute a pipeline, or write a config copy.

The high-level execution sequence is:

```text
Select the default repository root or the optional CLI root
    -> read exactly <selected_root>/config.yml once
    -> check structure and required logging settings
    -> establish console/file logging
    -> prepare and log effective settings inside the wrapped callable
    -> invoke the selected source function with explicit arguments
    -> preserve its result or propagated exception and finalize logging
```

**Execution outcomes and failures.** Establish logging before invoking the
callable. Once established, normal source-module logging must be able to reach
the execution's outputs through its usual propagation. Do not require source
functions to configure handlers or log a second fatal traceback for the wrapper.

| Condition | Required behavior |
|---|---|
| Callable and wrapper-owned start/completion logging finish normally | Finalize a success log and return the same result without interpreting it. |
| Callable handles an exception internally or emits warning/error records | Do not infer a different execution outcome from those events. |
| Ordinary `Exception` escapes the callable or wrapper-owned start/completion logging after setup | Emit one fatal traceback record, attempt error-log finalization, and re-raise the same exception. A start-message failure prevents callable invocation; a completion-message failure can occur after its normal return. |
| Logging setup fails | Propagate the setup error without invoking the callable; release any execution-owned resources already acquired. |
| Finalization fails after a normal return | Propagate the finalization error rather than reporting normal wrapper completion. |
| Execution failure and finalization failure both occur | Keep the original execution exception primary and attach finalization details as diagnostic context. |
| Fatal traceback reporting itself fails | Preserve the original execution exception and retain the additional diagnostic failure as context. |
| `KeyboardInterrupt` or `SystemExit` escapes | Clean up execution-owned handlers, preserve the interruption, and leave the running filename without classifying it as ordinary success/error. |

Release execution-owned handlers before changing the log filename, and attempt
cleanup of all owned handlers even if one cleanup operation fails. Pre-existing
handlers must remain usable and must not be closed by this execution. Restore
the caller's logging configuration after completion or failure. Cleanup failures
during interruption must not replace the original interruption; attach their
details as diagnostic context.

Finalization can fail, and external termination may prevent cleanup entirely.
An unfinished log may remain in those cases. These guarantees do not establish
a crash-recovery procedure or an outcome for externally killed processes.

**Public function contracts.** The loader is provided by
[the file utilities](../src/utils/file_utils.py), and the execution wrapper by
[the logging utility](../src/utils/logging.py). The declarations below specify
their behavior without prescribing private mechanisms.

```python
def load_config(path: str | Path) -> dict[str, object]:
    """Read UTF-8 YAML and require a nonempty mapping with string root keys.

    Preserve parsed values without defaults, embedded-path resolution, or
    domain validation. Use the supplied file path; config discovery belongs
    to the entrypoint. Raise ValueError for an invalid root structure and
    propagate file/decoding/YAML errors with path context. Perform no writes
    or logging setup.
    """
    ...


def run_entrypoint_with_logging(
    entrypoint_name: str,
    main_logic: Callable[[logging.Logger], T],
    log_dir: str | Path = "logs",
    *,
    level: str = "INFO",
) -> T:
    """Execute a callable with console/file logging and preserve its result.

    Validate the filename-safe name, callable and standard logging level before
    creating artifacts. Receive logging settings explicitly; do not load YAML.
    Finalize success after normal callable and start/completion logging, or
    error on an Exception escaping either execution step after setup. Preserve
    the same result/primary exception and the caller's logging configuration.
    Apply the cleanup, interruption and competing-failure rules above. Setup
    and finalization-only failures propagate. Do not interpret domain outcomes.
    """
    ...
```

These utility interfaces do not implement a pipeline entrypoint. Importing either
utility or a future entrypoint module must not execute a pipeline or establish
execution logging as an import side effect.

**Execution flow.** See the [feature walkthrough](#feature-walkthrough) for
the diagram and examples of execution outcomes. The requirements above define
the detailed setup, cleanup and exception-precedence rules.

## 4. What are we deliberately not building?

- Any pipeline's business rules, data-quality
  acceptance policy, artifact schema, or domain outcome interpretation.
- Per-setting CLI overrides beyond the optional project-root selector,
  environment/config overlays, alternative config discovery,
  or silent fallback for required YAML logging settings.
- Automatic retries, continuous scheduling, cloud execution, crash recovery,
  or tracking the outcome of an externally terminated process.
- Inferring partial/error execution from logged severity or internally caught
  exceptions; execution outcome follows the propagation rules above.
- Concurrent or nested wrappers in one process, or closing handlers owned by
  other callers.
- Requiring a full per-execution YAML snapshot or treating logs as a replacement
  for pipeline-specific provenance.

## 5. How will we know it is correct?

### Verification status

The reusable loader/wrapper and the concrete ingestion entrypoint are implemented.
Existing [focused ingestion-binding tests](../tests/test_ingestion/unit/test_entrypoint.py)
exercise preparation, root selection, argument forwarding and invocation
boundaries. The [ingestion integration tests](../tests/test_ingestion/integration/test_ingestion_pipeline.py)
exercise real configuration, logging and filesystem collaborators together,
with HTTP replaced.

Those tests cover the concrete binding and composition, not every standalone
loader/wrapper guarantee. Dedicated generic YAML-loader and logging-wrapper
matrices and suites remain deferred; this section introduces no additional
acceptance requirements.

This documentation rewrite received static contract/source review. It added no
tests and performed no new runtime verification; earlier executed checks remain
historical evidence.
