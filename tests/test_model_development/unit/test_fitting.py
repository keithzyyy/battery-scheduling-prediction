"""U11-U13: controlled estimator inputs and daily fitting coordination."""

from copy import deepcopy

import numpy as np
import pandas as pd
import pytest

import src.model_development as model


@pytest.fixture
def estimator_boundary(monkeypatch):
    """Capture independent fitting inputs at the external estimator boundary."""
    captures = []

    class Estimator:
        """A fitting-only test double that records the X/y actually supplied."""
        def __init__(self, **parameters):
            """Retain independent constructor settings for inspection."""
            self.parameters = deepcopy(parameters)

        def fit(self, X, y):
            """Capture fitting values without replacing any feature/report logic."""
            captures.append((self, X.copy(deep=True), np.array(y, copy=True)))
            return self

    monkeypatch.setattr(model, "HistGradientBoostingRegressor", Estimator)
    return captures


@pytest.mark.parametrize("problem", ["missing_mask", "index", "identity", "target_flag", "fit_mask", "future",
    "empty", "infinite_target", "seed", "seed_bool", "seed_float", "mask_type", "null_mask",
    "early_stopping", "warm_start", "all_missing"])
def test_u11_reject_invalid_fitting_inputs_before_estimator_fit(fitting_case, estimator_boundary, problem):
    """Invalid masks/labels/settings are rejected without altering caller state."""
    # Arrange
    case = fitting_case
    if problem == "missing_mask": case.eligibility = case.eligibility.drop(columns="use_for_fit")
    elif problem == "index": case.eligibility.index = range(10, 15)
    elif problem == "identity": case.eligibility.loc[0, "region"] = "NSW1"
    elif problem == "target_flag": case.eligibility.loc[2, "target_observed"] = True
    elif problem == "fit_mask": case.eligibility.loc[3, "use_for_fit"] = False
    elif problem == "future": case.origin = case.start
    elif problem == "empty":
        case.eligibility["in_fitting_population"] = False
        case.eligibility["use_for_fit"] = False
    elif problem == "infinite_target": case.table.loc[1, "rrp"] = np.inf
    elif problem == "seed": case.parameters.pop("random_state")
    elif problem == "seed_bool": case.parameters["random_state"] = True
    elif problem == "seed_float": case.parameters["random_state"] = 42.
    elif problem == "mask_type": case.eligibility["use_for_fit"] = case.eligibility["use_for_fit"].astype(int)
    elif problem == "null_mask":
        case.eligibility["use_for_fit"] = pd.array([False, True, False, pd.NA, True], dtype="boolean")
    elif problem in ("early_stopping", "warm_start"): case.parameters[problem] = True
    else: case.table["rrp_lag_1"] = np.nan
    table, eligibility, params = case.table.copy(deep=True), case.eligibility.copy(deep=True), deepcopy(case.parameters)
    # Act / Assert
    with pytest.raises((TypeError, ValueError)) as caught:
        model.fit_forecaster(case.table, case.eligibility, case.config, case.parameters, origin=case.origin)
    if problem == "all_missing": assert "rrp_lag_1" in str(caught.value)
    assert not estimator_boundary
    pd.testing.assert_frame_equal(case.table, table)
    pd.testing.assert_frame_equal(case.eligibility, eligibility)
    assert case.parameters == params


def test_u12_fit_fresh_estimators_on_observed_eligible_labels(fitting_case, estimator_boundary):
    """Two fits retain partial predictor NaNs and exclude only context/unobserved targets."""
    # Arrange
    case = fitting_case
    baseline = (case.history.copy(deep=True), case.table.copy(deep=True), case.eligibility.copy(deep=True), deepcopy(case.parameters))
    # Act
    first = model.fit_forecaster(case.table, case.eligibility, case.config, case.parameters, origin=case.origin)
    second = model.fit_forecaster(case.table, case.eligibility, case.config, case.parameters, origin=case.origin)
    # Assert
    assert first.model is not second.model
    assert {capture[0] for capture in estimator_boundary} == {first.model, second.model}
    assert first.feature_config == case.config and first.origin == case.origin
    assert np.isfinite(first.fit_seconds) and first.fit_seconds >= 0
    for estimator, X, y in estimator_boundary:
        assert tuple(X) == ("hour_interval_start", "rrp_lag_1")
        assert X["hour_interval_start"].cat.categories.tolist() == list(range(24))
        np.testing.assert_allclose(X["rrp_lag_1"], [100, np.nan, 30], equal_nan=True)
        np.testing.assert_array_equal(y, [10, 30, 40])
        assert estimator.parameters == case.parameters
    pd.testing.assert_frame_equal(case.history, baseline[0])
    pd.testing.assert_frame_equal(case.table, baseline[1])
    pd.testing.assert_frame_equal(case.eligibility, baseline[2])
    assert case.parameters == baseline[3]


@pytest.mark.parametrize("retain_details", [False, True])
def test_u13_daily_fit_coordinates_features_reports_and_fitting(fitting_case, monkeypatch, retain_details):
    """Daily fitting forwards the intended table/mask and exposes compact or detailed diagnostics."""
    # Arrange
    case = fitting_case
    events = []
    summary = pd.DataFrame({"feature": ["rrp_lag_1"], "n_missing": [2]})
    details = pd.DataFrame({"feature": ["rrp_lag_1"]})
    fitted = model.FittedForecaster(object(), case.config, case.origin, .01)

    def generate(history, config):
        """Capture source identity before returning a hand-arranged candidate table."""
        events.append(("features", history.copy(deep=True)))
        assert config == case.config
        return case.table.copy(deep=True)

    def report(history, table, config, **kwargs):
        """Return explicit diagnostic/eligibility values independently of production reporting."""
        events.append(("report", table.copy(deep=True)))
        assert kwargs == {"origin": case.origin, "fitting_start": case.start}
        return {"summary": summary.copy(), "details": details.copy(), "eligibility": case.eligibility.copy()}

    def fit(table, eligibility, config, params, *, origin):
        """Inspect all fitting inputs before returning the declared fitted association."""
        events.append(("fit", eligibility.copy(deep=True)))
        pd.testing.assert_frame_equal(table, case.table)
        pd.testing.assert_frame_equal(eligibility, case.eligibility)
        assert config == case.config and params == case.parameters and origin == case.origin
        return fitted

    monkeypatch.setattr(model, "generate_training_features", generate)
    monkeypatch.setattr(model, "report_feature_availability", report)
    monkeypatch.setattr(model, "fit_forecaster", fit)
    # Act
    result, diagnostics = model.run_daily_fit(case.history, origin=case.origin, fitting_start=case.start,
        feature_config=case.config, model_params=case.parameters, retain_details=retain_details, verbose=False)
    # Assert
    assert result is fitted
    labels = [event[0] for event in events]
    assert labels.index("features") < labels.index("report") < labels.index("fit")
    assert diagnostics["counts"] == {"history_rows": 5, "fitting_population_rows": 4,
        "fitting_rows": 3, "missing_targets_excluded": 1}
    pd.testing.assert_frame_equal(diagnostics["availability_summary"], summary)
    assert all(np.isfinite(value) and value >= 0 for value in diagnostics["timings"].values())
    assert ("eligibility" in diagnostics) is retain_details
    assert ("availability_details" in diagnostics) is retain_details


@pytest.mark.parametrize("stage", ["generate_training_features", "report_feature_availability", "fit_forecaster"])
def test_u13_daily_fit_propagates_stage_failures(fitting_case, monkeypatch, stage):
    """A failing daily-fit stage escapes without entering later stages."""
    # Arrange
    case, events = fitting_case, []
    problem = RuntimeError("synthetic daily-fit failure")
    stages = ["generate_training_features", "report_feature_availability", "fit_forecaster"]

    def boundary(name):
        """Construct a stage-specific result/error without consulting implementation details."""
        def call(*args, **kwargs):
            """Record an event and either stop or return the preceding stage's fixture."""
            events.append(name)
            if name == stage: raise problem
            if name == stages[0]: return case.table.copy()
            return {"summary": pd.DataFrame(), "details": pd.DataFrame(), "eligibility": case.eligibility.copy()}
        return call

    for name in stages: monkeypatch.setattr(model, name, boundary(name))
    # Act / Assert
    with pytest.raises(RuntimeError) as caught:
        model.run_daily_fit(case.history, origin=case.origin, fitting_start=case.start,
                           feature_config=case.config, model_params=case.parameters, verbose=False)
    assert caught.value is problem
    assert events[-1] == stage
    assert set(events) == set(stages[:stages.index(stage) + 1])
