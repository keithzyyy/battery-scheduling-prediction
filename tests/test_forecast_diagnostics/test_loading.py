"""Recorded-version selection and early source failures (focused D01-D02)."""

import json

import pandas as pd
import pytest

from src import forecast_diagnostics as diagnostics
from src import model_development as modelling


def test_recorded_sources_override_newer_current_publications(parent_factory, monkeypatch):
    """Read recorded V1 data across validation roots without opening current references."""
    # Arrange: the four-year grid is needed for shared preparation, not fitting.
    case = parent_factory(full=True)
    january = case.publications["2025-01"]
    latest = january.directory.parent / "V2"
    latest.mkdir()
    january.frame.assign(rrp=9999.).to_parquet(latest / "dataset.parquet", index=False)
    current = january.directory.parents[1] / "current.json"
    current.write_text(json.dumps({"version": "V2"}), encoding="utf-8")
    selected_before = {path: path.read_bytes() for path in case.root.rglob("*") if path.is_file()}
    external = case.publications["2022-01"].directory
    external_before = (external / "dataset.parquet").read_bytes()

    def reject_current(*args, **kwargs):
        """Fail if loading accidentally rediscovers a moving publication pointer."""
        pytest.fail("Recorded diagnostic loading must not read current versions.")

    monkeypatch.setattr(modelling, "read_current_version", reject_current)

    # Act
    inputs = diagnostics.load_recorded_diagnostic_inputs(**case.kwargs)

    # Assert
    assert len(inputs["source_versions"]) == 48
    assert {row["version"] for row in inputs["source_versions"]} == {"V1"}
    assert inputs["source_versions"] == case.settings["source_versions"]
    observations = inputs["observations"]
    assert len(observations) == 420768
    assert observations["rrp"].between(40., 52.).all()
    assert observations["settlement_date"].iloc[0] == pd.Timestamp("2022-01-01 00:05+10:00")
    assert observations["settlement_date"].iloc[-1] == pd.Timestamp("2026-01-01 00:00+10:00")
    assert inputs["parameters"] == case.settings["parameters"]
    assert list(inputs["feature_config"].predictor_columns()) == case.settings["predictor_columns"]
    assert not (case.root / "runs" / "forecast_diagnostics").exists()
    assert not (case.root / "runs" / "evaluation_2024").exists()
    assert not (case.root / "runs" / "tuning").exists()
    for path, content in selected_before.items():
        assert path.read_bytes() == content
    assert (external / "dataset.parquet").read_bytes() == external_before


@pytest.mark.parametrize("problem", ["missing_provenance", "missing_summary", "wrong_stage"])
def test_invalid_recorded_inputs_fail_without_fallback(parent_factory, monkeypatch, problem):
    """Missing recorded evidence fails before output allocation or publication rediscovery."""
    # Arrange: sparse publications suffice because these failures precede preparation.
    case = parent_factory()
    if problem == "missing_provenance":
        (case.publications["2022-01"].directory / "provenance.json").unlink()
    elif problem == "missing_summary":
        (case.directory / "summary.json").unlink()
    else:
        case.settings["stage"] = "evaluation_2024"
        (case.directory / "settings.json").write_text(json.dumps(case.settings), encoding="utf-8")
    before = {path: path.read_bytes() for path in case.root.rglob("*") if path.is_file()}

    def reject_current(*args, **kwargs):
        """No missing retained file can authorize loading a newer version."""
        pytest.fail("Unexpected current-version fallback.")

    monkeypatch.setattr(modelling, "read_current_version", reject_current)
    expected = ValueError if problem == "wrong_stage" else FileNotFoundError

    # Act
    with pytest.raises(expected) as caught:
        diagnostics.load_recorded_diagnostic_inputs(**case.kwargs)

    # Assert: require the intended boundary, not just any exception from the fixture.
    context = str(caught.value).lower()
    assert {"missing_provenance": "provenance.json", "missing_summary": "summary.json", "wrong_stage": "run directory"}[problem] in context
    assert not (case.root / "runs" / "forecast_diagnostics").exists()
    for path, content in before.items():
        assert path.read_bytes() == content
