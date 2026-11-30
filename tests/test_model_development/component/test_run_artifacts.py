"""W07/W11-W12: real publication, schemas, ordering and partial-evidence retention."""

import csv
import json
from datetime import datetime, timedelta
from io import StringIO

import numpy as np
import pandas as pd
import pyarrow.parquet as pq
import pytest

import src.model_development as model
from ..conftest import METRIC_NAMES, RULE, TASK, read_json, snapshot, assert_preserved


def watch_publication(monkeypatch, *, fail_suffix=None):
    """Observe real writer boundaries and optionally fail before one publication."""
    events, preserved = [], {}
    error = OSError("injected artifact publication failure")
    for name in ("write_json_atomic", "write_bytes_atomic"):
        original = getattr(model, name)
        def write(path, value, original=original):
            path = path.resolve()
            events.append(path)
            if fail_suffix and path.as_posix().endswith(fail_suffix):
                preserved.update(snapshot(path.parents[2]))
                raise error
            if path.name == "selection.json":
                assert (path.parent / "candidate-scores.csv").is_file()
                for candidate in ("0", "1"):
                    assert (path.parent / "candidates" / candidate / "overall-metrics.json").is_file()
            if path.name == "overall-metrics.json":
                for required in ("predictions.parquet", "daily-metrics.csv", "daily-diagnostics.csv", "availability-summary.csv"):
                    assert (path.parent / required).is_file()
            return original(path, value)
        monkeypatch.setattr(model, name, write)
    return events, preserved, error


def test_w07_tuning_publishes_intent_details_scores_then_selection(tuning_boundary, replay_factory, monkeypatch):
    """No outcome metadata is published before the evidence that supports it."""
    # Arrange
    events, _, _ = watch_publication(monkeypatch)
    def replay(data, origins, **kwargs):
        settings = list((tuning_boundary.kwargs["project_root"] / "runs/tuning").glob("*/settings.json"))
        assert len(settings) == 1
        assert not (settings[0].parent / "selection.json").exists()
        return replay_factory(origins)
    monkeypatch.setattr(model, "run_walk_forward", replay)
    # Act
    result = model.run_tuning(**tuning_boundary.kwargs)
    # Assert
    assert events[0] == result["run_directory"] / "settings.json"
    assert events[-2:] == [result["run_directory"] / "candidate-scores.csv", result["run_directory"] / "selection.json"]


@pytest.mark.parametrize("suffix", ["settings.json", "candidates/0/predictions.parquet", "candidates/0/daily-metrics.csv",
    "candidates/0/daily-diagnostics.csv", "candidates/0/availability-summary.csv",
    "candidates/0/overall-metrics.json", "candidate-scores.csv", "selection.json"])
def test_w07_tuning_write_failures_keep_evidence_without_selection(tuning_boundary, replay_factory, monkeypatch, suffix):
    """Every failed publication propagates unchanged and cannot leave a claimed selection."""
    # Arrange
    events, preserved, error = watch_publication(monkeypatch, fail_suffix=suffix)
    calls = []
    def replay(data, origins, **kwargs):
        calls.append(kwargs)
        return replay_factory(origins)
    monkeypatch.setattr(model, "run_walk_forward", replay)
    # Act
    with pytest.raises(OSError) as caught:
        model.run_tuning(**tuning_boundary.kwargs)
    # Assert
    assert caught.value is error
    assert not list(tuning_boundary.kwargs["project_root"].rglob("selection.json"))
    assert events[-1].as_posix().endswith(suffix)
    assert_preserved(preserved)
    if suffix == "settings.json": assert not calls
    if suffix.startswith("candidates/0/"): assert len(calls) == 1


def test_w07_later_replay_failure_keeps_completed_candidate(tuning_boundary, replay_factory, monkeypatch):
    """A second candidate failure retains the first candidate's completed output without selecting it."""
    # Arrange
    calls, baseline = [], {}
    error = RuntimeError("second replay failed")
    def replay(data, origins, **kwargs):
        calls.append(kwargs)
        if len(calls) == 2:
            baseline.update(snapshot(tuning_boundary.kwargs["project_root"]))
            raise error
        return replay_factory(origins)
    monkeypatch.setattr(model, "run_walk_forward", replay)
    # Act
    with pytest.raises(RuntimeError) as caught:
        model.run_tuning(**tuning_boundary.kwargs)
    # Assert
    assert caught.value is error and len(calls) == 2
    assert_preserved(baseline)
    assert not list(tuning_boundary.kwargs["project_root"].rglob("selection.json"))


@pytest.mark.parametrize("suffix", ["settings.json", "predictions.parquet", "daily-metrics.csv",
    "daily-diagnostics.csv", "availability-summary.csv", "overall-metrics.json"])
def test_w11_evaluation_write_failure_preserves_prior_evidence(evaluation_boundary, replay_factory, monkeypatch, suffix):
    """Evaluation cannot publish a final comparison summary after a failed evidence write."""
    # Arrange
    events, preserved, error = watch_publication(monkeypatch, fail_suffix=suffix)
    monkeypatch.setattr(model, "run_walk_forward", lambda data, origins, **k: replay_factory(origins))
    # Act
    with pytest.raises(OSError) as caught:
        model.run_evaluation(**evaluation_boundary.kwargs)
    # Assert
    assert caught.value is error
    assert events[-1].name == suffix
    assert_preserved(preserved)
    assert not list((evaluation_boundary.kwargs["project_root"] / "runs/evaluation_2024").glob("*/overall-metrics.json"))


def test_w11_evaluation_replay_failure_preserves_settings(evaluation_boundary, monkeypatch):
    """A fitting/forecast exception leaves intent visible and no fabricated comparison completion."""
    # Arrange
    error = RuntimeError("replay failed")
    def replay(*args, **kwargs):
        raise error
    monkeypatch.setattr(model, "run_walk_forward", replay)
    # Act
    with pytest.raises(RuntimeError) as caught:
        model.run_evaluation(**evaluation_boundary.kwargs)
    # Assert
    assert caught.value is error
    root = evaluation_boundary.kwargs["project_root"] / "runs/evaluation_2024"
    assert len(list(root.glob("*/settings.json"))) == 1
    assert not list(root.glob("*/overall-metrics.json"))


def test_w12_tuning_artifacts_round_trip_documented_schema(tuning_boundary, replay_factory, monkeypatch):
    """JSON, CSV and Parquet retain exact identities, types, fractional prices and nullable errors."""
    # Arrange
    monkeypatch.setattr(model, "run_walk_forward", lambda data, origins, **k: replay_factory(origins, error=0.123456789, null_steps=(1,)))
    # Act
    result = model.run_tuning(**tuning_boundary.kwargs)
    directory = result["run_directory"]
    settings, selection = read_json(directory / "settings.json"), read_json(directory / "selection.json")
    rows = pd.read_parquet(directory / "candidates/0/predictions.parquet")
    # Assert
    assert set(result) == {"run_id", "run_directory", "candidate_scores", "selected_candidate_id", "selected_parameters", "feature_config", "source_versions"}
    assert settings["task"] == TASK and settings["selection_rule"] == RULE
    assert settings["source_versions"] == result["source_versions"]
    assert set(settings) == {"schema_version", "run_id", "stage", "created_at", "label", "region", "validation_directory",
                             "fitting_start", "origin_rule", "origins", "task", "feature_config", "predictor_columns",
                             "source_versions", "candidates", "selection_rule"}
    assert settings["validation_directory"] == "validation"
    assert settings["predictor_columns"] == ["hour_interval_start", "rrp_lag_1"]
    assert all(set(source) == {"partition_id", "version", "dataset_path"} for source in settings["source_versions"])
    assert selection["parameters"] == result["selected_parameters"]
    assert set(selection) == {"schema_version", "run_id", "completed_at", "candidate_id", "parameters", "selection_rule", "scores"}
    assert datetime.fromisoformat(settings["created_at"]).utcoffset() == timedelta(0)
    assert datetime.fromisoformat(selection["completed_at"]).utcoffset() == timedelta(0)
    assert set(rows) == {"region", "forecast_origin", "step", "interval_start", "settlement_date", "predicted_rrp", "actual_rrp", "actual_row_present", "is_scored", "error"}
    for column in ("predicted_rrp", "actual_rrp", "error"):
        assert rows[column].dtype == np.dtype("float64")
    assert rows["is_scored"].dtype == bool and rows["step"].dtype == np.dtype("int64")
    assert rows["settlement_date"].dt.strftime("%z").unique().tolist() == ["+1000"]
    assert rows["predicted_rrp"].iloc[0] == 40.123456789
    assert pd.isna(rows["error"].iloc[0])
    arrow = pq.ParquetFile(directory / "candidates/0/predictions.parquet")
    assert json.loads(arrow.schema_arrow.metadata[b"pandas"])["index_columns"] == []
    assert all(arrow.metadata.row_group(0).column(i).compression == "SNAPPY" for i in range(arrow.metadata.num_columns))
    scores = pd.read_csv(directory / "candidate-scores.csv", dtype={"candidate_id": str})
    assert set(scores) == {"candidate_id", "candidate_order", "parameters_json", "replay_seconds", *METRIC_NAMES}
    assert scores["mae"].iloc[0] == pytest.approx(0.123456789)
    assert scores["replay_seconds"].ge(0).all()
    for candidate in ("0", "1"):
        path = directory / "candidates" / candidate
        overall = read_json(path / "overall-metrics.json")
        assert overall["metrics"]["n_scored"] == 287
        assert set(overall) == {"schema_version", "run_id", "candidate_id", "completed_at", "metrics"}
        assert (path / "availability-summary.csv").is_file()


def test_w12_evaluation_null_scores_and_boolean_csv_are_explicit(evaluation_boundary, replay_factory, monkeypatch):
    """Normal zero comparison coverage serializes null scores, lowercase flags and blank CSV fields."""
    # Arrange
    monkeypatch.setattr(model, "run_walk_forward", lambda data, origins, **k: replay_factory(origins, null_steps=(1,)))
    # Act
    result = model.run_evaluation(**evaluation_boundary.kwargs)
    directory = result["run_directory"]
    summary = read_json(directory / "overall-metrics.json")
    records = list(csv.DictReader(StringIO((directory / "daily-metrics.csv").read_text(encoding="utf-8"))))
    # Assert
    assert summary == result["overall_metrics"]
    assert summary["model"] == {"mae": None, "rmse": None}
    assert set(summary) == {"schema_version", "run_id", "completed_at", "tuning_reference", "comparison_status",
                            "n_origins_requested", "n_origins_eligible", "n_origins_excluded", "coverage", "model", "baseline"}
    assert all(row["comparison_eligible"] == "false" and row["model_mae"] == "" for row in records)
    assert all(row["forecast_origin"].endswith("+10:00") for row in records)
    assert all("NaN" not in path.read_text(encoding="utf-8") for path in directory.glob("*.json"))
    assert not (directory / "selection.json").exists()
