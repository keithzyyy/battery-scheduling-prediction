"""I01-I02: small real fitting/recursion composed with real trading."""

import numpy as np
import pandas as pd

import src.trading as t
from ..conftest import ORIGIN, PARAMETERS


def test_i01_real_two_day_engine_and_trading_compose(small_engine_history, minimal_config, battery, policy, bounded_native_threads):
    """Two real fresh fits produce aligned forecasts and six inspectable strategy rows."""
    # Arrange
    observations = small_engine_history
    before = observations.copy(deep=True)
    origins = (ORIGIN, ORIGIN + pd.Timedelta(days=1))
    # Act
    replay = t.generate_backtest_predictions(observations, origins,
        fitting_start="2022-01-01 00:00+10:00", feature_config=minimal_config,
        model_params=PARAMETERS, verbose=False)
    results = t.run_trading_backtest(origins, battery, policy, replay["prediction_dataset"], observations)
    daily, comparison = t.build_trading_comparison(results)
    # Assert
    predicted = replay["prediction_dataset"]
    assert len(predicted) == 576 and np.isfinite(predicted["predicted_rrp"]).all()
    assert predicted["settlement_date"].iloc[0] == pd.Timestamp("2025-01-01 00:05+10:00")
    assert predicted["settlement_date"].iloc[-1] == pd.Timestamp("2025-01-03 00:00+10:00")
    counts = [day["counts"]["history_rows"] for day in replay["forecasting_diagnostics"]["daily_diagnostics"]]
    assert counts == [864, 1152]
    expected = observations.set_index("settlement_date")["rrp"].reindex(predicted["settlement_date"] - pd.Timedelta(days=1)).to_numpy()
    np.testing.assert_array_equal(predicted["baseline_rrp"].to_numpy(), expected)
    assert len(daily) == 6 and len(comparison) == 2
    assert daily["comparison_eligible"].all()
    pd.testing.assert_frame_equal(observations, before)


def test_i02_future_actuals_cannot_change_first_forecast_or_actions(small_engine_history, minimal_config, battery, policy, bounded_native_threads):
    """Future-value and availability perturbations affect scoring, not earlier choices."""
    # Arrange
    original = small_engine_history
    altered = original.copy(deep=True)
    future = altered["settlement_date"].gt(ORIGIN)
    altered.loc[future, "rrp"] = np.nan
    altered.loc[future, "total_demand"] = 9999.
    outputs = []
    # Act
    for data in (original, altered):
        forecast = t.generate_backtest_predictions(data, (ORIGIN,),
            fitting_start="2022-01-01 00:00+10:00", feature_config=minimal_config,
            model_params=PARAMETERS, verbose=False)
        decisions = t.run_trading_backtest((ORIGIN,), battery, policy, forecast["prediction_dataset"], data)
        outputs.append((forecast["prediction_dataset"], decisions[0]))
    # Assert
    np.testing.assert_array_equal(outputs[0][0]["predicted_rrp"], outputs[1][0]["predicted_rrp"])
    np.testing.assert_array_equal(outputs[0][0]["baseline_rrp"], outputs[1][0]["baseline_rrp"])
    assert outputs[0][1]["schedules"] == outputs[1][1]["schedules"]
    assert outputs[0][1]["scores"]["heuristic"]["realised_margin_status"] == "calculated"
    assert outputs[1][1]["scores"]["heuristic"]["realised_margin_status"] == "missing_actual_prices"
