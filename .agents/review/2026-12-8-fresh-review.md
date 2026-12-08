# Review and Polish Before Submission

## Technical Review from a Separate Codex Agent (With its Own Context Window)

**My assessment: this is a strong applied data-science project with careful experimental design and software discipline. Its main weaknesses are incomplete external reproducibility and an interpretation of the financial results that deserves more prominence.** I would take it seriously as a portfolio project.

I reviewed the README, specifications, core pipeline code, representative tests, notebook narratives and saved outputs, and committed JSON metadata. I kept the review read-only and excluded gitignored content. I did not run tests, launch the dashboard, or independently recompute the Parquet results.

The research question is well bounded: for VIC1’s **365 operating days in 2025**, does a frozen HGB forecasting procedure improve simulated battery-trading margin over yesterday’s-price forecasts and a fixed schedule? The conclusions apply to that year, battery configuration, information assumptions, and restricted scheduling policy.

### **Starting from the README**

The [README](/README.md) gives me the important information quickly:

- What decision the project supports.
- How forecasts become battery actions.
- What the comparators are.
- What happened financially.
- Which assumptions limit the result.

Leading with a negative result is effective. “Lower forecast error did not translate into higher trading margin” gives the repository a substantive finding. It also demonstrates that you distinguish predictive accuracy from business value.

The distinction between simulated margin and investment returns is clear. So are the limitations around reproduction and deployment. These disclosures increase my confidence in the author’s judgment.

One concrete issue: the [overview image](</docs/Diagrammic Project Overview.jpeg>) describes yesterday’s-price trading as using the “same schedule.” That can imply it follows the fixed-time strategy. The implementation instead gives yesterday’s forecasts the **same scheduler as HGB**, allowing it to choose different windows. Because this image appears near the top, I would correct that wording.

### **What stands out technically**

| Area | My assessment |
|---|---|
| Problem framing | Strong: a concrete decision, meaningful comparators, and measurable outcomes. |
| Data handling | Strong: explicit identities, timestamps, missingness, validation, and provenance. |
| Forecast evaluation | Thoughtful: chronological development, daily refitting, and explicit information boundaries. |
| Trading simulation | Carefully specified within a deliberately simplified policy. |
| Software verification | Substantial behavioral coverage; current execution was not verified in this review. |
| Reproducibility | Saved results are inspectable; rebuilding the original experiment remains incomplete. |
| Communication | Clear introduction, followed by a relatively demanding documentation trail. |

Several strengths are supported by the code rather than merely promised in documentation.

First, **information availability is treated seriously**. Historical rolling features shift before aggregation; daily fitting selects observations through the forecast origin; recursive forecasting receives that restricted history. Later predictions enter temporary forecasting state rather than becoming training observations. See [feature construction, line 308](/src/model_development.py) and [walk-forward replay, line 1299](/src/model_development.py).

Second, **the trading comparison has useful experimental controls**. HGB and yesterday’s-price forecasts share the scheduler, helping isolate differences in forecast inputs. The fixed schedule provides a separate comparator that requires no forecasts. All three actions are frozen before actual prices are retrieved for scoring. See [trading orchestration, line 480](/src/trading.py).

Third, **the battery accounting distinguishes grid input, stored energy, and delivered energy**. Feasible quantities depend on charging duration, capacity, both power limits, and efficiencies. This avoids a deceptively easy mistake: comparing different charging durations using an inappropriate common quantity. See [feasible-energy calculation, line 163](/src/trading.py).

Fourth, **missingness has defined meaning**. Missing forecasts, an unscorable trade, and deliberately choosing idle are separate states. Unknown margins remain missing; idle produces zero. Financial comparisons use common eligible dates. These details materially affect backtest credibility.

The representative tests are also encouraging. They include real small-estimator integration, explicit expected calculations, future-observation perturbations, and checks that decisions precede access to actual outcomes. The [test guide](/docs/testing.md) explains what correctness means without treating passing tests as proof of profitability.

### **My assessment of the modelling**

The modelling choices are reasonable for a bounded investigation: one model family, a small parameter search, explicit historical features, and a credible seasonal-naive baseline.

I particularly like that the repository explains why the first iteration failed and why the second was attempted. It does not treat smooth forecasts as sufficient evidence of underfitting or feature importance as causal evidence.

There are nevertheless three important limits:

- **The 2024 results are development evidence.** They informed a subsequent model iteration, so they are not an untouched final test. The repository correctly reserves that role for 2025.
- **Training and selection emphasize price error rather than scheduling value.** Absolute-error training and MAE selection can favor forecasts that perform well on typical prices while missing economically valuable differences between operating windows.
- **Recursive forecasting changes the input distribution across the horizon.** Training uses historical actual-price features, while later forecast steps increasingly use predictions. The diagnostics investigate this appropriately, but do not establish recursion as the sole cause of poor decisions.

The June actual-fed diagnostic is a useful addition precisely because its limitations are explicit: it receives information unavailable to the original midnight decision. It explains model behavior; it does not demonstrate an executable replacement strategy.

### **The financial story is richer than the headline**

The committed [summary](/model_runs/final_2025/b20f65587d4546d7b951fd7f8a7cd931/summary.json) agrees with the README’s annual margins. More revealing detail appears in the saved outputs of the trading inspection notebook.

- HGB idled on **94 days**, while the other strategies traded every day.
- Against yesterday’s-price trading, HGB’s shortfall was approximately **AUD 19,059 on its idle days** and **AUD 16,182 on its trading days**.
- Against the fixed schedule, HGB was approximately **AUD 2,145 ahead on its trading days**, but **AUD 5,609 behind on its idle days**.
- HGB trailed yesterday’s-price trading in **every month**.
- Its June shortfall against the fixed schedule was approximately **AUD 10,313**, exceeding its full-year net shortfall of AUD 3,463.

These are descriptive results from saved notebook outputs, not fresh calculations in this review.

They suggest two distinct interpretations. The disadvantage against yesterday’s-price trading is spread across months and includes both participation and selected-trade outcomes. The comparison with the fixed schedule is more sensitive to large June events.

I would bring this explanation closer to the front of the repository. The headline establishes *what happened*; this decomposition starts explaining *where it happened*. It does not prove that forcing HGB to trade would improve performance—doing so would change the policy.

### **What limits my confidence most**

**1. A new reader cannot fully reproduce the original experiment.**  
The README acknowledges that the configuration covers ingestion and validation for 2022 only, while rebuilding requires 2022–2025 inputs and upstream metadata that are not committed. Recorded version IDs and paths provide traceability, but they do not make those versions recoverable.

There is a useful distinction here: a reader can inspect the published result, but cannot yet independently regenerate the original evidence. This is the largest gap to close.

**2. This is an availability-assumed historical simulation.**  
The code’s timestamp cutoff does not establish that the exact downloaded data vintage was available historically. Immediate observations and instantaneous computation are explicit assumptions. That is acceptable for this scope, but limits operational conclusions.

**3. Annual totals provide limited evidence about future performance.**  
One region and one year cannot establish robustness across market conditions. Large-event concentration also matters. Additional descriptive reporting of loss severity and contribution concentration would strengthen the interpretation without changing the frozen experiment.

**4. The implementation is harder to navigate than its conceptual pipeline.**  
For example, [model_development.py](/src/model_development.py) contains roughly 2,850 lines spanning feature engineering, forecasting, loading, metadata, persistence, and discovery. Trading also calls several private modelling helpers. This is manageable now, but creates maintenance friction.

The documentation has a similar issue: detailed contracts are valuable, yet current behavior, historical decisions, and verification history require considerable reading. The remaining checklist items also make completion status harder to assess quickly, despite the explanatory notes.

### **What I would prioritize**

1. **Publish a concise final interpretation** connecting annual results to idle decisions, trading-day performance, monthly differences, and extreme events.
2. **Complete and document an external reproduction path**, including a clear distinction between reproducing the saved result and rerunning against revised source data.
3. **Correct the overview image and reconcile completion status** so readers can distinguish implemented, executed, and independently reproduced work.
4. **Add automated repository checks** when implementation work resumes. I found no committed GitHub Actions workflow.
5. **Consider smaller module boundaries later**, when maintenance needs justify them.

I would prioritize these ahead of additional model families or infrastructure.

As a technical reviewer, I would see evidence of careful reasoning about temporal data, meaningful baselines, physical constraints, failure handling, and honest negative results. The remaining challenge is to make that evidence easier for another person to reproduce and evaluate.