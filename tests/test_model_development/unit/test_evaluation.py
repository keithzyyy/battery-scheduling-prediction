"""W08-W10: explicit selected runs, inherited settings and complete-day comparisons."""

from copy import deepcopy
from unittest.mock import Mock

import numpy as np
import pandas as pd
import pytest

import src.model_development as model
from ..conftest import read_json, write_json


@pytest.mark.parametrize("change", [
    {"tuning_run_id": "latest"}, {"tuning_run_id": "../" + "a" * 32},
    {"tuning_run_id": "b" * 32}, {"first_origin": "2023-01-01 00:00+10:00"},
    {"last_origin": "2025-01-01 00:00+10:00"}, {"first_origin": "2024-01-03 00:00+10:00"},
    {"first_origin": "2024-01-01"},
])
def test_w08_explicit_valid_id_and_range_required_before_replay(evaluation_boundary, monkeypatch, change):
    """Evaluation never guesses a tuning run or repairs an invalid evaluation window."""
    replay = Mock()
    monkeypatch.setattr(model, "run_walk_forward", replay)
    with pytest.raises((TypeError, ValueError, OSError)):
        model.run_evaluation(**(evaluation_boundary.kwargs | change))
    replay.assert_not_called()


@pytest.mark.parametrize("problem", ["missing_selection", "unsupported_schema", "wrong_run",
    "wrong_parameters", "wrong_score", "wrong_candidate", "wrong_predictors", "missing_scores",
    "bad_score_parameters", "malformed_settings"])
def test_w08_inconsistent_selection_metadata_rejected_before_fitting(evaluation_boundary, monkeypatch, problem):
    """Readable but contradictory metadata cannot authorize an evaluation fit."""
    # Arrange
    directory = evaluation_boundary.metadata.directory
    if problem == "missing_selection":
        (directory / "selection.json").unlink()
    elif problem == "missing_scores":
        (directory / "candidate-scores.csv").unlink()
    elif problem == "bad_score_parameters":
        table = pd.read_csv(directory / "candidate-scores.csv", dtype={"candidate_id": str})
        table.loc[0, "parameters_json"] = "{}"
        table.to_csv(directory / "candidate-scores.csv", index=False)
    elif problem == "malformed_settings":
        (directory / "settings.json").write_text("{broken", encoding="utf-8")
    else:
        path = directory / ("settings.json" if problem in ("unsupported_schema", "wrong_run", "wrong_predictors") else "selection.json")
        values = read_json(path)
        if problem == "unsupported_schema":
            values["schema_version"] = 2
        elif problem == "wrong_run":
            values["run_id"] = "b" * 32
        elif problem == "wrong_predictors":
            values["predictor_columns"] = ["rrp"]
        elif problem == "wrong_parameters":
            values["parameters"]["max_leaf_nodes"] = 31
        elif problem == "wrong_score":
            values["scores"]["mae"] = 2.
        else:
            values["candidate_id"] = "1"
        write_json(path, values)
    replay = Mock()
    monkeypatch.setattr(model, "run_walk_forward", replay)
    # Act / Assert
    with pytest.raises((TypeError, ValueError, OSError)):
        model.run_evaluation(**evaluation_boundary.kwargs)
    replay.assert_not_called()


def test_w10_pool_same_complete_days_and_preserve_inherited_settings(evaluation_boundary, replay_factory, monkeypatch):
    """Both methods score the same 576 targets using selected parameters and target-relative baseline."""
    # Arrange
    boundary = evaluation_boundary
    captures = []
    before = deepcopy(boundary.metadata.settings)
    def replay(data, origins, **kwargs):
        captures.append((data.copy(deep=True), tuple(origins), deepcopy(kwargs)))
        return replay_factory(origins, error=2.)
    monkeypatch.setattr(model, "run_walk_forward", replay)
    # Act
    result = model.run_evaluation(**boundary.kwargs)
    # Assert
    assert result["comparison_status"] == "scored"
    assert result["tuning_run_id"] == boundary.metadata.run_id
    assert len(captures) == 1 and len(captures[0][1]) == 2
    assert captures[0][2]["model_params"] == before["candidates"][0]["parameters"]
    assert captures[0][2]["feature_config"].predictor_columns() == tuple(before["predictor_columns"])
    summary = result["overall_metrics"]
    assert summary["model"] == {"mae": 2., "rmse": 2.}
    assert summary["baseline"]["mae"] == 5.
    assert summary["baseline"]["rmse"] == pytest.approx(np.sqrt(50.))
    assert result["daily_metrics"]["n_scored"].tolist() == [288, 288]
    rows = pd.read_parquet(result["predictions_path"])
    assert rows["baseline_rrp"].tolist() == [30.] * 288 + [40.] * 288
    assert rows["is_scored"].all()
    assert boundary.metadata.settings == before


@pytest.mark.parametrize("actual_kind,missing_baseline,reason,absent,nulls", [
    (None, True, "missing_baseline_inputs", 0, 0),
    ("null", False, "missing_actual_rrp", 0, 1),
    ("absent", False, "missing_actual_rrp", 1, 0),
    ("null", True, "missing_actual_rrp_and_baseline_inputs", 0, 1),
])
def test_w10_one_missing_input_excludes_whole_day_but_retains_errors(evaluation_boundary, replay_factory, monkeypatch, actual_kind, missing_baseline, reason, absent, nulls):
    """Unavailable comparison days return null scores and diagnostic rows instead of zero error."""
    # Arrange
    if missing_baseline:
        evaluation_boundary.history.loc[0, "rrp"] = np.nan
    def replay(data, origins, **kwargs):
        return replay_factory(origins, null_steps=(1,) if actual_kind == "null" else (),
                              absent_steps=(1,) if actual_kind == "absent" else ())
    monkeypatch.setattr(model, "run_walk_forward", replay)
    kwargs = evaluation_boundary.kwargs | {"last_origin": "2024-01-01 00:00+10:00"}
    # Act
    result = model.run_evaluation(**kwargs)
    # Assert
    assert result["comparison_status"] == "no_eligible_days"
    summary = result["overall_metrics"]
    assert summary["model"] == summary["baseline"] == {"mae": None, "rmse": None}
    day = result["daily_metrics"].iloc[0]
    assert day["n_scored"] == 0 and not day["comparison_eligible"]
    assert day["exclusion_reason"] == reason
    assert day["n_missing_baseline_inputs"] == int(missing_baseline)
    assert day["n_unavailable_actual_rows"] == absent and day["n_null_actual_rrp"] == nulls
    rows = pd.read_parquet(result["predictions_path"])
    assert len(rows) == 288 and not rows["is_scored"].any()
    assert rows["error"].notna().sum() == 288 - absent - nulls


def test_w10_excluded_day_does_not_remove_next_complete_day(evaluation_boundary, replay_factory, monkeypatch):
    """An incomplete baseline day is excluded while the following complete day still scores."""
    # Arrange
    evaluation_boundary.history.loc[0, "rrp"] = np.nan
    monkeypatch.setattr(model, "run_walk_forward", lambda data, origins, **k: replay_factory(origins, error=3.))
    # Act
    result = model.run_evaluation(**evaluation_boundary.kwargs)
    # Assert
    assert result["daily_metrics"]["n_scored"].tolist() == [0, 288]
    assert result["overall_metrics"]["coverage"]["n_scored"] == 288
    assert result["overall_metrics"]["model"] == {"mae": 3., "rmse": 3.}
    assert result["overall_metrics"]["baseline"] == {"mae": 0., "rmse": 0.}


def test_w10_baseline_uses_each_targets_previous_day_slot(evaluation_boundary, replay_factory, monkeypatch):
    """Previous-day prices follow each target timestamp rather than reusing one midnight input."""
    # Arrange
    evaluation_boundary.history.loc[0, "rrp"] = 10.
    evaluation_boundary.history.loc[1, "rrp"] = 20.
    monkeypatch.setattr(model, "run_walk_forward", lambda data, origins, **k: replay_factory(origins))
    kwargs = evaluation_boundary.kwargs | {"last_origin": "2024-01-01 00:00+10:00"}
    # Act
    result = model.run_evaluation(**kwargs)
    # Assert
    rows = pd.read_parquet(result["predictions_path"])
    assert rows["baseline_rrp"].tolist() == [10., 20.] + [30.] * 286
    assert rows["baseline_error"].tolist() == [-30., -20.] + [-10.] * 286
    assert result["overall_metrics"]["baseline"]["mae"] == pytest.approx(2910 / 288)
    assert result["overall_metrics"]["baseline"]["rmse"] == pytest.approx(np.sqrt(29900 / 288))
