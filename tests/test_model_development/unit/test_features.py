"""U03-U08: source semantics and hand-derived causal feature arithmetic."""

import numpy as np
import pandas as pd
import pytest

from src.model_development import generate_feature_table


def generate(history, **changes):
    """Use short calculation windows so unrelated warm-up does not obscure a case."""
    return generate_feature_table(history, **{
        "price_lags": (1, 2), "price_window": 4, "demand_lags_days": (),
        "condition_window": 4, "calendar_profile_keys": None, **changes,
    })


def test_u03_accept_typed_nulls_and_additional_source_columns(history_factory):
    """Typed missing measurements remain valid observations with preserved provenance."""
    history = history_factory(prices=[10, np.nan, 30], demand=[np.nan, 1000, 1001], extra={"version": "V1"})
    before = history.copy(deep=True)
    table = generate(history)
    pd.testing.assert_frame_equal(table[history.columns], before)
    pd.testing.assert_frame_equal(history, before)


@pytest.mark.parametrize("problem", ["empty", "missing_column", "duplicate_column", "null_region", "multiple_regions",
    "duplicate_time", "unordered", "gap", "off_grid", "wrong_start", "null_time", "naive", "utc", "offset",
    "price_text", "demand_text", "complex", "infinite_price", "infinite_demand"])
def test_u03_reject_invalid_observation_structure_without_repair(history_factory, problem):
    """Invalid structure/time/measurement inputs are rejected and remain unchanged."""
    # Arrange
    history = history_factory()
    if problem == "empty": history = history.iloc[:0]
    elif problem == "missing_column": history = history.drop(columns="rrp")
    elif problem == "duplicate_column": history = pd.concat([history, history[["rrp"]]], axis=1)
    elif problem == "null_region": history.loc[0, "region"] = None
    elif problem == "multiple_regions": history.loc[0, "region"] = "NSW1"
    elif problem == "duplicate_time": history = pd.concat([history.iloc[:1], history])
    elif problem == "unordered": history = history.iloc[::-1]
    elif problem == "gap": history = history.drop(index=2)
    elif problem == "off_grid":
        history["settlement_date"] += pd.Timedelta(minutes=1)
        history["interval_start"] += pd.Timedelta(minutes=1)
    elif problem == "wrong_start": history["interval_start"] += pd.Timedelta(minutes=5)
    elif problem == "null_time": history.loc[0, "settlement_date"] = pd.NaT
    elif problem in ("naive", "utc", "offset"):
        for name in ("settlement_date", "interval_start"):
            history[name] = history[name].dt.tz_localize(None) if problem == "naive" else history[name].dt.tz_convert("UTC" if problem == "utc" else "Etc/GMT-11")
    elif problem == "price_text": history["rrp"] = history["rrp"].astype(str)
    elif problem == "demand_text": history["total_demand"] = history["total_demand"].astype(str)
    elif problem == "complex": history["rrp"] = history["rrp"].astype(complex)
    elif problem == "infinite_price": history.loc[0, "rrp"] = np.inf
    elif problem == "infinite_demand": history.loc[0, "total_demand"] = -np.inf
    before = history.copy(deep=True)
    # Act / Assert
    with pytest.raises((TypeError, ValueError)):
        generate(history)
    pd.testing.assert_frame_equal(history, before)


def test_u04_midnight_labels_describe_the_preceding_interval_start(history_factory):
    """The midnight ending uses yesterday's calendar; the next ending uses today."""
    # Arrange
    history = history_factory(first="2023-01-01 00:00+10:00", periods=2)
    # Act
    table = generate(history)
    # Assert
    assert table["hour_interval_start"].tolist() == [23, 0]
    assert table["day_of_week_interval_start"].tolist() == [5, 6]
    assert table["month_interval_start"].tolist() == [12, 1]
    assert table["five_minute_slot_interval_start"].tolist() == [287, 0]


@pytest.mark.parametrize("start,noon,evening", [
    ("2024-07-01 11:00+10:00", True, False), ("2024-07-01 13:00+10:00", True, False),
    ("2024-07-01 14:00+10:00", False, False), ("2024-06-01 12:00+10:00", False, False),
    ("2024-08-01 20:00+10:00", False, True), ("2024-09-01 17:00+10:00", False, False),
    ("2024-02-29 00:00+10:00", False, False),
])
def test_u04_calendar_interactions_and_leap_day(history_factory, start, noon, evening):
    """Calendar flags obey their explicit month/hour bounds in fixed market time."""
    # Arrange
    history = history_factory(first=pd.Timestamp(start) + pd.Timedelta(minutes=5), periods=1)
    # Act
    table = generate(history)
    # Assert
    assert bool(table["noon_second_half_year_interval_start"].iloc[0]) is noon
    assert bool(table["midyear_evening_interval_start"].iloc[0]) is evening
    assert table["interval_start"].iloc[0] == pd.Timestamp(start)


def test_u05_price_and_whole_day_demand_lags_keep_positions(history_factory):
    """Day lags reference exact prior dates and source nulls never compress history."""
    # Arrange
    history = history_factory(first="2023-01-01 00:05+10:00", periods=578)
    history.loc[1, "rrp"] = np.nan
    history.loc[1, "total_demand"] = np.nan
    # Act
    table = generate(history, demand_lags_days=(1, 2))
    # Assert
    assert table["rrp_lag_1"].iloc[:1].isna().all()
    assert table["rrp_lag_2"].iloc[:2].isna().all()
    assert table["rrp_lag_1"].iloc[1] == history["rrp"].iloc[0]
    assert pd.isna(table["rrp_lag_1"].iloc[2]) and table["rrp_lag_2"].iloc[2] == history["rrp"].iloc[0]
    assert table["demand_lag_1d"].iloc[:288].isna().all()
    assert table["demand_lag_2d"].iloc[:576].isna().all()
    assert table["settlement_date"].iloc[576] == pd.Timestamp("2023-01-03 00:05+10:00")
    assert table["demand_lag_1d"].iloc[576] == history["total_demand"].iloc[288]
    assert table["demand_lag_2d"].iloc[576] == history["total_demand"].iloc[0]
    assert pd.isna(table["demand_lag_1d"].iloc[289])
    disabled = generate(history, price_lags=(), demand_lags_days=())
    assert not any(name.startswith(("rrp_lag_", "demand_lag_")) for name in disabled)


def test_u06_full_window_statistics_use_only_prior_values(history_factory):
    """The hand-calculated four-slot summary excludes the distinguishable target."""
    # Arrange
    history = history_factory(prices=[10, 20, 30, 40, 999])
    names = ["rrp_mean_4", "rrp_median_4", "rrp_std_4", "rrp_range_4", "rrp_iqr_4"]
    # Act
    table = generate(history)
    # Assert
    assert table[names].iloc[:4].isna().all().all()
    np.testing.assert_allclose(table[names].iloc[4].to_numpy(float), [25, 25, np.sqrt(125), 30, 15])


@pytest.mark.parametrize("null_input", [False, True])
def test_u06_condition_thresholds_are_strict_and_nulls_are_not_non_events(history_factory, null_input):
    """Threshold equality is excluded and a missing required price invalidates fractions."""
    # Arrange
    prices = [-60, -50, 0, 50, 60, 999]
    if null_input: prices[1] = np.nan
    # Act
    table = generate(history_factory(prices=prices), condition_window=5, high_price_threshold=50, low_price_threshold=-50)
    # Assert
    names = ["rrp_zero_fraction_5", "rrp_negative_fraction_5", "rrp_above_50_fraction_5", "rrp_below_-50_fraction_5"]
    if null_input: assert table[names].iloc[5].isna().all()
    else: np.testing.assert_allclose(table[names].iloc[5].to_numpy(float), [.2, .4, .2, .2])


@pytest.mark.parametrize("window,prices", [(1, [10, 20]), (4, [10, np.nan, 30, 40, 50])])
def test_u06_spread_boundaries_and_source_nulls(history_factory, window, prices):
    """Single-value spread is zero; any required source null invalidates a full window."""
    # Arrange
    history = history_factory(prices=prices)
    columns = [f"rrp_{stat}_{window}" for stat in ("mean", "median", "std", "range", "iqr")]
    # Act
    table = generate(history, price_window=window)
    # Assert
    if window == 1:
        np.testing.assert_allclose(table[columns].iloc[-1].to_numpy(float), [10, 10, 0, 0, 0])
    else: assert table[columns].iloc[-1].isna().all()


def test_u07_profiles_exclude_target_and_count_prior_non_null_prices(history_factory):
    """Matching observations yield counts 0/1/2/2 and only qualified prior averages."""
    # Arrange
    history = history_factory(prices=[10, 20, np.nan, 30])
    # Act
    table = generate(history, calendar_profile_keys=("hour_interval_start",), calendar_profile_min_observations=2)
    # Assert
    assert table["rrp_profile_count"].tolist() == [0, 1, 2, 2]
    for statistic in ("mean", "median"):
        np.testing.assert_allclose(table[f"rrp_profile_{statistic}"], [np.nan, np.nan, 15, 15], equal_nan=True)
    assert not any(name.startswith("rrp_profile_") for name in generate(history))


def test_u07_grouping_month_separates_year_boundary_but_hour_can_pool_it(history_factory):
    """Hour profiles cross year boundaries; adding month creates a new comparable group."""
    # Arrange
    history = history_factory(first="2022-12-31 00:05+10:00", periods=289)
    # Act
    hour = generate(history, calendar_profile_keys=("hour_interval_start",))
    month_hour = generate(history, calendar_profile_keys=("month_interval_start", "hour_interval_start"))
    # Assert
    assert hour["rrp_profile_count"].iloc[-1] == 12
    assert month_hour["rrp_profile_count"].iloc[-1] == 0
    assert pd.isna(month_hour["rrp_profile_mean"].iloc[-1])
    assert hour["rrp_profile_mean"].iloc[-1] == pytest.approx(sum(20. + i for i in range(12)) / 12)


def test_u08_preserve_rows_provenance_and_causality_with_repeated_index(history_factory):
    """Changing target/future measurements cannot change that row's historical features."""
    # Arrange
    history = history_factory(prices=[10, 20, 30, 40, 999, 1000], index=[0, 0, 1, 1, 2, 2],
                              extra={"filename": "source.parquet", "version": "V1", "rrp_lag_1": -1.})
    before = history.copy(deep=True)
    changed = history.copy(deep=True)
    changed.iloc[4:, changed.columns.get_loc("rrp")] = -9999.
    changed.iloc[4:, changed.columns.get_loc("total_demand")] = 8888.
    # Act
    table, alternative = generate(history), generate(changed)
    # Assert
    source_columns = [c for c in history if c != "rrp_lag_1"]
    pd.testing.assert_frame_equal(table[source_columns], before[source_columns])
    pd.testing.assert_frame_equal(history, before)
    assert table.index.tolist() == [0, 0, 1, 1, 2, 2]
    assert table["rrp_lag_1"].iloc[4] == 40
    historical = [c for c in table if c.startswith("rrp_")]
    pd.testing.assert_series_equal(table[historical].iloc[4], alternative[historical].iloc[4])
