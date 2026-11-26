"""U17: hand-calculated errors, missing outcomes and interval-weighted metrics."""

import numpy as np
import pandas as pd
import pytest

from src.model_development import evaluate_frozen_predictions
from ..conftest import ORIGIN


@pytest.mark.parametrize("absent", [(), (1,)], ids=["present-null", "absent-row"])
def test_u17_score_only_observed_actuals_and_preserve_inputs(prediction_factory, absent):
    """Errors are +10/null/+5 and missing-row versus source-null counts stay distinct."""
    # Arrange
    predictions, actuals = prediction_factory(absent=absent)
    before = predictions.copy(deep=True), actuals.copy(deep=True)
    # Act
    result = evaluate_frozen_predictions(predictions, actuals)
    # Assert
    scored, overall = result["predictions"], result["overall_metrics"].iloc[0]
    np.testing.assert_allclose(scored["error"], [10, np.nan, 5], equal_nan=True)
    assert scored["is_scored"].tolist() == [True, False, True]
    assert overall["n_predictions"] == 3 and overall["n_scored"] == 2
    assert overall["mae"] == 7.5 and overall["rmse"] == pytest.approx(np.sqrt(62.5))
    assert overall["n_unavailable_actual_rows"] == int(bool(absent))
    assert overall["n_null_actual_rrp"] == int(not absent)
    assert scored["actual_row_present"].tolist() == [True, not bool(absent), True]
    pd.testing.assert_frame_equal(predictions, before[0])
    pd.testing.assert_frame_equal(actuals, before[1])


def test_u17_pooled_metrics_weight_intervals_not_days(prediction_factory):
    """One error 10 and two errors 0 give pooled MAE 10/3 and RMSE sqrt(100/3)."""
    # Arrange
    predictions, actuals = prediction_factory(predicted=(10, 0, 0), actual=(0, 0, 0),
        origins=[ORIGIN, ORIGIN + pd.Timedelta(days=1), ORIGIN + pd.Timedelta(days=1)])
    # Act
    result = evaluate_frozen_predictions(predictions, actuals)
    # Assert
    assert result["daily_metrics"]["mae"].tolist() == [10., 0.]
    assert result["overall_metrics"]["mae"].iloc[0] == pytest.approx(10 / 3)
    assert result["overall_metrics"]["rmse"].iloc[0] == pytest.approx(np.sqrt(100 / 3))


def test_u17_all_unavailable_actual_prices_return_unavailable_scores(prediction_factory):
    """Zero observed labels is normal with zero coverage and NaN errors, not perfect scores."""
    # Arrange
    predictions, actuals = prediction_factory(actual=(np.nan, np.nan, np.nan))
    # Act
    result = evaluate_frozen_predictions(predictions, actuals)
    # Assert
    overall = result["overall_metrics"].iloc[0]
    assert overall["n_scored"] == overall["scored_fraction"] == 0
    assert overall["n_null_actual_rrp"] == 3
    assert pd.isna(overall["mae"]) and pd.isna(overall["rmse"])


@pytest.mark.parametrize("problem", ["duplicate_actual", "duplicate_prediction", "null_key", "text", "infinite"])
def test_u17_reject_ambiguous_keys_or_untyped_actuals(prediction_factory, problem):
    """Scoring cannot silently multiply targets or reinterpret invalid actual values."""
    # Arrange
    predictions, actuals = prediction_factory()
    if problem == "duplicate_actual": actuals = pd.concat([actuals, actuals.iloc[:1]])
    elif problem == "duplicate_prediction": predictions = pd.concat([predictions, predictions.iloc[:1]])
    elif problem == "null_key": actuals.loc[0, "region"] = None
    elif problem == "text": actuals["rrp"] = ["40", "", "60"]
    else: actuals.loc[0, "rrp"] = np.inf
    # Act / Assert
    with pytest.raises(Exception): evaluate_frozen_predictions(predictions, actuals)
