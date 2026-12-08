"""U05/U13-U15: observable coordination and information boundaries."""

from copy import deepcopy
from unittest.mock import Mock

import numpy as np
import pandas as pd
import pytest

import src.trading as t
from ..conftest import ORIGIN


def test_u05_retrieval_ignores_actual_scoring_flags(price_day_factory):
    """Forecast retrieval is independent of later actual values and scoring flags."""
    # Arrange
    frame = price_day_factory().rename(columns={"forecast_rrp": "predicted_rrp"})
    frame = frame.assign(forecast_origin=ORIGIN, baseline_rrp=20., actual_rrp=np.nan, is_scored=False)
    extra = frame.assign(
        forecast_origin=ORIGIN + pd.Timedelta(days=1),
        settlement_date=frame["settlement_date"] + pd.Timedelta(days=1),
    )
    source = pd.concat([frame, extra], ignore_index=True)
    before = source.copy(deep=True)
    # Act
    predictions = t.get_predictions(source, ORIGIN)
    predictions["hgb"].iloc[0, 1] = -999.
    # Assert
    assert set(predictions) == {"hgb", "baseline"}
    assert set(predictions["hgb"]) == {"settlement_date", "forecast_rrp"}
    assert len(predictions["hgb"]) == 288 and predictions["baseline"]["forecast_rrp"].eq(20.).all()
    pd.testing.assert_frame_equal(source, before)
    assert t.get_predictions(source, ORIGIN + pd.Timedelta(days=3))["hgb"].empty


def test_u05_actuals_include_first_and_final_endings(price_day_factory):
    """Actual extraction keeps nulls but does not manufacture missing rows."""
    # Arrange
    observations = price_day_factory(column="rrp", reverse=True)
    observations.loc[1, "rrp"] = np.nan
    boundary = pd.DataFrame({"settlement_date": [ORIGIN, ORIGIN + pd.Timedelta(days=1, minutes=5)], "rrp": [999., 999.]})
    source = pd.concat([observations, boundary], ignore_index=True)
    before = source.copy(deep=True)
    # Act
    actuals = t.get_actual_prices(source, ORIGIN)
    # Assert
    assert len(actuals) == 288 and actuals["settlement_date"].is_monotonic_increasing
    assert actuals["settlement_date"].iloc[0] == ORIGIN + pd.Timedelta(minutes=5)
    assert actuals["settlement_date"].iloc[-1] == ORIGIN + pd.Timedelta(days=1)
    assert pd.isna(actuals["actual_rrp"].iloc[1])
    pd.testing.assert_frame_equal(source, before)
    assert len(t.get_actual_prices(source.loc[source['settlement_date'].ne(ORIGIN + pd.Timedelta(minutes=15))], ORIGIN)) == 287


def test_u13_freeze_three_actions_before_retrieving_actuals(monkeypatch, battery, policy, frozen_trade):
    """The orchestrator reveals actuals only after all three decisions are frozen."""
    # Arrange
    events, snapshots = [], []
    def forecasts(data, origin):
        """Return narrow independent price inputs."""
        events.append((origin, "forecasts"))
        return {"hgb": "H", "baseline": "B"}
    def select(frame, origin, policy, energy, *, battery):
        """Capture immutable arguments at the decision boundary."""
        events.append((origin, frame))
        snapshots.append(deepcopy(energy))
        return dict(frozen_trade, origin=origin)
    def fixed(origin, policy, energy, *, battery):
        """Freeze the third strategy before actual retrieval."""
        events.append((origin, "fixed"))
        return dict(frozen_trade, origin=origin)
    def actuals(data, origin):
        """Observe when the future-containing actual dataset is accessed."""
        events.append((origin, "actuals"))
        return "actuals"
    monkeypatch.setattr(t, "get_predictions", forecasts)
    monkeypatch.setattr(t, "select_schedule", select)
    monkeypatch.setattr(t, "select_fixed_schedule", fixed)
    monkeypatch.setattr(t, "get_actual_prices", actuals)
    monkeypatch.setattr(t, "score_schedule", lambda *a, **k: {"marker": "score"})
    origins = (ORIGIN, ORIGIN + pd.Timedelta(days=3))
    # Act
    results = t.run_trading_backtest(origins, battery, policy, "predictions", "observations")
    # Assert
    for origin in origins:
        assert [name for day, name in events if day == origin] == ["forecasts", "H", "B", "fixed", "actuals"]
    assert [row["origin"] for row in results] == list(origins)
    assert all(set(row["scores"]) == {"hgb", "baseline", "heuristic"} for row in results)
    assert snapshots[0] == {1.: 1., 2.: 2., 3.: pytest.approx(2/.95)}


def test_u13_failure_stops_later_origins(monkeypatch, battery, policy):
    """An escaping selection failure cannot turn into a partial successful replay."""
    failure = RuntimeError("selection")
    seen = []
    monkeypatch.setattr(t, "get_predictions", lambda dataset, origin: seen.append(origin) or {"hgb": None, "baseline": None})
    monkeypatch.setattr(t, "select_schedule", Mock(side_effect=failure))
    with pytest.raises(RuntimeError) as caught:
        t.run_trading_backtest((ORIGIN, ORIGIN + pd.Timedelta(days=1)), battery, policy, None, None)
    assert caught.value is failure and seen == [ORIGIN]


@pytest.mark.parametrize("missing", ["past", "target", "none"])
def test_u14_baseline_uses_past_actuals_independently(final_boundary, missing):
    """Missing actuals and baseline inputs do not suppress complete HGB forecasts."""
    # Arrange
    data = final_boundary.observations.copy()
    target = ORIGIN + pd.Timedelta(minutes=5)
    if missing != "none":
        key = target - pd.Timedelta(days=1) if missing == "past" else target
        data.loc[data["settlement_date"].eq(key), "rrp"] = np.nan
    before = data.copy(deep=True)
    # Act
    result = t.generate_backtest_predictions(data, (ORIGIN,), fitting_start=final_boundary.inputs["fitting_start"],
        feature_config=final_boundary.inputs["feature_config"], model_params=final_boundary.inputs["parameters"], verbose=False)
    rows = result["prediction_dataset"]
    # Assert
    assert len(rows) == 288 and rows["predicted_rrp"].notna().all()
    assert (pd.isna(rows["baseline_rrp"].iloc[0])) == (missing == "past")
    assert (pd.isna(rows["actual_rrp"].iloc[0])) == (missing == "target")
    if missing != "past": assert rows["baseline_rrp"].iloc[0] == 70.
    assert rows["baseline_rrp"].iloc[-1] == 70.
    kwargs = final_boundary.engine.call_args.kwargs
    assert kwargs["feature_config"] == final_boundary.inputs["feature_config"]
    assert kwargs["model_params"] == final_boundary.inputs["parameters"]
    assert kwargs["retain_details"] is False
    pd.testing.assert_frame_equal(data, before)


def test_u14_engine_failure_propagates(final_boundary):
    """The wrapper does not manufacture missing forecasts after an engine failure."""
    failure = RuntimeError("engine")
    final_boundary.engine.side_effect = failure
    with pytest.raises(RuntimeError) as caught:
        t.generate_backtest_predictions(final_boundary.observations, (ORIGIN,),
            fitting_start=final_boundary.inputs["fitting_start"], feature_config=final_boundary.inputs["feature_config"],
            model_params=final_boundary.inputs["parameters"])
    assert caught.value is failure


def test_u15_memory_mode_preserves_results_without_writers(final_boundary, monkeypatch):
    """Default execution produces inspectable tables without allocating artifacts."""
    # Arrange
    allocate = Mock(side_effect=AssertionError("unexpected directory allocation"))
    writer = Mock(side_effect=AssertionError("unexpected writer"))
    monkeypatch.setattr(t.modelling, "_new_model_run", allocate)
    monkeypatch.setattr(t, "write_json_atomic", writer)
    before = deepcopy(final_boundary.inputs)
    # Act
    result = t.run_final_backtest(**final_boundary.kwargs)
    # Assert
    assert len(result["prediction_dataset"]) == 288 and len(result["daily_trades"]) == 3
    assert len(result["comparison"]) == 1 and "run_directory" not in result
    assert result["source_versions"] == before["source_versions"]
    assert result["settings"]["parameters"] == before["parameters"]
    assert not allocate.called and not writer.called
    assert not list(final_boundary.root.iterdir())
    pd.testing.assert_frame_equal(final_boundary.observations, before["observed_dataset"])


@pytest.mark.parametrize("changes", [{"origins": ()}, {"origins": ("2024-01-01 00:00+10:00",)}, {"save_artifacts": "true"}])
def test_u15_invalid_final_request_precedes_source_access(final_boundary, changes):
    """Invalid schedules or saving flags cannot launch input loading."""
    with pytest.raises(Exception):
        t.run_final_backtest(**{**final_boundary.kwargs, **changes})
    assert not final_boundary.loader.called


@pytest.mark.parametrize("stage", ["load_backtest_inputs", "generate_backtest_predictions", "run_trading_backtest", "build_trading_comparison"])
def test_u15_orchestrator_failures_keep_original_exception(final_boundary, monkeypatch, stage):
    """A stage failure remains visible instead of triggering a replacement run."""
    failure = RuntimeError(stage)
    monkeypatch.setattr(t, stage, Mock(side_effect=failure))
    with pytest.raises(RuntimeError) as caught:
        t.run_final_backtest(**final_boundary.kwargs)
    assert caught.value is failure
