"""U04/U06-U10: independently checked quantities and forecast-only decisions."""

from copy import deepcopy
from dataclasses import replace

import numpy as np
import pandas as pd
import pytest

import src.trading as t
from ..conftest import ORIGIN, prices_p


@pytest.mark.parametrize("changes,duration,expected", [
    ({"capacity_mwh": .95}, 3., 1.), ({"capacity_mwh": 20.}, 1., 1.),
    ({"capacity_mwh": 20., "max_discharge_power_mw": .45125}, 3., 1.),
    ({}, 1., 1.), ({}, 2., 2.), ({}, 3., 2/.95),
])
def test_u04_energy_respects_each_independent_binding_limit(battery, changes, duration, expected):
    """Grid input, stored energy and grid output use the correct loss conventions."""
    # Arrange
    selected = replace(battery, **changes)
    # Act
    energy = t.compute_feasible_energy(selected, duration, 2.)
    # Assert
    assert energy == pytest.approx(expected)
    assert .95 * energy <= selected.capacity_mwh + 1e-9
    assert energy / duration <= selected.max_charge_power_mw + 1e-9
    assert .95 * .95 * energy / 2 <= selected.max_discharge_power_mw + 1e-9


@pytest.mark.parametrize("duration", [0, -1, .11, True, "2", np.inf])
def test_u04_invalid_duration_cannot_produce_energy(battery, duration):
    """Invalid duration inputs are rejected rather than coerced or repaired."""
    with pytest.raises(Exception):
        t.compute_feasible_energy(battery, duration, 2.)


def test_u06_default_winner_matches_hand_calculation(price_day_factory, battery, policy, energy_map):
    """Example P chooses the maximum total dollars with the documented quantities."""
    # Arrange
    forecasts = price_day_factory(reverse=True)
    before = forecasts.copy(deep=True)
    # Act
    result = t.select_schedule(forecasts, ORIGIN, policy, energy_map, battery=battery)
    # Assert
    assert result["trading_decision"] == "trade"
    for name, hours in (("charge_start", 2), ("charge_end", 4), ("discharge_start", 18), ("discharge_end", 20)):
        assert result[name] == ORIGIN + pd.Timedelta(hours=hours)
    for name, expected in {"grid_input_mwh": 2., "grid_output_mwh": 1.805, "wear_cost_aud": 18.05,
                           "predicted_charge_cost_aud": 100., "predicted_revenue_aud": 180.5,
                           "predicted_margin_aud": 62.45}.items():
        assert result[name] == pytest.approx(expected)
    pd.testing.assert_frame_equal(forecasts, before)


@pytest.mark.parametrize("origin", [ORIGIN, pd.Timestamp("2025-12-31 00:00+10:00")])
def test_u06_adjacent_blocks_and_next_midnight_are_included(price_day_factory, battery, policy, origin):
    """A chosen discharge can touch charging and end at the following midnight."""
    # Arrange
    selected = replace(policy, charge_durations=(2.,))
    values = np.full(288, 70.)
    values[240:264] = 0.
    values[264:288] = 100.
    # Act
    result = t.select_schedule(price_day_factory(origin, prices=values), origin, selected, {2.: 2.}, battery=battery)
    # Assert
    assert result["charge_start"] == origin + pd.Timedelta(hours=20)
    assert result["charge_end"] == result["discharge_start"] == origin + pd.Timedelta(hours=22)
    assert result["discharge_end"] == origin + pd.Timedelta(days=1)


@pytest.mark.parametrize("improvement,charge_hour", [(0., 2), (1e-7, 6)])
def test_u07_exact_ties_and_full_precision_rankings(price_day_factory, battery, policy, improvement, charge_hour):
    """Display rounding never makes a better later opportunity lose an actual tie."""
    # Arrange
    selected = replace(policy, charge_durations=(2.,))
    values = prices_p()
    values[72:96] = 50.
    values[72] -= improvement
    values[252:276] = 100.
    # Act
    result = t.select_schedule(price_day_factory(prices=values), ORIGIN, selected, {2.: 2.}, battery=battery)
    # Assert
    assert result["charge_start"] == ORIGIN + pd.Timedelta(hours=charge_hour)
    assert result["discharge_start"] == ORIGIN + pd.Timedelta(hours=18)


def test_u07_shortest_duration_breaks_equal_quantity_ties(price_day_factory, battery, policy):
    """After equal start times, capacity-bound equal margins prefer shorter charging."""
    # Arrange
    selected = replace(policy, charge_durations=(3., 4.), heuristic_charge_duration=3.)
    values = np.full(288, 70.)
    values[:72] = 50.
    values[216:240] = 100.
    # Act
    result = t.select_schedule(price_day_factory(prices=values), ORIGIN, selected,
                               {3.: 2/.95, 4.: 2/.95}, battery=battery)
    # Assert
    assert result["charge_start"] == ORIGIN
    assert result["charge_end"] == ORIGIN + pd.Timedelta(hours=3)


@pytest.mark.parametrize("price,wear,decision", [(100., 10., "idle"), (0., 0., "idle"), (-100., 10., "trade")])
def test_u07_idle_is_distinct_from_negative_price_opportunity(price_day_factory, battery, policy, energy_map, price, wear, decision):
    """Nonpositive assessed margins idle, while valid negative prices can be profitable."""
    result = t.select_schedule(price_day_factory(prices=price), ORIGIN, policy, energy_map,
                               battery=replace(battery, wear_cost_per_mwh=wear))
    assert result["trading_decision"] == decision
    if decision == "idle":
        assert result["predicted_margin_aud"] == 0 and result["charge_start"] is None
    else:
        assert result["charge_end"] - result["charge_start"] == pd.Timedelta(hours=3)
        assert result["predicted_margin_aud"] > 0


@pytest.mark.parametrize("kind", ["absent", "null", "infinite"])
@pytest.mark.parametrize("position,charge_hour,margin", [(0, 2, 62.45), (24, 3, 42.45)])
def test_u08_missing_forecasts_exclude_only_affected_pairs(price_day_factory, battery, policy, energy_map, kind, position, charge_hour, margin):
    """A gap outside the best pair does not invalidate its otherwise complete day."""
    # Arrange
    forecasts = price_day_factory()
    if kind == "absent": forecasts = forecasts.drop(index=position)
    else: forecasts.loc[position, "forecast_rrp"] = np.nan if kind == "null" else np.inf
    # Act
    result = t.select_schedule(forecasts, ORIGIN, policy, energy_map, battery=battery)
    # Assert
    assert result["trading_decision"] == "trade"
    assert result["charge_start"] == ORIGIN + pd.Timedelta(hours=charge_hour)
    assert result["predicted_margin_aud"] == pytest.approx(margin)


@pytest.mark.parametrize("single_block", [False, True])
def test_u08_no_assessable_pair_is_unavailable(price_day_factory, battery, policy, energy_map, single_block):
    """One complete charge block alone cannot masquerade as an assessed idle day."""
    forecasts = price_day_factory(prices=np.nan)
    if single_block: forecasts.loc[24:47, "forecast_rrp"] = 50.
    result = t.select_schedule(forecasts, ORIGIN, policy, energy_map, battery=battery)
    assert result["trading_decision"] == "unavailable" and result["predicted_margin_aud"] is None
    assert result["trading_decision_explanation"]


@pytest.mark.parametrize("kind", ["identical_duplicate", "conflicting_duplicate", "naive", "null_time", "off_grid", "outside", "extra", "missing", "text", "boolean"])
def test_u09_reject_structurally_ambiguous_forecasts(price_day_factory, battery, policy, energy_map, kind):
    """Structural ambiguity is rejected rather than treated as a missing prediction."""
    # Arrange
    frame = price_day_factory()
    if "duplicate" in kind:
        duplicate = frame.iloc[:1].copy()
        if kind.startswith("conflicting"): duplicate["forecast_rrp"] = 999.
        frame = pd.concat([frame, duplicate])
    elif kind == "naive": frame["settlement_date"] = frame["settlement_date"].dt.tz_localize(None)
    elif kind == "null_time": frame.loc[0, "settlement_date"] = pd.NaT
    elif kind == "off_grid": frame["settlement_date"] += pd.Timedelta(minutes=1)
    elif kind == "outside": frame["settlement_date"] += pd.Timedelta(days=1)
    elif kind == "extra": frame["actual_rrp"] = 10.
    elif kind == "missing": frame = frame.drop(columns="forecast_rrp")
    else: frame["forecast_rrp"] = "bad" if kind == "text" else True
    before = frame.copy(deep=True)
    # Act
    with pytest.raises(Exception):
        t.select_schedule(frame, ORIGIN, policy, energy_map, battery=battery)
    # Assert
    pd.testing.assert_frame_equal(frame, before)


@pytest.mark.parametrize("energy", [{1.: 1.}, {1.: 99., 2.: 2., 3.: 2/.95}, {1.: 1., 2.: -1., 3.: 2/.95}])
def test_u09_reject_inconsistent_precomputed_energy(price_day_factory, battery, policy, energy):
    """Supplying a quantity map cannot override physical limits or missing choices."""
    with pytest.raises(Exception):
        t.validate_schedule_inputs(price_day_factory(), ORIGIN, battery, policy, energy)


@pytest.mark.parametrize("change", [{"grid_output_mwh": -1.}, {"grid_input_mwh": 99.},
    {"grid_output_mwh": 2.}, {"wear_cost_aud": -1.}, {"wear_cost_aud": 20.},
    {"charge_end": ORIGIN}, {"discharge_end": ORIGIN + pd.Timedelta(days=2)}])
def test_u09_reject_inconsistent_frozen_trade(price_day_factory, frozen_trade, battery, change):
    """Actual scoring cannot accept physically inconsistent frozen quantities/windows."""
    bad = dict(frozen_trade, **change)
    before = deepcopy(bad)
    with pytest.raises(Exception):
        t.validate_scoring_inputs(bad, price_day_factory(column="actual_rrp"), battery=battery)
    assert bad == before


def test_u10_fixed_heuristic_has_no_forecast_profit_filter(battery, policy, energy_map):
    """The fixed comparator chooses its specified cycle without any price input."""
    result = t.select_fixed_schedule(ORIGIN, policy, energy_map, battery=battery)
    assert result["trading_decision"] == "trade"
    assert result["charge_start"] == ORIGIN + pd.Timedelta(hours=2)
    assert result["charge_end"] == ORIGIN + pd.Timedelta(hours=4)
    assert result["discharge_start"] == ORIGIN + pd.Timedelta(hours=18)
    assert result["discharge_end"] == ORIGIN + pd.Timedelta(hours=20)
    assert result["grid_input_mwh"] == 2. and result["grid_output_mwh"] == pytest.approx(1.805)
    assert result["predicted_margin_aud"] is None


def test_u10_fractional_hour_heuristic_stays_on_grid(battery, policy):
    """Generic five-minute heuristic durations do not accumulate timestamp rounding."""
    selected = replace(policy, charge_durations=(1/12,), discharge_duration=1/12, heuristic_charge_duration=1/12)
    result = t.select_fixed_schedule(ORIGIN, selected, {1/12: 1/12}, battery=battery)
    assert result["charge_end"] - result["charge_start"] == pd.Timedelta(minutes=5)
    assert result["discharge_end"] - result["discharge_start"] == pd.Timedelta(minutes=5)
