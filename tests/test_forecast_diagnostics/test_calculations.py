"""Focused temporal, scoring and fixed-input importance contracts (D04-D11/D15)."""

from copy import deepcopy
from dataclasses import replace
from unittest.mock import Mock

import numpy as np
import pandas as pd
import pytest
from sklearn.ensemble import HistGradientBoostingRegressor

from src import forecast_diagnostics as diagnostics
from src import model_development as modelling


def test_daily_prediction_order_cutoff_and_missing_positions(diagnostic_case, controlled_fit):
    """Fit only through midnight; reveal target prices afterward and preserve null slots."""
    # Arrange: one unknown outcome also removes the following benchmark input.
    case = diagnostic_case
    inputs = case.inputs
    config = replace(inputs["feature_config"], price_window=2, price_statistics=("mean",),
                     demand_lags_days=(1,), condition_window=2, price_conditions=("negative",),
                     calendar_profile_keys=("hour_interval_start",))
    inputs["feature_config"] = config
    times = inputs["observations"]["settlement_date"]
    for step, price in ((2, 30.), (3, np.nan)):
        target = case.origin + pd.Timedelta(minutes=5 * step)
        inputs["observations"].loc[times.eq(target), "rrp"] = price
        mask = inputs["saved_predictions"]["settlement_date"].eq(target)
        inputs["saved_predictions"].loc[mask, "actual_rrp"] = price
    saved = inputs["saved_predictions"]
    saved["error"] = saved["predicted_rrp"] - saved["actual_rrp"]
    saved["is_scored"] = saved["actual_rrp"].notna()
    before = inputs["observations"].copy(deep=True)
    params_before = deepcopy(inputs["parameters"])

    # Act: preserve production feature construction and both 288-step loops.
    result = diagnostics.diagnose_operating_day(inputs, case.origin, n_repeats=1)

    # Assert: a current target cannot influence its own prediction or the fit.
    assert len(controlled_fit) == 1
    fit = controlled_fit[0]
    assert len(fit.history) == 864
    assert fit.history["settlement_date"].max() == case.origin
    assert fit.history["rrp"].eq(10.).all()
    assert fit.parameters == params_before
    day = result["predictions"]
    assert len(day) == 288 and day["forecast_origin"].eq(case.origin).all()
    assert day["settlement_date"].iloc[-1] == case.origin + pd.Timedelta(days=1)
    assert day["recursive_rrp"].iloc[:4].tolist() == [11., 12., 13., 14.]
    assert day["actual_fed_rrp"].iloc[:4].tolist() == [11., 21., 31., 1.]
    assert day["previous_actual_rrp"].iloc[0] == 10.
    assert day["is_pfi_scored"].iloc[:4].tolist() == [True, True, False, True]
    assert day["is_benchmark_scored"].iloc[:4].tolist() == [True, True, False, False]
    assert day["actual_fed_information_cutoff"].equals(day["settlement_date"] - pd.Timedelta(minutes=5))
    rows = fit.model.seen
    pd.testing.assert_frame_equal(rows[0], rows[288])
    assert rows[289]["rrp_mean_2"].iloc[0] == 15.
    assert rows[290]["rrp_mean_2"].iloc[0] == 25.
    assert pd.isna(rows[291]["rrp_lag_1"].iloc[0])
    assert pd.isna(rows[291]["rrp_mean_2"].iloc[0])
    for step in (0, 1, 100, 287):
        for column in ("demand_lag_1d", "rrp_profile_count", "rrp_profile_mean", "rrp_profile_median"):
            assert rows[step][column].iloc[0] == rows[288 + step][column].iloc[0]
    assert rows[0]["hour_interval_start"].cat.categories.tolist() == list(range(24))
    metrics = result["daily_metrics"].iloc[0]
    assert metrics["n_pfi_scored"] == 287 and metrics["n_benchmark_scored"] == 286
    pd.testing.assert_frame_equal(inputs["observations"], before)
    assert inputs["parameters"] == params_before


@pytest.mark.parametrize("problem", ["price", "target_identity"])
def test_reconstruction_disagreement_stops_later_analysis(diagnostic_case, controlled_fit, monkeypatch, problem):
    """A different reconstructed forecast cannot proceed to actual-fed interpretation."""
    # Arrange
    inputs = diagnostic_case.inputs
    if problem == "price":
        inputs["saved_predictions"].loc[5, "predicted_rrp"] += 1.
    else:
        inputs["saved_predictions"].loc[5, "region"] = "NSW1"
    actual_fed = Mock(side_effect=AssertionError("Actual-fed must not run after disagreement"))
    importance = Mock(side_effect=AssertionError("Importance must not run after disagreement"))
    monkeypatch.setattr(diagnostics, "_capture_actual_fed", actual_fed)
    monkeypatch.setattr(diagnostics, "_importance", importance)

    # Act
    with pytest.raises(ValueError, match="reconstruct|identit"):
        diagnostics.diagnose_operating_day(inputs, diagnostic_case.origin, n_repeats=1)

    # Assert
    actual_fed.assert_not_called()
    importance.assert_not_called()
    assert len(controlled_fit) == 1


@pytest.mark.parametrize("value,accepted", [(100.000001, True), (100.000100, False), (np.nan, False)])
def test_reconstruction_tolerance_uses_saved_price(diagnostic_case, value, accepted):
    """Allow tiny numerical differences against the saved reference, never missing forecasts."""
    saved = diagnostic_case.inputs["saved_predictions"].iloc[:288].copy()
    saved["predicted_rrp"] = 100.
    reconstruction = saved.rename(columns={"predicted_rrp": "recursive_rrp"})
    reconstruction["recursive_rrp"] = value

    if accepted:
        assert diagnostics._verify_reconstruction(reconstruction, saved) == pytest.approx(.000001)
    else:
        with pytest.raises(ValueError, match="finite|disagrees"):
            diagnostics._verify_reconstruction(reconstruction, saved)


def test_three_method_metrics_use_one_common_population():
    """Errors -3 and +4 give MAE 3.5 and RMSE sqrt(12.5); excluded values contribute nothing."""
    # Arrange
    day = pd.DataFrame({
        "forecast_origin": [pd.Timestamp("2025-01-01 00:00+10:00")] * 4,
        "actual_rrp": [10., 10., np.nan, 10.], "previous_actual_rrp": [7., 14., 0., np.nan],
        "is_pfi_scored": [True, True, False, True], "is_benchmark_scored": [True, True, False, False],
        **{f"{method}_error": [-3., 4., np.nan, 9999.] for method in ("recursive", "actual_fed", "previous_actual")},
    })

    # Act
    metrics = diagnostics._daily_metrics(day)

    # Assert
    assert metrics["n_pfi_scored"] == 3 and metrics["n_benchmark_scored"] == 2
    for method in ("recursive", "actual_fed", "previous_actual"):
        assert metrics[f"{method}_mae_aud_per_mwh"] == 3.5
        assert metrics[f"{method}_rmse_aud_per_mwh"] == pytest.approx(np.sqrt(12.5))


def test_importance_is_repeatable_and_spread_uses_scored_rows(small_config, parameters):
    """Real fixed-table shuffles preserve inputs and exclude an unscored extreme from input SD."""
    # Arrange: constant category has zero importance; lag one varies on scored rows.
    origin = pd.Timestamp("2025-01-01 00:00+10:00")
    ends = pd.date_range(origin + pd.Timedelta(minutes=5), periods=5, freq="5min")
    X = pd.DataFrame({"hour_interval_start": pd.Categorical([0] * 5, categories=range(24)),
                      "rrp_lag_1": [1., 3., 5., 7., 999.]}, index=ends)
    signal = np.linspace(1., 7., 100)
    train = pd.DataFrame({"hour_interval_start": pd.Categorical([0] * 100, categories=range(24)),
                          "rrp_lag_1": signal})
    model = HistGradientBoostingRegressor(**parameters).fit(train, signal)
    forecaster = modelling.FittedForecaster(model, small_config, origin, 0.)
    predicted = model.predict(X)
    predictions = pd.DataFrame({"settlement_date": ends, "actual_rrp": [1., 3., 5., 7., np.nan],
                                "recursive_rrp": predicted, "actual_fed_rrp": predicted,
                                "is_pfi_scored": [True, True, True, True, False]})
    before = X.copy(deep=True)

    # Act
    first = diagnostics._importance(forecaster, {"recursive": X, "actual_fed": X}, predictions,
                                    n_repeats=3, random_state=42)
    second = diagnostics._importance(forecaster, {"recursive": X, "actual_fed": X}, predictions,
                                     n_repeats=3, random_state=42)

    # Assert: sample SD for 1,3,5,7 is sqrt(20/3), regardless of the excluded 999.
    pd.testing.assert_frame_equal(first, second)
    pd.testing.assert_frame_equal(before, X)
    np.testing.assert_array_equal(model.predict(X), predicted)
    lag = first.loc[first["feature"].eq("rrp_lag_1")]
    category = first.loc[first["feature"].eq("hour_interval_start")]
    assert lag["input_std"].tolist() == pytest.approx([np.sqrt(20 / 3)] * 2)
    assert lag["mean_mae_increase_aud_per_mwh"].gt(0.).all()
    assert first["n_scored"].eq(4).all()
    assert (first["input_nonmissing_count"] + first["input_missing_count"]).eq(4).all()
    assert category["input_std"].isna().all()
    assert category["mean_mae_increase_aud_per_mwh"].eq(0.).all()
    assert category["std_mae_increase_aud_per_mwh"].eq(0.).all()


def test_no_observed_targets_preserves_predictions_without_shuffling(diagnostic_case, controlled_fit, monkeypatch):
    """An unobserved day keeps forecasts and feature identities with unavailable diagnostics."""
    # Arrange
    inputs = diagnostic_case.inputs
    origin = diagnostic_case.origin
    mask = inputs["observations"]["settlement_date"].gt(origin)
    inputs["observations"].loc[mask, "rrp"] = np.nan
    saved = inputs["saved_predictions"]
    saved["actual_rrp"] = np.nan
    saved["error"] = np.nan
    saved["is_scored"] = False
    shuffle = Mock(side_effect=AssertionError("No outcomes means no shuffling"))
    monkeypatch.setattr(diagnostics, "permutation_importance", shuffle)

    # Act
    result = diagnostics.diagnose_operating_day(inputs, origin, n_repeats=1)

    # Assert
    assert len(result["predictions"]) == 288
    assert np.isfinite(result["predictions"][["recursive_rrp", "actual_fed_rrp"]]).all().all()
    row = result["daily_metrics"].iloc[0]
    assert row["metrics_status"] == "no_common_targets" and row["n_pfi_scored"] == 0
    importance = result["importance"]
    assert len(importance) == 2 * len(inputs["feature_config"].predictor_columns())
    assert importance["importance_status"].eq("no_observed_targets").all()
    assert importance["importance_explanation"].notna().all()
    assert importance["mean_mae_increase_aud_per_mwh"].isna().all()
    assert importance["input_std"].isna().all() and importance["constant_on_scored_rows"].isna().all()
    assert importance["input_nonmissing_count"].eq(0).all()
    shuffle.assert_not_called()


def test_small_real_hgb_composes_with_both_captured_sequences(diagnostic_case, parameters):
    """A real refit reconstructs its saved forecast and produces aligned diagnostic tables."""
    # Arrange: build original forecasts using the public production engine.
    inputs = diagnostic_case.inputs
    origin = diagnostic_case.origin
    history = modelling.get_history_at_origin(inputs["observations"], origin)
    forecaster, _ = modelling.run_daily_fit(history, origin=origin, fitting_start=inputs["fitting_start"],
        feature_config=inputs["feature_config"], model_params=parameters, verbose=False)
    saved = modelling.forecast_operating_day(forecaster, history)
    lookup = inputs["observations"].set_index("settlement_date")["rrp"]
    saved["actual_rrp"] = lookup.reindex(saved["settlement_date"]).to_numpy()
    saved["actual_row_present"] = True
    saved["is_scored"] = True
    saved["error"] = saved["predicted_rrp"] - saved["actual_rrp"]
    inputs["saved_predictions"] = saved
    before = inputs["observations"].copy(deep=True)

    # Act
    result = diagnostics.diagnose_operating_day(inputs, origin, n_repeats=1)

    # Assert: validate composition, not a required improvement in model accuracy.
    day = result["predictions"]
    assert len(day) == 288 and not day.duplicated(["forecast_origin", "region", "settlement_date"]).any()
    assert day["recursive_rrp"].iloc[0] == day["actual_fed_rrp"].iloc[0]
    assert result["daily_metrics"].iloc[0]["reconstruction_max_abs_difference_aud_per_mwh"] == 0.
    assert result["importance"]["n_scored"].eq(288).all()
    assert set(result) == {"predictions", "daily_metrics", "importance"}
    pd.testing.assert_frame_equal(before, inputs["observations"])
