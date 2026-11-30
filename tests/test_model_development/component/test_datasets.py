"""W03-W04/W09: real selected Parquets, clock preparation and inherited publications."""

from unittest.mock import Mock

import numpy as np
import pandas as pd
import pytest
import duckdb

import src.model_development as model
from ..conftest import write_json, snapshot, assert_preserved


def test_w03_load_only_selected_files_with_sorted_source_records(publication_factory, tmp_path):
    """Invalid orphan versions are not read and input month ordering is preserved."""
    # Arrange
    january = publication_factory("2023-01", price=1.125)
    publication_factory("2023-02", price=2.25)
    old = january.directory.parent / "old" / "dataset.parquet"
    old.parent.mkdir()
    old.write_bytes(b"not a parquet")
    months = ["2023-02", "2023-01"]
    before = snapshot(tmp_path)
    # Act
    data, sources = model.load_current_validated_datasets("validation", months, "VIC1", project_root=tmp_path)
    # Assert
    assert months == ["2023-02", "2023-01"]
    assert data["rrp"].tolist() == [1.125, 2.25]
    assert data["partition_id"].tolist() == ["2023-01-VIC1", "2023-02-VIC1"]
    assert [row["partition_id"] for row in sources] == data["partition_id"].tolist()
    assert all(row["version"] == "V1" and row["dataset_path"].startswith("validation/") for row in sources)
    assert set(data) == {"region", "settlement_date", "total_demand", "rrp", "period_type", "filename", "partition_id", "version"}
    assert_preserved(before)


def test_w03_capture_all_references_before_reading_any_parquet(publication_factory, tmp_path, monkeypatch):
    """A later current-reference replacement cannot alter an already captured file selection."""
    # Arrange
    first = publication_factory("2023-01", price=1.)
    publication_factory("2023-01", version="V2", price=99., current=False)
    publication_factory("2023-02", price=2.)
    original = model.read_current_version
    original_connect = model.duckdb.connect
    captures = []
    def read(directory, month, region):
        version = original(directory, month, region)
        captures.append(month)
        if month == "2023-02":
            write_json(first.validation / "datasets/2023-01-VIC1/current.json", {"version": "V2"})
        return version
    monkeypatch.setattr(model, "read_current_version", read)
    def connect(*args, **kwargs):
        connection = original_connect(*args, **kwargs)
        class ObservedConnection:
            """Observe actual file-read timing while delegating to real DuckDB."""
            def __enter__(self): return self
            def __exit__(self, *exception): connection.close()
            def execute(self, query, *args, **kwargs):
                if "read_parquet" in query:
                    assert captures == ["2023-01", "2023-02"]
                return connection.execute(query, *args, **kwargs)
        return ObservedConnection()
    monkeypatch.setattr(model.duckdb, "connect", connect)
    # Act
    data, sources = model.load_current_validated_datasets("validation", ["2023-01", "2023-02"], "VIC1", project_root=tmp_path)
    # Assert
    assert captures == ["2023-01", "2023-02"]
    assert data["rrp"].tolist() == [1., 2.]
    assert sources[0]["version"] == "V1"


@pytest.mark.parametrize("problem", ["unavailable", "missing_dataset", "bad_provenance", "corrupt_parquet",
    "extra_column", "wrong_region", "wrong_period", "empty"])
def test_w03_invalid_selected_publication_fails_without_fallback(publication_factory, tmp_path, problem):
    """Missing or malformed selected artifacts cannot silently disappear from input history."""
    # Arrange
    item = publication_factory()
    if problem == "unavailable":
        (item.validation / "datasets/2023-01-VIC1/current.json").unlink()
    elif problem == "missing_dataset":
        item.dataset.unlink()
    elif problem == "bad_provenance":
        write_json(item.directory / "provenance.json", item.provenance | {"month": "2023-02"})
    elif problem == "corrupt_parquet":
        item.dataset.write_bytes(b"bad parquet")
    else:
        frame = item.frame.copy()
        if problem == "extra_column": frame["unexpected"] = 1
        elif problem == "wrong_region": frame["region"] = "NSW1"
        elif problem == "wrong_period": frame["period_type"] = "OTHER"
        else: frame = frame.iloc[:0]
        frame.to_parquet(item.dataset, index=False)
    before = snapshot(tmp_path)
    # Act / Assert
    with pytest.raises((TypeError, ValueError, OSError, duckdb.Error)) as caught:
        model.load_current_validated_datasets("validation", ["2023-01"], "VIC1", project_root=tmp_path)
    if problem in ("bad_provenance", "missing_dataset", "corrupt_parquet"):
        context = str(caught.value) + " ".join(getattr(caught.value, "__notes__", []))
        assert "validation" in context
    assert_preserved(before)


@pytest.mark.parametrize("months,region", [([], "VIC1"), (["2023-01", "2023-01"], "VIC1"),
    (["2023-1"], "VIC1"), (["2023-01"], "VIC"), ("2023-01", "VIC1")])
def test_w03_invalid_month_region_arguments_do_not_create_resources(tmp_path, months, region):
    """Dataset selection validates explicit month/region inputs before accessing publications."""
    with pytest.raises((TypeError, ValueError)):
        model.load_current_validated_datasets("validation", months, region, project_root=tmp_path)
    assert not list(tmp_path.iterdir())


def test_w03_external_publication_paths_remain_absolute(publication_factory, tmp_path):
    """External validation roots record absolute source references instead of misleading relative paths."""
    # Arrange
    project_root = tmp_path / "project"
    project_root.mkdir()
    item = publication_factory(validation=tmp_path / "external")
    # Act
    _, records = model.load_current_validated_datasets(item.validation, ["2023-01"], "VIC1", project_root=project_root)
    # Assert
    assert records[0]["dataset_path"] == item.dataset.as_posix()


@pytest.mark.parametrize("zone", ["UTC", "Australia/Sydney"], ids=["utc", "dst-aware"])
def test_w04_convert_instants_sort_and_preserve_context_and_nulls(history_factory, zone):
    """Preparation converts clock representation without shifting instants or discarding earlier context."""
    # Arrange
    data = history_factory(first="2023-01-01 00:00+10:00", prices=[10., np.nan, 20.], index=[8, 8, 3],
                           extra={"partition_id": ["context"] * 3})
    data["settlement_date"] = data["settlement_date"].dt.tz_convert(zone)
    data["interval_start"] = pd.NaT
    data = data.iloc[::-1]
    before = data.copy(deep=True)
    # Act
    prepared = model.prepare_model_observations(data)
    # Assert
    assert prepared.index.tolist() == [8, 8, 3]
    assert prepared["settlement_date"].tolist() == [pd.Timestamp("2023-01-01 00:00+10:00") + pd.Timedelta(minutes=5 * i) for i in range(3)]
    assert prepared["settlement_date"].dt.strftime("%z").unique().tolist() == ["+1000"]
    assert prepared["interval_start"].iloc[0] == pd.Timestamp("2022-12-31 23:55+10:00")
    assert prepared["rrp"].iloc[0] == 10. and pd.isna(prepared["rrp"].iloc[1])
    assert prepared["partition_id"].tolist() == ["context"] * 3
    pd.testing.assert_frame_equal(data, before)


@pytest.mark.parametrize("problem", ["naive", "missing_time", "off_grid", "duplicate", "gap", "nonfinite", "text_price", "two_regions"])
def test_w04_invalid_structure_is_rejected_without_repair(history_factory, problem):
    """Preparation never guesses timezone, fills a grid or repairs invalid source measurements."""
    # Arrange
    data = history_factory(periods=4)
    if problem == "naive": data["settlement_date"] = data["settlement_date"].dt.tz_localize(None)
    elif problem == "missing_time": data.loc[0, "settlement_date"] = pd.NaT
    elif problem == "off_grid": data["settlement_date"] += pd.Timedelta(seconds=1)
    elif problem == "duplicate": data.loc[1, "settlement_date"] = data.loc[0, "settlement_date"]
    elif problem == "gap": data = data.drop(index=1)
    elif problem == "nonfinite": data.loc[0, "rrp"] = np.inf
    elif problem == "text_price": data["rrp"] = data["rrp"].astype(str)
    else: data.loc[0, "region"] = "NSW1"
    before = data.copy(deep=True)
    # Act / Assert
    with pytest.raises((TypeError, ValueError)):
        model.prepare_model_observations(data)
    pd.testing.assert_frame_equal(data, before)


@pytest.mark.parametrize("problem", ["missing", "identity", "path"])
def test_w09_missing_or_inconsistent_inherited_sources_do_not_fall_back(metadata_factory, publication_factory, tmp_path, monkeypatch, problem):
    """Evaluation reads pinned history directly even when newer current publications exist."""
    # Arrange
    meta = metadata_factory()
    item = publication_factory("2022-01")
    publication_factory("2022-01", version="V2", price=99.)
    if problem == "missing": item.dataset.unlink()
    elif problem == "identity": write_json(item.directory / "provenance.json", item.provenance | {"validation_id": "V2"})
    else: write_json(item.directory / "provenance.json", item.provenance | {"dataset_path": "wrong.parquet"})
    replay = Mock()
    monkeypatch.setattr(model, "run_walk_forward", replay)
    original_current = model.read_current_version
    def current(directory, month, region):
        if month.startswith(("2022-", "2023-")):
            pytest.fail("Evaluation consulted a moving historical current reference.")
        return original_current(directory, month, region)
    monkeypatch.setattr(model, "read_current_version", current)
    # Act / Assert
    with pytest.raises((ValueError, OSError)):
        model.run_evaluation(project_root=tmp_path, validation_directory="validation", model_runs_directory="runs",
                             tuning_run_id=meta.run_id, first_origin="2024-01-01 00:00+10:00", last_origin="2024-01-01 00:00+10:00")
    replay.assert_not_called()
