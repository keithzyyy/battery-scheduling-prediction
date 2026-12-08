"""Small independent observations and temporary recorded diagnostic executions."""

import calendar
from copy import deepcopy
from dataclasses import asdict
import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
import requests
from sklearn.base import BaseEstimator, RegressorMixin
from sklearn.ensemble import HistGradientBoostingRegressor
from threadpoolctl import threadpool_limits

from src import model_development as modelling


class LagIncrementPredictor(RegressorMixin, BaseEstimator):
    """Make prediction feedback observable without fitting another real model."""

    def __init__(self):
        """Record independent input snapshots for temporal-order assertions."""
        self.seen = []

    def fit(self, X, y):
        """Provide the estimator interface needed by ordinary permutation scoring."""
        return self

    def predict(self, X):
        """Add one to the preceding price, with an explicit fallback for NaN."""
        self.seen.append(X.copy(deep=True))
        return np.nan_to_num(X["rrp_lag_1"].to_numpy(dtype=float), nan=0.) + 1.


@pytest.fixture(autouse=True)
def local_only_checks(monkeypatch):
    """Block live HTTP and bound native threads for tiny real-model fixtures."""
    def blocked(*args, **kwargs):
        """Fail before an unintended live connection can be attempted."""
        pytest.fail("Forecast diagnostic tests must not access live HTTP.")
    monkeypatch.setattr(requests.sessions.Session, "request", blocked)
    with threadpool_limits(limits=1):
        yield


@pytest.fixture
def small_config():
    """Select one categorical calendar input and one numeric price lag."""
    return modelling.FeatureConfig(
        calendar_features=("hour",), calendar_interactions=(), price_lags=(1,),
        price_statistics=(), demand_lags_days=(), price_conditions=(),
        calendar_profile_keys=None,
    )


@pytest.fixture
def parameters():
    """Resolve small fixed-seed estimator settings independently of source readers."""
    return HistGradientBoostingRegressor(
        random_state=42, early_stopping=False, warm_start=False,
        categorical_features="from_dtype", max_iter=2, max_leaf_nodes=3,
        min_samples_leaf=5,
    ).get_params(deep=False)


@pytest.fixture
def diagnostic_case(small_config, parameters):
    """Arrange three context days and three outcome days with analytical forecasts."""
    origin = pd.Timestamp("2025-01-03 00:00+10:00")
    ends = pd.date_range(origin - pd.Timedelta(days=3) + pd.Timedelta(minutes=5), periods=1728, freq="5min")
    prices = np.full(len(ends), 10.)
    prices[864:] = 20. + np.arange(864) % 10
    observations = pd.DataFrame({
        "region": "VIC1", "settlement_date": ends,
        "interval_start": ends - pd.Timedelta(minutes=5),
        "rrp": prices, "total_demand": 1000. + np.arange(len(ends)),
    })
    origins = tuple(origin + pd.Timedelta(days=i) for i in range(3))
    saved = []
    lookup = observations.set_index("settlement_date")["rrp"]
    for date in origins:
        targets = pd.date_range(date + pd.Timedelta(minutes=5), periods=288, freq="5min")
        actuals = lookup.reindex(targets).to_numpy()
        predictions = lookup.loc[date] + np.arange(1., 289.)
        saved.append(pd.DataFrame({
            "region": "VIC1", "forecast_origin": date, "step": np.arange(1, 289),
            "interval_start": targets - pd.Timedelta(minutes=5), "settlement_date": targets,
            "predicted_rrp": predictions, "actual_rrp": actuals,
            "actual_row_present": True, "is_scored": True, "error": predictions - actuals,
        }))
    parent = {
        "run_id": "a" * 32, "evaluation_id": "b" * 32,
        "tuning_reference": {"run_id": "c" * 32, "candidate_id": "3"},
        "label": "synthetic", "region": "VIC1", "fitting_start": "2024-12-31T00:00:00+10:00",
        "feature_config": asdict(small_config), "predictor_columns": list(small_config.predictor_columns()),
        "parameters": parameters, "source_versions": [],
    }
    inputs = {
        "parent_settings": parent, "observations": observations,
        "saved_predictions": pd.concat(saved, ignore_index=True), "feature_config": small_config,
        "parameters": parameters, "fitting_start": pd.Timestamp(parent["fitting_start"]),
        "allowed_origins": origins, "source_versions": [],
    }
    return SimpleNamespace(origin=origin, origins=origins, inputs=inputs)


@pytest.fixture
def controlled_fit(monkeypatch):
    """Replace fitting only; keep real history gating, features and both rollouts."""
    fits = []

    def fit(history, *, origin, fitting_start, feature_config, model_params, **kwargs):
        """Snapshot the exact fitting population and return a transparent predictor."""
        model = LagIncrementPredictor()
        fits.append(SimpleNamespace(
            history=history.copy(deep=True), origin=origin,
            parameters=deepcopy(model_params), model=model,
        ))
        return modelling.FittedForecaster(model, feature_config, origin, 0.), {
            "timings": {"estimator_fit_seconds": 0., "daily_fit_total_seconds": 0.},
        }

    monkeypatch.setattr(modelling, "run_daily_fit", fit)
    return fits


@pytest.fixture
def compact_day_factory():
    """Supply independently arranged daily tables for testing orchestration alone."""
    def make(inputs, origin, **kwargs):
        """Build valid small result tables without fitting or using source scorers."""
        saved = inputs["saved_predictions"]
        day = saved.loc[saved["forecast_origin"].eq(origin)].copy().reset_index(drop=True)
        day = day.rename(columns={"predicted_rrp": "recursive_rrp"}).drop(columns=["is_scored", "error"])
        ends = pd.DatetimeIndex(day["settlement_date"])
        lookup = inputs["observations"].set_index("settlement_date")["rrp"]
        day["actual_fed_rrp"] = day["recursive_rrp"]
        day["actual_fed_information_cutoff"] = ends - pd.Timedelta(minutes=5)
        day["previous_actual_rrp"] = lookup.reindex(ends - pd.Timedelta(minutes=5)).to_numpy()
        for method in ("recursive", "actual_fed", "previous_actual"):
            day[f"{method}_error"] = day[f"{method}_rrp"] - day["actual_rrp"]
        day["is_pfi_scored"] = day["actual_rrp"].notna()
        day["is_benchmark_scored"] = day["is_pfi_scored"] & day["previous_actual_rrp"].notna()
        n_pfi, n_common = int(day["is_pfi_scored"].sum()), int(day["is_benchmark_scored"].sum())
        metrics = {
            "forecast_origin": origin, "n_expected": 288,
            "n_missing_actual": int(day["actual_rrp"].isna().sum()),
            "n_missing_previous_actual": int(day["previous_actual_rrp"].isna().sum()),
            "n_pfi_scored": n_pfi, "n_benchmark_scored": n_common,
            "metrics_status": "calculated" if n_common else "no_common_targets",
            "importance_status": "calculated" if n_pfi else "no_observed_targets",
            "reconstruction_matched": True, "reconstruction_n_compared": 288,
            "reconstruction_max_abs_difference_aud_per_mwh": 0.,
        }
        for method in ("recursive", "actual_fed", "previous_actual"):
            errors = day.loc[day["is_benchmark_scored"], f"{method}_error"].to_numpy()
            metrics[f"{method}_mae_aud_per_mwh"] = float(np.abs(errors).mean()) if n_common else np.nan
            metrics[f"{method}_rmse_aud_per_mwh"] = float(np.sqrt(np.square(errors).mean())) if n_common else np.nan
        for name in ("estimator_fit_seconds", "daily_fit_total_seconds", "recursive_rollout_seconds",
                     "actual_fed_rollout_seconds", "importance_seconds", "daily_total_seconds"):
            metrics[name] = .1
        rows = []
        for mode in ("recursive", "actual_fed"):
            for feature in inputs["feature_config"].predictor_columns():
                numeric = feature == "rrp_lag_1"
                rows.append({
                    "forecast_origin": origin, "mode": mode, "feature": feature,
                    "importance_status": metrics["importance_status"],
                    "importance_explanation": None if n_pfi else "No observed target prices.",
                    "n_scored": n_pfi, "n_repeats": kwargs.get("n_repeats", 10),
                    "random_state": kwargs.get("random_state", 42),
                    "original_mae_aud_per_mwh": float(np.abs(day.loc[day["is_pfi_scored"], f"{mode}_error"]).mean()) if n_pfi else np.nan,
                    "mean_mae_increase_aud_per_mwh": 0. if n_pfi else np.nan,
                    "std_mae_increase_aud_per_mwh": 0. if n_pfi else np.nan,
                    "input_is_numeric": numeric, "input_nonmissing_count": n_pfi, "input_missing_count": 0,
                    "input_std": 0. if numeric and n_pfi > 1 else np.nan,
                    "constant_on_scored_rows": True if n_pfi else pd.NA,
                })
        importance = pd.DataFrame(rows).astype({
            "mode": "string", "feature": "string", "importance_status": "string",
            "importance_explanation": "string", "constant_on_scored_rows": "boolean",
        })
        return {"predictions": day, "daily_metrics": pd.DataFrame([metrics]), "importance": importance}

    return make


@pytest.fixture
def parent_factory(tmp_path, small_config, parameters):
    """Create recorded publications and final metadata without production writers."""
    def make(*, full=False):
        """Use complete four-year data once; sparse files suffice for early failures."""
        root = tmp_path / "project"
        root.mkdir()
        sources, publications = [], {}
        for year in range(2022, 2026):
            for number in range(1, 13):
                month = f"{year}-{number:02}"
                partition = month + "-VIC1"
                validation = tmp_path / "external_history" if year < 2024 else root / "validation"
                relative = Path("datasets") / partition / "versions" / "V1"
                directory = validation / relative
                directory.mkdir(parents=True)
                count = calendar.monthrange(year, number)[1] * 288 if full else 1
                ends = pd.date_range(f"{month}-01 00:05+10:00", periods=count, freq="5min")
                frame = pd.DataFrame({"region": "VIC1", "settlement_date": ends,
                                      "rrp": 40. + np.arange(count) % 13,
                                      "total_demand": 1000., "period_type": "TRADE"})
                dataset = directory / "dataset.parquet"
                frame.to_parquet(dataset, index=False)
                provenance = {
                    "schema_version": 1, "validation_id": "V1", "month": month, "region": "VIC1",
                    "created_at": "2026-01-03T00:00:00+00:00", "rules_version": "1",
                    "market_timezone": "UTC+10", "interval_minutes": 5, "interval_label": "end",
                    "directory": relative.as_posix(), "dataset_path": (relative / "dataset.parquet").as_posix(),
                    "provenance_path": (relative / "provenance.json").as_posix(),
                    "report_path": f"reports/V1/{partition}.json",
                    "source": {"month": month, "region": "VIC1", "run_id": "R1", "request_id": "Q1",
                               "url": "https://fixture.invalid/data.csv", "manifest_path": "raw/manifest.json",
                               "payload_path": "raw/data.csv", "retrieved_at": "2026-01-02T00:00:00+00:00",
                               "byte_count": 100},
                }
                (directory / "provenance.json").write_text(json.dumps(provenance), encoding="utf-8")
                reference = dataset.relative_to(root).as_posix() if year >= 2024 else dataset.as_posix()
                sources.append({"partition_id": partition, "version": "V1", "dataset_path": reference})
                publications[month] = SimpleNamespace(directory=directory, frame=frame, validation=validation)
        origin = pd.Timestamp("2025-01-01 00:00+10:00")
        parent_id = "a" * 32
        directory = root / "runs" / "final_2025" / parent_id
        directory.mkdir(parents=True)
        settings = {
            "schema_version": 1, "run_id": parent_id, "stage": "final_2025",
            "created_at": "2026-01-04T00:00:00+00:00", "label": "fixture", "region": "VIC1",
            "validation_directory": "validation", "fitting_start": "2022-01-01T00:00:00+10:00",
            "origin_rule": "explicit", "origins": [origin.isoformat()],
            "task": {"market_timezone": "UTC+10", "interval_minutes": 5, "horizon_steps": 288,
                     "forecast_strategy": "recursive", "refitting_policy": "expanding_daily_fresh"},
            "feature_config": asdict(small_config), "predictor_columns": list(small_config.predictor_columns()),
            "source_versions": sources, "evaluation_id": "b" * 32,
            "tuning_reference": {"run_id": "c" * 32, "candidate_id": "3"}, "parameters": parameters,
            "battery": {"capacity_mwh": 2., "max_charge_power_mw": 1., "max_discharge_power_mw": 1.,
                        "charge_efficiency": .95, "discharge_efficiency": .95, "wear_cost_per_mwh": 10.},
            "policy": {"charge_durations": [1., 2., 3.], "discharge_duration": 2., "start_step_minutes": 60,
                       "heuristic_charge_start_hour": 2, "heuristic_charge_duration": 2.,
                       "heuristic_discharge_start_hour": 18},
        }
        summary = {
            "schema_version": 1, "run_id": parent_id, "completed_at": "2026-01-05T00:00:00+00:00",
            "evaluation_id": "b" * 32, "tuning_reference": settings["tuning_reference"],
            "comparison_status": "compared", "n_origins_requested": 1,
            "n_origins_eligible": 1, "n_origins_excluded": 0,
            "total_realised_margin_aud": {"hgb": 100., "baseline": 90., "heuristic": 80.},
            "hgb_minus_baseline_aud": 10., "hgb_minus_heuristic_aud": 20.,
        }
        for name, value in (("settings.json", settings), ("summary.json", summary)):
            (directory / name).write_text(json.dumps(value, allow_nan=False), encoding="utf-8")
        targets = pd.date_range(origin + pd.Timedelta(minutes=5), periods=288, freq="5min")
        actuals = 40. + np.arange(288) % 13
        saved = pd.DataFrame({
            "region": "VIC1", "forecast_origin": origin, "step": np.arange(1, 289),
            "interval_start": targets - pd.Timedelta(minutes=5), "settlement_date": targets,
            "predicted_rrp": 50., "actual_rrp": actuals,
            "actual_row_present": True, "is_scored": True, "error": 50. - actuals,
        })
        saved.to_parquet(directory / "predictions.parquet", index=False)
        return SimpleNamespace(
            root=root, directory=directory, publications=publications, settings=settings,
            kwargs={"project_root": root, "model_runs_directory": "runs", "trading_run_id": parent_id},
        )

    return make
