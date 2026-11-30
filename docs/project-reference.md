**Battery Scheduling: Offline Project Reference**

**Date:** 7 November 2026
**Last updated:** 30 November 2026
**Status:** current offline reference; implementation and empirical evidence are linked separately.

This document is the current reference for the smaller, offline project.
Earlier scope proposals included cloud execution and live monitoring; those
requirements do not apply to this MVP.

Read this document from top to bottom: the business decision comes first, then
the physical and financial mechanics, then how the experiment will test the
decision. **Agreed** identifies selected project direction. **Illustrative**
identifies synthetic teaching examples. **Proposed** identifies a recommendation
that has not been adopted. **Open** identifies a choice or investigation still
required. Numerical examples do not silently become project settings.

**Progress as of 30 November 2026:** the
[modelling spec](../specs/model-development.md) now records the five-minute
midnight forecasting contract, 2022 initial fitting history, sampled 2023 tuning,
2024 development evaluation, recursive HGB forecasts and fresh daily refitting.
The [first](../notebooks/model_iteration.ipynb) and
[second iteration](../notebooks/model_iteration_v2.ipynb) notebooks contain the
saved evidence and comparison; the second configuration is selected for planning
the final backtest, with no further model iteration for this MVP. Numerical
battery settings and the final trading protocol remain open. This is modelling
progress, not evidence that trading simulation or final-2025 evaluation is complete.

**Contents**

- [1. Purpose and value](#1-purpose-and-value)
- [2. What the finished project demonstrates](#2-what-the-finished-project-demonstrates)
- [3. Domain reference: from electricity to a scheduling decision](#3-domain-reference-from-electricity-to-a-scheduling-decision)
- [4. Historical experiment methodology](#4-historical-experiment-methodology)
- [5. Implementation and reproducibility](#5-implementation-and-reproducibility)
- [6. MVP scope, completion criteria, and open decisions](#6-mvp-scope-completion-criteria-and-open-decisions)
- [7. Delivery sequence and deferred extensions](#7-delivery-sequence-and-deferred-extensions)

# 1. Purpose and value

A battery operator decides when to draw electricity from the grid, when to
deliver stored energy back to it, and when to remain idle. Buying energy at one
price and selling it later at another is energy arbitrage. The difference must
cover energy losses and the operating costs represented in the experiment.

The project asks:

> Can schedules selected using electricity-price forecasts achieve higher
> simulated trading margin than a simple heuristic that does not forecast prices?

Forecasting supplies predictions. Scheduling converts them into actions.
Historical simulation scores those already-selected actions against the prices
that subsequently occurred. This connection is the main demonstration of how
data science can support a business objective.

Better price predictions and better decisions are separate findings. A model
can reduce average forecast error while missing the few price opportunities
that matter most to margin. Likewise, a strategy earning AUD 80 has not improved
on a heuristic earning AUD 100 under the same assumptions.

**Agreed:** prioritize a small, complete offline experiment with clear assumptions,
modest software modularity, and an understandable business comparison. Production
deployment, cloud infrastructure, and continuous operation are deferred.

A reproducible negative result can complete the project. The purpose is to test
whether forecasts help, explain the extent of any improvement or shortfall, and
identify limitations. Outperforming the heuristic is not an acceptance criterion.

The financial outcome is **simulated trading margin**, not complete business
profit. The accounting below includes charging energy, discharge revenue, and
an assumed wear cost. It does not establish commercial viability after capital,
financing, connection, market participation, or other omitted costs.

# 2. What the finished project demonstrates

A reader should be able to understand the business question, approach, and main
result from a short README and a few charts, with a notebook or script providing
the complete reproducible walkthrough.

The finished demonstration will show:

1. **A historical decision and its information:** what the operator would have
   known when making the decision, the target period, and the battery assumptions.
2. **Predicted prices and selected actions:** a charging block and a later
   discharging block, with quantities and predicted margin, or a deliberate idle
   decision. Invalid inputs must be distinguishable from idle.
3. **Subsequent outcomes:** actual prices during the selected blocks and the
   resulting realised margin, without changing the actions using hindsight.
4. **A fair comparison:** the non-forecast heuristic, a simple historical forecast
   passed through the scheduler, and an ML forecast passed through that same
   scheduler, all evaluated under the same battery accounting.
5. **Interpretation and reproduction:** where the approach succeeded or failed,
   how much evidence supports the result, and how to obtain the inputs and run
   the experiment.

Proposed presentation elements are cumulative margin by strategy, a breakdown of
differences against the heuristic, and an annotated example day. Exact charts and
metrics will be fixed before final-test interpretation. A live dashboard is not
required.

The deliverables are a documented repository, reusable Python functions, a
working notebook or script demonstrating the process, and explanatory results.
Forecast resolution, development/final dates and the modelling choice are
recorded in the [modelling spec](../specs/model-development.md). Numerical battery
settings and trading rules remain open; their decision gates appear in the
[ordered MVP checklist](#6-mvp-scope-completion-criteria-and-open-decisions).

# 3. Domain reference: from electricity to a scheduling decision

## 3.1 Energy, power, capacity, and losses

Charging draws energy from the grid into a battery system. Discharging delivers
energy from storage back to the grid. Both take time.

| Quantity                        | Meaning                                                | Unit |
| ------------------------------- | ------------------------------------------------------ | ---- |
| Charging or discharging power   | Rate of energy transfer                                | MW   |
| Energy transferred              | Quantity drawn, stored, or delivered                   | MWh  |
| Usable capacity                 | Maximum energy permitted in the modelled storage range | MWh  |
| Stored energy / state of charge | Energy currently held within that range                | MWh  |

Power is analogous to speed; energy transferred is analogous to distance. At
constant power, with duration measured in hours:

$$
E=P\Delta t.
$$

At 1 MW, five minutes transfers $1\times 5/60=1/12$ MWh; one hour transfers
1 MWh. Drawing 1 MWh in five minutes would require 12 MW. The relationship is a
unit calculation; choosing a particular power, quantity, or duration is a
modelling decision.

Power and capacity impose different limits. More storage capacity does not
make the system accept energy faster. Available headroom also depends on the
energy already stored. The Australian Government's battery guide distinguishes
capacity, power, and efficiency losses in these terms. [Battery fundamentals][batteries].

Grid input, stored energy, and grid output must be distinguished. For grid energy
$E$ drawn and charging efficiency $\eta_c$, the storage increase is $\eta_c E$.
If discharging efficiency is $\eta_d$, a complete cycle returns
$\eta_c\eta_d E$ to the grid. Define round-trip efficiency as
$\eta=\eta_c\eta_d$. A 90% round-trip assumption means 1 MWh drawn can yield
0.9 MWh delivered over the cycle; it does not mean capacity shrinks by 10% each
cycle.

**Energy loss** reduces the energy available to sell. **Wear** represents the
asset deterioration associated with use. Here, wear is approximated by a fixed
cost per MWh discharged. These are separate effects: do not account for reduced
output and then subtract the same energy loss again as an additional cost.

In this model, zero stored energy means the bottom of the **usable** storage
range. It is not a claim that real battery cells should be physically depleted.
Capacity values, efficiency values, and the allocation between charging and
discharging losses remain open.

## 3.2 Spot prices, AEMO, and the five-minute clock

The National Electricity Market (NEM) is a wholesale market. AEMO, the Australian
Energy Market Operator, coordinates dispatch; the battery operator is the
decision-maker represented by this experiment. Electricity flows between the
grid and battery, not physically through AEMO. [Market overview][nem].

At a high level, supply offers, demand, and system/network constraints enter the
dispatch process, which determines dispatch and regional prices. AEMO's NEM
dispatch engine maximizes the value of trade subject to constraints. Predicting
the resulting price is different from recreating that engine. [Dispatch process][dispatch].

**Illustrative intuition:** ignoring network and other constraints, suppose
100 MW is offered at AUD 50/MWh and another 50 MW at AUD 150/MWh. Meeting
120 MW requires some of the higher-priced supply. This illustrates why the
offers needed to meet demand affect price; it is not the real pricing algorithm.

The regional reference price, **RRP**, is expressed in AUD/MWh. An interval
priced at AUD 100/MWh costs AUD 8.33 for a 1 MW charging action lasting five
minutes, because only $1/12$ MWh is drawn. It is not AUD 100 merely because an
action took place in that interval. [AEMO price-field definition][data-model].

Five-minute settlement commenced on 1 October 2021. It aligns dispatch and
financial settlement at five-minute intervals. [Five-minute settlement][five-minute].
The clock continues through the day regardless of when a battery starts.

Interval labels and publication times are different concepts. An interval-ending
label of 01:05 identifies the interval from 01:00 to 01:05, not an instruction
to start charging at 01:05. AEMO documentation illustrates this endpoint
convention; the selected CSV's exact convention must still be verified.
[Interval conventions][intervals].

Use explicit start/end windows in the experiment. For example, $[01{:}00,02{:}00)$
includes the twelve five-minute periods with ending labels 01:05 through 02:00.
An interval with ending label 01:00 belongs to the preceding hour.

Examples here use NEM market time: AEST, UTC+10, without daylight saving. Do
not interpret summer market timestamps as Sydney or Melbourne daylight-saving
time. AEMO documents this convention in its report methodology; source parsing
must be checked before implementation. [Market-time convention][market-time].
The example target day is midnight to midnight in this time convention; that
does not define the day boundary of every AEMO market product.

At negative prices, charging has a negative energy cost and discharge has
negative revenue under this accounting. Genuine negative prices and spikes must
not automatically be treated as corrupt data. A negative charging price alone
does not guarantee a profitable complete cycle.

## 3.3 A complete operating instruction

An instruction must identify **when**, **how much**, and **how the energy is
transferred**. A time such as 01:00 alone is insufficient.

| Element                   | Illustrative charging instruction                          |
| ------------------------- | ---------------------------------------------------------- |
| Dated operating window    | Target day, 01:00-02:00 market time                        |
| Included market intervals | Twelve consecutive five-minute intervals                   |
| Grid input quantity       | 1 MWh total                                                |
| Power profile             | Constant 1 MW throughout the hour                          |
| Feasibility check         | Charging limit and storage headroom, accounting for losses |

With constant power, the quantity and window duration determine power. At 1 MW,
each five-minute portion draws $1/12$ MWh, totaling 1 MWh. Their individual
costs can differ because their prices differ.

Discharging needs the same explicit description. In an illustrative 90%
round-trip cycle, a later one-hour discharge at 0.9 MW delivers 0.9 MWh total,
or 0.075 MWh per five-minute interval.

These powers, durations, and quantities are examples, not selected project
settings. A feasible instruction must respect storage capacity, initial stored
energy, both power limits, losses, and the required final stored energy.

## 3.4 Scheduling policies and separate meanings of resolution

A policy defines which actions may be selected. The following are different
policies, even when all use five-minute source prices:

| Policy                     | Allowed action                                                      | Consequence                                                            |
| -------------------------- | ------------------------------------------------------------------- | ---------------------------------------------------------------------- |
| One five-minute pair       | One five-minute charge and one later five-minute discharge, or idle | A 1 MW charging limit permits at most 0.0833 MWh drawn                 |
| One continuous hourly pair | One one-hour charge and one later one-hour discharge, or idle       | More energy can transfer; start-time restrictions must be stated       |
| Multiple selected blocks   | Several charging/discharging intervals, possibly separated          | Requires a broader power and stored-energy scheduling policy; deferred |

A continuous hour is one operating episode spanning twelve market intervals.
It is not twelve independently selected charging episodes. Start times are
another choice: a one-hour block could be restricted to whole hours or allowed
to start at 01:05. The MVP's final duration/alignment is **open**.

Keep the following concepts separate:

| Concept                           | Question                                                      |
| --------------------------------- | ------------------------------------------------------------- |
| Forecast resolution               | Predict five-minute prices or hourly averages?                |
| Operating duration and start grid | How long does each action last, and when may it begin?        |
| Decision frequency                | Choose the schedule once daily or revise it during operation? |
| Evaluation resolution             | At which intervals are actual energy transfers scored?        |

Daily decisions can use 288 five-minute predictions for a complete target day.
Five-minute forecasts do not require a new decision, model execution, or model
fit every five minutes.

An hourly model predicts one average per hour. Repeating that prediction across
twelve slots adds no information about within-hour variation. Five-minute
predictions can be combined to score an hour; an hourly forecast cannot identify
the cheapest five-minute slot inside it.

## 3.5 Agreed fixed-battery simplification

**Agreed:** use one fixed battery configuration for the first experiment, with
one continuous charging block and one later continuous discharging block, or
idle. Select the complete schedule at the decision time and keep it fixed for
historical scoring. Block durations and permitted start times remain open.

The common-feasibility simplification relies on these assumptions:

- Every candidate charging block has the same configured duration, and every
  candidate discharging block has the same configured duration.
- The same capacity and charging/discharging power limits apply to every pair.
- Each target period starts empty and ends empty within the usable storage range.
- Conversion efficiencies and wear cost per MWh are constant.
- No additional energy is lost while waiting; no limits change with time.
- Price-taking: simulated actions do not change the regional prices.
- There are no fixed start costs or other quantity-dependent nonlinear costs.
- Power is constant within each chosen block; discharge starts at or after the
  charging block ends.

The two duration values may be specified separately; they are fixed across
candidates. Numerical settings are not adopted by this list.

Under these assumptions, calculate one common maximum feasible grid input
$E_{\max}$ before comparing prices. It must fit the charging power/time limit,
the output-side discharging power/time limit, and available storage capacity.
For an empty battery, the compact bound is:

$$
E_{\max}=\min\left(
P_c^{\max}\Delta_c,\;
\frac{P_d^{\max}\Delta_d}{\eta},\;
\frac{C}{\eta_c}
\right).
$$

Here $P_c^{\max}$ and $P_d^{\max}$ are the respective MW limits,
$\Delta_c$ and $\Delta_d$ are hours, and $C$ is usable MWh capacity.
The second term uses grid output $\eta E$; the third uses storage increase
$\eta_c E$. The charging/discharging loss allocation must be recorded once
numerical settings are selected. If $E_{\max}=0$, no positive-quantity cycle is
feasible.

The aim is a feasible comparison, not detailed battery engineering. Increasing
capacity may do nothing for a five-minute policy if power already limits input.
Multiple battery scenarios are not required for this MVP.

## 3.6 From price predictions to a selected schedule

For a candidate pair $(i,j)$, let:

| Symbol       | Definition                                               | Unit               |
| ------------ | -------------------------------------------------------- | ------------------ |
| $E$        | Energy drawn from the grid to charge                     | MWh                |
| $\eta$     | Round-trip efficiency; output is $\eta E$              | Fraction           |
| $c$        | Wear cost per MWh delivered to the grid                  | AUD/MWh discharged |
| $\hat P_i$ | Predicted average price over charging block $i$        | AUD/MWh            |
| $\hat P_j$ | Predicted average price over later discharge block $j$ | AUD/MWh            |

At constant power within the blocks:

$$
M_{i,j}(E)
=\underbrace{\eta E\hat P_j}_{\text{discharge revenue}}
-\underbrace{E\hat P_i}_{\text{charging cost}}
-\underbrace{c\eta E}_{\text{wear cost}}.
$$

The predicted margin rate per MWh **drawn** is:

$$
m_{i,j}=\eta\hat P_j-\hat P_i-c\eta,
\qquad M_{i,j}(E)=E\,m_{i,j}.
$$

Setting $E=1$ makes the numerical margin equal to this rate; it does not make a
1 MWh action physically feasible in five minutes. A rate of AUD 69 per MWh drawn
yields only AUD 5.75 when the feasible draw is $1/12$ MWh.

Because margin is linear in quantity, positive $m_{i,j}$ calls for the largest
feasible input; otherwise idle is preferred, including a zero-margin tie.
With the same positive $E_{\max}$ for every pair:

$$
\underset{(i,j)\ \mathrm{feasible}}{\operatorname{argmax}}
E_{\max}m_{i,j}
=
\underset{(i,j)\ \mathrm{feasible}}{\operatorname{argmax}}
m_{i,j}.
$$

Calculate $E_{\max}$ once, score the feasible non-overlapping pairs, choose the
highest positive rate, and use $E_{\max}$; otherwise remain idle. A deterministic
tie rule between equally scoring positive pairs remains to be selected.
Missing or invalid predictions are **unavailable**, not evidence that idle is
economically optimal.

This chooses the best predicted margin within the restricted policy. ML supplies
prices; it is not itself the scheduler. Neither the formula nor a point prediction
establishes risk-optimal or expected-profit-optimal behavior. The selected
forecasting workflow ranks candidates by pooled MAE; that statistical criterion
does not directly optimize realised trading margin.

## 3.7 Two worked scenarios from prediction to historical outcome

**Illustrative only:** every price and result in this subsection is synthetic.
The same target day, source price pattern, battery, and heuristic are used in
both scenarios. These examples demonstrate mechanics, not model performance.

At 18:00 on day $D$, suppose the forecast uses eligible observations ending by
17:00, with assumed availability by the decision time, and predicts day $D+1$.
Those times are teaching assumptions, not adopted production or backtest settings.
All tomorrow's predictions are supplied before actions are selected; tomorrow's
actual prices are used only afterwards.

For this example, use a 1 MW charging/discharging limit, 1 MWh usable capacity,
and empty initial/final storage. To make the loss convention explicit, allocate
all conversion loss to discharge: $\eta_c=1$, $\eta_d=0.9$, hence $\eta=0.9$.
This is an illustrative accounting convention, not a measured battery property.
Both blocks last one hour, so $E_{\max}=1$ MWh. Charge at 1 MW and discharge at
0.9 MW. Wear is AUD 10/MWh discharged, or AUD 9 for this cycle.

Each row below gives the value for **every five-minute interval** within the
listed window. The 01:05-02:05 row contains twelve identical intervals. All
windows refer to day $D+1$.

| Window                           | Predicted price, AUD/MWh | Actual price, AUD/MWh |
| -------------------------------- | -----------------------: | --------------------: |
| 01:00-01:05                      |                      120 |                   160 |
| 01:05-02:05                      |                       30 |                    40 |
| 03:00-04:00                      |                       60 |                    60 |
| 08:00-09:00                      |                      120 |                   100 |
| 18:00-19:00                      |                      110 |                   110 |
| Every other five-minute interval |                       70 |                    70 |

The predefined non-forecast heuristic charges 03:00-04:00 and discharges
18:00-19:00. It does not inspect target-day actual prices when choosing actions.
The heuristic is illustrative; the project's exact heuristic remains open.

### Scenario A: five-minute forecasts and five-minute start times

The forecasting output contains 288 interval predictions. The scheduler searches
one-hour charging/discharging blocks starting on five-minute boundaries, fully
within the target day, with discharge no earlier than charge completion.

It selects charge 01:05-02:05 and discharge 08:00-09:00. Predicted average prices
are AUD 30/MWh and AUD 120/MWh:

$$
\hat M_A=0.9(1)(120)-(1)(30)-(10)(0.9)(1)
=108-30-9=\mathrm{AUD}\ 69.
$$

The actions stay fixed. Actual charging cost is AUD 40 and actual discharge
revenue is AUD 90:

$$
M_A=90-40-9=\mathrm{AUD}\ 41.
$$

### Scenario B: hourly forecasts and hourly start times

The output contains 24 hourly predictions. For this controlled example, obtain
them by averaging the synthetic five-minute predictions above. This is not a
requirement to train a five-minute model before an hourly model: an hourly model
can learn hourly targets directly.

For 01:00-02:00, the predicted average includes one interval at 120 and eleven at
30:

$$
\hat P_{01{:}00\text{-}02{:}00}
=\frac{120+11(30)}{12}=37.50.
$$

Searching one-hour blocks on hourly boundaries selects charge 01:00-02:00 and
discharge 08:00-09:00:

$$
\hat M_B=108-37.50-9=\mathrm{AUD}\ 61.50.
$$

Score the chosen actions against actual five-minute prices. At constant 1 MW,
each charging interval draws $1/12$ MWh. The first costs more than the remaining
eleven:

$$
\text{Actual charging cost}
=160\left(\frac{1}{12}\right)
+11(40)\left(\frac{1}{12}\right)
=\mathrm{AUD}\ 50.
$$

Actual discharge revenue is again AUD 90:

$$
M_B=90-50-9=\mathrm{AUD}\ 31.
$$

### Baseline comparison and what the examples establish

The fixed heuristic earns:

$$
M_{\mathrm{heuristic}}=0.9(1)(110)-(1)(60)-(10)(0.9)(1)
=99-60-9=\mathrm{AUD}\ 30.
$$

| Strategy        | Charging window | Discharging window | Predicted margin, AUD | Realised margin, AUD | Realised difference from heuristic, AUD |
| --------------- | --------------- | ------------------ | --------------------: | -------------------: | --------------------------------------: |
| Scenario A      | 01:05-02:05     | 08:00-09:00        |                 69.00 |                41.00 |                                  +11.00 |
| Scenario B      | 01:00-02:00     | 08:00-09:00        |                 61.50 |                31.00 |                                   +1.00 |
| Fixed heuristic | 03:00-04:00     | 18:00-19:00        |                 30.00 |                30.00 |                                    0.00 |

The heuristic's predicted figure is a diagnostic calculation using the same
synthetic forecasts; it is not information used by that policy to select actions.

Scenario A avoids the expensive first five minutes by moving the whole charging
hour. It does **not** move 1 MWh in a single five-minute interval. This comparison
changes both forecast resolution and permitted start times; it does not isolate
the forecasting effect or show that five-minute ML is better.

An hourly forecast is evaluated against the actual hourly average, which is
AUD 50/MWh for the charging hour here. Financial scoring can still use all
five-minute actuals. For a complete hour and constant power $p$:

$$
\sum_{k=1}^{12}P_k\,p\left(\frac{1}{12}\right)
=\left(\frac{1}{12}\sum_{k=1}^{12}P_k\right)(p\times1).
$$

Thus hourly-average accounting equals the five-minute sum for this action,
despite the price jump. It does not require small within-hour variation. If power
varies within the hour, an ordinary price average generally cannot reproduce
the action's cost.

# 4. Historical experiment methodology

## 4.1 Source data, grain, and quality

**Agreed:** begin with AEMO's aggregated price/demand dataset; defer other source
families. Calendar features can be derived from timestamps. The modelling
experiment uses VIC1. The data endpoint is the starting source, not proof of
data readiness; see the [validation spec](../specs/validation.md) for the
implemented source checks and publication contract.
[Historical download entry point][aggregated].

The initial source questions are listed below as working interpretations.
Implemented answers for schema, categories, interval endings and coverage live
in the validation spec; detailed TOTALDEMAND lineage remains unresolved.

| Field          | Working interpretation       | Investigation required                                |
| -------------- | ---------------------------- | ----------------------------------------------------- |
| REGION         | Market-region identifier     | Confirm values and selected population                |
| SETTLEMENTDATE | Interval timestamp           | Confirm endpoint, timezone, cadence, and day boundary |
| RRP            | Regional price, AUD/MWh      | Confirm categories and revision/duplicate handling    |
| TOTALDEMAND    | Demand series expected in MW | Verify its exact upstream meaning and lineage         |
| PERIODTYPE     | Record category              | Inspect values and determine appropriate inclusion    |

Do not silently equate TOTALDEMAND with all consumer usage, an energy quantity,
Operational Demand, or another dashboard's demand field. The aggregated download
page does not by itself establish the CSV's exact upstream mapping. Preserve
source names and make unresolved semantics visible.

The expected observation grain is region by five-minute interval, with category
or version distinctions resolved explicitly. Test candidate keys rather than
assuming a timestamp alone is unique. Preserve original files, URLs, retrieval
times, and content identifiers/hashes; historical files may be revised.

Record inclusion rules and coverage by period. Distinguish an absent record,
a present null, a conflicting duplicate, and an invalid value. For an hourly
price target, require twelve unique usable five-minute prices; do not silently
average an incomplete hour. Whether to withhold, exclude, or otherwise handle
incomplete examples remains open and must be fixed before final testing.

Keep genuine price extremes. Demand aggregation, if used, is a summary of
reported MW values, not automatically a measured energy total. Preserve original
five-minute observations even if the first modelling dataset is hourly.

## 4.2 Simulated decision time and point-in-time availability

An offline program may simulate many historical decisions in one execution.
Its execution timestamp is not the historical information boundary. A live job
is simply an automated program run; such daily production operation is deferred.

| Time concept            | Meaning in the offline experiment                                                     |
| ----------------------- | ------------------------------------------------------------------------------------- |
| Simulated decision time | When the historical operator is assumed to select actions                             |
| Observation cutoff      | Latest permitted observation interval for historical features                         |
| Target start/end        | Future interval whose price is predicted                                              |
| Source publication time | When that source version became available, where known                                |
| Retrieval time          | When the project downloaded a file; provenance rather than proof of past availability |

An observation must satisfy its observation-time cutoff **and** the availability
rule. An interval-ending label does not establish when the value was published.
Future target values must never enter the decision through a join, rolling
summary, preprocessing fit, or retrospective revision.

For example, at noon today, tomorrow's 18:00 price minus a 24-hour lag refers to
today at 18:00: still future information. Likewise, an 18:00 decision with a
17:00 cutoff cannot use all of today's observed evening prices to predict
tomorrow's evening.

The accepted modelling convention is D 00:00 in fixed UTC+10, using actuals
through settlement date D 00:00. Assume immediate interval-ending availability
and instantaneous fitting, forecasting and scheduling for all 288 intervals
of operating day D. This is a simulation assumption, not measured source
availability or a computation guarantee. The 18:00/17:00 worked examples above
remain synthetic alternatives, not the selected timing contract.

Monthly files may not retain original vintages or publication timestamps. If
original availability cannot be reconstructed, describe the experiment as an
approximation using historical files and an explicit availability assumption.
Do not claim a fully reconstructed real-time backtest. Downloading a file today
neither proves it was known historically nor makes every historical observation
ineligible; its original availability is the relevant question.

## 4.3 Development and final historical test

Use chronological **training**, **validation**, and **final historical test**
periods. Training and validation together form development. The later historical
period is the final test; a separate additional period is not required.

| Period                | Permitted use                                     |
| --------------------- | ------------------------------------------------- |
| Training              | Fit preprocessing and the forecasting model       |
| Validation            | Make limited feature, model, and strategy choices |
| Final historical test | Evaluate the frozen experiment on later decisions |

Keep all targets for a decision together when assigning periods. At each
simulated fitting boundary, training labels must already be available. The
modelling spec selects 2022 initial history, sampled 2023 tuning and full-2024
development evaluation, with 2025 operating days reserved for final evaluation.
It defines observed-target tuning coverage and complete-day forecast/baseline
comparison; trading eligibility still needs its own decision.

The development workflow uses fresh daily fits on expanding actual history,
with selected constructor settings fixed throughout each replay. Freezing the
procedure does not require retaining one fitted estimator for the whole year.
Confirm the final history/refitting and source-version policy before evaluating
2025; future actuals must never enter earlier decisions.

Final-test outcomes must not guide repeated feature or policy selection. Failure
analysis is legitimate, but improvements suggested by those outcomes belong to
later development and should not be presented as untouched final-test evidence.

## 4.4 Comparators and historical scoring

The comparison has distinct roles:

| Approach                                       | Role and current status                                                                        |
| ---------------------------------------------- | ---------------------------------------------------------------------------------------------- |
| Non-forecast heuristic                         | Primary business comparator; exact rule remains open                                           |
| Simple historical forecast plus scheduler      | Agreed transparent forecast comparator; weekly seasonal repetition is a working proposal       |
| One fitted ML forecast plus the same scheduler | Evaluate the additional value of the learned forecasts                                         |
| Idle                                           | Zero incremental-margin reference under the stated accounting                                  |
| Perfect foresight                              | Optional hindsight benchmark under identical constraints; never an available operator strategy |

A fixed charge/discharge pair selected only from development data is a proposed
heuristic. It must not use target-day actuals to skip losing cycles. Define any
idle rule and other settings before testing.

Using the same scheduler for simple and ML forecasts helps distinguish forecast
value from a change in scheduling policy. Beating the heuristic alone does not
prove the ML forecast adds more value than a simple historical forecast.
Comparisons against AEMO forecasts are deferred with external forecast ingestion;
do not claim superiority over information already available to operators.

For each simulated decision: build eligible inputs, predict target prices,
select and freeze actions, and only then score them against target-period actual
five-minute prices. Actuals must not influence the selected windows or quantity.
Apply the same battery settings and accounting to all strategies.

Forecast accuracy compares hourly predictions with actual hourly averages, or
five-minute predictions with five-minute actuals. Trading evaluation compares
the financial outcomes of the selected actions. These are different evaluations
on the same final historical period.

## 4.5 Metrics, coverage, and limits of interpretation

Incremental realised margin against the heuristic is the central business
outcome. A proposed report includes cumulative/average daily margin, matched-day
differences, losing-day frequency, worst daily outcomes, and monthly breakdowns.
Use forecast error such as MAE/RMSE at the matching target resolution to diagnose
behavior rather than as the sole success criterion. Exact metrics and breakdowns
must be selected before final-test inspection.

State how many days/hours support every comparison. Decide eligibility and
missing-data treatment before scoring, and report exclusions and strategy
availability. Compare common eligible dates where needed; do not silently remove
bad outcomes or treat an unavailable strategy as earning a valid idle result.

Explain whether gains concentrate in a few extreme events and where predictions
select poor actions. Small event counts and a short seasonal window limit
generalization. Positive simulated margin is not proof of business profitability.

# 5. Implementation and reproducibility

## 5.1 Modest software boundaries and notebook roles

The experiment should expose a clear chain without a general framework:

| Responsibility            | Boundary                                                                            |
| ------------------------- | ----------------------------------------------------------------------------------- |
| Ingestion and preparation | Preserve source data and produce validated interval observations                    |
| Feature construction      | Use only inputs eligible at the supplied historical decision time                   |
| Forecasting               | Return predicted prices associated with a region and explicit target windows        |
| Scheduling                | Receive predictions and battery/policy settings; return actions or idle/unavailable |
| Scoring                   | Receive frozen actions and actual prices; calculate realised margin and comparisons |
| Experiment/presentation   | Coordinate the process and explain evidence, assumptions, and limitations           |

Future actual prices belong to scoring, not scheduler inputs. A hindsight
benchmark must be explicitly separate. Keep durations and timestamps explicit
rather than embedding a global assumption of 24 outputs. Exact modules, schemas,
and function signatures will follow the selected experiment contract.

Development notebooks may explore ingestion, preprocessing, and functions using
small examples. Move stable reusable logic into Python modules and import it
into the demonstration notebook/script. Do not maintain duplicate implementations
of accounting or scheduling in different notebooks.

One ML model implementation with limited experimentation is the intended scope;
the algorithm and prediction objective are open. Scheduling needs representative
predicted prices for its blocks. Prediction intervals may be a later reporting
addition, but are not required. Separate hourly intervals do not automatically
define uncertainty for a selected cycle's margin or a risk-aware policy.

## 5.2 Reproducing an environment and an experimental result

**Open:** environment manager/workflow, Python version, packages, version policy,
and reproducibility artifact choices. Conda plus pip is the familiar workflow;
uv was discussed but no migration was selected.

One proposed Conda/pip arrangement is:

| Proposed artifact                          | Purpose                                                                   |
| ------------------------------------------ | ------------------------------------------------------------------------- |
| environment.yml                            | Record the Conda bootstrap, Python version, and pip requirement           |
| requirements.txt                           | Maintained direct project dependencies                                    |
| requirements-frozen.txt                    | Snapshot of installed Python packages including transitive versions       |
| README                                     | Tested platform/tool versions and exact setup/data/execution instructions |
| Experiment configuration and data manifest | Splits, seeds, settings, source identity, and input versions              |

These filenames are proposals, not files created by this reference. A pip freeze
snapshot records installed packages; it does not calculate a solver-generated
lockfile. [pip snapshot behavior][pip-freeze]. If Conda-managed packages are
changed after pip installation, environment recreation may be necessary; keep
the manager responsibilities explicit. [Conda and pip guidance][conda].

Environment recreation alone does not reproduce a result. Record the data
snapshot or acquisition recipe, source hashes/versions, interval conventions,
split dates, features, model settings, seeds, battery/policy settings, and code
version. Inspect snapshots for local paths or unrelated packages before sharing.

Verification should recreate a fresh environment, check dependency compatibility,
and run the documented experiment or restart the notebook kernel and execute all
cells. Compare outputs and state the tested platform and any numerical tolerance.
Do not claim cross-platform or exact numerical reproduction without checking it.

# 6. MVP scope, completion criteria, and open decisions

The MVP combines the deliverables in [section 2](#2-what-the-finished-project-demonstrates)
with the agreed simplifications in [section 3](#3-domain-reference-from-electricity-to-a-scheduling-decision)
and the evaluation discipline in [section 4](#4-historical-experiment-methodology).
The checklist is the work order: resolve a decision before implementing its
dependent behavior. Items remain unchecked until their completion evidence exists;
agreement on direction is not evidence that implementation has been completed.

- [X] **1. Establish the development environment.** Select and record the environment workflow, Python version, initial dependencies, and recreation instructions. **Evidence:** an isolated working environment and its documented recipe; see [reproducibility](#52-reproducing-an-environment-and-an-experimental-result).
- [X] **2. Inspect the historical source data.** Confirm fields, region, units, timestamp conventions, categories, coverage, and availability limitations. **Evidence:** a source dictionary and coverage/quality assessment identifying unresolved lineage; see [source data](#41-source-data-grain-and-quality).
- [ ] **3. Finalize the decision and resolution contract.** Select decision time, input cutoff, target horizon, forecast resolution, operating-block durations, and permitted start times. **Evidence:** recorded choices and an eligible/ineligible information example; see [policy alternatives](#34-scheduling-policies-and-separate-meanings-of-resolution) and [decision timing](#42-simulated-decision-time-and-point-in-time-availability).
- [ ] **4. Finalize the fixed battery configuration.** Record capacity, charging/discharging power limits, efficiencies, wear cost, and initial/final stored energy; calculate and hand-check the common maximum feasible grid input. **Evidence:** one parameter set, loss convention, and feasible input/output/power calculation; see [fixed-battery assumptions](#35-agreed-fixed-battery-simplification).
- [ ] **5. Define the historical populations and splits.** Record inclusion rules, required history, and chronological training, validation, and final-test boundaries. **Evidence:** exact dated populations with no target/label leakage at boundaries; see [development and final test](#43-development-and-final-historical-test).
- [ ] **6. Define the comparison protocol.** Specify the non-forecast heuristic, simple historical forecast, fitting/refitting policy, metrics, common coverage, and invalid-data behavior before inspecting final-test outcomes. **Evidence:** definitions sufficient to reproduce all comparisons and distinguish idle from unavailable; see [comparators](#44-comparators-and-historical-scoring) and [metrics](#45-metrics-coverage-and-limits-of-interpretation).
- [ ] **7. Prepare validated historical inputs.** Preserve source snapshots and provenance; implement the selected interval, aggregation, and completeness rules. **Evidence:** identified input versions and validation summaries covering keys, categories, missingness, and boundaries; see [source handling](#41-source-data-grain-and-quality).
- [ ] **8. Verify scheduling and financial accounting.** Check known examples, efficiency and wear, power/capacity feasibility, negative prices, idle, and unavailable inputs. **Evidence:** small deterministic cases with expected actions and dollar amounts, including the selected policy's boundaries; see [margin calculation](#36-from-price-predictions-to-a-selected-schedule) and [worked scenarios](#37-two-worked-scenarios-from-prediction-to-historical-outcome).
- [ ] **9. Complete the baseline historical experiment.** Produce actions and realised outcomes for the heuristic and simple forecast using shared accounting. **Evidence:** an end-to-end development-period result from eligible history to frozen actions to actual-price scoring; see [historical scoring](#44-comparators-and-historical-scoring). Build only the eligible history needed for the simple baseline at this stage.
- [ ] **10. Construct point-in-time-safe modelling features.** Verify lookbacks, calendar features, and historical demand/price eligibility at each decision time. **Evidence:** inspected examples demonstrating cutoff-safe features and training-only fitted preprocessing; see [information eligibility](#42-simulated-decision-time-and-point-in-time-availability).
- [ ] **11. Develop one ML forecasting model.** Make limited choices using training and validation data; evaluate both prediction quality and resulting schedules. **Evidence:** recorded model/features/objective and development comparisons against the established baselines; see [development](#43-development-and-final-historical-test).
- [ ] **12. Freeze the final experiment.** Record the selected features, model, scheduler, baselines, battery settings, fitting procedure, and scoring rules. **Evidence:** a versioned configuration and the agreed final-fit procedure before examining final-test outcomes; see [evaluation boundaries](#43-development-and-final-historical-test).
- [ ] **13. Run the final historical evaluation.** Generate and freeze each decision's actions before scoring them against actual prices. **Evidence:** saved predictions, actions, realised outcomes, and coverage on the defined final-test population; see [scoring sequence](#44-comparators-and-historical-scoring).
- [ ] **14. Interpret the results.** Report incremental margin, forecast diagnostics, losses, comparison coverage, and conditions where the approach performs poorly. **Evidence:** matched comparisons and limitations without tuning the frozen experiment on the final test; see [interpretation](#45-metrics-coverage-and-limits-of-interpretation).
- [ ] **15. Prepare the reader-facing demonstration.** Complete the README, explanatory notebook/script, charts, and an annotated example day. **Evidence:** a reader can follow the question, inputs, actions, outcomes, and limitations without this planning discussion; see [finished demonstration](#2-what-the-finished-project-demonstrates).
- [ ] **16. Verify reproduction and completion.** Recreate the environment, execute the documented experiment, compare outputs, and state assumptions, limitations, and excluded costs. **Evidence:** an actual reproduction record with tested platform and completed acceptance checks; see [reproduction](#52-reproducing-an-environment-and-an-experimental-result). A negative business result is acceptable.

Some checklist entries combine completed modelling work with outstanding trading
requirements and therefore remain unchecked. The linked modelling spec and
notebooks provide the modelling evidence, not completion evidence for financial
simulation. Remaining choices include numerical battery settings, block durations,
permitted starts, trading baselines/coverage and the final frozen protocol. The
synthetic examples do not resolve those choices.

# 7. Delivery sequence and deferred extensions

## 7.1 Provisional delivery sequence

The phases below summarize the checklist rather than create a competing work
order. Actual dates and time boxes follow data feasibility and available time;
the original one-to-two-week ambition is not a guarantee.

| Phase                                    | Checklist steps | Useful outcome before proceeding                                           |
| ---------------------------------------- | --------------- | -------------------------------------------------------------------------- |
| Setup, data understanding, and contracts | 1-7             | Reproducible inputs and explicit decision, battery, and evaluation choices |
| Accounting and baseline experiment       | 8-9             | A complete historical path without depending on ML development             |
| ML development and final freeze          | 10-12           | One validated forecasting approach and a frozen experiment                 |
| Final historical evaluation              | 13-14           | Financial and predictive evidence with failure analysis                    |
| Explanation and reproduction             | 15-16           | A self-contained demonstration that has actually been rerun                |

Allow time for selective reading and worked examples within each phase. Learning
that corrects a unit, timestamp, or information assumption is useful progress.
If scope needs reducing, preserve feasible actions, information boundaries,
baselines, accounting, and reproducibility before adding interface polish or
more sophisticated modelling.

## 7.2 Deferred extensions

Deferred work includes cloud deployment, continuously scheduled jobs, live
monitoring and actuals reconciliation, real trading/bidding integrations,
external weather/supply/forecast sources, multiple regions, multiple separated
operating episodes, multi-day inventory, quantity-dependent efficiencies or
degradation, general optimization solvers, extensive model searches, required
quantile outputs, automatic retraining, and experiment-tracking infrastructure.

The same modest software boundaries can support later extensions, but they are
not permission to build them now. Multiple battery scenarios are optional later
analysis, not a completion requirement. If added, recognize that fixed linear
assumptions may change only quantities/dollars rather than chosen time pairs.

## 7.3 Selective primary sources and reading

Read the market and battery introductions first; use the remaining material to
verify the particular convention being implemented. Links were checked while
preparing this document on 7 November 2026. Historical technical publications are
used for the identified conventions, not as current schemas or market-rule
inventories.

| Source                                                        | Relevant use                                                                |
| ------------------------------------------------------------- | --------------------------------------------------------------------------- |
| [AEMO: About the NEM][nem]                                    | Market actors and five-minute dispatch                                      |
| [AEMO: Dispatch information][dispatch]                        | Central dispatch and constrained dispatch engine                            |
| [AEMO: Five-minute settlement][five-minute]                   | October 2021 settlement change                                              |
| [AEMO: Energy/FCAS data model help][data-model]               | RRP units and five-minute trading-price description                         |
| [Australian Government: Batteries][batteries]                 | Capacity, power, usable storage, and losses; no project parameters inferred |
| [AEMO: Aggregated price and demand][aggregated]               | Historical source entry point; CSV lineage still needs verification         |
| [AEMO: October 2021 EMMS technical specification][intervals]  | Interval-ending examples and price units, especially printed pp. 60-61      |
| [AEMO: 2019 South Australian Electricity Report][market-time] | Appendix A1.2, printed p. 78, for the market-time convention only           |
| [pip: pip freeze][pip-freeze]                                 | Installed-package snapshots and their limitations                           |
| [Conda: Managing environments][conda]                         | Environment recipes and Conda/pip interaction                               |

## 7.4 Provenance and maintenance

The project direction and selected simplifications were developed through
user-AI discussion. This reference was drafted with AI assistance from those
decisions and the original reference, with source checking and synthetic
arithmetic verification. That is not independent validation of model performance,
data readiness, or real-world trading feasibility.

When an open decision is resolved, update its authoritative explanation and the
relevant checklist evidence together. Keep examples explicitly synthetic unless
replaced by identified empirical results. Do not present planned work as built,
or a checked explanation as a verified application.

[nem]: https://www.aemo.com.au/energy-systems/electricity/national-electricity-market-nem/about-the-national-electricity-market-nem
[dispatch]: https://www.aemo.com.au/energy-systems/electricity/national-electricity-market-nem/market-operations/dispatch-information
[five-minute]: https://www.aemo.com.au/initiatives/major-programs/past-major-programs/five-minute-settlement
[data-model]: https://markets-portal-help.docs.public.aemo.com.au/Content/EMMSenergyFCAS/DataModel.htm
[batteries]: https://www.energy.gov.au/solar/get-know-solar-technology/batteries
[aggregated]: https://www.aemo.com.au/energy-systems/electricity/national-electricity-market-nem/data-nem/aggregated-data
[intervals]: https://aemo.com.au/-/media/files/market-it-systems/der-guides/emms/2021/emms-release-schedule-and-technical-specification-oct-21.pdf
[market-time]: https://www.aemo.com.au/-/media/files/electricity/nem/planning_and_forecasting/sa_advisory/2019/2019-south-australian-electricity-report.pdf
[pip-freeze]: https://pip.pypa.io/en/stable/cli/pip_freeze/
[conda]: https://docs.conda.io/projects/conda/en/stable/user-guide/tasks/manage-environments.html
