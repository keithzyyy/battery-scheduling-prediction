"""U14-U16: observable recursive input state and fixed-origin forecast boundaries."""

from datetime import timedelta

import numpy as np
import pandas as pd
import pytest

from src.model_development import (FeatureConfig, FittedForecaster, construct_prediction_features,
    forecast_operating_day, initialize_forecast_state)
from ..conftest import ORIGIN, FIVE_MINUTES


class IncrementingPredictor:
    """Make recursive substitution transparent by returning the previous price plus one."""
    def __init__(self):
        """Collect independent observable predictor rows for assertions."""
        self.rows = []

    def predict(self, X):
        """Record one selected input vector and return exactly one finite prediction."""
        self.rows.append(X.copy(deep=True))
        return np.array([X["rrp_lag_1"].iloc[0] + 1.])


def test_u14_state_isolation_frozen_profiles_and_target_relative_demand(history_factory):
    """Only price context advances; profiles/demand stay actual and another state stays intact."""
    # Arrange
    prices = np.full(289, 40.)
    prices[1:13] = [10., 20., 30.] * 4
    prices[-1] = 50.
    history = history_factory(first="2022-12-31 00:00+10:00", prices=prices)
    before = history.copy(deep=True)
    config = FeatureConfig(price_lags=(1,), price_window=4, condition_window=4,
                           calendar_profile_keys=("hour_interval_start",))
    forecaster = FittedForecaster(object(), config, ORIGIN, 0.)
    first = initialize_forecast_state(history, forecaster)
    independent = initialize_forecast_state(history, forecaster)
    # Act
    X1 = construct_prediction_features(first, ORIGIN + FIVE_MINUTES)
    first.append_predicted_price(ORIGIN + FIVE_MINUTES, 60.)
    X2 = construct_prediction_features(first, ORIGIN + 2 * FIVE_MINUTES)
    # Assert
    assert X1["rrp_lag_1"].iloc[0] == 50 and X2["rrp_lag_1"].iloc[0] == 60
    assert X1["demand_lag_1d"].iloc[0] == 1003
    assert X2["demand_lag_1d"].iloc[0] == 1006
    for X in (X1, X2):
        assert X["rrp_profile_count"].iloc[0] == 12
        assert X["rrp_profile_mean"].iloc[0] == X["rrp_profile_median"].iloc[0] == 20
    pd.testing.assert_frame_equal(construct_prediction_features(independent, ORIGIN + FIVE_MINUTES), X1)
    for step in range(2, 288):
        first.append_predicted_price(ORIGIN + step * FIVE_MINUTES, 60.)
    last = construct_prediction_features(first, ORIGIN + timedelta(days=1))
    assert last["demand_lag_1d"].iloc[0] == history["total_demand"].iloc[-1]
    unseen_config = FeatureConfig(price_lags=(1,), price_window=4, condition_window=4)
    unseen = initialize_forecast_state(history, FittedForecaster(object(), unseen_config, ORIGIN, 0.))
    X = construct_prediction_features(unseen, ORIGIN + FIVE_MINUTES)
    assert X["rrp_profile_count"].iloc[0] == 0 and pd.isna(X["rrp_profile_mean"].iloc[0])
    pd.testing.assert_frame_equal(history, before)


def test_u15_forecast_all_288_targets_recursively(small_engine_history, small_engine_settings):
    """A last actual price of 50 yields 51 through 338 at one unchanged midnight origin."""
    # Arrange
    history = small_engine_history.loc[small_engine_history["settlement_date"].le(ORIGIN)].copy()
    history.iloc[-1, history.columns.get_loc("rrp")] = 50.
    before = history.copy(deep=True)
    predictor = IncrementingPredictor()
    config = small_engine_settings["feature_config"]
    forecaster = FittedForecaster(predictor, config, ORIGIN, 0.)
    # Act
    result = forecast_operating_day(forecaster, history)
    # Assert
    np.testing.assert_array_equal(result["predicted_rrp"], np.arange(51., 339.))
    assert result["forecast_origin"].eq(ORIGIN).all()
    assert result["step"].tolist() == list(range(1, 289))
    assert result["interval_start"].iloc[0] == ORIGIN
    assert result["interval_start"].iloc[-1] == ORIGIN + timedelta(hours=23, minutes=55)
    assert result["settlement_date"].iloc[0] == ORIGIN + FIVE_MINUTES
    assert result["settlement_date"].iloc[-1] == ORIGIN + timedelta(days=1)
    assert set(result) == {"region", "forecast_origin", "step", "interval_start", "settlement_date", "predicted_rrp"}
    assert all(tuple(X) == config.predictor_columns() for X in predictor.rows)
    assert all(X["hour_interval_start"].cat.categories.tolist() == list(range(24)) for X in predictor.rows)
    assert predictor.rows[-1]["demand_lag_1d"].iloc[0] == history["total_demand"].iloc[-1]
    pd.testing.assert_frame_equal(history, before)


@pytest.mark.parametrize("problem", ["stale", "gap", "skip", "repeat", "nan", "infinite", "overflow"])
def test_u16_invalid_state_transitions_preserve_next_observable_features(small_engine_history, minimal_config, problem):
    """Invalid initialization/progress is rejected before corrupting a valid next-step row."""
    # Arrange
    history = small_engine_history.loc[small_engine_history["settlement_date"].le(ORIGIN)].copy()
    forecaster = FittedForecaster(object(), minimal_config, ORIGIN, 0.)
    before = history.copy(deep=True)
    # Act / Assert
    if problem in ("stale", "gap"):
        invalid = history.iloc[:-1] if problem == "stale" else history.drop(index=history.index[2])
        with pytest.raises(Exception): initialize_forecast_state(invalid, forecaster)
    else:
        state = initialize_forecast_state(history, forecaster)
        if problem == "overflow":
            for step in range(1, 289): state.append_predicted_price(ORIGIN + step * FIVE_MINUTES, 1.)
            with pytest.raises(Exception): state.append_predicted_price(ORIGIN + 289 * FIVE_MINUTES, 1.)
            with pytest.raises(Exception): construct_prediction_features(state, ORIGIN + 289 * FIVE_MINUTES)
        else:
            step = 1
            if problem == "repeat":
                state.append_predicted_price(ORIGIN + FIVE_MINUTES, 1.)
                step = 2
            next_end = ORIGIN + step * FIVE_MINUTES
            expected = construct_prediction_features(state, next_end)
            target = next_end + FIVE_MINUTES if problem == "skip" else ORIGIN + FIVE_MINUTES
            value = np.nan if problem == "nan" else np.inf if problem == "infinite" else 1.
            with pytest.raises(Exception): state.append_predicted_price(target, value)
            pd.testing.assert_frame_equal(construct_prediction_features(state, next_end), expected)
    pd.testing.assert_frame_equal(history, before)


@pytest.mark.parametrize("prediction", [np.array([np.nan]), np.array([np.inf]), np.array([1., 2.]), np.array(1.)],
                         ids=["nan", "infinite", "multiple", "scalar"])
def test_u16_invalid_estimator_output_stops_rollout(small_engine_history, minimal_config, prediction):
    """No fabricated complete forecast is returned after a nonfinite/non-singleton output."""
    # Arrange
    class Predictor:
        """Return a controlled invalid estimator result."""
        def predict(self, X):
            """Expose exactly the malformed output selected by this case."""
            return prediction
    history = small_engine_history.loc[small_engine_history["settlement_date"].le(ORIGIN)].copy()
    # Act / Assert
    with pytest.raises(Exception):
        forecast_operating_day(FittedForecaster(Predictor(), minimal_config, ORIGIN, 0.), history)


def test_u16_estimator_exception_propagates_without_later_predictions(small_engine_history, minimal_config):
    """A second-step prediction error escapes unchanged and no third target is attempted."""
    # Arrange
    problem, seen = RuntimeError("synthetic prediction failure"), []

    class Predictor:
        """Succeed once, then fail at the external prediction boundary."""
        def predict(self, X):
            """Record independent inputs and stop on the second requested target."""
            seen.append(X.copy(deep=True))
            if len(seen) == 2: raise problem
            return np.array([50.])

    history = small_engine_history.loc[small_engine_history["settlement_date"].le(ORIGIN)].copy()
    # Act / Assert
    with pytest.raises(RuntimeError) as caught:
        forecast_operating_day(FittedForecaster(Predictor(), minimal_config, ORIGIN, 0.), history)
    assert caught.value is problem and len(seen) == 2
