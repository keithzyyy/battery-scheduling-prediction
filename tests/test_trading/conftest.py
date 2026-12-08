"""Independent source records, price days and execution boundaries for trading."""

import calendar
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pandas as pd
import pytest
import requests
from threadpoolctl import threadpool_limits
import yaml

import src.trading as trading
from src.model_development import FeatureConfig


MARKET = timezone(timedelta(hours=10))
FIVE = timedelta(minutes=5)
ORIGIN = pd.Timestamp(datetime(2025, 1, 1, tzinfo=MARKET))
EVALUATION_ID = "b" * 32
FEATURE_VALUES = {
    "calendar_features": ["hour"], "calendar_interactions": [], "price_lags": [1],
    "price_window": 288, "price_statistics": [], "demand_lags_days": [],
    "condition_window": 288, "price_conditions": [], "high_price_threshold": 1000.0,
    "low_price_threshold": -50.0, "calendar_profile_keys": None,
    "calendar_profile_min_observations": 1, "profile_statistics": ["mean", "median", "count"],
}
PARAMETERS = {
    "loss": "squared_error", "quantile": None, "learning_rate": 0.1, "max_iter": 2,
    "max_leaf_nodes": 15, "max_depth": None, "min_samples_leaf": 5,
    "l2_regularization": 0.0, "max_features": 1.0, "max_bins": 255,
    "categorical_features": "from_dtype", "monotonic_cst": None, "interaction_cst": None,
    "warm_start": False, "early_stopping": False, "scoring": "loss",
    "validation_fraction": 0.1, "n_iter_no_change": 10, "tol": 1e-7, "verbose": 0,
    "random_state": 42,
}


def write_json(path, value):
    """Arrange strict fixture JSON independently of production serializers."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, allow_nan=False), encoding="utf-8")


def read_json(path):
    """Reject nonstandard numbers when inspecting saved evidence."""
    def reject(value):
        """Reject NaN/Infinity rather than accepting Python JSON extensions."""
        raise ValueError(value)
    return json.loads(Path(path).read_text(encoding="utf-8"), parse_constant=reject)


def snapshot(root):
    """Capture fixture bytes only after intentional arrangement is complete."""
    return {p: p.read_bytes() for p in Path(root).rglob("*") if p.is_file()}


def assert_preserved(before):
    """Require earlier fixture/evidence files to survive unchanged."""
    for path, content in before.items():
        assert path.read_bytes() == content, str(path)


def prices_p():
    """Return the spec's hand-checkable 70/50/100 price day."""
    values = np.full(288, 70.0)
    values[24:48] = 50.0
    values[216:240] = 100.0
    return values


def source_records(years=(2022, 2023, 2024, 2025)):
    """Describe independent relative source paths without reading any publications."""
    return [{"partition_id": f"{year}-{month:02}-VIC1", "version": "V1",
             "dataset_path": f"validation/datasets/{year}-{month:02}-VIC1/versions/V1/dataset.parquet"}
            for year in years for month in range(1, 13)]


@pytest.fixture(autouse=True)
def block_live_http(monkeypatch):
    """Fail before any accidental live HTTP connection is attempted."""
    def blocked(*args, **kwargs):
        """Reject live HTTP at the session boundary."""
        pytest.fail("Live HTTP is forbidden in trading tests.")
    monkeypatch.setattr(requests.sessions.Session, "request", blocked)


@pytest.fixture
def bounded_native_threads():
    """Keep tiny real-model checks bounded without changing model settings."""
    with threadpool_limits(limits=1):
        yield


@pytest.fixture
def battery():
    """Return a fresh accepted battery record."""
    return trading.BatteryConfig()


@pytest.fixture
def policy():
    """Return a fresh accepted policy record."""
    return trading.TradingPolicy()


@pytest.fixture
def energy_map():
    """Supply independently calculated default quantities, not production results."""
    return {1.0: 1.0, 2.0: 2.0, 3.0: 2.0 / 0.95}


@pytest.fixture
def price_day_factory():
    """Build five-minute endings from ordinary datetime arithmetic."""
    def make(origin=ORIGIN, *, prices=None, column="forecast_rrp", absent=(), reverse=False):
        """Arrange a day with explicit prices and optional absent source positions."""
        start = pd.Timestamp(origin).to_pydatetime()
        values = prices_p() if prices is None else np.full(288, prices) if np.isscalar(prices) else prices
        frame = pd.DataFrame({"settlement_date": pd.DatetimeIndex([start + (i + 1) * FIVE for i in range(288)]),
                              column: np.asarray(values, dtype=float)})
        frame = frame.drop(index=list(absent))
        return frame.iloc[::-1].copy() if reverse else frame
    return make


@pytest.fixture
def frozen_trade():
    """Arrange example P without calling selection or production accounting."""
    return {
        "origin": ORIGIN, "trading_decision": "trade", "trading_decision_explanation": None,
        "charge_start": ORIGIN + timedelta(hours=2), "charge_end": ORIGIN + timedelta(hours=4),
        "discharge_start": ORIGIN + timedelta(hours=18), "discharge_end": ORIGIN + timedelta(hours=20),
        "grid_input_mwh": 2.0, "grid_output_mwh": 1.805, "wear_cost_aud": 18.05,
        "predicted_charge_cost_aud": 100.0, "predicted_revenue_aud": 180.5,
        "predicted_margin_aud": 62.45,
    }


@pytest.fixture
def daily_result_factory(frozen_trade):
    """Arrange comparison records independently of production scoring."""
    def make(origin=ORIGIN, margins=(50., 30., -10.), *, idle=(), unavailable=()):
        """Create one record for each strategy with explicit known/unknown outcomes."""
        origin = pd.Timestamp(origin)
        schedules, scores = {}, {}
        for strategy, margin in zip(("hgb", "baseline", "heuristic"), margins):
            schedule = deepcopy(frozen_trade)
            offset = origin - ORIGIN
            for key in ("origin", "charge_start", "charge_end", "discharge_start", "discharge_end"):
                schedule[key] += offset
            status, reason, count = "calculated", None, 0
            if strategy in idle or strategy in unavailable:
                decision = "idle" if strategy in idle else "unavailable"
                schedule.update(trading_decision=decision, trading_decision_explanation="Fixture decision")
                for key in ("charge_start", "charge_end", "discharge_start", "discharge_end"):
                    schedule[key] = None
                for key in ("grid_input_mwh", "grid_output_mwh", "wear_cost_aud", "predicted_charge_cost_aud",
                            "predicted_revenue_aud", "predicted_margin_aud"):
                    schedule[key] = 0.0 if decision == "idle" else None
                status = "zero_from_idle" if decision == "idle" else "no_trading_decision"
                margin, count = (0.0, 0) if decision == "idle" else (None, None)
            elif margin is None:
                status, reason, count = "missing_actual_prices", "One fixture price is missing", 1
            schedules[strategy] = schedule
            scores[strategy] = {"realised_margin_status": status, "realised_margin_explanation": reason,
                "unavailable_actual_price_count": count, "realised_margin_aud": margin,
                "wear_cost_aud": schedule["wear_cost_aud"],
                "realised_charge_cost_aud": 0.0 if strategy in idle else None if margin is None else 100.0,
                "realised_revenue_aud": 0.0 if strategy in idle else None if margin is None else 118.05 + margin}
        return {"origin": origin, "schedules": schedules, "scores": scores}
    return make


@pytest.fixture
def minimal_config():
    """Select the small public engine interface, not production feature internals."""
    return FeatureConfig(calendar_features=("hour",), calendar_interactions=(), price_lags=(1,),
                         price_statistics=(), demand_lags_days=(), price_conditions=(), calendar_profile_keys=None)


@pytest.fixture
def forecast_result_factory():
    """Arrange complete engine results with explicit independent forecast values."""
    def make(observations, origins):
        """Copy actual fixture measurements by key; never call a production scorer."""
        targets = observations.loc[
            observations["settlement_date"].gt(min(origins))
            & observations["settlement_date"].le(max(origins) + timedelta(days=1)),
            ["region", "settlement_date", "rrp"],
        ]
        actual_lookup = {(row.region, row.settlement_date): row.rrp for row in targets.itertuples(index=False)}
        rows, daily = [], []
        for origin in origins:
            origin = pd.Timestamp(origin)
            for step, price in enumerate(prices_p(), start=1):
                ending = origin.to_pydatetime() + step * FIVE
                actual = actual_lookup.get(("VIC1", pd.Timestamp(ending)), np.nan)
                rows.append({"region": "VIC1", "forecast_origin": origin, "step": step,
                    "interval_start": ending - FIVE, "settlement_date": ending,
                    "predicted_rrp": price, "actual_rrp": actual,
                    "actual_row_present": ("VIC1", pd.Timestamp(ending)) in actual_lookup,
                    "is_scored": bool(np.isfinite(actual)), "error": price - actual})
            daily.append({"origin": origin, "counts": {"history_rows": int(observations['settlement_date'].le(origin).sum())},
                          "timings": {"estimator_fit_seconds": .01}})
        return {"predictions": pd.DataFrame(rows), "daily_metrics": pd.DataFrame(),
                "overall_metrics": pd.DataFrame(), "availability_summary": pd.DataFrame(),
                "daily_diagnostics": daily}
    return make


@pytest.fixture
def final_boundary(tmp_path, monkeypatch, minimal_config, forecast_result_factory):
    """Replace only source loading and the expensive engine for focused workflow tests."""
    first = ORIGIN.to_pydatetime() - timedelta(days=1)
    ends = pd.DatetimeIndex([first + (i + 1) * FIVE for i in range(864)])
    observations = pd.DataFrame({"region": "VIC1", "settlement_date": ends,
        "interval_start": ends - pd.Timedelta(minutes=5), "rrp": np.tile(prices_p(), 3), "total_demand": 1000.})
    inputs = {"observed_dataset": observations, "evaluation_id": EVALUATION_ID,
        "tuning_reference": {"run_id": "a" * 32, "candidate_id": "0"}, "label": "fixture",
        "region": "VIC1", "fitting_start": pd.Timestamp('2022-01-01 00:00+10:00'),
        "feature_config": minimal_config, "parameters": deepcopy(PARAMETERS), "source_versions": source_records()}
    loader = Mock(side_effect=lambda **kwargs: deepcopy(inputs))
    engine = Mock(side_effect=lambda data, origins, **kwargs: forecast_result_factory(data, origins))
    monkeypatch.setattr(trading, "load_backtest_inputs", loader)
    monkeypatch.setattr(trading.modelling, "run_walk_forward", engine)
    kwargs = {"project_root": tmp_path, "evaluation_id": EVALUATION_ID, "origins": (ORIGIN,), "verbose": False}
    return SimpleNamespace(root=tmp_path, inputs=inputs, observations=observations, loader=loader, engine=engine, kwargs=kwargs)


@pytest.fixture
def publication_factory(tmp_path):
    """Independently arrange validation Parquet/provenance/current references."""
    def make(month, *, version="V1", validation=None, full=False):
        """Write a chosen monthly publication without production serializers."""
        validation = tmp_path / "validation" if validation is None else Path(validation)
        year, number = map(int, month.split("-"))
        count = calendar.monthrange(year, number)[1] * 288 if full else 1
        start = datetime(year, number, 1, tzinfo=MARKET)
        endings = pd.DatetimeIndex([start + (i + 1) * FIVE for i in range(count)])
        values = np.resize(prices_p(), count)
        frame = pd.DataFrame({"region": "VIC1", "settlement_date": endings,
                              "rrp": values, "total_demand": 1000., "period_type": "TRADE"})
        partition = f"{month}-VIC1"
        relative = Path("datasets") / partition / "versions" / version
        directory = validation / relative
        directory.mkdir(parents=True)
        frame.to_parquet(directory / "dataset.parquet", index=False, compression="snappy")
        provenance = {"schema_version": 1, "validation_id": version, "month": month, "region": "VIC1",
            "created_at": "2026-01-03T00:00:00+00:00", "rules_version": "1", "market_timezone": "UTC+10",
            "interval_minutes": 5, "interval_label": "end", "directory": relative.as_posix(),
            "dataset_path": (relative / "dataset.parquet").as_posix(),
            "provenance_path": (relative / "provenance.json").as_posix(),
            "report_path": f"reports/{version}/{partition}.json",
            "source": {"month": month, "region": "VIC1", "run_id": "R1", "request_id": "Q1",
                "url": "https://fixture.invalid/source.csv", "manifest_path": "raw/R1/manifest.json",
                "payload_path": "raw/R1/source.csv", "retrieved_at": "2026-01-02T00:00:00+00:00", "byte_count": 100}}
        write_json(directory / "provenance.json", provenance)
        write_json(validation / "datasets" / partition / "current.json", {"version": version})
        return SimpleNamespace(dataset=directory / "dataset.parquet", directory=directory,
                               validation=validation, frame=frame, provenance=provenance)
    return make


@pytest.fixture
def evaluation_factory(tmp_path):
    """Write self-contained selected evaluation metadata from the persisted contract."""
    def make(root=None, sources=None):
        """Arrange one completed evaluation without a parent tuning directory."""
        root = tmp_path if root is None else Path(root)
        directory = root / "runs/evaluation_2024" / EVALUATION_ID
        settings = {"schema_version": 1, "run_id": EVALUATION_ID, "stage": "evaluation_2024",
            "created_at": "2026-01-04T00:00:00+00:00", "label": "fixture", "region": "VIC1",
            "validation_directory": "validation", "fitting_start": "2022-01-01T00:00:00+10:00",
            "origin_rule": "daily_2024", "origins": ["2024-01-01T00:00:00+10:00"],
            "task": {"market_timezone": "UTC+10", "interval_minutes": 5, "horizon_steps": 288,
                     "forecast_strategy": "recursive", "refitting_policy": "expanding_daily_fresh"},
            "feature_config": deepcopy(FEATURE_VALUES), "predictor_columns": ["hour_interval_start", "rrp_lag_1"],
            "source_versions": source_records((2022, 2023, 2024)) if sources is None else sources,
            "tuning_reference": {"run_id": "a" * 32, "candidate_id": "0"}, "parameters": deepcopy(PARAMETERS),
            "baseline": "previous_day", "comparison_policy": "complete_days"}
        summary = {"schema_version": 1, "run_id": EVALUATION_ID, "completed_at": "2026-01-04T00:05:00+00:00",
            "tuning_reference": {"run_id": "a" * 32, "candidate_id": "0"}, "comparison_status": "scored",
            "n_origins_requested": 1, "n_origins_eligible": 1, "n_origins_excluded": 0,
            "coverage": {"n_predictions": 288, "n_scored": 288, "n_unavailable_actual_rows": 0,
                         "n_null_actual_rrp": 0, "scored_fraction": 1., "n_missing_baseline_inputs": 0},
            "model": {"mae": 1., "rmse": 1.}, "baseline": {"mae": 1., "rmse": 1.}}
        write_json(directory / "settings.json", settings)
        write_json(directory / "overall-metrics.json", summary)
        return SimpleNamespace(directory=directory, settings=settings, summary=summary)
    return make


@pytest.fixture
def project_factory(tmp_path):
    """Create fresh one-day trading configuration without consulting the repository."""
    def make(root=None):
        """Write explicit battery/policy settings and return editable fixture values."""
        root = tmp_path if root is None else Path(root)
        root.mkdir(parents=True, exist_ok=True)
        config = {"model_runs_directory": "runs", "logging": {"directory": "logs", "level": "INFO"},
            "trading_backtest": {"validation_directory": "validation",
                "origins": {"first": "2025-01-01 00:00+10:00", "last": "2025-01-01 00:00+10:00"},
                "battery": {"capacity_mwh": 2., "max_charge_power_mw": 1., "max_discharge_power_mw": 1.,
                            "charge_efficiency": .95, "discharge_efficiency": .95, "wear_cost_per_mwh": 10.},
                "policy": {"charge_durations": [1., 2., 3.], "discharge_duration": 2., "start_step_minutes": 60,
                           "heuristic_charge_start_hour": 2, "heuristic_charge_duration": 2.,
                           "heuristic_discharge_start_hour": 18}}}
        path = root / "config.yml"
        path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
        return SimpleNamespace(root=root, config=config, path=path)
    return make


@pytest.fixture
def complete_sources_factory(tmp_path, publication_factory, evaluation_factory, project_factory):
    """Arrange real complete sources for loader and filesystem-integration tests."""
    def make(*, full=True, external=False):
        """Support inherited roots different from the 2024/2025 source root."""
        root = tmp_path / "project"
        project = project_factory(root)
        publications, records = {}, []
        for year in (2022, 2023, 2024, 2025):
            source_root = (tmp_path / "external" if external else root / "history") if year < 2024 else root / "validation"
            for month in range(1, 13):
                name = f"{year}-{month:02}"
                item = publication_factory(name, validation=source_root, full=full)
                publications[name] = item
                if year < 2025:
                    path = item.dataset.as_posix() if external and year < 2024 else item.dataset.relative_to(root).as_posix()
                    records.append({"partition_id": name + "-VIC1", "version": "V1", "dataset_path": path})
        evaluation = evaluation_factory(root, records)
        return SimpleNamespace(root=root, project=project, publications=publications, evaluation=evaluation,
                               kwargs={"project_root": root, "evaluation_id": EVALUATION_ID,
                                       "validation_directory": "validation", "model_runs_directory": "runs"})
    return make


@pytest.fixture
def small_engine_history():
    """Create five explicit days for real-model composition, not annual fitting."""
    start = datetime(2024, 12, 29, tzinfo=MARKET)
    ends = pd.DatetimeIndex([start + (i + 1) * FIVE for i in range(1440)])
    return pd.DataFrame({"region": "VIC1", "settlement_date": ends,
        "interval_start": ends - pd.Timedelta(minutes=5),
        "rrp": 20. + np.arange(1440) % 13, "total_demand": 1000.})
