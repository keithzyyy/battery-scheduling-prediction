"""U02-U05: calendar, source coverage, and explicit normalized rows."""

import math
from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pandas as pd
import pytest

from src.validation import assess_coverage, build_expected_grid, normalize_to_grid
from ..conftest import MARKET, OUTPUT_COLUMNS, RECEIVED, market_time


@pytest.mark.parametrize("month,observed,count,end,complete", [
    ("2026-10", datetime(2026, 11, 1, tzinfo=MARKET), 8928,
     datetime(2026, 11, 1, tzinfo=MARKET), True),
    ("2026-11", market_time(minute=15), 3, market_time(minute=15), False),
])
def test_u02_snapshot_context_not_validation_clock(month, observed, count, end, complete):
    expected_start = datetime.fromisoformat(f"{month}-01T00:05:00+10:00")

    grid, full = build_expected_grid(month, retrieved_at=RECEIVED, observed_max=observed)
    repeated, repeated_full = build_expected_grid(month, retrieved_at=RECEIVED, observed_max=observed)

    assert len(grid) == count
    assert grid[0] == expected_start and grid[-1] == end
    assert full is complete and repeated_full is complete
    assert all(b - a == timedelta(minutes=5) for a, b in zip(grid, grid[1:]))
    pd.testing.assert_index_equal(grid, repeated)


@pytest.mark.parametrize("year,count", [(2024, 8352), (2026, 8064)])
def test_u03_leap_and_nonleap_february(year, count):
    end = datetime(year, 3, 1, tzinfo=MARKET)

    grid, complete = build_expected_grid(f"{year}-02", retrieved_at=end, observed_max=end)

    assert complete and len(grid) == count
    assert grid[0] == datetime(year, 2, 1, 0, 5, tzinfo=MARKET)
    assert grid[-1] == end


@pytest.mark.parametrize("minute,count,complete", [(59, 8927, False), (60, 8928, True)])
def test_u03_utc_month_boundary_uses_fixed_market_offset(minute, count, complete):
    receipt = datetime(2026, 10, 31, 13, tzinfo=UTC) + timedelta(minutes=minute)
    observed = datetime(2026, 10, 31, 23, 55, tzinfo=MARKET)

    grid, full = build_expected_grid("2026-10", retrieved_at=receipt, observed_max=observed)

    assert full is complete and len(grid) == count
    assert grid[-1] == (datetime(2026, 11, 1, tzinfo=MARKET) if complete else observed)
    assert all(t.utcoffset() == timedelta(hours=10) for t in (grid[0], grid[-1]))


@pytest.mark.parametrize("minutes,missing,unique", [
    ([5, 10, 15], [], 3), ([10], [5, 15], 1), ([5, 15], [10], 2),
    ([5, 5, 15], [10], 2),
])
def test_u04_coverage_counts_membership_before_filling(source_record, minutes, missing, unique):
    stamps = [market_time(minute=m) for m in minutes]
    grid = pd.DatetimeIndex([market_time(minute=m) for m in [5, 10, 15]])
    nulls = [m == 15 for m in minutes]

    coverage = assess_coverage(stamps, grid, full_month=False, source=source_record(),
                               null_rrp=nulls, null_demand=[False] * len(stamps))

    assert coverage.observed_row_count == len(minutes)
    assert coverage.unique_interval_count == unique
    assert coverage.expected_interval_count == 3
    assert list(coverage.missing_intervals) == [market_time(minute=m) for m in missing]
    assert coverage.source_null_rrp_intervals == tuple(t for t, is_null in zip(stamps, nulls) if is_null)
    assert not coverage.source_null_total_demand_intervals
    assert coverage.out_of_range_count == 0
    assert coverage.retrieval_lag_seconds == (RECEIVED - max(stamps)).total_seconds()


def test_u04_outside_grid_is_not_counted_as_in_grid_membership(source_record):
    grid = pd.DatetimeIndex([market_time(minute=5), market_time(minute=10)])

    coverage = assess_coverage([market_time(minute=5), market_time(minute=15)], grid,
                               full_month=False, source=source_record(),
                               null_rrp=[False, False], null_demand=[False, False])

    assert coverage.observed_row_count == 2 and coverage.unique_interval_count == 1
    assert coverage.out_of_range_count == 1
    assert coverage.missing_intervals == (market_time(minute=10),)


def test_u05_normalization_preserves_observations_and_inputs():
    timestamps = [market_time(minute=15), market_time(minute=5)]
    demand, prices = [101.0, 100.123456], [math.nan, -20.123456]
    grid = pd.DatetimeIndex([market_time(minute=m) for m in [5, 10, 15]])
    before_stamps, before_demand, before_prices = deepcopy(timestamps), list(demand), list(prices)
    before_grid = grid.copy(deep=True)

    table = normalize_to_grid(timestamps, demand, prices, grid, region="VIC1")

    assert set(table.columns) == OUTPUT_COLUMNS and len(table) == 3
    assert table.settlement_date.tolist() == [market_time(minute=m) for m in [5, 10, 15]]
    assert all(t.utcoffset() == timedelta(hours=10) for t in table.settlement_date)
    assert table.region.tolist() == ["VIC1"] * 3 and table.period_type.tolist() == ["TRADE"] * 3
    assert str(table.rrp.dtype) == str(table.total_demand.dtype) == "float64"
    assert table.rrp.iloc[0] == -20.123456 and table.total_demand.iloc[0] == 100.123456
    assert pd.isna(table.rrp.iloc[1]) and pd.isna(table.total_demand.iloc[1])
    assert pd.isna(table.rrp.iloc[2]) and table.total_demand.iloc[2] == 101.0
    assert timestamps == before_stamps and demand == before_demand
    assert prices[1] == before_prices[1] and math.isnan(prices[0])
    # Incidental index names aren't part of the input-value contract.
    assert grid.tolist() == before_grid.tolist() and grid.tz == before_grid.tz
