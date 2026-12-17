"""A guided explanation of recorded battery decisions, followed by annual evidence."""
from base64 import b64encode
from pathlib import Path

import streamlit as st

from annual_results import (
    RUN_ID,
    SCENARIOS,
    artifact_fingerprint,
    build_annual_results,
    load_saved_run,
    plot_monthly_waterfall,
    plot_scenario_contributions,
    plot_strategy_totals,
)
from walkthrough import prepare_walkthrough_day, render_walkthrough_step
from forecast_trade_comparison import (
    DIAGNOSTIC_RUN_ID, METHODS, compare_forecast_trades, diagnostic_fingerprint,
    load_diagnostic_prices, plot_forecast_trade_day, plot_hgb_comparison,
    prepare_forecast_trade_day,
)

APP_DIRECTORY = Path(__file__).resolve().parent
PROJECT_ROOT = APP_DIRECTORY.parents[1]
RUN_DIRECTORY = PROJECT_ROOT / "model_runs" / "final_2025" / RUN_ID
DIAGNOSTIC_DIRECTORY = PROJECT_ROOT / "model_runs" / "forecast_diagnostics" / DIAGNOSTIC_RUN_ID
WALKTHROUGH_VIEW = "Follow a trading decision"
ANNUAL_VIEW = "What happened across 2025?"
FORECAST_TRADE_VIEW = "What changes when HGB receives actual prices?"
WALKTHROUGH_STEPS = ("Predictions", "Expected margin", "Trade/idle", "Actual outcome", "Fixed routine", "Compare")
INPUT_COMPARISON_FLOW = """
flowchart TB
    subgraph R["Recursive HGB"]
        direction LR
        RP["Earlier PREDICTED price<br/>90"] --> RM["Same fitted HGB"] --> RN["Next prediction<br/>92"]
    end
    subgraph A["Actual-fed HGB · diagnostic"]
        direction LR
        AP["Earlier ACTUAL price<br/>110"] --> AM["Same fitted HGB"] --> AN["Next prediction<br/>98"]
    end
    R ~~~ A
    classDef recursive fill:#fff3e6,stroke:#c45e00,color:#663300;
    classDef actualfed fill:#e6f4f4,stroke:#008080,color:#004d4d;
    classDef model fill:#f5f5f5,stroke:#666666,color:#222222;
    classDef inputEmphasis font-weight:bold;
    class RP,RN recursive;
    class AP,AN actualfed;
    class RM,AM model;
    class RP,AP inputEmphasis;
"""

st.set_page_config(
    page_title="From price forecasts to battery decisions", layout="wide",
    initial_sidebar_state="auto",
)

@st.cache_data(show_spinner="Reading the saved 2025 results…")
def read_results(directory: str, fingerprint: tuple) -> dict:
    """Reuse the four saved files until their size or modification time changes."""
    return load_saved_run(Path(directory))


@st.cache_data(show_spinner="Comparing June's HGB inputs and trading margins…", max_entries=1)
def read_forecast_trade_results(
    directory: str, fingerprint: tuple, diagnostic_directory: str, diagnostic_files: tuple,
) -> dict:
    """Cache comparisons by both snapshots; no fitted model is needed."""
    parent = read_results(directory, fingerprint)
    prices = load_diagnostic_prices(Path(diagnostic_directory), parent)
    return compare_forecast_trades(parent, prices)


def reset_walkthrough() -> None:
    """Start a different example at its forecasts, before revealing actuals."""
    st.session_state["step"] = 1


def move_step(change: int) -> None:
    """Keep Previous/Next inside the six recorded stages."""
    st.session_state["step"] = max(1, min(6, st.session_state["step"] + change))


def project_guide_image() -> str:
    """Stack clipped views of the original picture, preserving its illustrations."""
    # 1. Embed the unchanged 1344-by-756 README picture once. Each viewport
    #    below shows one original panel; no pixels or embedded words are edited.
    original = PROJECT_ROOT / "docs" / "Diagrammic Project Overview.jpeg"
    encoded = b64encode(original.read_bytes()).decode("ascii")
    panels = (
        (30, 133, 414, 273),   # Three strategies, including their pictures.
        (447, 134, 251, 274),  # 1. Data collection.
        (707, 134, 275, 282),  # 2. Model development.
        (989, 134, 279, 274),  # 3. Recursive forecasting of the complete day.
        (426, 440, 277, 248),  # 4. Buying/selling or idle selection.
        (707, 440, 277, 248),  # 5. Historical simulation.
        (989, 440, 279, 248),  # 6. Daily retraining.
    )

    # 2. Give each panel the guide's full width instead of shrinking the whole
    #    landscape diagram. One embedded JPEG is shared by all seven views.
    width, top = 420, 0.0
    sections = []
    for x, y, panel_width, panel_height in panels:
        height = width * panel_height / panel_width
        sections.append(
            f'<svg x="0" y="{top:.2f}" width="{width}" height="{height:.2f}" '
            f'viewBox="{x} {y} {panel_width} {panel_height}" overflow="hidden">'
            '<use href="#project-overview" /></svg>'
        )
        top += height + 14
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" '
        f'height="{top - 14:.2f}" viewBox="0 0 {width} {top - 14:.2f}">'
        '<defs><image id="project-overview" width="1344" height="756" '
        f'href="data:image/jpeg;base64,{encoded}" /></defs>'
        + "".join(sections) + "</svg>"
    )


# 1. Read the explicit published run. Missing files or inconsistent accounting
#    stop the presentation. Idle-day trade candidates are reconstructed for
#    explanation; the app never trains a model or replaces a recorded result.
try:
    run_fingerprint = artifact_fingerprint(RUN_DIRECTORY)
    run = read_results(str(RUN_DIRECTORY), run_fingerprint)
    # Keep cheap display summaries outside the file cache so revised scenario
    # wording also updates in a session that already loaded the saved files.
    annual = build_annual_results(run)
except (OSError, ValueError, KeyError) as error:
    st.error(f"The saved trading results cannot support this demonstration: {error}")
    st.stop()

st.session_state.setdefault("scenario", next(iter(SCENARIOS)))
st.session_state.setdefault("step", 1)

# Keep the project context beside the results without making the example's
# controls appear global. Streamlit's sidebar can be collapsed for more space.
with st.sidebar:
    st.subheader("Project guide")
    st.image(
        project_guide_image(), width="stretch",
        alt="Original project diagram, rearranged vertically: three strategies, data collection, HGB development, 288 recursive predictions at midnight, schedule selection, 2025 simulation and daily retraining.",
    )
    st.caption(
        "Goal: Evaluate whether adaptive machine-learning forecasts produce higher simulated trading "
        "margin than a simple fixed routine or yesterday's prices."
    )

st.title("Can electricity-price forecasts help a battery earn more?")
st.info(
    "Follow how HGB, the machine-learning price model used, chooses when to buy, sell or remain idle. "
    "Then compare its trading margin with a fixed daily routine."
)
view = st.segmented_control(
    "Explore the experiment",
    [WALKTHROUGH_VIEW, ANNUAL_VIEW, FORECAST_TRADE_VIEW],
    default=WALKTHROUGH_VIEW,
    required=True,
    key="view",
    label_visibility="collapsed",
    wrap=True,
)

if view == WALKTHROUGH_VIEW:
    # 2. A short step strip remains above the dropdown, so the six outcome
    #    options do not push navigation below the figure at normal browser zoom.
    step = st.session_state["step"]
    with st.container(border=True, key="walkthrough_controls"):
        st.markdown(" → ".join(
            f":blue[**{number}. {label}**]" if number == step else f":gray[{number}. {label}]"
            for number, label in enumerate(WALKTHROUGH_STEPS, start=1)
        ))
        outcome, previous, following = st.columns([6, 1, 1], vertical_alignment="bottom")
        scenario_key = outcome.selectbox(
            "Choose an example by HGB's trading margin versus the fixed routine",
            list(SCENARIOS),
            format_func=lambda key: SCENARIOS[key]["label"],
            key="scenario",
            on_change=reset_walkthrough,
            persist_state="session",
        )
        previous.button("Previous", key="previous_step", disabled=step == 1, on_click=move_step, args=(-1,), width="stretch")
        following.button("Next", key="next_step", disabled=step == 6, on_click=move_step, args=(1,), width="stretch")
        scenario = SCENARIOS[scenario_key]
        group = annual["scenario_summary"].set_index("scenario").loc[scenario_key]
        st.caption(
            f"{scenario['description']} Example: {scenario['example']} · "
            f"{int(group['n_days'])}/{len(run['comparison'])} days. Selected illustration."
        )

    with st.container(key="walkthrough_result"):
        try:
            day = prepare_walkthrough_day(
                run["predictions"], run["daily_trades"],
                scenario["example"] + " 00:00+10:00", battery=run["settings"]["battery"],
                policy=run["settings"]["policy"],
            )
            chart, content = render_walkthrough_step(day, step)
        except (ValueError, KeyError) as error:
            st.error(f"This example cannot be shown: {error}")
            st.stop()

        # 3. Reveal only this step's chart and text. The brief explanation precedes
        #    the arithmetic, so readers know what the calculation is demonstrating.
        st.markdown(content["heading"])
        if content["caption"]:
            st.write(content["caption"])
        if content["battery_caption"]:
            st.caption(content["battery_caption"])
        st.altair_chart(
            chart, width="stretch", key=f"walkthrough_chart_{step}",
            alt=f"Step {step} for {scenario['example']}: forecast prices, with windows and actual prices revealed in sequence.",
        )
        if content["explanation"]:
            st.markdown(content["explanation"])
        if content["calculation_html"]:
            st.html(content["calculation_html"])
        if content["comparison"]:
            st.markdown(content["comparison"])
        if content["efficiency_html"]:
            with st.expander("ℹ️ Why is less electricity sold than bought?", key="battery_details"):
                st.html(content["efficiency_html"])
        if content["accounting"]:
            with st.expander("Show the accounting details", key="accounting_details"):
                st.markdown(content["accounting"])

elif view == ANNUAL_VIEW:
    # 4. The annual evidence uses every common eligible day, independently of
    #    the example selected in the walkthrough. No date filter hides losses.
    st.header("Did better forecasts earn more?")
    st.caption("All 365 operating days have known outcomes for all three strategies.")
    st.write(
        "HGB forecasts prices at midnight. Yesterday's-price strategy uses the previous day's actual "
        "prices with the same scheduler. The fixed routine buys at 02:00–04:00 and sells at 18:00–20:00."
    )
    st.altair_chart(
        plot_strategy_totals(annual["totals"]), width="stretch", key="annual_totals",
        alt="Total 2025 realised trading margins for HGB, yesterday's prices and the fixed routine on common days.",
    )
    st.table(
        annual["forecast_metrics"].style.format({"MAE (AUD/MWh)": "{:.2f}", "Scored intervals": "{:,}"}),
        hide_index=True, alt="Mean absolute price errors pooled over identical available five-minute targets.",
    )
    gap = run["comparison"]["gap"].sum()
    baseline_gap = (run["comparison"]["hgb"] - run["comparison"]["baseline"]).sum()
    st.success(
        f"HGB had lower average price error, but earned AUD {abs(gap):,.0f} less than the fixed routine "
        f"and AUD {abs(baseline_gap):,.0f} less than yesterday's-price strategy."
    )
    st.caption("Trading margin = sales revenue − electricity purchase cost − assumed battery wear cost; this is not net business profit.")

    st.divider()
    st.header("How did trading and idling contribute to HGB's lower annual trading margin?")
    st.markdown(
        f"HGB earned AUD {abs(gap):,.0f} less trading margin than the fixed routine across 2025. "
        "Which groups of days contributed to that shortfall? Each bar totals "
        "**HGB's trading margin minus the fixed routine's trading margin** for one group. "
        "Positive bars show where HGB earned more or lost less; negative bars show where "
        "it earned less or lost more."
    )
    st.altair_chart(
        plot_scenario_contributions(annual["scenario_summary"]), width="stretch", key="scenario_contributions",
        alt="Six mutually exclusive trading or idle outcome groups, showing their day counts and contribution to HGB minus fixed margin.",
    )

    st.divider()
    st.header("When did that difference accumulate?")
    st.write(
        "Each monthly step adds that month's HGB-minus-fixed margin. A downward step means HGB "
        "earned less or lost more during that month. The final bar is the full-year difference."
    )
    st.altair_chart(
        plot_monthly_waterfall(annual["monthly"]), width="stretch", key="monthly_waterfall",
        alt="Monthly contributions accumulated from January to December, ending with the full-year HGB minus fixed-routine margin.",
    )
    st.caption("Use the walkthrough's examples to inspect how forecasts, chosen windows and actual prices produce individual outcomes.")

else:
    # 5. Diagnostic results are calculated only in this view. Missing companion
    #    files must not block the walkthrough or the recorded annual results.
    st.header(FORECAST_TRADE_VIEW)
    st.markdown(
        "We investigate a possible weakness of recursive forecasting: feeding earlier predictions "
        "into later predictions may contribute to forecasts that change too little. Does supplying "
        "actual prices instead change the predictions, buying/selling times and trading margin?"
    )
    st.markdown(
        "**For example**, suppose HGB predicts **90** for a five-minute interval, but the actual price "
        "turns out to be **110** when that interval ends."
    )
    st.markdown("**What does it use to predict the next interval?**")
    st.caption("Illustrative prices in AUD/MWh.")
    st.mermaid_chart(
        INPUT_COMPARISON_FLOW, width="stretch",
        alt="Illustrative inputs to the same fitted HGB: reusing prediction 90 gives next prediction 92; supplying later actual price 110 gives 98. No retraining within the day.",
    )
    st.markdown(
        "We keep the fitted model unchanged, apply the same buying/selling rules to both sets "
        "of predictions, and compare their trading margins using actual prices."
    )
    st.caption(
        "Diagnostic only: actual-fed predictions use prices observed after midnight, which were "
        "unavailable when the original trading decision was made."
    )
    try:
        forecast_trades = read_forecast_trade_results(
            str(RUN_DIRECTORY), run_fingerprint, str(DIAGNOSTIC_DIRECTORY),
            diagnostic_fingerprint(DIAGNOSTIC_DIRECTORY),
        )
    except (OSError, ValueError, KeyError) as error:
        st.error(f"The forecast-to-trading comparison is unavailable: {error}")
    else:
        monthly = forecast_trades["summary"].set_index("Forecast / routine")
        june_gap = float(annual["monthly"].set_index("month").loc[6, "gap"])
        st.markdown(
            f"We examine **June 2025** because HGB's trading margin fell furthest below the fixed routine "
            f"that month: **AUD {abs(june_gap):,.2f}**."
        )
        june_change = float(monthly.loc["Actual-fed HGB", "June margin (AUD)"] - monthly.loc["Recursive HGB", "June margin (AUD)"])
        fixed_total = float(monthly.loc["Fixed routine", "June margin (AUD)"])
        st.subheader(f"Actual-fed inputs produced AUD {june_change:,.2f} more trading margin across June")
        margin_column, error_column = st.columns(2, gap="large")
        with margin_column:
            st.markdown("**Trading margin — higher is better**")
            st.altair_chart(
                plot_hgb_comparison(
                    forecast_trades["summary"], "June margin (AUD)", "June trading margin (AUD)",
                    label_column="Forecast / routine", fixed_margin=fixed_total,
                ), width="stretch", key="forecast_trade_june_margins",
                alt="June trading margins: recursive HGB 36,273 AUD; actual-fed HGB 53,941 AUD, with the fixed routine as a reference.",
            )
            st.caption("All totals cover the same 30 operating days.")
        with error_column:
            st.markdown("**Average price error — lower is better**")
            st.altair_chart(
                plot_hgb_comparison(
                    forecast_trades["summary"], "MAE (AUD/MWh)", "Average absolute price error (AUD/MWh)",
                    label_column="Forecast / routine",
                ), width="stretch", key="forecast_trade_june_errors",
                alt="Average absolute price error: recursive HGB 183.05 and actual-fed HGB 133.83 AUD/MWh.",
            )
            st.caption("MAE uses the same 8,640 five-minute observations.")
        margins_by_day = forecast_trades["daily"].pivot(index="origin", columns="method", values="realised_margin_aud")
        margin_changes = margins_by_day["actual_fed"] - margins_by_day["recursive"]
        st.caption(
            f"Actual-fed HGB earned more than recursive HGB on {int(margin_changes.gt(0).sum())} days, "
            f"less on {int(margin_changes.lt(0).sum())}, and the same on {int(margin_changes.eq(0).sum())}."
        )
        with st.expander("Detailed June results", key="forecast_june_details"):
            st.table(
                forecast_trades["summary"].style.format({
                    "MAE (AUD/MWh)": "{:,.2f}", "Trade days": "{:.0f}", "Idle days": "{:.0f}",
                    "June margin (AUD)": "{:,.2f}", "Margin minus fixed (AUD)": "{:+,.2f}",
                }, na_rep="—"), hide_index=True,
                alt="Exact June errors, trade and idle counts, and margins for the two HGB variants and fixed routine.",
            )
        st.divider()
        selected_day = "2025-06-12"
        day = prepare_forecast_trade_day(forecast_trades, selected_day)
        change = day["margin_change_aud"]
        st.header("12 June: how actual prices changed the chosen trade")
        st.caption("One selected example of improvement, using actual-fed predictions in hindsight.")
        outcomes = day["decisions"].set_index("method")
        recursive, actual_fed = outcomes.loc["recursive"], outcomes.loc["actual_fed"]
        highlight = st.segmented_control(
            "Highlight a buying/selling pair", list(METHODS), format_func=METHODS.__getitem__,
            default="recursive", required=True, key="forecast_highlight_pair", persist_state="session",
        )
        buying_chart, selling_chart = plot_forecast_trade_day(day, highlight)
        buying_column, selling_column = st.columns(2, gap="large")
        with buying_column:
            st.markdown("**Buying, 00:00–05:00**")
            st.altair_chart(
                buying_chart, width="stretch", key="forecast_buying_chart",
                alt=f"12 June buying prices and predictions, highlighting the {METHODS[highlight]} buying window.",
            )
        with selling_column:
            st.markdown("**Selling, 15:00–20:00**")
            st.altair_chart(
                selling_chart, width="stretch", key="forecast_selling_chart",
                alt=f"12 June selling prices and predictions on a symmetric-log price axis, highlighting the {METHODS[highlight]} selling window.",
            )
        st.success(
            "Actual-fed HGB reacts to the rise, albeit still underpredicting the spike. "
            f"Its changed buying/selling times increased trading margin by AUD {change:,.2f} in hindsight.",
            title="12 June — hindsight takeaway",
        )

        st.subheader(f"The changed trading times produced AUD {change:,.2f} more margin")
        st.altair_chart(
            plot_hgb_comparison(day["decisions"], "realised_margin_aud", "12 June trading margin (AUD)"),
            width="stretch", key="forecast_trade_day_margins",
            alt=f"12 June trading margins: recursive HGB {recursive['realised_margin_aud']:,.2f} AUD; actual-fed HGB {actual_fed['realised_margin_aud']:,.2f} AUD.",
        )
        revenue_gain = actual_fed["actual_sales_revenue_aud"] - recursive["actual_sales_revenue_aud"]
        purchase_saving = recursive["actual_purchase_cost_aud"] - actual_fed["actual_purchase_cost_aud"]
        st.markdown(
            f"**AUD {revenue_gain:,.2f} more received from selling**  \n"
            f"**+ AUD {purchase_saving:,.2f} less spent buying**  \n"
            f"**= AUD {change:,.2f} more trading margin.**"
        )
        st.caption(
            f"Both HGB trades sold {actual_fed['grid_output_mwh']:.3f} MWh. "
            f"Battery wear cost stayed at AUD {actual_fed['wear_cost_aud']:,.2f}."
        )
        with st.expander("Selected-day accounting", key="forecast_day_details"):
            details = day["decisions"].rename(columns={
                "label": "HGB inputs / routine", "actual_sales_revenue_aud": "Sales revenue (AUD)",
                "actual_purchase_cost_aud": "Buying cost (AUD)", "wear_cost_aud": "Wear (AUD)",
                "realised_margin_aud": "Actual margin (AUD)",
            })[["HGB inputs / routine", "Sales revenue (AUD)", "Buying cost (AUD)", "Wear (AUD)", "Actual margin (AUD)"]]
            st.table(
                details.style.format({column: "{:,.2f}" for column in details.columns[1:]}),
                hide_index=True, alt="Actual sales revenue minus buying cost and wear equals each method's selected-day trading margin.",
            )
            st.caption("Trading margin = sales revenue − electricity purchase cost − battery wear cost.")

        st.divider()
        st.subheader("What would we test next?")
        st.markdown(
            "Actual-fed inputs changed buying/selling times and increased June's total margin, "
            "although they reduced margin on some days. **Could a model predict the complete day "
            "from midnight information, without feeding its own predictions back into later predictions, "
            "and choose better trading times?**"
        )
        st.caption(
            "A direct or multi-output forecasting approach could be tested against recursion under the same "
            "midnight information and battery rules, checking both price errors and development-period trading "
            "margins. Actual-fed HGB also receives later observations, so this comparison does not establish "
            "recursion as the cause or guarantee that another approach will improve results."
        )

st.divider()
with st.expander("About these recorded results", key="recorded_results"):
    st.write(
        "Historical simulation for Victoria (VIC1), 2025. In the original backtest, decisions were fixed at midnight before that "
        "day's prices were known. The same battery rules apply to every strategy; electricity losses "
        "and wear costs are included. Simulated trades do not change market prices."
    )
    st.caption(f"Saved trading run: {RUN_ID}. Rejected candidates are reconstructed from saved forecasts for explanation; recorded decisions and outcomes are unchanged.")
    st.markdown("Observed prices originate from [AEMO aggregated data](https://www.aemo.com.au/energy-systems/electricity/national-electricity-market-nem/data-nem/aggregated-data); forecasts and trading results were generated by this project.")
