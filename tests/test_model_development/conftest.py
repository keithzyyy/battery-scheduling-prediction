"""Independent engine observations, workflow boundaries and temporary publication artifacts."""

from datetime import datetime, timedelta, timezone
from copy import deepcopy
import calendar
import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
import requests
import yaml

from src.model_development import FeatureConfig


MARKET = timezone(timedelta(hours=10))
FIVE_MINUTES = timedelta(minutes=5)
ORIGIN = pd.Timestamp(datetime(2023, 1, 1, tzinfo=MARKET))
FITTING_START = pd.Timestamp(datetime(2022, 1, 1, tzinfo=MARKET))


@pytest.fixture(autouse=True)
def block_live_http(monkeypatch):
    """Reject accidental HTTP without touching a network connection."""
    def blocked(*args, **kwargs):
        """Fail immediately rather than attempting a live request."""
        pytest.fail("Live HTTP is forbidden in modelling tests.")
    monkeypatch.setattr(requests.sessions.Session, "request", blocked)


@pytest.fixture
def history_factory():
    """Construct fresh source rows using ordinary five-minute date arithmetic."""
    def make(*, first=None, periods=8, prices=None, demand=None, index=None, extra=None):
        """Build one independent source table with explicit optional measurements."""
        first = datetime(2023, 1, 1, 0, 5, tzinfo=MARKET) if first is None else pd.Timestamp(first).to_pydatetime()
        if prices is not None:
            periods = len(prices)
        ends = [first + i * FIVE_MINUTES for i in range(periods)]
        frame = pd.DataFrame({
            "region": ["VIC1"] * periods,
            "settlement_date": pd.DatetimeIndex(ends),
            "interval_start": pd.DatetimeIndex([end - FIVE_MINUTES for end in ends]),
            "rrp": np.asarray(prices if prices is not None else [20. + i for i in range(periods)], dtype=float),
            "total_demand": np.asarray(demand if demand is not None else [1000. + 3 * i for i in range(periods)], dtype=float),
        })
        if index is not None:
            frame.index = index
        for name, values in (extra or {}).items():
            frame[name] = values
        return frame
    return make


@pytest.fixture
def feature_rows_factory(history_factory):
    """Arrange source, predictors and eligibility without calling production transforms."""
    def make():
        """Return the hand-written context/target/null fitting example."""
        history = history_factory(first="2023-01-01 00:00+10:00", prices=[100, 10, np.nan, 30, 40])
        table = history.assign(hour_interval_start=[23, 0, 0, 0, 0], rrp_lag_1=[np.nan, 100, 10, np.nan, 30])
        eligibility = history[["region", "settlement_date"]].copy()
        eligibility["in_fitting_population"] = [False, True, True, True, True]
        eligibility["target_observed"] = [True, True, False, True, True]
        eligibility["selected_predictors_complete"] = [False, True, True, False, True]
        eligibility["use_for_fit"] = [False, True, False, True, True]
        return history, table, eligibility
    return make


@pytest.fixture
def minimal_config():
    """Select one calendar and one causal lag, with every other family disabled."""
    return FeatureConfig(calendar_features=("hour",), calendar_interactions=(), price_lags=(1,),
                         price_statistics=(), demand_lags_days=(), price_conditions=(), calendar_profile_keys=None)


@pytest.fixture
def model_parameters():
    """Return fresh fixed-seed, fresh-fit estimator settings."""
    return {"random_state": 42, "early_stopping": False, "warm_start": False,
            "categorical_features": "from_dtype", "max_iter": 2, "min_samples_leaf": 5}


@pytest.fixture
def fitting_case(feature_rows_factory, minimal_config, model_parameters):
    """Bundle independently arranged fitting data and its population boundaries."""
    history, table, eligibility = feature_rows_factory()
    return SimpleNamespace(history=history, table=table, eligibility=eligibility,
                           config=minimal_config, parameters=model_parameters,
                           start=ORIGIN, origin=ORIGIN + timedelta(days=1))


@pytest.fixture
def prediction_factory():
    """Arrange finite predictions and separate actual outcomes from explicit values."""
    def make(*, predicted=(50., 55., 65.), actual=(40., np.nan, 60.), origins=None, absent=()):
        """Build forecast identities and independently supplied actual outcomes."""
        if origins is None:
            origins = [ORIGIN] * len(predicted)
        counters, rows, outcomes = {}, [], []
        for i, (origin, value, price) in enumerate(zip(origins, predicted, actual)):
            step = counters.get(origin, 0) + 1
            counters[origin] = step
            end = origin + step * FIVE_MINUTES
            rows.append({"region": "VIC1", "forecast_origin": origin, "step": step,
                         "interval_start": end - FIVE_MINUTES, "settlement_date": end,
                         "predicted_rrp": float(value)})
            if i not in absent:
                outcomes.append({"region": "VIC1", "settlement_date": end, "rrp": float(price)})
        actuals = pd.DataFrame(outcomes, columns=["region", "settlement_date", "rrp"])
        actuals["rrp"] = actuals["rrp"].astype(float)
        return pd.DataFrame(rows), actuals
    return make


@pytest.fixture
def small_engine_history(history_factory):
    """Provide five operating days ending 3 January midnight, independently generated."""
    positions = np.arange(1440)
    return history_factory(first="2022-12-29 00:05+10:00",
                           prices=20 + 5 * np.sin(positions / 17) + positions % 97 / 10,
                           demand=1000 + (positions % 73) * 3)


@pytest.fixture
def small_engine_settings(model_parameters):
    """Keep real fits small while exercising every configured feature family."""
    return {"fitting_start": FITTING_START,
            "feature_config": FeatureConfig(price_lags=(1, 12, 288), price_window=4, condition_window=4),
            "model_params": model_parameters, "verbose": False}


# Workflow fixtures state persisted schemas explicitly. They do not call the
# production JSON converters, source-selection readers or scoring functions.
FEATURE_VALUES = {
    "calendar_features": ["hour"], "calendar_interactions": [],
    "price_lags": [1], "price_window": 288, "price_statistics": [],
    "demand_lags_days": [], "condition_window": 288, "price_conditions": [],
    "high_price_threshold": 1000.0, "low_price_threshold": -50.0,
    "calendar_profile_keys": None, "calendar_profile_min_observations": 1,
    "profile_statistics": ["mean", "median", "count"],
}
PARAMETERS = {
    "loss": "squared_error", "quantile": None, "learning_rate": 0.1,
    "max_iter": 2, "max_leaf_nodes": 15, "max_depth": None,
    "min_samples_leaf": 5, "l2_regularization": 0.0, "max_features": 1.0,
    "max_bins": 255, "categorical_features": "from_dtype", "monotonic_cst": None,
    "interaction_cst": None, "warm_start": False, "early_stopping": False,
    "scoring": "loss", "validation_fraction": 0.1, "n_iter_no_change": 10,
    "tol": 1e-7, "verbose": 0, "random_state": 42,
}
TASK = {"market_timezone": "UTC+10", "interval_minutes": 5, "horizon_steps": 288,
        "forecast_strategy": "recursive", "refitting_policy": "expanding_daily_fresh"}
RULE = {"metric": "mae", "aggregation": "pooled_observed_intervals", "tie_break": "candidate_order"}
METRIC_NAMES = ("n_predictions", "n_scored", "n_unavailable_actual_rows",
                "n_null_actual_rrp", "scored_fraction", "mae", "rmse")
TIMING_NAMES = ("history_selection_seconds", "feature_generation_seconds",
                "availability_reporting_seconds", "daily_fit_factory_seconds",
                "estimator_fit_seconds", "daily_fit_total_seconds", "forecast_seconds", "daily_total_seconds")


def write_json(path, value):
    """Arrange UTF-8 strict JSON independently of application writers."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, allow_nan=False), encoding="utf-8")


def read_json(path):
    """Read a fixture/result without accepting nonstandard JSON numbers."""
    def reject(token):
        raise ValueError(token)
    return json.loads(Path(path).read_text(encoding="utf-8"), parse_constant=reject)


def snapshot(directory):
    """Record existing bytes after arrangement for artifact-preservation checks."""
    return {p: p.read_bytes() for p in Path(directory).rglob("*") if p.is_file()}


def assert_preserved(before):
    """Check earlier evidence survives subsequent writes or failures."""
    for path, value in before.items():
        assert path.read_bytes() == value, str(path)


def source_records(root, years=(2022, 2023), version="V1", validation="validation"):
    """Describe explicit independent monthly source references, without file I/O."""
    return [{"partition_id": f"{year}-{month:02}-VIC1", "version": version,
             "dataset_path": f"{validation}/datasets/{year}-{month:02}-VIC1/versions/{version}/dataset.parquet"}
            for year in years for month in range(1, 13)]


@pytest.fixture
def publication_factory(tmp_path):
    """Write synthetic validation publications from their documented schema."""
    def make(month="2023-01", *, version="V1", frame=None, full=False,
             price=40., current=True, validation=None):
        validation = tmp_path / "validation" if validation is None else Path(validation)
        partition = f"{month}-VIC1"
        relative = Path("datasets") / partition / "versions" / version
        directory = validation / relative
        directory.mkdir(parents=True)
        if frame is None:
            year, number = map(int, month.split("-"))
            count = calendar.monthrange(year, number)[1] * 288 if full else 1
            # Simple arithmetic supplies an independent grid, including the
            # midnight ending that closes the month's last operating day.
            first = datetime(year, number, 1, tzinfo=MARKET)
            ends = pd.DatetimeIndex([first + (i + 1) * FIVE_MINUTES for i in range(count)])
            frame = pd.DataFrame({"region": "VIC1", "settlement_date": ends,
                                  "rrp": np.full(count, price, dtype=float),
                                  "total_demand": np.full(count, 1000., dtype=float), "period_type": "TRADE"})
        frame.to_parquet(directory / "dataset.parquet", index=False, compression="snappy")
        provenance = {
            "schema_version": 1, "validation_id": version, "month": month, "region": "VIC1",
            "created_at": "2025-01-05T00:00:00+00:00", "rules_version": "1",
            "market_timezone": "UTC+10", "interval_minutes": 5, "interval_label": "end",
            "directory": relative.as_posix(), "dataset_path": (relative / "dataset.parquet").as_posix(),
            "provenance_path": (relative / "provenance.json").as_posix(),
            "report_path": f"reports/{version}/{partition}.json",
            "source": {"month": month, "region": "VIC1", "run_id": "R1", "request_id": "Q1",
                       "url": "https://fixture.invalid/source.csv", "manifest_path": "raw/R1/manifest.json",
                       "payload_path": "raw/R1/source.csv", "retrieved_at": "2025-01-04T00:00:00+00:00",
                       "byte_count": 123},
        }
        write_json(directory / "provenance.json", provenance)
        if current:
            write_json(validation / "datasets" / partition / "current.json", {"version": version})
        return SimpleNamespace(directory=directory, dataset=directory / "dataset.parquet",
                               provenance=provenance, validation=validation, frame=frame)
    return make


@pytest.fixture
def project_factory(tmp_path):
    """Create fresh application settings without reading the working config."""
    def make():
        config = {
            "model_runs_directory": "runs", "logging": {"directory": "logs", "level": "INFO"},
            "forecast_tuning": {
                "validation_directory": "validation", "region": "VIC1", "label": "fixture",
                "fitting_start": "2022-01-01 00:00+10:00", "origins": ["2023-01-01 00:00+10:00"],
                "feature_config": deepcopy(FEATURE_VALUES),
                "model_parameters": {k: PARAMETERS[k] for k in ("random_state", "early_stopping", "warm_start", "categorical_features", "min_samples_leaf")},
                "candidates": [{"max_iter": 2, "max_leaf_nodes": 15}, {"max_iter": 2, "max_leaf_nodes": 31}],
                "selection_metric": "mae",
            },
            "forecast_evaluation": {"validation_directory": "validation", "origins": {
                "first": "2024-01-01 00:00+10:00", "last": "2024-01-02 00:00+10:00"}},
        }
        (tmp_path / "config.yml").write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
        return SimpleNamespace(root=tmp_path, config=config)
    return make


@pytest.fixture
def metadata_factory(tmp_path):
    """Arrange independently written complete or unfinished run metadata."""
    def make(*, stage="tuning", run_id="a" * 32, tuning_id="a" * 32,
             complete=True, scored=True, created="2025-02-01T00:00:00+00:00"):
        directory = tmp_path / "runs" / stage / run_id
        directory.mkdir(parents=True)
        is_tuning = stage == "tuning"
        settings = {
            "schema_version": 1, "run_id": run_id, "stage": stage, "created_at": created,
            "label": "fixture", "region": "VIC1", "validation_directory": "validation",
            "fitting_start": "2022-01-01T00:00:00+10:00",
            "origin_rule": "explicit" if is_tuning else "daily_2024",
            "origins": ["2023-01-01T00:00:00+10:00" if is_tuning else "2024-01-01T00:00:00+10:00"],
            "task": deepcopy(TASK), "feature_config": deepcopy(FEATURE_VALUES),
            "predictor_columns": ["hour_interval_start", "rrp_lag_1"],
            "source_versions": source_records(tmp_path, (2022, 2023) if is_tuning else (2022, 2023, 2024)),
        }
        metrics = {"n_predictions": 288, "n_scored": 288 if scored else 0,
                   "n_unavailable_actual_rows": 0, "n_null_actual_rrp": 0 if scored else 288,
                   "scored_fraction": 1. if scored else 0., "mae": 1. if scored else None,
                   "rmse": 1. if scored else None}
        if is_tuning:
            settings.update(candidates=[{"candidate_id": "0", "candidate_order": 0, "parameters": deepcopy(PARAMETERS)}],
                            selection_rule=deepcopy(RULE))
            pd.DataFrame([{"candidate_id": "0", "candidate_order": 0,
                           "parameters_json": json.dumps(PARAMETERS), "replay_seconds": 0.25, **metrics}]).to_csv(
                               directory / "candidate-scores.csv", index=False)
            if complete:
                write_json(directory / "selection.json", {
                    "schema_version": 1, "run_id": run_id, "completed_at": created,
                    "candidate_id": "0", "parameters": deepcopy(PARAMETERS),
                    "selection_rule": deepcopy(RULE), "scores": metrics})
        else:
            reference = {"run_id": tuning_id, "candidate_id": "0"}
            settings.update(tuning_reference=reference, parameters=deepcopy(PARAMETERS),
                            baseline="previous_day", comparison_policy="complete_days")
            if complete:
                write_json(directory / "overall-metrics.json", {
                    "schema_version": 1, "run_id": run_id, "completed_at": created,
                    "tuning_reference": reference, "comparison_status": "scored" if scored else "no_eligible_days",
                    "n_origins_requested": 1, "n_origins_eligible": int(scored), "n_origins_excluded": int(not scored),
                    "coverage": {k: v for k, v in metrics.items() if k not in ("mae", "rmse")} | {"n_missing_baseline_inputs": 0},
                    "model": {"mae": metrics["mae"], "rmse": metrics["rmse"]},
                    "baseline": {"mae": metrics["mae"], "rmse": metrics["rmse"]}})
        write_json(directory / "settings.json", settings)
        return SimpleNamespace(directory=directory, settings=settings, run_id=run_id)
    return make


@pytest.fixture
def replay_factory():
    """Build explicit target identities and hand-arithmetic replay results."""
    def make(origins, *, error=1., null_steps=(), absent_steps=(), feature="rrp_lag_1"):
        # Store the actual float64 subtraction, rather than an ideal decimal
        # offset that can differ by a few binary rounding bits.
        error = (40. + error) - 40.
        rows, daily, diagnostics, availability = [], [], [], []
        for origin in origins:
            origin = pd.Timestamp(origin)
            for step in range(1, 289):
                missing = step in null_steps or step in absent_steps
                actual = np.nan if missing else 40.
                rows.append({"region": "VIC1", "forecast_origin": origin, "step": step,
                             "interval_start": origin + (step - 1) * FIVE_MINUTES,
                             "settlement_date": origin + step * FIVE_MINUTES,
                             "predicted_rrp": 40. + error, "actual_rrp": actual,
                             "actual_row_present": step not in absent_steps,
                             "is_scored": not missing, "error": np.nan if missing else error})
            n_scored = 288 - len(set(null_steps) | set(absent_steps))
            metrics = {"n_predictions": 288, "n_scored": n_scored,
                       "n_unavailable_actual_rows": len(absent_steps), "n_null_actual_rrp": len(set(null_steps) - set(absent_steps)),
                       "scored_fraction": n_scored / 288, "mae": abs(error) if n_scored else np.nan,
                       "rmse": abs(error) if n_scored else np.nan}
            daily.append({"forecast_origin": origin, **metrics})
            diagnostics.append({"origin": origin, "counts": {"history_rows": 576, "fitting_population_rows": 576,
                                "fitting_rows": 576, "missing_targets_excluded": 0},
                                "timings": {name: 0.01 for name in TIMING_NAMES}})
            for name in ("hour_interval_start", feature):
                availability.append({"forecast_origin": origin, "feature": name, "n_rows": 576,
                                     "n_available": 576, "n_missing": 0, "available_fraction": 1.,
                                     "lookback_unavailable_count": 0, "source_null_dependency_count": 0,
                                     "profile_history_insufficient_count": 0, "unclassified_null_count": 0})
        totals = {name: sum(day[name] for day in daily) for name in METRIC_NAMES[:4]}
        totals.update(scored_fraction=totals["n_scored"] / totals["n_predictions"],
                      mae=abs(error) if totals["n_scored"] else np.nan, rmse=abs(error) if totals["n_scored"] else np.nan)
        return {"predictions": pd.DataFrame(rows), "daily_metrics": pd.DataFrame(daily),
                "overall_metrics": pd.DataFrame([totals]), "daily_diagnostics": diagnostics,
                "availability_summary": pd.DataFrame(availability)}
    return make


@pytest.fixture
def tuning_boundary(tmp_path, monkeypatch, history_factory, minimal_config):
    """Isolate shared input I/O while retaining real orchestration and writers."""
    import src.model_development as model
    from unittest.mock import Mock
    observations = history_factory(periods=576)
    loaded = observations.drop(columns="interval_start")
    sources = source_records(tmp_path)
    loader = Mock(return_value=(loaded, sources))
    prepare = Mock(return_value=observations)
    monkeypatch.setattr(model, "load_current_validated_datasets", loader)
    monkeypatch.setattr(model, "prepare_model_observations", prepare)
    kwargs = dict(project_root=tmp_path, validation_directory="validation", model_runs_directory="runs",
                  region="VIC1", fitting_start="2022-01-01 00:00+10:00", origins=["2023-01-01 00:00+10:00"],
                  feature_config=minimal_config, model_parameters={k: PARAMETERS[k] for k in (
                      "random_state", "early_stopping", "warm_start", "categorical_features", "max_iter")},
                  candidates=[{"max_leaf_nodes": 15}, {"max_leaf_nodes": 31}], label="fixture")
    return SimpleNamespace(kwargs=kwargs, observations=observations, loaded=loaded, sources=sources,
                           loader=loader, prepare=prepare)


@pytest.fixture
def evaluation_boundary(tmp_path, monkeypatch, metadata_factory, history_factory):
    """Replace source I/O for focused evaluation coordination/comparison checks."""
    import src.model_development as model
    metadata = metadata_factory()
    history = history_factory(first="2023-12-31 00:05+10:00", periods=288, prices=[30.] * 288)
    current = history_factory(first="2024-01-01 00:05+10:00", periods=576, prices=[40.] * 576)
    monkeypatch.setattr(model, "_check_recorded_provenance", lambda *a, **k: None)
    monkeypatch.setattr(model, "_read_selected_datasets", lambda *a, **k: (history, source_records(tmp_path)))
    monkeypatch.setattr(model, "load_current_validated_datasets", lambda *a, **k: (current, source_records(tmp_path, (2024,))))
    monkeypatch.setattr(model, "prepare_model_observations", lambda data: data)
    kwargs = dict(project_root=tmp_path, validation_directory="validation", model_runs_directory="runs",
                  tuning_run_id=metadata.run_id, first_origin="2024-01-01 00:00+10:00", last_origin="2024-01-02 00:00+10:00")
    return SimpleNamespace(kwargs=kwargs, metadata=metadata, history=history, current=current)
