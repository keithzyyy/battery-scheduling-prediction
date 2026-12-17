"""Connect saved forecast diagnostics to hypothetical trading decisions.

This module reads a published snapshot and replays buying/selling decisions.
Actual-fed predictions contain intraday information; their whole-day schedules
are hindsight comparisons, never replacements for recorded trades.
"""
from __future__ import annotations

import json
from pathlib import Path

import altair as alt
import numpy as np
import pandas as pd

from annual_results import NEM_TIME, RUN_ID
from threshold_experiment import score_candidate_margin
from walkthrough import prepare_walkthrough_day, reconstruct_best_trade_candidate

DIAGNOSTIC_RUN_ID = "9f49f330db75492fbd9b7e72ec7d3f56"
DIAGNOSTIC_FILES = ("settings.json", "summary.json", "predictions.parquet")
METHODS = {"recursive": "Recursive HGB", "actual_fed": "Actual-fed HGB", "fixed": "Fixed routine"}
COLOURS = {"recursive": "#ff7f0e", "actual_fed": "#008080", "fixed": "#9467bd"}
WINDOWS = ("charge_start", "charge_end", "discharge_start", "discharge_end")


def diagnostic_fingerprint(directory: Path) -> tuple:
    """Identify just the three diagnostic files required by this comparison."""
    missing = [name for name in DIAGNOSTIC_FILES if not (directory / name).is_file()]
    if missing:
        raise FileNotFoundError("Missing forecast diagnostic files: " + ", ".join(missing))
    return tuple((name, (directory / name).stat().st_size,
                  (directory / name).stat().st_mtime_ns) for name in DIAGNOSTIC_FILES)


def load_diagnostic_prices(directory: Path, run: dict) -> pd.DataFrame:
    """Check parent linkage and June targets before comparing HGB inputs."""
    # 1. A completion record and inherited settings must describe this exact
    #    parent. Never substitute another diagnostic run or current dataset.
    diagnostic_fingerprint(directory)
    settings = json.loads((directory / "settings.json").read_text(encoding="utf-8"))
    summary = json.loads((directory / "summary.json").read_text(encoding="utf-8"))
    for metadata in (settings, summary):
        if (metadata.get("schema_version") != 1 or metadata.get("run_id") != DIAGNOSTIC_RUN_ID
                or metadata.get("stage") != "forecast_diagnostics"
                or metadata.get("parent_trading_run_id") != RUN_ID):
            raise ValueError("Diagnostic metadata does not match the selected trading run.")
    if summary.get("status") != "completed" or summary.get("n_completed_days") != 30:
        raise ValueError("The diagnostic run must contain the completed 30-day June batch.")
    for name in ("region", "fitting_start", "feature_config", "parameters", "source_versions"):
        if settings.get(name) != run["settings"].get(name):
            raise ValueError(f"Diagnostic {name} differs from the recorded trading experiment.")

    # 2. Require both HGB predictions on the same complete target identities.
    #    Unused diagnostics must not prevent this focused comparison.
    prices = pd.read_parquet(directory / "predictions.parquet")
    required = {"forecast_origin", "settlement_date", "interval_start", "step",
                "actual_rrp", "recursive_rrp", "actual_fed_rrp"}
    if not required.issubset(prices.columns):
        raise ValueError("Diagnostic predictions are missing required forecast or target columns.")
    for column in ("forecast_origin", "settlement_date", "interval_start"):
        times = pd.DatetimeIndex(pd.to_datetime(prices[column]))
        if times.tz is None or times.hasnans:
            raise ValueError(f"Diagnostic {column} must be timezone-aware and nonmissing.")
        prices[column] = times.tz_convert(NEM_TIME)
    origins = pd.date_range("2025-06-01", "2025-06-30", freq="D", tz=NEM_TIME)
    keys = ["forecast_origin", "settlement_date"]
    if prices.duplicated(keys).any() or set(prices["forecast_origin"]) != set(origins):
        raise ValueError("Diagnostic targets must be unique and cover exactly June's 30 days.")
    prices = prices.sort_values(keys).reset_index(drop=True)
    step = prices.groupby("forecast_origin").cumcount() + 1
    if (len(prices) != 8640 or not prices.groupby("forecast_origin").size().eq(288).all()
            or not prices["step"].eq(step).all()
            or not prices["settlement_date"].eq(prices["forecast_origin"] + pd.to_timedelta(step * 5, unit="min")).all()
            or not prices["interval_start"].eq(prices["settlement_date"] - pd.Timedelta(minutes=5)).all()):
        raise ValueError("Each diagnostic day must have the ordered 288 expected five-minute targets.")
    paths = ["actual_rrp", "recursive_rrp", "actual_fed_rrp"]
    if not np.isfinite(prices[paths].to_numpy(dtype=float)).all():
        raise ValueError("All June actuals and both HGB predictions must be available for a common comparison.")

    # 3. Match the published diagnostic to the original public observations.
    original = run["predictions"]
    joined = prices.merge(original[keys + ["predicted_rrp", "actual_rrp"]],
                          on=keys, suffixes=("", "_parent"), validate="one_to_one")
    if (len(joined) != len(prices)
            or not np.allclose(joined["recursive_rrp"], joined["predicted_rrp"], rtol=1e-8, atol=1e-6)
            or not np.array_equal(joined["actual_rrp"], joined["actual_rrp_parent"])):
        raise ValueError("Diagnostic forecasts or actuals disagree with the parent trading snapshot.")
    return prices[["forecast_origin", "settlement_date", "interval_start", "step", *paths]]


def compare_forecast_trades(run: dict, prices: pd.DataFrame) -> dict:
    """Replay both HGB predictions under threshold zero; retain fixed as a reference."""
    rows = []
    settings = run["settings"]
    for origin, paths in prices.groupby("forecast_origin", sort=True):
        day = prepare_walkthrough_day(
            run["predictions"], run["daily_trades"], origin,
            battery=settings["battery"], policy=settings["policy"],
        )
        # 1. Choose times independently from each HGB prediction sequence.
        #    Actual target prices are passed only to the scoring helper. The
        #    actual-fed predictions themselves contain later information.
        for method in ("recursive", "actual_fed"):
            forecasts = paths[["interval_start", f"{method}_rrp"]].rename(columns={f"{method}_rrp": "predicted_rrp"})
            candidate = reconstruct_best_trade_candidate(forecasts, origin, battery=day["battery"], policy=settings["policy"])
            trade = candidate["predicted_margin_aud"] > 0
            realised = score_candidate_margin(day["prices"], candidate) if trade else 0.0
            decision = {
                "origin": origin, "method": method, "decision": "trade" if trade else "idle",
                "predicted_margin_aud": float(candidate["predicted_margin_aud"]) if trade else 0.0,
                "realised_margin_aud": realised,
                **{field: float(candidate[field]) if trade else 0.0
                   for field in ("grid_input_mwh", "grid_output_mwh", "wear_cost_aud")},
                **{field: candidate[field] if trade else pd.NaT for field in WINDOWS},
            }
            # 2. The recursive branch must reproduce each recorded decision,
            #    its windows and accounting before comparison results are shown.
            if method == "recursive":
                recorded = day["hgb"]
                if (decision["decision"] != recorded["trading_decision"]
                        or not np.isclose(realised, recorded["realised_margin_aud"], rtol=1e-9, atol=1e-6)
                        or not np.isclose(decision["predicted_margin_aud"], recorded["predicted_margin_aud"], rtol=1e-8, atol=1e-6)
                        or (trade and any(candidate[field] != recorded[field] for field in WINDOWS))):
                    raise ValueError(f"{origin.date()}: recursive replay does not reproduce the recorded HGB trade.")
            rows.append(decision)
        fixed = day["heuristic"]
        rows.append({"origin": origin, "method": "fixed", "decision": fixed["trading_decision"],
                     "predicted_margin_aud": np.nan, "realised_margin_aud": float(fixed["realised_margin_aud"]),
                     **{field: float(fixed[field]) for field in ("grid_input_mwh", "grid_output_mwh", "wear_cost_aud")},
                     **{field: fixed[field] for field in WINDOWS}})

    # 3. All monthly scores use the same 8,640 observations. Margins use the
    #    same 30 operating days; fixed has no forecast and therefore no MAE.
    daily = pd.DataFrame(rows)
    fixed_by_day = daily.loc[daily["method"].eq("fixed")].set_index("origin")["realised_margin_aud"]
    daily["margin_minus_fixed_aud"] = daily["realised_margin_aud"] - daily["origin"].map(fixed_by_day)
    daily["label"] = daily["method"].map(METHODS)
    monthly = []
    for method, label in METHODS.items():
        decisions = daily.loc[daily["method"].eq(method)]
        mae = float((prices[f"{method}_rrp"] - prices["actual_rrp"]).abs().mean()) if method != "fixed" else np.nan
        monthly.append({"Forecast / routine": label, "MAE (AUD/MWh)": mae,
                        "Trade days": int(decisions["decision"].eq("trade").sum()),
                        "Idle days": int(decisions["decision"].eq("idle").sum()),
                        "June margin (AUD)": decisions["realised_margin_aud"].sum(),
                        "Margin minus fixed (AUD)": decisions["margin_minus_fixed_aud"].sum()})
    return {"summary": pd.DataFrame(monthly), "daily": daily, "prices": prices}


def prepare_forecast_trade_day(result: dict, origin: str) -> dict:
    """Connect one day's margin change to its frozen windows and actual prices."""
    date = pd.Timestamp(origin, tz=NEM_TIME)
    prices = result["prices"].loc[result["prices"]["forecast_origin"].eq(date)].copy()
    decisions = result["daily"].loc[result["daily"]["origin"].eq(date)].copy()
    if prices.empty or set(decisions["method"]) != set(METHODS):
        raise ValueError("The selected day needs both HGB outcomes and the fixed-routine reference.")

    # 1. Explain the accepted windows, not an imaginary trade for idle days.
    #    Keep full precision for accounting; format only at presentation time.
    windows = []
    for index, row in decisions.iterrows():
        decisions.loc[index, ["actual_buy_price", "actual_sell_price"]] = np.nan
        decisions.loc[index, ["actual_purchase_cost_aud", "actual_sales_revenue_aud"]] = 0.0
        if row["decision"] == "idle":
            continue
        for prefix, activity in [("charge", "Buying"), ("discharge", "Selling")]:
            start, end = row[prefix + "_start"], row[prefix + "_end"]
            observed = prices.loc[prices["interval_start"].ge(start) & prices["interval_start"].lt(end), "actual_rrp"]
            if len(observed) != int((end - start) / pd.Timedelta(minutes=5)) or not np.isfinite(observed).all():
                raise ValueError("Every actual price in the selected buying/selling window is required.")
            average = float(observed.mean())
            buying = prefix == "charge"
            energy = row["grid_input_mwh" if buying else "grid_output_mwh"]
            decisions.loc[index, "actual_buy_price" if buying else "actual_sell_price"] = average
            decisions.loc[index, "actual_purchase_cost_aud" if buying else "actual_sales_revenue_aud"] = energy * average
            start_time = start.strftime("%H:%M")
            end_time = "24:00" if end == date + pd.Timedelta(days=1) else end.strftime("%H:%M")
            windows.append({"window_id": f"{row['method']}_{prefix}",
                            "method": row["method"], "label": row["label"], "activity": activity,
                            "description": f"{row['label']} — {activity.lower()} {start_time}–{end_time}",
                            "colour": COLOURS[row["method"]], "actual_average": average,
                            "start": (start - date).total_seconds() / 60,
                            "end": (end - date).total_seconds() / 60,
                            "start_time": start_time, "end_time": end_time})

    # 2. Reconcile the displayed explanation against the independently scored
    #    margin before describing a financial change to the reader.
    calculated = decisions["actual_sales_revenue_aud"] - decisions["actual_purchase_cost_aud"] - decisions["wear_cost_aud"]
    if not np.allclose(calculated, decisions["realised_margin_aud"], rtol=1e-9, atol=1e-6):
        raise ValueError("Selected-window accounting disagrees with the calculated trading margin.")
    outcomes = decisions.set_index("method")
    mae = {method: float((prices[f"{method}_rrp"] - prices["actual_rrp"]).abs().mean())
           for method in ("recursive", "actual_fed")}
    return {"origin": date, "prices": prices, "decisions": decisions,
            "windows": pd.DataFrame(windows), "mae": mae,
            "margin_change_aud": float(outcomes.loc["actual_fed", "realised_margin_aud"]
                                       - outcomes.loc["recursive", "realised_margin_aud"])}


def plot_hgb_comparison(
    values: pd.DataFrame, value_column: str, axis_title: str, *,
    label_column: str = "label", fixed_margin: float | None = None,
) -> alt.LayerChart:
    """Compare the two HGB values with direct labels and an optional fixed reference."""
    data = values.loc[values[label_column].isin([METHODS["recursive"], METHODS["actual_fed"]])].copy()
    data = data.rename(columns={value_column: "value", label_column: "method_label"})
    high = max(float(data["value"].max()), fixed_margin if fixed_margin is not None else 0.0)
    low = min(0.0, float(data["value"].min()))
    base = alt.Chart(data).encode(
        x=alt.X("value:Q", title=axis_title, scale=alt.Scale(domain=[low * 1.2, high * 1.28], nice=False), axis=alt.Axis(tickCount=7)),
        y=alt.Y("method_label:N", title=None, sort=[METHODS["recursive"], METHODS["actual_fed"]], axis=alt.Axis(labelLimit=180)),
        color=alt.Color("method_label:N", scale=alt.Scale(
            domain=[METHODS["recursive"], METHODS["actual_fed"]],
            range=[COLOURS["recursive"], COLOURS["actual_fed"]]), legend=None),
        tooltip=[alt.Tooltip("method_label:N", title="HGB inputs"),
                 alt.Tooltip("value:Q", title=axis_title, format=",.2f")],
    )
    layers = [base.mark_bar(size=24), base.mark_text(align="left", dx=7, color="#333333").encode(
        text=alt.Text("value:Q", format=",.2f"), color=alt.value("#333333"),
    )]
    if fixed_margin is not None:
        reference_data = pd.DataFrame({"fixed_margin": [fixed_margin],
                                       "label": [f"Fixed routine: AUD {fixed_margin:,.2f}"]})
        reference = alt.Chart(reference_data).mark_rule(
            color=COLOURS["fixed"], strokeDash=[5, 4], strokeWidth=2,
        ).encode(x="fixed_margin:Q", tooltip=[alt.Tooltip("fixed_margin:Q", title="Fixed-routine margin (AUD)", format=",.2f")])
        layers.insert(0, reference)
        layers.append(alt.Chart(reference_data).mark_text(
            align="center", baseline="bottom", color=COLOURS["fixed"], fontSize=12,
        ).encode(x="fixed_margin:Q", y=alt.value(-8), text="label:N"))
    return alt.layer(*layers).properties(height=180, width="container").configure_axis(
        titleFontWeight="normal",
    ).configure_view(stroke=None)


def _plot_price_panel(
    day: dict, *, activity: str, highlighted_pair: str,
) -> alt.LayerChart:
    """Show one fixed time slice, keeping actual observations and window means distinct."""
    # 1. Slice the display, not the decision or its scoring population. Retain
    #    five-minute observations, including the endpoint for the step curve.
    start, end = (0, 300) if activity == "Buying" else (900, 1200)
    prices = day["prices"].copy()
    prices["minute"] = (prices["interval_start"] - day["origin"]).dt.total_seconds() / 60
    prices = prices.loc[prices["minute"].between(start, end)]
    line_data = prices.melt(id_vars="minute", value_vars=["actual_rrp", "recursive_rrp", "actual_fed_rrp"],
                            var_name="prediction", value_name="price")
    line_data["prediction"] = line_data["prediction"].map({
        "actual_rrp": "Actual price", "recursive_rrp": METHODS["recursive"], "actual_fed_rrp": METHODS["actual_fed"],
    })
    line_data["time"] = line_data["minute"].map(lambda minute: f"{int(minute)//60:02d}:{int(minute)%60:02d}")
    axis = alt.Axis(values=list(range(start, end + 1, 60)), labelExpr="format(datum.value / 60, '02d') + ':00'")
    clock = alt.Scale(domain=[start, end], nice=False)
    # Compression is a display choice only. The data, mean prices, tooltips
    # and financial accounting retain their original AUD/MWh values. Symlog
    # also has a defined value at zero and for negative electricity prices.
    if activity == "Selling":
        price_scale = alt.Scale(type="symlog", constant=100, zero=True, nice=False)
        price_axis = alt.Axis(values=[-10000, -1000, -100, -10, 0, 100, 300, 1000, 3000, 10000, 20000], format=",.0f")
        price_legend_title = "AUD/MWh · compressed"
    else:
        price_scale = alt.Scale(zero=False)
        price_axis = alt.Axis(format=",.0f")
        price_legend_title = "AUD/MWh · linear"
    windows = day["windows"].loc[day["windows"]["activity"].eq(activity)]
    bands = alt.Chart(windows).mark_rect().encode(
        x=alt.X("start:Q", title="Interval-start time (fixed UTC+10)", scale=clock, axis=axis),
        x2="end:Q", fill=alt.Fill("colour:N", scale=None), stroke=alt.Stroke("colour:N", scale=None),
        tooltip=[alt.Tooltip("description:N", title="Trading window"),
                 alt.Tooltip("actual_average:Q", title="Average actual price (AUD/MWh)", format=",.2f")],
    )
    # 2. The same method is highlighted in the buying and selling panels. Faint
    #    alternatives remain visible; the selected pair is drawn above them.
    dash = alt.ExprRef(expr="datum.activity === 'Selling' ? [6, 4] : [1, 0]")
    layers = [bands.mark_rect(fillOpacity=0.045, strokeOpacity=0.25, strokeWidth=0.8, strokeDash=dash)]
    layers.append(bands.transform_filter(alt.datum.method == highlighted_pair).mark_rect(
            fillOpacity=0.16, strokeOpacity=1, strokeWidth=2.5, strokeDash=dash,
    ))
    lines = alt.Chart(line_data).mark_line(interpolate="step-after", strokeWidth=1.8).encode(
        x=alt.X("minute:Q", title="Interval-start time (fixed UTC+10)", scale=clock, axis=axis),
        y=alt.Y("price:Q", title=None, scale=price_scale, axis=price_axis),
        color=alt.Color("prediction:N", title=price_legend_title, scale=alt.Scale(
            domain=["Actual price", METHODS["recursive"], METHODS["actual_fed"]],
            range=["#111111", COLOURS["recursive"], COLOURS["actual_fed"]]), legend=alt.Legend(
                orient="bottom", direction="horizontal", columns=2, titleAnchor="start", titleLimit=300,
                columnPadding=16, rowPadding=8, labelLimit=0,
                symbolType="stroke", symbolStrokeWidth=2, symbolSize=180,
            )),
        tooltip=[alt.Tooltip("prediction:N", title="Prices"), alt.Tooltip("time:N", title="Interval start (UTC+10)"),
                 alt.Tooltip("price:Q", title="AUD/MWh", format=",.2f")],
    )
    layers.append(lines)

    # 3. Actual window averages connect the visible observations to revenue and
    #    purchase costs. Move their numbers to a separate dotted-line legend
    #    instead of covering the curves. Method names keep entries distinct
    #    even if two averages coincide; the displayed labels show numbers only.
    means = windows.loc[windows["method"].eq("fixed") if highlighted_pair == "fixed"
                        else windows["method"].isin(["recursive", "actual_fed"])].copy()
    means["average_label"] = means.apply(
        lambda row: f"{row['label']}: {row['actual_average']:,.2f}", axis=1,
    )
    average_lines = alt.Chart(means).mark_rule(strokeWidth=2, strokeDash=[3, 3]).encode(
        x=alt.X("start:Q", scale=clock, axis=axis), x2="end:Q",
        y=alt.Y("actual_average:Q", title=None, scale=price_scale, axis=price_axis),
        color=alt.Color("average_label:N", title="Actual window averages", scale=alt.Scale(
            domain=means["average_label"].tolist(), range=means["colour"].tolist(),
        ), legend=alt.Legend(
            orient="bottom", direction="horizontal", columns=2, titleAnchor="start", titleLimit=300,
            columnPadding=16, rowPadding=8, labelLimit=0,
            symbolType="stroke", symbolDash=[3, 3], symbolStrokeWidth=2,
            symbolSize=180, labelExpr="split(datum.label, ': ')[1]",
        )),
        tooltip=[alt.Tooltip("description:N", title="Window"),
                 alt.Tooltip("actual_average:Q", title="Average actual price (AUD/MWh)", format=",.2f")],
    )
    return alt.layer(*layers, average_lines).resolve_scale(color="independent").properties(height=400, width="container").configure_axis(
        titleFontWeight="normal",
    ).configure_legend(
        titleFontWeight="normal",
        # Keep the two legend groups below one another. A horizontal group
        # layout can push the average prices outside a half-page chart.
        layout=alt.ExprRef(expr="{bottom: {direction: 'vertical', anchor: 'start', frame: 'bounds', margin: 14}}"),
    ).configure_view(stroke=None)


def plot_forecast_trade_day(day: dict, highlighted_pair: str = "recursive") -> tuple[alt.LayerChart, alt.LayerChart]:
    """Return independent buying/selling charts to fill two page columns."""
    if highlighted_pair not in METHODS:
        raise ValueError("Choose the recursive, actual-fed or fixed buying/selling pair.")
    return (
        _plot_price_panel(day, activity="Buying", highlighted_pair=highlighted_pair),
        _plot_price_panel(day, activity="Selling", highlighted_pair=highlighted_pair),
    )
