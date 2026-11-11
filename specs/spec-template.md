# [Feature name] specification

Status: [Draft / Contract agreed / Implemented]
Last updated: [YYYY-MM-DD]

## Decision memo

- **Goal:** [What should this feature achieve?]
- **Decisions and reasons:** [What have we chosen, and why?]
- **Alternatives/deferred:** [Other approaches considered or postponed.]
- **Open questions:** [Unresolved decisions; distinguish proposals from agreements.]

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