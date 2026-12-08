"""Read-only inspection helpers for the local trading dashboard.

Daily accounting is ported from trading_2025_inspect.ipynb. This module contains
no training, ingestion or scheduler invocation. All preparation returns copies.
"""
from __future__ import annotations

from datetime import date, timedelta, timezone
import json
from pathlib import Path
from typing import Literal

import altair as alt
import matplotlib
matplotlib.use("Agg")
import matplotlib.dates as mdates
import matplotlib.pyplot as plt
from matplotlib.axes import Axes
from matplotlib.colors import to_hex
from matplotlib.figure import Figure
from matplotlib.patches import Patch
import numpy as np
import pandas as pd

NEM_TIME = timezone(timedelta(hours=10))
STRATEGIES = ("hgb", "baseline", "heuristic")
COLORS = {"hgb": "tab:orange", "baseline": "tab:blue", "heuristic": "tab:purple"}
NAMES = {"hgb": "HGB", "baseline": "Yesterday's-price strategy", "heuristic": "Fixed-schedule strategy"}
ARTIFACTS = ("settings.json", "predictions.parquet", "daily-trades.parquet", "summary.json")


def prepare_daily_margin_table(day_trades: pd.DataFrame) -> pd.DataFrame:
    """Translate one day's saved outcomes for display without changing margins.

    Known outcomes sort from highest to lowest signed margin; unknown outcomes
    remain missing. The strategy code is retained only for consistent colours.
    This table describes individual outcomes, even on an excluded comparison day.
    """
    # 1. Translate the saved decision and outcome separately: choosing a trade
    #    does not guarantee that its actual prices were available for accounting.
    table = day_trades[["strategy", "realised_margin_aud"]].copy()
    table["Strategy"] = day_trades["strategy"].map(NAMES)
    table["Decision"] = day_trades["trading_decision"].map({
        "trade": "Traded", "idle": "No trade", "unavailable": "No decision",
    })
    table["Outcome"] = day_trades["realised_margin_status"].map({
        "calculated": "Actual prices available",
        "zero_from_idle": "Zero margin from no trade",
        "missing_actual_prices": "Actual prices missing",
        "no_trading_decision": "Forecasts prevented a decision",
    })
    table = table.rename(columns={"realised_margin_aud": "Realised margin (AUD)"})

    # 2. Preserve genuine zeros and losses. Missing outcomes stay unranked and
    #    will be explained separately from the chart instead of drawn at zero.
    return table[["strategy", "Strategy", "Decision", "Outcome", "Realised margin (AUD)"]].sort_values(
        "Realised margin (AUD)", ascending=False, na_position="last", kind="stable",
    ).reset_index(drop=True)


def plot_daily_margins(table: pd.DataFrame) -> alt.LayerChart:
    """Rank known daily margins, with readable decisions and signed AUD labels.

    Accept the output of prepare_daily_margin_table. Unknown outcomes receive
    no bar; callers should list their explanations separately. Zero margins
    receive a visible tick so an idle strategy does not disappear.
    """
    # 1. Plot only known amounts. A missing financial outcome is not a zero loss
    #    and must not be ranked against strategies with calculated margins.
    rows = table.loc[np.isfinite(table["Realised margin (AUD)"])].copy()
    if rows.empty:
        raise ValueError("No known realised margins are available for this day.")
    rows["Label"] = rows["Strategy"] + "\n" + rows["Decision"] + "; " + rows["Outcome"]
    rows["Amount label"] = rows["Realised margin (AUD)"].map(lambda value: f"{value:,.2f}")
    amounts = rows["Realised margin (AUD)"]
    lower, upper = min(0.0, amounts.min()), max(0.0, amounts.max())
    padding = 0.25 * max(upper - lower, 1.0)
    base = alt.Chart(rows).encode(
        y=alt.Y("Label:N", sort=rows["Label"].tolist(), title=None,
                axis=alt.Axis(labelExpr="split(datum.label, '\\n')", labelLimit=280,
                              labelPadding=10, labelOverlap=False)),
        x=alt.X("Realised margin (AUD):Q", title="Realised margin (AUD)",
                scale=alt.Scale(domain=[lower - padding, upper + padding]),
                axis=alt.Axis(format=",.0f")),
        color=alt.Color("strategy:N", legend=None,
                        scale=alt.Scale(domain=list(STRATEGIES), range=[to_hex(COLORS[s]) for s in STRATEGIES])),
        tooltip=["Strategy:N", "Decision:N", "Outcome:N",
                 alt.Tooltip("Realised margin (AUD):Q", format=",.2f")],
    )

    # 2. Keep strategy identity in colour; use the zero line and signed amounts
    #    to show gains/losses. Put amount labels beyond either end of the bar.
    bars = base.mark_bar(size=25)
    positive_labels = base.transform_filter(alt.datum["Realised margin (AUD)"] >= 0).mark_text(
        align="left", dx=7, color="#333333",
    ).encode(text="Amount label:N")
    negative_labels = base.transform_filter(alt.datum["Realised margin (AUD)"] < 0).mark_text(
        align="right", dx=-7, color="#333333",
    ).encode(text="Amount label:N")
    zeros = base.transform_filter(alt.datum["Realised margin (AUD)"] == 0).mark_tick(
        orient="vertical", thickness=2, size=25,
    )
    zero_line = alt.Chart(pd.DataFrame({"zero": [0]})).mark_rule(color="#777777").encode(x="zero:Q")
    # 3. Allocate space per strategy rather than fitting titles, axes and bars
    #    inside one short overall height. Only width should shrink to the column;
    #    shrinking height can make distinct categories' bars and labels overlap.
    return (zero_line + bars + zeros + positive_labels + negative_labels).properties(
        height=alt.Step(68), title="Realised margin for the selected day",
        autosize=alt.AutoSizeParams(type="fit-x", contains="padding"),
    ).configure_view(stroke=None)


def plot_trading_day(
    predictions: pd.DataFrame,
    daily_trades: pd.DataFrame,
    origin: str | pd.Timestamp,
    *,
    figsize: tuple[float, float] = (8.5, 9.5),
) -> tuple[dict[str, pd.DataFrame], Figure, list[Axes]]:
    """Connect a day's prices, frozen schedules and forecast margin errors.

    Return tables named predictions (original selected-day rows), decisions
    (all three strategies) and window_accounting (selected-block price means,
    quantities and financial/error components). Price means use every expected
    five-minute interval in a block; any missing/nonfinite value makes that
    mean unavailable. No partial-block averaging or imputation is performed.

    Plot prices by interval start, three schedule lanes, and charging/discharging
    contributions to predicted minus realised margin for HGB and baseline.
    E is grid energy bought; Q is grid energy delivered:
        charging contribution = -E * (forecast charge mean - actual charge mean)
        discharging contribution = Q * (forecast discharge mean - actual discharge mean)
    Their sum equals predicted minus realised margin for a complete scored trade;
    fixed wear cancels. Idle has known zero margin but NO selected-window errors.
    The heuristic has actual block means but no forecast-based error components.
    This explains frozen actions; it does not select or optimise new schedules.
    """
    # 1. Select copies of one origin's data, keeping all three strategies.
    market = timezone(timedelta(hours=10))
    origin = pd.Timestamp(origin)
    if origin.tzinfo is None:
        raise ValueError("origin must be a timezone-aware UTC+10 midnight.")
    origin = origin.tz_convert(market)
    if origin != origin.normalize():
        raise ValueError("origin must be midnight in UTC+10.")
    end_of_day = origin + pd.Timedelta(days=1)
    day_predictions = predictions.loc[predictions["forecast_origin"].eq(origin)].copy()
    day_predictions = day_predictions.sort_values("settlement_date")
    day_trades = daily_trades.loc[daily_trades["origin"].eq(origin)].copy()
    strategies = ["hgb", "baseline", "heuristic"]
    if day_predictions.empty:
        raise ValueError("No prediction rows exist for this origin.")
    if day_trades["strategy"].duplicated().any() or set(day_trades["strategy"]) != set(strategies):
        raise ValueError("This origin must have exactly one decision for each strategy.")
    day_trades = day_trades.set_index("strategy", drop=False).loc[strategies].reset_index(drop=True)

    # 2. Build an explicit 288-slot plotting/accounting grid. An absent source row
    #    becomes a gap, never an estimated price. Ending e represents (e-5min, e].
    expected_ends = pd.date_range(origin + pd.Timedelta(minutes=5), periods=288, freq="5min")
    endings = pd.DatetimeIndex(day_predictions["settlement_date"])
    if endings.hasnans or endings.has_duplicates or not endings.isin(expected_ends).all():
        raise ValueError("Settlement dates must be unique five-minute endings within this day.")
    price_columns = ["actual_rrp", "predicted_rrp", "baseline_rrp"]
    prices = day_predictions.set_index("settlement_date")[price_columns].astype("float64")
    prices = prices.reindex(expected_ends).replace([np.inf, -np.inf], np.nan)

    def block_statistics(column: str, start: pd.Timestamp, end: pd.Timestamp) -> tuple[float, int]:
        """Return a complete-window mean and finite count, without partial averages."""
        block = prices.loc[(prices.index > start) & (prices.index <= end), column]
        finite_count = int(np.isfinite(block.to_numpy(dtype=float)).sum())
        mean = float(block.mean()) if len(block) > 0 and finite_count == len(block) else np.nan
        return mean, finite_count

    # 3. Substitute observed/forecast block prices into each frozen decision.
    #    No selected windows means unavailable block statistics, even for idle=0.
    accounting_rows = []
    mean_fields = ["charge_actual_mean_rrp", "discharge_actual_mean_rrp",
                   "charge_forecast_mean_rrp", "discharge_forecast_mean_rrp"]
    error_fields = ["charging_error_contribution_aud", "discharging_error_contribution_aud",
                    "sum_window_error_contributions_aud", "predicted_minus_realised_margin_aud"]
    for _, decision in day_trades.iterrows():
        record = {name: decision[name] for name in (
            "strategy", "trading_decision", "realised_margin_status",
            "grid_input_mwh", "grid_output_mwh", "wear_cost_aud",
            "predicted_margin_aud", "realised_margin_aud",
        )}
        record.update({name: np.nan for name in mean_fields + error_fields})
        record.update(charge_actual_observation_count=pd.NA, discharge_actual_observation_count=pd.NA)
        if decision["trading_decision"] == "trade":
            charge_start, charge_end, discharge_start, discharge_end = [
                pd.Timestamp(decision[name]) for name in
                ("charge_start", "charge_end", "discharge_start", "discharge_end")
            ]
            edges = expected_ends.insert(0, origin)
            if not (
                all(edge in edges for edge in (charge_start, charge_end, discharge_start, discharge_end))
                and origin <= charge_start < charge_end <= discharge_start < discharge_end <= end_of_day
            ):
                raise ValueError("Frozen trade windows must be ordered five-minute blocks within the day.")
            charge_actual, charge_count = block_statistics("actual_rrp", charge_start, charge_end)
            discharge_actual, discharge_count = block_statistics("actual_rrp", discharge_start, discharge_end)
            record.update(
                charge_actual_mean_rrp=charge_actual, discharge_actual_mean_rrp=discharge_actual,
                charge_actual_observation_count=charge_count,
                discharge_actual_observation_count=discharge_count,
            )
            forecast_column = {"hgb": "predicted_rrp", "baseline": "baseline_rrp"}.get(decision["strategy"])
            if forecast_column is not None:
                charge_forecast, _ = block_statistics(forecast_column, charge_start, charge_end)
                discharge_forecast, _ = block_statistics(forecast_column, discharge_start, discharge_end)
                charge_error = -float(decision["grid_input_mwh"]) * (charge_forecast - charge_actual)
                discharge_error = float(decision["grid_output_mwh"]) * (discharge_forecast - discharge_actual)
                predicted = decision["predicted_margin_aud"]
                realised = decision["realised_margin_aud"]
                margin_error = (
                    float(predicted) - float(realised)
                    if pd.notna(predicted) and pd.notna(realised) else np.nan
                )
                record.update(
                    charge_forecast_mean_rrp=charge_forecast, discharge_forecast_mean_rrp=discharge_forecast,
                    charging_error_contribution_aud=charge_error,
                    discharging_error_contribution_aud=discharge_error,
                    sum_window_error_contributions_aud=charge_error + discharge_error,
                    predicted_minus_realised_margin_aud=margin_error,
                )
        accounting_rows.append(record)
    accounting = pd.DataFrame(accounting_rows)
    for name in ("charge_actual_observation_count", "discharge_actual_observation_count"):
        accounting[name] = accounting[name].astype("Int64")

    # 4. Draw step prices over [interval_start, interval_end), including the final
    #    23:55-midnight interval. Schedule lanes use the SAME time coordinates.
    fig, axis_array = plt.subplots(
        3, 1, figsize=figsize, gridspec_kw={"height_ratios": [2.4, 1.1, 1.6]}
    )
    axes = list(np.ravel(axis_array))
    price_ax, schedule_ax, error_ax = axes
    schedule_ax.sharex(price_ax)
    colors = {"hgb": "tab:orange", "baseline": "tab:blue", "heuristic": "tab:purple"}
    time_edges = expected_ends.insert(0, origin)
    for column, label, color in (
        ("actual_rrp", "Actual electricity price", "black"),
        ("predicted_rrp", "HGB forecast", colors["hgb"]),
        ("baseline_rrp", "Yesterday's-price forecast", colors["baseline"]),
    ):
        values = prices[column].to_numpy(dtype=float)
        price_ax.step(time_edges, np.r_[values, values[-1]], where="post",
                      label=label, color=color, linewidth=1.2)
    price_ax.set(title="Forecast and actual prices", ylabel="Price (AUD/MWh)")
    price_ax.legend()
    price_ax.tick_params(labelbottom=False)

    for lane, (_, decision) in enumerate(day_trades.iterrows()):
        if decision["trading_decision"] != "trade":
            schedule_ax.text(origin + pd.Timedelta(hours=12), lane,
                             str(decision["trading_decision"]).capitalize(),
                             ha="center", va="center")
            continue
        for action, alpha, hatch in (("charge", 0.25, None), ("discharge", 0.65, "///")):
            start, end = pd.Timestamp(decision[f"{action}_start"]), pd.Timestamp(decision[f"{action}_end"])
            schedule_ax.barh(
                lane, (end - start).total_seconds() / 86400,
                left=mdates.date2num(start), height=0.5,
                color=colors[decision["strategy"]], edgecolor=colors[decision["strategy"]],
                alpha=alpha, hatch=hatch,
            )
    schedule_ax.set_yticks(range(3), [NAMES[strategy] for strategy in strategies])
    schedule_ax.set_ylim(2.7, -0.7)
    schedule_ax.set(title="Selected trading windows", xlabel="Interval start/end (UTC+10)")
    schedule_ax.legend(handles=[
        Patch(facecolor="grey", alpha=0.25, label="Charge"),
        Patch(facecolor="grey", alpha=0.65, hatch="///", label="Discharge"),
    ], loc="best", fontsize=8)
    schedule_ax.xaxis.set_major_locator(mdates.HourLocator(byhour=range(0, 24, 3), tz=market))
    schedule_ax.xaxis.set_major_formatter(mdates.DateFormatter("%H:%M", tz=market))
    schedule_ax.set_xlim(origin, end_of_day)
    for ax in (price_ax, schedule_ax):
        ax.grid(alpha=0.2)
        ax.set_axisbelow(True)

    # 5. Show signed error contributions only where the required values exist.
    #    A positive total means the forecast overstated this chosen trade's margin.
    forecast_accounting = accounting.set_index("strategy").loc[["hgb", "baseline"]]
    positions = np.arange(2)
    width = 0.23
    for offset, field, label, color in (
        (-width, "charging_error_contribution_aud", "Charging-price contribution", "teal"),
        (0.0, "discharging_error_contribution_aud", "Discharging-price contribution", "tan"),
        (width, "predicted_minus_realised_margin_aud", "Total predicted minus realised margin", "dimgray"),
    ):
        values = forecast_accounting[field].to_numpy(dtype=float)
        finite = np.isfinite(values)
        error_ax.bar(positions[finite] + offset, values[finite], width,
                     label=label, color=color)
    for position, (_, row) in enumerate(forecast_accounting.iterrows()):
        if row["trading_decision"] != "trade":
            label = f"{row['trading_decision'].capitalize()}: no selected-window errors"
        elif not np.isfinite(row["sum_window_error_contributions_aud"]):
            label = "Some required prices unavailable"
        else:
            continue
        error_ax.text(position, 0.95, label, ha="center", va="top",
                      transform=error_ax.get_xaxis_transform(), fontsize=9)
    # Keep room around both groups even when neither strategy has error bars.
    error_ax.set_xlim(-0.6, 1.6)
    error_ax.set_xticks(positions, [NAMES[strategy] for strategy in ("hgb", "baseline")])
    error_ax.axhline(0, color="black", linewidth=0.8)
    error_ax.set(
        title="Predicted minus realised margin",
        ylabel="Margin error (AUD)",
    )
    error_ax.grid(axis="y", alpha=0.25)
    error_ax.set_axisbelow(True)
    # Explicit handles keep legend colours meaningful even when all bars are absent.
    fig.legend(handles=[
        Patch(facecolor="teal", label="Charging-price contribution"),
        Patch(facecolor="tan", label="Discharging-price contribution"),
        Patch(facecolor="dimgray", label="Total predicted minus realised margin"),
    ], loc="lower center", ncol=3, fontsize=7)
    fig.suptitle(f"Operating day {origin:%Y-%m-%d} | fixed UTC+10")
    fig.tight_layout(rect=(0, 0.04, 1, 1))
    return {
        "predictions": day_predictions,
        "decisions": day_trades,
        "window_accounting": accounting,
    }, fig, axes


def artifact_fingerprint(directory: Path) -> tuple[tuple[str, int, int], ...]:
    """Identify all four input files for cache invalidation; missing files fail."""
    result = []
    for name in ARTIFACTS:
        path = directory / name
        stat = path.stat()
        result.append((name, stat.st_mtime_ns, stat.st_size))
    return tuple(result)


def _market_times(values: object, label: str) -> pd.DatetimeIndex:
    """Keep timestamp instants while rejecting missing or timezone-naive clocks."""
    times = pd.DatetimeIndex(values)
    if times.hasnans or (len(times) and times.tz is None):
        raise ValueError(f"{label} must contain non-null timezone-aware timestamps.")
    return times.tz_convert(NEM_TIME) if times.tz is not None else times.tz_localize(NEM_TIME)


def build_comparison(daily: pd.DataFrame) -> pd.DataFrame:
    """Reconstruct paired margins on recorded common dates, preserving idle zeros."""
    paired = (
        daily.loc[daily["comparison_eligible"]]
        .pivot(index="origin", columns="strategy", values="realised_margin_aud")
        .reindex(columns=list(STRATEGIES))
        .astype("float64")
        .rename(columns={name: f"{name}_margin_aud" for name in STRATEGIES})
        .rename_axis(columns=None).sort_index().reset_index()
    )
    for comparator in ("baseline", "heuristic"):
        paired[f"hgb_minus_{comparator}_aud"] = (
            paired["hgb_margin_aud"] - paired[f"{comparator}_margin_aud"]
        )
    return paired


def load_trading_run(directory: Path) -> dict[str, object]:
    """Read one explicit completed run; never read source datasets or fit models.

    Check identities, table keys, market clocks and decision/outcome consistency
    before presenting results. This is a dashboard input check, not a duplicate
    validation pipeline or independent validation of the backtest methodology.
    """
    # 1. Require all published evidence and verify its execution identity.
    directory = Path(directory).resolve()
    artifact_fingerprint(directory)
    with (directory / "settings.json").open(encoding="utf-8") as file:
        settings = json.load(file)
    with (directory / "summary.json").open(encoding="utf-8") as file:
        summary = json.load(file)
    if (settings["schema_version"] != 1 or summary["schema_version"] != 1
            or settings["stage"] != "final_2025"
            or settings["run_id"] != directory.name or summary["run_id"] != directory.name
            or settings["evaluation_id"] != summary["evaluation_id"]
            or settings["tuning_reference"] != summary["tuning_reference"]):
        raise ValueError("Settings/summary do not describe the selected completed final_2025 run.")
    origins = _market_times(pd.to_datetime(settings["origins"]), "Recorded origins")
    if (not len(origins) or origins.has_duplicates or not origins.is_monotonic_increasing
            or not origins.equals(origins.normalize())):
        raise ValueError("Recorded origins must be distinct ordered UTC+10 operating-day midnights.")

    # 2. Read typed results, retaining null measurements and every strategy row.
    predictions = pd.read_parquet(directory / "predictions.parquet")
    daily = pd.read_parquet(directory / "daily-trades.parquet")
    for name in ("forecast_origin", "settlement_date", "interval_start"):
        predictions[name] = _market_times(predictions[name], name)
    for name in ("origin",):
        daily[name] = _market_times(daily[name], name)
    for name in ("charge_start", "charge_end", "discharge_start", "discharge_end"):
        # Missing boundaries are meaningful for idle/unavailable decisions.
        column = daily[name]
        nonnull = column.dropna()
        if len(nonnull) and pd.DatetimeIndex(nonnull).tz is None:
            raise ValueError(f"{name} must use timezone-aware boundaries.")
        daily[name] = pd.to_datetime(column, utc=True).dt.tz_convert(NEM_TIME)
    for name in ("actual_rrp", "predicted_rrp", "baseline_rrp"):
        predictions[name] = predictions[name].astype("float64")
    if (predictions.duplicated(["forecast_origin", "settlement_date"]).any()
            or daily.duplicated(["origin", "strategy"]).any()):
        raise ValueError("Saved results contain repeated forecast or daily-strategy keys.")
    if set(daily["origin"]) != set(origins) or set(predictions["forecast_origin"]) != set(origins):
        raise ValueError("Saved table origins disagree with the recorded execution origins.")
    if not daily.groupby("origin")["strategy"].agg(lambda values: set(values) == set(STRATEGIES)).all():
        raise ValueError("Every recorded day must retain HGB, baseline and heuristic results.")
    offset = predictions["settlement_date"] - predictions["forecast_origin"]
    if (not predictions.groupby("forecast_origin").size().eq(288).all()
            or not offset.between(pd.Timedelta(minutes=5), pd.Timedelta(days=1)).all()
            or not offset.mod(pd.Timedelta(minutes=5)).eq(pd.Timedelta(0)).all()
            or not predictions["interval_start"].eq(predictions["settlement_date"] - pd.Timedelta(minutes=5)).all()):
        raise ValueError("Saved forecasts must retain the 288 aligned five-minute targets per origin.")

    # 3. Verify the distinction between a decision and knowledge of its outcome.
    allowed = {("trade", "calculated"), ("idle", "zero_from_idle"),
               ("trade", "missing_actual_prices"), ("unavailable", "no_trading_decision")}
    if not set(zip(daily["trading_decision"], daily["realised_margin_status"])).issubset(allowed):
        raise ValueError("Trading decisions and realised-margin statuses contradict each other.")
    daily["realised_margin_aud"] = daily["realised_margin_aud"].astype("float64")
    known = daily["realised_margin_status"].isin(["calculated", "zero_from_idle"])
    if (not np.isfinite(daily.loc[known, "realised_margin_aud"]).all()
            or daily.loc[~known, "realised_margin_aud"].notna().any()
            or not daily.loc[daily["trading_decision"].eq("idle"), "realised_margin_aud"].eq(0).all()):
        raise ValueError("Known, unknown and idle financial outcomes have inconsistent values.")
    if daily["comparison_eligible"].isna().any() or not pd.api.types.is_bool_dtype(daily["comparison_eligible"]):
        raise ValueError("comparison_eligible must contain non-null booleans.")
    expected = known.groupby(daily["origin"]).transform("all")
    if not daily["comparison_eligible"].eq(expected).all():
        raise ValueError("Saved common-day eligibility contradicts the financial outcomes.")
    comparison = build_comparison(daily)
    if (summary["n_origins_requested"] != len(origins)
            or summary["n_origins_eligible"] != len(comparison)
            or summary["n_origins_excluded"] != len(origins) - len(comparison)):
        raise ValueError("Summary coverage disagrees with the saved daily outcomes.")
    for strategy in STRATEGIES:
        recorded = summary["total_realised_margin_aud"][strategy]
        if comparison.empty:
            if recorded is not None:
                raise ValueError("Zero comparison coverage must have unavailable totals.")
        elif recorded is None or not np.isclose(recorded, comparison[f"{strategy}_margin_aud"].sum()):
            raise ValueError("Summary totals disagree with common-day financial outcomes.")
    return {"settings": settings, "summary": summary, "origins": origins,
            "predictions": predictions.sort_values(["forecast_origin", "settlement_date"]),
            "daily_trades": daily.sort_values("origin", kind="stable"), "comparison": comparison,
            "source_versions": pd.DataFrame(settings["source_versions"])}


def select_period(data: pd.DataFrame, first: date, last: date,
                  column: str = "origin") -> pd.DataFrame:
    """Select inclusive operating days in UTC+10 and return a copy."""
    start, end = pd.Timestamp(first, tz=NEM_TIME), pd.Timestamp(last, tz=NEM_TIME)
    if start > end:
        raise ValueError("Start date must not be after end date.")
    return data.loc[data[column].between(start, end)].copy()


def forecast_metrics(predictions: pd.DataFrame) -> pd.DataFrame:
    """Score both forecasters on identical finite triples; no daily-RMSE averaging."""
    columns = ["actual_rrp", "predicted_rrp", "baseline_rrp"]
    mask = np.isfinite(predictions[columns].to_numpy(dtype=float)).all(axis=1)
    scored = predictions.loc[mask]
    records = []
    for strategy, column in (("hgb", "predicted_rrp"), ("baseline", "baseline_rrp")):
        errors = scored[column] - scored["actual_rrp"]
        records.append({"Strategy": NAMES[strategy], "Scored intervals": len(scored),
                        "MAE (AUD/MWh)": float(errors.abs().mean()) if len(errors) else np.nan,
                        "RMSE (AUD/MWh)": float(np.sqrt((errors ** 2).mean())) if len(errors) else np.nan})
    return pd.DataFrame(records)


def plot_forecast_accuracy(
    table: pd.DataFrame,
    metric: Literal["MAE", "RMSE"] = "MAE",
) -> alt.LayerChart:
    """Rank matched forecast scores, showing the other metric beside each bar.

    Accept forecast_metrics output. Both metrics stay in AUD/MWh; choosing a
    metric changes the bar length and ascending ranking, never the scoring rows.
    Undefined scores receive no bar. The caller explains zero scoring coverage.
    """
    # 1. Use the chosen metric consistently for bar lengths and ordering. Stable
    #    sorting keeps the original strategy order when exact scores are tied.
    if metric not in ("MAE", "RMSE"):
        raise ValueError("metric must be MAE or RMSE.")
    other = "RMSE" if metric == "MAE" else "MAE"
    field, other_field = f"{metric} (AUD/MWh)", f"{other} (AUD/MWh)"
    rows = table.loc[np.isfinite(table[field])].sort_values(field, kind="stable").copy()
    if rows.empty:
        raise ValueError("No forecast scores are available for this population.")
    rows["Score label"] = rows.apply(
        lambda row: f"{row[field]:,.2f}  |  {other}: {row[other_field]:,.2f}", axis=1,
    )
    # Reserve room for both numeric labels, including when the leading score is
    # zero. The heuristic has no price forecast and is absent from this table.
    maximum = max(float(rows[field].max()), 1.0)
    base = alt.Chart(rows).encode(
        y=alt.Y("Strategy:N", sort=rows["Strategy"].tolist(), title=None,
                axis=alt.Axis(labelLimit=230, labelPadding=8, labelOverlap=False)),
        x=alt.X(f"{field}:Q", title=f"{metric} (AUD/MWh)",
                scale=alt.Scale(domain=[0, maximum * 1.9]), axis=alt.Axis(format=",.0f")),
        color=alt.Color("Strategy:N", legend=None, scale=alt.Scale(
            domain=[NAMES[s] for s in ("hgb", "baseline")],
            range=[to_hex(COLORS[s]) for s in ("hgb", "baseline")],
        )),
        tooltip=["Strategy:N", alt.Tooltip("Scored intervals:Q", format=",.0f"),
                 alt.Tooltip("MAE (AUD/MWh):Q", format=",.2f"),
                 alt.Tooltip("RMSE (AUD/MWh):Q", format=",.2f")],
    )

    # 2. Show both metrics while making the chosen one the visual comparison.
    #    A tick keeps a genuine zero error visible instead of looking missing.
    bars = base.mark_bar(size=24)
    labels = base.mark_text(align="left", dx=7).encode(
        text="Score label:N", color=alt.value("#333333"),
    )
    zeros = base.transform_filter(alt.datum[field] == 0).mark_tick(
        orient="vertical", thickness=2, size=24,
    )
    # 3. Preserve an actual 64-pixel band for each strategy. Streamlit's default
    #    two-axis fitting can compress a short chart after subtracting its title
    #    and axis space; fit-x preserves vertical row spacing while fitting width.
    return (bars + zeros + labels).properties(
        height=alt.Step(64), title=f"{metric}: lower is better",
        autosize=alt.AutoSizeParams(type="fit-x", contains="padding"),
    ).configure_view(stroke=None)


def contribution_summary(daily: pd.DataFrame) -> pd.DataFrame:
    """Partition each common-day margin difference by HGB's decision only."""
    compared = build_comparison(daily).set_index("origin")
    decisions = daily.loc[daily["strategy"].eq("hgb")].set_index("origin")["trading_decision"]
    records = []
    for comparator in ("baseline", "heuristic"):
        for decision in ("idle", "trade"):
            values = compared.loc[decisions.reindex(compared.index).eq(decision), f"hgb_minus_{comparator}_aud"]
            if values.empty:
                continue
            records.append({"comparator": comparator, "hgb_decision": decision, "n_days": len(values),
                            "difference_aud": float(values.sum()), "mean_difference_aud": float(values.mean()),
                            "wins": int(values.gt(0).sum()), "losses": int(values.lt(0).sum()),
                            "ties": int(values.eq(0).sum())})
    return pd.DataFrame(records, columns=["comparator", "hgb_decision", "n_days", "difference_aud",
                                          "mean_difference_aud", "wins", "losses", "ties"])


def monthly_contributions(comparison: pd.DataFrame, first: date, last: date) -> pd.DataFrame:
    """Sum eligible days within clipped calendar months; empty months stay unknown."""
    start, end = pd.Timestamp(first, tz=NEM_TIME), pd.Timestamp(last, tz=NEM_TIME)
    if start > end:
        raise ValueError("Start date must not be after end date.")
    records = []
    for comparator in ("baseline", "heuristic"):
        running = 0.0
        for month in pd.date_range(start.replace(day=1), end.replace(day=1), freq="MS"):
            lower = max(start, month)
            upper = min(end, month + pd.offsets.MonthBegin(1) - pd.Timedelta(days=1))
            rows = comparison.loc[comparison["origin"].between(lower, upper)]
            increment = float(rows[f"hgb_minus_{comparator}_aud"].sum()) if len(rows) else np.nan
            before = running
            if len(rows):
                running += increment
            records.append({"comparator": comparator, "month": month.strftime("%Y-%m"),
                            "period_start": lower, "period_end": upper, "n_days": len(rows),
                            "difference_aud": increment, "before_aud": before,
                            "after_aud": running if len(rows) else np.nan})
    return pd.DataFrame(records)


def margin_difference_days(comparison: pd.DataFrame, comparator: str) -> pd.DataFrame:
    """Suggest up to five highest and five lowest daily margin differences.

    The caller supplies the selected period's common-day comparison table.
    Rank signed HGB-minus-comparator margins, including zeros and positives.
    Highest does not imply positive. Break equal-value ties by earliest date.
    A date in both groups appears once, labelled 'Top & bottom 5'.
    """
    if comparator not in ("baseline", "heuristic"):
        raise ValueError("Choose baseline or heuristic.")
    column = f"hgb_minus_{comparator}_aud"
    # 1. Select the high and low ends separately; an all-negative period still
    #    has highest-ranked days, and an all-positive period still has lowest.
    rows = comparison[["origin", column]].copy()
    highest = rows.sort_values([column, "origin"], ascending=[False, True]).head(5).copy()
    lowest = rows.sort_values([column, "origin"], ascending=[True, True]).head(5).copy()

    # 2. Preserve both group memberships without repeating dates in a short
    #    period. Show highest first, then remaining lowest from smallest upward.
    highest["rank_group"] = np.where(highest["origin"].isin(lowest["origin"]),
                                     "Top & bottom 5", "Top 5")
    lowest = lowest.loc[~lowest["origin"].isin(highest["origin"])].copy()
    lowest["rank_group"] = "Bottom 5"
    return pd.concat([highest, lowest], ignore_index=True)


def plot_contribution(summary: pd.DataFrame, comparator: str,
                      limits: tuple[float, float]) -> Figure:
    """Show one comparator's contribution bars on the shared financial scale."""
    fig, ax = plt.subplots(figsize=(7.2, 2.8))
    rows = summary.loc[summary["comparator"].eq(comparator)]
    if rows.empty:
        ax.text(0.5, 0.5, "No common eligible days", ha="center", transform=ax.transAxes)
        ax.set_yticks([])
    else:
        values = rows["difference_aud"]
        bars = ax.barh(range(len(rows)), values,
                       color=["seagreen" if value >= 0 else "firebrick" for value in values])
        ax.bar_label(bars, labels=[f"{value:+,.2f}" for value in values], padding=4, fontsize=9)
        ax.set_yticks(range(len(rows)), [
            f"HGB {row.hgb_decision}\n({row.n_days} {'day' if row.n_days == 1 else 'days'})"
            for row in rows.itertuples()
        ])
        ax.set_ylim(len(rows) - 0.4, -0.6)
    net = f"{rows['difference_aud'].sum():+,.2f} AUD" if len(rows) else "Unavailable"
    ax.set_title(f"HGB minus {NAMES[comparator]}\nNet difference: {net}", fontsize=11)
    ax.axvline(0, color="black", linewidth=0.8)
    ax.set_xlim(*limits)
    ax.set_xlabel("Realised margin difference (AUD)")
    ax.grid(axis="x", alpha=0.2)
    ax.set_axisbelow(True)
    fig.tight_layout()
    return fig


def plot_waterfall(monthly: pd.DataFrame, comparator: str,
                   limits: tuple[float, float]) -> Figure:
    """Render monthly increments and the known common-day total, with no imputation."""
    fig, ax = plt.subplots(figsize=(7.2, 3.7))
    rows = monthly.loc[monthly["comparator"].eq(comparator)].reset_index(drop=True)
    for index, row in rows.iterrows():
        value = row["difference_aud"]
        if pd.isna(value):
            ax.text(index, 0.96, "N/A", ha="center", va="top", transform=ax.get_xaxis_transform(), fontsize=8)
            continue
        before, after = row["before_aud"], row["after_aud"]
        color = "seagreen" if value >= 0 else "firebrick"
        ax.bar(index, abs(value), bottom=min(before, after), color=color, width=0.65)
        if value == 0:
            ax.hlines(before, index - 0.325, index + 0.325, color=color)
        if index and rows.loc[index-1, "n_days"]:
            ax.plot([index-0.675, index-0.325], [before, before], color="grey", linestyle="--", linewidth=0.7)
        ax.annotate(f"{value:+,.0f}\nn={row['n_days']}", (index, after),
                    xytext=(0, 4 if value >= 0 else -4), textcoords="offset points",
                    ha="center", va="bottom" if value >= 0 else "top", fontsize=7)
    known = rows["difference_aud"].notna().any()
    total = rows["difference_aud"].sum(min_count=1)
    if known:
        ax.bar(len(rows), total, color="steelblue", width=0.65)
        ax.annotate(f"{total:+,.0f}", (len(rows), total),
                    xytext=(0, 4 if total >= 0 else -4), textcoords="offset points",
                    ha="center", va="bottom" if total >= 0 else "top", fontsize=8)
    else:
        ax.text(len(rows), 0.5, "Unavailable", rotation=90, ha="center", transform=ax.get_xaxis_transform())
    labels = rows["month"].tolist() + ["Total"]
    ax.set_xticks(range(len(labels)), labels, rotation=45, ha="right", fontsize=8)
    ax.set_ylim(*limits)
    ax.axhline(0, color="black", linewidth=0.8)
    ax.set_title(f"HGB minus {NAMES[comparator]}", fontsize=11)
    ax.set_ylabel("Accumulated difference (AUD)")
    ax.grid(axis="y", alpha=0.2)
    ax.set_axisbelow(True)
    fig.tight_layout()
    return fig


def plot_difference_lines(comparison: pd.DataFrame) -> Figure:
    """Show daily and accumulated paired differences, leaving excluded dates as gaps."""
    fig, axes = plt.subplots(2, 1, figsize=(7.2, 5.7), sharex=True)
    if comparison.empty:
        for ax in axes:
            ax.text(0.5, 0.5, "No common eligible days", ha="center", transform=ax.transAxes)
    else:
        rows = comparison.sort_values("origin").set_index("origin")
        for comparator in ("baseline", "heuristic"):
            values = rows[f"hgb_minus_{comparator}_aud"]
            calendar = pd.date_range(values.index.min(), values.index.max(), freq="D")
            for ax, series in zip(axes, (values, values.cumsum())):
                series = series.reindex(calendar)
                ax.plot(series.index, series, color=COLORS[comparator], label=NAMES[comparator], marker=".", markersize=2)
        if len(rows) == 1:
            # A single date should not autoscale into an artificial multi-year view.
            origin = rows.index[0]
            axes[1].set_xlim(origin - pd.Timedelta(hours=12), origin + pd.Timedelta(hours=12))
            axes[1].set_xticks([origin])
            axes[1].xaxis.set_major_formatter(mdates.DateFormatter("%Y-%m-%d", tz=NEM_TIME))
        else:
            locator = mdates.AutoDateLocator(tz=NEM_TIME, minticks=3, maxticks=8)
            axes[1].xaxis.set_major_locator(locator)
            axes[1].xaxis.set_major_formatter(mdates.ConciseDateFormatter(locator, tz=NEM_TIME))
        axes[0].legend(title="HGB minus", fontsize=8)
    for ax, title in zip(axes, ("Daily difference", "Accumulated difference")):
        ax.set_title(title, fontsize=11)
        ax.set_ylabel("Difference (AUD)")
        ax.axhline(0, color="black", linewidth=0.8)
        ax.grid(alpha=0.2)
    axes[1].set_xlabel("Operating day (UTC+10)")
    fig.tight_layout()
    return fig
