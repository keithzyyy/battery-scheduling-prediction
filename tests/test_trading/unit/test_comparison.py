"""U12: financial comparisons use exactly the same known-outcome dates."""

from copy import deepcopy

import pandas as pd
import pytest

import src.trading as t
from ..conftest import ORIGIN


def test_u12_matched_dates_reproduce_example_m(daily_result_factory):
    """Nine retained results yield only A/C in the primary three-way comparison."""
    # Arrange
    records = [daily_result_factory(),
        daily_result_factory(ORIGIN + pd.Timedelta(days=1), (None, 20., 5.)),
        daily_result_factory(ORIGIN + pd.Timedelta(days=2), (0., -5., -10.), idle=("hgb",))]
    before = deepcopy(records)
    # Act
    daily, comparison = t.build_trading_comparison(records)
    # Assert
    assert len(daily) == 9 and comparison["origin"].tolist() == [ORIGIN, ORIGIN + pd.Timedelta(days=2)]
    assert comparison[["hgb_margin_aud", "baseline_margin_aud", "heuristic_margin_aud"]].sum().tolist() == [50., 25., -20.]
    assert comparison[["hgb_minus_baseline_aud", "hgb_minus_heuristic_aud"]].sum().tolist() == [25., 70.]
    assert daily["comparison_eligible"].tolist() == [True] * 3 + [False] * 3 + [True] * 3
    assert daily.loc[3, "realised_margin_status"] == "missing_actual_prices"
    assert pd.isna(daily.loc[3, "realised_margin_aud"])
    assert daily.loc[6, "realised_margin_status"] == "zero_from_idle" and daily.loc[6, "realised_margin_aud"] == 0.
    assert str(daily["realised_margin_aud"].dtype) == "float64"
    assert str(daily["unavailable_actual_price_count"].dtype) == "Int64"
    assert daily["origin"].dt.strftime("%z").unique().tolist() == ["+1000"]
    assert records == before


@pytest.mark.parametrize("empty", [False, True])
def test_u12_empty_coverage_retains_defined_table_shapes(daily_result_factory, empty):
    """Unknown outcomes remain available for inspection even with no comparison."""
    # Arrange
    records = [] if empty else [daily_result_factory(unavailable=("baseline",))]
    # Act
    daily, comparison = t.build_trading_comparison(records)
    # Assert
    assert len(daily) == (0 if empty else 3) and comparison.empty
    assert {"origin", "hgb_margin_aud", "baseline_margin_aud", "heuristic_margin_aud",
            "hgb_minus_baseline_aud", "hgb_minus_heuristic_aud"} == set(comparison)
    assert str(comparison["hgb_margin_aud"].dtype) == "float64"
    if not empty:
        assert not daily["comparison_eligible"].any()
        assert pd.isna(daily.loc[1, "unavailable_actual_price_count"])
        assert daily.loc[1, "comparison_exclusion_explanation"]


@pytest.mark.parametrize("kind", ["repeat", "missing_strategy", "invalid_pair", "numeric_unknown", "nonzero_idle"])
def test_u12_reject_contradictory_records(daily_result_factory, kind):
    """Contradictions cannot silently improve the comparison population."""
    # Arrange
    record = daily_result_factory()
    records = [record]
    if kind == "repeat": records.append(deepcopy(record))
    elif kind == "missing_strategy": del record["scores"]["baseline"]
    elif kind == "invalid_pair": record["scores"]["hgb"]["realised_margin_status"] = "zero_from_idle"
    elif kind == "numeric_unknown": record["scores"]["hgb"]["realised_margin_status"] = "missing_actual_prices"
    else:
        record["schedules"]["hgb"]["trading_decision"] = "idle"
        record["scores"]["hgb"]["realised_margin_status"] = "zero_from_idle"
    before = deepcopy(records)
    # Act
    with pytest.raises(Exception):
        t.build_trading_comparison(records)
    # Assert
    assert records == before
