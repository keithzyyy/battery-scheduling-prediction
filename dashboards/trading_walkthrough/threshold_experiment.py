"""Replay June's trade/idle rule with fixed forecasts and battery economics.

Candidate windows are selected using forecasts. Actual prices score those
windows afterwards; they never choose a schedule or a threshold here.
"""
from __future__ import annotations

import altair as alt
import numpy as np
import pandas as pd

from annual_results import NEM_TIME
from walkthrough import prepare_walkthrough_day

THRESHOLDS = (-20, -10, -5, 0, 5, 10, 20)


def score_candidate_margin(prices: pd.DataFrame, candidate: pd.Series) -> float:
    """Substitute actual prices in already-frozen windows, retaining quantities."""
    actual = prices.set_index("interval_start")["actual_rrp"]
    buying = actual.loc[(actual.index >= candidate["charge_start"])
                        & (actual.index < candidate["charge_end"])]
    selling = actual.loc[(actual.index >= candidate["discharge_start"])
                         & (actual.index < candidate["discharge_end"])]
    if buying.empty or selling.empty or not np.isfinite(pd.concat([buying, selling]).to_numpy()).all():
        raise ValueError("Every actual price in the frozen candidate windows must be available.")
    return float(candidate["grid_output_mwh"] * selling.mean()
                 - candidate["grid_input_mwh"] * buying.mean() - candidate["wear_cost_aud"])


def summarise_thresholds(candidates: pd.DataFrame) -> pd.DataFrame:
    """Apply the seven strict thresholds to the same candidate outcomes."""
    # Use the same replay arithmetic for the zero reference and every change,
    # avoiding a displayed -0.00 from harmless summation differences. The
    # caller checks zero against each recorded outcome before this aggregation.
    original = float(candidates.loc[candidates["predicted_margin_aud"].gt(0),
                                    "candidate_realised_margin_aud"].sum())
    fixed = float(candidates["fixed_margin_aud"].sum())
    rows = []
    for threshold in THRESHOLDS:
        # Idle is zero. A negative candidate margin can pass a negative
        # threshold; equality still idles, matching the agreed strict rule.
        trade = candidates["predicted_margin_aud"].gt(threshold)
        total = float(candidates.loc[trade, "candidate_realised_margin_aud"].sum())
        rows.append({
            "threshold_aud": threshold,
            "trading_days": int(trade.sum()),
            "idle_days": int((~trade).sum()),
            "total_margin_aud": total,
            "change_from_original_aud": total - original,
            "hgb_minus_fixed_aud": total - fixed,
        })
    return pd.DataFrame(rows)


def replay_june_thresholds(run: dict) -> dict:
    """Recover 30 candidates, score each once, then reuse them at all thresholds."""
    settings = run["settings"]
    origins = pd.date_range("2025-06-01", "2025-06-30", freq="D", tz=NEM_TIME)
    rows = []
    for origin in origins:
        # 1. Recover the recorded best trade, or reconstruct the best rejected
        #    candidate for an idle day. Preparation checks complete 288-slot
        #    forecast/actual coverage and the recorded financial outcomes.
        day = prepare_walkthrough_day(
            run["predictions"], run["daily_trades"], origin,
            battery=settings["battery"], policy=settings["policy"],
        )
        candidate = day["best_candidate"]
        wear = float(candidate["wear_cost_aud"])
        if not np.isclose(wear, candidate["grid_output_mwh"] * settings["battery"]["wear_cost_per_mwh"],
                          rtol=1e-9, atol=1e-6):
            raise ValueError(f"{origin.date()}: candidate wear differs from the recorded battery cost.")

        # 2. Only now substitute actual prices in the frozen candidate windows.
        #    Constant power means equal interval quantities, so window means
        #    reproduce the costs/revenue. No window is optimised on actuals.
        realised = score_candidate_margin(day["prices"], candidate)
        rows.append({
            "origin": origin,
            "charge_start": candidate["charge_start"], "charge_end": candidate["charge_end"],
            "discharge_start": candidate["discharge_start"], "discharge_end": candidate["discharge_end"],
            "predicted_margin_aud": float(candidate["predicted_margin_aud"]),
            "candidate_realised_margin_aud": float(realised),
            "recorded_hgb_margin_aud": float(day["hgb"]["realised_margin_aud"]),
            "fixed_margin_aud": float(day["heuristic"]["realised_margin_aud"]),
        })

    # 3. Zero must reproduce each saved day's outcome, not merely the monthly
    #    sum: offsetting discrepancies must not pass this consistency check.
    candidates = pd.DataFrame(rows)
    money_columns = ["predicted_margin_aud", "candidate_realised_margin_aud",
                     "recorded_hgb_margin_aud", "fixed_margin_aud"]
    if not np.isfinite(candidates[money_columns].to_numpy()).all():
        raise ValueError("June comparison contains an unavailable financial outcome.")
    original_replay = np.where(candidates["predicted_margin_aud"] > 0,
                               candidates["candidate_realised_margin_aud"], 0.0)
    if not np.allclose(original_replay, candidates["recorded_hgb_margin_aud"], rtol=1e-9, atol=1e-6):
        raise ValueError("Threshold zero does not reproduce the recorded June HGB outcomes.")
    return {
        "summary": summarise_thresholds(candidates), "daily_candidates": candidates,
        "n_days": len(candidates),
        "original_margin_aud": float(candidates["recorded_hgb_margin_aud"].sum()),
        "fixed_margin_aud": float(candidates["fixed_margin_aud"].sum()),
    }


def plot_threshold_comparison(result: dict) -> alt.LayerChart:
    """Compare June HGB totals, with the unchanged fixed routine as a reference."""
    data = result["summary"]
    base = alt.Chart(data).encode(
        x=alt.X("threshold_aud:O", sort=list(THRESHOLDS), title="Trade threshold (AUD per trade)",
                axis=alt.Axis(labelAngle=0)),
        y=alt.Y("total_margin_aud:Q", title="Total June trading margin (AUD)", scale=alt.Scale(zero=True, padding=20)),
        tooltip=[
            alt.Tooltip("threshold_aud:Q", title="Threshold (AUD)"),
            alt.Tooltip("total_margin_aud:Q", title="HGB total margin (AUD)", format=",.2f"),
            alt.Tooltip("trading_days:Q", title="Trading days"),
            alt.Tooltip("idle_days:Q", title="Idle days"),
            alt.Tooltip("change_from_original_aud:Q", title="Change from original (AUD)", format="+,.2f"),
            alt.Tooltip("hgb_minus_fixed_aud:Q", title="HGB minus fixed (AUD)", format="+,.2f"),
        ],
    )
    bars = base.mark_bar(color="#ff7f0e", size=46).encode(
        stroke=alt.condition(alt.datum.threshold_aud == 0, alt.value("#333333"), alt.value("transparent")),
        strokeWidth=alt.value(2),
    )
    labels = base.mark_text(dy=alt.ExprRef(expr="datum.total_margin_aud >= 0 ? -9 : 14"), color="#333333").encode(
        text=alt.Text("total_margin_aud:Q", format=",.2f"),
    )
    fixed = alt.Chart(pd.DataFrame({"fixed": [result["fixed_margin_aud"]]})).mark_rule(
        color="#9467bd", strokeDash=[6, 4], strokeWidth=2,
    ).encode(y=alt.Y("fixed:Q", title=None), tooltip=alt.Tooltip("fixed:Q", title="Fixed routine June margin (AUD)", format=",.2f"))
    zero = alt.Chart(pd.DataFrame({"zero": [0]})).mark_rule(color="#cccccc").encode(y=alt.Y("zero:Q", title=None))
    return alt.layer(zero, bars, labels, fixed).properties(height=350).configure_axis(
        titleFontWeight="normal",
    ).configure_view(stroke=None)
