"""Read and plot saved forecast diagnostics without importing training code.

The charts adapt the established notebook diagnostics. This display layer reads
only the five companion artifacts and the already-loaded parent trading result.
It never reads validation datasets, fits an estimator or runs a permutation.
"""

from datetime import timedelta, timezone
import json
from pathlib import Path

import altair as alt
import matplotlib.dates as mdates
import matplotlib.pyplot as plt
from matplotlib.colors import to_hex
from matplotlib.figure import Figure
import numpy as np
import pandas as pd


NEM_TIME = timezone(timedelta(hours=10))
ARTIFACTS = ("settings.json", "predictions.parquet", "daily-metrics.parquet", "importance.parquet", "summary.json")
MODE_NAMES = {"recursive": "Recursive HGB", "actual_fed": "Actual-fed HGB (diagnostic)",
              "previous_actual": "Previous actual price (diagnostic)"}
COLORS = {"recursive": "tab:orange", "actual_fed": "teal", "previous_actual": "dimgray"}


def diagnostic_fingerprint(directory: Path) -> tuple[tuple[str, int, int], ...]:
    """Identify the five explicit artifacts for cache invalidation; missing files fail."""
    return tuple((name, (directory / name).stat().st_mtime_ns, (directory / name).stat().st_size)
                 for name in ARTIFACTS)


def _times(values: object) -> pd.DatetimeIndex:
    """Reject missing/naive timestamps before converting instants to fixed UTC+10."""
    index = pd.DatetimeIndex(values)
    if index.hasnans or index.tz is None:
        raise ValueError("Diagnostic timestamps must be non-null and timezone-aware.")
    return index.tz_convert(NEM_TIME)


def load_diagnostic_run(directory: Path, parent: dict[str, object]) -> dict[str, object]:
    """Check a completed diagnostic run against the displayed trading experiment.

    Validate identities, target grids, scoring masks and compact coverage before
    displaying results. This is a saved-artifact check, not a second modelling
    pipeline or independent validation of the forecasting method.
    """
    # 1. Require the completed five-file set and the exact displayed parent.
    directory = Path(directory).resolve()
    diagnostic_fingerprint(directory)
    settings = json.loads((directory / "settings.json").read_text(encoding="utf-8"))
    summary = json.loads((directory / "summary.json").read_text(encoding="utf-8"))
    original = parent["settings"]
    if (settings["schema_version"] != 1 or summary["schema_version"] != 1
            or settings["run_id"] != directory.name or summary["run_id"] != directory.name
            or settings["stage"] != "forecast_diagnostics" or summary["stage"] != "forecast_diagnostics"
            or summary["status"] != "completed"
            or settings["parent_trading_run_id"] != original["run_id"]
            or summary["parent_trading_run_id"] != original["run_id"]):
        raise ValueError("Diagnostics must be completed and linked to the displayed trading run.")
    for name in ("region", "fitting_start", "evaluation_id", "tuning_reference",
                 "feature_config", "predictor_columns", "parameters", "source_versions"):
        if settings[name] != original[name]:
            raise ValueError(f"Diagnostic {name} disagrees with its parent trading run.")
    origins = _times(pd.to_datetime(settings["origins"]))
    if (not len(origins) or origins.has_duplicates or not origins.is_monotonic_increasing
            or not origins.equals(origins.normalize()) or not set(origins).issubset(set(parent["origins"]))):
        raise ValueError("Diagnostic origins must be ordered saved operating-day midnights.")

    # 2. Keep all target rows. Missing actuals affect scoring, not retained forecasts.
    predictions = pd.read_parquet(directory / "predictions.parquet")
    daily = pd.read_parquet(directory / "daily-metrics.parquet")
    importance = pd.read_parquet(directory / "importance.parquet")
    for name in ("forecast_origin", "interval_start", "settlement_date", "actual_fed_information_cutoff"):
        predictions[name] = _times(predictions[name])
    for table in (daily, importance):
        table["forecast_origin"] = _times(table["forecast_origin"])
    if (predictions.duplicated(["forecast_origin", "region", "settlement_date"]).any()
            or daily["forecast_origin"].duplicated().any()
            or importance.duplicated(["forecast_origin", "mode", "feature"]).any()):
        raise ValueError("Diagnostic artifacts contain duplicate target/day/feature identities.")
    for table in (predictions, daily, importance):
        if set(table["forecast_origin"]) != set(origins):
            raise ValueError("Diagnostic table dates disagree with recorded origins.")
    predictions = predictions.sort_values(["forecast_origin", "step"]).reset_index(drop=True)
    for origin, day in predictions.groupby("forecast_origin", sort=True):
        expected = pd.date_range(origin + pd.Timedelta(minutes=5), periods=288, freq="5min")
        if (not pd.DatetimeIndex(day["settlement_date"]).equals(expected)
                or not np.array_equal(day["step"], np.arange(1, 289))):
            raise ValueError("Every diagnostic day must retain its exact 288 ordered targets.")
    if (not predictions["region"].eq(settings["region"]).all()
            or not predictions["interval_start"].eq(predictions["settlement_date"] - pd.Timedelta(minutes=5)).all()
            or not predictions["actual_fed_information_cutoff"].eq(predictions["interval_start"]).all()
            or not np.isfinite(predictions[["recursive_rrp", "actual_fed_rrp"]]).all().all()):
        raise ValueError("Diagnostic price identities, information cutoffs or HGB values are inconsistent.")
    pfi = predictions["actual_rrp"].notna()
    common = pfi & predictions["previous_actual_rrp"].notna()
    for name, expected in (("is_pfi_scored", pfi), ("is_benchmark_scored", common)):
        if predictions[name].isna().any() or not pd.api.types.is_bool_dtype(predictions[name]) or not predictions[name].eq(expected).all():
            raise ValueError("Diagnostic scoring masks disagree with available prices.")
    for method in MODE_NAMES:
        if not np.allclose(predictions[f"{method}_error"], predictions[f"{method}_rrp"] - predictions["actual_rrp"],
                           rtol=0, atol=0, equal_nan=True):
            raise ValueError("Saved diagnostic errors disagree with prediction minus actual.")

    # 3. Compare original saved prices directly; do not rely on an ID alone.
    matched = predictions.merge(
        parent["predictions"][["forecast_origin", "region", "settlement_date", "predicted_rrp", "actual_rrp"]],
        on=["forecast_origin", "region", "settlement_date"], how="left", validate="one_to_one",
        suffixes=("", "_parent"), indicator=True,
    )
    if (not matched["_merge"].eq("both").all()
            or not np.allclose(matched["recursive_rrp"], matched["predicted_rrp"], rtol=1e-8, atol=1e-6)
            or not np.allclose(matched["actual_rrp"], matched["actual_rrp_parent"], rtol=1e-8, atol=1e-6, equal_nan=True)):
        raise ValueError("Diagnostic targets or prices disagree with the displayed original forecasts.")

    # 4. Reconcile compact daily/feature evidence and completion coverage.
    daily = daily.set_index("forecast_origin").loc[origins].rename_axis("forecast_origin").reset_index()
    counts = predictions.groupby("forecast_origin")[["is_pfi_scored", "is_benchmark_scored"]].sum().loc[origins]
    if (not daily["n_expected"].eq(288).all() or not daily["reconstruction_matched"].eq(True).all()
            or not np.array_equal(daily["n_pfi_scored"], counts["is_pfi_scored"])
            or not np.array_equal(daily["n_benchmark_scored"], counts["is_benchmark_scored"])):
        raise ValueError("Daily diagnostic coverage disagrees with target evidence.")
    features = set(settings["predictor_columns"])
    if (len(importance) != len(origins) * 2 * len(features)
            or set(importance["mode"]) != {"recursive", "actual_fed"}
            or not importance.groupby(["forecast_origin", "mode"])["feature"].agg(lambda values: set(values) == features).all()):
        raise ValueError("Importance must retain every selected feature under both modes.")
    if (not importance["n_scored"].eq(importance["forecast_origin"].map(daily.set_index("forecast_origin")["n_pfi_scored"])).all()
            or not (importance["input_nonmissing_count"] + importance["input_missing_count"]).eq(importance["n_scored"]).all()):
        raise ValueError("Importance input counts disagree with their scoring population.")
    calculated = importance["importance_status"].eq("calculated")
    values = importance.loc[calculated, ["mean_mae_increase_aud_per_mwh", "std_mae_increase_aud_per_mwh"]]
    if not np.isfinite(values).all().all() or (values["std_mae_increase_aud_per_mwh"] < 0).any():
        raise ValueError("Calculated importance requires finite means and nonnegative shuffle SD.")
    expected_summary = {
        "n_requested_days": len(origins), "n_completed_days": len(daily), "n_prediction_rows": len(predictions),
        "n_pfi_scored": int(pfi.sum()), "n_benchmark_scored": int(common.sum()),
        "n_days_with_metrics": int(daily["metrics_status"].eq("calculated").sum()),
        "n_days_with_importance": int(daily["importance_status"].eq("calculated").sum()),
    }
    if any(summary[name] != value for name, value in expected_summary.items()):
        raise ValueError("Diagnostic completion counts disagree with saved tables.")
    return {"settings": settings, "summary": summary, "origins": origins,
            "predictions": predictions, "daily_metrics": daily, "importance": importance}


def diagnostic_accuracy(metrics: pd.Series) -> pd.DataFrame:
    """Translate saved three-method scores without changing their common population."""
    return pd.DataFrame([{
        "Method": label, "MAE (AUD/MWh)": metrics[f"{method}_mae_aud_per_mwh"],
        "RMSE (AUD/MWh)": metrics[f"{method}_rmse_aud_per_mwh"],
        "Scored intervals": int(metrics["n_benchmark_scored"]),
    } for method, label in MODE_NAMES.items()])


def plot_diagnostic_accuracy(table: pd.DataFrame, metric: str = "MAE") -> alt.LayerChart:
    """Rank the three saved scores ascending; metric selection never changes scoring rows."""
    if metric not in ("MAE", "RMSE"):
        raise ValueError("metric must be MAE or RMSE.")
    # 1. Keep the existing trading accuracy-chart pattern, using diagnostic names
    # and colors rather than conflating preceding-actual and previous-day methods.
    other = "RMSE" if metric == "MAE" else "MAE"
    field, other_field = f"{metric} (AUD/MWh)", f"{other} (AUD/MWh)"
    rows = table.loc[np.isfinite(table[field])].sort_values(field, kind="stable").copy()
    if rows.empty:
        raise ValueError("No accuracy scores are available for this population.")
    rows["Score label"] = rows.apply(lambda row: f"{row[field]:,.2f}  |  {other}: {row[other_field]:,.2f}", axis=1)
    maximum = max(float(rows[field].max()), 1.)
    base = alt.Chart(rows).encode(
        y=alt.Y("Method:N", sort=rows["Method"].tolist(), title=None,
                axis=alt.Axis(labelLimit=260, labelPadding=10, labelOverlap=False)),
        x=alt.X(f"{field}:Q", title=f"{metric} (AUD/MWh)", scale=alt.Scale(domain=[0, maximum * 1.7]),
                axis=alt.Axis(format=",.0f")),
        color=alt.Color("Method:N", legend=None, scale=alt.Scale(
            domain=list(MODE_NAMES.values()), range=[to_hex(COLORS[method]) for method in MODE_NAMES],
        )),
        tooltip=["Method:N", alt.Tooltip("Scored intervals:Q", format=",.0f"),
                 alt.Tooltip("MAE (AUD/MWh):Q", format=",.2f"), alt.Tooltip("RMSE (AUD/MWh):Q", format=",.2f")],
    )
    # 2. Separate row bands prevent overlap; zero is still a genuine score.
    bars = base.mark_bar(size=24)
    labels = base.mark_text(align="left", dx=7).encode(text="Score label:N", color=alt.value("#333333"))
    zeros = base.transform_filter(alt.datum[field] == 0).mark_tick(orient="vertical", thickness=2, size=24)
    return (bars + zeros + labels).properties(
        height=alt.Step(58), title=f"{metric}: lower is better",
        autosize=alt.AutoSizeParams(type="fit-x", contains="padding"),
    ).configure_view(stroke=None)


def accuracy_interpretation(metrics: pd.Series, metric: str = "MAE") -> str:
    """Describe this day's saved comparison, including worse, tied or unavailable actual-fed scores."""
    if metric not in ("MAE", "RMSE"):
        raise ValueError("metric must be MAE or RMSE.")
    field = metric.lower() + "_aud_per_mwh"
    recursive, actual_fed, previous = [float(metrics[f"{method}_{field}"]) for method in MODE_NAMES]
    if not np.isfinite([recursive, actual_fed, previous]).all():
        return "There are no common scored intervals for comparing all three methods on this day. Missing scores are not zero error."
    if round(recursive, 2) == round(actual_fed, 2):
        first = f"Recursive and actual-fed HGB have nearly the same {metric} at the displayed precision ({recursive:,.2f} AUD/MWh)."
    else:
        change = "lowers" if actual_fed < recursive else "raises"
        first = (f"Receiving earlier actual prices {change} HGB's {metric} from "
                 f"{recursive:,.2f} to {actual_fed:,.2f} AUD/MWh on this day.")
    if round(actual_fed, 2) == round(previous, 2):
        comparison = "The two actual-fed methods are very close at the displayed precision."
    elif actual_fed < previous:
        comparison = f"Actual-fed HGB improves on simply repeating that price by {previous - actual_fed:,.2f} AUD/MWh on this measure."
    else:
        comparison = "Actual-fed HGB does not beat that simple benchmark on this measure."
    return f"{first} Repeating the preceding actual price gives {previous:,.2f} AUD/MWh. {comparison}"


def importance_interpretation(table: pd.DataFrame) -> str:
    """Name the leading positive fixed-table effects without asserting causal feature value."""
    parts = []
    for mode in ("recursive", "actual_fed"):
        rows = table.loc[table["mode"].eq(mode) & table["importance_status"].eq("calculated")]
        rows = rows.sort_values("mean_mae_increase_aud_per_mwh", ascending=False, kind="stable")
        if rows.empty:
            continue
        leading = rows.iloc[0]
        if leading["mean_mae_increase_aud_per_mwh"] > 0:
            parts.append(f"**{leading['feature']}** has the largest mean MAE increase for {MODE_NAMES[mode]} "
                         f"({leading['mean_mae_increase_aud_per_mwh']:+.3g} AUD/MWh).")
        else:
            parts.append(f"No predictor has a positive mean MAE increase for {MODE_NAMES[mode]} on this day.")
    return " ".join(parts)


def plot_feedback_prices(day: pd.DataFrame, *, show_previous: bool = False) -> Figure:
    """Adapt the notebook's shared-time price and signed-error panels for one day."""
    fig, axes = plt.subplots(2, 1, figsize=(12, 6.2), sharex=True, layout="constrained")
    x = day["interval_start"]
    axes[0].plot(x, day["actual_rrp"], color="black", linewidth=1.1, label="Actual electricity price")
    methods = list(MODE_NAMES) if show_previous else ["recursive", "actual_fed"]
    for method in methods:
        axes[0].plot(x, day[f"{method}_rrp"], color=COLORS[method], linewidth=1.15,
                     linestyle="--" if method == "previous_actual" else "-", label=MODE_NAMES[method])
        mask = day["is_benchmark_scored"] if show_previous else day["is_pfi_scored"]
        axes[1].plot(x, day[f"{method}_error"].where(mask), color=COLORS[method],
                     linestyle="--" if method == "previous_actual" else "-", label=MODE_NAMES[method])
    axes[0].set(title="Price paths", ylabel="Price (AUD/MWh)")
    axes[1].axhline(0, color="gray", linewidth=.8)
    axes[1].set(title=f"Signed errors: prediction minus actual | matched targets {int(mask.sum())}/288",
                ylabel="Error (AUD/MWh)", xlabel="Interval-start time (fixed UTC+10)")
    for ax in axes:
        ax.grid(alpha=.2)
        ax.legend(loc="best")
    origin = day["forecast_origin"].iloc[0]
    axes[1].set_xlim(origin, origin + pd.Timedelta(days=1))
    axes[1].xaxis.set_major_locator(mdates.HourLocator(byhour=range(0, 24, 3), tz=NEM_TIME))
    axes[1].xaxis.set_major_formatter(mdates.DateFormatter("%H:%M", tz=NEM_TIME))
    return fig


def plot_feedback_importance(table: pd.DataFrame, *, top_n: int | None = 12) -> Figure:
    """Adapt notebook paired importance, shuffle-SD bars and numeric input-SD labels."""
    # 1. Rank paired features by the larger absolute importance, retaining signs.
    means = table.pivot(index="feature", columns="mode", values="mean_mae_increase_aud_per_mwh")
    stds = table.pivot(index="feature", columns="mode", values="std_mae_increase_aud_per_mwh")
    order = means.abs().max(axis=1).sort_values(ascending=False, kind="stable").index
    if top_n is not None:
        order = order[:top_n]
    means, stds = means.loc[order], stds.loc[order]
    if not np.isfinite(means.to_numpy()).all():
        raise ValueError("Permutation importance is unavailable for this day.")
    # Leave room for the predictor name and two input-SD lines, while keeping
    # the default twelve-feature view compact at the dashboard's bounded width.
    fig, ax = plt.subplots(figsize=(12, max(4.8, .62 * len(order) + 1.5)), layout="constrained")
    y = np.arange(len(order))
    # 2. Keep the established colored mean (shuffle SD) labels and error bars.
    for mode, offset in (("recursive", -.18), ("actual_fed", .18)):
        color = COLORS[mode]
        ax.barh(y + offset, means[mode], height=.32, xerr=stds[mode], color=color,
                label=MODE_NAMES[mode], capsize=2, error_kw={"elinewidth": 1})
        for position, mean, std in zip(y + offset, means[mode], stds[mode]):
            mean_label = "0.00" if mean == 0 else f"{mean:+.3g}" if abs(mean) < .01 else f"{mean:+.2f}"
            std_label = f"{std:.3g}" if 0 < std < .01 else f"{std:.2f}"
            positive = mean >= 0
            ax.annotate(f"{mean_label} ({std_label})", (mean + std if positive else mean - std, position),
                        xytext=(5 if positive else -5, 0), textcoords="offset points",
                        ha="left" if positive else "right", va="center", fontsize=9, color=color)
    left = min(0., float((means - stds).to_numpy().min()))
    right = max(0., float((means + stds).to_numpy().max()))
    padding = .32 * (right - left) if right > left else .5
    ax.set_xlim(left - padding, right + padding)
    ax.set_xticks([0], ["0"])
    ax.set_yticks(y, order)
    # 3. Input SD uses feature units; it is distinct from SD across shuffles.
    for tick in ax.get_yticklabels():
        tick.set_verticalalignment("bottom")
        tick.set_fontsize(9)
    for position, feature in zip(y, order):
        rows = table.loc[table["feature"].eq(feature)].set_index("mode")
        if not rows["input_is_numeric"].any():
            ax.annotate("Input SD: categorical", (0, position), xycoords=ax.get_yaxis_transform(),
                        xytext=(-8, -3), textcoords="offset points", ha="right", va="top", fontsize=8, color="dimgray")
            continue
        for mode, short, offset in (("recursive", "R", -3), ("actual_fed", "A", -14)):
            value = rows.loc[mode, "input_std"]
            label = "NA (n<2)" if pd.isna(value) else f"{value:.3g}"
            ax.annotate(f"Input SD ({short}): {label}", (0, position), xycoords=ax.get_yaxis_transform(),
                        xytext=(-8, offset), textcoords="offset points", ha="right", va="top", fontsize=8, color=COLORS[mode])
    ax.invert_yaxis()
    ax.axvline(0, color="gray", linewidth=.8)
    ax.set_xlabel("MAE increase after shuffling (AUD/MWh); positive = worse")
    ax.set_title("Permutation importance")
    ax.legend(loc="best")
    return fig
