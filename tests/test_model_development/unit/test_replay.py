"""U18: origin-safe orchestration with controlled fitting/forecast boundaries."""

from copy import deepcopy

import numpy as np
import pandas as pd
import pytest

import src.model_development as model
from ..conftest import ORIGIN, FIVE_MINUTES, FITTING_START


@pytest.fixture
def replay_boundaries(monkeypatch, minimal_config):
    """Record immutable actual prefixes and emit independent daily forecast rows."""
    state = {"fits": [], "forecasts": [], "error_at": None, "error": RuntimeError("synthetic replay failure")}

    def fit(history, *, origin, feature_config, model_params, **kwargs):
        """Capture eligible actuals and settings without consulting future data."""
        state["fits"].append((origin, history.copy(deep=True), feature_config, deepcopy(model_params)))
        if state["error_at"] == "fit": raise state["error"]
        diagnostics = {"origin": origin, "counts": {"history_rows": len(history)},
                       "timings": {}, "availability_summary": pd.DataFrame({"feature": ["rrp_lag_1"]})}
        return model.FittedForecaster(object(), feature_config, origin, 0.), diagnostics

    def forecast(forecaster, history):
        """Return known finite forecasts while preserving their fixed origin."""
        origin = forecaster.origin
        state["forecasts"].append((origin, history.copy(deep=True)))
        if state["error_at"] == "forecast": raise state["error"]
        return pd.DataFrame([{"region": "VIC1", "forecast_origin": origin, "step": step,
                              "interval_start": origin + (step - 1) * FIVE_MINUTES,
                              "settlement_date": origin + step * FIVE_MINUTES, "predicted_rrp": -123.}
                             for step in range(1, 289)])

    monkeypatch.setattr(model, "run_daily_fit", fit)
    monkeypatch.setattr(model, "forecast_operating_day", forecast)
    return state


@pytest.mark.parametrize("gap", [1, 3], ids=["consecutive", "nonconsecutive"])
def test_u18_each_requested_origin_receives_actual_prefix_and_fixed_settings(history_factory, minimal_config, model_parameters, replay_boundaries, gap):
    """Later fits include intervening actuals, never the earlier synthetic predictions."""
    # Arrange
    history = history_factory(first="2022-12-29 00:05+10:00", periods=2016)
    history.loc[0, "rrp"] = np.nan
    before, params = history.copy(deep=True), deepcopy(model_parameters)
    dates = (ORIGIN, ORIGIN + pd.Timedelta(days=gap))
    # Act
    result = model.run_walk_forward(history, dates, fitting_start=FITTING_START,
        feature_config=minimal_config, model_params=model_parameters, verbose=False)
    # Assert
    assert [item[0] for item in replay_boundaries["fits"]] == list(dates)
    for origin, actual_prefix, config, parameters in replay_boundaries["fits"]:
        pd.testing.assert_frame_equal(actual_prefix, history.loc[history["settlement_date"].le(origin)])
        assert config == minimal_config and parameters == params
        assert not actual_prefix["rrp"].eq(-123.).any()
    assert len(result["predictions"]) == 576
    assert set(result) == {"predictions", "daily_metrics", "overall_metrics", "availability_summary",
                           "daily_diagnostics", "origins", "feature_config", "model_params"}
    assert result["predictions"]["forecast_origin"].drop_duplicates().tolist() == list(dates)
    assert all(value >= 0 and np.isfinite(value) for day in result["daily_diagnostics"] for value in day["timings"].values())
    pd.testing.assert_frame_equal(history, before)
    assert model_parameters == params


@pytest.mark.parametrize("origins,start", [
    ((), FITTING_START), ((ORIGIN, ORIGIN), FITTING_START),
    ((ORIGIN + pd.Timedelta(days=1), ORIGIN), FITTING_START),
    (("2023-01-01",), FITTING_START), (("2023-01-01 00:00+11:00",), FITTING_START),
    (("2023-01-01 00:05+10:00",), FITTING_START), ((ORIGIN,), ORIGIN),
])
def test_u18_invalid_schedule_stops_before_fitting(small_engine_history, minimal_config, model_parameters, replay_boundaries, origins, start):
    """Empty, ambiguous or incorrectly clocked replay schedules never start a fit."""
    # Act / Assert: the fixture supplies otherwise valid inputs.
    with pytest.raises((TypeError, ValueError)):
        model.run_walk_forward(small_engine_history, origins, fitting_start=start,
            feature_config=minimal_config, model_params=model_parameters, verbose=False)
    assert not replay_boundaries["fits"] and not replay_boundaries["forecasts"]


@pytest.mark.parametrize("stage", ["fit", "forecast"])
def test_u18_first_origin_failure_stops_later_work(small_engine_history, minimal_config, model_parameters, replay_boundaries, stage):
    """The same boundary exception escapes and no later origin is processed."""
    # Arrange
    replay_boundaries["error_at"] = stage
    # Act / Assert
    with pytest.raises(RuntimeError) as caught:
        model.run_walk_forward(small_engine_history, (ORIGIN, ORIGIN + pd.Timedelta(days=1)),
            fitting_start=FITTING_START, feature_config=minimal_config, model_params=model_parameters, verbose=False)
    assert caught.value is replay_boundaries["error"]
    assert [item[0] for item in replay_boundaries["fits"]] == [ORIGIN]
    assert not replay_boundaries["forecasts"] or replay_boundaries["forecasts"][0][0] == ORIGIN
