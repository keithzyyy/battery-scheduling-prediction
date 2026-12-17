# Guided battery trading prototype

Status: local prototype implemented; browser layout review remains open.

## Decision memo

Help a first-time reader follow forecast prices into a buying/selling decision,
then check how the decisions added up across 2025. This separate, read-only
prototype uses one selected example for each of six observed outcome groups.
New forecasting methods and spike-specific interventions are deferred. A third
view connects the existing saved forecast diagnostics to trading outcomes.

## Walkthrough and observable behavior

The introduction shows the business question and a short callout introducing
the HGB-versus-fixed walkthrough. A collapsible left-side project guide stacks
the original README picture's three-strategy panel and six numbered panels.
The original illustrations and wording remain visible, including recursive
prediction and daily retraining. A wrapping goal caption sits below the panels.
These are clipped views of the original JPEG, not rewritten descriptions or
new copies of the source image. The guide has no day-selection or walkthrough
controls, and the original README image remains unchanged.

The app opens on **Follow a trading decision**. Choose an outcome scenario;
its example date is displayed automatically. Previous/Next reveals six steps:
forecasts, expected margin, trade/idle decision, actual outcome, fixed routine,
and comparison. A compact horizontal step indicator sits above a wide outcome
dropdown and Previous/Next buttons. The figure uses the full page width beneath
them. Controls remain inside this view; the sidebar is a static guide. Changing
scenario resets to step 1; changing the main view preserves its position.

Each step shows its chart, one-sentence explanation, calculation, comparison
table, and collapsed optional details, in that order. Actual prices remain
absent from displayed data before step 4; fixed-routine results appear at step 5.
For idle examples, steps 2–3 reconstruct the best trade candidate from saved
forecasts and recorded battery/policy settings. Its rejected windows and
predicted calculation are labelled separately from the recorded idle decision.
Steps 4–6 retain the original zero idle outcome and show no rejected-window
actual accounting. An incomplete demonstration day produces a specific error
instead of dropping intervals or substituting zero.
The scenario options state both HGB's own profitability and its margin compared
with the fixed routine. A wrapping caption identifies the chosen illustration.
For idle HGB examples, electricity-loss and accounting details stay hidden until
step 5, when they explain the fixed routine's trade.

**What happened across 2025?** contains three sections: total strategy margins
and matched pooled MAE, six scenario contributions, and a monthly waterfall of
HGB-minus-fixed realised margins. Positive differences mean HGB earned more or
lost less. Scenario and monthly contributions use identical common eligible days.
The contribution description explicitly defines HGB margin minus fixed-routine
margin and connects the grouped amounts to HGB's annual shortfall.

## Actual price inputs and trading margins

**What changes when HGB receives actual prices?** compares recursive and
actual-fed HGB across all 30 June operating days. Each day's two prediction
sequences use the same midnight-fitted model. The fixed routine is a financial
reference; the preceding five-minute actual-price benchmark is excluded from
this view, including its input requirements and calculations.

June was selected because it had HGB's largest monthly shortfall against the
fixed routine in the recorded 2025 experiment. This is a selected difficult
month, not a representative sample. Actual-fed inputs arrive after midnight,
so their whole-day trading schedules are hindsight diagnostics.

- Load only settings, completion summary and predictions from diagnostic run
  `9f49f330db75492fbd9b7e72ec7d3f56`, linked to the selected trading run. Validate
  inherited model/source settings, complete 288-slot days, and agreement with
  the parent's recursive forecasts and actuals before calculating comparisons.
- Rank candidates independently for each HGB prediction sequence using the
  existing buying/selling rule, fixed battery/wear settings and strict threshold zero. Score
  accepted windows on the same actual prices; deliberate idle remains zero.
  Recursive decisions, windows and margins must reproduce the recorded results.
- Start with the motivation: investigate whether reusing earlier predictions
  may contribute to forecasts that change too little, and whether supplying
  earlier actual prices changes predictions, trading times and margins.
- Explicitly introduce a hypothetical five-minute example before the two-row
  flow diagram with input, fitted-model and next-prediction boxes:
  the same model first predicts 90, then receives either its own 90 or the
  subsequently observed actual price 110 before predicting the next interval.
  These example prices are synthetic, not extracted from the recorded run.
  Both rows use the same fitted model, without within-day retraining. State
  that actual-fed inputs were unavailable for the midnight decision. Explain
  that both prediction sequences feed the same buying/selling rules before
  introducing June and the recorded results.
- Introduce the June-only population before its results. Show June's margin and
  price-error comparisons side by side, with separate units and higher/lower
  directions. Label the fixed reference directly above its line. Keep exact
  values and trade/idle counts collapsed.
- Present only June 12 as a selected example of improvement. Retain all 30 days
  in the monthly calculation and report the counts of better/worse/tied days.
- Put price evidence before margin bars and the financial explanation. Retain
  original five-minute points in two focused periods: buying 00:00–05:00 and
  selling 15:00–20:00. Render buying and selling as separate charts in two page
  columns; each includes actuals and both HGB predictions. Buying uses a linear
  price axis. Selling uses a labelled symmetric-log axis (constant 100 AUD/MWh)
  to expose differences while retaining the complete observed spike. Tick and
  tooltip values remain in original AUD/MWh; accounting is never transformed.
- Overlay all relevant windows faintly. A three-option strategy control
  highlights both buying and selling windows belonging to the selected method.
  Actual window averages remain dotted horizontal segments, with their numeric
  values in a dotted-line legend below each plot. A separate solid-line price
  legend includes AUD/MWh and the linear/compressed scale label at bottom left.
  The three price labels occupy two rows, with full names and extra row spacing,
  so side-by-side charts do not require reduced browser zoom to read them.
  The average-price legend sits underneath, rather than extending beside the
  price legend and outside the chart's available width. The taller chart leaves
  room for both legend groups while keeping the price curves readable.
  No average-price text covers the curves, and no separate prose describes the
  line styles. Highlight fixed to inspect its average; selecting a pair never
  changes quantities or decisions.
- Follow the figures with the two HGB margins and reconcile the increase into
  selling revenue, buying costs and unchanged wear. Keep full accounting
  optional. Conclude with the question of predicting the
  complete day from midnight information without feeding predictions back in;
  this diagnostic does not establish that a new forecasting method will improve results.
- Between the price figures and margin bars, use a green takeaway scoped to
  June 12: actual-fed HGB reacts to the rise while underpredicting the spike;
  its changed buying/selling times increase margin by 8,357.65 AUD in hindsight.
- Cache the comparison when this view is opened; preserve pair selection
  across view switches. Missing/incompatible diagnostic files produce an error
  confined to this view. No model fitting, shuffling or file writes occur.

The threshold experiment has been removed from navigation. Its existing Python
module is retained because this comparison reuses its actual-price accounting
helper; removing that view does not change the recorded threshold-zero policy.

## Run locally

From the repository root, using the project Python environment:

```powershell
python -m pip install -r dashboards/trading_walkthrough/requirements.txt
python -m streamlit run dashboards/trading_walkthrough/app.py
```

The pinned `requirements.txt` records the required dashboard packages. No notebook
runtime, ipywidgets or model fitting is needed. Rejected candidates are rebuilt
in memory for explanation; saved run files are never changed.

## Publish on Streamlit Community Cloud

Select the repository and branch containing this directory, with main file path
`dashboards/trading_walkthrough/app.py`. Its adjacent `requirements.txt` declares
the dashboard dependencies. The selected run snapshots and overview image are
already committed; original training datasets are not needed.

This replaces the former `dashboards/trading_dashboard/app.py` entrypoint.
Deployment of this walkthrough and final layout acceptance remain pending.
The app uses normal page scale; the 75% CSS scaling trial was removed.

## Inputs and responsibilities

Run `b20f65587d4546d7b951fd7f8a7cd931` supplies `settings.json`, `summary.json`,
`predictions.parquet`, and `daily-trades.parquet` under `model_runs/final_2025/`.
Dates are operating days in fixed UTC+10; plotted prices use interval starts.
Prices are AUD/MWh, energy is MWh, and margins are AUD after purchase and wear
costs. Unknown outcomes remain missing; deliberate idle is a known zero.

- `app.py`: Streamlit navigation and presentation.
- `walkthrough.py`: complete-day checks, selected-window accounting, and charts.
- `annual_results.py`: saved-file loading, scenario classification, and annual charts.
- `threshold_experiment.py`: actual-price accounting reused by this view; the
  earlier threshold replay helpers remain unused by the app.
- `forecast_trade_comparison.py`: diagnostic-file checks, two-HGB decision replays,
  matched accuracy, window accounting and comparison charts.

Examples are selected illustrations, with annual group counts displayed for
context. See [data sources and attribution](DATA_SOURCES.md)
and the [public results summary](../../docs/results.md) for the wider experiment.
The hosted dashboard may still show the previous version until redeployment.

## Acceptance checks

- At 100% browser zoom on desktop, visually check that the opening screen shows
  the selected example's chart, and that chosen windows, average prices and
  margin arithmetic can be viewed together without repeated scrolling. These
  viewport checks remain pending until reviewed in a browser.
- Six scenario counts: 170, 9, 70, 22, 33, 61; all selected examples belong to
  their stated group; counts reconcile to 365 common days.
- Total margins: HGB 74,063.40; yesterday's prices 109,304.47; fixed 77,526.52 AUD.
  Scenario and monthly gaps both reconcile to -3,463.12 AUD against fixed.
- Pooled MAE: 64.70 versus 71.75 AUD/MWh on identical available targets.
- On 17 September, the highest predicted trade margin is approximately -1.52 AUD:
  buy 01:00–02:00 (1 MWh), sell 16:00–18:00 (0.9025 MWh), with 9.025 AUD wear.
  The rejected candidate appears only at steps 2–3; the recorded idle margin
  remains zero at steps 4–6 and in the annual comparison.
- All six scenarios, navigation bounds/reset/preservation, disclosure order,
  collapsed explanations, and incomplete-day errors behave as described.
- Navigation contains exactly three views. Walkthrough controls are inside its
  main content area, with a compact six-step indicator before the outcome
  dropdown and buttons; the figure uses the available main-column width below
  them. The collapsible sidebar contains the original picture's stacked panels
  and wrapping goal, with no day or strategy controls. The threshold view is absent.
- The diagnostic flow labels its prices as illustrative and retains the
  midnight-information caveat. Its input question appears on a separate bold
  line, and both input labels and values are bold; model/output labels remain
  normal weight. Input emphasis uses a native Mermaid font-weight class, not
  HTML tags inside the labels. The green June 12 takeaway precedes that day's
  margin comparison and uses the calculated margin difference.
- Rendered charts preserve readable legends, external labels, and exact bracket
  alignment. Verify the temporary local app through the Streamlit agent API.
- Two-HGB replay: recursive June margin 36,273.20 AUD, actual-fed HGB
  53,940.63, fixed routine 46,586.70; actual-fed minus recursive is 17,667.42 AUD.
  All 30 recursive decisions/windows reproduce the recorded run. The June 12
  example follows price evidence with margin bars and reconciles +8,357.65 AUD
  into +8,325.17 AUD sales revenue and 32.47 AUD buying-cost savings. Wear is
  unchanged. All 30 days still contribute to June totals: actual-fed earns more
  on 28 days, less on one and the same on one.
  The view works without a preceding-price benchmark column. Missing required
  HGB predictions still prevent a partial comparison. Each strategy highlights
  a buying/selling pair across two independent page-column charts. Five-minute
  points and complete spikes are retained. Buying is linear; selling uses a
  symmetric-log display scale with constant 100, including zero and negative
  prices. Both charts show actuals and the two HGB prediction sequences.
  Actual mean prices use numeric dotted-line legends; the fixed-margin
  reference remains labelled above its line. Units and scale labels belong
  to the bottom-left legend block, with no separate explanatory captions.
  Tables stay collapsed by default.
  Incompatible/missing diagnostic data leave the other views usable.

### Verification status

Executed on 16 December 2026 with the pinned environment:

- Reconciled all six scenario counts, total margins, scenario/monthly sums and
  matched pooled MAE against the published snapshot.
- Checked all 36 example/step combinations for correct disclosure. Missing
  intervals, missing predictions, missing actuals and duplicate intervals each
  produced a specific error; idle examples had no invented window accounting.
- Exercised all six examples with Streamlit AppTest: Previous/Next bounds,
  scenario reset, explanation before calculation, collapsed details, and
  preservation of scenario/step when switching to the annual view and back.
- Rechecked the revised question/diagram/callout order, full-sentence radio
  options, and removal of redundant copy. Idle HGB examples show no electricity
  or accounting panels before step 5; later panels contain only the fixed trade.
- Checked candidate reconstruction against production scheduling on all six
  examples, including a synthetic zero-margin tie. Verified the September
  negative-price arithmetic, all 36 display stages, and separation of rejected
  candidates from recorded idle outcomes with pure checks and AppTest.
- Rendered the 36 walkthrough charts and three annual charts through Vega's
  runtime without compiler/runtime warnings. Rechecked the four affected idle
  charts after removing their unused HGB trading-window legend entry.
  The revised annual scenario labels also render in full across two lines.
- Started a temporary local Streamlit server and used its agent API to check
  startup, advancing steps, scenario reset, annual results and view preservation.
  Server output contained no app warnings or tracebacks.
- Verified the June experiment's strict threshold boundary with a small fixture,
  per-day reproduction of recorded outcomes, all seven totals and counts,
  unchanged input tables, and the deferred button/cache/navigation behavior.
  The live agent API confirmed the empty pre-calculation view and seven-row
  result table; Vega rendered seven bars, the zero-policy outline and fixed
  reference line without warnings.

These were development checks performed with AI assistance, not an independent
review or a new permanent test suite. No browser surface was available, so
spacing, wrapping and responsiveness at 100% browser zoom still need a manual
review. The existing dashboard and exploratory notebook were not changed.

Earlier forecast-view checks, 17 December 2026 (before the aligned-panel revision):

- Reconciled all 90 day/method outcomes, the two pooled MAEs, June totals and
  the selected-day selling-revenue, buying-cost and wear accounting. Confirmed
  June is the recorded year's largest HGB-minus-fixed monthly shortfall.
- Confirmed the loader accepts an absent unused benchmark column, rejects a
  missing actual-fed prediction, and all 30 daily accounting explanations reconcile.
- AppTest checked the three-row optional tables, the focused explanation, both
  selected days, all six highlights and the unhighlighted option. Date/window
  selections survive view switches; cached comparisons run only once.
- The live Streamlit agent API confirmed both dates, the financial explanations,
  optional three-row tables and individual highlighting. Server output had no
  app warnings or tracebacks.
- Rendered all 18 revised chart variants through the bundled Vega runtime:
  seven window states per date, two daily margin charts and two June charts.
  Corrected an initially unsupported dash encoding, then verified visible
  dashed selling outlines, valid geometry and no compiler/runtime warnings.
- No browser surface was available for visual layout review, and neither `ty`
  nor `mypy` was installed. Python parsing and runtime checks passed; no
  dependencies were installed. The original snapshots and other dashboards
  were not modified.

Earlier aligned-panel revision, 17 December 2026:

- Rendered the three pair selections, monthly margin/error bars and daily
  margin bars through the bundled Vega runtime without warnings. Verified
  actual-window average labels, dashed selling outlines and the fixed-routine
  annotation above its vertical reference line.
- Reconciled the unchanged June totals and June 12 revenue/cost breakdown.
- Pure checks verified the original five-minute points in the two fixed time
  slices (61 timestamps each), forecast-only data in the upper selling panel,
  complete actual spikes in the lower panel, and shared selling time bounds.
- AppTest passed for controls inside the walkthrough, three-view navigation,
  June 12-only evidence before financial results, all pair highlights, cached
  calculations, state preservation and scenario reset. The live agent API
  confirmed an empty sidebar and matching highlights across all three panels;
  server output contained no app warnings or tracebacks.
- Browser layout review remains unavailable; these development checks use AI
  assistance and do not constitute an independent review. Snapshots, production
  pipelines, other dashboards and dependencies were not changed.

Compact layout revision, 17 December 2026:

- Pure checks confirmed both charts retain their 61 five-minute timestamps,
  all three price sequences, unchanged mean prices and original financial
  accounting. Every selling-price layer uses the same symmetric-log scale.
- AppTest passed for all six dropdown outcomes, step resets, the active step
  indicator, full-width walkthrough output, the labelled synthetic example,
  separate column charts, pair highlights, caching and navigation preservation.
- All nine chart variants rendered at 480- and 800-pixel widths (18 checks)
  without Vega compiler/runtime warnings or invalid geometry. The actual
  selling spike and original-price annotations remain present.
- The live Streamlit agent API confirmed the step strip precedes the dropdown,
  the walkthrough figure sits at the main page level, both chart pairs occupy
  separate page columns, and the selling axis has the expected display scale.
  Server output contained no app warnings or tracebacks.
- No browser surface is available for a direct check of spacing at 100% zoom.
  Checks use AI assistance; recorded artifacts and unrelated files are unchanged.

Legend revision, 17 December 2026:

- Replaced in-plot average text with numeric dotted-line legends; solid-line
  price legends include AUD/MWh and the linear/compressed scale label. Removed
  the separate axis/style captions. The green takeaway and broader layout
  suggestions remain proposals and were not implemented in this revision.
- AppTest passed for both legend groups and all three pair selections. Twelve
  Vega renders (six charts at 480/800 pixels) showed the correct average values,
  full legend headings and line samples without compiler/runtime warnings.
  Explicit title limits prevent the truncation found during verification.

Project guide and diagnostic explanation revision, 17 December 2026:

- Added the collapsible static project guide, removed the large main-page image,
  replaced the two introductory prose cards with a two-row Mermaid flow, and
  added the green June 12 hindsight takeaway before the margin bars.
- AppTest passed for all three views, the six-stage static sidebar, step
  navigation/preservation, idle-example reset, pair selection/preservation, five
  diagnostic charts, and the computed 8,357.65 AUD takeaway.
- The live Streamlit agent API confirmed the diagram and accessible description,
  all three pair highlights, the takeaway's position after the price charts and
  before the daily margin chart, and navigation to the other two views. Server
  output contained no app warnings or tracebacks.
- The installed Mermaid flowchart parser accepted the diagram's grammar and
  two left-to-right rows. This was a syntax/structure check with browser text
  sanitization omitted, not a rendered visual check. AppTest does not expose
  this new diagram element; its presence was verified through the live API.
- No browser surface was available to inspect the final spacing or sidebar
  collapse at 100% zoom. These checks use AI assistance, not independent review.
  Trading calculations, saved artifacts, other dashboards and the original
  project image were not changed.

Illustrated guide and restored motivation revision, 17 December 2026:

- Replaced the text-only guide with seven stacked views of the original
  picture: three strategies, followed by stages 1–6. The SVG embeds the unchanged
  JPEG once and clips each panel into its own viewport. The goal wraps below
  the picture so its original wide strip is not reduced to unreadable text.
- Restored the recursive-forecasting question before explicitly introducing
  the hypothetical 90-versus-110 example. The comparison and midnight-information
  caveat now precede the June population and results.
- Checked valid SVG structure, seven panel viewports and one embedded source;
  verified the original JPEG's hash was unchanged. The live agent API confirmed
  the guide image, accessible description and exact motivation/example/diagram/
  comparison/caveat/June ordering, without app errors or server warnings.
- AppTest passed for the removal of the text-only list and global controls,
  revised introductory order, preserved step navigation, unchanged annual
  shortfall and June 12 margin increase. Scoped whitespace checks passed.
- A headless browser preview was blocked by the environment; final visual
  spacing and panel boundaries still need a browser review. No trading logic,
  saved results, dependencies or other dashboards were changed.

Input emphasis and legend fit revision, 17 December 2026:

- Made the input question a separate bold line and bolded only the diagram's
  two input labels/values. Price legends use two rows; average-price legends
  stack beneath them. Charts have extra height for these legend groups.
- Eighteen actual-data Vega renders (three pair highlights, buying/selling,
  320/480/800-pixel widths) retained full labels and numbers inside the SVG
  bounds, with no compiler/runtime warnings. June 12 accounting is unchanged.
- Mermaid parsing checked the intended input markup; AppTest navigation/highlight
  checks and a fresh live app confirmed the final chart configuration. The server emitted no
  app warnings or tracebacks. Browser appearance remains a manual review.

Bold-label correction, 17 December 2026: subsequent browser feedback showed
literal `<b>` tags, which the earlier source checks had not detected as a
rendering problem. Those tags are removed. A native `inputEmphasis` class sets
`font-weight:bold` on only the two input nodes. Parser/style-assignment and
live-app checks passed; no browser was available to verify the final appearance.
