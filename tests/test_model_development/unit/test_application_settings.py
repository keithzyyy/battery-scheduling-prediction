"""W01-W02: configuration adaptation and independently specified origin choices."""

from copy import deepcopy
from datetime import timedelta

import pandas as pd
import pytest

import src.model_development as model
from ..conftest import FEATURE_VALUES, MARKET


def test_w01_adapt_defaults_lists_and_disabled_families():
    """YAML lists become immutable selections without mutating caller settings."""
    # Arrange
    values = deepcopy(FEATURE_VALUES)
    values["price_lags"] = [288, 1]
    before = deepcopy(values)
    # Act
    config = model.feature_config_from_mapping(values)
    defaults = model.feature_config_from_mapping({})
    # Assert
    assert values == before
    assert config.price_lags == (288, 1)
    assert config.predictor_columns() == ("hour_interval_start", "rrp_lag_288", "rrp_lag_1")
    assert config.calendar_profile_keys is None
    assert defaults == model.FeatureConfig()


@pytest.mark.parametrize("values", [None, [], {1: []}, {"unknown": 1},
    {"price_lags": "1"}, {"calendar_features": None}, {"price_window": "12"},
    {"demand_lags_days": [0]}, {"calendar_profile_min_observations": False},
    {"high_price_threshold": float("inf")}, {"calendar_features": ["bad"]}])
def test_w01_reject_invalid_mapping_without_coercion(values):
    """Invalid YAML-shaped feature settings fail rather than silently changing meaning."""
    with pytest.raises((TypeError, ValueError)):
        model.feature_config_from_mapping(values)


def test_w02_default_schedule_has_explicit_independent_dates():
    """Empty origins produces the agreed rotating three-day block in every month."""
    # Arrange: independently listed block starts, not production calendar logic.
    starts = ["2023-01-09", "2023-02-14", "2023-03-08", "2023-04-13",
              "2023-05-12", "2023-06-10", "2023-07-09", "2023-08-14",
              "2023-09-12", "2023-10-11", "2023-11-09", "2023-12-08"]
    expected = tuple(pd.Timestamp(start, tz=MARKET) + timedelta(days=offset)
                     for start in starts for offset in range(3))
    # Act / Assert
    assert model.resolve_tuning_origins([]) == expected


def test_w02_explicit_origins_preserve_nonconsecutive_choices():
    """A supplied schedule stays ordered and is not expanded into intervening days."""
    values = ["2023-01-01 00:00+10:00", pd.Timestamp("2023-02-04 00:00+10:00")]
    before = values.copy()
    assert model.resolve_tuning_origins(values) == tuple(pd.Timestamp(value) for value in values)
    assert values == before


@pytest.mark.parametrize("values", [None, (), "2023-01-01", [1],
    ["2023-01-01"], ["2023-01-01 00:00+11:00"], ["2024-01-01 00:00+10:00"],
    ["2023-01-01 00:05+10:00"], ["2023-01-01 00:00+10:00"] * 2,
    ["2023-01-02 00:00+10:00", "2023-01-01 00:00+10:00"]])
def test_w02_reject_invalid_origin_container_clock_or_order(values):
    """Origin validation never guesses clocks, sorts or deduplicates caller choices."""
    with pytest.raises((TypeError, ValueError)):
        model.resolve_tuning_origins(values)
