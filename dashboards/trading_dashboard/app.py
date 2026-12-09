"""Local, read-only Streamlit explorer for a saved final trading backtest."""
from __future__ import annotations

from datetime import date
from pathlib import Path
import os

APP_DIRECTORY = Path(__file__).resolve().parent
PROJECT_ROOT = APP_DIRECTORY.parents[1]
RUN_ID = "b20f65587d4546d7b951fd7f8a7cd931"
DEFAULT_RUN_DIRECTORY = PROJECT_ROOT / "model_runs" / "final_2025" / RUN_ID
DIAGNOSTIC_RUN_ID = "9f49f330db75492fbd9b7e72ec7d3f56"
DEFAULT_DIAGNOSTIC_DIRECTORY = PROJECT_ROOT / "model_runs" / "forecast_diagnostics" / DIAGNOSTIC_RUN_ID

# Use a private font cache for the dashboard, unless the caller has
# explicitly selected a cache (including isolated synthetic verification).
os.environ.setdefault("MPLCONFIGDIR", str(APP_DIRECTORY / ".mpl-cache"))
os.environ.setdefault("MPLBACKEND", "Agg")

import matplotlib.pyplot as plt
from matplotlib.figure import Figure
import pandas as pd
import streamlit as st

from helpers import (
    NAMES, NEM_TIME, artifact_fingerprint, contribution_summary, forecast_metrics,
    load_trading_run, margin_difference_days, monthly_contributions, plot_contribution,
    plot_daily_margins, plot_difference_lines, plot_forecast_accuracy, plot_trading_day, plot_waterfall,
    prepare_daily_margin_table, select_period,
)
from diagnostic_helpers import (
    accuracy_interpretation, diagnostic_accuracy, diagnostic_fingerprint, importance_interpretation,
    load_diagnostic_run, plot_diagnostic_accuracy, plot_feedback_importance, plot_feedback_prices,
)


@st.cache_data(show_spinner=False)
def cached_run(directory: str, fingerprint: tuple[tuple[str, int, int], ...]) -> dict[str, object]:
    """Cache one explicit saved run, invalidating when any input file changes."""
    return load_trading_run(Path(directory))


@st.cache_data(show_spinner=False, max_entries=2)
def cached_diagnostics(
    directory: str, fingerprint: tuple[tuple[str, int, int], ...],
    parent_directory: str, parent_fingerprint: tuple[tuple[str, int, int], ...],
) -> dict[str, object]:
    """Invalidate companion data when either its files or displayed parent changes."""
    return load_diagnostic_run(Path(directory), cached_run(parent_directory, parent_fingerprint))


def show_backtest_explanation(battery: dict[str, float]) -> None:
    """Introduce the trading rules and margin using the saved run's battery values."""
    with st.expander("How this backtest works", expanded=False, key="backtest_explanation"):
        st.subheader("Trading strategy")
        st.markdown("""
This backtest compares three strategies for operating the same battery during 2025:

- **Machine-learning model (HGB):** Forecasts electricity prices using historical observations.
- **Yesterday's-price strategy:** Uses the previous day's prices as forecasts.
- **Fixed-schedule strategy:** Charges from 02:00–04:00 and discharges from 18:00–20:00 every day.

At midnight, the two forecast-based strategies predict all 288 five-minute prices
for the coming day. Each selects one continuous charging block of **1, 2 or 3 hours**,
followed by a **two-hour discharging block**. Blocks start on whole hours and stay
within the day.

The scheduler chooses the pair with the highest positive predicted margin, or
**idles** if assessable pairs exist but none has a positive margin. If missing
forecasts prevent assessment of every pair, the decision is unavailable rather
than idle. The fixed-schedule strategy follows its schedule regardless of anticipated
profitability.
""")
        st.subheader("What is margin?")
        st.markdown("Margin is electricity-sale revenue minus electricity-purchase cost "
                    "and the assumed battery wear cost:")
        st.latex(r"M=\underbrace{Q\bar p_d}_{\text{sale revenue}}"
                 r"-\underbrace{E\bar p_c}_{\text{purchase cost}}"
                 r"-\underbrace{cQ}_{\text{wear cost}}")
        st.markdown(r"""
Here, $E$ is energy bought from the grid, $Q$ is energy delivered back after
conversion losses, and $\bar p_c,\bar p_d$ are average prices within the selected
blocks. Energy is measured in MWh, prices in AUD/MWh, and margin in AUD.
The wear-cost rate $c$ is measured in AUD per MWh delivered.

**Predicted margin** guides schedule selection. **Realised margin** substitutes
actual prices into the frozen schedule; a selected trade can therefore lose money.
Margin describes the simulated trading outcome, rather than full battery
investment profitability.
""")
        st.subheader("Simulation assumptions")
        # Read the numerical battery assumptions from execution metadata rather
        # than repeating defaults that could disagree with the saved results.
        st.markdown(f"""
- **Battery:** {battery['capacity_mwh']:g} MWh usable capacity;
  {battery['max_charge_power_mw']:g} MW maximum grid-side charging power and
  {battery['max_discharge_power_mw']:g} MW maximum grid-side discharging power;
  {battery['charge_efficiency']:.0%} charging efficiency and
  {battery['discharge_efficiency']:.0%} discharging efficiency;
  AUD {battery['wear_cost_per_mwh']:g} wear cost per MWh delivered.
- **Operation:** Starts and finishes each day empty, uses constant power within
  each block, and loses no energy while waiting. Energy quantities respect
  capacity, power and efficiency limits.
- **Timing:** Fixed NEM time, UTC+10. Observations through midnight are immediately
  available; fitting, forecasting and scheduling are instantaneous.
- **Information:** The HGB model is refitted daily using available actual history.
  Target-day actual prices are used only after decisions are frozen.
- **Comparison:** Idle has zero margin; unknown outcomes remain missing.
  Financial totals and differences use identical days with known outcomes for
  all three strategies.
""")


def show_figure(figure: Figure, *, alt: str | None = None) -> None:
    """Display a prepared Matplotlib figure and release its pyplot resources."""
    try:
        st.pyplot(figure, width="stretch", alt=alt)
    finally:
        plt.close(figure)


def show_margin_card(label: str, amount: str) -> None:
    """Keep complete margin labels and amounts visible inside a growing card."""
    # Metric widgets ellipsize both labels and values when space is tight.
    # Ordinary text and a heading can wrap instead, without shortening the
    # financial amount or requiring the viewer to change browser zoom.
    with st.container(border=True):
        st.markdown(label)
        st.subheader(amount, anchor=False)


def show_metrics(rows: pd.DataFrame, title: str, *, key: str) -> None:
    """Show ranked accuracy for one scope without changing its scoring population."""
    st.markdown(f"**{title}**")
    table = forecast_metrics(rows)
    metric = st.selectbox("Rank forecast accuracy by", ("MAE", "RMSE"), key=key, persist_state="session",
                          format_func=lambda value: "Average absolute price error (MAE)" if value == "MAE" else
                          "Error emphasising large misses (RMSE)")
    st.caption("MAE is the average size of price errors, ignoring their direction. RMSE gives more weight to large errors. Lower is better for both.")
    count = int(table["Scored intervals"].iloc[0])
    if count:
        st.altair_chart(
            plot_forecast_accuracy(table, metric), width="stretch",
            alt=f"HGB and yesterday's-price strategy ranked by {metric}, lowest first, with the other error metric annotated.",
        )
    else:
        st.info("Forecast accuracy is unavailable: no intervals have an actual price and both forecasts.")
    st.caption(f"Scored intervals: {count:,} / {len(rows):,}. "
               f"Bars and ranking use {metric}; labels also show the other metric. "
               "Both forecasters are scored on the same intervals with actual prices and both forecasts available. "
               "RMSE is pooled across those intervals, not averaged from daily scores.")
    with st.expander("Forecast accuracy values"):
        st.dataframe(
            table.style.format({"MAE (AUD/MWh)": "{:,.2f}", "RMSE (AUD/MWh)": "{:,.2f}"},
                               na_rep="Unavailable"), hide_index=True, width="stretch",
            alt="Matched MAE, RMSE and scored interval counts for HGB and the yesterday's-price strategy.",
        )


def move_day(offset: int, choices: list[date]) -> None:
    """Move to the previous/next saved day, including from an unsaved date."""
    current = st.session_state["selected_day"]
    if current is None:
        return
    candidates = [day for day in choices if day < current] if offset < 0 else [
        day for day in choices if day > current
    ]
    if candidates:
        st.session_state["selected_day"] = candidates[-1] if offset < 0 else candidates[0]


def inspect_suggested_day() -> None:
    """Open a suggested date while keeping its dropdown option selected."""
    suggested = st.session_state["suggested_day"]
    if suggested is not None:
        st.session_state["selected_day"] = suggested.date()


def show_trading_results(run: dict[str, object]) -> None:
    """Render the existing coordinated trading overview and within-day inspection."""
    settings = run["settings"]
    origins = run["origins"]
    st.subheader("Can better electricity-price forecasts improve battery trading returns?")
    st.markdown(
        "A battery can buy electricity to charge, then sell it later. This simulation asks whether "
        "machine-learning price forecasts help it choose better trading times. **Trading margin** means "
        "sales revenue minus electricity purchases and assumed battery wear costs.\n\n"
        "We compare a **machine-learning model (HGB)** with **yesterday's prices** and a **fixed daily schedule** "
        "for the same battery. Each midnight, HGB forecasts the coming day's 288 five-minute prices recursively: "
        "each predicted price becomes an input to later predictions. Trading decisions are fixed before "
        "those prices become known, and the model is retrained daily as actual observations become available."
    )
    show_backtest_explanation(settings["battery"])

    # 1. Summarise the complete saved run before applying the interactive date
    # filters. Pooled accuracy uses matched intervals; margins use common days.
    annual_accuracy = forecast_metrics(run["predictions"]).set_index("Strategy")
    annual_comparison = run["comparison"]
    if annual_accuracy["Scored intervals"].min() and not annual_comparison.empty:
        hgb_mae = annual_accuracy.loc[NAMES["hgb"], "MAE (AUD/MWh)"]
        baseline_mae = annual_accuracy.loc[NAMES["baseline"], "MAE (AUD/MWh)"]
        hgb_margin = annual_comparison["hgb_margin_aud"].sum()
        baseline_margin = annual_comparison["baseline_margin_aud"].sum()
        heuristic_margin = annual_comparison["heuristic_margin_aud"].sum()
        lower_mae = hgb_mae < baseline_mae
        lower_margin = hgb_margin < baseline_margin
        # Do not turn an unknown or different run into a hardcoded success claim.
        headline = ("Lower forecast error did not produce a higher total trading margin"
                    if lower_mae and lower_margin else "Forecast accuracy and trading margin")
        differences = annual_comparison["hgb_minus_baseline_aud"]
        # Calculate signed comparisons from the same common days as the totals;
        # display wording must still be correct if a different saved run wins.
        financial_comparisons = []
        for comparator_margin, label in ((baseline_margin, "yesterday's-price strategy"),
                                         (heuristic_margin, "fixed-schedule strategy")):
            difference = hgb_margin - comparator_margin
            financial_comparisons.append(
                f"**AUD {abs(difference):,.0f} {'less' if difference < 0 else 'more'}** than the {label}"
                if difference else f"**the same margin as the {label}**"
            )
        st.success(
            f"Over {origins[0].year}, HGB earned {financial_comparisons[0]} and {financial_comparisons[1]} "
            "in simulated trading margin.\n\n"
            f"Its average absolute price error (MAE) was **{hgb_mae:,.2f}** versus "
            f"**{baseline_mae:,.2f} AUD/MWh** for the yesterday's-price strategy. "
            f"Total margins: **AUD {hgb_margin:,.0f}** for HGB, **AUD {baseline_margin:,.0f}** for yesterday's prices, "
            f"and **AUD {heuristic_margin:,.0f}** for the fixed schedule. "
            f"HGB earned more on **{int(differences.gt(0).sum())}** comparable days and less on "
            f"**{int(differences.lt(0).sum())}**; ties: **{int(differences.eq(0).sum())}**.\n\n"
            "MAE measures errors across all scored intervals. Trading margin depends on the charging and "
            "discharging windows selected, their prices and energy quantities, and whether the strategy trades at all.\n\n"
            "**Start with the overview** to find periods contributing to HGB's advantage or shortfall. "
            "Then select a day to examine its forecasts, trading windows and realised margins.",
            title=f"Full-year {origins[0].year} finding: {headline}",
        )
        st.caption(f"Full saved run: {origins[0]:%Y-%m-%d} to {origins[-1]:%Y-%m-%d}; "
                   f"{len(annual_comparison)} comparable operating days. This summary stays fixed when you change "
                   "the overview dates. MAE is pooled over matching available intervals, not averaged daily scores.")

    # 2. A single date selection drives the overview, accuracy population and
    #    available days. Excluded comparison days remain inspectable.
    with st.sidebar:
        st.header("Choose a period to examine trading outcomes (left panel)")
        earliest, latest = origins[0].date(), origins[-1].date()
        first = st.date_input("Overview start", value=earliest, min_value=earliest,
                              max_value=latest, key="period_start", persist_state="session")
        last = st.date_input("Overview end", value=latest, min_value=earliest,
                             max_value=latest, key="period_end", persist_state="session")
        if first > last:
            st.warning("Choose a start date on or before the end date.")
            st.stop()
        choices = [origin for origin in origins if first <= origin.date() <= last]
        if not choices:
            st.info("No recorded operating days fall within this range.")
            st.stop()
        daily = select_period(run["daily_trades"], first, last)
        comparison = select_period(run["comparison"], first, last)
        predictions = select_period(run["predictions"], first, last, "forecast_origin")
        date_choices = [origin.date() for origin in choices]
        previous = st.session_state.get("selected_day")
        # The calendar's state is a date, not a timezone-aware timestamp. Migrate
        # an older dropdown selection without changing its operating day.
        if isinstance(previous, pd.Timestamp):
            previous = previous.date()
            st.session_state["selected_day"] = previous
        if "selected_day" not in st.session_state:
            st.session_state["selected_day"] = date_choices[0]
        elif previous is not None and not first <= previous <= last:
            st.session_state["selected_day"] = date_choices[0]
            st.info(f"Day selection moved to {date_choices[0]:%Y-%m-%d} to stay inside the overview range.")
        # An unsaved date inside the range remains selected. Do not silently
        # replace it with a nearby date just because it has no recorded origin.

        # Suggestions use only the selected period's common comparison days.
        # The callback opens a day directly; it does not filter the overview or
        # restrict the calendar to these examples.
        st.subheader("Choose an operating day to examine trading outcomes (right panel)")
        st.caption("💡 Explore days with the highest and lowest HGB margin differences.")
        comparator = st.selectbox("Compare HGB with", ["baseline", "heuristic"],
                                  format_func=lambda value: NAMES[value], key="shortfall_comparator", persist_state="session")
        suggestions = margin_difference_days(comparison, comparator)
        if suggestions.empty:
            st.info("No comparable days are available in this period.")
        else:
            # Direction comes from the signed difference, not the ranking group:
            # even a Top 5 date may have earned less than the comparator.
            labels = {}
            for _, row in suggestions.iterrows():
                difference = row[f"hgb_minus_{comparator}_aud"]
                relative_margin = (f"AUD {abs(difference):,.2f} {'more' if difference > 0 else 'less'}"
                                   if difference != 0 else "Same margin (AUD 0.00 difference)")
                labels[row["origin"]] = f"{row['rank_group']} — {row['origin']:%Y-%m-%d} · {relative_margin}"
            # Keep the chosen option visible after its callback opens the day.
            # Clear it only if manual navigation/range changes show another day,
            # or the selected comparator no longer offers that suggested date.
            suggested = st.session_state.get("suggested_day")
            if suggested is not None and (
                suggested not in labels or suggested.date() != st.session_state["selected_day"]
            ):
                st.session_state["suggested_day"] = None
            st.selectbox(
                "Open a day to investigate",
                options=[None, *suggestions["origin"].tolist()],
                format_func=lambda value: "Choose a day to inspect" if value is None else
                    labels[value],
                key="suggested_day", on_change=inspect_suggested_day, persist_state="session",
            )
            st.caption(f"Up to five highest and five lowest HGB margin differences against {NAMES[comparator]}, "
                       "using comparable days in the selected period. Overlapping dates appear once. "
                       "More/less refers to realised margin; earned less also includes losing more money.")

        st.markdown("**Choose an operating day, but manually (right panel)**")
        current = st.session_state["selected_day"]
        backward, forward = st.columns(2)
        backward.button("Previous day", disabled=current is None or not any(day < current for day in date_choices),
                        on_click=move_day, args=(-1, date_choices), key="previous_day")
        forward.button("Next day", disabled=current is None or not any(day > current for day in date_choices),
                       on_click=move_day, args=(1, date_choices), key="next_day")
        selected_date = st.date_input(
            "Operating day", value=None, min_value=first, max_value=last,
            format="YYYY-MM-DD", key="selected_day",
            persist_state="session",
        )
        st.caption("Choose any date within the overview range. Previous/next moves between saved days; "
                   "dates without saved results are shown clearly in the right panel.")

    # Interpret the calendar date as NEM midnight explicitly; never use the
    # machine's local timezone or shift an operating day through UTC conversion.
    selected_day = pd.Timestamp(selected_date, tz=NEM_TIME) if selected_date is not None else None

    day_predictions = predictions.loc[predictions["forecast_origin"].eq(selected_day)]
    day_trades = daily.loc[daily["origin"].eq(selected_day)]
    overview_column, inspection_column = st.columns([1, 1.1], gap="large")
    overview = overview_column.container(key="period_overview", height="stretch")
    inspection = inspection_column.container(key="day_inspection", height="stretch")
    # The requested vertical boundary uses only this named container's public
    # CSS class. Keep horizontal boundaries native, and remove the vertical line
    # when Streamlit stacks the columns on a narrow screen.
    st.html("""
        <style>
        .st-key-day_inspection {
            border-inline-start: 1px solid #c9cdd3;
            padding-inline-start: 2rem;
        }
        @media (max-width: 640px) {
            .st-key-day_inspection {
                border-inline-start: none;
                padding-inline-start: 0;
            }
        }
        </style>
    """)

    # 3. Keep all overview plots visible on this page. Stack them at readable
    #    widths rather than shrinking twelve-month charts into tiny thumbnails.
    with overview:
        st.header("Trading outcomes across the selected period")
        st.subheader(f"Selected periods: {first:%Y-%m-%d} to {last:%Y-%m-%d}, inclusive")
        # Reflow totals according to this panel's width, including when the
        # sidebar is open at normal browser zoom. Each card retains its full text.
        with st.grid(3, min_column_width=240):
            for strategy in ("hgb", "baseline", "heuristic"):
                total = (f"{comparison[f'{strategy}_margin_aud'].sum():,.2f}"
                         if len(comparison) else "Unavailable")
                show_margin_card(f"{NAMES[strategy]} margin (AUD)", total)
        requested = len(choices)
        st.caption(f"Requested days: {requested} · Comparable days: {len(comparison)} · "
                   f"Excluded days: {requested - len(comparison)}. "
                   "Margins use identical days with known outcomes for all three strategies. "
                   "Positive differences mean HGB earned more or lost less.")
        st.markdown(
    "<hr style='border: 3px solid #555;'>",
    unsafe_allow_html=True
)
        # Period-wide accuracy belongs beside period-wide financial outcomes.
        # Its matched-interval scoring population remains unchanged.
        show_metrics(predictions, f"Selected-period forecast accuracy: {first:%Y-%m-%d} to {last:%Y-%m-%d}",
                     key="period_accuracy_metric")
        st.markdown(
    "<hr style='border: 3px solid #555;'>",
    unsafe_allow_html=True
)
        summary = contribution_summary(daily)
        values = summary["difference_aud"].to_numpy(dtype=float)
        low, high = (min(0., values.min()), max(0., values.max())) if len(values) else (0., 0.)
        padding = 0.3 * max(high - low, 1.)
        st.subheader("Which HGB decisions contributed to the difference?")
        st.markdown("Each bar adds the HGB-minus-comparator margin differences across days when HGB traded "
                    "or stayed idle (made no trade). It is a group total, not an average daily result.")
        for comparator in ("baseline", "heuristic"):
            show_figure(plot_contribution(summary, comparator, (low-padding, high+padding)))
        with st.expander("Contribution counts and mean daily differences"):
            st.dataframe(summary, hide_index=True, width="stretch")

        st.markdown(
    "<hr style='border: 3px solid #555;'>",
    unsafe_allow_html=True
)
        st.subheader("Which months contributed to HGB's margin advantage or shortfall?")
        st.markdown("Each step shows that month's total HGB margin minus the other strategy's margin. "
                    "Upward steps mean HGB earned more; downward steps mean it earned less. "
                    "Use this chart to identify months worth investigating in the daily view.")
        monthly = monthly_contributions(comparison, first, last)
        levels = [0.] + monthly["before_aud"].dropna().tolist() + monthly["after_aud"].dropna().tolist()
        low, high = min(levels), max(levels)
        padding = 0.25 * max(high-low, 1.)
        for comparator in ("baseline", "heuristic"):
            show_figure(plot_waterfall(monthly, comparator, (low-padding, high+padding)))
        st.caption("Each step's height is the monthly difference; its position shows the accumulated difference. "
                   "n counts comparable operating days. The final blue bar is the common-day total. "
                   "Partial months respect your date bounds. N/A means no comparable observations, not zero profit.")
        st.subheader("Was the margin difference spread across many days or concentrated in a few?")
        st.markdown("The upper panel shows how much more or less HGB earned on each operating day. "
                    "The lower panel adds those differences over time. Large daily drops identify individual "
                    "setbacks; a steadily declining accumulated line shows a shortfall building across multiple days.")
        show_figure(plot_difference_lines(comparison),
                    alt="Daily and accumulated HGB-minus-comparator margins across the selected common operating days.")

    # 4. Pair price accuracy with the frozen actions and financial outcomes.
    #    Forecast scoring uses matched intervals, independently of trading eligibility.
    with inspection:
        st.header("Trading outcomes within the chosen operating day")
        if selected_day is None:
            st.info("Choose an operating day using the calendar or suggested dates.")
        elif selected_day not in choices:
            st.subheader(f"Selected operating day: {selected_day:%Y-%m-%d}")
            st.info("No saved results exist for this operating day. Choose another date or use previous/next to open a saved day.")
        else:
            st.subheader(f"Selected operating day: {selected_day:%Y-%m-%d}")
            financial = prepare_daily_margin_table(day_trades)
            known = financial["Realised margin (AUD)"].notna()
            if known.any():
                st.altair_chart(
                    plot_daily_margins(financial), width="stretch",
                    alt="Selected-day realised margins, highest first; strategy labels describe trading decisions and actual-price availability.",
                )
                st.caption("Highest known margin first. No trade gives zero margin; negative amounts are losses.")
            else:
                st.info("No realised margins are known for this day.")
            for row in financial.loc[~known].itertuples(index=False, name=None):
                _, strategy_name, decision, outcome, _ = row
                st.caption(f"{strategy_name}: {decision.lower()}; {outcome.lower()}. Margin unavailable; not ranked.")
            with st.expander("Selected-day decisions and margin details"):
                st.dataframe(
                    financial.drop(columns="strategy").style.format({"Realised margin (AUD)": "{:,.2f}"},
                                                                   na_rep="Unavailable"),
                    hide_index=True, width="stretch", alt="Selected-day trading decisions and realised-margin availability for all three strategies.",
                )
            st.markdown(
        "<hr style='border: 3px solid #555;'>",
        unsafe_allow_html=True
    )
            st.markdown("**HGB margin differences for the selected day**")
            matched = comparison.loc[comparison["origin"].eq(selected_day)]
            # These cards retain the same common-day comparison rule as the overview.
            # Unknown comparisons stay unavailable instead of looking like zero.
            # Stack these cards: the inspection panel is already half the page,
            # so another two-column split can hide longer signed amounts.
            for comparator in ("baseline", "heuristic"):
                difference = (f"{matched.iloc[0][f'hgb_minus_{comparator}_aud']:+,.2f}"
                              if not matched.empty else "Unavailable")
                show_margin_card(f"HGB − {NAMES[comparator]} (AUD)", difference)
            if matched.empty:
                st.info("This day is excluded from the primary three-strategy comparison; unknown outcomes remain unavailable.")
            st.caption("Positive means HGB earned more or lost less on the selected day.")
            st.markdown(
        "<hr style='border: 3px solid #555;'>",
        unsafe_allow_html=True
    )
            show_metrics(day_predictions, f"Selected-day forecast accuracy: {selected_day:%Y-%m-%d}",
                         key="day_accuracy_metric")
            st.markdown(
        "<hr style='border: 3px solid #555;'>",
        unsafe_allow_html=True
    )
            st.subheader(f"How did the forecasts translate into trading decisions on {selected_day:%Y-%m-%d}?")
            st.markdown("Compare the forecasts with actual prices, then see when each strategy chose to charge "
                        "and discharge. The bottom panel explains how forecast errors within the selected windows "
                        "contributed to the difference between predicted and realised margin.")
            st.caption("Electricity prices can be negative: charging can then receive payment, while discharging can incur a cost.")
            try:
                tables, figure, _ = plot_trading_day(run["predictions"], run["daily_trades"], selected_day)
                show_figure(figure, alt=f"Forecast and actual prices, selected trading windows and margin-error contributions for {selected_day:%Y-%m-%d}.")
            except (ValueError, KeyError, TypeError) as error:
                st.warning(f"The selected-day diagnostic cannot be drawn: {error}")
            else:
                st.markdown("**Reading the forecast margin error**")
                st.write("Positive margin error means the trade earned less than predicted; negative means it earned more. "
                         "Positive charging contributions mean buying looked cheaper than it actually was; "
                         "positive discharging contributions mean selling looked more valuable. The two contributions "
                         "add to predicted minus realised margin. Positive totals overestimate the margin; negative totals "
                         "underestimate it. Selected windows and quantities stay fixed. Idle decisions have no selected-window breakdown.")
                with st.expander("Interpretation and selected-window accounting"):
                    st.write("A small total can hide large charging and discharging errors that offset each other. "
                             "It does not necessarily mean the price forecasts were accurate. This is each strategy's "
                             "forecast margin error; the overview shows HGB's realised financial difference against another strategy.")
                    st.dataframe(tables["window_accounting"], hide_index=True, width="stretch")
                    st.dataframe(tables["decisions"], hide_index=True, width="stretch")

    # 5. Keep provenance and operating assumptions inspectable without dumping
    #    a large metadata dictionary into the main analysis flow.
    with st.expander("Recorded execution and data sources"):
        st.caption(f"Trading run: {settings['run_id']} | Model label: {settings['label']}")
        st.write(f"Evaluation: {settings['evaluation_id']}")
        st.write(f"Tuning selection: {settings['tuning_reference']}")
        st.write("Battery and scheduling policy")
        st.json({"battery": settings["battery"], "policy": settings["policy"]})
        st.dataframe(run["source_versions"], hide_index=True, width="stretch")
    st.caption("Underlying price/demand data: Australian Energy Market Operator (AEMO), Aggregated price and demand data. "
               "Data preparation, forecasts and simulated trading results are this project's work, not official AEMO forecasts. "
               "[Source](https://www.aemo.com.au/energy-systems/electricity/national-electricity-market-nem/data-nem/aggregated-data) | "
               "[AEMO copyright permissions](https://www.aemo.com.au/privacy-and-legal-notices/copyright-permissions)")


def show_forecast_diagnostics(parent_directory: Path, diagnostic_directory: Path) -> None:
    """Explain saved price feedback on prepared days without rerunning diagnostics."""
    # 1. Purpose and later-information limits precede the figures, not hidden in
    # provenance. These are explanations of the recorded model, not new trades.
    st.header("Forecast feedback diagnostics")
    st.write("We investigate **weaknesses in recursive forecasting** to identify improvements worth testing. "
             "For the same fitted machine-learning model (HGB), we compare inputs containing earlier **predictions** with inputs "
             "containing earlier **actual prices**.")
    st.markdown("**Recursive HGB** feeds earlier predictions into later predictions. **Actual-fed HGB** instead "
                "receives actual prices as each five-minute interval finishes, without retraining within the day. "
                "The **previous-actual-price benchmark** simply repeats the last observed price.")
    st.info("Actual-fed predictions and the preceding-actual-price benchmark are diagnostic only: "
            "their later observations were unavailable when the midnight trading schedule was chosen.")
    try:
        diagnostic = cached_diagnostics(
            str(diagnostic_directory.resolve()), diagnostic_fingerprint(diagnostic_directory),
            str(parent_directory.resolve()), artifact_fingerprint(parent_directory),
        )
    except Exception as error:
        st.warning(f"Forecast diagnostics are unavailable: {error}")
        st.caption(f"Expected five completed diagnostic artifacts in: {diagnostic_directory}. "
                   "The Trading results tab remains available.")
        return

    # 2. This selector is independent of the trading overview's year-wide date
    # controls. Offer only dates for which diagnostic evidence was prepared.
    dates = [origin.date() for origin in diagnostic["origins"]]
    st.caption(f"Prepared dates: {dates[0]:%Y-%m-%d} to {dates[-1]:%Y-%m-%d} | "
               f"{len(dates)} selected operating days, not a representative annual sample. "
               "All market times use fixed UTC+10.")
    if st.session_state.get("diagnostic_day") not in dates:
        st.session_state["diagnostic_day"] = dates[0]
    selected = st.selectbox("Choose a day to compare forecasts", dates, format_func=lambda value: value.isoformat(),
                            key="diagnostic_day", persist_state="session", width=340,
                            help="Updates the accuracy chart, price paths and feature diagnostics below. Only prepared dates are available.")
    origin = pd.Timestamp(selected, tz=NEM_TIME)
    day = diagnostic["predictions"].loc[diagnostic["predictions"]["forecast_origin"].eq(origin)]
    metrics = diagnostic["daily_metrics"].loc[diagnostic["daily_metrics"]["forecast_origin"].eq(origin)].iloc[0]
    importance = diagnostic["importance"].loc[diagnostic["importance"]["forecast_origin"].eq(origin)]

    # 3. Read saved scores on their original common population. The previous
    # actual benchmark uses a five-minute lag, not yesterday's trading baseline.
    with st.container(border=True):
        st.subheader(f"Three-method forecast accuracy: {selected:%Y-%m-%d}")
        accuracy_metric = st.selectbox("Compare forecast accuracy using", ("MAE", "RMSE"),
                                       key="diagnostic_accuracy_metric", persist_state="session", width=340,
                                       format_func=lambda value: "Average absolute price error (MAE)" if value == "MAE" else
                                       "Error emphasising large misses (RMSE)")
        st.caption("MAE is the average size of price errors, ignoring their direction. RMSE gives more weight to large errors. Lower is better for both.")
        accuracy = diagnostic_accuracy(metrics)
        if metrics["n_benchmark_scored"]:
            st.altair_chart(plot_diagnostic_accuracy(accuracy, accuracy_metric), width="stretch",
                            alt=f"Three diagnostic methods ranked by {accuracy_metric}, lowest first; the other error metric is also annotated.")
        else:
            st.info("Accuracy is unavailable: no common intervals can be scored for all three methods.")
        coverage = f"Same scored intervals for all three methods: {int(metrics['n_benchmark_scored'])} / 288. "
        if metrics["n_missing_actual"] or metrics["n_missing_previous_actual"]:
            coverage += (f"Missing actual targets: {int(metrics['n_missing_actual'])}; "
                         f"missing preceding actual prices: {int(metrics['n_missing_previous_actual'])}. ")
        st.caption(coverage + "The benchmark repeats the price observed five minutes earlier; the trading tab's yesterday's-price strategy uses a full-day lag.")
        with st.expander("Exact accuracy values"):
            st.dataframe(
                accuracy.style.format({"MAE (AUD/MWh)": "{:,.2f}", "RMSE (AUD/MWh)": "{:,.2f}"}, na_rep="Unavailable"),
                hide_index=True, width="stretch", alt="Saved three-method scores and matching scored-interval counts.",
            )
    st.divider()
    st.subheader(f"Price paths and forecast errors: {selected:%Y-%m-%d}")
    show_previous = st.checkbox("Show the previous-actual-price benchmark on the plots", key="diagnostic_show_previous",
                               persist_state="session")
    with st.container(horizontal_alignment="center"):
        with st.container(width=1100):
            show_figure(plot_feedback_prices(day, show_previous=show_previous),
                        alt=f"Actual RRP, recursive and actual-fed price paths with signed errors for {selected:%Y-%m-%d}.")
    st.caption("Positive error means overprediction. The model stays fixed for the whole day; only the price-history "
               "inputs differ. Demand day-lags and historical calendar profiles remain frozen at midnight in both HGB modes.")
    st.success(
        accuracy_interpretation(metrics, accuracy_metric) + "\n\n"
        "**Possible explanation:** Reusing earlier predictions may help explain why a recursive price path changes less. "
        "Actual-fed predictions also receive newer information, so this comparison cannot establish recursion as the sole cause. "
        "These scores describe the selected day, not all June days.",
        title=f"What this comparison shows on {selected:%Y-%m-%d}",
    )
    with st.expander("Why might recursive forecasts flatten?"):
        st.markdown("**Toy example:** Suppose a model uses only the preceding price and predicts 1.5 whenever "
                    "its input lies between 1 and 2. Starting from 1.9, feeding predictions back into the model "
                    "produces `1.9 -> 1.5 -> 1.5 -> 1.5 -> ...`.\n\n"
                    "Our HGB has additional changing inputs. This illustrates a possible mechanism, not proof "
                    "that this model settles at a constant value or that recursion alone explains the errors.")

    # 4. Draw the larger importance figure only when its expander is opened.
    panel = st.expander("Which inputs does this fitted model rely on?", key="diagnostic_importance", on_change="rerun")
    if panel.open:
        with panel:
            st.markdown("We shuffle one input at a time and measure how much the model's average absolute price "
                        "error increases. A larger increase means the fitted model relied more on that input "
                        "in this particular check.")
            if metrics["importance_status"] != "calculated":
                st.info("Importance is unavailable: no observed target prices were available for this day.")
            else:
                all_features = st.checkbox("Show all predictors", key="diagnostic_all_features", persist_state="session")
                # Match the price figure's maximum width rather than expanding
                # feature labels and bars across the entire dashboard.
                with st.container(horizontal_alignment="center"):
                    with st.container(width=1100):
                        show_figure(plot_feedback_importance(importance, top_n=None if all_features else 12),
                                    alt="Paired recursive and actual-fed feature importance, with shuffle variability and numeric input spread.")
                st.success(
                    importance_interpretation(importance) + "\n\n"
                    "These are selected-day input checks. Small effects can reflect little input variation or "
                    "overlapping information; they do not establish that a feature is unnecessary.",
                    title=f"Feature-input interpretation for {selected:%Y-%m-%d}",
                )
            with st.expander("How to interpret these importance scores"):
                st.markdown(
                    "**What we change:** After generating the forecasts, we retain the prediction-time input tables, "
                    "shuffle one column and recalculate predictions. Other columns stay fixed; later input rows "
                    "are not rebuilt and the estimator is not refitted. These are post-hoc permutation scores. "
                    "The HGB estimator does not expose the usual tree-split `feature_importances_` attribute.\n\n"
                    "**Input variation:** Input SD describes how much a predictor varies within this day. Shuffling "
                    "a constant column changes nothing. Compare SD for the same predictor between modes, since "
                    "different predictors use different units. Constant month or weekday columns cannot reveal "
                    "their usefulness across days.\n\n"
                    "**Shared information:** Correlated price lags and rolling summaries provide overlapping "
                    "information. A small importance does not establish that an input is unnecessary, even when "
                    "it varies substantially. These scores do not isolate a feature's unique contribution.\n\n"
                    "**Artificial combinations:** Shuffling breaks time and feature relationships: a lagged price "
                    "from one time can be paired with rolling statistics from another. Treat the result as an "
                    "empirical check of the fitted model's response, not a causal explanation, a feature-removal "
                    "recommendation or a simulation of the complete recursive forecast."
                )
            st.caption(f"Importance uses {int(metrics['n_pfi_scored'])} common HGB targets. Labels show mean MAE increase "
                       "(standard deviation across shuffles). Input SD beneath each predictor is its sample input spread "
                       "in that feature's units; categorical codes have no numeric SD. R = recursive; A = actual-fed.")
            st.dataframe(importance, hide_index=True, width="stretch", alt="All selected predictors' saved importance and input-spread statistics for both modes.")
    with st.expander("What could a future experiment test?"):
        st.markdown("- **Forecasting strategy:** compare recursion with a direct or horizon-aware method that still supplies the complete day at midnight.\n"
                    "- **Selection objective:** compare MAE-based selection with a development-period trading objective under fixed battery rules.\n"
                    "- **Evaluation:** Tune chronologically within 2022–2024, use 2025 to evaluate proposed changes, and reserve an unexamined 2026 period for the new final test. Freeze the choices before examining those test results.")
        st.caption("Actual-fed improvement shows the value of later information; it does not prove a particular recursive "
                   "failure mechanism or demonstrate an implementable replacement midnight forecast. The original 2025 trades stay unchanged.")
    with st.expander("Technical details (optional)"):
        st.caption("Run identifiers, reconstruction checks and processing times support traceability; "
                   "they are not needed to interpret the charts.")
        st.caption(f"Diagnostic run: {diagnostic['settings']['run_id']} | Parent trading run: {diagnostic['settings']['parent_trading_run_id']}")
        st.write(f"Largest reconstruction difference on this day: {metrics['reconstruction_max_abs_difference_aud_per_mwh']:g} AUD/MWh. "
                 f"Workflow duration: {diagnostic['summary']['total_elapsed_seconds'] / 60:.1f} minutes.")
        st.dataframe(diagnostic["daily_metrics"], hide_index=True, width="stretch", alt="Saved daily coverage, reconstruction agreement and phase timings for all prepared diagnostic days.")
    st.caption("Underlying prices: AEMO. Forecasts and diagnostics are this project's work. No training or permutation runs in this dashboard.")


def main(
    run_directory: Path = DEFAULT_RUN_DIRECTORY,
    diagnostic_directory: Path = DEFAULT_DIAGNOSTIC_DIRECTORY,
) -> None:
    """Load the parent and render only the active saved-results tab.

    Explicit directory arguments support isolated previews. Missing companion
    artifacts affect only the diagnostic view; never discover a latest run,
    import the training engine or change original trading outcomes here.
    """
    st.set_page_config(page_title="Battery trading backtest", layout="wide")
    st.title("Battery trading backtest: forecasts, decisions and outcomes")
    try:
        run = cached_run(str(run_directory.resolve()), artifact_fingerprint(run_directory))
    except Exception as error:
        st.error(f"Cannot load the selected saved backtest: {error}")
        st.caption(f"Expected four artifacts in: {run_directory}")
        st.stop()
    settings = run["settings"]
    region_label = "Victoria (VIC1)" if settings["region"] == "VIC1" else settings["region"]
    st.caption(f"{region_label} | {run['origins'][0].year} historical simulation under the stated battery and trading assumptions. "
               "All market times use fixed UTC+10.")
    # Active-tab execution avoids generating all trading and diagnostic figures
    # together. Persisted widget state keeps each view's selections independent.
    trading_tab, diagnostics_tab = st.tabs(
        ["Trading results", "Forecast feedback diagnostics"], key="results_tab", on_change="rerun",
    )
    if trading_tab.open:
        with trading_tab:
            show_trading_results(run)
    if diagnostics_tab.open:
        with diagnostics_tab:
            show_forecast_diagnostics(run_directory, diagnostic_directory)


if __name__ == "__main__":
    main()
