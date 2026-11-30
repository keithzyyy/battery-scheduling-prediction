"""U01-U02: immutable feature selection and invalid calculation settings."""

from copy import deepcopy
from dataclasses import asdict

import numpy as np
import pandas as pd
import pytest

from src.model_development import FeatureConfig, generate_feature_table


def test_u01_defaults_order_and_generation_arguments():
    """Default settings and concrete predictor order follow the documented contract."""
    # Arrange
    config = FeatureConfig()
    expected = {
        "calendar_features": ("hour", "weekday", "month"),
        "calendar_interactions": ("noon_second_half_year", "midyear_evening"),
        "price_lags": (1, 12, 288, 2016), "price_window": 288,
        "price_statistics": ("mean", "median", "std", "range", "iqr"),
        "demand_lags_days": (1,), "condition_window": 288,
        "price_conditions": ("zero", "negative", "above_high", "below_low"),
        "high_price_threshold": 1000., "low_price_threshold": -50.,
        "calendar_profile_keys": ("month_interval_start", "hour_interval_start"),
        "calendar_profile_min_observations": 1, "profile_statistics": ("mean", "median", "count"),
    }
    # Act
    names = config.predictor_columns()
    # Assert
    assert asdict(config) == expected
    assert names == ("hour_interval_start", "day_of_week_interval_start", "month_interval_start",
        "noon_second_half_year_interval_start", "midyear_evening_interval_start",
        "rrp_lag_1", "rrp_lag_12", "rrp_lag_288", "rrp_lag_2016", "rrp_mean_288",
        "rrp_median_288", "rrp_std_288", "rrp_range_288", "rrp_iqr_288", "demand_lag_1d",
        "rrp_zero_fraction_288", "rrp_negative_fraction_288", "rrp_above_1000_fraction_288",
        "rrp_below_-50_fraction_288", "rrp_profile_mean", "rrp_profile_median", "rrp_profile_count")
    calculation_keys = ("price_lags", "price_window", "demand_lags_days", "condition_window",
                        "high_price_threshold", "low_price_threshold", "calendar_profile_keys",
                        "calendar_profile_min_observations")
    assert config.generation_kwargs() == {name: expected[name] for name in calculation_keys}


def test_u01_disable_groups_preserve_selection_order_and_immutability():
    """Empty selections disable inputs and attempted setting mutation leaves values intact."""
    # Arrange
    config = FeatureConfig(calendar_features=("month", "hour"), calendar_interactions=(),
        price_lags=(12, 1), price_statistics=(), demand_lags_days=(), price_conditions=(), calendar_profile_keys=None)
    before = asdict(config)

    # Act / Assert
    assert config.predictor_columns() == ("month_interval_start", "hour_interval_start", "rrp_lag_12", "rrp_lag_1")
    with pytest.raises(Exception):
        config.price_window = 1
    assert asdict(config) == before


@pytest.mark.parametrize("change", [
    {"calendar_features": ("unknown",)}, {"calendar_features": ("hour", "hour")},
    {"calendar_features": ["hour"]}, {"calendar_interactions": ("unknown",)},
    {"price_statistics": ("mean", "mean")}, {"price_conditions": ("unknown",)},
    {"profile_statistics": ("unknown",)}, {"price_lags": (0,)}, {"price_lags": (-1,)},
    {"price_lags": (1.5,)}, {"price_lags": (True,)}, {"price_lags": (1, 1)}, {"price_lags": [1]},
    {"demand_lags_days": (0,)}, {"demand_lags_days": (1.5,)}, {"demand_lags_days": (True,)},
    {"price_window": 0}, {"price_window": -1}, {"price_window": 1.5}, {"price_window": True},
    {"condition_window": 0}, {"condition_window": False},
    {"high_price_threshold": np.inf}, {"low_price_threshold": np.nan},
    {"calendar_profile_keys": ()}, {"calendar_profile_keys": ("unknown",)},
    {"calendar_profile_keys": ("hour_interval_start", "hour_interval_start")},
    {"calendar_profile_min_observations": 0},
    {"calendar_features": (), "calendar_interactions": (), "price_lags": (), "price_statistics": (),
     "demand_lags_days": (), "price_conditions": (), "calendar_profile_keys": None},
], ids=lambda change: repr(change))
def test_u02_invalid_feature_configuration_is_rejected(change):
    """One invalid selection/count/domain is rejected without mutating its input."""
    # Arrange
    before = deepcopy(change)
    # Act / Assert
    with pytest.raises((TypeError, ValueError)):
        FeatureConfig(**change)
    assert repr(change) == repr(before)


@pytest.mark.parametrize("change", [
    {"price_lags": (0,)}, {"price_lags": (1, 1)}, {"price_lags": [1]},
    {"price_window": True}, {"price_window": 0}, {"condition_window": 0},
    {"demand_lags_days": (0,)}, {"demand_lags_days": (.5,)}, {"demand_lags_days": (True,)},
    {"high_price_threshold": np.inf}, {"calendar_profile_keys": ()},
    {"calendar_profile_min_observations": 0},
], ids=lambda change: repr(change))
def test_u02_generator_rejects_invalid_calculation_settings(history_factory, change):
    """Direct feature generation applies the same calculation-setting restrictions."""
    # Arrange
    history = history_factory()
    before = history.copy(deep=True)
    # Act / Assert
    with pytest.raises((TypeError, ValueError)):
        generate_feature_table(history, **change)
    pd.testing.assert_frame_equal(history, before)
