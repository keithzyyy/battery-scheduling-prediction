"""I01-I04: real fitting/recursive/scoring composition on independent small histories."""

from copy import deepcopy
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
from threadpoolctl import threadpool_limits

import src.model_development as model
from ..conftest import ORIGIN, FIVE_MINUTES


@pytest.fixture(autouse=True)
def bounded_native_threads():
    """Bound real-fit native parallelism without imposing runtime acceptance limits."""
    with threadpool_limits(limits=1):
        yield


@pytest.fixture
def real_fit_spy(monkeypatch):
    """Observe independent X/y/model snapshots while performing the real estimator operations."""
    state = SimpleNamespace(fits=[], prediction_inputs={})
    original_fit = model.HistGradientBoostingRegressor.fit
    original_predict = model.HistGradientBoostingRegressor.predict

    def fit(estimator, X, y, *args, **kwargs):
        """Capture inputs and delegate to the real native fit without substituting it."""
        state.fits.append((estimator, X.copy(deep=True), np.array(y, copy=True)))
        return original_fit(estimator, X, y, *args, **kwargs)

    def predict(estimator, X, *args, **kwargs):
        """Capture each fitted estimator's first real prediction schema."""
        if id(estimator) not in state.prediction_inputs:
            state.prediction_inputs[id(estimator)] = X.copy(deep=True)
        return original_predict(estimator, X, *args, **kwargs)

    monkeypatch.setattr(model.HistGradientBoostingRegressor, "fit", fit)
    monkeypatch.setattr(model.HistGradientBoostingRegressor, "predict", predict)
    return state


def assert_forecast_population(result, origins):
    """Check independent interval identities and typed finite forecasts for each day."""
    rows = result["predictions"]
    expected_ends = [origin + step * FIVE_MINUTES for origin in origins for step in range(1, 289)]
    assert rows["settlement_date"].tolist() == expected_ends
    assert rows["interval_start"].tolist() == [end - FIVE_MINUTES for end in expected_ends]
    assert rows["forecast_origin"].tolist() == [origin for origin in origins for _ in range(288)]
    assert rows["step"].tolist() == list(range(1, 289)) * len(origins)
    assert len(rows) == 288 * len(origins)
    assert rows["predicted_rrp"].dtype == np.dtype("float64")
    assert np.isfinite(rows["predicted_rrp"]).all()
    assert not rows.duplicated(["forecast_origin", "region", "settlement_date"]).any()


def assert_actual_fit_labels(capture, source, origin, fitting_start):
    """Compare the observed fitting operation to eligible actual source rows."""
    _, X, y = capture
    expected = source.loc[source["settlement_date"].le(origin) &
                          source["interval_start"].ge(fitting_start) & source["rrp"].notna()]
    pd.testing.assert_index_equal(X.index, expected.index)
    np.testing.assert_array_equal(y, expected["rrp"].to_numpy())


def test_i01_two_real_consecutive_daily_fits(small_engine_history, small_engine_settings, real_fit_spy):
    """Two daily models produce 576 aligned finite forecasts with shared categorical representation."""
    # Arrange
    source = small_engine_history
    before = source.copy(deep=True)
    parameters = deepcopy(small_engine_settings["model_params"])
    origins = (ORIGIN, ORIGIN + pd.Timedelta(days=1))
    # Act
    result = model.run_walk_forward(source, origins, **small_engine_settings, retain_details=True)
    # Assert
    assert_forecast_population(result, origins)
    assert [d["counts"]["history_rows"] for d in result["daily_diagnostics"]] == [864, 1152]
    assert [d["counts"]["fitting_rows"] for d in result["daily_diagnostics"]] == [864, 1152]
    assert result["daily_metrics"]["n_scored"].tolist() == [288, 288]
    assert result["overall_metrics"]["n_scored"].iloc[0] == 576
    assert len(real_fit_spy.fits) == 2 and real_fit_spy.fits[0][0] is not real_fit_spy.fits[1][0]
    config = small_engine_settings["feature_config"]
    for capture, origin in zip(real_fit_spy.fits, origins):
        estimator, X, _ = capture
        assert_actual_fit_labels(capture, source, origin, small_engine_settings["fitting_start"])
        prediction_X = real_fit_spy.prediction_inputs[id(estimator)]
        assert tuple(X) == tuple(prediction_X) == config.predictor_columns()
        for name, categories in (("hour_interval_start", range(24)),
                                 ("day_of_week_interval_start", range(7)), ("month_interval_start", range(1, 13))):
            assert X[name].cat.categories.tolist() == list(categories)
            assert X[name].dtype == prediction_X[name].dtype
    for day in result["daily_diagnostics"]:
        assert "eligibility" in day and "availability_details" in day
        assert all(np.isfinite(value) and value >= 0 for value in day["timings"].values())
    actual_lookup = source.set_index("settlement_date")["rrp"]
    np.testing.assert_array_equal(result["predictions"]["actual_rrp"], actual_lookup.reindex(result["predictions"]["settlement_date"]))
    errors = result["predictions"]["predicted_rrp"].to_numpy() - result["predictions"]["actual_rrp"].to_numpy()
    assert result["overall_metrics"]["mae"].iloc[0] == pytest.approx(np.abs(errors).mean())
    assert result["overall_metrics"]["rmse"].iloc[0] == pytest.approx(np.sqrt((errors ** 2).mean()))
    pd.testing.assert_frame_equal(source, before)
    assert small_engine_settings["model_params"] == parameters


def test_i02_nonconsecutive_origins_include_intervening_actuals(history_factory, small_engine_settings, real_fit_spy):
    """The 4 January fit sees all intervening actual days despite no forecasts for 2/3 January."""
    # Arrange
    positions = np.arange(2016)
    source = history_factory(first="2022-12-29 00:05+10:00",
        prices=20 + 5 * np.sin(positions / 17) + positions % 97 / 10, demand=1000 + (positions % 73) * 3)
    before = source.copy(deep=True)
    origins = (ORIGIN, ORIGIN + pd.Timedelta(days=3))
    # Act
    result = model.run_walk_forward(source, origins, **small_engine_settings)
    # Assert
    assert_forecast_population(result, origins)
    assert [d["counts"]["history_rows"] for d in result["daily_diagnostics"]] == [864, 1728]
    assert len(real_fit_spy.fits) == 2 and real_fit_spy.fits[0][0] is not real_fit_spy.fits[1][0]
    for capture, origin in zip(real_fit_spy.fits, origins):
        assert_actual_fit_labels(capture, source, origin, small_engine_settings["fitting_start"])
    assert result["predictions"]["forecast_origin"].drop_duplicates().tolist() == list(origins)
    assert all("eligibility" not in day for day in result["daily_diagnostics"])
    pd.testing.assert_frame_equal(source, before)


@pytest.mark.parametrize("case", ["source_nulls", "absent_future_row", "all_null_future"])
def test_i03_missingness_survives_real_fitting_recursion_and_scoring(small_engine_history, small_engine_settings, real_fit_spy, case):
    """Missing labels retain positions, finite forecasts and explicit unscored-outcome counts."""
    # Arrange
    source = small_engine_history.copy(deep=True)
    origins = (ORIGIN,)
    if case == "source_nulls":
        source.loc[[100, 900], "rrp"] = np.nan
        origins += (ORIGIN + pd.Timedelta(days=1),)
    elif case == "absent_future_row":
        source = source.drop(index=900)
    else:
        source.loc[source["settlement_date"].gt(ORIGIN) &
                   source["settlement_date"].le(ORIGIN + pd.Timedelta(days=1)), "rrp"] = np.nan
    before = source.copy(deep=True)
    # Act
    result = model.run_walk_forward(source, origins, **small_engine_settings)
    # Assert
    assert_forecast_population(result, origins)
    first = result["daily_metrics"].iloc[0]
    if case == "source_nulls":
        assert [d["counts"]["fitting_rows"] for d in result["daily_diagnostics"]] == [863, 1150]
        assert [d["counts"]["missing_targets_excluded"] for d in result["daily_diagnostics"]] == [1, 2]
        assert first["n_scored"] == 287 and first["n_null_actual_rrp"] == 1
        assert real_fit_spy.fits[0][1].isna().any().any()
    elif case == "absent_future_row":
        assert first["n_scored"] == 287 and first["n_unavailable_actual_rows"] == 1
        assert first["n_null_actual_rrp"] == 0
    else:
        assert first["n_scored"] == 0 and first["n_null_actual_rrp"] == 288
        assert pd.isna(first["mae"]) and pd.isna(first["rmse"])
    for capture, origin in zip(real_fit_spy.fits, origins):
        assert_actual_fit_labels(capture, source, origin, small_engine_settings["fitting_start"])
    pd.testing.assert_frame_equal(source, before)


def test_i04_first_forecast_is_independent_of_later_actual_outcomes(small_engine_history, small_engine_settings, real_fit_spy):
    """Future actual perturbations may train later fits but cannot rewrite the first frozen forecast."""
    # Arrange
    source = small_engine_history
    alternative = source.copy(deep=True)
    future = alternative["settlement_date"].gt(ORIGIN)
    alternative.loc[future, "rrp"] += 1000.
    alternative.loc[future, "total_demand"] += 2000.
    before, alternate_before = source.copy(deep=True), alternative.copy(deep=True)
    origins = (ORIGIN, ORIGIN + pd.Timedelta(days=1))
    # Act
    first = model.run_walk_forward(source, origins, **small_engine_settings)
    frozen = first["predictions"].copy(deep=True)
    second = model.run_walk_forward(alternative, origins, **small_engine_settings)
    # Assert: compare forecasts, not the actual/error fields joined afterward.
    columns = ["region", "forecast_origin", "step", "interval_start", "settlement_date", "predicted_rrp"]
    pd.testing.assert_frame_equal(first["predictions"].iloc[:288][columns], second["predictions"].iloc[:288][columns])
    assert len(real_fit_spy.fits) == 4
    for capture, actuals, origin in zip(real_fit_spy.fits,
        (source, source, alternative, alternative), origins + origins):
        assert_actual_fit_labels(capture, actuals, origin, small_engine_settings["fitting_start"])
    pd.testing.assert_frame_equal(first["predictions"], frozen)
    pd.testing.assert_frame_equal(source, before)
    pd.testing.assert_frame_equal(alternative, alternate_before)
