"""W13-W14: metadata-only run discovery, status interpretation and read-only guarantees."""

import logging
from pathlib import Path

import pandas as pd
import pytest

import src.model_development as model
from ..conftest import write_json, read_json, snapshot, assert_preserved


def test_w13_list_mixed_statuses_link_ids_and_order_known_creation_times(metadata_factory, tmp_path):
    """Valid and malformed runs remain visible with exact parent links and stable status meanings."""
    # Arrange
    metadata_factory(run_id="a" * 32)
    metadata_factory(run_id="b" * 32, complete=False, scored=False, created="2025-02-02T00:00:00+00:00")
    invalid = metadata_factory(run_id="c" * 32)
    write_json(invalid.directory / "settings.json", {"schema_version": 99})
    (tmp_path / "runs/tuning" / ("d" * 32)).mkdir()
    orphan = tmp_path / "runs/tuning" / ("e" * 32)
    write_json(orphan / "selection.json", {"schema_version": 1})
    metadata_factory(stage="evaluation_2024", run_id="1" * 32)
    metadata_factory(stage="evaluation_2024", run_id="2" * 32, scored=False)
    metadata_factory(stage="evaluation_2024", run_id="3" * 32, complete=False, tuning_id="f" * 32)
    # Act
    result = model.list_model_runs("runs", project_root=tmp_path)
    # Assert
    tuning = {row["run_id"]: row for row in result["tuning"]}
    assert [row["run_id"] for row in result["tuning"]] == ["b" * 32, "a" * 32, "c" * 32, "d" * 32, "e" * 32]
    assert tuning["a" * 32]["status"] == "selection_available"
    assert tuning["b" * 32]["status"] == tuning["d" * 32]["status"] == "incomplete"
    assert tuning["c" * 32]["status"] == tuning["e" * 32]["status"] == "invalid"
    assert tuning["a" * 32]["evaluation_run_ids"] == ["1" * 32, "2" * 32]
    evaluations = {row["run_id"]: row for row in result["evaluation_2024"]}
    assert evaluations["1" * 32]["status"] == "scored"
    assert evaluations["2" * 32]["status"] == "no_eligible_days"
    assert evaluations["2" * 32]["model_mae"] is None
    assert evaluations["3" * 32]["status"] == "incomplete"
    assert evaluations["3" * 32]["tuning_run_id"] == "f" * 32


@pytest.mark.parametrize("problem", ["score_mismatch", "selection_missing_scores", "summary_counts", "unsupported", "unreadable"])
def test_w13_bad_individual_metadata_is_isolated(metadata_factory, tmp_path, monkeypatch, problem):
    """Corrupt or unreadable individual metadata becomes an invalid row without hiding another run."""
    # Arrange
    good = metadata_factory()
    bad = metadata_factory(stage="evaluation_2024", run_id="b" * 32) if problem == "summary_counts" else metadata_factory(run_id="b" * 32)
    if problem == "score_mismatch":
        value = read_json(bad.directory / "selection.json")
        value["scores"]["mae"] = 5.
        write_json(bad.directory / "selection.json", value)
    elif problem == "selection_missing_scores":
        (bad.directory / "candidate-scores.csv").unlink()
    elif problem == "summary_counts":
        value = read_json(bad.directory / "overall-metrics.json")
        value["coverage"]["n_scored"] = 1
        write_json(bad.directory / "overall-metrics.json", value)
    elif problem == "unsupported":
        write_json(bad.directory / "settings.json", {"schema_version": 2})
    else:
        original = Path.read_text
        def read(path, *args, **kwargs):
            if path == bad.directory / "settings.json": raise PermissionError("fixture access failure")
            return original(path, *args, **kwargs)
        monkeypatch.setattr(Path, "read_text", read)
    # Act
    result = model.list_model_runs("runs", project_root=tmp_path)
    # Assert
    rows = {row["run_id"]: row for values in result.values() for row in values}
    assert rows[good.run_id]["status"] == "selection_available"
    assert rows[bad.run_id]["status"] == "invalid" and rows[bad.run_id]["error"]


def test_w14_listing_reads_only_small_metadata_and_preserves_files_logging(metadata_factory, tmp_path, monkeypatch):
    """Listing does not require retained datasets, detailed predictions or logging setup."""
    # Arrange
    metadata_factory()
    metadata_factory(stage="evaluation_2024", run_id="b" * 32)
    before = snapshot(tmp_path)
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    original = Path.read_text
    def read(path, *args, **kwargs):
        assert path.name in {"settings.json", "selection.json", "overall-metrics.json"}
        return original(path, *args, **kwargs)
    def forbidden(*args, **kwargs):
        pytest.fail("Listing attempted to read observations or predictions.")
    monkeypatch.setattr(Path, "read_text", read)
    monkeypatch.setattr(pd, "read_parquet", forbidden)
    monkeypatch.setattr(model, "load_current_validated_datasets", forbidden)
    # Act
    result = model.list_model_runs("runs", project_root=tmp_path)
    # Assert
    assert result["tuning"][0]["status"] == "selection_available"
    assert root.handlers == handlers and root.level == level
    assert_preserved(before)
    assert set(snapshot(tmp_path)) == set(before)


def test_w14_absent_stages_are_empty_and_not_created(tmp_path):
    """Listing an absent run root returns empty collections without creating directories."""
    assert model.list_model_runs("absent", project_root=tmp_path) == {"tuning": [], "evaluation_2024": []}
    assert not (tmp_path / "absent").exists()


@pytest.mark.parametrize("error_type", [PermissionError, RuntimeError])
def test_w14_stage_enumeration_errors_propagate(tmp_path, monkeypatch, error_type):
    """A stage access or unexpected enumeration error is not disguised as no runs."""
    # Arrange
    original = Path.iterdir
    error = error_type("enumeration failed")
    def iterdir(path):
        if path == tmp_path / "runs/tuning": raise error
        return original(path)
    monkeypatch.setattr(Path, "iterdir", iterdir)
    # Act / Assert
    with pytest.raises(error_type) as caught:
        model.list_model_runs("runs", project_root=tmp_path)
    assert caught.value is error


def test_w14_unexpected_metadata_programming_error_propagates(metadata_factory, tmp_path, monkeypatch):
    """Unexpected metadata-reader errors are not misclassified as ordinary corrupt records."""
    # Arrange
    metadata_factory()
    error = RuntimeError("unexpected metadata failure")
    def read(*args, **kwargs): raise error
    monkeypatch.setattr(Path, "read_text", read)
    # Act
    with pytest.raises(RuntimeError) as caught:
        model.list_model_runs("runs", project_root=tmp_path)
    # Assert
    assert caught.value is error
