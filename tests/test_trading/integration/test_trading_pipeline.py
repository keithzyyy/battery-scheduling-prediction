"""I03-I06: real temporary sources, entrypoint, trading, artifacts and logs."""

import logging

import numpy as np
import pandas as pd
import pytest

import entrypoint.trading as entry
import src.trading as t
from src.utils.file_utils import write_json_atomic
from ..conftest import EVALUATION_ID, ORIGIN, assert_preserved, read_json, snapshot, write_json


@pytest.fixture
def pipeline_case(complete_sources_factory, forecast_result_factory, monkeypatch):
    """Retain real filesystem collaborators, replacing only expensive forecasting."""
    case = complete_sources_factory()
    monkeypatch.setattr(t.modelling, "run_walk_forward", lambda data, origins, **kwargs: forecast_result_factory(data, origins))
    return case


def test_i03_configured_pipeline_persists_consistent_evidence(pipeline_case, publication_factory):
    """A real configured run inherits old versions and writes matching complete evidence."""
    # Arrange
    case = pipeline_case
    old = case.publications["2023-01"]
    publication_factory("2023-01", version="V2", validation=old.validation)
    before = snapshot(case.root)
    handlers, level = tuple(logging.getLogger().handlers), logging.getLogger().level
    # Act
    result = entry.main(project_root=case.root, evaluation_id=EVALUATION_ID)
    # Assert
    assert len(result["source_versions"]) == 48 and all(row["version"] == "V1" for row in result["source_versions"])
    assert len(result["prediction_dataset"]) == 288 and len(result["daily_trades"]) == 3
    assert result["summary"]["comparison_status"] == "compared"
    assert result["summary"]["total_realised_margin_aud"] == {name: pytest.approx(62.45) for name in ("hgb", "baseline", "heuristic")}
    settings = read_json(result["artifact_paths"]["settings"])
    assert settings["source_versions"] == result["source_versions"]
    assert settings["parameters"] == case.evaluation.settings["parameters"]
    pd.testing.assert_frame_equal(pd.read_parquet(result["artifact_paths"]["daily_trades"]), result["daily_trades"])
    assert len(list((case.root / "logs").glob("trading_*.success.log"))) == 1
    assert tuple(logging.getLogger().handlers) == handlers and logging.getLogger().level == level
    assert_preserved(before)


@pytest.mark.parametrize("missing", ["previous_day", "target_blocks"])
def test_i04_no_comparison_days_is_a_normal_saved_execution(pipeline_case, missing):
    """Independent forecast/actual gaps retain all rows and null matched totals."""
    # Arrange
    case = pipeline_case
    publication = case.publications["2024-12" if missing == "previous_day" else "2025-01"]
    frame = publication.frame.copy()
    if missing == "previous_day":
        mask = frame["settlement_date"].gt(ORIGIN - pd.Timedelta(days=1)) & frame["settlement_date"].le(ORIGIN)
    else:
        mask = frame["settlement_date"].eq(ORIGIN + pd.Timedelta(hours=2, minutes=5))
    frame.loc[mask, "rrp"] = np.nan
    frame.to_parquet(publication.dataset, index=False)
    # Act
    result = entry.main(project_root=case.root, evaluation_id=EVALUATION_ID)
    # Assert
    assert len(result["daily_trades"]) == 3 and len(result["prediction_dataset"]) == 288
    assert result["comparison"].empty and not result["daily_trades"]["comparison_eligible"].any()
    summary = read_json(result["artifact_paths"]["summary"])
    assert summary["comparison_status"] == "no_eligible_days"
    assert summary["n_origins_requested"] == summary["n_origins_excluded"] == 1
    assert set(summary["total_realised_margin_aud"].values()) == {None}
    assert summary["hgb_minus_baseline_aud"] is None and summary["hgb_minus_heuristic_aud"] is None
    if missing == "previous_day":
        assert result["prediction_dataset"]["baseline_rrp"].isna().all()
        assert result["daily_trades"].set_index("strategy").loc["baseline", "trading_decision"] == "unavailable"
    else:
        assert result["daily_trades"]["realised_margin_status"].eq("missing_actual_prices").all()
    assert len(list((case.root / "logs").glob("trading_*.success.log"))) == 1


@pytest.mark.parametrize("stage", ["source", "forecast"])
def test_i05_integrated_failure_preserves_stage_evidence(pipeline_case, monkeypatch, stage):
    """Source/engine errors propagate through one fatal traceback and finalized error log."""
    # Arrange
    case = pipeline_case
    before = snapshot(case.root)
    failure = RuntimeError("injected engine failure")
    if stage == "source":
        target = case.publications["2022-01"].dataset
        target.unlink()
        before.pop(target)
    else:
        monkeypatch.setattr(t.modelling, "run_walk_forward", lambda *args, **kwargs: (_ for _ in ()).throw(failure))
    handlers, level = tuple(logging.getLogger().handlers), logging.getLogger().level
    # Act
    with pytest.raises(Exception) as caught:
        entry.main(project_root=case.root, evaluation_id=EVALUATION_ID)
    # Assert
    if stage == "forecast": assert caught.value is failure
    directories = list((case.root / "runs/final_2025").glob("*"))
    if stage == "source": assert not directories
    else: assert {p.name for p in directories[0].iterdir()} == {"settings.json"}
    logs = list((case.root / "logs").glob("trading_*.error.log"))
    assert len(logs) == 1 and logs[0].read_text(encoding="utf-8").count("Traceback (most recent call last)") == 1
    assert tuple(logging.getLogger().handlers) == handlers and logging.getLogger().level == level
    assert_preserved(before)


def test_i06_final_summary_failure_retains_real_evidence(pipeline_case, monkeypatch):
    """A failed new completion leaves prior success and current evidence intact."""
    # Arrange
    case = pipeline_case
    prior = entry.main(project_root=case.root, evaluation_id=EVALUATION_ID)
    before = snapshot(prior["run_directory"])
    failure = OSError("injected summary write")
    def writer(path, values):
        """Fail before publishing only the final summary."""
        if path.name == "summary.json": raise failure
        write_json_atomic(path, values)
    monkeypatch.setattr(t, "write_json_atomic", writer)
    # Act
    with pytest.raises(OSError) as caught:
        entry.main(project_root=case.root, evaluation_id=EVALUATION_ID)
    # Assert
    assert caught.value is failure
    current = next(path for path in prior["run_directory"].parent.iterdir() if path != prior["run_directory"])
    assert {p.name for p in current.iterdir()} == {"settings.json", "predictions.parquet", "daily-trades.parquet"}
    assert len(list((case.root / "logs").glob("trading_*.error.log"))) == 1
    assert_preserved(before)
