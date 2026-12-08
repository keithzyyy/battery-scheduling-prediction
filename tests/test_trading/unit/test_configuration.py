"""U01-U03: accepted records and explicit operating-day clocks."""

from dataclasses import asdict, replace

import numpy as np
import pandas as pd
import pytest

import src.trading as t
from ..conftest import ORIGIN


def test_u01_accepted_defaults_are_immutable_and_independent(battery, policy):
    """The accepted records retain physical units and cannot be silently changed."""
    assert asdict(battery) == {"capacity_mwh": 2., "max_charge_power_mw": 1., "max_discharge_power_mw": 1.,
                              "charge_efficiency": .95, "discharge_efficiency": .95, "wear_cost_per_mwh": 10.}
    assert policy.charge_durations == (1., 2., 3.) and policy.discharge_duration == 2.
    with pytest.raises(Exception):
        battery.capacity_mwh = 5
    assert t.BatteryConfig().capacity_mwh == 2.


@pytest.mark.parametrize("field,value", [
    ("capacity_mwh", 0), ("capacity_mwh", -1), ("max_charge_power_mw", 0),
    ("max_discharge_power_mw", -1), ("charge_efficiency", 0), ("charge_efficiency", 1.01),
    ("discharge_efficiency", 0), ("discharge_efficiency", 1.01), ("wear_cost_per_mwh", -1),
    ("capacity_mwh", True), ("capacity_mwh", "2"), ("max_charge_power_mw", np.inf),
    ("discharge_efficiency", np.nan),
])
def test_u01_reject_invalid_battery_without_mutation(battery, policy, field, value):
    """Invalid physical values are rejected without rewriting the record."""
    # Arrange
    bad = replace(battery, **{field: value})
    before = asdict(bad)
    # Act / Assert: direct misuse has no narrower exception-type contract.
    with pytest.raises(Exception):
        t.validate_backtest_inputs((ORIGIN,), bad, policy)
    assert asdict(bad).keys() == before.keys()
    assert getattr(bad, field) is value or getattr(bad, field) == value


@pytest.mark.parametrize("change", [
    {"charge_durations": ()}, {"charge_durations": (1., 1.)}, {"charge_durations": (0., 2.)},
    {"charge_durations": (-1., 2.)}, {"charge_durations": (.11, 2.)}, {"discharge_duration": 0},
    {"discharge_duration": True}, {"start_step_minutes": 0}, {"start_step_minutes": 7},
    {"start_step_minutes": True}, {"heuristic_charge_duration": 4.},
    {"heuristic_charge_start_hour": 17}, {"heuristic_discharge_start_hour": 23},
])
def test_u02_reject_invalid_policy(battery, policy, change):
    """Invalid durations, grids and fixed windows cannot become usable policies."""
    bad = replace(policy, **change)
    with pytest.raises(Exception):
        t.validate_backtest_inputs((ORIGIN,), battery, bad)


def test_u02_allow_fractional_grid_durations_and_touching_blocks(battery, policy):
    """Five-minute blocks and exactly adjacent actions remain valid."""
    # Arrange
    fractional = replace(policy, charge_durations=(1/12,), discharge_duration=1/12,
                         heuristic_charge_duration=1/12)
    touching = replace(policy, heuristic_charge_start_hour=16)
    # Act / Assert
    t.validate_backtest_inputs((ORIGIN,), battery, fractional)
    t.validate_backtest_inputs((ORIGIN,), battery, touching)


def test_u03_inclusive_range_and_nonconsecutive_explicit_origins(battery, policy):
    """Range expansion is inclusive while lower-level explicit schedules may skip days."""
    # Arrange
    explicit = [ORIGIN, ORIGIN + pd.Timedelta(days=3)]
    before = explicit.copy()
    # Act
    single = t.resolve_backtest_origins(str(ORIGIN), ORIGIN)
    annual = t.resolve_backtest_origins(ORIGIN, "2025-12-31 00:00+10:00")
    t.validate_backtest_inputs(explicit, battery, policy)
    # Assert
    assert single == (ORIGIN,)
    assert len(annual) == 365 and annual[-1] == pd.Timestamp("2025-12-31 00:00+10:00")
    assert all(right - left == pd.Timedelta(days=1) for left, right in zip(annual, annual[1:]))
    assert explicit == before


@pytest.mark.parametrize("origins", [(), (ORIGIN, ORIGIN), (ORIGIN + pd.Timedelta(days=1), ORIGIN),
    ("2025-01-01 00:00",), ("2025-01-01 00:00+11:00",), ("2025-01-01 00:05+10:00",)])
def test_u03_reject_invalid_explicit_origins(battery, policy, origins):
    """Origin validation cannot silently sort, deduplicate or localize a schedule."""
    with pytest.raises(Exception):
        t.validate_backtest_inputs(origins, battery, policy)


@pytest.mark.parametrize("first,last", [
    ("2024-12-31 00:00+10:00", ORIGIN), (ORIGIN, "2026-01-01 00:00+10:00"),
    ("2025-01-02 00:00+10:00", ORIGIN), ("2025-01-01 00:00", ORIGIN),
    ("2025-01-01 00:00+11:00", ORIGIN), (ORIGIN, "2025-01-02 12:00+10:00"),
])
def test_u03_reject_invalid_range_without_clipping(first, last):
    """The final range stays within the explicit 2025 midnight contract."""
    with pytest.raises(Exception):
        t.resolve_backtest_origins(first, last)
