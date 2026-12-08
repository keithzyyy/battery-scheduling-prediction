"""Explain recorded final forecasts with offline, fixed-model diagnostics.

Actual-fed predictions deliberately use later price observations and cannot
replace the original midnight trading forecast. Explicit calls read recorded
sources, refit selected days and publish separate diagnostic artifacts. Imports
perform no application I/O; callers own configuration and logging handlers.
See specs/forecast-diagnostics.md for populations, schemas and failure semantics.
"""

from collections.abc import Mapping, Sequence
from dataclasses import fields, replace
import logging
from numbers import Integral
from pathlib import Path
import platform
import re
from time import perf_counter

import numpy as np
import pandas as pd
import pyarrow
import sklearn
from sklearn.inspection import permutation_importance

from src import model_development as modelling
from src.utils.file_utils import write_bytes_atomic, write_json_atomic


logger = logging.getLogger(__name__)
_FIVE_MINUTES = pd.Timedelta(minutes=5)
_STEPS = 288
_RTOL = 1e-8
_ATOL = 1e-6
_STAGE = "forecast_diagnostics"
_MODES = ("recursive", "actual_fed")
_METHODS = (*_MODES, "previous_actual")


def _validate_permutation(n_repeats: int, random_state: int) -> None:
    """Reject malformed settings before any model fitting or output allocation."""
    if isinstance(n_repeats, (bool, np.bool_)) or not isinstance(n_repeats, Integral) or n_repeats < 1:
        raise ValueError("n_repeats must be a positive integer.")
    if (
        isinstance(random_state, (bool, np.bool_))
        or not isinstance(random_state, Integral)
        or not 0 <= random_state < 2**32
    ):
        raise ValueError("random_state must be an integer seed in [0, 2**32).")


def _origins(values: Sequence[str | pd.Timestamp]) -> tuple[pd.Timestamp, ...]:
    """Require distinct increasing 2025 midnights without silently localizing."""
    if isinstance(values, (str, bytes)) or not isinstance(values, Sequence) or not len(values):
        raise ValueError("origins must be a nonempty sequence of UTC+10 midnights.")
    dates = tuple(
        modelling._market_midnight(value, "diagnostic origin").tz_convert(modelling.NEM_TIME)
        for value in values
    )
    if any(date.year != 2025 for date in dates) or any(b <= a for a, b in zip(dates, dates[1:])):
        raise ValueError("Diagnostic origins must be unique, increasing and within 2025.")
    return dates


def _check_parent(directory: Path, root: Path) -> tuple[dict[str, object], modelling.FeatureConfig]:
    """Check final-stage metadata without requiring upstream run directories.

    Borrow shared readers/validators deliberately, as the trading module does.
    Evaluation readers cannot be called directly: their stage/year/summary
    contracts differ from the final trading run being explained here.
    """
    # 1. Recover self-contained intent and validate the inherited model contract.
    settings = modelling._read_model_json(directory / "settings.json")
    required = (
        "schema_version", "run_id", "stage", "created_at", "label", "region",
        "validation_directory", "fitting_start", "origin_rule", "origins", "task",
        "feature_config", "predictor_columns", "source_versions", "evaluation_id",
        "tuning_reference", "parameters", "battery", "policy",
    )
    modelling._require_fields(settings, required, "final trading settings")
    if type(settings["schema_version"]) is not int or settings["schema_version"] != 1:
        raise ValueError("Unsupported final trading schema_version.")
    if settings["run_id"] != directory.name or settings["stage"] != "final_2025":
        raise ValueError("Final trading metadata contradicts its run directory.")
    modelling._utc_metadata(settings["created_at"], "settings.created_at")
    if settings["label"] is not None:
        modelling._model_text(settings["label"], "label")
    modelling.validate_ingestion_inputs(modelling._year_months(2025), settings["region"])
    if settings["origin_rule"] != "explicit" or settings["task"] != modelling._TASK:
        raise ValueError("Unsupported final trading origin rule or forecasting task.")
    if not isinstance(settings["origins"], list):
        raise ValueError("Final trading origins must be an expanded list.")
    dates = _origins(settings["origins"])
    if modelling._market_midnight(settings["fitting_start"], "fitting_start") >= dates[0]:
        raise ValueError("fitting_start must precede the first parent origin.")
    feature_values = modelling._model_mapping(settings["feature_config"], "feature_config")
    if set(feature_values) != {field.name for field in fields(modelling.FeatureConfig)}:
        raise ValueError("Parent feature_config must contain all resolved fields.")
    config = modelling.feature_config_from_mapping(feature_values)
    if settings["predictor_columns"] != list(config.predictor_columns()):
        raise ValueError("Parent predictor order contradicts feature_config.")
    parameters = modelling._resolved_parameters(settings["parameters"])
    if modelling._json_signature(parameters) != modelling._json_signature(settings["parameters"]):
        raise ValueError("Parent estimator parameters must be fully resolved.")
    modelling._model_run_id(settings["evaluation_id"])
    reference = modelling._model_mapping(settings["tuning_reference"], "tuning_reference")
    if set(reference) != {"run_id", "candidate_id"}:
        raise ValueError("Invalid parent tuning reference.")
    modelling._model_run_id(reference["run_id"])
    if not re.fullmatch(r"0|[1-9][0-9]*", modelling._model_text(reference["candidate_id"], "candidate_id")):
        raise ValueError("Invalid parent candidate_id.")
    for name in ("battery", "policy"):
        modelling._model_mapping(settings[name], name)
    modelling._check_source_metadata(
        settings["source_versions"], years=(2022, 2023, 2024, 2025),
        region=settings["region"], project_root=root,
    )

    # 2. A parent summary must belong to that same completed execution. Financial
    # coverage may be zero; it is independent of the diagnostic price population.
    summary = modelling._read_model_json(directory / "summary.json")
    modelling._require_fields(summary, (
        "schema_version", "run_id", "completed_at", "evaluation_id", "tuning_reference",
        "comparison_status", "n_origins_requested", "n_origins_eligible", "n_origins_excluded",
        "total_realised_margin_aud", "hgb_minus_baseline_aud", "hgb_minus_heuristic_aud",
    ), "final trading summary")
    if type(summary["schema_version"]) is not int or summary["schema_version"] != 1:
        raise ValueError("Unsupported parent summary schema_version.")
    for name in ("run_id", "evaluation_id", "tuning_reference"):
        if summary[name] != settings[name]:
            raise ValueError(f"Parent summary disagrees with settings: {name}.")
    modelling._utc_metadata(summary["completed_at"], "summary.completed_at")
    counts = [summary[name] for name in (
        "n_origins_requested", "n_origins_eligible", "n_origins_excluded",
    )]
    if any(type(value) is not int or value < 0 for value in counts):
        raise ValueError("Parent summary coverage must use nonnegative integer counts.")
    requested, eligible, excluded = counts
    if requested != len(dates) or eligible + excluded != requested:
        raise ValueError("Parent summary coverage contradicts its origins.")
    expected_status = "compared" if eligible else "no_eligible_days"
    if summary["comparison_status"] != expected_status:
        raise ValueError("Parent comparison status contradicts coverage.")
    totals = modelling._model_mapping(summary["total_realised_margin_aud"], "parent margins")
    if set(totals) != {"hgb", "baseline", "heuristic"}:
        raise ValueError("Parent margin totals require all three trading strategies.")
    financial = list(totals.values()) + [summary["hgb_minus_baseline_aud"], summary["hgb_minus_heuristic_aud"]]
    if eligible:
        if any(isinstance(value, bool) or not isinstance(value, (int, float)) or not np.isfinite(value) for value in financial):
            raise ValueError("Parent compared margins must be finite numbers.")
        if not np.isclose(totals["hgb"] - totals["baseline"], financial[-2], rtol=_RTOL, atol=_ATOL) or not np.isclose(
            totals["hgb"] - totals["heuristic"], financial[-1], rtol=_RTOL, atol=_ATOL,
        ):
            raise ValueError("Parent margin differences contradict strategy totals.")
    elif any(value is not None for value in financial):
        raise ValueError("Unavailable parent comparison margins must be null.")
    return settings, config


def load_recorded_diagnostic_inputs(
    *, project_root: Path, trading_run_id: str,
    model_runs_directory: str | Path = "model_runs",
) -> dict[str, object]:
    """Read the final run's recorded sources/settings/forecasts without writes.

    Return parent_settings, observations, saved_predictions, feature_config,
    parameters, fitting_start, allowed_origins and source_versions. Recorded
    files must still exist; never substitute current versions or reopen tuning.
    The loader validates all parent forecasts. Requested actuals are compared
    with recorded outcomes by the batch/daily preflight before fitting.
    """
    # 1. Establish one explicit parent; validate metadata before reading payloads.
    root = Path(project_root).resolve()
    runs = modelling._model_directory(model_runs_directory, root, "model_runs_directory")
    directory = runs / "final_2025" / modelling._model_run_id(trading_run_id)
    settings, config = _check_parent(directory, root)

    # 2. Each inherited path carries its own validation root. Check provenance
    # directly rather than using read_current_version or the final-run loader.
    selected = []
    for record in settings["source_versions"]:
        dataset = modelling._metadata_path(record["dataset_path"], root).resolve()
        item = (record["partition_id"], record["version"], dataset)
        modelling._check_recorded_provenance(
            item, region=settings["region"], validation_directory=dataset.parents[4],
        )
        selected.append(item)
    data, _ = modelling._read_selected_datasets(
        selected, region=settings["region"], project_root=root,
        validation_directory=modelling._metadata_path(settings["validation_directory"], root),
    )
    observations = modelling.prepare_model_observations(data)

    # 3. Reuse the engine's observed-target forecast validator. Final-run is_scored
    # has that meaning; evaluation's complete-day comparison flag would not.
    dates = _origins(settings["origins"])
    saved = pd.read_parquet(directory / "predictions.parquet", engine="pyarrow")
    if not saved.columns.is_unique or not set(modelling._PREDICTION_COLUMNS).issubset(saved.columns):
        raise ValueError("Saved forecasts require unique columns and the engine prediction schema.")
    for column in ("predicted_rrp", "actual_rrp", "error"):
        if not pd.api.types.is_numeric_dtype(saved[column]) or pd.api.types.is_bool_dtype(saved[column]):
            raise ValueError(f"Saved {column} must be numeric, not coerced from text or booleans.")
    if not pd.api.types.is_integer_dtype(saved["step"]) or pd.api.types.is_bool_dtype(saved["step"]):
        raise ValueError("Saved forecast steps must be integers.")
    for column in ("forecast_origin", "interval_start", "settlement_date"):
        if not isinstance(saved[column].dtype, pd.DatetimeTZDtype):
            raise ValueError(f"Saved {column} must contain aware timestamps.")
        saved[column] = saved[column].dt.tz_convert(modelling.NEM_TIME)
    saved = modelling._checked_predictions({"predictions": saved}, dates, settings["region"])
    return {
        "parent_settings": settings, "observations": observations,
        "saved_predictions": saved, "feature_config": config,
        "parameters": dict(settings["parameters"]),
        "fitting_start": modelling._market_midnight(settings["fitting_start"], "fitting_start"),
        "allowed_origins": dates,
        "source_versions": [dict(record) for record in settings["source_versions"]],
    }


def _day_actuals(inputs: Mapping[str, object], origin: pd.Timestamp) -> tuple[pd.DataFrame, pd.Series, pd.Series]:
    """Align recorded outcomes and predecessors; reject drift before any fit."""
    saved = inputs["saved_predictions"]
    day = saved.loc[saved["forecast_origin"].eq(origin)].sort_values("step").reset_index(drop=True)
    ends = pd.date_range(origin + _FIVE_MINUTES, periods=_STEPS, freq="5min")
    if len(day) != _STEPS or not pd.DatetimeIndex(day["settlement_date"]).equals(ends):
        raise ValueError("Saved predictions must contain the exact 288 ordered target endings.")
    observations = inputs["observations"]
    series = observations.set_index("settlement_date")["rrp"]
    if not series.index.is_unique:
        raise ValueError("Recorded observations contain duplicate settlement dates.")
    actual = series.reindex(ends)
    previous = series.reindex(ends - _FIVE_MINUTES)
    values = actual.to_numpy(dtype=float, na_value=np.nan)
    original = day["actual_rrp"].to_numpy(dtype=float, na_value=np.nan)
    present = ends.isin(series.index)
    if not np.array_equal(present, day["actual_row_present"].to_numpy(dtype=bool)) or not np.allclose(
        values, original, rtol=_RTOL, atol=_ATOL, equal_nan=True,
    ):
        raise ValueError("Recorded observations disagree with the parent's saved actual prices/availability.")
    if np.isinf(values).any() or np.isinf(previous.to_numpy(dtype=float, na_value=np.nan)).any():
        raise ValueError("Actual price inputs must be finite or null.")
    return day, actual, previous


class _PredictionFeatureRecorder:
    """Copy exact prediction inputs while delegating to the unchanged estimator."""

    def __init__(self, model: object) -> None:
        """Retain the original estimator and start an empty per-rollout recorder."""
        self.model = model
        self.rows: list[pd.DataFrame] = []

    def predict(self, X: pd.DataFrame) -> np.ndarray:
        """Retain X before delegation so subsequent state changes cannot alter it."""
        self.rows.append(X.copy(deep=True))
        return self.model.predict(X)


def _capture_actual_fed(
    forecaster: modelling.FittedForecaster, history: pd.DataFrame, actual: pd.Series,
) -> pd.DataFrame:
    """Predict first, then reveal actuals into an isolated diagnostic price buffer."""
    # 1. Shared initialization freezes profiles, demand and calendar conventions.
    state = modelling.initialize_forecast_state(history, forecaster)
    ends = pd.DatetimeIndex(state.future_calendar["settlement_date"])
    if not actual.index.equals(ends):
        raise ValueError("Actual-fed prices must match the ordered target endings.")
    rows = []
    # 2. Only target timestamps advance here; the estimator remains the midnight fit.
    for target, value in zip(ends, actual.to_numpy(dtype=float, na_value=np.nan)):
        X = modelling.construct_prediction_features(state, target)
        prediction = np.asarray(forecaster.model.predict(X), dtype=float)
        if prediction.shape != (1,) or not np.isfinite(prediction[0]):
            raise ValueError("Actual-fed prediction must be one finite price.")
        rows.append({
            "settlement_date": target, "actual_fed_rrp": float(prediction[0]),
            "actual_fed_information_cutoff": target - _FIVE_MINUTES,
        })
        # The production append method accepts finite predictions only. This
        # diagnostic update intentionally permits NaN actuals without skipping slots.
        state.prices.append(float(value))
    return pd.DataFrame(rows)


def _captured_features(recorder: _PredictionFeatureRecorder, ends: pd.DatetimeIndex) -> pd.DataFrame:
    """Retain categorical columns and attach target identities outside model X."""
    if len(recorder.rows) != _STEPS:
        raise ValueError("Expected exactly 288 captured feature rows per mode.")
    X = pd.concat(recorder.rows, ignore_index=True)
    if len(X) != _STEPS:
        raise ValueError("Each prediction call must contain exactly one feature row.")
    X.index = ends.copy()
    return X


def _verify_reconstruction(recursive: pd.DataFrame, saved: pd.DataFrame) -> float:
    """Require identical identities and fixed-tolerance agreement with original prices."""
    identities = ["forecast_origin", "region", "settlement_date", "interval_start", "step"]
    if len(recursive) != _STEPS or not recursive[identities].reset_index(drop=True).equals(
        saved[identities].reset_index(drop=True),
    ):
        # pandas string/object representations may differ without changing values.
        # Compare column values next, still requiring exact temporal/key agreement.
        if len(recursive) != _STEPS or any(
            not np.array_equal(recursive[name].to_numpy(), saved[name].to_numpy()) for name in identities
        ):
            raise ValueError("Reconstructed target identities disagree with the saved forecast.")
    original = saved["predicted_rrp"].to_numpy(dtype=float)
    reconstructed = recursive["recursive_rrp"].to_numpy(dtype=float)
    if not np.isfinite(original).all() or not np.isfinite(reconstructed).all():
        raise ValueError("Saved/reconstructed recursive prices must all be finite.")
    difference = np.abs(reconstructed - original)
    if not np.all(difference <= _ATOL + _RTOL * np.abs(original)):
        raise ValueError(
            f"Recursive reconstruction disagrees with saved forecasts; max absolute difference "
            f"{difference.max():.12g} AUD/MWh (rtol={_RTOL}, atol={_ATOL})."
        )
    return float(difference.max())


def _importance(
    forecaster: modelling.FittedForecaster, features: Mapping[str, pd.DataFrame],
    predictions: pd.DataFrame, *, n_repeats: int, random_state: int,
) -> pd.DataFrame:
    """Explain fixed feature tables on common targets, including unavailable days."""
    # 1. Use identical target positions for both modes, never drop rows by X nulls.
    mask = predictions["is_pfi_scored"].to_numpy(dtype=bool)
    positions = np.flatnonzero(mask)
    y = predictions.loc[mask, "actual_rrp"].to_numpy(dtype=float)
    ends = pd.DatetimeIndex(predictions["settlement_date"])
    rows = []
    for mode in _MODES:
        full_X = features[mode]
        if not full_X.index.equals(ends) or list(full_X.columns) != list(forecaster.feature_config.predictor_columns()):
            raise ValueError("Importance feature rows/order disagree with captured targets/configuration.")
        X = full_X.iloc[positions].copy(deep=True)
        # 2. No targets is an expected unavailable diagnostic, not perfect error.
        original_mae, result = np.nan, None
        if len(y):
            original_mae = float(np.abs(predictions.loc[mask, f"{mode}_rrp"].to_numpy() - y).mean())
            result = permutation_importance(
                forecaster.model, X, y, scoring="neg_mean_absolute_error",
                n_repeats=int(n_repeats), random_state=int(random_state), n_jobs=1,
            )
        # 3. Spread describes these same inputs. Category codes have no numeric SD.
        for index, feature in enumerate(X.columns):
            values = X[feature]
            numeric = bool(pd.api.types.is_numeric_dtype(values.dtype))
            observed = int(values.notna().sum())
            rows.append({
                "forecast_origin": forecaster.origin, "mode": mode, "feature": feature,
                "importance_status": "calculated" if len(y) else "no_observed_targets",
                "importance_explanation": None if len(y) else "No observed target prices permit importance calculation.",
                "n_scored": len(y), "n_repeats": int(n_repeats), "random_state": int(random_state),
                "original_mae_aud_per_mwh": original_mae,
                "mean_mae_increase_aud_per_mwh": float(result.importances_mean[index]) if result is not None else np.nan,
                "std_mae_increase_aud_per_mwh": float(result.importances_std[index]) if result is not None else np.nan,
                "input_is_numeric": numeric, "input_nonmissing_count": observed,
                "input_missing_count": int(values.isna().sum()),
                "input_std": float(values.std(ddof=1)) if numeric and observed >= 2 else np.nan,
                "constant_on_scored_rows": bool(values.nunique(dropna=False) <= 1) if len(y) else pd.NA,
            })
    return pd.DataFrame(rows).astype({
        "mode": "string", "feature": "string", "importance_status": "string",
        "importance_explanation": "string", "constant_on_scored_rows": "boolean",
    })


def _daily_metrics(day: pd.DataFrame) -> dict[str, object]:
    """Score all three methods on identical available intervals, preserving coverage."""
    mask = day["is_benchmark_scored"]
    row = {
        "forecast_origin": day["forecast_origin"].iloc[0], "n_expected": len(day),
        "n_missing_actual": int(day["actual_rrp"].isna().sum()),
        "n_missing_previous_actual": int(day["previous_actual_rrp"].isna().sum()),
        "n_pfi_scored": int(day["is_pfi_scored"].sum()), "n_benchmark_scored": int(mask.sum()),
        "metrics_status": "calculated" if mask.any() else "no_common_targets",
        "importance_status": "calculated" if day["is_pfi_scored"].any() else "no_observed_targets",
    }
    for method in _METHODS:
        errors = day.loc[mask, f"{method}_error"].to_numpy(dtype=float)
        row[f"{method}_mae_aud_per_mwh"] = float(np.abs(errors).mean()) if len(errors) else np.nan
        row[f"{method}_rmse_aud_per_mwh"] = float(np.sqrt(np.square(errors).mean())) if len(errors) else np.nan
    return row


def diagnose_operating_day(
    inputs: Mapping[str, object], origin: str | pd.Timestamp, *,
    n_repeats: int = 10, random_state: int = 42,
) -> dict[str, pd.DataFrame]:
    """Fit once and return predictions, daily_metrics and importance without writes.

    Both HGB modes share the same midnight-fitted estimator and feature contract.
    Estimator/full X stay local. Missing outcomes produce unavailable diagnostics;
    source/fitting/prediction/reconstruction failures propagate with origin context.
    """
    started = perf_counter()
    _validate_permutation(n_repeats, random_state)
    date = _origins((origin,))[0]
    if date not in inputs["allowed_origins"]:
        raise ValueError("Choose a diagnostic origin present in the parent trading run.")
    try:
        # 1. Confirm target outcomes still match recorded evidence before fitting.
        saved, actual, previous = _day_actuals(inputs, date)
        history = modelling.get_history_at_origin(inputs["observations"], date)
        forecaster, fit = modelling.run_daily_fit(
            history, origin=date, fitting_start=inputs["fitting_start"],
            feature_config=inputs["feature_config"], model_params=dict(inputs["parameters"]),
            retain_details=False, verbose=False,
        )

        # 2. Capture production recursion, then gate all further interpretation on
        # numerical agreement with the original saved midnight forecast.
        phase = perf_counter()
        recursive_recorder = _PredictionFeatureRecorder(forecaster.model)
        recursive = modelling.forecast_operating_day(
            replace(forecaster, model=recursive_recorder), history,
        ).rename(columns={"predicted_rrp": "recursive_rrp"})
        recursive_seconds = perf_counter() - phase
        difference = _verify_reconstruction(recursive, saved)

        # 3. A separate state reveals prices only AFTER each actual-fed prediction.
        phase = perf_counter()
        actual_recorder = _PredictionFeatureRecorder(forecaster.model)
        actual_fed = _capture_actual_fed(replace(forecaster, model=actual_recorder), history, actual)
        actual_seconds = perf_counter() - phase
        day = recursive.merge(actual_fed, on="settlement_date", validate="one_to_one")
        day["actual_rrp"] = actual.to_numpy(dtype=float, na_value=np.nan)
        day["actual_row_present"] = saved["actual_row_present"].to_numpy(dtype=bool)
        day["previous_actual_rrp"] = previous.to_numpy(dtype=float, na_value=np.nan)
        for method in _METHODS:
            day[f"{method}_error"] = day[f"{method}_rrp"] - day["actual_rrp"]
        day["is_pfi_scored"] = np.isfinite(day[["actual_rrp", "recursive_rrp", "actual_fed_rrp"]]).all(axis=1)
        day["is_benchmark_scored"] = day["is_pfi_scored"] & np.isfinite(day["previous_actual_rrp"])
        day["region"] = day["region"].astype("string")
        ends = pd.DatetimeIndex(day["settlement_date"])
        features = {
            "recursive": _captured_features(recursive_recorder, ends),
            "actual_fed": _captured_features(actual_recorder, ends),
        }
        pd.testing.assert_frame_equal(features["recursive"].iloc[[0]], features["actual_fed"].iloc[[0]])
        if not np.isclose(day["recursive_rrp"].iloc[0], day["actual_fed_rrp"].iloc[0], rtol=_RTOL, atol=_ATOL):
            raise ValueError("First predictions disagree despite identical starting inputs.")
        for mode, X in features.items():
            if not np.allclose(forecaster.model.predict(X), day[f"{mode}_rrp"], rtol=_RTOL, atol=_ATOL):
                raise ValueError("Batch prediction on retained X disagrees with sequential predictions.")

        # 4. Explain fixed tables, not a recursively propagated shuffle. Only small
        # results leave this function, allowing daily models/X to be released.
        phase = perf_counter()
        importance = _importance(
            forecaster, features, day, n_repeats=n_repeats, random_state=random_state,
        )
        importance_seconds = perf_counter() - phase
        metrics = _daily_metrics(day)
        metrics.update(
            reconstruction_matched=True, reconstruction_n_compared=_STEPS,
            reconstruction_max_abs_difference_aud_per_mwh=difference,
            estimator_fit_seconds=fit["timings"]["estimator_fit_seconds"],
            daily_fit_total_seconds=fit["timings"]["daily_fit_total_seconds"],
            recursive_rollout_seconds=recursive_seconds, actual_fed_rollout_seconds=actual_seconds,
            importance_seconds=importance_seconds, daily_total_seconds=perf_counter() - started,
        )
        metrics_table = pd.DataFrame([metrics]).astype({"metrics_status": "string", "importance_status": "string"})
        return {"predictions": day, "daily_metrics": metrics_table, "importance": importance}
    except Exception as error:
        error.add_note(f"While diagnosing operating day {date.isoformat()}.")
        raise


def _diagnostic_settings(
    inputs: Mapping[str, object], dates: tuple[pd.Timestamp, ...],
    *, run_id: str, n_repeats: int, random_state: int,
) -> dict[str, object]:
    """Record inherited experiment identity and this execution's effective settings."""
    parent = inputs["parent_settings"]
    settings = {name: parent[name] for name in (
        "evaluation_id", "tuning_reference", "label", "region", "fitting_start",
        "feature_config", "predictor_columns", "parameters", "source_versions",
    )}
    settings.update(
        schema_version=1, run_id=run_id, stage=_STAGE, created_at=modelling._utc_now(),
        parent_trading_run_id=parent["run_id"], origins=[date.isoformat() for date in dates],
        permutation={"n_repeats": int(n_repeats), "random_state": int(random_state)},
        reconstruction_tolerance={"rtol": _RTOL, "atol": _ATOL},
        software_versions={
            "python": platform.python_version(), "numpy": np.__version__, "pandas": pd.__version__,
            "scikit_learn": sklearn.__version__, "pyarrow": pyarrow.__version__,
        },
    )
    return modelling._json_value(settings)


def _write_table(path: Path, table: pd.DataFrame) -> None:
    """Publish a complete new Parquet file without exposing partially written bytes."""
    write_bytes_atomic(path, table.to_parquet(engine="pyarrow", index=False, compression="snappy"))


def run_forecast_diagnostics(
    *, project_root: Path, trading_run_id: str, origins: Sequence[str | pd.Timestamp],
    model_runs_directory: str | Path = "model_runs",
    n_repeats: int = 10, random_state: int = 42,
) -> dict[str, object]:
    """Diagnose explicit origins and publish a new separate five-artifact run.

    Return run_id, run_directory, artifact_paths, settings, predictions,
    daily_metrics, importance and summary. Compact results accumulate in memory;
    calculation failures leave settings only, not recovered daily checkpoints.
    Preserve earlier published files and propagate errors without retry/rollback.
    No YAML reads, logging configuration or changes to the parent execution occur.
    """
    started = perf_counter()
    # 1. Reject request/source problems before allocating any diagnostic output.
    dates = _origins(origins)
    _validate_permutation(n_repeats, random_state)
    inputs = load_recorded_diagnostic_inputs(
        project_root=project_root, trading_run_id=trading_run_id,
        model_runs_directory=model_runs_directory,
    )
    if any(date not in inputs["allowed_origins"] for date in dates):
        raise ValueError("All diagnostic origins must be present in the parent trading run.")
    for date in dates:
        _day_actuals(inputs, date)

    # 2. Record intent before fitting; this file alone does not claim completion.
    root = Path(project_root).resolve()
    runs = modelling._model_directory(model_runs_directory, root, "model_runs_directory")
    run_id, directory = modelling._new_model_run(runs, _STAGE)
    paths = {
        "settings": directory / "settings.json", "predictions": directory / "predictions.parquet",
        "daily_metrics": directory / "daily-metrics.parquet", "importance": directory / "importance.parquet",
        "summary": directory / "summary.json",
    }
    settings = _diagnostic_settings(inputs, dates, run_id=run_id, n_repeats=n_repeats, random_state=random_state)
    write_json_atomic(paths["settings"], settings)
    logger.info(
        "Forecast diagnostics started | run_id=%s | parent_trading_run_id=%s | days=%s | "
        "first_origin=%s | last_origin=%s | n_repeats=%s | shuffle_seed=%s",
        run_id, trading_run_id, len(dates), dates[0], dates[-1], n_repeats, random_state,
    )

    # 3. Orchestrate daily work only; helpers own fitting, state and validation.
    results = []
    for date in dates:
        result = diagnose_operating_day(inputs, date, n_repeats=n_repeats, random_state=random_state)
        results.append(result)
        metrics = result["daily_metrics"].iloc[0]
        logger.info(
            "Forecast diagnostics day complete | simulated_origin=%s | pfi_scored=%s/288 | "
            "benchmark_scored=%s/288 | fit_seconds=%.3f | recursive_seconds=%.3f | "
            "actual_fed_seconds=%.3f | importance_seconds=%.3f | daily_seconds=%.3f",
            date, metrics["n_pfi_scored"], metrics["n_benchmark_scored"], metrics["daily_fit_total_seconds"],
            metrics["recursive_rollout_seconds"], metrics["actual_fed_rollout_seconds"],
            metrics["importance_seconds"], metrics["daily_total_seconds"],
        )

    # 4. Publish combined evidence in contract order. If a later write fails,
    # earlier complete files survive; the absent summary signals no completion.
    tables = {name: pd.concat([result[name] for result in results], ignore_index=True)
              for name in ("predictions", "daily_metrics", "importance")}
    for name, table in tables.items():
        _write_table(paths[name], table)
        logger.info("Forecast diagnostics artifact published | run_id=%s | path=%s", run_id, paths[name])

    # 5. Coverage may be zero despite successful execution. Write summary LAST;
    # source time excludes this final write and the caller's logging finalization.
    metrics = tables["daily_metrics"]
    summary = {
        "schema_version": 1, "run_id": run_id, "stage": _STAGE,
        "parent_trading_run_id": settings["parent_trading_run_id"], "status": "completed",
        "completed_at": modelling._utc_now(), "n_requested_days": len(dates), "n_completed_days": len(metrics),
        "n_days_with_metrics": int(metrics["metrics_status"].eq("calculated").sum()),
        "n_days_with_importance": int(metrics["importance_status"].eq("calculated").sum()),
        "n_prediction_rows": len(tables["predictions"]), "n_pfi_scored": int(metrics["n_pfi_scored"].sum()),
        "n_benchmark_scored": int(metrics["n_benchmark_scored"].sum()),
        "total_elapsed_seconds": perf_counter() - started,
    }
    write_json_atomic(paths["summary"], summary)
    logger.info("Forecast diagnostics completed | run_id=%s | total_elapsed_seconds=%.3f", run_id, summary["total_elapsed_seconds"])
    return {"run_id": run_id, "run_directory": directory, "artifact_paths": paths,
            "settings": settings, **tables, "summary": summary}
