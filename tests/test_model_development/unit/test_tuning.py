"""W05-W06: tuning validation, comparable replays and parameter selection."""

from copy import deepcopy
from unittest.mock import Mock

import pandas as pd
import pytest

import src.model_development as model
from ..conftest import read_json


@pytest.mark.parametrize("change", [
    {"candidates": []}, {"candidates": [{}]}, {"candidates": [{"max_iter": 3}]},
    {"candidates": [{"invented_parameter": 2}]}, {"candidates": [{"learning_rate": -1}]},
    {"selection_metric": "rmse"}, {"label": " "}, {"region": "VIC"},
    {"origins": None}, {"fitting_start": "2023-01-01 00:00+10:00"},
    {"feature_config": {}},
])
def test_w05_invalid_tuning_stops_before_loading_or_fitting(tuning_boundary, monkeypatch, change):
    """Invalid run settings cannot reach replay or publish a selection."""
    # Arrange
    replay = Mock()
    monkeypatch.setattr(model, "run_walk_forward", replay)
    # Act
    with pytest.raises((TypeError, ValueError)):
        model.run_tuning(**(tuning_boundary.kwargs | change))
    # Assert
    replay.assert_not_called()
    tuning_boundary.loader.assert_not_called()
    assert not list(tuning_boundary.kwargs["project_root"].rglob("selection.json"))


@pytest.mark.parametrize("name,value", [("random_state", None), ("random_state", True),
    ("early_stopping", True), ("warm_start", True), ("categorical_features", None)])
def test_w05_fixed_estimator_controls_are_required(tuning_boundary, monkeypatch, name, value):
    """Tuning requires seeded fresh estimators with the agreed categorical representation."""
    # Arrange
    parameters = tuning_boundary.kwargs["model_parameters"] | {name: value}
    replay = Mock()
    monkeypatch.setattr(model, "run_walk_forward", replay)
    # Act / Assert
    with pytest.raises((TypeError, ValueError)):
        model.run_tuning(**(tuning_boundary.kwargs | {"model_parameters": parameters}))
    replay.assert_not_called()


@pytest.mark.parametrize("errors,winner", [((2., 1.), "1"), ((1., 1.), "0"),
                                                       ((1.0000002, 1.0000001), "1")])
def test_w06_select_full_precision_mae_with_first_declared_exact_tie(tuning_boundary, replay_factory, monkeypatch, errors, winner):
    """Candidates share frozen inputs; exact ties use order and rounding never selects a winner."""
    # Arrange
    boundary = tuning_boundary
    before = deepcopy(boundary.kwargs)
    actuals_before = boundary.observations.copy(deep=True)
    captures = []
    def replay(data, origins, **kwargs):
        captures.append((data, tuple(origins), deepcopy(kwargs)))
        return replay_factory(origins, error=errors[len(captures) - 1])
    monkeypatch.setattr(model, "run_walk_forward", replay)
    # Act
    result = model.run_tuning(**boundary.kwargs)
    # Assert
    assert result["selected_candidate_id"] == winner
    assert result["selected_parameters"]["max_leaf_nodes"] == (15 if winner == "0" else 31)
    assert len(captures) == 2
    assert all(capture[0] is boundary.observations for capture in captures)
    assert captures[0][1] == captures[1][1]
    assert [capture[2]["model_params"]["max_leaf_nodes"] for capture in captures] == [15, 31]
    assert all(capture[2]["retain_details"] is False for capture in captures)
    boundary.loader.assert_called_once()
    boundary.prepare.assert_called_once_with(boundary.loaded)
    assert boundary.loader.call_args.args[1] == [f"{year}-{month:02}" for year in (2022, 2023) for month in range(1, 13)]
    assert read_json(result["run_directory"] / "selection.json")["candidate_id"] == winner
    assert result["feature_config"] is boundary.kwargs["feature_config"]
    assert result["source_versions"] == boundary.sources
    assert boundary.kwargs == before
    pd.testing.assert_frame_equal(boundary.observations, actuals_before)


@pytest.mark.parametrize("all_null", [False, True])
def test_w06_missing_targets_are_reported_and_undefined_scores_cannot_win(tuning_boundary, replay_factory, monkeypatch, all_null):
    """Partial outcomes score observed intervals; entirely unknown outcomes leave no selection."""
    # Arrange
    missing = tuple(range(1, 289)) if all_null else (1,)
    monkeypatch.setattr(model, "run_walk_forward", lambda data, origins, **k: replay_factory(origins, null_steps=missing))
    # Act / Assert
    if all_null:
        with pytest.raises(ValueError):
            model.run_tuning(**tuning_boundary.kwargs)
        directory = next((tuning_boundary.kwargs["project_root"] / "runs/tuning").iterdir())
        assert not (directory / "selection.json").exists()
        table = pd.read_csv(directory / "candidate-scores.csv")
        assert table["n_scored"].eq(0).all() and table["mae"].isna().all()
    else:
        result = model.run_tuning(**tuning_boundary.kwargs)
        assert result["candidate_scores"]["n_scored"].tolist() == [287, 287]
        assert result["candidate_scores"]["mae"].tolist() == [1., 1.]


def test_w06_different_scored_target_identities_cannot_be_compared(tuning_boundary, replay_factory, monkeypatch):
    """Equal scored counts cannot hide different target populations between candidates."""
    # Arrange
    calls = []
    def replay(data, origins, **kwargs):
        calls.append(kwargs)
        return replay_factory(origins, null_steps=(len(calls),))
    monkeypatch.setattr(model, "run_walk_forward", replay)
    # Act
    with pytest.raises(ValueError):
        model.run_tuning(**tuning_boundary.kwargs)
    # Assert
    directory = next((tuning_boundary.kwargs["project_root"] / "runs/tuning").iterdir())
    assert (directory / "candidates/0/overall-metrics.json").exists()
    assert not (directory / "selection.json").exists()


def test_w07_input_resolution_failure_cannot_publish_invented_provenance(tuning_boundary, monkeypatch):
    """A loading failure stops before settings, preparation or replay and preserves its exception."""
    # Arrange
    error = OSError("selected source unreadable")
    tuning_boundary.loader.side_effect = error
    replay = Mock()
    monkeypatch.setattr(model, "run_walk_forward", replay)
    # Act
    with pytest.raises(OSError) as caught:
        model.run_tuning(**tuning_boundary.kwargs)
    # Assert
    assert caught.value is error
    tuning_boundary.prepare.assert_not_called()
    replay.assert_not_called()
    assert not list(tuning_boundary.kwargs["project_root"].rglob("settings.json"))


def test_w06_empty_origins_are_expanded_and_recorded_before_replay(tuning_boundary, replay_factory, monkeypatch):
    """The source orchestrator expands the default 36-day schedule and records its exact origin rule."""
    # Arrange
    captures = []
    def replay(data, origins, **kwargs):
        captures.append(tuple(origins))
        return replay_factory(origins)
    monkeypatch.setattr(model, "run_walk_forward", replay)
    kwargs = tuning_boundary.kwargs | {"origins": [], "candidates": [{"max_leaf_nodes": 15}]}
    # Act
    result = model.run_tuning(**kwargs)
    # Assert
    settings = read_json(result["run_directory"] / "settings.json")
    assert len(captures) == 1 and len(captures[0]) == 36
    assert captures[0][0] == pd.Timestamp("2023-01-09 00:00+10:00")
    assert captures[0][-1] == pd.Timestamp("2023-12-10 00:00+10:00")
    assert settings["origins"] == [date.isoformat() for date in captures[0]]
    assert settings["origin_rule"] == "rotating_three_day_monthly_blocks"
