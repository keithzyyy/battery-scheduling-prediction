"""C01-C02: independent selected publications and contextual loading failures."""

from pathlib import Path
from unittest.mock import Mock

import pandas as pd
import pytest

import src.trading as t
from ..conftest import assert_preserved, read_json, snapshot, write_json


@pytest.mark.parametrize("external", [False, True], ids=["mixed_relative_roots", "external_history"])
def test_c01_load_recorded_history_and_capture_current_year_once(complete_sources_factory, publication_factory, monkeypatch, external):
    """Historical current replacements cannot substitute for the selected evaluation's versions."""
    # Arrange
    case = complete_sources_factory(external=external)
    old = case.publications["2023-01"]
    publication_factory("2023-01", version="V2", validation=old.validation)
    orphan = old.directory.parent / "orphan"
    orphan.mkdir()
    (orphan / "dataset.parquet").write_bytes(b"not a parquet")
    first = case.publications["2022-01"]
    frame = first.frame.copy()
    frame.loc[0, "rrp"] = float("nan")
    frame.to_parquet(first.dataset, index=False)
    before = snapshot(case.root)
    reader = Mock(wraps=t.modelling.read_current_version)
    monkeypatch.setattr(t.modelling, "read_current_version", reader)
    # Act
    result = t.load_backtest_inputs(**case.kwargs)
    # Assert
    assert len(result["source_versions"]) == 48
    assert all(row["version"] == "V1" for row in result["source_versions"])
    assert [call.args[1] for call in reader.call_args_list] == [f"2025-{month:02}" for month in range(1, 13)]
    assert result["label"] == "fixture" and result["parameters"] == case.evaluation.settings["parameters"]
    assert result["feature_config"].price_lags == (1,)
    data = result["observed_dataset"]
    assert len(data) == 420768
    assert data["settlement_date"].iloc[0] == pd.Timestamp("2022-01-01 00:05+10:00")
    assert data["settlement_date"].iloc[-1] == pd.Timestamp("2026-01-01 00:00+10:00")
    assert data["settlement_date"].dt.strftime("%z").unique().tolist() == ["+1000"]
    assert data["interval_start"].iloc[0] == pd.Timestamp("2022-01-01 00:00+10:00")
    assert pd.isna(data["rrp"].iloc[0])
    if external: assert Path(result["source_versions"][0]["dataset_path"]).is_absolute()
    assert not (case.root / "runs/tuning").exists()
    assert not (case.root / "runs/final_2025").exists()
    assert_preserved(before)


@pytest.mark.parametrize("kind", ["missing_settings", "bad_json", "unsupported_schema", "missing_summary",
    "summary_identity", "summary_tuning", "source_identity", "missing_dataset",
    "missing_provenance", "corrupt_provenance", "bad_provenance", "corrupt_parquet",
    "extra_column", "wrong_region", "wrong_period", "empty", "irregular_grid"])
def test_c02_selected_input_failures_do_not_fallback_or_publish(complete_sources_factory, kind):
    """Invalid selected inputs fail rather than disappearing from historical coverage."""
    # Arrange: sparse sources suffice because each case fails before usable preparation.
    case = complete_sources_factory(full=False)
    settings_path = case.evaluation.directory / "settings.json"
    summary_path = case.evaluation.directory / "overall-metrics.json"
    publication = case.publications["2022-01"]
    if kind == "missing_settings": settings_path.unlink()
    elif kind == "bad_json": settings_path.write_text("{", encoding="utf-8")
    elif kind == "unsupported_schema":
        values = read_json(settings_path)
        values["schema_version"] = 99
        write_json(settings_path, values)
    elif kind == "missing_summary": summary_path.unlink()
    elif kind == "summary_identity":
        values = read_json(summary_path)
        values["run_id"] = "c" * 32
        write_json(summary_path, values)
    elif kind == "summary_tuning":
        values = read_json(summary_path)
        values["tuning_reference"]["run_id"] = "c" * 32
        write_json(summary_path, values)
    elif kind == "source_identity":
        values = read_json(settings_path)
        values["source_versions"][0]["version"] = "wrong"
        write_json(settings_path, values)
    elif kind == "missing_dataset": publication.dataset.unlink()
    elif kind == "missing_provenance": (publication.directory / "provenance.json").unlink()
    elif kind == "corrupt_provenance":
        (publication.directory / "provenance.json").write_text("{", encoding="utf-8")
    elif kind == "bad_provenance":
        values = dict(publication.provenance, region="NSW1")
        write_json(publication.directory / "provenance.json", values)
    elif kind == "corrupt_parquet": publication.dataset.write_bytes(b"broken parquet")
    elif kind in {"extra_column", "wrong_region", "wrong_period", "empty"}:
        frame = publication.frame.copy()
        if kind == "extra_column": frame["extra"] = 1
        elif kind == "wrong_region": frame["region"] = "NSW1"
        elif kind == "wrong_period": frame["period_type"] = "DISPATCH"
        else: frame = frame.iloc[:0]
        frame.to_parquet(publication.dataset, index=False)
    before = snapshot(case.root)
    # Act
    with pytest.raises(Exception) as caught:
        t.load_backtest_inputs(**case.kwargs)
    # Assert
    # Check the intended boundary failed, rather than accepting an unrelated
    # fixture error simply because it also raises an exception. Error wording
    # can evolve; only the relevant file or contract concept is required here.
    expected_context = {
        "missing_settings": "settings.json", "bad_json": "expecting",
        "unsupported_schema": "schema", "missing_summary": "overall-metrics.json",
        "summary_identity": "identity", "summary_tuning": "tuning",
        "source_identity": "version", "missing_dataset": "dataset.parquet",
        "missing_provenance": "provenance.json", "corrupt_provenance": "expecting",
        "bad_provenance": "provenance", "corrupt_parquet": "parquet",
        "extra_column": "column", "wrong_region": "region", "wrong_period": "trade",
        "empty": "no observations", "irregular_grid": "five-minute grid",
    }
    context = " ".join([str(caught.value), *getattr(caught.value, "__notes__", ())]).lower()
    assert expected_context[kind] in context
    assert not (case.root / "runs/final_2025").exists()
    assert_preserved(before)


def test_c02_explicit_read_failure_propagates_with_context(complete_sources_factory, monkeypatch):
    """Access failures are injected explicitly instead of depending on Windows permissions."""
    # Arrange
    case = complete_sources_factory(full=False)
    target = case.evaluation.directory / "settings.json"
    original = Path.read_text
    failure = PermissionError("denied selected evaluation")
    def read(path, *args, **kwargs):
        """Fail only the selected fixture metadata read."""
        if path == target: raise failure
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, "read_text", read)
    # Act
    with pytest.raises(PermissionError) as caught:
        t.load_backtest_inputs(**case.kwargs)
    # Assert
    assert caught.value is failure
    assert str(target) in " ".join(getattr(failure, "__notes__", ()))
