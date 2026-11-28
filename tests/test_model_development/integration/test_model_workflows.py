"""W18-W19: real temporary-project tuning/evaluation and publication failures."""

import numpy as np
import pandas as pd
import pytest
from threadpoolctl import threadpool_limits

import entrypoint.tune_forecast as tune
import entrypoint.evaluate_forecast as evaluate
import entrypoint.list_model_runs as listing
import src.model_development as model
from ..conftest import read_json, snapshot, assert_preserved


@pytest.fixture(autouse=True)
def bounded_native_threads():
    """Keep synthetic real-model checks small and restore caller thread settings."""
    with threadpool_limits(limits=1):
        yield


@pytest.fixture
def real_project(project_factory, publication_factory):
    """Arrange full independent monthly grids so real loading/preparation can compose."""
    project = project_factory()
    for year in (2022, 2023, 2024):
        for month in range(1, 13):
            publication_factory(f"{year}-{month:02}", full=True)
    return project


def test_w18_real_tuning_evaluation_and_listing_preserve_version_choices(real_project, publication_factory, monkeypatch):
    """Real entrypoints fit fresh models, inherit historical V1 and capture current 2024 V2."""
    # Arrange
    root = real_project.root
    fits = []
    real_fit = model.HistGradientBoostingRegressor.fit
    def fit(estimator, X, y, *args, **kwargs):
        fits.append((estimator, len(y)))
        return real_fit(estimator, X, y, *args, **kwargs)
    monkeypatch.setattr(model.HistGradientBoostingRegressor, "fit", fit)
    # Act: real tuning freezes all 24 sources before current publications change.
    tuned = tune.main(project_root=root)
    tuning_before = snapshot(tuned["run_directory"])
    old_dataset = root / "validation/datasets/2023-01-VIC1/versions/V1/dataset.parquet"
    old_bytes = old_dataset.read_bytes()
    publication_factory("2023-01", version="V2", full=True, price=9997.)
    publication_factory("2024-01", version="V2", full=True, price=50.)
    sources_before = snapshot(root / "validation")
    evaluated = evaluate.main(project_root=root, tuning_run_id=tuned["run_id"])
    records = listing.main(project_root=root)
    # Assert
    assert tuned["selected_candidate_id"] == "0"  # Identical constant-price scores tie.
    assert len(fits) == 4 and len({id(estimator) for estimator, _ in fits}) == 4
    assert [size for _, size in fits] == [105120, 105120, 210240, 210528]
    settings = read_json(evaluated["run_directory"] / "settings.json")
    sources = {row["partition_id"]: row for row in settings["source_versions"]}
    assert len(sources) == 36
    assert sources["2023-01-VIC1"]["version"] == "V1"
    assert sources["2024-01-VIC1"]["version"] == "V2"
    assert settings["parameters"] == tuned["selected_parameters"]
    assert settings["tuning_reference"] == {"run_id": tuned["run_id"], "candidate_id": "0"}
    predictions = pd.read_parquet(evaluated["predictions_path"])
    assert len(predictions) == 576 and predictions["is_scored"].all()
    assert predictions["settlement_date"].iloc[0] == pd.Timestamp("2024-01-01 00:05+10:00")
    assert predictions["settlement_date"].iloc[-1] == pd.Timestamp("2024-01-03 00:00+10:00")
    assert predictions["actual_rrp"].tolist() == [50.] * 576
    assert predictions["baseline_rrp"].tolist() == [40.] * 288 + [50.] * 288
    errors = predictions["predicted_rrp"] - predictions["actual_rrp"]
    np.testing.assert_array_equal(predictions["error"], errors)
    assert evaluated["overall_metrics"]["model"]["mae"] == pytest.approx(errors.abs().mean())
    assert evaluated["overall_metrics"]["baseline"]["mae"] == 5.
    assert read_json(evaluated["run_directory"] / "overall-metrics.json") == evaluated["overall_metrics"]
    assert records["tuning"][0]["evaluation_run_ids"] == [evaluated["run_id"]]
    assert records["evaluation_2024"][0]["status"] == "scored"
    assert_preserved(tuning_before)
    assert_preserved(sources_before)
    assert old_dataset.read_bytes() == old_bytes
    assert len(list((root / "logs").glob("*.success.log"))) == 2
    assert not list((root / "logs").glob("*.running.log"))


def test_w19_real_missing_outcomes_return_normal_no_eligible_comparison(real_project):
    """Missing target actuals retain finite forecasts and null comparison scores with a success log."""
    # Arrange
    root = real_project.root
    tuned = tune.main(project_root=root)
    dataset = root / "validation/datasets/2024-01-VIC1/versions/V1/dataset.parquet"
    frame = pd.read_parquet(dataset)
    frame.loc[frame["settlement_date"].le(pd.Timestamp("2024-01-03 00:00+10:00")), "rrp"] = np.nan
    # This deliberate synthetic source variant is arranged before the evaluation
    # preservation baseline; out-of-band hash enforcement is outside the contract.
    frame.to_parquet(dataset, index=False)
    before = snapshot(root / "runs/tuning")
    # Act
    result = evaluate.main(project_root=root, tuning_run_id=tuned["run_id"])
    # Assert
    assert result["comparison_status"] == "no_eligible_days"
    rows = pd.read_parquet(result["predictions_path"])
    assert len(rows) == 576 and np.isfinite(rows["predicted_rrp"]).all()
    assert not rows["is_scored"].any() and rows["actual_rrp"].isna().all()
    assert result["overall_metrics"]["model"] == {"mae": None, "rmse": None}
    assert result["daily_metrics"]["n_null_actual_rrp"].tolist() == [288, 288]
    assert_preserved(before)
    assert len(list((root / "logs").glob("*.success.log"))) == 2


@pytest.mark.parametrize("stage", ["tuning", "evaluation"])
def test_w19_real_final_write_failure_propagates_with_error_log(real_project, monkeypatch, stage):
    """A real workflow failure keeps inspectable evidence without its completion record."""
    # Arrange
    root = real_project.root
    tuned = tune.main(project_root=root) if stage == "evaluation" else None
    before = snapshot(root / "runs") if tuned else {}
    original = model.write_json_atomic
    error = OSError("injected final outcome write failure")
    target = "selection.json" if stage == "tuning" else "overall-metrics.json"
    def write(path, value):
        if path.name == target and (stage == "tuning" or path.parent.parent.name == "evaluation_2024"):
            assert (path.parent / ("candidate-scores.csv" if stage == "tuning" else "predictions.parquet")).is_file()
            raise error
        return original(path, value)
    monkeypatch.setattr(model, "write_json_atomic", write)
    # Act
    with pytest.raises(OSError) as caught:
        if stage == "tuning": tune.main(project_root=root)
        else: evaluate.main(project_root=root, tuning_run_id=tuned["run_id"])
    # Assert
    assert caught.value is error
    directory = next((root / "runs" / ("tuning" if stage == "tuning" else "evaluation_2024")).iterdir())
    assert not (directory / target).exists()
    assert (directory / "settings.json").is_file()
    assert_preserved(before)
    assert len(list((root / "logs").glob("*.error.log"))) == 1
    assert not list((root / "logs").glob("*.running.log"))
