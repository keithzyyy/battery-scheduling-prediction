"""Read the published trading snapshot and explain its annual comparison.

All monetary comparisons use the recorded common eligible operating days.
These functions do not run a model, scheduler, ingestion or validation pipeline.
"""
from __future__ import annotations

from datetime import timedelta, timezone
import json
from pathlib import Path

import altair as alt
import numpy as np
import pandas as pd

RUN_ID = "b20f65587d4546d7b951fd7f8a7cd931"
NEM_TIME = timezone(timedelta(hours=10))
ARTIFACTS = ("settings.json", "summary.json", "predictions.parquet", "daily-trades.parquet")
STRATEGIES = ("hgb", "baseline", "heuristic")
NAMES = {"hgb": "HGB", "baseline": "Yesterday's-price strategy", "heuristic": "Fixed schedule"}
COLOURS = {"hgb": "#ff7f0e", "baseline": "#1f77b4", "heuristic": "#9467bd"}

# These are selected teaching examples, not a representative sample. The annual
# counts and contributions are computed from all common days, independently.
SCENARIOS = {
    "trade_profit_ahead": {"label": "HGB makes money; fixed has a lower margin", "example": "2025-06-11",
                           "description": "HGB trades, makes money and earns more than the fixed routine."},
    "trade_loss_ahead": {"label": "Both lose money; HGB loses less", "example": "2025-02-23",
                         "description": "HGB trades and loses money, but the fixed routine loses more."},
    "trade_profit_behind": {"label": "Both make money; fixed earns more", "example": "2025-06-12",
                            "description": "HGB trades profitably, but the fixed routine earns more."},
    "trade_loss_behind": {"label": "HGB loses money; fixed has a higher margin", "example": "2025-08-20",
                          "description": "HGB trades and loses money; its margin is below the fixed routine's."},
    "idle_ahead": {"label": "HGB idles; fixed loses money", "example": "2025-01-15",
                   "description": "HGB earns zero by idling while the fixed routine loses money."},
    "idle_behind": {"label": "HGB idles; fixed makes money", "example": "2025-09-17",
                    "description": "HGB earns zero by idling while the fixed routine makes money."},
}


def artifact_fingerprint(directory: Path) -> tuple:
    """Identify the four current files so the app invalidates its read cache."""
    missing = [name for name in ARTIFACTS if not (directory / name).is_file()]
    if missing:
        raise FileNotFoundError("Missing saved trading files: " + ", ".join(missing))
    return tuple((name, (directory / name).stat().st_size,
                  (directory / name).stat().st_mtime_ns) for name in ARTIFACTS)


def load_saved_run(directory: Path) -> dict:
    """Load the explicit 2025 snapshot and verify its comparison metadata."""
    # 1. Read the selected run, never whichever run or dataset is newest.
    artifact_fingerprint(directory)
    with (directory / "settings.json").open(encoding="utf-8") as file:
        settings = json.load(file)
    with (directory / "summary.json").open(encoding="utf-8") as file:
        summary = json.load(file)
    if settings.get("run_id") != RUN_ID or summary.get("run_id") != RUN_ID or settings.get("stage") != "final_2025":
        raise ValueError("The files do not describe the selected final_2025 trading run.")
    predictions = pd.read_parquet(directory / "predictions.parquet")
    daily = pd.read_parquet(directory / "daily-trades.parquet")

    # 2. Preserve market dates in UTC+10. Naive timestamps must not be silently
    #    interpreted as UTC and shifted onto another operating day.
    for table, columns in [(predictions, ["forecast_origin", "interval_start", "settlement_date"]),
                           (daily, ["origin"])]:
        for column in columns:
            times = pd.DatetimeIndex(pd.to_datetime(table[column]))
            if times.tz is None or times.hasnans:
                raise ValueError(f"{column} must contain timezone-aware, nonmissing timestamps.")
            table[column] = times.tz_convert(NEM_TIME)
    origins = pd.DatetimeIndex(pd.to_datetime(settings["origins"], utc=True)).tz_convert(NEM_TIME)
    expected = pd.date_range("2025-01-01", "2025-12-31", freq="D", tz=NEM_TIME)
    if not origins.equals(expected):
        raise ValueError("This prototype expects the recorded full 365-day 2025 run.")
    if daily.duplicated(["origin", "strategy"]).any() or predictions.duplicated(["forecast_origin", "interval_start"]).any():
        raise ValueError("Saved results contain duplicate day/strategy or prediction interval keys.")
    if set(daily["strategy"]) != set(STRATEGIES) or not daily.groupby("origin")["strategy"].nunique().eq(3).all():
        raise ValueError("Each operating day must have one result for all three strategies.")
    for times in [daily["origin"].unique(), predictions["forecast_origin"].unique()]:
        if set(times) != set(origins):
            raise ValueError("Saved result days do not match the recorded forecast origins.")
    if not daily["comparison_eligible"].isin([True, False]).all() or not daily.groupby("origin")["comparison_eligible"].nunique().eq(1).all():
        raise ValueError("Common-comparison eligibility must be known and consistent across strategies.")

    # 3. Check published totals against the same common-day table used by the UI.
    comparison = build_comparison(daily)
    if len(comparison) != summary["n_origins_eligible"] or len(origins) != summary["n_origins_requested"]:
        raise ValueError("Saved comparison coverage disagrees with the completion summary.")
    for strategy in STRATEGIES:
        if not np.isclose(comparison[strategy].sum(), summary["total_realised_margin_aud"][strategy], rtol=1e-9, atol=1e-6):
            raise ValueError(f"Saved {strategy} margins disagree with the published total.")
    return {"settings": settings, "summary": summary, "predictions": predictions,
            "daily_trades": daily, "comparison": comparison}


def build_comparison(daily: pd.DataFrame) -> pd.DataFrame:
    """Put known margins beside each other on identical eligible dates."""
    eligible = daily.loc[daily["comparison_eligible"]].copy()
    if eligible.empty:
        raise ValueError("No common eligible days are available for the annual comparison.")
    if not eligible["realised_margin_status"].isin(["calculated", "zero_from_idle"]).all():
        raise ValueError("An eligible day contains an unknown financial outcome.")
    if not np.isfinite(eligible["realised_margin_aud"].to_numpy(dtype=float)).all():
        raise ValueError("An eligible realised margin is missing or non-finite.")
    comparison = eligible.pivot(index="origin", columns="strategy", values="realised_margin_aud").reindex(columns=STRATEGIES)
    if comparison.isna().any().any():
        raise ValueError("A common comparison day is missing a strategy's margin.")
    comparison = comparison.rename_axis(columns=None).sort_index().reset_index()
    comparison["gap"] = comparison["hgb"] - comparison["heuristic"]
    return comparison


def classify_scenarios(daily: pd.DataFrame, comparison: pd.DataFrame) -> pd.DataFrame:
    """Classify each common day by HGB decision, relative margin and own margin."""
    days = daily.loc[daily["strategy"].eq("hgb"), ["origin", "trading_decision"]].merge(
        comparison, on="origin", how="inner", validate="one_to_one",
    )
    trade = days["trading_decision"].eq("trade")
    idle = days["trading_decision"].eq("idle")
    ahead, behind = days["gap"].gt(0), days["gap"].lt(0)
    profit, loss = days["hgb"].gt(0), days["hgb"].lt(0)
    days["scenario"] = np.select([
        trade & ahead & profit, trade & ahead & loss,
        trade & behind & profit, trade & behind & loss, idle & ahead, idle & behind,
    ], list(SCENARIOS), default="other")
    # This fixed snapshot has six nonempty groups and no break-even/tied cases.
    # Do not silently assign a future uncovered case to a misleading scenario.
    if days["scenario"].eq("other").any():
        raise ValueError("This snapshot contains a tied or unsupported outcome outside the six illustrated scenarios.")
    for key, scenario in SCENARIOS.items():
        example = pd.Timestamp(scenario["example"], tz=NEM_TIME)
        found = days.loc[days["origin"].eq(example), "scenario"]
        if len(found) != 1 or found.iloc[0] != key:
            raise ValueError(f"The selected example for '{scenario['label']}' does not match its scenario.")
    return days


def build_annual_results(run: dict) -> dict:
    """Aggregate annual evidence independently of the six illustrative dates."""
    # 1. Scenario contributions and monthly contributions share financial dates.
    comparison = run["comparison"]
    days = classify_scenarios(run["daily_trades"], comparison)
    groups = days.groupby("scenario").agg(
        n_days=("origin", "size"), gap=("gap", "sum"),
        hgb_margin=("hgb", "sum"), fixed_margin=("heuristic", "sum"),
    ).reindex(SCENARIOS).reset_index()
    groups["label"] = groups["scenario"].map(lambda key: SCENARIOS[key]["label"])
    totals = pd.DataFrame([{"strategy": key, "name": NAMES[key], "margin": comparison[key].sum()} for key in STRATEGIES])
    dated = comparison.assign(month=comparison["origin"].dt.month)
    monthly = dated.groupby("month").agg(gap=("gap", "sum"), n_days=("origin", "size")).reindex(range(1, 13)).reset_index()
    if monthly["gap"].isna().any():
        raise ValueError("A month has no comparable observations; an annual waterfall cannot treat it as zero.")

    # 2. Forecast accuracy is pooled over identical finite target identities for
    #    HGB and yesterday's prices, not averaged from daily metric values.
    predictions = run["predictions"]
    values = predictions[["actual_rrp", "predicted_rrp", "baseline_rrp"]].to_numpy(dtype=float)
    matched = np.isfinite(values).all(axis=1)
    scores = []
    for strategy, column in [("hgb", "predicted_rrp"), ("baseline", "baseline_rrp")]:
        error = predictions.loc[matched, column] - predictions.loc[matched, "actual_rrp"]
        scores.append({"Strategy": NAMES[strategy], "MAE (AUD/MWh)": float(error.abs().mean()),
                       "Scored intervals": int(matched.sum())})
    return {"scenario_days": days, "scenario_summary": groups, "totals": totals,
            "monthly": monthly, "forecast_metrics": pd.DataFrame(scores)}


def plot_strategy_totals(totals: pd.DataFrame) -> alt.LayerChart:
    """Compare all three annual margins using the same eligible dates."""
    base = alt.Chart(totals).encode(
        x=alt.X("margin:Q", title="Total realised margin (AUD)", scale=alt.Scale(domain=[0, float(totals["margin"].max()) * 1.25])),
        y=alt.Y("name:N", sort=[NAMES[key] for key in STRATEGIES], title=None, axis=alt.Axis(labelLimit=230)),
        color=alt.Color("strategy:N", scale=alt.Scale(domain=list(STRATEGIES), range=list(COLOURS.values())), legend=None),
        tooltip=[alt.Tooltip("name:N", title="Strategy"), alt.Tooltip("margin:Q", title="Total margin (AUD)", format=",.2f")],
    )
    return (base.mark_bar(size=28) + base.mark_text(align="left", dx=7, color="#333333").encode(
        text=alt.Text("margin:Q", format=",.2f"),
    )).properties(height=170).configure_axis(titleFontWeight="normal").configure_view(stroke=None)


def plot_scenario_contributions(groups: pd.DataFrame) -> alt.LayerChart:
    """Show each outcome group's contribution to HGB minus fixed margin."""
    data = groups.copy()
    data["amount"] = data.apply(lambda row: f"{row['gap']:+,.0f} · {int(row['n_days'])} days", axis=1)
    extent = max(float(data["gap"].abs().max()), 1.0) * 1.45
    base = alt.Chart(data).encode(
        x=alt.X("gap:Q", title="Contribution to HGB minus fixed margin (AUD)", scale=alt.Scale(domain=[-extent, extent])),
        y=alt.Y("label:N", title=None, sort=data["label"].tolist(),
                axis=alt.Axis(labelLimit=240, labelExpr="split(datum.label, '; ')", labelLineHeight=14)),
        tooltip=[alt.Tooltip("label:N", title="HGB outcome"), alt.Tooltip("n_days:Q", title="Days"),
                 alt.Tooltip("gap:Q", title="HGB minus fixed (AUD)", format="+,.2f"),
                 alt.Tooltip("hgb_margin:Q", title="HGB total margin (AUD)", format=",.2f"),
                 alt.Tooltip("fixed_margin:Q", title="Fixed total margin (AUD)", format=",.2f")],
    )
    bars = base.mark_bar(size=25, color="#64748b")
    right = base.transform_filter(alt.datum.gap >= 0).mark_text(align="left", dx=6).encode(text="amount:N")
    left = base.transform_filter(alt.datum.gap < 0).mark_text(align="right", dx=-6).encode(text="amount:N")
    zero = alt.Chart(pd.DataFrame({"zero": [0]})).mark_rule(color="#333333").encode(x="zero:Q")
    return alt.layer(zero, bars, right, left).properties(height=320).configure_axis(titleFontWeight="normal").configure_view(stroke=None)


def plot_monthly_waterfall(monthly: pd.DataFrame) -> alt.LayerChart:
    """Accumulate monthly HGB-minus-fixed gaps, ending with the annual total."""
    data = monthly.copy()
    data["label"] = pd.to_datetime(data["month"], format="%m").dt.strftime("%b")
    data["end"] = data["gap"].cumsum()
    data["start"] = data["end"] - data["gap"]
    data["total"] = False
    total = {"label": "Total", "gap": data["gap"].sum(), "start": 0,
             "end": data["gap"].sum(), "n_days": data["n_days"].sum(), "total": True}
    data = pd.concat([data, pd.DataFrame([total])], ignore_index=True)
    order = data["label"].tolist()
    data["next"] = data["label"].shift(-1)
    base = alt.Chart(data).encode(
        x=alt.X("label:O", sort=order, title=None, axis=alt.Axis(labelAngle=0)),
        tooltip=[alt.Tooltip("label:N", title="Month"), alt.Tooltip("gap:Q", title="Contribution (AUD)", format="+,.2f"),
                 alt.Tooltip("end:Q", title="Accumulated gap (AUD)", format="+,.2f"),
                 alt.Tooltip("n_days:Q", title="Common days")],
    )
    bars = base.mark_bar(size=32).encode(
        y=alt.Y("start:Q", title="Accumulated HGB minus fixed margin (AUD)"), y2="end:Q",
        color=alt.condition(alt.datum.total, alt.value("#334155"), alt.value("#94a3b8")),
    )
    connectors = base.transform_filter(~alt.datum.total).mark_rule(color="#999999", strokeDash=[3, 3]).encode(
        y="end:Q", x2="next:O",
    )
    labels = base.mark_text(dy=alt.ExprRef(expr="datum.gap >= 0 ? -9 : 12"), fontSize=10).encode(
        y="end:Q", text=alt.Text("gap:Q", format="+,.0f"),
    )
    zero = alt.Chart(pd.DataFrame({"zero": [0]})).mark_rule(color="#333333").encode(y="zero:Q")
    return alt.layer(zero, connectors, bars, labels).properties(height=330).configure_axis(titleFontWeight="normal").configure_view(stroke=None)
