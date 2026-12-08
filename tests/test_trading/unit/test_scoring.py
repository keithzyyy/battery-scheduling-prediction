"""U11: actual-price accounting never changes the frozen trading decision."""

from copy import deepcopy

import numpy as np
import pandas as pd
import pytest

import src.trading as t
from ..conftest import ORIGIN


@pytest.mark.parametrize("price,expected", [(None, 62.45), (100., -37.55), (-100., 1.45)])
def test_u11_actuals_substitute_into_frozen_accounting(price_day_factory, frozen_trade, battery, price, expected):
    """Realised losses and negative-price gains are retained without reoptimization."""
    # Arrange
    actuals = price_day_factory(column="actual_rrp", prices=price)
    before = deepcopy(frozen_trade)
    source = actuals.copy(deep=True)
    # Act
    score = t.score_schedule(frozen_trade, actuals, battery=battery)
    # Assert
    assert score["realised_margin_status"] == "calculated"
    assert score["realised_margin_aud"] == pytest.approx(expected)
    assert score["wear_cost_aud"] == pytest.approx(18.05)
    if price is None:
        assert score["realised_charge_cost_aud"] == pytest.approx(100.)
        assert score["realised_revenue_aud"] == pytest.approx(180.5)
    assert frozen_trade == before
    pd.testing.assert_frame_equal(actuals, source)


@pytest.mark.parametrize("kind", ["absent", "null", "nonfinite"])
@pytest.mark.parametrize("position,known", [(0, True), (24, False), (216, False)])
def test_u11_only_required_actual_prices_control_availability(price_day_factory, frozen_trade, battery, kind, position, known):
    """Required gaps block calculation; unrelated gaps cannot invalidate a trade."""
    # Arrange
    actuals = price_day_factory(column="actual_rrp")
    if kind == "absent": actuals = actuals.drop(index=position)
    else: actuals.loc[position, "actual_rrp"] = np.nan if kind == "null" else -np.inf
    # Act
    result = t.score_schedule(frozen_trade, actuals, battery=battery)
    # Assert
    assert result["realised_margin_status"] == ("calculated" if known else "missing_actual_prices")
    assert result["unavailable_actual_price_count"] == (0 if known else 1)
    if not known:
        assert result["realised_margin_aud"] is None and result["realised_margin_explanation"]


@pytest.mark.parametrize("decision,status,margin,count", [
    ("idle", "zero_from_idle", 0., 0), ("unavailable", "no_trading_decision", None, None)])
def test_u11_idle_zero_does_not_require_actual_prices(price_day_factory, frozen_trade, battery, decision, status, margin, count):
    """A known zero and an unknown outcome retain different financial meanings."""
    schedule = dict(frozen_trade, trading_decision=decision)
    result = t.score_schedule(schedule, price_day_factory(column="actual_rrp").iloc[:0], battery=battery)
    assert result["realised_margin_status"] == status
    assert result["realised_margin_aud"] == margin
    assert result["unavailable_actual_price_count"] == count


def test_u11_last_settlement_ending_is_included(price_day_factory, frozen_trade, battery):
    """The interval ending at next midnight contributes to a final discharge block."""
    # Arrange
    schedule = dict(frozen_trade, discharge_start=ORIGIN + pd.Timedelta(hours=22),
                    discharge_end=ORIGIN + pd.Timedelta(days=1))
    actuals = price_day_factory(column="actual_rrp", prices=70.)
    actuals.loc[287, "actual_rrp"] = 310.
    # Act
    result = t.score_schedule(schedule, actuals, battery=battery)
    # Assert
    assert result["realised_revenue_aud"] == pytest.approx(1.805 * 80.)
