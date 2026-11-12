# My notes
- I might be cooked for this one. This milestone felt completed in a hurry because of how I'd use this project as portfolio for a job application. Namely, I did not think manually about the pseudocode first for validation and the tests (as extensive as the ingestion pipeline), only made sure that i know the high level flow (from the flowcharts). Not to excuse myself but since ingestion and validation is not the main scope of this project, as the bare minimum should only be aware of what those two pipelines produce and how they are produced.
- Test section of the spec should be more straightforward: what exactly are we testing, so that test sections do not contain too much prose.
- We need to update the agents.md file for code and test conventions.
  - For code: numbered comments that group logical blocks to stages -- already done so good
  - For tests: prefer docstrings for each test method. For non-trivial tests prefer comments (that group code in AAA way -- where is each A part located)
- Prefer spec to be bullet point oriented (one bullet point then use indented bullet points for related explanations) rather than arranged in paragraphs cuz it may look like prose instead

# AI-generated review

## Evaluation

- **Sequencing improved:** the validation contract preceded implementation,
  and the test matrix preceded test generation. This applied part of the
  [ingestion review](2026-11-11-ingestion.md); the detailed matrix still followed
  source implementation.
- **Pace and ownership need attention:** the user reported feeling rushed and
  relying mainly on the flowcharts. The remaining gap is confidence explaining
  the detailed behavior, rather than an absence of design discussion.
- **Understanding should match the project's purpose:** independently writing
  every helper or test is unnecessary for this forecasting portfolio project.
  The user should be able to explain source selection, permitted missingness,
  blocked publication, and which output remains current after a failure.
- **Review effort became substantial:** the validation spec reached 884 lines
  and the suite contains 180 cases across 26 matrix families. These counts do
  not establish understanding or justify further complexity. Opening the test
  section with a direct explanation of correctness was a useful correction.
- **Readability feedback has concrete evidence:** inspection found 48 test
  functions without function-level docstrings, and explicit AAA labels in only
  one test file. Descriptive names and blank lines provide some structure;
  behavioral docstrings and labels would make non-trivial tests easier to review.

## Walkthrough attempt and clarifications

- **The attempt demonstrated the main flow:** validate arguments, select a saved
  monthly source, inspect its data, assess coverage, and publish Parquet with
  provenance and a report. It also correctly recognized that coverage gaps alone
  permit publication and that malformed source data should not block later months.
- **Source selection needed precision:** discover manifests once, then choose
  each month's latest successfully saved response by complete-response receipt
  time, including responses from partial runs. A newer failed request is not a
  replacement. An uninterpretable manifest stops execution; an unavailable
  month or ambiguous latest tie gets a report before continuation.
- **Failure scope needed correction:** an unexpected `PERIODTYPE`, invalid
  schema/value/timestamp, or duplicate key skips that month's publication.
  These findings do not terminate the pipeline. Setup, discovery, persistence
  and unexpected execution failures propagate and stop later processing.
- **Typing and coverage needed clarification:** parse legitimate numeric text
  into typed values rather than requiring already-numeric CSV fields. Determine
  completed versus ongoing coverage at the selected response's retrieval time,
  not validation time. Insert missing grid rows with null price/demand, retaining
  the distinction from observed blank fields in the report.

**Publication order:** the user's artifact sequence was broadly correct; the
missing detail was the report's prepared and published states. For invocation
`V2`, using `data/validation/` as the illustrative output root:

1. Create `reports/V2/` at invocation start.
2. For a publishable month, create
   `datasets/<month>-<region>/versions/V2/` and write `dataset.parquet`.
3. Write matching `provenance.json` in that version directory.
4. Write `reports/V2/<month>-<region>.json` with status `prepared`.
5. Atomically replace the partition's `current.json` with `{"version": "V2"}`.
   This is the publication point.
6. Finalize the report with status `published` before continuing.

The invocation ID identifies both the report directory and each monthly version
created during that invocation. Skipped/unavailable months write reports without
creating new versions and identify any retained current output.

| Failure while replacing current V1 with V2 | Required outcome |
|---|---|
| Current-reference replacement fails before publication | V1 remains current; candidate files and a prepared report may remain. Stop and propagate. |
| Final report write fails after publication | V2 remains current and its report remains prepared. Stop and propagate without rollback. |

These corrections were explained after the attempt. The attempt is evidence of
high-level understanding, not evidence that every corrected rule has subsequently
been explained independently by the user. The authoritative behavior remains in
the [validation contract](../../specs/validation.md).

## Agreed preferences and next trial

- **Readability preferences are recorded in the current
  [AGENTS.md](../../AGENTS.md):** concise specification bullets with related
  explanations nested beneath them; a direct correctness summary before test
  details; numbered source-code stages; behavioral test docstrings; and explicit
  AAA comments for non-trivial tests.
  - Template alignment and retrofitting existing tests remain separate tasks;
    neither is performed by this review.
- **Proposed next trial:** move this short understanding checkpoint before
  implementation of the next feature.
  - The user explains one happy path and one important failure, covering inputs,
    outputs and preservation guarantees; the agent identifies ambiguities and
    connects the example to proposed functions.
  - Independent pseudocode is optional. Use it when the example reveals unclear
    logic, rather than requiring the user to reproduce every helper.
  - Keep the trial small enough to support progress toward forecasting and
    scheduling, without adding another extensive documentation stage.

At the next milestone, assess whether the feature is easier for the user to
explain and review, and whether fewer reminder prompts are needed.

**Verification context:** the earlier completed runs passed 180 validation tests
and 378 tests overall using synthetic temporary projects. Those results support
the tested behavior; they do not establish independent human acceptance. This
review records discussion and static inspection, with no new test execution.
