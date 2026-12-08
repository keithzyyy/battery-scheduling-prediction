"""Request validation and real artifact lifecycle with controlled daily work."""

from copy import deepcopy
import json
from unittest.mock import Mock

import numpy as np
import pandas as pd
import pyarrow.parquet as pq
import pytest

from src import forecast_diagnostics as diagnostics


@pytest.mark.parametrize("changes", [
    {"origins": ()},
    {"origins": ("2025-01-01",)},
    {"origins": ("2025-01-01 01:00+10:00",)},
    {"origins": ("2025-01-01 00:00+11:00",)},
    {"origins": ("2024-01-01 00:00+10:00",)},
    {"origins": ("2025-01-02 00:00+10:00", "2025-01-01 00:00+10:00")},
    {"origins": ("2025-01-01 00:00+10:00",) * 2},
    {"n_repeats": 0}, {"n_repeats": True}, {"random_state": True}, {"random_state": -1},
])
def test_invalid_request_stops_before_loading_or_output(tmp_path, monkeypatch, changes):
    """Malformed dates or shuffle settings cannot start expensive work or create a run."""
    # Arrange
    loader = Mock(side_effect=AssertionError("Invalid request must not load inputs"))
    monkeypatch.setattr(diagnostics, "load_recorded_diagnostic_inputs", loader)
    kwargs = {"project_root": tmp_path, "trading_run_id": "a" * 32,
              "origins": ("2025-01-01 00:00+10:00",), **changes}

    # Act
    with pytest.raises(ValueError):
        diagnostics.run_forecast_diagnostics(**kwargs)

    # Assert
    loader.assert_not_called()
    assert not list(tmp_path.iterdir())


def test_combined_artifacts_follow_days_and_summary_is_last(
    tmp_path, diagnostic_case, compact_day_factory, monkeypatch,
):
    """Nonconsecutive days share settings; unavailable diagnostics still publish complete evidence."""
    # Arrange: only the first day has unknown outcomes; the later day is still processed.
    case = diagnostic_case
    inputs = case.inputs
    day_end = case.origin + pd.Timedelta(days=1)
    observations = inputs["observations"]
    observations.loc[observations["settlement_date"].gt(case.origin) & observations["settlement_date"].le(day_end), "rrp"] = np.nan
    saved = inputs["saved_predictions"]
    unknown = saved["forecast_origin"].eq(case.origin)
    saved.loc[unknown, ["actual_rrp", "error"]] = np.nan
    saved.loc[unknown, "is_scored"] = False
    before = observations.copy(deep=True)
    parent_before = deepcopy(inputs["parent_settings"])
    dates = (case.origins[0], case.origins[2])
    events, seen_dates = [], []
    stage = tmp_path / "runs" / "forecast_diagnostics"
    monkeypatch.setattr(diagnostics, "load_recorded_diagnostic_inputs", Mock(return_value=inputs))
    real_bytes, real_json = diagnostics.write_bytes_atomic, diagnostics.write_json_atomic

    def daily(received, origin, **kwargs):
        """Inspect disk during calculation; tables must not be published day by day."""
        directory, = stage.iterdir()
        assert {path.name for path in directory.iterdir()} == {"settings.json"}
        assert received is inputs and kwargs == {"n_repeats": 2, "random_state": 17}
        seen_dates.append(origin)
        events.append("day")
        return compact_day_factory(received, origin, **kwargs)

    def bytes_writer(path, payload):
        """Use real atomic publication and observe its externally visible ordering."""
        assert not (path.parent / "summary.json").exists()
        real_bytes(path, payload)
        events.append(path.name)

    def json_writer(path, values):
        """Require complete tables before publishing completion metadata."""
        if path.name == "summary.json":
            assert all((path.parent / name).is_file() for name in (
                "predictions.parquet", "daily-metrics.parquet", "importance.parquet",
            ))
        real_json(path, values)
        events.append(path.name)

    monkeypatch.setattr(diagnostics, "diagnose_operating_day", daily)
    monkeypatch.setattr(diagnostics, "write_bytes_atomic", bytes_writer)
    monkeypatch.setattr(diagnostics, "write_json_atomic", json_writer)

    # Act
    result = diagnostics.run_forecast_diagnostics(
        project_root=tmp_path, model_runs_directory="runs", trading_run_id="a" * 32,
        origins=dates, n_repeats=2, random_state=17,
    )

    # Assert
    assert seen_dates == list(dates)
    assert events == ["settings.json", "day", "day", "predictions.parquet", "daily-metrics.parquet", "importance.parquet", "summary.json"]
    assert {path.name for path in result["run_directory"].iterdir()} == {
        "settings.json", "predictions.parquet", "daily-metrics.parquet", "importance.parquet", "summary.json",
    }
    assert len(result["predictions"]) == 576
    assert result["daily_metrics"]["importance_status"].tolist() == ["no_observed_targets", "calculated"]
    assert result["summary"]["n_completed_days"] == 2
    assert result["summary"]["n_days_with_metrics"] == result["summary"]["n_days_with_importance"] == 1
    assert result["summary"]["total_elapsed_seconds"] >= 0.
    for name in ("predictions", "daily_metrics", "importance"):
        pd.testing.assert_frame_equal(pd.read_parquet(result["artifact_paths"][name]), result[name])
        with pq.ParquetFile(result["artifact_paths"][name]) as parquet:
            assert not any(name.startswith("__index") for name in parquet.schema.names)
            assert all(parquet.metadata.row_group(0).column(i).compression == "SNAPPY"
                       for i in range(parquet.metadata.num_columns))
    settings = json.loads(result["artifact_paths"]["settings"].read_text(encoding="utf-8"))
    assert settings["parent_trading_run_id"] == "a" * 32
    assert settings["feature_config"]["price_lags"] == [1]
    assert settings["parameters"] == parent_before["parameters"]
    assert settings["permutation"] == {"n_repeats": 2, "random_state": 17}
    assert set(result) == {"run_id", "run_directory", "artifact_paths", "settings", "predictions", "daily_metrics", "importance", "summary"}
    assert inputs["parent_settings"] == parent_before
    pd.testing.assert_frame_equal(observations, before)


@pytest.mark.parametrize("problem", ["out_of_parent_origin", "changed_actual"])
def test_parent_mismatch_stops_before_daily_work_or_output(tmp_path, diagnostic_case, monkeypatch, problem):
    """Valid-looking requests still cannot explain another date or changed target outcomes."""
    # Arrange
    inputs = diagnostic_case.inputs
    origin = diagnostic_case.origin
    if problem == "out_of_parent_origin":
        origin = pd.Timestamp("2025-02-01 00:00+10:00")
    else:
        target = origin + pd.Timedelta(minutes=5)
        inputs["observations"].loc[inputs["observations"]["settlement_date"].eq(target), "rrp"] += 1.
    monkeypatch.setattr(diagnostics, "load_recorded_diagnostic_inputs", Mock(return_value=inputs))
    daily = Mock(side_effect=AssertionError("Parent mismatch must precede fitting"))
    monkeypatch.setattr(diagnostics, "diagnose_operating_day", daily)

    # Act
    with pytest.raises(ValueError, match="present|disagree"):
        diagnostics.run_forecast_diagnostics(project_root=tmp_path, trading_run_id="a" * 32, origins=(origin,))

    # Assert
    daily.assert_not_called()
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("failure", ["loading", "second_day", "importance_write", "summary_write"])
def test_failures_preserve_only_completed_publications(
    tmp_path, diagnostic_case, compact_day_factory, monkeypatch, failure,
):
    """Unexpected failures propagate without retry, rollback or premature completion."""
    # Arrange
    inputs = diagnostic_case.inputs
    dates = diagnostic_case.origins[:2]
    loader = Mock(return_value=inputs)
    if failure == "loading":
        loader.side_effect = OSError("injected retained-source failure")
    monkeypatch.setattr(diagnostics, "load_recorded_diagnostic_inputs", loader)
    seen_dates = []
    real_bytes, real_json = diagnostics.write_bytes_atomic, diagnostics.write_json_atomic

    def daily(received, origin, **kwargs):
        """A second-day calculation failure must not publish the first day's tables."""
        seen_dates.append(origin)
        if failure == "second_day" and origin == dates[1]:
            raise RuntimeError("injected second-day failure")
        return compact_day_factory(received, origin, **kwargs)

    def bytes_writer(path, payload):
        """Fail at the final table boundary, leaving earlier real files untouched."""
        if failure == "importance_write" and path.name == "importance.parquet":
            raise OSError("injected importance write failure")
        real_bytes(path, payload)

    def json_writer(path, values):
        """An unsuccessful summary write cannot be reported as normal completion."""
        if failure == "summary_write" and path.name == "summary.json":
            raise OSError("injected summary write failure")
        real_json(path, values)

    monkeypatch.setattr(diagnostics, "diagnose_operating_day", daily)
    monkeypatch.setattr(diagnostics, "write_bytes_atomic", bytes_writer)
    monkeypatch.setattr(diagnostics, "write_json_atomic", json_writer)

    # Act
    with pytest.raises((OSError, RuntimeError), match="injected"):
        diagnostics.run_forecast_diagnostics(project_root=tmp_path, model_runs_directory="runs",
            trading_run_id="a" * 32, origins=dates)

    # Assert
    stage = tmp_path / "runs" / "forecast_diagnostics"
    if failure == "loading":
        assert not stage.exists() and not seen_dates
    else:
        directory, = stage.iterdir()
        expected = {"settings.json"}
        if failure in {"importance_write", "summary_write"}:
            expected |= {"predictions.parquet", "daily-metrics.parquet"}
        if failure == "summary_write":
            expected.add("importance.parquet")
        assert {path.name for path in directory.iterdir()} == expected
        assert seen_dates == list(dates)
