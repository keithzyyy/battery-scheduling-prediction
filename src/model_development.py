"""Prepare observations, fit daily price models and replay recursive forecasts.

The modelling engine uses a fixed UTC+10 midnight information cutoff and retains
actual history independently of fitting eligibility and temporary predictions.
Input helpers resolve explicitly requested publications, prepare typed history
and adapt feature/origin settings without reading project configuration.

Explicit calls can load publications, tune parameters and compare forecasts with
a previous-day baseline. Run artifacts record inputs and outcomes independently
of logging. Imports perform no application I/O, model fitting or logging setup;
callers own handlers and execution configuration. Entrypoints remain separate.
"""

from collections.abc import Mapping
from dataclasses import asdict, dataclass, fields
from datetime import datetime, timedelta, timezone
import json
import logging
from numbers import Integral, Real
import os
from pathlib import Path
import re
from time import perf_counter
from uuid import uuid4

import duckdb
import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor

from src.ingestion import validate_ingestion_inputs
from src.utils.file_utils import write_bytes_atomic, write_json_atomic
from src.validation import read_current_version


logger = logging.getLogger(__name__)
NEM_TIME = timezone(timedelta(hours=10))


# Historical training features preserve the notebook's numerical contracts.
def generate_feature_table(
    data: pd.DataFrame,
    *,
    price_lags: tuple[int, ...] = (1, 12, 288, 2016),
    price_window: int = 288,
    demand_lags_days: tuple[int, ...] = (1,),
    condition_window: int = 288,
    high_price_threshold: float = 1000.0,
    low_price_threshold: float = -50.0,
    calendar_profile_keys: tuple[str, ...] | None = (
        "month_interval_start",
        "hour_interval_start",
    ),
    calendar_profile_min_observations: int = 1,
) -> pd.DataFrame:
    """Return source columns plus causal features for historical training rows.

    Each row's settlement_date identifies its target interval ending.
    Calendar features describe interval_start; historical features use
    strictly earlier observations.

    Parameters
    ----------
    data:
        One nonempty region with unique, chronologically ordered timestamps
        on a complete five-minute grid in fixed UTC+10. Required columns:
        region, settlement_date, interval_start, rrp and total_demand.
        interval_start must equal settlement_date minus five minutes.
        Price/demand must already be real numeric values; nulls are allowed.
    price_lags:
        Distinct positive lags measured in five-minute intervals.
        An empty tuple disables price-lag generation.
    price_window:
        Preceding-window size for mean, median, population standard deviation
        (ddof=0), range and IQR. Quartiles use linear interpolation.
        Every value in the required window must be non-null.
    demand_lags_days:
        Distinct positive whole-day lags. For example, (1, 7) generates
        demand_lag_1d and demand_lag_7d using shifts of 288 and 2016 rows.
        An empty tuple disables demand-lag generation.
        Whole-day lags remain historical throughout our 288-step daily forecast.
    condition_window:
        Number of preceding intervals for zero, negative and threshold
        fractions. Every value in the required window must be non-null.
    high_price_threshold, low_price_threshold:
        Finite thresholds in AUD/MWh. Comparisons are strictly above/below;
        their values appear in generated column names.
    calendar_profile_keys:
        Distinct base calendar columns defining comparable observations.
        None disables profiles. Month/hour grouping spans years and includes
        all earlier matching five-minute observations.
    calendar_profile_min_observations:
        Minimum earlier non-null matching prices before returning profile
        mean/median. The prior count is returned even below this threshold.

    Returns
    -------
    pd.DataFrame
        Source columns plus generated features, preserving rows, index,
        ordering and source values. Unavailable features remain null.
        Existing columns with generated names are replaced.

    Raises
    ------
    TypeError, ValueError
        Invalid settings, malformed structure, nonnumeric/nonfinite
        measurements or violations of the timestamp/population contract.

    Notes
    -----
    No rows are dropped and no values are imputed or clipped. This function
    does not select X/y, fit preprocessing/models or construct recursive
    prediction state. Generate a fitting subset separately while retaining
    the complete history.

    Price lags/windows use five-minute units; demand_lags_days uses days.
    This replaces the previous demand_lags argument and demand_lag_K names.
    """
    from datetime import timedelta, timezone
    from numbers import Integral, Real

    # 0. Validate settings before calculating features.
    #    In particular, bool is an integer subclass in Python, but True must
    #    not silently become a one-day lag or a one-observation window.
    def require_positive_integer(value: object, name: str) -> None:
        """Reject booleans and nonpositive/noninteger counts."""
        if isinstance(value, (bool, np.bool_)) or not isinstance(value, Integral):
            raise TypeError(f"{name} must be a positive integer.")
        if value < 1:
            raise ValueError(f"{name} must be a positive integer.")

    for name, lags in (
        ("price_lags", price_lags),
        ("demand_lags_days", demand_lags_days),
    ):
        if not isinstance(lags, tuple):
            raise TypeError(f"{name} must be a tuple of positive integers.")
        for lag in lags:
            require_positive_integer(lag, name)
        if len(lags) != len(set(lags)):
            raise ValueError(f"{name} must not contain duplicate lags.")

    for name, value in (
        ("price_window", price_window),
        ("condition_window", condition_window),
        ("calendar_profile_min_observations", calendar_profile_min_observations),
    ):
        require_positive_integer(value, name)

    for name, value in (
        ("high_price_threshold", high_price_threshold),
        ("low_price_threshold", low_price_threshold),
    ):
        if isinstance(value, (bool, np.bool_)) or not isinstance(value, Real):
            raise TypeError(f"{name} must be a finite real number.")
        if not np.isfinite(value):
            raise ValueError(f"{name} must be finite.")

    calendar_columns = (
        "hour_interval_start",
        "day_of_week_interval_start",
        "is_weekend_interval_start",
        "month_interval_start",
        "five_minute_slot_interval_start",
    )

    if calendar_profile_keys is not None:
        if not isinstance(calendar_profile_keys, tuple):
            raise TypeError("calendar_profile_keys must be a tuple or None.")
        if (
            not calendar_profile_keys
            or any(not isinstance(key, str) for key in calendar_profile_keys)
        ):
            raise ValueError("calendar_profile_keys needs nonempty string keys.")
        if (
            len(set(calendar_profile_keys)) != len(calendar_profile_keys)
            or any(key not in calendar_columns for key in calendar_profile_keys)
        ):
            raise ValueError(
                "Profile keys must be distinct base calendar columns: "
                f"{calendar_columns}."
            )

    # Validate the source population. Shifting by rows is only equivalent to
    # shifting by elapsed five-minute intervals when this grid is intact.
    if not isinstance(data, pd.DataFrame):
        raise TypeError("data must be a pandas DataFrame.")

    required = {
        "region", "settlement_date", "interval_start", "rrp", "total_demand"
    }
    if not data.columns.is_unique or not required.issubset(data.columns):
        raise ValueError(
            f"data needs unique columns including {sorted(required)}."
        )
    if data.empty:
        raise ValueError("data must contain observations.")
    if data["region"].isna().any() or data["region"].nunique() != 1:
        raise ValueError("Select exactly one non-null region.")

    market_timezone = timezone(timedelta(hours=10))
    time_indexes = {}

    for column in ("settlement_date", "interval_start"):
        try:
            source_timezone = data[column].dt.tz
        except AttributeError as exc:
            raise TypeError(
                f"{column} must contain timezone-aware datetimes."
            ) from exc

        if source_timezone is None:
            raise ValueError(f"{column} must be timezone-aware UTC+10.")

        index = pd.DatetimeIndex(data[column])

        if index.hasnans or index.has_duplicates:
            raise ValueError(f"{column} must be non-null and unique.")

        nem_index = index.tz_convert(market_timezone)

        # Compare wall clocks as well as instants. Conversion to NEM time
        # belongs upstream; do not silently reinterpret local/DST clocks here.
        if not index.tz_localize(None).equals(nem_index.tz_localize(None)):
            raise ValueError(
                f"Convert {column} to fixed UTC+10 before feature creation."
            )
        if not index.equals(index.floor("5min")):
            raise ValueError(f"{column} must align to five-minute boundaries.")
        if not index.is_monotonic_increasing:
            raise ValueError(f"{column} must already be chronologically ordered.")
        if ((index[1:] - index[:-1]) != pd.Timedelta(minutes=5)).any():
            raise ValueError(f"{column} must form a complete five-minute grid.")

        time_indexes[column] = index

    if not time_indexes["interval_start"].equals(
        time_indexes["settlement_date"] - pd.Timedelta(minutes=5)
    ):
        raise ValueError(
            "interval_start must equal settlement_date minus five minutes."
        )

    # Private positional indexes avoid accidental alignment when the original
    # DataFrame index contains repeated labels. Source columns remain untouched.
    values = {}
    for column in ("rrp", "total_demand"):
        dtype = data[column].dtype
        if (
            not pd.api.types.is_numeric_dtype(dtype)
            or pd.api.types.is_bool_dtype(dtype)
            or pd.api.types.is_complex_dtype(dtype)
        ):
            raise TypeError(f"{column} must already contain real numeric values.")

        numeric = data[column].to_numpy(
            dtype=float, na_value=np.nan, copy=True
        )
        if not (np.isfinite(numeric) | np.isnan(numeric)).all():
            raise ValueError(f"{column} contains infinite values.")

        values[column] = pd.Series(numeric)

    prices = values["rrp"]
    demand = values["total_demand"]
    data_cp = data.copy()

    # 1. Calendar features describe the target interval start.
    data_cp = data_cp.assign(
        hour_interval_start=pd.col("interval_start").dt.hour,
        day_of_week_interval_start=pd.col("interval_start").dt.dayofweek,
        is_weekend_interval_start=(
            pd.col("interval_start").dt.dayofweek.isin([5, 6])
        ),
        month_interval_start=pd.col("interval_start").dt.month,
        # Total minutes since midnight, grouped into five-minute slots.
        five_minute_slot_interval_start=(
            (
                pd.col("interval_start").dt.hour * 60
                + pd.col("interval_start").dt.minute
            ) // 5
        ),
    )

    # 2. Preserve the selective interactions.
    #    These are EDA-motivated candidates, not established explanations.
    data_cp = data_cp.assign(
        # Inclusive hours 11–13 cover interval starts in [11:00, 14:00).
        noon_second_half_year_interval_start=(
            pd.col("month_interval_start").between(7, 12)
            & pd.col("hour_interval_start").between(11, 13)
        ),
        # Inclusive hours 17–20 cover interval starts in [17:00, 21:00).
        midyear_evening_interval_start=(
            pd.col("month_interval_start").between(6, 8)
            & pd.col("hour_interval_start").between(17, 20)
        ),
    )

    # 3. Price lags are measured in five-minute intervals.
    #    Insufficient preceding history stays null; retain the target row.
    features = {}
    for lag in price_lags:
        features[f"rrp_lag_{lag}"] = prices.shift(lag)

    # 4. Shift BEFORE rolling so the target cannot enter its own features.
    #    Require the complete preceding window, including non-null values.
    past_prices = prices.shift(1)
    rolling_prices = past_prices.rolling(
        window=price_window,
        min_periods=price_window,
    )
    features[f"rrp_mean_{price_window}"] = rolling_prices.mean()
    features[f"rrp_median_{price_window}"] = rolling_prices.median()

    # 5. Spread uses the same window. ddof=0 gives population standard
    #    deviation; IQR summarizes the middle half rather than the full range.
    features[f"rrp_std_{price_window}"] = rolling_prices.std(ddof=0)
    features[f"rrp_range_{price_window}"] = (
        rolling_prices.max() - rolling_prices.min()
    )
    features[f"rrp_iqr_{price_window}"] = (
        rolling_prices.quantile(0.75, interpolation="linear")
        - rolling_prices.quantile(0.25, interpolation="linear")
    )

    # 6. Demand settings use whole days: callers request (1, 2, 7),
    #    not (288, 576, 2016). Every day contains 288 NEM five-minute slots.
    #    Positive whole-day lags remain historical across our daily horizon.
    for days in demand_lags_days:
        lag_steps = 288 * int(days)
        features[f"demand_lag_{days}d"] = demand.shift(lag_steps)

    # 7. Preserve missing values in event indicators. A missing price must
    #    not become False and count as a known non-event.
    conditions = {
        f"rrp_zero_fraction_{condition_window}": past_prices.eq(0),
        f"rrp_negative_fraction_{condition_window}": past_prices.lt(0),
        f"rrp_above_{high_price_threshold:g}_fraction_{condition_window}":
            past_prices.gt(high_price_threshold),
        f"rrp_below_{low_price_threshold:g}_fraction_{condition_window}":
            past_prices.lt(low_price_threshold),
    }

    for name, condition in conditions.items():
        indicator = condition.astype(float).where(past_prices.notna())
        features[name] = indicator.rolling(
            window=condition_window,
            min_periods=condition_window,
        ).mean()

    # 8. Profiles pool earlier prices sharing the selected calendar keys.
    #    Shift within each group before expanding: never include the target.
    if calendar_profile_keys is not None:
        profile_data = pd.DataFrame({
            key: data_cp[key].to_numpy()
            for key in calendar_profile_keys
        })
        profile_data["_historical_rrp"] = prices.to_numpy()

        groups = profile_data.groupby(
            list(calendar_profile_keys),
            sort=False,
            observed=True,
        )["_historical_rrp"]

        # Count valid prior prices, even before the minimum is reached.
        features["rrp_profile_count"] = groups.transform(
            lambda group: group.notna().astype("int64").cumsum().shift(
                1, fill_value=0
            )
        ).astype("int64")

        features["rrp_profile_mean"] = groups.transform(
            lambda group: group.shift(1).expanding(
                min_periods=calendar_profile_min_observations
            ).mean()
        )
        features["rrp_profile_median"] = groups.transform(
            lambda group: group.shift(1).expanding(
                min_periods=calendar_profile_min_observations
            ).median()
        )

    # 9. Attach positionally to preserve the caller's index and row order.
    #    Keep source observations for inspection/history; fitting selection
    #    and any model-specific missing-value handling happen separately.
    return data_cp.assign(**{
        name: series.to_numpy()
        for name, series in features.items()
    })


# 1. Define feature names once for selection, reporting and model preparation.
# Calendar columns may be needed for grouping even when omitted from model X.
_CALENDAR_FEATURE_COLUMNS = {
    "hour": "hour_interval_start",
    "weekday": "day_of_week_interval_start",
    "is_weekend": "is_weekend_interval_start",
    "month": "month_interval_start",
    "five_minute_slot": "five_minute_slot_interval_start",
}
_INTERACTION_FEATURE_COLUMNS = {
    "noon_second_half_year": "noon_second_half_year_interval_start",
    "midyear_evening": "midyear_evening_interval_start",
}
_CALENDAR_CATEGORY_DTYPES = {
    "hour_interval_start": pd.CategoricalDtype(categories=range(24)),
    "day_of_week_interval_start": pd.CategoricalDtype(categories=range(7)),
    "month_interval_start": pd.CategoricalDtype(categories=range(1, 13)),
}


def _positive_count(value: object, name: str) -> None:
    """Require an integer count greater than zero; booleans are not counts."""
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, Integral):
        raise TypeError(f"{name} must be a positive integer.")
    if value < 1:
        raise ValueError(f"{name} must be a positive integer.")


def _selection_tuple(
    value: object, name: str, allowed: tuple[str, ...]
) -> None:
    """Validate a distinct tuple of supported selection names, allowing ()."""
    if not isinstance(value, tuple):
        raise TypeError(f"{name} must be a tuple.")
    if any(not isinstance(item, str) or item not in allowed for item in value):
        raise ValueError(f"{name} must contain only names from {allowed}.")
    if len(value) != len(set(value)):
        raise ValueError(f"{name} must not contain duplicates.")


@dataclass(frozen=True)
class FeatureConfig:
    """Immutable calculation settings and ordered model-predictor selections.

    Empty selection tuples exclude that group from model inputs. Empty price
    or demand lag tuples disable those lag columns. calendar_profile_keys=None
    disables profiles regardless of profile_statistics. Other unselected
    columns may still be generated by the existing candidate-table helper.
    At least one predictor must be selected.

    Price lags/windows use five-minute units; demand_lags_days uses whole days.
    Calendar-profile grouping columns need not themselves be selected for X.
    generation_kwargs() forwards only supported calculation arguments, whereas
    predictor_columns() translates selections into concrete, ordered names.
    """

    calendar_features: tuple[str, ...] = ("hour", "weekday", "month")
    calendar_interactions: tuple[str, ...] = (
        "noon_second_half_year", "midyear_evening"
    )
    price_lags: tuple[int, ...] = (1, 12, 288, 2016)
    price_window: int = 288
    price_statistics: tuple[str, ...] = ("mean", "median", "std", "range", "iqr")
    demand_lags_days: tuple[int, ...] = (1,)
    condition_window: int = 288
    price_conditions: tuple[str, ...] = (
        "zero", "negative", "above_high", "below_low"
    )
    high_price_threshold: float = 1000.0
    low_price_threshold: float = -50.0
    calendar_profile_keys: tuple[str, ...] | None = (
        "month_interval_start", "hour_interval_start"
    )
    calendar_profile_min_observations: int = 1
    profile_statistics: tuple[str, ...] = ("mean", "median", "count")

    def __post_init__(self) -> None:
        """Reject unsupported settings before allocating tables or fitting."""
        for name, allowed in (
            ("calendar_features", tuple(_CALENDAR_FEATURE_COLUMNS)),
            ("calendar_interactions", tuple(_INTERACTION_FEATURE_COLUMNS)),
            ("price_statistics", ("mean", "median", "std", "range", "iqr")),
            ("price_conditions", ("zero", "negative", "above_high", "below_low")),
            ("profile_statistics", ("mean", "median", "count")),
        ):
            _selection_tuple(getattr(self, name), name, allowed)
        for name in ("price_lags", "demand_lags_days"):
            lags = getattr(self, name)
            if not isinstance(lags, tuple):
                raise TypeError(f"{name} must be a tuple.")
            for lag in lags:
                _positive_count(lag, name)
            if len(lags) != len(set(lags)):
                raise ValueError(f"{name} must not contain duplicates.")
        for name in (
            "price_window", "condition_window",
            "calendar_profile_min_observations",
        ):
            _positive_count(getattr(self, name), name)
        for name in ("high_price_threshold", "low_price_threshold"):
            value = getattr(self, name)
            if isinstance(value, (bool, np.bool_)) or not isinstance(value, Real):
                raise TypeError(f"{name} must be a finite real number.")
            if not np.isfinite(value):
                raise ValueError(f"{name} must be finite.")
        if self.calendar_profile_keys is not None:
            _selection_tuple(
                self.calendar_profile_keys, "calendar_profile_keys",
                tuple(_CALENDAR_FEATURE_COLUMNS.values()),
            )
            if not self.calendar_profile_keys:
                raise ValueError("Use None, rather than (), to disable profiles.")
        if not self.predictor_columns():
            raise ValueError("Select at least one model predictor.")

    def generation_kwargs(self) -> dict[str, object]:
        """Return only calculation kwargs accepted by generate_feature_table."""
        names = (
            "price_lags", "price_window", "demand_lags_days", "condition_window",
            "high_price_threshold", "low_price_threshold",
            "calendar_profile_keys", "calendar_profile_min_observations",
        )
        return {name: getattr(self, name) for name in names}

    def _feature_definitions(self) -> dict[str, tuple[str, object]]:
        """Pair each ordered predictor name with its history/reporting rule."""
        definitions = {}
        for key in self.calendar_features:
            definitions[_CALENDAR_FEATURE_COLUMNS[key]] = ("calendar", key)
        for key in self.calendar_interactions:
            definitions[_INTERACTION_FEATURE_COLUMNS[key]] = ("calendar", key)
        for lag in self.price_lags:
            definitions[f"rrp_lag_{lag}"] = ("price_lag", lag)
        for statistic in self.price_statistics:
            definitions[f"rrp_{statistic}_{self.price_window}"] = (
                "price_window", self.price_window
            )
        for days in self.demand_lags_days:
            definitions[f"demand_lag_{days}d"] = ("demand_lag", 288 * int(days))
        condition_names = {
            "zero": f"rrp_zero_fraction_{self.condition_window}",
            "negative": f"rrp_negative_fraction_{self.condition_window}",
            "above_high": (
                f"rrp_above_{self.high_price_threshold:g}_fraction_"
                f"{self.condition_window}"
            ),
            "below_low": (
                f"rrp_below_{self.low_price_threshold:g}_fraction_"
                f"{self.condition_window}"
            ),
        }
        for key in self.price_conditions:
            definitions[condition_names[key]] = (
                "price_window", self.condition_window
            )
        if self.calendar_profile_keys is not None:
            for statistic in self.profile_statistics:
                definitions[f"rrp_profile_{statistic}"] = ("profile", statistic)
        return definitions

    def predictor_columns(self) -> tuple[str, ...]:
        """Return deterministic names in family order and selection-tuple order."""
        return tuple(self._feature_definitions())


# 2. Gate history by an explicit market-time origin. Source observations remain
# intact, even when a fitting mask later excludes their training target rows.
def _market_midnight(value: object, name: str) -> pd.Timestamp:
    """Require a timezone-aware UTC+10 midnight; never silently localize."""
    try:
        stamp = pd.Timestamp(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a UTC+10 midnight.") from exc
    if pd.isna(stamp) or stamp.tzinfo is None:
        raise ValueError(f"{name} must be a timezone-aware UTC+10 midnight.")
    if stamp.utcoffset() != timedelta(hours=10) or stamp != stamp.normalize():
        raise ValueError(f"{name} must be midnight in NEM time (UTC+10).")
    return stamp


def get_history_at_origin(
    observed_data: pd.DataFrame, origin: pd.Timestamp
) -> pd.DataFrame:
    """Copy every actual-history row through origin; do not apply fit filters.

    Require settlement_date to be timezone-aware, non-null and expressed in
    UTC+10. The existing feature generator subsequently validates the complete
    source schema, region, numeric values and five-minute grid.
    """
    origin = _market_midnight(origin, "origin")
    if not isinstance(observed_data, pd.DataFrame):
        raise TypeError("observed_data must be a DataFrame.")
    if (
        not observed_data.columns.is_unique
        or "settlement_date" not in observed_data
    ):
        raise ValueError("observed_data needs unique columns and settlement_date.")
    try:
        tz = observed_data["settlement_date"].dt.tz
    except AttributeError as exc:
        raise TypeError("settlement_date must contain aware datetimes.") from exc
    if tz is None or observed_data["settlement_date"].isna().any():
        raise ValueError("settlement_date must be timezone-aware and non-null.")
    index = pd.DatetimeIndex(observed_data["settlement_date"])
    nem_index = index.tz_convert(timezone(timedelta(hours=10)))
    if not index.tz_localize(None).equals(nem_index.tz_localize(None)):
        raise ValueError("Convert settlement_date to fixed UTC+10 upstream.")
    history = observed_data.loc[observed_data["settlement_date"].le(origin)].copy()
    if history.empty:
        raise ValueError("No history is available at the requested origin.")
    return history


def generate_training_features(
    history: pd.DataFrame, config: FeatureConfig
) -> pd.DataFrame:
    """Generate the candidate table; selection is deliberately a separate step."""
    if not isinstance(config, FeatureConfig):
        raise TypeError("config must be a FeatureConfig.")
    return generate_feature_table(history, **config.generation_kwargs())


def prepare_model_input(
    feature_rows: pd.DataFrame, config: FeatureConfig
) -> pd.DataFrame:
    """Select ordered X columns and apply the same schema for fit/predict.

    Hour, weekday and month use fixed categorical domains. Flags and other
    predictors become float64, preserving NaNs. No scaling/imputation occurs.
    Unexpected calendar values, missing columns and nonfinite values raise.
    The caller's table/index are preserved, including duplicate index labels.
    """
    if not isinstance(feature_rows, pd.DataFrame):
        raise TypeError("feature_rows must be a DataFrame.")
    if not feature_rows.columns.is_unique:
        raise ValueError("feature_rows must have unique column names.")
    columns = config.predictor_columns()
    missing = [name for name in columns if name not in feature_rows]
    if missing:
        raise ValueError(f"Selected predictor columns are missing: {missing}")
    X = feature_rows.loc[:, list(columns)].copy()
    for name in columns:
        if name in _CALENDAR_CATEGORY_DTYPES:
            dtype = _CALENDAR_CATEGORY_DTYPES[name]
            invalid = X[name].notna() & ~X[name].isin(dtype.categories)
            if invalid.any():
                raise ValueError(f"{name} contains values outside its calendar domain.")
            X[name] = X[name].astype(dtype)
        else:
            dtype = X[name].dtype
            if (
                not pd.api.types.is_numeric_dtype(dtype)
                or pd.api.types.is_complex_dtype(dtype)
            ):
                raise TypeError(f"{name} must be a real numeric/boolean predictor.")
            values = X[name].to_numpy(dtype=float, na_value=np.nan, copy=True)
            if np.isinf(values).any():
                raise ValueError(f"{name} contains infinite values.")
            X[name] = values
    return X


# 3. Report availability without changing history or deciding that a NaN
# predictor invalidates a row. Causes may overlap; total null counts count
# each missing cell once and must not be reconstructed by adding cause counts.
_AVAILABILITY_CAUSES = (
    "lookback_unavailable",
    "source_null_dependency",
    "profile_history_insufficient",
    "unclassified_null",
)


def report_feature_availability(
    history: pd.DataFrame,
    feature_table: pd.DataFrame,
    config: FeatureConfig,
    *,
    fitting_start: pd.Timestamp,
    origin: pd.Timestamp,
) -> dict[str, pd.DataFrame]:
    """Return selected-feature summary/details and row-level fit eligibility.

    Require matching source rows, identity/order/index and unchanged source
    measurements in both inputs. History must already be gated to origin.
    Summary/details describe all supplied context; eligibility separately
    identifies the fitting population.

    A source-null dependency means at least one supplied input to the missing
    feature was null. It can overlap insufficient lookback/profile history;
    it does not claim that null was the sole reason for unavailability.
    Profile counts use prior non-null prices; zero is a valid count.

    For our NaN-capable model, use_for_fit equals fitting-population membership
    AND an observed RRP label. Predictor completeness is diagnostic only.
    """
    origin = _market_midnight(origin, "origin")
    fitting_start = _market_midnight(fitting_start, "fitting_start")
    if fitting_start > origin:
        raise ValueError("fitting_start must not be later than origin.")
    required = ["region", "settlement_date", "interval_start", "rrp", "total_demand"]
    for label, table in (("history", history), ("feature_table", feature_table)):
        if not isinstance(table, pd.DataFrame):
            raise TypeError(f"{label} must be a DataFrame.")
        if (
            not table.columns.is_unique
            or any(name not in table for name in required)
        ):
            raise ValueError(f"{label} needs unique columns including {required}.")
    if history.empty:
        raise ValueError("history must contain observations.")
    if (
        not history.index.equals(feature_table.index)
        or not history[required].equals(feature_table[required])
    ):
        raise ValueError("History and features must preserve identical source rows/index.")
    if (
        history[["region", "settlement_date"]].isna().any().any()
        or history.duplicated(["region", "settlement_date"]).any()
    ):
        raise ValueError("Historical region/settlement-date identities must be unique.")
    if history["settlement_date"].gt(origin).any():
        raise ValueError("History contains observations beyond origin.")
    definitions = config._feature_definitions()
    missing = [name for name in definitions if name not in feature_table]
    if missing:
        raise ValueError(f"Selected feature columns are missing: {missing}")

    # 3a. Independent positional source views prevent label-alignment errors.
    size = len(history)
    positions = np.arange(size)
    prices = pd.Series(history["rrp"].to_numpy(dtype=float, na_value=np.nan))
    demand = pd.Series(history["total_demand"].to_numpy(dtype=float, na_value=np.nan))

    # Compute the history counts once, even when several profile statistics
    # are selected. Count all earlier group rows separately from valid prices.
    profile_rows = profile_valid = None
    if any(kind == "profile" for kind, _ in definitions.values()):
        keys = list(config.calendar_profile_keys)
        if any(key not in feature_table for key in keys):
            raise ValueError("Calendar-profile grouping columns are missing.")
        grouping = feature_table[keys].reset_index(drop=True).copy()
        grouping["_price"] = prices.to_numpy()
        grouped = grouping.groupby(keys, sort=False, observed=True)
        profile_rows = grouped.cumcount().to_numpy()
        profile_valid = grouped["_price"].transform(
            lambda values: values.notna().astype("int64").cumsum().shift(
                1, fill_value=0
            )
        ).to_numpy()

    summary_rows = []
    detail_frames = []
    for name, (kind, argument) in definitions.items():
        null = feature_table[name].isna().to_numpy()
        lookback = np.zeros(size, dtype=bool)
        source_null = np.zeros(size, dtype=bool)
        profile_short = np.zeros(size, dtype=bool)

        if kind in ("price_lag", "demand_lag"):
            lag = int(argument)
            source = prices if kind == "price_lag" else demand
            lookback = positions < lag
            source_null = source.shift(lag).isna().to_numpy() & ~lookback
        elif kind == "price_window":
            window = int(argument)
            lookback = positions < window
            source_null = (
                prices.isna().astype(float).shift(1)
                .rolling(window, min_periods=1).sum().gt(0).to_numpy()
            )
        elif kind == "profile" and argument != "count":
            profile_short = profile_valid < config.calendar_profile_min_observations
            source_null = profile_rows > profile_valid

        # Only missing feature values receive cause flags. An expanding
        # profile can remain available despite some historical source nulls.
        flags = {
            "lookback_unavailable": null & lookback,
            "source_null_dependency": null & source_null,
            "profile_history_insufficient": null & profile_short,
        }
        flags["unclassified_null"] = null & ~(
            flags["lookback_unavailable"]
            | flags["source_null_dependency"]
            | flags["profile_history_insufficient"]
        )
        summary_rows.append({
            "feature": name,
            "n_rows": size,
            "n_available": int((~null).sum()),
            "n_missing": int(null.sum()),
            "available_fraction": float((~null).mean()),
            **{f"{cause}_count": int(flags[cause].sum())
               for cause in _AVAILABILITY_CAUSES},
        })
        if null.any():
            detail = history[["region", "settlement_date"]].iloc[
                np.flatnonzero(null)
            ].reset_index(drop=True).copy()
            detail["feature"] = name
            for cause in _AVAILABILITY_CAUSES:
                detail[cause] = flags[cause][null]
            detail_frames.append(detail)

    # 3b. Preserve row identity/index and keep fitting criteria explicit.
    eligibility = history[["region", "settlement_date"]].copy()

    # 3b.1 a row is eligible for fitting if interval_start >= fitting_start,
    # settlement_date <= origin (or forecast_origin)
    eligibility["in_fitting_population"] = (
        history["interval_start"].ge(fitting_start).to_numpy()
        & history["settlement_date"].le(origin).to_numpy()
    )

    # 3b.2 identify whether history has observed non null target variables or not
    eligibility["target_observed"] = history["rrp"].notna().to_numpy()

    # 3b.1 + 3b.2 now we can determine whether a row is eligible for fitting
    eligibility["use_for_fit"] = (
        eligibility["in_fitting_population"] & eligibility["target_observed"]
    )

    # for each row in the history, identify whether all
    # feature values are non-null/there is at least 1 null
    # note this being True does NOT exclude from fitting for a NaN capable model
    eligibility["selected_predictors_complete"] = (
        feature_table.loc[:, list(definitions)].notna().all(axis=1).to_numpy()
    )

    if detail_frames:
        details = pd.concat(detail_frames, ignore_index=True)
    else:
        details = history[["region", "settlement_date"]].iloc[:0].reset_index(drop=True)
        details["feature"] = pd.Series(dtype="object")
        for cause in _AVAILABILITY_CAUSES:
            details[cause] = pd.Series(dtype=bool)
    return {
        "summary": pd.DataFrame(summary_rows),
        "details": details,
        "eligibility": eligibility,
    }


# 4. Bundle the fitted estimator with the configuration/origin used to train it.
@dataclass
class FittedForecaster:
    """A fitted daily model, its feature contract and measured fit duration.

    fit_seconds measures estimator.fit only, excluding feature/report building
    and model-input preparation. No forecasting state is created in this stage.
    """

    model: HistGradientBoostingRegressor
    feature_config: FeatureConfig
    origin: pd.Timestamp
    fit_seconds: float


def fit_forecaster(
    feature_table: pd.DataFrame,
    eligibility: pd.DataFrame,
    config: FeatureConfig,
    model_params: dict[str, object],
    *,
    origin: pd.Timestamp,
) -> FittedForecaster:
    """Fit a fresh NaN-capable estimator on observed eligible labels.

    Verify row correspondence and the agreed eligibility policy before fitting.
    Reuse prepare_model_input so later prediction can use the identical schema.
    A fixed integer seed is required; early stopping/warm start are disabled.
    Entirely missing selected columns raise an actionable error: the installed
    estimator cannot bin those columns. Partially missing predictors are kept.
    Leave all history, features, eligibility and parameter inputs unchanged.
    """
    # 4a. Prevent masks from another origin/table or a complete-case policy
    # from silently changing which historical labels train this model.
    origin = _market_midnight(origin, "origin")
    expected = [
        "region", "settlement_date", "in_fitting_population",
        "target_observed", "selected_predictors_complete", "use_for_fit",
    ]
    if not isinstance(eligibility, pd.DataFrame):
        raise TypeError("eligibility must be a DataFrame.")
    if not eligibility.columns.is_unique or any(c not in eligibility for c in expected):
        raise ValueError(f"eligibility needs unique columns including {expected}.")
    identity = ["region", "settlement_date"]
    if (
        not feature_table.index.equals(eligibility.index)
        or not feature_table[identity].equals(eligibility[identity])
    ):
        raise ValueError("Eligibility and features must preserve identical row identities/index.")
    if feature_table["settlement_date"].gt(origin).any():
        raise ValueError("Fitting features contain observations beyond origin.")
    for name in expected[2:]:
        if (
            not pd.api.types.is_bool_dtype(eligibility[name].dtype)
            or eligibility[name].isna().any()
        ):
            raise ValueError(f"eligibility.{name} must contain non-null booleans.")
    if not np.array_equal(
        eligibility["target_observed"].to_numpy(),
        feature_table["rrp"].notna().to_numpy(),
    ):
        raise ValueError("target_observed does not match the training labels.")
    correct_mask = (
        eligibility["in_fitting_population"] & eligibility["target_observed"]
    )
    if not np.array_equal(correct_mask.to_numpy(), eligibility["use_for_fit"].to_numpy()):
        raise ValueError("use_for_fit must use population membership and observed targets only.")
    mask = correct_mask.to_numpy()
    if not mask.any():
        raise ValueError("No observed targets are eligible for fitting.")

    # 4b. Copy model settings; do not mutate a dictionary reused by experiments.
    params = dict(model_params)
    for name in ("early_stopping", "warm_start"):
        value = params.setdefault(name, False)
        if not isinstance(value, (bool, np.bool_)) or bool(value):
            raise ValueError(f"This prototype requires {name}=False.")
    if params.setdefault("categorical_features", "from_dtype") != "from_dtype":
        raise ValueError("This prototype requires categorical_features='from_dtype'.")
    seed = params.get("random_state")
    if isinstance(seed, (bool, np.bool_)) or not isinstance(seed, Integral):
        raise ValueError("Provide an explicit fixed integer random_state.")
    X_fit = prepare_model_input(feature_table.iloc[np.flatnonzero(mask)], config)
    empty_columns = X_fit.columns[X_fit.isna().all()].tolist()
    if empty_columns:
        # The installed estimator's binning fails for entirely missing columns.
        # Do not silently impute/drop them or remove historical observations.
        raise ValueError(
            f"Selected predictors have no observed fitting values: {empty_columns}. "
            "Supply sufficient eligible history or explicitly change the feature "
            "selection; the installed estimator cannot bin entirely missing "
            "columns. Partially missing predictors remain allowed."
        )
    y_fit = feature_table["rrp"].iloc[np.flatnonzero(mask)].to_numpy(
        dtype=float, na_value=np.nan, copy=True
    )
    if not np.isfinite(y_fit).all():
        raise ValueError("Fitting targets must be observed finite RRP values.")
    estimator = HistGradientBoostingRegressor(**params)
    start = perf_counter()
    estimator.fit(X_fit, y_fit)
    fit_seconds = perf_counter() - start
    return FittedForecaster(estimator, config, origin, fit_seconds)


# Daily fitting and fixed-origin recursive replay. verbose gates INFO records.
_FIVE_MINUTES = pd.Timedelta(minutes=5)
_DAILY_STEPS = 288


def run_daily_fit(
    history: pd.DataFrame,
    *,
    origin: pd.Timestamp,
    fitting_start: pd.Timestamp,
    feature_config: FeatureConfig,
    model_params: dict[str, object],
    retain_details: bool = False,
    verbose: bool = True,
) -> tuple[FittedForecaster, dict[str, object]]:
    """Fit once on origin-gated actual history and return model/diagnostics.

    Reuse the existing feature, availability and fitting contracts. Preserve
    all source rows; only unobserved labels/out-of-population rows are excluded
    from fitting. Predictor NaNs remain untouched. Return summary/count/timing
    diagnostics; retain_details additionally keeps full missing-cell and
    eligibility tables. No plotting, file writes or future observations occur.
    Input, feature-generation and estimator errors propagate to the caller.
    """
    # 1. Rebuild historical training features from actuals, never old forecasts.
    started = perf_counter()
    phase = perf_counter()
    table = generate_training_features(history, feature_config)
    timings = {"feature_generation_seconds": perf_counter() - phase}

    # 2. Keep availability reporting separate from the target eligibility mask.
    phase = perf_counter()
    report = report_feature_availability(
        history, table, feature_config, fitting_start=fitting_start, origin=origin
    )
    timings["availability_reporting_seconds"] = perf_counter() - phase
    eligibility = report["eligibility"]
    counts = {
        "history_rows": len(history),
        "fitting_population_rows": int(eligibility["in_fitting_population"].sum()),
        "fitting_rows": int(eligibility["use_for_fit"].sum()),
        "missing_targets_excluded": int((
            eligibility["in_fitting_population"] & ~eligibility["target_observed"]
        ).sum()),
    }

    # 3. fit_forecaster enforces the shared categorical schema and creates a
    # fresh estimator. Distinguish its total factory time from estimator.fit.
    phase = perf_counter()
    forecaster = fit_forecaster(
        table, eligibility, feature_config, model_params, origin=origin
    )
    timings["daily_fit_factory_seconds"] = perf_counter() - phase
    timings["estimator_fit_seconds"] = forecaster.fit_seconds
    timings["daily_fit_total_seconds"] = perf_counter() - started
    diagnostics = {
        "origin": forecaster.origin,
        "counts": counts,
        "timings": timings,
        "availability_summary": report["summary"].copy(deep=True),
    }
    if retain_details:
        diagnostics["availability_details"] = report["details"].copy(deep=True)
        diagnostics["eligibility"] = eligibility.copy(deep=True)
    if verbose:
        logger.info(
            f"  fit complete | rows={counts['fitting_rows']:,} | "
            f"excluded missing targets={counts['missing_targets_excluded']:,} | "
            f"feature/report/fit={timings['daily_fit_total_seconds']:.2f}s | "
            f"estimator={forecaster.fit_seconds:.2f}s"
        )
    return forecaster, diagnostics


@dataclass
class ForecastState:
    """Temporary state for exactly one midnight's 288-step price rollout.

    prices starts with actual historical RRP, including source nulls, and then
    accepts predicted prices in order. demand and profiles contain only actual
    history through origin and remain frozen. future_calendar contains known
    target timestamps/calendar values, with no future actual prices or demand.
    Never use this temporary buffer as the next day's refitting observations.
    """

    origin: pd.Timestamp
    region: str
    feature_config: FeatureConfig
    prices: list[float]
    observed_price_count: int
    demand: pd.Series
    profiles: dict[tuple[object, ...], dict[str, float]]
    future_calendar: pd.DataFrame

    @property
    def steps_completed(self) -> int:
        """Count predictions appended since the actual-history boundary."""
        return len(self.prices) - self.observed_price_count

    def append_predicted_price(
        self, target_end: pd.Timestamp, predicted_rrp: float
    ) -> None:
        """Append one finite price for the next required settlement ending.

        Reject skipped/repeated targets, nonfinite prices and horizon overflow
        before mutating the buffer. No actual-demand/profile update is made.
        """
        expected = self.origin + (self.steps_completed + 1) * _FIVE_MINUTES
        if self.steps_completed >= _DAILY_STEPS or target_end != expected:
            raise ValueError("Append exactly the next target within the daily horizon.")
        if (
            isinstance(predicted_rrp, (bool, np.bool_))
            or not isinstance(predicted_rrp, Real)
            or not np.isfinite(predicted_rrp)
        ):
            raise ValueError("Each recursive price prediction must be finite and real.")
        self.prices.append(float(predicted_rrp))


def initialize_forecast_state(
    history: pd.DataFrame, forecaster: FittedForecaster
) -> ForecastState:
    """Copy origin-gated actuals into a new rollout state with frozen profiles.

    Require complete, typed UTC+10 history ending exactly at the fitted origin.
    Reuse the original generator for validation and calendar definitions, using
    minimal windows and no profiles/lags rather than rebuilding training features.
    Profiles aggregate non-null actual prices through origin; count zero and
    below-minimum mean/median retain their established missing-value meanings.
    Reject stale/gapped history; never obtain future values from another table.
    """
    # 1. Reuse calendar definitions so the notebook's .assign() expressions
    # remain authoritative for both historical rows and prediction rows.
    origin = _market_midnight(forecaster.origin, "forecaster.origin")
    config = forecaster.feature_config
    calendar_kwargs = {
        "price_lags": (), "price_window": 1, "demand_lags_days": (),
        "condition_window": 1, "calendar_profile_keys": None,
    }
    required = ["region", "settlement_date", "interval_start", "rrp", "total_demand"]
    if not isinstance(history, pd.DataFrame) or any(c not in history for c in required):
        raise ValueError(f"history requires {required}.")
    calendar_history = generate_feature_table(history[required], **calendar_kwargs)
    if calendar_history["settlement_date"].iloc[-1] != origin:
        raise ValueError("Rollout history must end exactly at the fitted origin.")
    region = calendar_history["region"].iloc[0]
    ends = pd.date_range(origin + _FIVE_MINUTES, periods=_DAILY_STEPS, freq="5min")
    future = pd.DataFrame({
        "region": region, "settlement_date": ends,
        "interval_start": ends - _FIVE_MINUTES,
        "rrp": np.full(_DAILY_STEPS, np.nan),
        "total_demand": np.full(_DAILY_STEPS, np.nan),
    })
    future_calendar = generate_feature_table(future, **calendar_kwargs)

    # 2. Freeze comparable-calendar summaries at this origin. Forecast prices
    # may update rolling features, but must not become historical profile evidence.
    profiles = {}
    if config.calendar_profile_keys is not None and config.profile_statistics:
        keys = list(config.calendar_profile_keys)
        grouped = calendar_history.groupby(keys, sort=False, observed=True)["rrp"]
        aggregates = grouped.agg(["count", "mean", "median"])
        for key, row in aggregates.iterrows():
            group_key = key if isinstance(key, tuple) else (key,)
            count = int(row["count"])
            qualified = count >= config.calendar_profile_min_observations
            profiles[group_key] = {
                "count": float(count),
                "mean": float(row["mean"]) if qualified else np.nan,
                "median": float(row["median"]) if qualified else np.nan,
            }

    # 3. Preserve null measurements and chronological positions in the buffers.
    # Demand is timestamp-indexed actual history: day lags never use predictions.
    prices = calendar_history["rrp"].to_numpy(dtype=float, na_value=np.nan).tolist()
    demand = pd.Series(
        calendar_history["total_demand"].to_numpy(dtype=float, na_value=np.nan),
        index=pd.DatetimeIndex(calendar_history["settlement_date"]),
    )
    return ForecastState(
        origin, region, config, prices, len(prices), demand, profiles, future_calendar
    )


def _complete_price_window(state: ForecastState, size: int) -> np.ndarray | None:
    """Return the last size prices only when the whole window is available."""
    if len(state.prices) < size:
        return None
    values = np.asarray(state.prices[-size:], dtype=float)
    return values if np.isfinite(values).all() else None


def construct_prediction_features(
    state: ForecastState, target_end: pd.Timestamp
) -> pd.DataFrame:
    """Construct one selected predictor row before appending its prediction.

    The target must immediately follow the buffer's latest price. Calendar
    values describe its interval start; price lags/windows can use preceding
    predictions; demand day lags and calendar profiles use frozen actuals.
    Preserve null dependencies and full-window requirements. Apply the same
    prepare_model_input selection/order/categories used by fitting. No mutation.
    """
    # 1. One fixed midnight origin, even while target_end advances recursively.
    step = state.steps_completed
    expected = state.origin + (step + 1) * _FIVE_MINUTES
    if step >= _DAILY_STEPS or target_end != expected:
        raise ValueError("Construct features for exactly the next daily target.")
    config = state.feature_config
    calendar = state.future_calendar.iloc[step]
    features = {}
    for name, (kind, _) in config._feature_definitions().items():
        if kind == "calendar":
            features[name] = calendar[name]

    # 2. Lag 1 initially uses the actual ending at origin, then the immediately
    # preceding predicted price. Insufficient lookback remains NaN.
    for lag in config.price_lags:
        features[f"rrp_lag_{lag}"] = (
            state.prices[-lag] if len(state.prices) >= lag else np.nan
        )
    window = _complete_price_window(state, config.price_window)
    statistics = {}
    if window is not None and config.price_statistics:
        statistics = {
            "mean": float(np.mean(window)), "median": float(np.median(window)),
            "std": float(np.std(window, ddof=0)),
            "range": float(np.max(window) - np.min(window)),
            "iqr": float(np.quantile(window, 0.75) - np.quantile(window, 0.25)),
        }
    for statistic in config.price_statistics:
        features[f"rrp_{statistic}_{config.price_window}"] = statistics.get(statistic, np.nan)

    # 3. Whole-day demand lags remain at/before origin for all 288 targets.
    for days in config.demand_lags_days:
        reference = target_end - pd.Timedelta(days=int(days))
        if reference > state.origin:
            raise ValueError("Demand feature would require a future actual observation.")
        features[f"demand_lag_{days}d"] = float(state.demand.get(reference, np.nan))

    # 4. Conditions use the complete preceding window, with strict thresholds.
    window = _complete_price_window(state, config.condition_window)
    conditions = {
        "zero": ("zero", lambda x: x == 0),
        "negative": ("negative", lambda x: x < 0),
        "above_high": (f"above_{config.high_price_threshold:g}",
                       lambda x: x > config.high_price_threshold),
        "below_low": (f"below_{config.low_price_threshold:g}",
                      lambda x: x < config.low_price_threshold),
    }
    for condition in config.price_conditions:
        label, compare = conditions[condition]
        features[f"rrp_{label}_fraction_{config.condition_window}"] = (
            float(compare(window).mean()) if window is not None else np.nan
        )

    # 5. Unseen calendar groups have count zero; mean/median stay missing.
    if config.calendar_profile_keys is not None:
        key = tuple(calendar[name] for name in config.calendar_profile_keys)
        profile = state.profiles.get(key, {"count": 0.0, "mean": np.nan, "median": np.nan})
        for statistic in config.profile_statistics:
            features[f"rrp_profile_{statistic}"] = profile[statistic]
    return prepare_model_input(pd.DataFrame([features]), config)


def forecast_operating_day(
    forecaster: FittedForecaster, history: pd.DataFrame
) -> pd.DataFrame:
    """Generate and freeze 288 recursive prices at one simulated midnight.

    Return region, forecast_origin, step, interval_start, settlement_date and
    predicted_rrp, ordered from origin+5 minutes through origin+1 day inclusive.
    Receive only eligible history, not a full future-containing dataset. Do not
    wait for actuals, refit, update profiles, or mutate caller data/the model.
    Invalid state or nonfinite model predictions stop the forecast immediately.
    """
    # 1. Allocate an isolated buffer; actual observations remain untouched.
    state = initialize_forecast_state(history, forecaster)
    rows = []
    for step in range(1, _DAILY_STEPS + 1):
        # 2. All iterations happen at the same simulated decision point. Only
        # the target ending advances; future actual outcomes cannot enter X.
        target_end = state.origin + step * _FIVE_MINUTES
        X_next = construct_prediction_features(state, target_end)
        prediction = np.asarray(forecaster.model.predict(X_next), dtype=float)
        if prediction.shape != (1,) or not np.isfinite(prediction[0]):
            raise ValueError("The estimator must return one finite RRP per target.")
        predicted_rrp = float(prediction[0])
        state.append_predicted_price(target_end, predicted_rrp)
        rows.append({
            "region": state.region, "forecast_origin": state.origin, "step": step,
            "interval_start": target_end - _FIVE_MINUTES,
            "settlement_date": target_end, "predicted_rrp": predicted_rrp,
        })
    # 3. Return values, not the mutable buffer; the next fit starts from actuals.
    return pd.DataFrame(rows)


def _forecast_metrics(rows: pd.DataFrame) -> dict[str, int | float]:
    """Score observed actuals only; expose missing-target coverage explicitly."""
    observed = rows["actual_rrp"].notna()
    errors = rows.loc[observed, "error"].to_numpy(dtype=float)
    return {
        "n_predictions": len(rows), "n_scored": int(observed.sum()),
        "n_unavailable_actual_rows": int((~rows["actual_row_present"]).sum()),
        "n_null_actual_rrp": int((rows["actual_row_present"] & ~observed).sum()),
        "scored_fraction": float(observed.mean()),
        "mae": float(np.abs(errors).mean()) if len(errors) else np.nan,
        "rmse": float(np.sqrt(np.mean(errors ** 2))) if len(errors) else np.nan,
    }


def evaluate_frozen_predictions(
    predictions: pd.DataFrame, observed_data: pd.DataFrame
) -> dict[str, pd.DataFrame]:
    """Join actuals only after forecasts are frozen; return daily/pooled scores.

    Missing outcome rows and source-null RRP remain unscored, distinguished in
    counts. With no observed targets, MAE/RMSE are NaN. Pooled metrics weight
    observed intervals equally, rather than averaging unequal daily metrics.
    Errors are predicted minus actual. Reject ambiguous keys or invalid actual
    numeric values; do not modify predictions/observations or retune anything.
    """
    # 1. A one-to-one join prevents duplicated actuals from changing scoring.
    keys = ["region", "settlement_date"]
    actuals = observed_data[keys + ["rrp"]].copy()
    if actuals[keys].isna().any().any() or actuals.duplicated(keys).any():
        raise ValueError("Actual outcomes require unique, non-null region/time keys.")
    dtype = actuals["rrp"].dtype
    if (
        not pd.api.types.is_numeric_dtype(dtype)
        or pd.api.types.is_bool_dtype(dtype)
        or pd.api.types.is_complex_dtype(dtype)
    ):
        raise TypeError("Actual RRP must already contain real numeric values.")
    actuals["rrp"] = actuals["rrp"].to_numpy(dtype=float, na_value=np.nan)
    if np.isinf(actuals["rrp"]).any():
        raise ValueError("Actual RRP contains infinite values.")
    actuals = actuals.rename(columns={"rrp": "actual_rrp"})
    actuals["actual_row_present"] = True
    scored = predictions.merge(actuals, how="left", on=keys, validate="one_to_one", sort=False)
    scored["actual_row_present"] = scored["actual_row_present"].eq(True)
    scored["is_scored"] = scored["actual_rrp"].notna()
    scored["error"] = scored["predicted_rrp"] - scored["actual_rrp"]

    # 2. Keep daily stability and pooled performance visible together.
    daily = []
    for origin, group in scored.groupby("forecast_origin", sort=False):
        daily.append({"forecast_origin": origin, **_forecast_metrics(group)})
    return {
        "predictions": scored,
        "daily_metrics": pd.DataFrame(daily),
        "overall_metrics": pd.DataFrame([_forecast_metrics(scored)]),
    }


def run_walk_forward(
    observed_data: pd.DataFrame,
    origins: tuple[str | pd.Timestamp, ...],
    *,
    fitting_start: str | pd.Timestamp,
    feature_config: FeatureConfig,
    model_params: dict[str, object],
    retain_details: bool = False,
    verbose: bool = True,
) -> dict[str, object]:
    """Replay fresh daily fits and fixed-origin recursive forecasts in order.

    origins must be a nonempty tuple of distinct increasing UTC+10 midnights.
    Nonconsecutive days are allowed: reveal all actuals through each requested
    origin and predict its 288 intervals. Keep fitting_start, feature_config
    and model_params fixed throughout this call; no tuning occurs within it.

    Return predictions (including later-joined actuals), daily_metrics,
    overall_metrics, availability_summary, daily_diagnostics, origins,
    feature_config and a model_params copy. Diagnostics contain counts/timings;
    retain_details adds full availability_details/eligibility per day. Models
    and training tables are not retained for every origin. Timings overlap:
    estimator_fit_seconds is part of factory time, not an additional phase.

    Source/estimator errors propagate and stop the replay. No files, logging
    handlers or working configuration are read/written. All data comes from
    the supplied DataFrame. Mutate neither observations nor settings. This
    prototype refits before each requested forecast, not after its final day.
    """
    # 1. Validate the replay schedule before fitting. Materialize immutable
    # settings once, so every day's fresh model uses the same experiment choices.
    if not isinstance(origins, tuple) or not origins:
        raise ValueError("origins must be a nonempty tuple of UTC+10 midnights.")
    dates = tuple(_market_midnight(value, "origin") for value in origins)
    if any(right <= left for left, right in zip(dates, dates[1:])):
        raise ValueError("origins must be distinct and strictly increasing.")
    start = _market_midnight(fitting_start, "fitting_start")
    if start >= dates[0]:
        raise ValueError("fitting_start must precede the first origin.")
    if not isinstance(feature_config, FeatureConfig):
        raise TypeError("feature_config must be a FeatureConfig.")
    params = dict(model_params)
    all_predictions, summaries, diagnostics_by_day = [], [], []
    if verbose:
        logger.info(f"Walk-forward | days={len(dates)} | fitting_start={start}")
        logger.info("Feature configuration: %s", feature_config)
        logger.info("Model parameters: %s", params)
        logger.info("Selected predictors: %s", feature_config.predictor_columns())

    for day_number, origin in enumerate(dates, start=1):
        # 2. Advance simulated time and reveal actuals only through this origin.
        # Predictions from the previous day NEVER become refitting observations.
        daily_start = perf_counter()
        phase = perf_counter()
        history = get_history_at_origin(observed_data, origin)
        history_seconds = perf_counter() - phase
        if verbose:
            logger.info(f"[{day_number}/{len(dates)}] origin={origin}")
        forecaster, diagnostics = run_daily_fit(
            history, origin=origin, fitting_start=start,
            feature_config=feature_config, model_params=params,
            retain_details=retain_details, verbose=verbose,
        )

        # 3. Freeze the full day's forecast before consulting its actual prices.
        # Passing only history makes the availability boundary explicit.
        phase = perf_counter()
        day_predictions = forecast_operating_day(forecaster, history)
        forecast_seconds = perf_counter() - phase
        all_predictions.append(day_predictions)
        diagnostics["timings"].update({
            "history_selection_seconds": history_seconds,
            "forecast_seconds": forecast_seconds,
            "daily_total_seconds": perf_counter() - daily_start,
        })
        summary = diagnostics.pop("availability_summary")
        summaries.append(summary.assign(forecast_origin=origin))
        diagnostics_by_day.append(diagnostics)
        if verbose:
            logger.info(f"  forecast frozen | intervals={len(day_predictions)} | {forecast_seconds:.2f}s")
        # Keep only diagnostics/predictions between days, not fitted estimators.
        del forecaster, history

    # 4. Evaluate frozen outputs against actuals. Actuals from earlier replay
    # days may have trained later models, but cannot alter earlier predictions.
    result = evaluate_frozen_predictions(pd.concat(all_predictions, ignore_index=True), observed_data)
    result.update({
        "availability_summary": pd.concat(summaries, ignore_index=True),
        "daily_diagnostics": diagnostics_by_day,
        "origins": dates, "feature_config": feature_config, "model_params": params,
    })
    if verbose:
        scores = result["overall_metrics"].iloc[0]
        logger.info(
            f"Replay complete | scored={int(scores['n_scored'])}/{int(scores['n_predictions'])} | "
            f"MAE={scores['mae']:.3f} | RMSE={scores['rmse']:.3f}"
        )
    return result


# Input helpers are independent of project config and experiment orchestration.
def _project_file_reference(path: Path, project_root: Path) -> str:
    """Represent an internal file relative to the root; keep external paths absolute."""
    resolved = path.resolve()
    try:
        return resolved.relative_to(project_root).as_posix()
    except ValueError:
        return resolved.as_posix()


def load_current_validated_datasets(
    validation_directory: str | Path,
    months: list[str],
    region: str,
    *,
    project_root: Path,
) -> tuple[pd.DataFrame, list[dict[str, str]]]:
    """Load only the currently published versions of explicitly requested months.

    Args:
        validation_directory: Published validation-output root, absolute or
            relative to project_root. No configuration file is read.
        months: Nonempty distinct YYYY-MM values; input order is not changed.
        region: One supported ingestion region, such as VIC1.
        project_root: Explicit base for directory resolution and path provenance.

    Returns:
        A chronologically sorted normalized observation table with filename,
        partition_id and version columns, plus sorted source records containing
        exactly partition_id, version and dataset_path. Internal paths are
        project-relative; paths outside the project remain absolute.

    Raises:
        TypeError, ValueError: Invalid arguments, unavailable publications,
            empty/inconsistent data or incompatible normalized column names.
        OSError, UnicodeError, duckdb.Error: Selected metadata/files cannot be
            interpreted or read. Metadata-reader exceptions propagate with
            their existing contextual notes.

    Resolve every current reference once before reading any Parquet payload.
    Reuse the existing publication reader's provenance/interval checks, then
    read only that explicit path list in an isolated in-memory DuckDB connection.
    No old/unpublished versions are scanned or substituted. The caller decides
    when to call shared model preparation. This helper writes nothing and does
    not implement a saved-selection/reproduction workflow.
    """
    # 1. Resolve caller-supplied paths and validate requested partition identity.
    # Do not discover the repository or load its config inside a source helper.
    validate_ingestion_inputs(months, region)
    if not isinstance(validation_directory, (str, Path)):
        raise TypeError("validation_directory must be a string or Path.")
    if isinstance(validation_directory, str) and not validation_directory.strip():
        raise ValueError("validation_directory must not be blank.")
    root = Path(project_root).resolve()
    directory = Path(validation_directory)
    directory = directory.resolve() if directory.is_absolute() else (root / directory).resolve()

    # 2. Freeze an in-memory selection before reading response data. A later
    # current.json replacement cannot change this call's selected file list.
    # The reader validates producing provenance without reopening raw payloads.
    selected = []
    for month in sorted(months):
        version = read_current_version(directory, month, region)
        if version is None:
            raise ValueError(f"No published validated dataset for {month}-{region} in {directory}.")
        selected.append((f"{month}-{region}", version.validation_id, version.dataset_path.resolve()))

    return _read_selected_datasets(
        selected, region=region, project_root=root, validation_directory=directory
    )


def _read_selected_datasets(
    selected: list[tuple[str, str, Path]],
    *,
    region: str,
    project_root: Path,
    validation_directory: Path,
) -> tuple[pd.DataFrame, list[dict[str, str]]]:
    """Read an already resolved publication list without reopening references.

    Current-source and inherited-source loading share the same file/schema checks.
    This operation reads only the explicit Parquets and preserves source values.
    """
    root, directory = project_root, validation_directory
    source_versions = [
        {
            "partition_id": partition,
            "version": version_id,
            "dataset_path": _project_file_reference(path, root),
        }
        for partition, version_id, path in selected
    ]
    selected_paths = [path.as_posix() for _, _, path in selected]
    by_filename = {
        path.as_posix(): (partition, version_id)
        for partition, version_id, path in selected
    }

    # 3. Borrow the notebook's references-first read_parquet pattern. Parameters
    # carry paths as data, not SQL text; a private memory connection avoids
    # changing notebook/global DuckDB state. Do not glob historical Parquets.
    try:
        with duckdb.connect(database=":memory:") as connection:
            data = connection.execute(
                "SELECT * FROM read_parquet(?, filename=true) "
                "ORDER BY region, settlement_date",
                [selected_paths],
            ).df()
    except (duckdb.Error, OSError) as error:
        error.add_note(f"While reading selected validated datasets for {region} from {directory}.")
        raise

    # 4. Check the publication's normalized column/identity contract before
    # attaching provenance. Numerical/time/grid validation belongs to shared
    # preparation; there is no coercion or data repair while loading files.
    normalized_columns = {"region", "settlement_date", "total_demand", "rrp", "period_type"}
    if not data.columns.is_unique or set(data.columns) != normalized_columns | {"filename"}:
        raise ValueError("Selected Parquets must contain exactly the five normalized source columns.")
    if data.empty:
        raise ValueError("Selected validated datasets contain no observations.")
    if data["region"].isna().any() or not data["region"].eq(region).all():
        raise ValueError(f"Selected data does not contain only the requested region {region}.")
    if data["period_type"].isna().any() or not data["period_type"].eq("TRADE").all():
        raise ValueError("Selected data must contain only observed/normalized TRADE rows.")

    # Map the actual read filenames to already-resolved version metadata rather
    # than rediscovering current references or inferring a newest version.
    # Each monthly file contributes thousands of rows. Resolve its name once,
    # rather than repeating filesystem stat calls for every observation.
    resolved_filenames = {
        name: Path(name).resolve().as_posix() for name in data["filename"].unique()
    }
    filenames = data["filename"].map(resolved_filenames)
    if not filenames.isin(by_filename).all():
        raise ValueError("Parquet reading returned a file outside the selected publications.")
    missing = set(by_filename) - set(filenames)
    if missing:
        partitions = [by_filename[name][0] for name in sorted(missing)]
        raise ValueError(f"Selected publications contain no observations: {partitions}.")
    data["partition_id"] = filenames.map(lambda name: by_filename[name][0])
    data["version"] = filenames.map(lambda name: by_filename[name][1])
    return data, source_versions


def prepare_model_observations(data: pd.DataFrame) -> pd.DataFrame:
    """Return sorted, checked actual observations in fixed NEM UTC+10.

    Require nonempty data with unique columns including region,
    settlement_date, rrp and total_demand. Source timestamps must already be
    aware/non-null; conversion preserves instants, not the original wall clock.
    Derive or replace interval_start, check one-region identity and complete,
    unique five-minute history, and require real finite-or-null measurements.

    Preserve all other source/provenance columns, numeric values, nulls and
    index labels while sorting. No fitting-start filter, imputation, gap filling,
    deduplication, file access or fitting occurs. Return no new model features.
    Raise TypeError/ValueError for invalid structure, times or measurements.
    """
    # 1. Conversion belongs before the engine's already-fixed-UTC+10 contract.
    if not isinstance(data, pd.DataFrame):
        raise TypeError("data must be a pandas DataFrame.")
    required = {"region", "settlement_date", "rrp", "total_demand"}
    if not data.columns.is_unique or not required.issubset(data.columns):
        raise ValueError(f"data needs unique columns including {sorted(required)}.")
    if data.empty:
        raise ValueError("data must contain observations.")
    try:
        source_timezone = data["settlement_date"].dt.tz
    except AttributeError as error:
        raise TypeError("settlement_date must contain timezone-aware datetimes.") from error
    if source_timezone is None or data["settlement_date"].isna().any():
        raise ValueError("settlement_date must be timezone-aware and non-null.")

    # 2. Do not discard earlier context at fitting_start. That boundary controls
    # target eligibility later; those earlier observations may still supply lags.
    prepared = data.copy()
    prepared["settlement_date"] = prepared["settlement_date"].dt.tz_convert(NEM_TIME)
    prepared["interval_start"] = prepared["settlement_date"] - _FIVE_MINUTES
    prepared = prepared.sort_values("settlement_date", kind="stable")

    # 3. Reuse the existing source/grid validation instead of allowing preparation
    # and feature creation to develop different acceptance rules. Minimal windows
    # avoid costly profiles/long rolling features; discard those temporary
    # validation calculations, preserving only observations and interval_start.
    generate_feature_table(
        prepared[["region", "settlement_date", "interval_start", "rrp", "total_demand"]],
        price_lags=(), price_window=1, demand_lags_days=(),
        condition_window=1, calendar_profile_keys=None,
    )
    return prepared


def feature_config_from_mapping(settings: Mapping[str, object]) -> FeatureConfig:
    """Convert a YAML-shaped feature mapping into validated immutable settings.

    Missing fields retain FeatureConfig defaults. Known tuple-valued fields
    accept lists (converted without mutating the caller) or native tuples.
    calendar_profile_keys=None remains the explicit profile-disable value.
    Do not coerce strings, numbers or booleans into another domain type.

    Return a new FeatureConfig. Raise TypeError for non-mappings, non-string
    keys or invalid field types; ValueError for unknown names/domain violations.
    Preserve underlying constructor exceptions with feature-config context.
    No YAML/config file is read and no fitting/logging setup occurs.
    """
    # 1. This adapter belongs to the model domain, not the generic YAML reader.
    if not isinstance(settings, Mapping):
        raise TypeError("feature_config must be a mapping.")
    if any(not isinstance(name, str) for name in settings):
        raise TypeError("feature_config keys must be strings.")
    allowed = {definition.name for definition in fields(FeatureConfig)}
    unknown = set(settings) - allowed
    if unknown:
        raise ValueError(f"Unknown feature_config fields: {sorted(unknown)}.")

    # 2. Normalize only the known collection representation. FeatureConfig
    # continues to own positive counts, finite thresholds and selection rules.
    values = dict(settings)
    tuple_fields = (
        "calendar_features", "calendar_interactions", "price_lags",
        "price_statistics", "demand_lags_days", "price_conditions",
        "calendar_profile_keys", "profile_statistics",
    )
    for name in tuple_fields:
        if name not in values:
            continue
        value = values[name]
        if name == "calendar_profile_keys" and value is None:
            continue
        if not isinstance(value, (list, tuple)):
            raise TypeError(f"feature_config.{name} must be a list or tuple.")
        values[name] = tuple(value)
    try:
        return FeatureConfig(**values)
    except (TypeError, ValueError) as error:
        error.add_note("While preparing feature_config.")
        raise


def resolve_tuning_origins(
    origins: list[str | pd.Timestamp],
) -> tuple[pd.Timestamp, ...]:
    """Return explicit or default tuning origins, all fixed UTC+10 in 2023.

    Require a list. Empty means one three-day block per month: starting weekday
    (month - 1) % 7, Monday=0, on/after the eighth, followed by two more days.
    Explicit entries must be aware UTC+10 midnights, strictly increasing,
    distinct and within 2023. Strings and pandas Timestamps are accepted.

    Return an immutable Timestamp tuple; do not sort, deduplicate, guess a
    timezone, inspect prices or read configuration. Raise TypeError/ValueError
    for an invalid container, entry, clock, year or ordering. No side effects.
    """
    # 1. Distinguish an intentional empty list from missing/malformed settings.
    if not isinstance(origins, list):
        raise TypeError("origins must be a list; use [] for the default schedule.")
    if not origins:
        dates = []
        for month in range(1, 13):
            anchor = pd.Timestamp(year=2023, month=month, day=8, tz=NEM_TIME)
            weekday = (month - 1) % 7
            block_start = anchor + pd.Timedelta(days=(weekday - anchor.dayofweek) % 7)
            dates.extend(block_start + pd.Timedelta(days=offset) for offset in range(3))
        return tuple(dates)

    # 2. Preserve supplied choices. Validation must not silently turn a wrong
    # clock/year/order into a different valid forecasting experiment.
    dates = []
    for position, value in enumerate(origins):
        if not isinstance(value, (str, pd.Timestamp)):
            raise TypeError(f"origins[{position}] must be a string or pandas Timestamp.")
        stamp = _market_midnight(value, f"origins[{position}]").tz_convert(NEM_TIME)
        if stamp.year != 2023:
            raise ValueError(f"origins[{position}] must be a tuning origin within 2023.")
        dates.append(stamp)
    if any(right <= left for left, right in zip(dates, dates[1:])):
        raise ValueError("origins must be distinct and strictly increasing.")
    return tuple(dates)


# Production records have one explicit schema. Engine dictionaries/DataFrames
# remain useful in notebooks; these field lists define the persisted views.
_MODEL_SCHEMA_VERSION = 1
_COVERAGE_FIELDS = (
    "n_predictions", "n_scored", "n_unavailable_actual_rows", "n_null_actual_rrp",
    "scored_fraction",
)
_SCORE_FIELDS = ("mae", "rmse")
_METRIC_FIELDS = _COVERAGE_FIELDS + _SCORE_FIELDS
_DIAGNOSTIC_COUNTS = (
    "history_rows", "fitting_population_rows", "fitting_rows", "missing_targets_excluded",
)
_DIAGNOSTIC_TIMINGS = (
    "history_selection_seconds", "feature_generation_seconds",
    "availability_reporting_seconds", "daily_fit_factory_seconds",
    "estimator_fit_seconds", "daily_fit_total_seconds", "forecast_seconds",
    "daily_total_seconds",
)
_AVAILABILITY_COLUMNS = (
    "forecast_origin", "feature", "n_rows", "n_available", "n_missing",
    "available_fraction", "lookback_unavailable_count", "source_null_dependency_count",
    "profile_history_insufficient_count", "unclassified_null_count",
)
_PREDICTION_COLUMNS = (
    "region", "forecast_origin", "step", "interval_start", "settlement_date",
    "predicted_rrp", "actual_rrp", "actual_row_present", "is_scored", "error",
)
_TASK = {
    "market_timezone": "UTC+10", "interval_minutes": 5, "horizon_steps": 288,
    "forecast_strategy": "recursive", "refitting_policy": "expanding_daily_fresh",
}
_SELECTION_RULE = {
    "metric": "mae", "aggregation": "pooled_observed_intervals",
    "tie_break": "candidate_order",
}


def _model_text(value: object, context: str) -> str:
    """Require a nonblank string without changing its supplied spelling."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{context} must be a nonblank string.")
    return value


def _model_mapping(value: object, context: str) -> dict[str, object]:
    """Copy a mapping with string keys; never mutate caller settings."""
    if not isinstance(value, Mapping) or any(not isinstance(k, str) for k in value):
        raise TypeError(f"{context} must be a mapping with string keys.")
    return dict(value)


def _model_directory(value: str | Path, root: Path, context: str) -> Path:
    """Resolve an explicit directory against the caller's project root."""
    if not isinstance(value, (str, Path)):
        raise TypeError(f"{context} must be a string or Path.")
    if isinstance(value, str):
        _model_text(value, context)
    path = Path(value)
    return (path if path.is_absolute() else root / path).resolve()


def _model_run_id(value: object) -> str:
    """Require a complete UUID hex ID, never a path or an abbreviated ID."""
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{32}", value):
        raise ValueError("tuning_run_id must contain exactly 32 lowercase hexadecimal characters.")
    return value


def _json_value(value: object, *, missing_to_null: bool = False) -> object:
    """Build ordinary JSON values, explicitly handling measured missing scores.

    Parameter validation leaves missing_to_null disabled: NaN/Infinity cannot
    quietly become a different estimator setting. Only outcome metadata permits
    NaN-to-null conversion. Unsupported objects never become repr strings.
    """
    if isinstance(value, np.generic):
        value = value.item()
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        if not np.isfinite(value):
            if missing_to_null and np.isnan(value):
                return None
            raise ValueError("JSON metadata cannot contain NaN or Infinity here.")
        return value
    if isinstance(value, Mapping):
        data = _model_mapping(value, "JSON metadata")
        return {k: _json_value(v, missing_to_null=missing_to_null) for k, v in data.items()}
    if isinstance(value, (tuple, list)):
        return [_json_value(v, missing_to_null=missing_to_null) for v in value]
    raise TypeError(f"Unsupported JSON metadata type: {type(value).__name__}.")


def _json_signature(value: object) -> str:
    """Compare metadata without depending on JSON key order or Python repr."""
    return json.dumps(_json_value(value), sort_keys=True, allow_nan=False)


def _utc_now() -> str:
    """Record a real lifecycle instant independently of simulated market time."""
    return datetime.now(timezone.utc).isoformat()


def _utc_metadata(value: object, context: str) -> None:
    """Validate the persisted lifecycle clock without guessing an offset."""
    stamp = datetime.fromisoformat(_model_text(value, context))
    if stamp.utcoffset() != timedelta(0):
        raise ValueError(f"{context} must have a UTC offset.")


def _reject_json_constant(value: str) -> None:
    """Reject Python's optional nonstandard JSON NaN/Infinity extensions."""
    raise ValueError(f"Nonstandard JSON number: {value}.")


def _read_model_json(path: Path) -> dict[str, object]:
    """Read a version-one object and retain the path in failure diagnostics."""
    try:
        data = _model_mapping(
            json.loads(path.read_text(encoding="utf-8"), parse_constant=_reject_json_constant),
            str(path),
        )
        if type(data.get("schema_version")) is not int or data["schema_version"] != 1:
            raise ValueError("Unsupported model/publication schema_version.")
        return data
    except (OSError, UnicodeError, TypeError, ValueError) as error:
        error.add_note(f"While reading {path}.")
        raise


def _require_fields(data: Mapping[str, object], names: tuple[str, ...], context: str) -> None:
    """Reject incomplete persisted objects before interpreting their contents."""
    missing = set(names) - set(data)
    if missing:
        raise ValueError(f"{context} is missing fields: {sorted(missing)}.")


def _resolved_parameters(parameters: Mapping[str, object]) -> dict[str, object]:
    """Validate estimator settings without fitting; include constructor defaults.

    Constructor calls alone do not check numerical domains. The installed
    estimator's parameter validator checks these before any candidate fit.
    Feature/data-dependent fitting failures still propagate during replay.
    """
    params = _model_mapping(parameters, "model parameters")
    _json_value(params)
    seed = params.get("random_state")
    if isinstance(seed, (bool, np.bool_)) or not isinstance(seed, Integral):
        raise ValueError("model_parameters needs an explicit fixed integer random_state.")
    for name in ("early_stopping", "warm_start"):
        if not isinstance(params.get(name), (bool, np.bool_)) or bool(params[name]):
            raise ValueError(f"model_parameters requires {name}=False.")
    if params.get("categorical_features") != "from_dtype":
        raise ValueError("model_parameters requires categorical_features='from_dtype'.")
    estimator = HistGradientBoostingRegressor(**params)
    estimator._validate_params()
    return _json_value(estimator.get_params(deep=False))


def _candidate_parameters(
    fixed: Mapping[str, object], candidates: list[Mapping[str, object]]
) -> list[dict[str, object]]:
    """Resolve every candidate up front, keeping declaration order and IDs."""
    fixed = _model_mapping(fixed, "model_parameters")
    _require_fields(fixed, ("random_state", "early_stopping", "warm_start", "categorical_features"), "model_parameters")
    if not isinstance(candidates, list) or not candidates:
        raise ValueError("candidates must be a nonempty ordered list of mappings.")
    resolved = []
    for order, candidate in enumerate(candidates):
        values = _model_mapping(candidate, f"candidates[{order}]")
        if not values or set(values) & set(fixed):
            raise ValueError(f"Candidate {order} must be nonempty and must not overlap fixed settings.")
        resolved.append({
            "candidate_id": str(order), "candidate_order": order,
            "parameters": _resolved_parameters({**fixed, **values}),
        })
    return resolved


def _year_months(*years: int) -> list[str]:
    """List explicitly selected calendar partitions, never discover extra years."""
    return [f"{year}-{month:02d}" for year in years for month in range(1, 13)]


def _checked_source_records(
    records: object, *, years: tuple[int, ...], region: str,
    validation_directory: Path, project_root: Path,
) -> list[tuple[str, str, Path]]:
    """Check recorded partition/version/path identities without reading current.

    Exact layouts tie paths to their recorded validation root and prevent a
    changed current reference from substituting another historical snapshot.
    """
    expected = {f"{month}-{region}" for month in _year_months(*years)}
    if not isinstance(records, list) or len(records) != len(expected):
        raise ValueError("source_versions must record every required monthly partition exactly once.")
    selected, partitions = [], []
    for record in records:
        record = _model_mapping(record, "source_versions record")
        if set(record) != {"partition_id", "version", "dataset_path"}:
            raise ValueError("Source records require partition_id, version and dataset_path only.")
        partition = _model_text(record["partition_id"], "source partition")
        version = _model_text(record["version"], "source version")
        if partition not in expected or not re.fullmatch(r"[A-Za-z0-9_-]+", version):
            raise ValueError("Source partition/version is inconsistent with this run.")
        reference = _model_text(record["dataset_path"], "dataset_path")
        if "\\" in reference:
            raise ValueError("Recorded paths must use forward slashes.")
        path = Path(reference)
        path = (path if path.is_absolute() else project_root / path).resolve()
        expected_path = (validation_directory / "datasets" / partition / "versions" / version / "dataset.parquet").resolve()
        if path != expected_path:
            raise ValueError(f"Recorded dataset_path disagrees with {partition}/{version}.")
        selected.append((partition, version, path))
        partitions.append(partition)
    if partitions != sorted(expected):
        raise ValueError("source_versions must be sorted, with unique required partitions.")
    return selected


def _check_recorded_provenance(
    selected: tuple[str, str, Path], *, region: str, validation_directory: Path,
) -> None:
    """Validate an inherited immutable pair directly, without reading current.json.

    Match the existing publication identity, source and interval conventions.
    Raw ingestion bytes and historical reports need not remain available to
    establish the producing provenance; the selected Parquet must remain readable.
    """
    partition, version, dataset = selected
    month = partition[:7]
    provenance = _read_model_json(dataset.parent / "provenance.json")
    if (provenance.get("validation_id"), provenance.get("month"), provenance.get("region")) != (version, month, region):
        raise ValueError(f"Inherited provenance contradicts {partition}/{version}.")
    if (provenance.get("market_timezone"), provenance.get("interval_minutes"), provenance.get("interval_label")) != ("UTC+10", 5, "end"):
        raise ValueError("Inherited provenance has incompatible interval semantics.")
    _utc_metadata(provenance.get("created_at"), "provenance.created_at")
    _model_text(provenance.get("rules_version"), "provenance.rules_version")
    source = _model_mapping(provenance.get("source"), "provenance.source")
    if (source.get("month"), source.get("region")) != (month, region):
        raise ValueError("Inherited provenance source contradicts its partition.")
    for name in ("run_id", "request_id"):
        if not re.fullmatch(r"[A-Za-z0-9_-]+", _model_text(source.get(name), name)):
            raise ValueError(f"Invalid inherited source {name}.")
    for name in ("url", "manifest_path", "payload_path"):
        _model_text(source.get(name), name)
    _utc_metadata(source.get("retrieved_at"), "source.retrieved_at")
    if type(source.get("byte_count")) is not int or source["byte_count"] < 0:
        raise ValueError("Invalid inherited source byte_count.")
    expected = {
        "directory": dataset.parent, "dataset_path": dataset,
        "provenance_path": dataset.parent / "provenance.json",
        "report_path": validation_directory / "reports" / version / f"{partition}.json",
    }
    for name, path in expected.items():
        reference = Path(_model_text(provenance.get(name), f"provenance.{name}"))
        resolved = (reference if reference.is_absolute() else validation_directory / reference).resolve()
        if resolved != path.resolve():
            raise ValueError(f"Inherited provenance {name} contradicts its layout.")
    if not dataset.is_file():
        raise ValueError(f"Recorded Parquet dataset is missing: {dataset}.")


def _metric_record(values: Mapping[str, object]) -> dict[str, object]:
    """Validate coverage/scores and encode unavailable errors as JSON null."""
    data = _model_mapping(values, "metrics")
    _require_fields(data, _METRIC_FIELDS, "metrics")
    result = {}
    for name in _COVERAGE_FIELDS[:-1]:
        value = data[name]
        if isinstance(value, (bool, np.bool_)) or not isinstance(value, Integral) or value < 0:
            raise ValueError(f"{name} must be a nonnegative integer.")
        result[name] = int(value)
    n, scored = result["n_predictions"], result["n_scored"]
    if not n or scored + result["n_unavailable_actual_rows"] + result["n_null_actual_rrp"] > n:
        raise ValueError("Contradictory coverage counts.")
    fraction = data["scored_fraction"]
    if isinstance(fraction, (bool, np.bool_)) or not isinstance(fraction, Real) or not np.isfinite(fraction) or fraction != scored / n:
        raise ValueError("scored_fraction disagrees with coverage counts.")
    result["scored_fraction"] = float(fraction)
    for name in _SCORE_FIELDS:
        value = data[name]
        if value is None or (isinstance(value, Real) and np.isnan(value)):
            if scored:
                raise ValueError("Scored targets require defined errors.")
            result[name] = None
        elif isinstance(value, (bool, np.bool_)) or not isinstance(value, Real) or not np.isfinite(value) or value < 0 or not scored:
            raise ValueError(f"Invalid {name} for this coverage.")
        else:
            result[name] = float(value)
    return result


def _new_model_run(model_runs_directory: Path, stage: str) -> tuple[str, Path]:
    """Exclusively create one run directory; never overwrite or resume a run."""
    run_id = uuid4().hex
    directory = model_runs_directory / stage / run_id
    directory.parent.mkdir(parents=True, exist_ok=True)
    directory.mkdir()
    return run_id, directory


def _write_execution_metadata(path: Path, settings: dict[str, object]) -> None:
    """Publish resolved intent/provenance before fitting, not a success marker."""
    write_json_atomic(path, _json_value(settings))


def _csv_value(value: object) -> object:
    """Use explicit ISO clocks, lowercase booleans and empty missing fields."""
    if pd.isna(value):
        return None
    if isinstance(value, (pd.Timestamp, datetime)):
        return value.isoformat()
    if isinstance(value, (bool, np.bool_)):
        return "true" if value else "false"
    if isinstance(value, Real) and not np.isfinite(value):
        raise ValueError("CSV artifacts cannot contain infinite values.")
    return value


def _write_csv_artifact(path: Path, table: pd.DataFrame) -> None:
    """Atomically publish a complete UTF-8 table without index or rounding.

    These are new run artifacts: create-only publication also protects an
    existing file if a programming error attempts to publish the same name twice.
    """
    payload = table.map(_csv_value).to_csv(index=False, na_rep="", lineterminator="\n").encode("utf-8")
    write_bytes_atomic(path, payload)


def _write_predictions(path: Path, predictions: pd.DataFrame) -> None:
    """Publish complete, typed forecast rows before any completion summary.

    Parquet preserves nullable price/error float64 columns and aware market
    timestamps. Do not serialize a DataFrame index or replace an older artifact.
    """
    table = predictions.copy()
    for name in ("predicted_rrp", "actual_rrp", "error", "baseline_rrp", "baseline_error"):
        if name in table:
            table[name] = table[name].astype("float64")
    table["region"] = table["region"].astype("string")
    table["step"] = table["step"].astype("int64")
    for name in ("actual_row_present", "is_scored"):
        table[name] = table[name].astype(bool)
    for name in ("forecast_origin", "settlement_date", "interval_start"):
        table[name] = table[name].dt.tz_convert(NEM_TIME)
    write_bytes_atomic(path, table.to_parquet(engine="pyarrow", index=False, compression="snappy"))


def _write_diagnostics(directory: Path, replay: dict[str, object]) -> None:
    """Save compact per-origin timing/count and feature-availability evidence.

    Keep these inspection tables separate from scoring eligibility. Nested
    timing measurements overlap; the file records them without adding them up.
    Full per-cell details, training tables and fitted estimators are not saved.
    """
    rows = [{
        "forecast_origin": day["origin"],
        **{name: day["counts"][name] for name in _DIAGNOSTIC_COUNTS},
        **{name: day["timings"][name] for name in _DIAGNOSTIC_TIMINGS},
    } for day in replay["daily_diagnostics"]]
    _write_csv_artifact(directory / "daily-diagnostics.csv", pd.DataFrame(rows))
    _write_csv_artifact(
        directory / "availability-summary.csv",
        replay["availability_summary"].loc[:, list(_AVAILABILITY_COLUMNS)],
    )


def _read_tuning_settings(
    directory: Path, *, project_root: Path, metadata_only: bool = False,
) -> tuple[dict[str, object], FeatureConfig, tuple[pd.Timestamp, ...]]:
    """Validate execution metadata independently of selection/completion.

    Evaluation retains the original path-resolution checks. Listing checks
    recorded path identities lexically, without touching referenced source files.
    """
    # 1. Validate execution identity, clocks and resolved feature/task settings.
    settings = _read_model_json(directory / "settings.json")
    _require_fields(settings, (
        "run_id", "stage", "created_at", "label", "region", "validation_directory",
        "fitting_start", "origin_rule", "origins", "task", "feature_config",
        "predictor_columns", "source_versions", "candidates", "selection_rule",
    ), "tuning settings")
    if settings["run_id"] != _model_run_id(directory.name) or settings["stage"] != "tuning":
        raise ValueError("Tuning settings disagree with their run directory.")
    _utc_metadata(settings["created_at"], "settings.created_at")
    if settings["label"] is not None:
        _model_text(settings["label"], "settings.label")
    validate_ingestion_inputs(_year_months(2022, 2023), settings["region"])
    dates = resolve_tuning_origins(settings["origins"])
    if not settings["origins"]:
        raise ValueError("Saved settings must contain expanded origins.")
    start = _market_midnight(settings["fitting_start"], "settings.fitting_start")
    if start >= dates[0]:
        raise ValueError("Saved fitting_start does not precede tuning origins.")
    if settings["origin_rule"] not in ("explicit", "rotating_three_day_monthly_blocks"):
        raise ValueError("Invalid saved origin_rule.")
    if settings["origin_rule"] == "rotating_three_day_monthly_blocks" and dates != resolve_tuning_origins([]):
        raise ValueError("Saved origins contradict the default origin rule.")
    if _json_signature(settings["task"]) != _json_signature(_TASK) or _json_signature(settings["selection_rule"]) != _json_signature(_SELECTION_RULE):
        raise ValueError("Unsupported task or selection rule.")
    feature_values = _model_mapping(settings["feature_config"], "saved feature_config")
    if set(feature_values) != {f.name for f in fields(FeatureConfig)}:
        raise ValueError("Saved feature_config must contain all resolved fields.")
    config = feature_config_from_mapping(feature_values)
    if settings["predictor_columns"] != list(config.predictor_columns()):
        raise ValueError("Saved predictor columns contradict feature_config.")
    if metadata_only:
        validation = _metadata_path(settings["validation_directory"], project_root)
        _check_source_metadata(
            settings["source_versions"], years=(2022, 2023), region=settings["region"],
            project_root=project_root, validation_directory=validation,
        )
    else:
        validation = _model_directory(settings["validation_directory"], project_root, "saved validation_directory")
        _checked_source_records(
            settings["source_versions"], years=(2022, 2023), region=settings["region"],
            validation_directory=validation, project_root=project_root,
        )

    # 2. Every persisted candidate has a stable identity and complete settings.
    candidates = settings["candidates"]
    if not isinstance(candidates, list) or not candidates:
        raise ValueError("Saved tuning settings contain no candidates.")
    for order, candidate in enumerate(candidates):
        candidate = _model_mapping(candidate, "saved candidate")
        _require_fields(candidate, ("candidate_id", "candidate_order", "parameters"), "candidate")
        if candidate["candidate_id"] != str(order) or type(candidate["candidate_order"]) is not int or candidate["candidate_order"] != order:
            raise ValueError("Saved candidate identities contradict declaration order.")
        complete = _resolved_parameters(candidate["parameters"])
        if _json_signature(complete) != _json_signature(candidate["parameters"]):
            raise ValueError("Saved candidate parameters are not fully resolved.")
    return settings, config, dates


def _read_candidate_scores(
    directory: Path, settings: dict[str, object], dates: tuple[pd.Timestamp, ...],
    *, require_scored: bool = True,
) -> list[dict[str, object]]:
    """Check the complete score table without requiring a selection record.

    A failed zero-target tuning run can have valid scores but no selection.
    Evaluation still requires scored targets; listing may inspect that unfinished
    run without incorrectly classifying its legitimate null scores as corruption.
    """
    candidates = settings["candidates"]
    score_path = directory / "candidate-scores.csv"
    try:
        # 1. Read literal cells so IDs retain their spelling and missing scores
        # remain empty fields, rather than silently becoming zero-valued errors.
        table = pd.read_csv(score_path, dtype=str, keep_default_na=False)
        expected = {"candidate_id", "candidate_order", "parameters_json", "replay_seconds", *_METRIC_FIELDS}
        if set(table.columns) != expected or len(table) != len(candidates):
            raise ValueError("Candidate score table has an incompatible schema/count.")
        score_records = []
        for order, row in enumerate(table.to_dict("records")):
            # 2. Tie each row to its declared parameters before interpreting
            # metrics; readable numbers alone do not establish run provenance.
            candidate = candidates[order]
            if row["candidate_id"] != str(order) or row["candidate_order"] != str(order):
                raise ValueError("Candidate score identities contradict settings.")
            parameters = json.loads(row["parameters_json"], parse_constant=_reject_json_constant)
            if _json_signature(parameters) != _json_signature(candidate["parameters"]):
                raise ValueError("Candidate score parameters contradict settings.")
            values = {}
            for name in _COVERAGE_FIELDS[:-1]:
                if not re.fullmatch(r"0|[1-9][0-9]*", row[name]):
                    raise ValueError(f"Invalid integer count in score table: {name}.")
                values[name] = int(row[name])
            values["scored_fraction"] = float(row["scored_fraction"])
            for name in _SCORE_FIELDS:
                values[name] = float(row[name]) if row[name] else None
                if values[name] is not None and not np.isfinite(values[name]):
                    raise ValueError("Candidate score table contains a nonfinite score.")
            metrics = _metric_record(values)
            seconds = float(row["replay_seconds"])
            if not np.isfinite(seconds) or seconds < 0:
                raise ValueError("Invalid replay duration.")
            if metrics["n_predictions"] != len(dates) * 288 or metrics["n_scored"] != metrics["n_predictions"] - metrics["n_unavailable_actual_rows"] - metrics["n_null_actual_rrp"]:
                raise ValueError("Tuning score coverage contradicts requested/observed targets.")
            if require_scored and not metrics["n_scored"]:
                raise ValueError("A usable selection requires scored targets.")
            if score_records and any(metrics[name] != score_records[0][name] for name in _COVERAGE_FIELDS):
                raise ValueError("Candidate coverage is inconsistent.")
            score_records.append(metrics)
    except (OSError, UnicodeError, TypeError, ValueError) as error:
        error.add_note(f"While interpreting {score_path}.")
        raise
    return score_records


def _read_selection_record(
    directory: Path, settings: dict[str, object], score_records: list[dict[str, object]],
) -> dict[str, object]:
    """Require outcome metadata to name the deterministic scored winner."""
    candidates = settings["candidates"]
    selection = _read_model_json(directory / "selection.json")
    _require_fields(selection, (
        "run_id", "completed_at", "candidate_id", "parameters", "selection_rule", "scores",
    ), "selection")
    _utc_metadata(selection["completed_at"], "selection.completed_at")
    winner = min(range(len(candidates)), key=lambda order: score_records[order]["mae"])
    candidate = candidates[winner]
    if selection["run_id"] != settings["run_id"] or selection["candidate_id"] != candidate["candidate_id"]:
        raise ValueError("Selection identity contradicts the scored winner.")
    if _json_signature(selection["parameters"]) != _json_signature(candidate["parameters"]) or _json_signature(selection["selection_rule"]) != _json_signature(_SELECTION_RULE):
        raise ValueError("Selection parameters/rule contradict execution records.")
    if _json_signature(_metric_record(selection["scores"])) != _json_signature(score_records[winner]):
        raise ValueError("Selection scores contradict candidate-scores.csv.")
    return selection


def _read_tuning_selection(
    directory: Path, *, project_root: Path,
) -> tuple[dict[str, object], dict[str, object], FeatureConfig]:
    """Authorize evaluation from consistent settings, score and selection records.

    Preserve evaluation's existing strict validation. No detailed predictions,
    source payloads or logs are read while authorizing the selected experiment.
    """
    settings, config, dates = _read_tuning_settings(directory, project_root=project_root)
    scores = _read_candidate_scores(directory, settings, dates)
    selection = _read_selection_record(directory, settings, scores)
    return settings, selection, config


def _checked_predictions(
    replay: dict[str, object], origins: tuple[pd.Timestamp, ...], region: str,
) -> pd.DataFrame:
    """Check persisted forecast identities and finite-price/scoring guarantees.

    Retain all 288 rows per origin even when actuals are absent. This boundary
    catches incompatible engine results before publishing any candidate summary.
    """
    predictions = replay["predictions"].loc[:, list(_PREDICTION_COLUMNS)].copy()
    predictions = predictions.sort_values(["forecast_origin", "step"]).reset_index(drop=True)
    if len(predictions) != len(origins) * 288 or predictions["region"].isna().any() or not predictions["region"].eq(region).all():
        raise ValueError("Replay did not produce the requested region/horizon.")
    if predictions.duplicated(["forecast_origin", "region", "settlement_date"]).any():
        raise ValueError("Replay predictions have duplicate target identities.")
    for position, origin in enumerate(origins):
        group = predictions.iloc[position * 288:(position + 1) * 288]
        steps = np.arange(1, 289)
        ends = pd.date_range(origin + _FIVE_MINUTES, periods=288, freq="5min")
        if not group["forecast_origin"].eq(origin).all() or not np.array_equal(group["step"], steps):
            raise ValueError("Replay origins/steps contradict the requested horizon.")
        if not pd.DatetimeIndex(group["settlement_date"]).equals(ends) or not pd.DatetimeIndex(group["interval_start"]).equals(ends - _FIVE_MINUTES):
            raise ValueError("Replay interval labels contradict the operating day.")
    prices = predictions["predicted_rrp"].to_numpy(dtype=float, na_value=np.nan)
    actuals = predictions["actual_rrp"].to_numpy(dtype=float, na_value=np.nan)
    if not np.isfinite(prices).all() or np.isinf(actuals).any():
        raise ValueError("Replay contains invalid price predictions/actuals.")
    for flag in ("actual_row_present", "is_scored"):
        if not pd.api.types.is_bool_dtype(predictions[flag]) or predictions[flag].isna().any():
            raise ValueError(f"Replay {flag} must be non-null boolean.")
    if (predictions["actual_rrp"].notna() & ~predictions["actual_row_present"]).any():
        raise ValueError("An absent actual row cannot contain an actual price.")
    if not predictions["is_scored"].equals(predictions["actual_rrp"].notna()):
        raise ValueError("Engine scoring eligibility contradicts observed actuals.")
    if not np.allclose(predictions["error"].to_numpy(dtype=float, na_value=np.nan), prices - actuals, rtol=0, atol=0, equal_nan=True):
        raise ValueError("Replay errors disagree with predicted minus actual RRP.")
    return predictions


def _complete_day_comparison(
    predictions: pd.DataFrame, observations: pd.DataFrame,
) -> tuple[pd.DataFrame, pd.DataFrame, dict[str, object]]:
    """Compare model and previous-day baseline on identical complete days only.

    Keep errors on excluded days for inspection, but give those rows no weight
    in either method's aggregates. Baseline values come from actual history at
    target ending minus one day; they never use another forecast or imputation.
    """
    # 1. Timestamp lookup preserves null/absent baseline inputs distinctly from
    # real zero prices. All selected references must be available at origin.
    rows = predictions.copy()
    references = rows["settlement_date"] - pd.Timedelta(days=1)
    if references.gt(rows["forecast_origin"]).any():
        raise ValueError("Previous-day baseline would require future actuals.")
    actuals = observations.set_index(["region", "settlement_date"])["rrp"]
    if not actuals.index.is_unique:
        raise ValueError("Baseline observations have duplicate region/time keys.")
    keys = pd.MultiIndex.from_arrays([rows["region"], references], names=actuals.index.names)
    rows["baseline_rrp"] = actuals.reindex(keys).to_numpy(dtype=float, na_value=np.nan)
    if np.isinf(rows["baseline_rrp"]).any():
        raise ValueError("Baseline input contains an infinite price.")
    rows["baseline_error"] = rows["baseline_rrp"] - rows["actual_rrp"]

    # 2. One missing required price excludes a whole operating day from both
    # comparisons, without deleting its predictions or later fitting history.
    daily = []
    for origin, group in rows.groupby("forecast_origin", sort=False):
        missing_actual = int(group["actual_rrp"].isna().sum())
        missing_baseline = int(group["baseline_rrp"].isna().sum())
        eligible = not (missing_actual or missing_baseline)
        rows.loc[group.index, "is_scored"] = eligible
        reason = None
        if missing_actual and missing_baseline:
            reason = "missing_actual_rrp_and_baseline_inputs"
        elif missing_actual:
            reason = "missing_actual_rrp"
        elif missing_baseline:
            reason = "missing_baseline_inputs"
        daily.append({
            "forecast_origin": origin, "n_predictions": len(group),
            "n_scored": len(group) if eligible else 0,
            "n_unavailable_actual_rows": int((~group["actual_row_present"]).sum()),
            "n_null_actual_rrp": int((group["actual_row_present"] & group["actual_rrp"].isna()).sum()),
            "scored_fraction": float(eligible),
            "n_missing_baseline_inputs": missing_baseline,
            "comparison_eligible": eligible, "exclusion_reason": reason,
            "model_mae": float(group["error"].abs().mean()) if eligible else np.nan,
            "model_rmse": float(np.sqrt((group["error"] ** 2).mean())) if eligible else np.nan,
            "baseline_mae": float(group["baseline_error"].abs().mean()) if eligible else np.nan,
            "baseline_rmse": float(np.sqrt((group["baseline_error"] ** 2).mean())) if eligible else np.nan,
        })
    daily_table = pd.DataFrame(daily)

    # 3. Pool interval errors, not daily RMSE values. Zero comparison coverage is
    # a normal result with unavailable scores, never evidence of perfect forecasts.
    included = rows.loc[rows["is_scored"]]
    eligible_count = int(daily_table["comparison_eligible"].sum())
    coverage = {name: int(daily_table[name].sum()) for name in _COVERAGE_FIELDS[:-1]}
    coverage["scored_fraction"] = len(included) / len(rows)
    coverage["n_missing_baseline_inputs"] = int(daily_table["n_missing_baseline_inputs"].sum())
    summary = {
        "comparison_status": "scored" if eligible_count else "no_eligible_days",
        "n_origins_requested": len(daily_table), "n_origins_eligible": eligible_count,
        "n_origins_excluded": len(daily_table) - eligible_count, "coverage": coverage,
    }
    for name, column in (("model", "error"), ("baseline", "baseline_error")):
        summary[name] = {
            "mae": float(included[column].abs().mean()) if len(included) else None,
            "rmse": float(np.sqrt((included[column] ** 2).mean())) if len(included) else None,
        }
    return rows, daily_table, summary


def _execution_settings(
    *, run_id: str, stage: str, label: str | None, region: str,
    validation_directory: Path, project_root: Path, fitting_start: pd.Timestamp,
    origins: tuple[pd.Timestamp, ...], origin_rule: str, feature_config: FeatureConfig,
    source_versions: list[dict[str, str]],
) -> dict[str, object]:
    """Describe resolved execution inputs; stage-specific outcomes are separate."""
    return {
        "schema_version": _MODEL_SCHEMA_VERSION, "run_id": run_id, "stage": stage,
        "created_at": _utc_now(), "label": label, "region": region,
        "validation_directory": _project_file_reference(validation_directory, project_root),
        "fitting_start": fitting_start.isoformat(), "origin_rule": origin_rule,
        "origins": [stamp.isoformat() for stamp in origins], "task": dict(_TASK),
        "feature_config": _json_value(asdict(feature_config)),
        "predictor_columns": list(feature_config.predictor_columns()),
        "source_versions": source_versions,
    }


def run_tuning(
    *,
    project_root: Path,
    validation_directory: str | Path,
    model_runs_directory: str | Path,
    region: str,
    fitting_start: str | pd.Timestamp,
    origins: list[str | pd.Timestamp],
    feature_config: FeatureConfig,
    model_parameters: Mapping[str, object],
    candidates: list[Mapping[str, object]],
    selection_metric: str = "mae",
    label: str | None = None,
) -> dict[str, object]:
    """Select estimator parameters using fixed-origin replays on 2023 origins.

    Load current 2022-2023 publications once and share the prepared actuals across
    candidates. Rank full-precision pooled observed-interval MAE, breaking exact
    ties by declaration order. Empty origins selects the default 36-date rule.
    No baseline, extra final fit, fitted-estimator export or config read occurs.

    Return run_id/run_directory, candidate_scores, selected_candidate_id,
    selected_parameters, feature_config and source_versions. Artifact paths use
    the fixed tuning layout. Errors propagate and preserve partial artifacts;
    selection.json is written only after every required output is complete.
    """
    # 1. Resolve every candidate's constructor settings before the first fit.
    # Named arguments keep config-file interpretation outside this orchestrator.
    root = Path(project_root).resolve()
    validation = _model_directory(validation_directory, root, "validation_directory")
    run_root = _model_directory(model_runs_directory, root, "model_runs_directory")
    validate_ingestion_inputs(_year_months(2022, 2023), region)
    dates = resolve_tuning_origins(origins)
    start = _market_midnight(fitting_start, "fitting_start").tz_convert(NEM_TIME)
    if start >= dates[0]:
        raise ValueError("fitting_start must precede the first tuning origin.")
    if not isinstance(feature_config, FeatureConfig):
        raise TypeError("feature_config must be a FeatureConfig.")
    if selection_metric != "mae":
        raise ValueError("Only selection_metric='mae' is supported.")
    if label is not None:
        _model_text(label, "label")
    resolved = _candidate_parameters(model_parameters, candidates)

    # 2. Capture sources and preparation once. Each candidate receives the same
    # observations; no current.json lookup occurs in candidate/daily loops.
    run_id, directory = _new_model_run(run_root, "tuning")
    logger.info("Tuning started | run_id=%s | candidates=%s", run_id, len(resolved))
    loaded, sources = load_current_validated_datasets(
        validation, _year_months(2022, 2023), region, project_root=root
    )
    observations = prepare_model_observations(loaded)
    settings = _execution_settings(
        run_id=run_id, stage="tuning", label=label, region=region,
        validation_directory=validation, project_root=root, fitting_start=start,
        origins=dates, origin_rule="explicit" if origins else "rotating_three_day_monthly_blocks",
        feature_config=feature_config, source_versions=sources,
    )
    settings.update(candidates=resolved, selection_rule=dict(_SELECTION_RULE))
    _write_execution_metadata(directory / "settings.json", settings)

    # 3. Replay and publish one candidate at a time. Keep compact summaries and
    # scored identities between iterations, rather than every prediction table.
    scores, scored_keys = [], None
    for candidate in resolved:
        candidate_id, parameters = candidate["candidate_id"], candidate["parameters"]
        logger.info("Tuning candidate | run_id=%s | candidate_id=%s", run_id, candidate_id)
        phase = perf_counter()
        replay = run_walk_forward(
            observations, dates, fitting_start=start, feature_config=feature_config,
            model_params=parameters, retain_details=False, verbose=True,
        )
        replay_seconds = perf_counter() - phase
        predictions = _checked_predictions(replay, dates, region)
        keys = pd.MultiIndex.from_frame(predictions.loc[
            predictions["is_scored"], ["forecast_origin", "region", "settlement_date"]
        ])
        if scored_keys is not None and not keys.equals(scored_keys):
            raise ValueError("Candidates must have identical scored target identities.")
        scored_keys = keys
        metrics = _metric_record(replay["overall_metrics"].to_dict("records")[0])
        candidate_directory = directory / "candidates" / candidate_id
        candidate_directory.mkdir(parents=True)
        _write_predictions(candidate_directory / "predictions.parquet", predictions)
        _write_csv_artifact(
            candidate_directory / "daily-metrics.csv",
            replay["daily_metrics"].loc[:, ["forecast_origin", *_METRIC_FIELDS]],
        )
        _write_diagnostics(candidate_directory, replay)
        # This summary follows the detailed evidence; it is not the run selection.
        write_json_atomic(candidate_directory / "overall-metrics.json", {
            "schema_version": 1, "run_id": run_id, "candidate_id": candidate_id,
            "completed_at": _utc_now(), "metrics": metrics,
        })
        scores.append({
            "candidate_id": candidate_id, "candidate_order": candidate["candidate_order"],
            "parameters_json": json.dumps(parameters, ensure_ascii=False, allow_nan=False),
            **metrics, "replay_seconds": replay_seconds,
        })
        del replay, predictions

    # 4. Publish all scores before the completion record. Undefined MAE cannot
    # win; exact ties retain declaration order, without display rounding.
    score_table = pd.DataFrame(scores)
    _write_csv_artifact(directory / "candidate-scores.csv", score_table)
    if any(row["mae"] is None for row in scores):
        raise ValueError("No defined pooled MAE is available for every candidate; no selection published.")
    selected_order = min(range(len(scores)), key=lambda order: scores[order]["mae"])
    selected = resolved[selected_order]
    selected_scores = {name: scores[selected_order][name] for name in _METRIC_FIELDS}
    # selection.json is outcome metadata: readers may use it only together with
    # matching execution settings and the complete candidate score table.
    write_json_atomic(directory / "selection.json", {
        "schema_version": 1, "run_id": run_id, "completed_at": _utc_now(),
        "candidate_id": selected["candidate_id"], "parameters": selected["parameters"],
        "selection_rule": dict(_SELECTION_RULE), "scores": selected_scores,
    })
    logger.info("Tuning completed | run_id=%s | selected_candidate=%s", run_id, selected["candidate_id"])
    return {
        "run_id": run_id, "run_directory": directory, "candidate_scores": score_table,
        "selected_candidate_id": selected["candidate_id"],
        "selected_parameters": dict(selected["parameters"]),
        "feature_config": feature_config, "source_versions": sources,
    }


def run_evaluation(
    *,
    project_root: Path,
    validation_directory: str | Path,
    model_runs_directory: str | Path,
    tuning_run_id: str,
    first_origin: str | pd.Timestamp,
    last_origin: str | pd.Timestamp,
) -> dict[str, object]:
    """Evaluate an explicitly selected tuning result against previous-day prices.

    Inherit its exact 2022-2023 sources and settings; capture current 2024 sources
    once. Expand first_origin..last_origin inclusively within 2024. Each origin
    fits a fresh model on actual history. Compare only whole days with all 288
    actual and baseline prices, while retaining all requested prediction rows.

    Return run_id/run_directory, tuning_run_id, comparison_status,
    predictions_path, daily_metrics, overall_metrics and source_versions.
    No eligible comparison days is a normal result with null errors. Other
    failures propagate, preserving files and omitting a premature final summary.
    No config reads, handler setup or final-2025 evaluation occurs here.
    """
    # 1. Validate the chosen experiment before fitting or creating an evaluation
    # directory. A run ID resolves only beneath the configured tuning root.
    root = Path(project_root).resolve()
    validation = _model_directory(validation_directory, root, "validation_directory")
    run_root = _model_directory(model_runs_directory, root, "model_runs_directory")
    tuning_run_id = _model_run_id(tuning_run_id)
    first = _market_midnight(first_origin, "first_origin").tz_convert(NEM_TIME)
    last = _market_midnight(last_origin, "last_origin").tz_convert(NEM_TIME)
    if first.year != 2024 or last.year != 2024 or first > last:
        raise ValueError("Evaluation origins must be an increasing inclusive range within 2024.")
    dates = tuple(pd.date_range(first, last, freq="D"))
    tuning, selection, config = _read_tuning_selection(
        run_root / "tuning" / tuning_run_id, project_root=root
    )
    region = tuning["region"]
    start = _market_midnight(tuning["fitting_start"], "fitting_start").tz_convert(NEM_TIME)
    historical_validation = _model_directory(tuning["validation_directory"], root, "tuning validation_directory")

    # 2. Read inherited files directly. New current references for those months
    # cannot substitute another history associated with the chosen parameters.
    run_id, directory = _new_model_run(run_root, "evaluation_2024")
    logger.info("Evaluation started | run_id=%s | tuning_run_id=%s", run_id, tuning_run_id)
    selected = _checked_source_records(
        tuning["source_versions"], years=(2022, 2023), region=region,
        validation_directory=historical_validation, project_root=root,
    )
    for record in selected:
        _check_recorded_provenance(record, region=region, validation_directory=historical_validation)
    history, historical_sources = _read_selected_datasets(
        selected, region=region, project_root=root, validation_directory=historical_validation
    )
    current, current_sources = load_current_validated_datasets(
        validation, _year_months(2024), region, project_root=root
    )
    sources = sorted(historical_sources + current_sources, key=lambda record: record["partition_id"])
    observations = prepare_model_observations(pd.concat([history, current], ignore_index=True))
    reference = {"run_id": tuning_run_id, "candidate_id": selection["candidate_id"]}
    settings = _execution_settings(
        run_id=run_id, stage="evaluation_2024", label=tuning["label"], region=region,
        validation_directory=validation, project_root=root, fitting_start=start,
        origins=dates, origin_rule="daily_2024", feature_config=config, source_versions=sources,
    )
    settings.update(
        tuning_reference=reference, parameters=selection["parameters"],
        baseline="previous_day", comparison_policy="complete_days",
    )
    _write_execution_metadata(directory / "settings.json", settings)

    # 3. Reuse the actual-history fitting/forecast engine, then apply the stricter
    # complete-day comparison. Engine available-interval metrics are not the
    # production comparison and must not be published under those labels.
    replay = run_walk_forward(
        observations, dates, fitting_start=start, feature_config=config,
        model_params=selection["parameters"], retain_details=False, verbose=True,
    )
    predictions, daily, comparison = _complete_day_comparison(
        _checked_predictions(replay, dates, region), observations
    )

    # 4. Publish inspectable evidence before its final comparison summary.
    # A later write failure leaves earlier files intact; there is no rollback.
    predictions_path = directory / "predictions.parquet"
    _write_predictions(predictions_path, predictions)
    _write_csv_artifact(directory / "daily-metrics.csv", daily)
    _write_diagnostics(directory, replay)
    overall = {
        "schema_version": 1, "run_id": run_id, "completed_at": _utc_now(),
        "tuning_reference": reference, **comparison,
    }
    write_json_atomic(directory / "overall-metrics.json", overall)
    logger.info("Evaluation completed | run_id=%s | comparison_status=%s", run_id, comparison["comparison_status"])
    return {
        "run_id": run_id, "run_directory": directory, "tuning_run_id": tuning_run_id,
        "comparison_status": comparison["comparison_status"],
        "predictions_path": predictions_path, "daily_metrics": daily,
        "overall_metrics": overall, "source_versions": sources,
    }


def _metadata_path(value: object, project_root: Path) -> Path:
    """Interpret a recorded path lexically, without stat/read calls on its target."""
    reference = _model_text(value, "recorded path")
    if "\\" in reference:
        raise ValueError("Recorded paths must use forward slashes.")
    path = Path(reference)
    return Path(os.path.normpath(str(path if path.is_absolute() else project_root / path)))


def _check_source_metadata(
    records: object, *, years: tuple[int, ...], region: str, project_root: Path,
    validation_directory: Path | None = None,
) -> None:
    """Check recorded identities/layouts without checking source-file retention.

    Evaluation history can belong to a different validation root from its 2024
    sources. Check every suffix and, where the producing root is known, the full
    recorded path. This is metadata validation, not publication rediscovery.
    """
    expected = sorted(f"{month}-{region}" for month in _year_months(*years))
    if not isinstance(records, list) or len(records) != len(expected):
        raise ValueError("source_versions must include each required partition exactly once.")
    partitions = []
    for record in records:
        record = _model_mapping(record, "source record")
        if set(record) != {"partition_id", "version", "dataset_path"}:
            raise ValueError("Source record fields disagree with the schema.")
        partition = _model_text(record["partition_id"], "partition_id")
        version = _model_text(record["version"], "version")
        if partition not in expected or not re.fullmatch(r"[A-Za-z0-9_-]+", version):
            raise ValueError("Source partition/version contradicts run identity.")
        path = _metadata_path(record["dataset_path"], project_root)
        suffix = ("datasets", partition, "versions", version, "dataset.parquet")
        if path.parts[-5:] != suffix:
            raise ValueError("Recorded dataset path contradicts partition/version layout.")
        if validation_directory is not None and path != validation_directory.joinpath(*suffix):
            raise ValueError("Recorded dataset path contradicts the validation root.")
        partitions.append(partition)
    if partitions != expected:
        raise ValueError("Source records must be sorted and contain unique required partitions.")


def _read_evaluation_settings(directory: Path, *, project_root: Path) -> dict[str, object]:
    """Check self-contained evaluation intent without requiring a parent run or data."""
    # 1. Establish the stage, clocks and operating-day population independently
    # of a final summary, so valid unfinished evaluations can still be listed.
    settings = _read_model_json(directory / "settings.json")
    _require_fields(settings, (
        "run_id", "stage", "created_at", "label", "region", "validation_directory",
        "fitting_start", "origin_rule", "origins", "task", "feature_config",
        "predictor_columns", "source_versions", "tuning_reference", "parameters",
        "baseline", "comparison_policy",
    ), "evaluation settings")
    if settings["run_id"] != _model_run_id(directory.name) or settings["stage"] != "evaluation_2024":
        raise ValueError("Evaluation settings contradict their stage/run directory.")
    _utc_metadata(settings["created_at"], "settings.created_at")
    if settings["label"] is not None:
        _model_text(settings["label"], "settings.label")
    validate_ingestion_inputs(_year_months(2024), settings["region"])
    origins = settings["origins"]
    if not isinstance(origins, list) or not origins:
        raise ValueError("Evaluation origins must be an expanded nonempty array.")
    dates = tuple(_market_midnight(value, "evaluation origin") for value in origins)
    if any(date.year != 2024 for date in dates) or any(
        right - left != pd.Timedelta(days=1) for left, right in zip(dates, dates[1:])
    ):
        raise ValueError("Evaluation origins must be consecutive UTC+10 midnights within 2024.")
    if _market_midnight(settings["fitting_start"], "fitting_start") >= dates[0]:
        raise ValueError("Evaluation fitting_start must precede its first origin.")
    if settings["origin_rule"] != "daily_2024" or _json_signature(settings["task"]) != _json_signature(_TASK):
        raise ValueError("Unsupported evaluation origin rule/task.")
    # 2. Validate the recorded feature/parameter contract without fitting or
    # requiring the parent tuning run to remain available on disk.
    feature_values = _model_mapping(settings["feature_config"], "feature_config")
    if set(feature_values) != {field.name for field in fields(FeatureConfig)}:
        raise ValueError("Evaluation feature_config must contain all resolved fields.")
    config = feature_config_from_mapping(feature_values)
    if settings["predictor_columns"] != list(config.predictor_columns()):
        raise ValueError("Evaluation predictor columns contradict feature_config.")
    parameters = _resolved_parameters(settings["parameters"])
    if _json_signature(parameters) != _json_signature(settings["parameters"]):
        raise ValueError("Evaluation parameters are not fully resolved.")
    reference = _model_mapping(settings["tuning_reference"], "tuning_reference")
    if set(reference) != {"run_id", "candidate_id"}:
        raise ValueError("Invalid evaluation tuning_reference fields.")
    _model_run_id(reference["run_id"])
    if not re.fullmatch(r"0|[1-9][0-9]*", _model_text(reference["candidate_id"], "candidate_id")):
        raise ValueError("Invalid evaluation candidate_id.")
    if settings["baseline"] != "previous_day" or settings["comparison_policy"] != "complete_days":
        raise ValueError("Unsupported evaluation baseline/comparison policy.")
    # 3. Check source identity from recorded paths only. No retained publication,
    # source manifest or historical payload is opened during listing.
    validation = _metadata_path(settings["validation_directory"], project_root)
    _check_source_metadata(
        settings["source_versions"], years=(2022, 2023, 2024), region=settings["region"],
        project_root=project_root,
    )
    # The additional year uses this evaluation's configured source root. Earlier
    # paths remain inherited and need not belong to that same root.
    _check_source_metadata(
        settings["source_versions"][-12:], years=(2024,), region=settings["region"],
        project_root=project_root, validation_directory=validation,
    )
    return settings


def _read_evaluation_summary(directory: Path, settings: dict[str, object]) -> dict[str, object]:
    """Validate a final comparison using small records, not prediction tables."""
    # 1. A final summary must belong to this exact execution and tuning choice.
    summary = _read_model_json(directory / "overall-metrics.json")
    expected = {
        "schema_version", "run_id", "completed_at", "tuning_reference", "comparison_status",
        "n_origins_requested", "n_origins_eligible", "n_origins_excluded", "coverage", "model", "baseline",
    }
    if set(summary) != expected or summary["run_id"] != settings["run_id"]:
        raise ValueError("Evaluation final-summary fields/identity contradict settings.")
    _utc_metadata(summary["completed_at"], "summary.completed_at")
    if _json_signature(summary["tuning_reference"]) != _json_signature(settings["tuning_reference"]):
        raise ValueError("Evaluation summary points to a different tuning selection.")
    # 2. Complete-day eligibility determines scored coverage for both methods.
    # In particular, zero eligible days permits null errors, never zero errors.
    for name in ("n_origins_requested", "n_origins_eligible", "n_origins_excluded"):
        if type(summary[name]) is not int or summary[name] < 0:
            raise ValueError(f"Invalid {name} in evaluation summary.")
    requested, eligible, excluded = (summary[name] for name in (
        "n_origins_requested", "n_origins_eligible", "n_origins_excluded"
    ))
    if requested != len(settings["origins"]) or eligible + excluded != requested:
        raise ValueError("Evaluation origin counts contradict settings/each other.")
    status = "scored" if eligible else "no_eligible_days"
    if summary["comparison_status"] != status:
        raise ValueError("Evaluation comparison status contradicts eligible-day count.")
    # 3. Reconcile scores and missing-input counts with that same population;
    # their aggregate consistency can be checked without opening predictions.
    coverage = _model_mapping(summary["coverage"], "evaluation coverage")
    if set(coverage) != {*_COVERAGE_FIELDS, "n_missing_baseline_inputs"}:
        raise ValueError("Invalid evaluation coverage fields.")
    if coverage["n_predictions"] != requested * 288 or coverage["n_scored"] != eligible * 288:
        raise ValueError("Evaluation coverage contradicts complete-day comparison.")
    missing_baseline = coverage["n_missing_baseline_inputs"]
    if type(missing_baseline) is not int or not 0 <= missing_baseline <= excluded * 288:
        raise ValueError("Missing baseline count contradicts excluded-day coverage.")
    for method in ("model", "baseline"):
        scores = _model_mapping(summary[method], f"{method} scores")
        if set(scores) != set(_SCORE_FIELDS):
            raise ValueError(f"Invalid {method} score fields.")
        _metric_record({**coverage, **scores})
    missing_actual = coverage["n_unavailable_actual_rows"] + coverage["n_null_actual_rrp"]
    if not excluded <= missing_actual + missing_baseline or missing_actual > excluded * 288:
        raise ValueError("Missing-input counts cannot explain evaluation exclusions.")
    return summary


def _metadata_present(path: Path) -> bool:
    """Distinguish absent metadata from access errors, which must stay visible."""
    try:
        path.stat()
    except FileNotFoundError:
        return False
    return True


def _listing_row(directory: Path, stage: str) -> dict[str, object]:
    """Create a consistent missing-value shape before interpreting run metadata."""
    common = {"run_id": directory.name, "created_at": None, "label": None,
              "status": "incomplete", "n_scored": None, "n_predictions": None, "error": None}
    if stage == "tuning":
        return {**common, "selected_candidate_id": None, "mae": None, "rmse": None,
                "evaluation_run_ids": []}
    return {**common, "tuning_run_id": None, "candidate_id": None,
            "model_mae": None, "model_rmse": None, "baseline_mae": None, "baseline_rmse": None,
            "n_origins_eligible": None, "n_origins_requested": None}


def _summarize_run(directory: Path, stage: str, project_root: Path) -> dict[str, object]:
    """Classify one run, isolating expected metadata failures from other rows.

    Missing completion metadata means unfinished work, not execution failure.
    Present but contradictory metadata is invalid. Never infer completion from
    log names or require detailed artifacts merely to summarize a run.
    """
    row = _listing_row(directory, stage)
    try:
        # 1. An empty directory is incomplete; orphan completion metadata cannot
        # authorize a selection/comparison without its execution settings.
        _model_run_id(directory.name)
        has_settings = _metadata_present(directory / "settings.json")
        completion = "selection.json" if stage == "tuning" else "overall-metrics.json"
        has_completion = _metadata_present(directory / completion)
        has_scores = stage == "tuning" and _metadata_present(directory / "candidate-scores.csv")
        if not has_settings:
            if has_completion or has_scores:
                raise ValueError("Completion/score metadata has no execution settings.")
            return row

        # 2. Validate intent even for unfinished runs. Keep null outcome fields
        # rather than pretending an unselected candidate or unscored run won.
        if stage == "tuning":
            settings, _, dates = _read_tuning_settings(
                directory, project_root=project_root, metadata_only=True
            )
        else:
            settings = _read_evaluation_settings(directory, project_root=project_root)
        row.update(created_at=settings["created_at"], label=settings["label"],
                   n_predictions=len(settings["origins"]) * 288)
        if stage == "tuning":
            scores = None
            if has_scores:
                scores = _read_candidate_scores(directory, settings, dates, require_scored=has_completion)
            if has_completion:
                if scores is None:
                    raise ValueError("Selection has no candidate score table.")
                selection = _read_selection_record(directory, settings, scores)
                row.update(status="selection_available", selected_candidate_id=selection["candidate_id"],
                           mae=selection["scores"]["mae"], rmse=selection["scores"]["rmse"],
                           n_scored=selection["scores"]["n_scored"])
        else:
            row.update(tuning_run_id=settings["tuning_reference"]["run_id"],
                       candidate_id=settings["tuning_reference"]["candidate_id"],
                       n_origins_requested=len(settings["origins"]))
            if has_completion:
                summary = _read_evaluation_summary(directory, settings)
                row.update(status=summary["comparison_status"], n_scored=summary["coverage"]["n_scored"],
                           n_origins_eligible=summary["n_origins_eligible"],
                           model_mae=summary["model"]["mae"], model_rmse=summary["model"]["rmse"],
                           baseline_mae=summary["baseline"]["mae"], baseline_rmse=summary["baseline"]["rmse"])
    except (OSError, UnicodeError, TypeError, ValueError) as error:
        # 3. Expected file/schema failures belong to this row. Unexpected errors
        # such as a programming bug or interruption still propagate normally.
        row["status"] = "invalid"
        notes = " ".join(getattr(error, "__notes__", []))
        row["error"] = f"{type(error).__name__}: {error}" + (f" {notes}" if notes else "")
    return row


def _listing_sort_key(row: dict[str, object]) -> tuple[bool, float, str]:
    """Order known creation instants newest first, then unknown rows by ID."""
    stamp = row["created_at"]
    return (stamp is None, -datetime.fromisoformat(stamp).timestamp() if stamp else 0., row["run_id"])


def list_model_runs(
    model_runs_directory: str | Path, *, project_root: Path,
) -> dict[str, list[dict[str, object]]]:
    """Summarize tuning and 2024 evaluation metadata without printing/writing.

    Return tuning/evaluation_2024 row lists with statuses, optional scores and
    diagnostic errors. Unavailable values are None; IDs are never abbreviated.
    Missing stage directories mean no runs. Invalid individual records remain
    visible; failures enumerating a stage and unexpected errors propagate.

    Read only settings, selection, candidate-score and final-summary files.
    Do not inspect source retention, datasets, predictions, diagnostics or logs,
    select a tuning run, configure logging or execute modelling. Existing root
    logging, caller settings and filesystem contents remain unchanged.
    """
    # 1. Discover immediate run directories only. Never glob into detailed
    # candidate output or the reserved final_2025 stage.
    root = Path(project_root).resolve()
    directory = _model_directory(model_runs_directory, root, "model_runs_directory")
    result = {}
    for stage in ("tuning", "evaluation_2024"):
        stage_directory = directory / stage
        try:
            entries = list(stage_directory.iterdir())
        except FileNotFoundError:
            entries = []
        except OSError as error:
            error.add_note(f"While listing model run stage {stage_directory}.")
            raise
        result[stage] = [
            _summarize_run(entry, stage, root)
            for entry in sorted(entries) if entry.is_dir()
        ]

    # 2. Link by recorded tuning ID, not labels, timestamps or directory guesses.
    # Evaluations remain visible even if their parent tuning run is unavailable.
    tuning_by_id = {row["run_id"]: row for row in result["tuning"]}
    for evaluation in result["evaluation_2024"]:
        parent = tuning_by_id.get(evaluation["tuning_run_id"])
        if parent is not None:
            parent["evaluation_run_ids"].append(evaluation["run_id"])
    for row in result["tuning"]:
        row["evaluation_run_ids"].sort()

    # 3. Sort independently of physical directory order. Return records rather
    # than formatted strings so display rounding cannot change stored scores.
    for rows in result.values():
        rows.sort(key=_listing_sort_key)
    return result
