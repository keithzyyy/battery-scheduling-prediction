"""U09: the same ordered categorical/numeric schema for fitting and prediction."""

import numpy as np
import pandas as pd
import pytest

from src.model_development import FeatureConfig, prepare_model_input


def selected_config():
    """Select calendars, one flag, an explicit slot and one lag in a known order."""
    return FeatureConfig(calendar_features=("month", "hour", "weekday", "is_weekend", "five_minute_slot"),
        calendar_interactions=(), price_lags=(1,), price_statistics=(), demand_lags_days=(),
        price_conditions=(), calendar_profile_keys=None)


def rows():
    """Supply predictor values directly, independent of feature generation."""
    return pd.DataFrame({"month_interval_start": [12, 1], "hour_interval_start": [23, 0],
        "day_of_week_interval_start": [5, 6], "is_weekend_interval_start": [True, True],
        "five_minute_slot_interval_start": [287, 0], "rrp_lag_1": [np.nan, 10.],
        "rrp": [40., 50.], "total_demand": [1000., 2000.]}, index=[7, 7])


def test_u09_shared_category_domains_numeric_types_and_explicit_selection():
    """Calendar categories stay fixed while numeric NaNs and repeated index labels survive."""
    # Arrange
    config = selected_config()
    frame = rows()
    before = frame.copy(deep=True)
    # Act
    fitting = prepare_model_input(frame.iloc[:1], config)
    future = prepare_model_input(frame.iloc[1:], config)
    # Assert
    assert tuple(fitting.columns) == config.predictor_columns() == (
        "month_interval_start", "hour_interval_start", "day_of_week_interval_start",
        "is_weekend_interval_start", "five_minute_slot_interval_start", "rrp_lag_1")
    for name, categories in (("month_interval_start", range(1, 13)),
                             ("hour_interval_start", range(24)), ("day_of_week_interval_start", range(7))):
        assert fitting[name].cat.categories.tolist() == list(categories)
        assert future[name].dtype == fitting[name].dtype
    for name in ("is_weekend_interval_start", "five_minute_slot_interval_start", "rrp_lag_1"):
        assert fitting[name].dtype == np.dtype("float64")
    assert fitting["five_minute_slot_interval_start"].iloc[0] == 287
    assert fitting["is_weekend_interval_start"].iloc[0] == 1
    assert pd.isna(fitting["rrp_lag_1"].iloc[0])
    assert fitting.index.tolist() == [7]
    pd.testing.assert_frame_equal(frame, before)


@pytest.mark.parametrize("problem", ["missing", "duplicate", "month", "hour", "weekday", "text", "infinite"])
def test_u09_reject_invalid_predictor_schema_or_values(problem):
    """Missing/ambiguous columns, out-of-domain calendars and invalid numerics are rejected."""
    # Arrange
    frame = rows()
    if problem == "missing": frame = frame.drop(columns="rrp_lag_1")
    elif problem == "duplicate": frame = pd.concat([frame, frame[["rrp_lag_1"]]], axis=1)
    elif problem == "month": frame.loc[:, "month_interval_start"] = 0
    elif problem == "hour": frame.loc[:, "hour_interval_start"] = 24
    elif problem == "weekday": frame.loc[:, "day_of_week_interval_start"] = 7
    elif problem == "text": frame["rrp_lag_1"] = ["10", "20"]
    else: frame["rrp_lag_1"] = [np.inf, 10.]
    before = frame.copy(deep=True)
    # Act / Assert
    with pytest.raises((TypeError, ValueError)):
        prepare_model_input(frame, selected_config())
    pd.testing.assert_frame_equal(frame, before)
