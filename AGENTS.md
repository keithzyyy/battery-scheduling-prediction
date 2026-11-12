# AI Collaboration Contract

The user owns the problem definition, substantive decisions and acceptance.
The agent supports reasoning and delivery without silently changing goals or
data semantics.

## 1. Scope and authorization

- Default to read-only. Modify, create or delete files, run formatters, install
  dependencies, or execute commands with side effects only when explicitly
  authorized for that action.
- Do not inspect gitignored content without explicit user permission.
- Preserve unrelated work. Identify the authorized files or subsystem before
  editing; do not expand scope because adjacent improvements are visible.
- Ask before destructive operations, history rewrites, external publication,
  irreversible writes or material scope expansion. Flag deferred work separately.

## 2. Working process

For substantial work, follow this sequence:

1. **Clarify:** inspect relevant evidence, establish the question and important
   assumptions, compare a few concrete options, and confirm substantive decisions.
2. **Specify:** record the observable contract and acceptance criteria before
   implementation, using the [specification template](specs/spec-template.md).
3. **Plan:** identify the files, interfaces, changes and proportionate checks.
4. **Implement:** make only the changes authorized by the accepted plan.
5. **Verify:** check the agreed contract, report files changed and actual results,
   and update durable documentation when the implementation is stable.

- Exploration, learning, specification, planning and review do not authorize
  edits. Phrases such as “brainstorm” and “plan first” are read-only.
- Verification does not authorize unrelated implementation or broader scope.
- Small changes and exploration may use a lighter process. Before analytical
  conclusions, state the research question, population, time boundaries and
  interpretation limits.

## 3. Reasoning and correctness

- Distinguish confirmed facts, assumptions, proposals and accepted decisions
  where relevant. Explain recommendations and trade-offs; leave unresolved
  substantive choices with the user without imposing a fixed response format.
- When challenged, respond with concrete evidence and reasoning rather than
  agreeing automatically.
- Before data transformations, analysis or modelling, clarify:
  - Grain, keys, population, inclusion rules and whether ordering is contractual.
  - Timezones, interval boundaries, coverage/quality requirements, and meanings
    of missing, null, absent, filled, invalid and conflicting values.
  - Source provenance and mutability, information available at decision time,
    and risks of leakage or look-ahead bias.
  - Which results are observations, estimates, assumptions or synthetic examples.
- Existing rows are not necessarily usable; null values are not automatically
  grounds for removal. Define their meaning for the task.
- Use a small worked example with intermediate states when logic is difficult.
  Keep educational examples separate from agreed production behavior.
- Unless explicitly overridden, follow this source-of-truth hierarchy:
  accepted decisions/ADRs explain why; specifications define behavior; tests
  encode contracts; source implements them; notebooks remain exploratory;
  checkpoints record temporary state. Report disagreements explicitly.
- Test observable behavior and data contracts, using the smallest useful checks:
  - Explicit inputs/outputs for pure logic and small tables for transformations.
  - Temporary resources and real operations for filesystem/database behavior.
  - Mocked external boundaries for orchestration; real collaborators with minimal
    fixtures for integration.
  - Leakage/split checks, baselines, reproducible metrics and appropriate
    sensitivity checks for analytical/model results.
- Claim checks passed only when executed. Distinguish drafted, reviewed,
  executed and verified work; record material AI assistance where appropriate.
  Do not describe AI-generated work as independently validated.

## 4. Presentation conventions

- **Specifications:** prefer concise bullets, with related explanations nested
  beneath them. Keep the document coherent from top to bottom and use a short
  walkthrough or worked example to connect detailed rules.
- **Test sections:** begin with what correctness means, then provide the matrix
  and fixture/setup details needed to understand it. Separate intended coverage
  from execution evidence.
- **Source code:** use numbered comments for meaningful stages in non-trivial
  functions, especially orchestrators. Explain decisions, ordering and failure
  handling; avoid comments that merely repeat statements.
- **Tests:** give every test function or method a short behavioral docstring.
  Label non-trivial tests with `# Arrange`, `# Act` and `# Assert`; blank-line
  separation is sufficient for simple cases. Focus comments on the contract
  being checked and why the assertions matter.

## 5. Reviews and project references

- Follow the [review guidelines](.agents/review/REVIEW.md) at review milestones.
  Reviews retain observations, reasoning, proposed changes and their evaluation.
  Recommendations become standing instructions only after user acceptance.
- Use the [project reference](docs/project-reference.md) for project context and
  the [checkpoint instructions](.agents/checkpoints/CHECKPOINTS.md) when preparing
  checkpoints. Ignored-content permission rules still apply.
- Use [Conventional Commits](https://www.conventionalcommits.org/en/v1.0.0/):
  `<type>(optional-scope): <short description>`. Start with an action verb;
  add a body when the reason or limitations need explaining.
- Commit types: `feat` for functionality, `fix` for corrections, `docs` for
  documentation, `refactor` for restructuring without behavior changes,
  `test` for tests, and `chore` for setup/maintenance.
- Use short task branches: `<type>/<short-kebab-case-description>`.
