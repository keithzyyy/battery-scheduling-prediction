"""Independent in-memory observations and hand-arranged engine boundary data."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
import requests

from src.model_development import FeatureConfig


MARKET = timezone(timedelta(hours=10))
FIVE_MINUTES = timedelta(minutes=5)
ORIGIN = pd.Timestamp(datetime(2023, 1, 1, tzinfo=MARKET))
FITTING_START = pd.Timestamp(datetime(2022, 1, 1, tzinfo=MARKET))


@pytest.fixture(autouse=True)
def block_live_http(monkeypatch):
    """Reject accidental HTTP without touching a network connection."""
    def blocked(*args, **kwargs):
        """Fail immediately rather than attempting a live request."""
        pytest.fail("Live HTTP is forbidden in modelling engine tests.")
    monkeypatch.setattr(requests.sessions.Session, "request", blocked)


@pytest.fixture
def history_factory():
    """Construct fresh source rows using ordinary five-minute date arithmetic."""
    def make(*, first=None, periods=8, prices=None, demand=None, index=None, extra=None):
        """Build one independent source table with explicit optional measurements."""
        first = datetime(2023, 1, 1, 0, 5, tzinfo=MARKET) if first is None else pd.Timestamp(first).to_pydatetime()
        if prices is not None:
            periods = len(prices)
        ends = [first + i * FIVE_MINUTES for i in range(periods)]
        frame = pd.DataFrame({
            "region": ["VIC1"] * periods,
            "settlement_date": pd.DatetimeIndex(ends),
            "interval_start": pd.DatetimeIndex([end - FIVE_MINUTES for end in ends]),
            "rrp": np.asarray(prices if prices is not None else [20. + i for i in range(periods)], dtype=float),
            "total_demand": np.asarray(demand if demand is not None else [1000. + 3 * i for i in range(periods)], dtype=float),
        })
        if index is not None:
            frame.index = index
        for name, values in (extra or {}).items():
            frame[name] = values
        return frame
    return make


@pytest.fixture
def feature_rows_factory(history_factory):
    """Arrange source, predictors and eligibility without calling production transforms."""
    def make():
        """Return the hand-written context/target/null fitting example."""
        history = history_factory(first="2023-01-01 00:00+10:00", prices=[100, 10, np.nan, 30, 40])
        table = history.assign(hour_interval_start=[23, 0, 0, 0, 0], rrp_lag_1=[np.nan, 100, 10, np.nan, 30])
        eligibility = history[["region", "settlement_date"]].copy()
        eligibility["in_fitting_population"] = [False, True, True, True, True]
        eligibility["target_observed"] = [True, True, False, True, True]
        eligibility["selected_predictors_complete"] = [False, True, True, False, True]
        eligibility["use_for_fit"] = [False, True, False, True, True]
        return history, table, eligibility
    return make


@pytest.fixture
def minimal_config():
    """Select one calendar and one causal lag, with every other family disabled."""
    return FeatureConfig(calendar_features=("hour",), calendar_interactions=(), price_lags=(1,),
                         price_statistics=(), demand_lags_days=(), price_conditions=(), calendar_profile_keys=None)


@pytest.fixture
def model_parameters():
    """Return fresh fixed-seed, fresh-fit estimator settings."""
    return {"random_state": 42, "early_stopping": False, "warm_start": False,
            "categorical_features": "from_dtype", "max_iter": 2, "min_samples_leaf": 5}


@pytest.fixture
def fitting_case(feature_rows_factory, minimal_config, model_parameters):
    """Bundle independently arranged fitting data and its population boundaries."""
    history, table, eligibility = feature_rows_factory()
    return SimpleNamespace(history=history, table=table, eligibility=eligibility,
                           config=minimal_config, parameters=model_parameters,
                           start=ORIGIN, origin=ORIGIN + timedelta(days=1))


@pytest.fixture
def prediction_factory():
    """Arrange finite predictions and separate actual outcomes from explicit values."""
    def make(*, predicted=(50., 55., 65.), actual=(40., np.nan, 60.), origins=None, absent=()):
        """Build forecast identities and independently supplied actual outcomes."""
        if origins is None:
            origins = [ORIGIN] * len(predicted)
        counters, rows, outcomes = {}, [], []
        for i, (origin, value, price) in enumerate(zip(origins, predicted, actual)):
            step = counters.get(origin, 0) + 1
            counters[origin] = step
            end = origin + step * FIVE_MINUTES
            rows.append({"region": "VIC1", "forecast_origin": origin, "step": step,
                         "interval_start": end - FIVE_MINUTES, "settlement_date": end,
                         "predicted_rrp": float(value)})
            if i not in absent:
                outcomes.append({"region": "VIC1", "settlement_date": end, "rrp": float(price)})
        actuals = pd.DataFrame(outcomes, columns=["region", "settlement_date", "rrp"])
        actuals["rrp"] = actuals["rrp"].astype(float)
        return pd.DataFrame(rows), actuals
    return make


@pytest.fixture
def small_engine_history(history_factory):
    """Provide five operating days ending 3 January midnight, independently generated."""
    positions = np.arange(1440)
    return history_factory(first="2022-12-29 00:05+10:00",
                           prices=20 + 5 * np.sin(positions / 17) + positions % 97 / 10,
                           demand=1000 + (positions % 73) * 3)


@pytest.fixture
def small_engine_settings(model_parameters):
    """Keep real fits small while exercising every configured feature family."""
    return {"fitting_start": FITTING_START,
            "feature_config": FeatureConfig(price_lags=(1, 12, 288), price_window=4, condition_window=4),
            "model_params": model_parameters, "verbose": False}
