"""Replay frozen daily battery decisions using origin-safe price forecasts.

The module reads sources only on explicit loading calls and saves run artifacts
only when requested. Imports never read config, configure logging or run a backtest.
Forecast fitting belongs to model_development.run_walk_forward; trading uses
only forecasts until actions have been frozen. All monetary values are AUD.
"""

from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
import logging
from math import isclose, isfinite
from numbers import Real
from pathlib import Path
from time import perf_counter

import numpy as np
import pandas as pd

from src import model_development as modelling
from src.utils.file_utils import write_bytes_atomic, write_json_atomic


logger = logging.getLogger(__name__)
_FIVE_MINUTES = pd.Timedelta(minutes=5)
_DAY = pd.Timedelta(days=1)
_STRATEGIES = ("hgb", "baseline", "heuristic")
_WINDOWS = ("charge_start", "charge_end", "discharge_start", "discharge_end")
_PREDICTED = ("predicted_charge_cost_aud", "predicted_revenue_aud", "predicted_margin_aud")
_REALISED = ("realised_charge_cost_aud", "realised_revenue_aud", "realised_margin_aud")
_COMPARISON_COLUMNS = (
    "origin", "hgb_margin_aud", "baseline_margin_aud", "heuristic_margin_aud",
    "hgb_minus_baseline_aud", "hgb_minus_heuristic_aud",
)


@dataclass(frozen=True)
class BatteryConfig:
    """Accepted battery defaults; MW limits are measured at the grid connection."""

    capacity_mwh: float = 2.0
    max_charge_power_mw: float = 1.0
    max_discharge_power_mw: float = 1.0
    charge_efficiency: float = 0.95
    discharge_efficiency: float = 0.95
    wear_cost_per_mwh: float = 10.0  # Per MWh delivered, not per MWh drawn.


@dataclass(frozen=True)
class TradingPolicy:
    """Block hours, start alignment and a non-forecast fixed-time comparator."""

    charge_durations: tuple[float, ...] = (1.0, 2.0, 3.0)
    discharge_duration: float = 2.0
    start_step_minutes: int = 60
    heuristic_charge_start_hour: int = 2
    heuristic_charge_duration: float = 2.0
    heuristic_discharge_start_hour: int = 18


def _finite_number(value: object, name: str) -> float:
    """Reject booleans/text/infinities rather than silently coercing settings."""
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, Real) or not isfinite(value):
        raise ValueError(f"{name} must be a finite number, not a boolean.")
    return float(value)


def _midnight(value: str | pd.Timestamp) -> pd.Timestamp:
    """Use the engine's UTC+10 midnight contract and canonicalize its timezone."""
    return modelling._market_midnight(value, "origin").tz_convert(modelling.NEM_TIME)


def _origins(values: Sequence[str | pd.Timestamp]) -> tuple[pd.Timestamp, ...]:
    """Materialize distinct increasing origins without modifying the caller."""
    if isinstance(values, (str, bytes)) or not isinstance(values, Sequence) or not len(values):
        raise ValueError("origins must be a nonempty sequence of UTC+10 midnights.")
    dates = tuple(_midnight(value) for value in values)
    if any(right <= left for left, right in zip(dates, dates[1:])):
        raise ValueError("origins must be distinct and increasing.")
    return dates


def resolve_backtest_origins(
    first_origin: str | pd.Timestamp, last_origin: str | pd.Timestamp,
) -> tuple[pd.Timestamp, ...]:
    """Expand inclusive daily UTC+10 midnight bounds within 2025, without I/O.

    Equal bounds select one smoke-test day. Reject reversed, naive, non-midnight
    or out-of-year bounds before constructing the range; never clip them silently.
    """
    # 1. Apply the same information clock used by fitting and trading.
    first, last = _midnight(first_origin), _midnight(last_origin)
    if first.year != 2025 or last.year != 2025 or first > last:
        raise ValueError("Backtest origin bounds must be increasing midnights within 2025.")
    # 2. An inclusive range makes first == last exactly one operating day.
    return tuple(pd.date_range(first, last, freq="D"))


def _validate_battery(battery: BatteryConfig) -> None:
    """Check physical limits independently of the scheduling and scoring loops."""
    if not isinstance(battery, BatteryConfig):
        raise TypeError("battery must be a BatteryConfig.")
    for name, value in asdict(battery).items():
        _finite_number(value, f"battery.{name}")
    for name in ("capacity_mwh", "max_charge_power_mw", "max_discharge_power_mw"):
        if getattr(battery, name) <= 0:
            raise ValueError(f"battery.{name} must be positive.")
    for name in ("charge_efficiency", "discharge_efficiency"):
        if not 0 < getattr(battery, name) <= 1:
            raise ValueError(f"battery.{name} must be in (0, 1].")
    if battery.wear_cost_per_mwh < 0:
        raise ValueError("Wear cost must be nonnegative.")


def _duration_steps(value: float) -> int:
    """Express positive block hours as whole five-minute intervals."""
    hours = _finite_number(value, "duration")
    if not 0 < hours <= 24 or not isclose(hours * 12, round(hours * 12), abs_tol=1e-9, rel_tol=0):
        raise ValueError("Durations must be in (0, 24] hours and align to five minutes.")
    return round(hours * 12)


def validate_backtest_inputs(
    origins: Sequence[str | pd.Timestamp], battery: BatteryConfig, policy: TradingPolicy,
) -> None:
    """Validate origins and configurable battery/policy records without I/O.

    Defaults implement the accepted final policy. Lower-level helpers also accept
    other valid settings for explicit synthetic or development experiments.
    """
    # 1. Establish the information clock and physical assumptions before work.
    _origins(origins)
    _validate_battery(battery)
    if not isinstance(policy, TradingPolicy):
        raise TypeError("policy must be a TradingPolicy.")

    # 2. Require distinct duration choices and a shared permitted start grid.
    if not isinstance(policy.charge_durations, tuple) or not policy.charge_durations:
        raise ValueError("charge_durations must be a nonempty tuple of hours.")
    steps = [_duration_steps(duration) for duration in policy.charge_durations]
    _duration_steps(policy.discharge_duration)
    if len(set(steps)) != len(steps):
        raise ValueError("Charging duration choices must be distinct.")
    step = policy.start_step_minutes
    if type(step) is not int or not 0 < step <= 1440 or step % 5:
        raise ValueError("start_step_minutes must be a positive multiple of five, at most 1440.")

    # 3. The heuristic must obey the same feasible durations and day boundaries.
    for hour in (policy.heuristic_charge_start_hour, policy.heuristic_discharge_start_hour):
        if type(hour) is not int or not 0 <= hour <= 23 or hour * 60 % step:
            raise ValueError("Heuristic start hours must follow the permitted start grid.")
    _duration_steps(policy.heuristic_charge_duration)
    if policy.heuristic_charge_duration not in policy.charge_durations:
        raise ValueError("The heuristic charging duration must be an allowed choice.")
    if (
        policy.heuristic_charge_start_hour * 12 + _duration_steps(policy.heuristic_charge_duration)
        > policy.heuristic_discharge_start_hour * 12
        or policy.heuristic_discharge_start_hour * 12 + _duration_steps(policy.discharge_duration) > 288
    ):
        raise ValueError("Heuristic blocks must be ordered, nonoverlapping and within the day.")


def compute_feasible_energy(
    battery: BatteryConfig, charge_duration: float, discharge_duration: float,
) -> float:
    """Return maximum grid-input MWh for an empty-to-empty constant-power cycle."""
    _validate_battery(battery)
    _duration_steps(charge_duration)
    _duration_steps(discharge_duration)
    # 1. Express every bound as original grid input E, including discharge losses.
    energy = min(
        battery.capacity_mwh / battery.charge_efficiency,
        battery.max_charge_power_mw * charge_duration,
        battery.max_discharge_power_mw * discharge_duration
        / (battery.charge_efficiency * battery.discharge_efficiency),
    )
    # 2. Very small efficiencies/extreme settings must not create invalid quantities.
    if not isfinite(energy) or energy <= 0:
        raise ValueError("Computed grid input must be finite and positive.")
    return float(energy)


def _checked_prices(
    table: pd.DataFrame, column: str, origin: pd.Timestamp | None = None,
) -> pd.Series:
    """Validate a narrow price table and return an independent timestamp lookup.

    Absent rows, nulls and nonfinite prices remain visible for later availability
    decisions. Duplicate, naive, off-grid and (when requested) out-of-day keys fail.
    """
    if not isinstance(table, pd.DataFrame) or not table.columns.is_unique:
        raise ValueError("Prices must be a DataFrame with unique columns.")
    if set(table.columns) != {"settlement_date", column}:
        raise ValueError(f"Pass only settlement_date and {column}.")
    endings = []
    for value in table["settlement_date"]:
        stamp = pd.Timestamp(value)
        if pd.isna(stamp) or stamp.tzinfo is None:
            raise ValueError("Settlement endings must be non-null and timezone-aware.")
        stamp = stamp.tz_convert(modelling.NEM_TIME)
        if stamp.minute % 5 or stamp.second or stamp.microsecond or stamp.nanosecond:
            raise ValueError("Settlement endings must align to the five-minute grid.")
        if origin is not None and not origin < stamp <= origin + _DAY:
            raise ValueError("Settlement endings lie outside the requested operating day.")
        endings.append(stamp)
    index = pd.DatetimeIndex(endings, tz=modelling.NEM_TIME, name="settlement_date")
    if not index.is_unique:
        raise ValueError("Settlement endings must be unique.")
    for value in table[column].dropna():
        if isinstance(value, (bool, np.bool_)) or not isinstance(value, Real):
            raise ValueError("Prices must be numeric values or nulls.")
    return pd.Series(
        table[column].to_numpy(dtype=float, na_value=np.nan), index=index, name=column,
    )


def validate_schedule_inputs(
    forecast_prices: pd.DataFrame | None, origin: str | pd.Timestamp,
    battery: BatteryConfig, policy: TradingPolicy, feasible_energy: dict[float, float],
) -> pd.Series | None:
    """Validate schedule assumptions; return checked forecasts, or None for heuristic."""
    validate_backtest_inputs((origin,), battery, policy)
    if not isinstance(feasible_energy, dict) or set(feasible_energy) != set(policy.charge_durations):
        raise ValueError("feasible_energy must cover exactly the charging duration choices.")
    for duration, value in feasible_energy.items():
        energy = _finite_number(value, "feasible grid input")
        expected = compute_feasible_energy(battery, duration, policy.discharge_duration)
        if energy <= 0 or not isclose(energy, expected, rel_tol=1e-12, abs_tol=1e-9):
            raise ValueError("Supplied grid input disagrees with the maximum feasible quantity.")
    if forecast_prices is None:
        return None
    return _checked_prices(forecast_prices, "forecast_rrp", _midnight(origin))


def get_predictions(
    prediction_dataset: pd.DataFrame, origin: str | pd.Timestamp,
) -> dict[str, pd.DataFrame]:
    """Extract only HGB/baseline forecasts at an origin, without consulting actuals.

    The supplied combined table is for one region and contains forecast_origin,
    settlement_date, predicted_rrp and baseline_rrp. Never filter by is_scored.
    """
    day = prediction_dataset.loc[prediction_dataset["forecast_origin"].eq(_midnight(origin))]
    return {
        strategy: day[["settlement_date", column]].rename(columns={column: "forecast_rrp"}).copy()
        for strategy, column in (("hgb", "predicted_rrp"), ("baseline", "baseline_rrp"))
    }


def _empty_schedule(origin: pd.Timestamp, decision: str, explanation: str | None) -> dict[str, object]:
    """Give every decision the same fields while preserving unknown versus zero."""
    numeric = 0.0 if decision == "idle" else None
    return {
        "origin": origin, "trading_decision": decision,
        "trading_decision_explanation": explanation,
        **dict.fromkeys(_WINDOWS),
        **dict.fromkeys(("grid_input_mwh", "grid_output_mwh", "wear_cost_aud", *_PREDICTED), numeric),
    }


def select_schedule(
    forecast_prices: pd.DataFrame, origin: str | pd.Timestamp,
    policy: TradingPolicy, feasible_energy: dict[float, float], *, battery: BatteryConfig,
) -> dict[str, object]:
    """Choose a positive-margin pair using finite forecasts within its blocks only.

    Missing forecasts outside a candidate's blocks do not exclude it. If no pair
    can be assessed, report unavailable; if assessed pairs are unprofitable, idle.
    Exact ties use earliest charge, earliest discharge, then shortest charge.
    """
    # 1. Align ending labels without filling prices or discarding missing slots.
    checked = validate_schedule_inputs(forecast_prices, origin, battery, policy, feasible_energy)
    origin = _midnight(origin)
    endings = pd.date_range(origin + _FIVE_MINUTES, periods=288, freq="5min")
    prices = checked.reindex(endings).to_numpy(dtype=float, na_value=np.nan)
    start_step = policy.start_step_minutes // 5
    discharge_slots = _duration_steps(policy.discharge_duration)
    best, best_key = None, None

    # 2. Enumerate all permitted block pairs. Quantities depend on duration,
    #    not on the chosen clock times. A missing block cannot be shortened.
    for duration in policy.charge_durations:
        charge_slots = _duration_steps(duration)
        energy = feasible_energy[duration]
        delivered = energy * battery.charge_efficiency * battery.discharge_efficiency
        wear = battery.wear_cost_per_mwh * delivered
        for charge_start in range(0, 288 - charge_slots + 1, start_step):
            charge_end = charge_start + charge_slots
            charge_prices = prices[charge_start:charge_end]
            if not np.isfinite(charge_prices).all():
                continue
            cost = energy * float(charge_prices.mean())
            for discharge_start in range(0, 288 - discharge_slots + 1, start_step):
                if discharge_start < charge_end:
                    continue
                discharge_end = discharge_start + discharge_slots
                discharge_prices = prices[discharge_start:discharge_end]
                if not np.isfinite(discharge_prices).all():
                    continue
                revenue = delivered * float(discharge_prices.mean())
                margin = revenue - cost - wear
                if not all(isfinite(value) for value in (cost, revenue, wear, margin)):
                    raise ValueError("Predicted accounting must remain finite.")

                # 3. Rank TOTAL dollars without rounding: different durations can
                #    move different quantities. No actual outcomes enter this key.
                key = (-margin, charge_start, discharge_start, charge_slots)
                if best_key is None or key < best_key:
                    best_key = key
                    best = _empty_schedule(origin, "trade", None)
                    best.update(
                        charge_start=origin + charge_start * _FIVE_MINUTES,
                        charge_end=origin + charge_end * _FIVE_MINUTES,
                        discharge_start=origin + discharge_start * _FIVE_MINUTES,
                        discharge_end=origin + discharge_end * _FIVE_MINUTES,
                        grid_input_mwh=float(energy), grid_output_mwh=float(delivered),
                        wear_cost_aud=float(wear), predicted_charge_cost_aud=float(cost),
                        predicted_revenue_aud=float(revenue), predicted_margin_aud=float(margin),
                    )

    # 4. Distinguish a known unprofitable opportunity from unavailable forecasts.
    if best is None:
        return _empty_schedule(origin, "unavailable", (
            "Cannot select a schedule because no permitted pair has finite forecast "
            "prices throughout both charging and discharging windows."
        ))
    if best["predicted_margin_aud"] <= 0:
        return _empty_schedule(origin, "idle", "No assessable pair has a positive predicted margin.")
    return best


def select_fixed_schedule(
    origin: str | pd.Timestamp, policy: TradingPolicy, feasible_energy: dict[float, float],
    *, battery: BatteryConfig,
) -> dict[str, object]:
    """Freeze the non-forecast heuristic, with no predicted-profit idle filter."""
    validate_schedule_inputs(None, origin, battery, policy, feasible_energy)
    origin = _midnight(origin)
    # 1. Predetermined windows obey the same policy and physical constraints.
    charge_start = origin + pd.Timedelta(hours=policy.heuristic_charge_start_hour)
    discharge_start = origin + pd.Timedelta(hours=policy.heuristic_discharge_start_hour)
    energy = feasible_energy[policy.heuristic_charge_duration]
    delivered = energy * battery.charge_efficiency * battery.discharge_efficiency
    # 2. Forecast financial fields remain unknown because this strategy uses none.
    schedule = _empty_schedule(origin, "trade", None)
    schedule.update(
        charge_start=charge_start,
        charge_end=charge_start + _duration_steps(policy.heuristic_charge_duration) * _FIVE_MINUTES,
        discharge_start=discharge_start,
        discharge_end=discharge_start + _duration_steps(policy.discharge_duration) * _FIVE_MINUTES,
        grid_input_mwh=float(energy), grid_output_mwh=float(delivered),
        wear_cost_aud=float(battery.wear_cost_per_mwh * delivered),
    )
    return schedule


def get_actual_prices(
    observed_dataset: pd.DataFrame, origin: str | pd.Timestamp,
) -> pd.DataFrame:
    """Extract actuals with origin < settlement_date <= next midnight, keeping nulls.

    Receive one region's prepared observation table, not a filtered fitting table.
    Leave absent rows absent; scoring checks the required ending labels later.
    """
    origin = _midnight(origin)
    in_day = observed_dataset["settlement_date"].gt(origin) & observed_dataset["settlement_date"].le(origin + _DAY)
    return (
        observed_dataset.loc[in_day, ["settlement_date", "rrp"]]
        .rename(columns={"rrp": "actual_rrp"}).sort_values("settlement_date")
        .reset_index(drop=True).copy()
    )


def validate_scoring_inputs(
    schedule: Mapping[str, object], actual_prices: pd.DataFrame, *, battery: BatteryConfig,
) -> pd.Series:
    """Check frozen actions and actual keys separately from financial calculation."""
    # 1. Unknown decisions cannot be interpreted as idle or a successful trade.
    _validate_battery(battery)
    if not isinstance(schedule, Mapping) or schedule.get("trading_decision") not in {"trade", "idle", "unavailable"}:
        raise ValueError("Unknown trading decision.")
    origin = _midnight(schedule["origin"])
    actuals = _checked_prices(actual_prices, "actual_rrp", origin)
    if schedule["trading_decision"] != "trade":
        return actuals

    # 2. A supplied trade must be an ordered, empty-to-empty feasible cycle.
    windows = []
    for name in _WINDOWS:
        stamp = pd.Timestamp(schedule[name])
        if pd.isna(stamp) or stamp.tzinfo is None:
            raise ValueError("Frozen window boundaries must be aware and non-null.")
        stamp = stamp.tz_convert(modelling.NEM_TIME)
        if stamp.minute % 5 or stamp.second or stamp.microsecond or stamp.nanosecond:
            raise ValueError("Frozen windows must follow the five-minute grid.")
        windows.append(stamp)
    charge_start, charge_end, discharge_start, discharge_end = windows
    if not origin <= charge_start < charge_end <= discharge_start < discharge_end <= origin + _DAY:
        raise ValueError("Frozen blocks must be ordered and within the operating day.")
    energy = _finite_number(schedule["grid_input_mwh"], "grid input")
    delivered = _finite_number(schedule["grid_output_mwh"], "grid output")
    charge_hours = (charge_end - charge_start) / pd.Timedelta(hours=1)
    discharge_hours = (discharge_end - discharge_start) / pd.Timedelta(hours=1)
    maximum = compute_feasible_energy(battery, charge_hours, discharge_hours)
    if energy <= 0 or delivered <= 0 or energy > maximum + 1e-9 or not isclose(
        delivered, energy * battery.charge_efficiency * battery.discharge_efficiency,
        rel_tol=1e-12, abs_tol=1e-9,
    ):
        raise ValueError("Frozen energy quantities contradict battery limits or efficiencies.")
    wear = _finite_number(schedule["wear_cost_aud"], "frozen wear cost")
    if wear < 0 or not isclose(wear, battery.wear_cost_per_mwh * delivered, rel_tol=1e-12, abs_tol=1e-9):
        raise ValueError("Scoring battery settings disagree with the frozen wear cost.")
    return actuals


def score_schedule(
    schedule: Mapping[str, object], actual_prices: pd.DataFrame, *, battery: BatteryConfig,
) -> dict[str, object]:
    """Substitute actual prices into frozen accounting, preserving losses/unknowns.

    Missing actuals inside either block prevent calculation; missing actuals
    elsewhere do not. Idle is a known zero. No decision means no realised outcome.
    """
    actuals = validate_scoring_inputs(schedule, actual_prices, battery=battery)
    # 1. Keep actual-price availability distinct from the decision itself.
    result = {
        "realised_margin_status": "no_trading_decision",
        "realised_margin_explanation": schedule.get("trading_decision_explanation"),
        "unavailable_actual_price_count": None,
        "wear_cost_aud": None, **dict.fromkeys(_REALISED),
    }
    if schedule["trading_decision"] == "unavailable":
        return result
    if schedule["trading_decision"] == "idle":
        result.update(
            realised_margin_status="zero_from_idle", realised_margin_explanation=None,
            unavailable_actual_price_count=0, wear_cost_aud=0.0,
            **dict.fromkeys(_REALISED, 0.0),
        )
        return result

    # 2. A block starting at 02:00 first uses the settlement price ending 02:05.
    #    Reindexing exposes absent actuals; do not average only the available ones.
    blocks, unavailable = {}, 0
    for block in ("charge", "discharge"):
        endings = pd.date_range(
            schedule[f"{block}_start"] + _FIVE_MINUTES,
            schedule[f"{block}_end"], freq="5min",
        )
        values = actuals.reindex(endings).to_numpy(dtype=float, na_value=np.nan)
        blocks[block] = values
        unavailable += int((~np.isfinite(values)).sum())
    result["unavailable_actual_price_count"] = unavailable
    if unavailable:
        result.update(
            realised_margin_status="missing_actual_prices",
            realised_margin_explanation=(
                f"Cannot calculate realised margin: {unavailable} actual prices are absent, "
                "null or nonfinite within the selected charging/discharging windows."
            ),
        )
        return result

    # 3. Equal five-minute quantities imply total energy times block mean price.
    #    Wear and quantities stay frozen; a realised loss cannot undo the trade.
    cost = schedule["grid_input_mwh"] * float(blocks["charge"].mean())
    revenue = schedule["grid_output_mwh"] * float(blocks["discharge"].mean())
    wear = schedule["wear_cost_aud"]
    margin = revenue - cost - wear
    if not all(isfinite(value) for value in (cost, revenue, wear, margin)):
        raise ValueError("Realised accounting must remain finite.")
    result.update(
        realised_margin_status="calculated", realised_margin_explanation=None,
        realised_charge_cost_aud=float(cost), realised_revenue_aud=float(revenue),
        wear_cost_aud=float(wear), realised_margin_aud=float(margin),
    )
    return result


def run_trading_backtest(
    origins: Sequence[str | pd.Timestamp], battery: BatteryConfig, policy: TradingPolicy,
    prediction_dataset: pd.DataFrame, observed_dataset: pd.DataFrame,
) -> list[dict[str, object]]:
    """Coordinate saved forecasts, frozen actions and actual scoring without I/O."""
    # 1. Validate once before coordinating days; helpers own their boundary checks.
    validate_backtest_inputs(origins, battery, policy)
    feasible_energy = {
        duration: compute_feasible_energy(battery, duration, policy.discharge_duration)
        for duration in policy.charge_durations
    }
    results = []
    for origin in _origins(origins):
        # 2. All three decisions are frozen before target-day actuals are retrieved.
        predictions = get_predictions(prediction_dataset, origin)
        schedules = {
            "hgb": select_schedule(predictions["hgb"], origin, policy, feasible_energy, battery=battery),
            "baseline": select_schedule(predictions["baseline"], origin, policy, feasible_energy, battery=battery),
            "heuristic": select_fixed_schedule(origin, policy, feasible_energy, battery=battery),
        }
        # 3. Score the chosen actions; keep summaries outside this simple loop.
        actuals = get_actual_prices(observed_dataset, origin)
        scores = {
            strategy: score_schedule(schedule, actuals, battery=battery)
            for strategy, schedule in schedules.items()
        }
        results.append({"origin": origin, "schedules": schedules, "scores": scores})
    return results


def build_trading_comparison(
    results: Sequence[Mapping[str, object]],
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Return all daily trades and a wide comparison over identical eligible dates.

    Daily rows are ordered by origin, then hgb/baseline/heuristic. Comparison
    columns contain the three margins and HGB-minus-comparator differences.
    Missing outcomes remain NaN; an empty comparison retains its typed columns.
    """
    # 1. Flatten without colliding decision and margin-availability fields.
    rows, comparisons, seen = [], [], set()
    combinations = {
        "trade": {"calculated", "missing_actual_prices"},
        "idle": {"zero_from_idle"}, "unavailable": {"no_trading_decision"},
    }
    for day in results:
        origin = _midnight(day["origin"])
        if origin in seen:
            raise ValueError("Comparison results contain a repeated origin.")
        seen.add(origin)
        if set(day["schedules"]) != set(_STRATEGIES) or set(day["scores"]) != set(_STRATEGIES):
            raise ValueError("Every origin must retain all three strategies.")
        daily = []
        for strategy in _STRATEGIES:
            schedule, score = day["schedules"][strategy], day["scores"][strategy]
            if _midnight(schedule["origin"]) != origin:
                raise ValueError("A schedule belongs to another origin.")
            decision, status = schedule["trading_decision"], score["realised_margin_status"]
            if status not in combinations.get(decision, set()):
                raise ValueError("Trading decision and realised-margin status disagree.")
            known = status in {"calculated", "zero_from_idle"}
            margin = score["realised_margin_aud"]
            if known:
                _finite_number(margin, "known realised margin")
                if status == "zero_from_idle" and margin != 0:
                    raise ValueError("Idle must have a zero realised margin.")
            elif not pd.isna(margin):
                raise ValueError("An unknown realised margin cannot have a numeric value.")
            daily.append({
                "origin": origin, "strategy": strategy,
                "trading_decision": decision,
                "trading_decision_explanation": schedule["trading_decision_explanation"],
                **{name: schedule[name] for name in (*_WINDOWS, "grid_input_mwh", "grid_output_mwh", *_PREDICTED)},
                "wear_cost_aud": schedule["wear_cost_aud"],
                **{name: score[name] for name in (
                    "realised_margin_status", "realised_margin_explanation",
                    "unavailable_actual_price_count", *_REALISED,
                )},
            })

        # 2. Preserve excluded rows but compare only dates with three known margins.
        excluded = [
            f"{row['strategy']}: {row['realised_margin_status']}"
            for row in daily if row["realised_margin_status"] not in {"calculated", "zero_from_idle"}
        ]
        for row in daily:
            row.update(comparison_eligible=not excluded,
                       comparison_exclusion_explanation="; ".join(excluded) if excluded else None)
        rows.extend(daily)
        if not excluded:
            hgb, baseline, heuristic = [row["realised_margin_aud"] for row in daily]
            comparisons.append(dict(zip(_COMPARISON_COLUMNS, (
                origin, hgb, baseline, heuristic, hgb - baseline, hgb - heuristic,
            ))))

    # 3. Stable dtypes make unknown values and zero eligible dates inspectable.
    daily_columns = (
        "origin", "strategy", "trading_decision", "trading_decision_explanation",
        *_WINDOWS, "grid_input_mwh", "grid_output_mwh", *_PREDICTED, "wear_cost_aud",
        "realised_margin_status", "realised_margin_explanation", "unavailable_actual_price_count",
        *_REALISED, "comparison_eligible", "comparison_exclusion_explanation",
    )
    daily_table = pd.DataFrame(rows, columns=daily_columns)
    comparison = pd.DataFrame(comparisons, columns=_COMPARISON_COLUMNS)
    for name in ("origin", *_WINDOWS):
        daily_table[name] = pd.to_datetime(daily_table[name], utc=True).dt.tz_convert(modelling.NEM_TIME)
    numeric = ("grid_input_mwh", "grid_output_mwh", *_PREDICTED, "wear_cost_aud", *_REALISED)
    daily_table = daily_table.astype({name: "float64" for name in numeric})
    daily_table["unavailable_actual_price_count"] = daily_table["unavailable_actual_price_count"].astype("Int64")
    daily_table["comparison_eligible"] = daily_table["comparison_eligible"].astype(bool)
    for name in ("strategy", "trading_decision", "trading_decision_explanation", "realised_margin_status",
                 "realised_margin_explanation", "comparison_exclusion_explanation"):
        daily_table[name] = daily_table[name].astype("string")
    daily_table = daily_table.sort_values("origin", kind="stable").reset_index(drop=True)
    comparison["origin"] = pd.to_datetime(comparison["origin"], utc=True).dt.tz_convert(modelling.NEM_TIME)
    comparison = comparison.astype({name: "float64" for name in _COMPARISON_COLUMNS[1:]})
    return daily_table, comparison.sort_values("origin").reset_index(drop=True)


def load_backtest_inputs(
    *, project_root: Path, evaluation_id: str,
    validation_directory: str | Path = "data/validation",
    model_runs_directory: str | Path = "model_runs",
) -> dict[str, object]:
    """Load a completed evaluation's settings/history plus current 2025 versions.

    Resolve relative paths against project_root. Inherit all 36 recorded monthly
    2022-2024 publications, even when they belong to different validation roots.
    Capture all twelve current 2025 publications once. Return observed_dataset,
    evaluation_id, tuning_reference, label, region, fitting_start, feature_config,
    parameters and source_versions. Write nothing and never reopen parent tuning.

    Existing metadata/Parquet exceptions propagate with their contextual notes;
    missing recorded files cannot trigger fallback to current versions.
    """
    # 1. Reuse existing internal readers deliberately, keeping their checks in one
    # place. This is a within-repository dependency, not a second metadata schema.
    root = Path(project_root).resolve()
    run_root = modelling._model_directory(model_runs_directory, root, "model_runs_directory")
    validation = modelling._model_directory(validation_directory, root, "validation_directory")
    evaluation_id = modelling._model_run_id(evaluation_id)
    directory = run_root / "evaluation_2024" / evaluation_id
    settings = modelling._read_evaluation_settings(directory, project_root=root)
    modelling._read_evaluation_summary(directory, settings)
    config = modelling.feature_config_from_mapping(settings["feature_config"])

    # 2. Read inherited paths directly. Each path identifies its own validation
    # root; 2022-2023 need not use the same root as the evaluation's 2024 sources.
    selected = []
    for record in settings["source_versions"]:
        dataset = modelling._metadata_path(record["dataset_path"], root).resolve()
        publication_root = dataset.parents[4]
        item = (record["partition_id"], record["version"], dataset)
        modelling._check_recorded_provenance(item, region=settings["region"], validation_directory=publication_root)
        selected.append(item)
    historical_root = modelling._metadata_path(settings["validation_directory"], root).resolve()
    history, inherited_sources = modelling._read_selected_datasets(
        selected, region=settings["region"], project_root=root, validation_directory=historical_root,
    )

    # 3. Resolve new publications once, then prepare all actual observations.
    current, current_sources = modelling.load_current_validated_datasets(
        validation, [f"2025-{month:02}" for month in range(1, 13)], settings["region"], project_root=root,
    )
    observations = modelling.prepare_model_observations(pd.concat([history, current], ignore_index=True))
    return {
        "observed_dataset": observations, "evaluation_id": evaluation_id,
        "label": settings["label"],
        "tuning_reference": dict(settings["tuning_reference"]), "region": settings["region"],
        "fitting_start": _midnight(settings["fitting_start"]), "feature_config": config,
        "parameters": dict(settings["parameters"]),
        "source_versions": sorted(inherited_sources + current_sources, key=lambda item: item["partition_id"]),
    }


def generate_backtest_predictions(
    observed_dataset: pd.DataFrame, origins: Sequence[str | pd.Timestamp], *,
    fitting_start: str | pd.Timestamp, feature_config: modelling.FeatureConfig,
    model_params: dict[str, object], verbose: bool = True,
) -> dict[str, object]:
    """Reuse daily fitting/recursion and add an origin-safe previous-day baseline.

    Return prediction_dataset and forecasting_diagnostics. Forecast-error metrics
    remain the engine's observed-target diagnostics, not trading eligibility.
    No source reads, writes, logging setup or whole-day comparison filtering occur.
    """
    # 1. The engine owns fitting and the information cutoff; do not duplicate it.
    dates = _origins(origins)
    replay = modelling.run_walk_forward(
        observed_dataset, dates, fitting_start=fitting_start, feature_config=feature_config,
        model_params=dict(model_params), retain_details=False, verbose=verbose,
    )
    predictions = replay["predictions"].copy()

    # 2. Baseline lookup uses only earlier actuals, never forecasted or filled values.
    references = predictions["settlement_date"] - _DAY
    if references.gt(predictions["forecast_origin"]).any():
        raise ValueError("Previous-day baseline references future observations.")
    actuals = observed_dataset.set_index(["region", "settlement_date"])["rrp"]
    if not actuals.index.is_unique:
        raise ValueError("Baseline history contains duplicate region/time keys.")
    keys = pd.MultiIndex.from_arrays([predictions["region"], references], names=actuals.index.names)
    predictions["baseline_rrp"] = actuals.reindex(keys).to_numpy(dtype=float, na_value=np.nan)
    if np.isinf(predictions["baseline_rrp"]).any():
        raise ValueError("Baseline history contains infinite prices.")
    predictions["baseline_error"] = predictions["baseline_rrp"] - predictions["actual_rrp"]

    # 3. Retain diagnostics, not a year's worth of fitted estimators/training tables.
    return {
        "prediction_dataset": predictions,
        "forecasting_diagnostics": {name: replay[name] for name in (
            "daily_metrics", "overall_metrics", "availability_summary", "daily_diagnostics",
        )},
    }


def _run_settings(
    inputs: Mapping[str, object], dates: tuple[pd.Timestamp, ...], *,
    run_id: str, project_root: Path, validation_directory: Path,
    battery: BatteryConfig, policy: TradingPolicy,
) -> dict[str, object]:
    """Describe resolved execution intent before fitting, not a completion claim."""
    settings = modelling._execution_settings(
        run_id=run_id, stage="final_2025", label=inputs["label"], region=inputs["region"],
        validation_directory=validation_directory, project_root=project_root,
        fitting_start=inputs["fitting_start"], origins=dates, origin_rule="explicit",
        feature_config=inputs["feature_config"], source_versions=inputs["source_versions"],
    )
    settings.update(
        evaluation_id=inputs["evaluation_id"], tuning_reference=dict(inputs["tuning_reference"]),
        parameters=dict(inputs["parameters"]), battery=asdict(battery), policy=asdict(policy),
    )
    # Shared JSON conversion rejects unsupported/nonfinite settings rather than
    # inventing strings; clocks above are already explicit ISO timestamps.
    return modelling._json_value(settings)


def _write_daily_trades(path: Path, daily_trades: pd.DataFrame) -> None:
    """Publish all decisions/outcomes, including unknowns, as create-only Parquet.

    The builder supplies typed UTC+10 windows, nullable counts, strings and
    financial float64 columns. Preserve those types and omit the DataFrame index.
    Atomic visibility applies to this file, not to the complete run directory.
    """
    payload = daily_trades.to_parquet(engine="pyarrow", index=False, compression="snappy")
    write_bytes_atomic(path, payload)


def _build_summary(
    comparison: pd.DataFrame, *, run_id: str, evaluation_id: str,
    tuning_reference: Mapping[str, object], n_origins_requested: int,
) -> dict[str, object]:
    """Summarize only matched dates; zero coverage has unknown totals, not zeros."""
    eligible = len(comparison)
    return {
        "schema_version": 1, "run_id": run_id, "completed_at": modelling._utc_now(),
        "evaluation_id": evaluation_id, "tuning_reference": dict(tuning_reference),
        "comparison_status": "compared" if eligible else "no_eligible_days",
        "n_origins_requested": n_origins_requested, "n_origins_eligible": eligible,
        "n_origins_excluded": n_origins_requested - eligible,
        "total_realised_margin_aud": {
            strategy: float(comparison[f"{strategy}_margin_aud"].sum()) if eligible else None
            for strategy in _STRATEGIES
        },
        "hgb_minus_baseline_aud": float(comparison["hgb_minus_baseline_aud"].sum()) if eligible else None,
        "hgb_minus_heuristic_aud": float(comparison["hgb_minus_heuristic_aud"].sum()) if eligible else None,
    }


def run_final_backtest(
    *, project_root: Path, evaluation_id: str, origins: Sequence[str | pd.Timestamp],
    validation_directory: str | Path = "data/validation",
    model_runs_directory: str | Path = "model_runs",
    battery: BatteryConfig = BatteryConfig(), policy: TradingPolicy = TradingPolicy(),
    verbose: bool = True, save_artifacts: bool = False,
) -> dict[str, object]:
    """Load, forecast, trade and compare explicit 2025 origins; optionally save evidence.

    Return prediction_dataset, daily_trades, comparison, forecasting_diagnostics,
    source_versions, evaluation_id, tuning_reference and effective settings.
    Default calls create no run directory. With save_artifacts=True, also return
    run_id, run_directory, artifact_paths and summary. Publish settings, forecasts,
    daily trades and final summary in that order under a fresh final_2025 run.

    Exceptions stop execution without rollback or retry; earlier files survive.
    A final summary records publication of required evidence, not later logging
    finalization. Explicit origins are required; a smoke run does not authorize
    tuning from its profit. Configure logging in the caller, not in this module.
    verbose controls progress/engine logs; final outcome/elapsed reporting remains
    available independently. No direct prints or handler setup occur here.
    """
    started = perf_counter()
    stage, completed, run_id, directory, eligible = "validation", False, None, None, None
    try:
        # 1. Reject an invalid final schedule before accessing any source files.
        if type(save_artifacts) is not bool:
            raise TypeError("save_artifacts must be a boolean.")
        validate_backtest_inputs(origins, battery, policy)
        dates = _origins(origins)
        if any(origin.year != 2025 for origin in dates):
            raise ValueError("Final backtest origins must be within 2025.")
        logger.info("Final backtest started | evaluation_id=%s | requested_days=%s | save_artifacts=%s",
                    evaluation_id, len(dates), save_artifacts)
        stage = "loading_sources"
        inputs = load_backtest_inputs(
            project_root=project_root, evaluation_id=evaluation_id,
            validation_directory=validation_directory, model_runs_directory=model_runs_directory,
        )
        logger.info(
            "Final backtest inputs | evaluation_id=%s | tuning_reference=%s | sources=%s | "
            "first_origin=%s | last_origin=%s | battery=%s | policy=%s",
            inputs["evaluation_id"], inputs["tuning_reference"], len(inputs["source_versions"]),
            dates[0], dates[-1], battery, policy,
        )
        logger.debug("Final backtest selected source versions | %s", inputs["source_versions"])

        # 2. Saving is explicit. Allocate a fresh directory only after inputs are
        # loaded/checked; never resume or replace another execution's evidence.
        paths = {}
        if save_artifacts:
            stage = "publishing_settings"
            root = Path(project_root).resolve()
            run_root = modelling._model_directory(model_runs_directory, root, "model_runs_directory")
            validation = modelling._model_directory(validation_directory, root, "validation_directory")
            run_id, directory = modelling._new_model_run(run_root, "final_2025")
            paths = {
                "settings": directory / "settings.json", "predictions": directory / "predictions.parquet",
                "daily_trades": directory / "daily-trades.parquet", "summary": directory / "summary.json",
            }
            write_json_atomic(paths["settings"], _run_settings(
                inputs, dates, run_id=run_id, project_root=root, validation_directory=validation,
                battery=battery, policy=policy,
            ))
            logger.info("Final backtest artifact published | run_id=%s | path=%s", run_id, paths["settings"])

        # 3. Publish expensive forecast evidence before entering the cheaper
        # trading stage, so a later failure does not discard generated forecasts.
        stage = "forecasting"
        if verbose:
            logger.info("Final backtest | generating origin-safe HGB and previous-day forecasts | run_id=%s", run_id)
        forecasts = generate_backtest_predictions(
            inputs["observed_dataset"], dates, fitting_start=inputs["fitting_start"],
            feature_config=inputs["feature_config"], model_params=inputs["parameters"], verbose=verbose,
        )
        if save_artifacts:
            stage = "publishing_predictions"
            modelling._write_predictions(paths["predictions"], forecasts["prediction_dataset"])
            logger.info("Final backtest artifact published | run_id=%s | path=%s", run_id, paths["predictions"])

        # 4. Freeze actions, score actuals and form comparisons over common dates.
        stage = "trading"
        if verbose:
            logger.info("Final backtest | selecting schedules and scoring frozen decisions | run_id=%s", run_id)
        results = run_trading_backtest(
            dates, battery, policy, forecasts["prediction_dataset"], inputs["observed_dataset"],
        )
        stage = "building_comparison"
        daily_trades, comparison = build_trading_comparison(results)
        eligible = len(comparison)
        result = {
            **forecasts, "daily_trades": daily_trades, "comparison": comparison,
            "source_versions": inputs["source_versions"], "evaluation_id": inputs["evaluation_id"],
            "tuning_reference": inputs["tuning_reference"],
            "settings": {
                "region": inputs["region"], "origins": dates, "fitting_start": inputs["fitting_start"],
                "feature_config": inputs["feature_config"], "parameters": dict(inputs["parameters"]),
                "battery": asdict(battery), "policy": asdict(policy),
            },
        }

        # 5. Keep every daily outcome. Publish the completion summary LAST, only
        # after all preceding evidence exists. No eligible dates is a normal run.
        if save_artifacts:
            stage = "publishing_daily_trades"
            _write_daily_trades(paths["daily_trades"], daily_trades)
            logger.info("Final backtest artifact published | run_id=%s | path=%s", run_id, paths["daily_trades"])
            stage = "publishing_summary"
            summary = _build_summary(
                comparison, run_id=run_id, evaluation_id=inputs["evaluation_id"],
                tuning_reference=inputs["tuning_reference"], n_origins_requested=len(dates),
            )
            write_json_atomic(paths["summary"], summary)
            logger.info("Final backtest artifact published | run_id=%s | path=%s", run_id, paths["summary"])
            result.update(run_id=run_id, run_directory=directory, artifact_paths=paths, summary=summary)
        logger.info("Final backtest comparison | requested_days=%s | eligible_days=%s | excluded_days=%s",
                    len(dates), eligible, len(dates) - eligible)
        stage = "completed"
        completed = True
        return result
    finally:
        # 6. One real elapsed-time record on success, failure or interruption.
        # Do not duplicate the caller's traceback or let this final diagnostic
        # replace an existing result/exception if a caller-supplied handler fails.
        try:
            logger.log(
                logging.INFO if completed else logging.ERROR,
                "Final backtest %s | evaluation_id=%s | run_id=%s | stage=%s | "
                "eligible_days=%s | total_elapsed_seconds=%.3f",
                "completed" if completed else "failed", evaluation_id, run_id, stage,
                eligible, perf_counter() - started,
            )
        except Exception:
            pass
