
# My thoughts

- Have the AI respond in a way that makes sense to read from top to bottom. No need to scroll back and forth. (now already good though)
- Encourage built in visualization skill to explain logic (again no complaints for how it has responded now, but perhaps can add this to AGENTS.md)

Spec, planning, and code
- i noticed i had it generate implementation, and then align the spec. Shouldn't it be the opposite? 
- The memo thing proposed in this article could be interesting -- to  induce a consistent struture for brainstorming so that you dont have to use your willpower everyday to make sure everythng is in order [(TWD article: 3 techniques to understand your codebase when agents write the code)](<https://towardsdatascience.com/three-techniques-to-understand-your-codebase-when-coding-agents-write-the-code/?utm_campaign=tds%20daily&utm_medium=email&_hsenc=p2ANqtz-_t1X-hG1Z1Dk7oMsbjQZcNdAgOWXuj23sFKOQzbQQH9uw2dUbvphXGC40ivsJzU7EhvsLH-MJ8vBOBP8S21KKsKgbScQ&_hsmi=447541439&utm_source=newsletter>)
- Note that We are NOT trying to develop a perfect software development method. Just looking for a structured thing for us to get through ingestion, validation (or just to build features in general) in a correct way without overthinking it or overly dragging the project.

# AI-generated review

## Evaluation

The discussions helped clarify important behavior. Questioning hashing and
validation timing led to a simpler ingestion design: retain raw responses
and validate separately. Questions about partial runs and execution logs
also prevented ambiguous success criteria.

The main workflow gap was recording decisions durably before implementation.
Examples, pseudocode and plans existed beforehand, but the formal ingestion
spec followed the initial code. The testing phase improved this sequence:
contract discussion, test matrix, then test implementation.

The user actively challenged assumptions and retained substantive decisions.
However, passing tests alone does not establish understanding of the
implemented system. A short worked-case walkthrough should support that
understanding without requiring a line-by-line review of everything.

## Agreed direction

Future feature specs should read coherently from top to bottom:

1. **Decision memo:** goal, decisions and reasons, alternatives/deferred
   approaches, and open questions.
2. **Feature walkthrough:** the overall flow and a small worked example,
   including a failure where useful.
3. **Five contract sections:** purpose, data meanings, required behavior,
   exclusions and acceptance tests.

Keep these roles distinct: the memo explains why, the walkthrough explains
how the process fits together, and the contract defines required behavior.

Record the contract and acceptance cases before reusable implementation.
Exploratory notebook work can remain flexible. Before implementation, the
walkthrough describes intended behavior; afterward, check it against the
implemented behavior.

Use visualizations when they clarify sequence, state or branching.
Interactive HTML is useful when interaction materially improves understanding.

## Next trial

Apply this structure during validation on the existing branch. End the
feature with one short walkthrough connecting an example to functions,
artifacts and failure handling.

At the next review, assess whether this reduced reminder prompts and made
the feature easier to explain. Template and AGENTS.md updates remain
separate editing tasks; this review records the direction.