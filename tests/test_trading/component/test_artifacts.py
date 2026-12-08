"""C03-C04: real artifacts, matched summaries and nontransactional failures."""

from unittest.mock import Mock

import pandas as pd
import pyarrow.parquet as pq
import pytest

import src.trading as t
from src.utils.file_utils import write_bytes_atomic, write_json_atomic
from ..conftest import assert_preserved, read_json, snapshot


def test_c03_saved_evidence_roundtrips_and_runs_are_distinct(final_boundary):
    """Strict JSON and typed Parquets agree with returned evidence without overwriting old runs."""
    # Arrange: retain a byte snapshot before creating a second execution.
    first = t.run_final_backtest(**final_boundary.kwargs, save_artifacts=True)
    before = snapshot(first["run_directory"])
    # Act
    second = t.run_final_backtest(**final_boundary.kwargs, save_artifacts=True)
    # Assert
    assert first["run_id"] != second["run_id"]
    directory = first["run_directory"]
    assert {p.name for p in directory.iterdir()} == {"settings.json", "predictions.parquet", "daily-trades.parquet", "summary.json"}
    settings = read_json(directory / "settings.json")
    assert set(settings) == {
        "schema_version", "run_id", "stage", "created_at", "label", "region",
        "validation_directory", "fitting_start", "origin_rule", "origins", "task",
        "feature_config", "predictor_columns", "source_versions", "evaluation_id",
        "tuning_reference", "parameters", "battery", "policy",
    }
    assert settings["schema_version"] == 1 and settings["stage"] == "final_2025"
    assert settings["evaluation_id"] == final_boundary.inputs["evaluation_id"]
    assert settings["source_versions"] == final_boundary.inputs["source_versions"]
    assert settings["feature_config"]["price_lags"] == [1]
    assert settings["policy"]["charge_durations"] == [1., 2., 3.]
    assert settings["label"] == "fixture" and settings["parameters"] == final_boundary.inputs["parameters"]
    assert pd.Timestamp(settings["created_at"]).utcoffset() == pd.Timedelta(0)
    assert settings["origins"] == ["2025-01-01T00:00:00+10:00"]
    pd.testing.assert_frame_equal(pd.read_parquet(directory / "daily-trades.parquet"), first["daily_trades"])
    predicted = pd.read_parquet(directory / "predictions.parquet")
    pd.testing.assert_frame_equal(predicted, first["prediction_dataset"], check_dtype=False)
    assert str(predicted["predicted_rrp"].dtype) == "float64"
    assert str(predicted["region"].dtype) == "string"
    assert str(predicted["step"].dtype) == "int64"
    assert str(predicted["is_scored"].dtype) == str(predicted["actual_row_present"].dtype) == "bool"
    assert predicted["settlement_date"].dt.strftime("%z").unique().tolist() == ["+1000"]
    for name in ("predictions.parquet", "daily-trades.parquet"):
        with pq.ParquetFile(directory / name) as parquet:
            assert not any(column.startswith("__index") for column in parquet.schema.names)
            assert all(parquet.metadata.row_group(0).column(i).compression == "SNAPPY" for i in range(parquet.metadata.num_columns))
    summary = read_json(directory / "summary.json")
    assert set(summary) == {
        "schema_version", "run_id", "completed_at", "evaluation_id", "tuning_reference",
        "comparison_status", "n_origins_requested", "n_origins_eligible", "n_origins_excluded",
        "total_realised_margin_aud", "hgb_minus_baseline_aud", "hgb_minus_heuristic_aud",
    }
    assert summary == first["summary"]
    assert summary["comparison_status"] == "compared" and summary["n_origins_eligible"] == 1
    assert summary["total_realised_margin_aud"] == {name: pytest.approx(62.45) for name in ("hgb", "baseline", "heuristic")}
    assert summary["hgb_minus_baseline_aud"] == summary["hgb_minus_heuristic_aud"] == 0.
    assert_preserved(before)


def test_c03_fractional_negative_prices_preserve_realised_losses(final_boundary):
    """Serialization retains signed prices and financial losses at full precision."""
    # Arrange: P forecasts still select the usual windows; actuals are a loss.
    data = final_boundary.inputs["observed_dataset"]
    origin = final_boundary.kwargs["origins"][0]
    target_day = data["settlement_date"].gt(origin)
    data.loc[target_day, "rrp"] = 100.25
    data.loc[data["settlement_date"].eq(origin + pd.Timedelta(minutes=5)), "rrp"] = -50.125

    # Act
    result = t.run_final_backtest(**final_boundary.kwargs, save_artifacts=True)
    predictions = pd.read_parquet(result["artifact_paths"]["predictions"])
    daily = pd.read_parquet(result["artifact_paths"]["daily_trades"])
    summary = read_json(result["artifact_paths"]["summary"])

    # Assert: 1.805 * 100.25 - 2 * 100.25 - 18.05 = -37.59875 AUD.
    assert predictions["actual_rrp"].iloc[0] == -50.125
    assert daily["realised_margin_aud"].tolist() == pytest.approx([-37.59875] * 3)
    assert summary["total_realised_margin_aud"] == {
        strategy: pytest.approx(-37.59875) for strategy in ("hgb", "baseline", "heuristic")
    }


def test_c03_unknown_margins_roundtrip_as_null_not_zero(final_boundary):
    """Zero comparison coverage preserves unknown outcomes and nullable actual counts."""
    # Arrange
    data = final_boundary.inputs["observed_dataset"]
    origin = final_boundary.kwargs["origins"][0]
    data.loc[data["settlement_date"].gt(origin), "rrp"] = float("nan")
    # Act
    result = t.run_final_backtest(**final_boundary.kwargs, save_artifacts=True)
    rows = pd.read_parquet(result["artifact_paths"]["daily_trades"])
    summary = read_json(result["artifact_paths"]["summary"])
    # Assert
    assert len(rows) == 3 and rows["realised_margin_aud"].isna().all()
    assert rows["realised_margin_status"].eq("missing_actual_prices").all()
    assert str(rows["unavailable_actual_price_count"].dtype) == "Int64"
    assert summary["comparison_status"] == "no_eligible_days"
    assert set(summary["total_realised_margin_aud"].values()) == {None}
    assert summary["hgb_minus_baseline_aud"] is None and summary["hgb_minus_heuristic_aud"] is None


def test_c04_evidence_precedes_dependent_work(final_boundary, monkeypatch):
    """Settings precede forecasting, predictions precede trading and summary is last."""
    # Arrange
    events = []
    original_engine = final_boundary.engine.side_effect
    original_trading = t.run_trading_backtest
    def json_writer(path, values):
        """Observe publication at the shared writer boundary."""
        write_json_atomic(path, values)
        events.append(path.name)
    def bytes_writer(path, values):
        """Observe real Parquet publication without inspecting its staging algorithm."""
        write_bytes_atomic(path, values)
        events.append(path.name)
    def engine(*args, **kwargs):
        """Check already-published intent when expensive work begins."""
        assert events[-1] == "settings.json"
        events.append("forecast")
        return original_engine(*args, **kwargs)
    def trade(*args, **kwargs):
        """Check forecasts are retained before trading begins."""
        assert events[-1] == "predictions.parquet"
        events.append("trading")
        return original_trading(*args, **kwargs)
    final_boundary.engine.side_effect = engine
    monkeypatch.setattr(t, "write_json_atomic", json_writer)
    monkeypatch.setattr(t, "write_bytes_atomic", bytes_writer)
    monkeypatch.setattr(t.modelling, "write_bytes_atomic", bytes_writer)
    monkeypatch.setattr(t, "run_trading_backtest", trade)
    # Act
    t.run_final_backtest(**final_boundary.kwargs, save_artifacts=True)
    # Assert
    assert events == ["settings.json", "forecast", "predictions.parquet", "trading", "daily-trades.parquet", "summary.json"]


@pytest.mark.parametrize("stage,expected", [
    ("load", set()), ("settings", set()), ("forecast", {"settings.json"}),
    ("predictions", {"settings.json"}), ("trading", {"settings.json", "predictions.parquet"}),
    ("comparison", {"settings.json", "predictions.parquet"}),
    ("daily", {"settings.json", "predictions.parquet"}),
    ("summary", {"settings.json", "predictions.parquet", "daily-trades.parquet"}),
    ("after_summary", {"settings.json", "predictions.parquet", "daily-trades.parquet", "summary.json"}),
])
def test_c04_failure_preserves_published_evidence(final_boundary, monkeypatch, stage, expected):
    """No rollback or retry can erase evidence or hide the original stage failure."""
    # Arrange
    prior = t.run_final_backtest(**final_boundary.kwargs, save_artifacts=True)
    before = snapshot(prior["run_directory"])
    parent = prior["run_directory"].parent
    existing = set(parent.iterdir())
    failure = RuntimeError(stage)
    def json_writer(path, values):
        """Fail before the chosen JSON publication, or explicitly after summary publication."""
        if path.name == "settings.json" and stage == "settings": raise failure
        if path.name == "summary.json" and stage in {"summary", "after_summary"}:
            if stage == "after_summary": write_json_atomic(path, values)
            raise failure
        write_json_atomic(path, values)
    def bytes_writer(path, values):
        """Inject one selected byte-publication failure."""
        if (stage == "predictions" and path.name == "predictions.parquet") or (stage == "daily" and path.name == "daily-trades.parquet"):
            raise failure
        write_bytes_atomic(path, values)
    if stage == "load": final_boundary.loader.side_effect = failure
    elif stage == "forecast": final_boundary.engine.side_effect = failure
    elif stage == "trading": monkeypatch.setattr(t, "run_trading_backtest", Mock(side_effect=failure))
    elif stage == "comparison": monkeypatch.setattr(t, "build_trading_comparison", Mock(side_effect=failure))
    monkeypatch.setattr(t, "write_json_atomic", json_writer)
    monkeypatch.setattr(t, "write_bytes_atomic", bytes_writer)
    monkeypatch.setattr(t.modelling, "write_bytes_atomic", bytes_writer)
    # Act
    with pytest.raises(RuntimeError) as caught:
        t.run_final_backtest(**final_boundary.kwargs, save_artifacts=True)
    # Assert
    assert caught.value is failure
    added = set(parent.iterdir()) - existing
    if stage == "load": assert not added
    else:
        assert len(added) == 1
        assert {path.name for path in next(iter(added)).iterdir()} == expected
    assert_preserved(before)
