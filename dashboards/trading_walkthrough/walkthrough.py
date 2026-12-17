"""Explain saved decisions, reconstructing idle-day candidates from forecasts.

Migrated from the exploratory notebook. These pure helpers return chart data
and display text; Streamlit owns navigation and rendering in app.py.
"""
from __future__ import annotations

from datetime import timedelta, timezone

import altair as alt
import numpy as np
import pandas as pd

STEP_LABELS = (
    "Five-minute predictions", "From prices to expected margin", "Trade or idle?",
    "What actually happened?", "The fixed routine", "Compare the outcomes",
)


def prepare_walkthrough_day(
    predictions: pd.DataFrame,
    daily_trades: pd.DataFrame,
    origin: str | pd.Timestamp,
    *,
    battery: dict,
    policy: dict,
) -> dict:
    """Select a complete recorded day and check its two saved strategy results."""
    # 1. Identify the midnight decision in market time, not the browser's zone.
    market_time = timezone(timedelta(hours=10))
    origin = pd.Timestamp(origin)
    if pd.isna(origin) or origin.tzinfo is None:
        raise ValueError("origin must be a timezone-aware midnight, for example 2025-06-12 00:00+10:00.")
    origin = origin.tz_convert(market_time)
    if origin != origin.normalize():
        raise ValueError("origin must identify midnight in fixed UTC+10.")

    # The explanation uses recorded run settings, not today's config.yml.
    recorded_battery = {}
    for field in ["capacity_mwh", "max_charge_power_mw", "max_discharge_power_mw", "charge_efficiency", "discharge_efficiency"]:
        if field not in battery:
            raise ValueError(f"Recorded battery settings are missing {field}.")
        value = float(battery[field])
        if not np.isfinite(value) or value <= 0 or ("efficiency" in field and value > 1):
            raise ValueError(f"Recorded battery setting {field} is invalid.")
        recorded_battery[field] = value
    wear = float(battery["wear_cost_per_mwh"])
    if not np.isfinite(wear) or wear < 0:
        raise ValueError("Recorded wear_cost_per_mwh must be finite and nonnegative.")
    recorded_battery["wear_cost_per_mwh"] = wear

    price_columns = ["interval_start", "predicted_rrp", "actual_rrp"]
    required_prices = {"forecast_origin", *price_columns}
    required_trades = {
        "origin", "strategy", "trading_decision", "realised_margin_status",
        "charge_start", "charge_end", "discharge_start", "discharge_end",
        "grid_input_mwh", "grid_output_mwh", "wear_cost_aud",
        "predicted_charge_cost_aud", "predicted_revenue_aud", "predicted_margin_aud",
        "realised_charge_cost_aud", "realised_revenue_aud", "realised_margin_aud",
    }
    for name, table, required in [
        ("predictions", predictions, required_prices),
        ("daily_trades", daily_trades, required_trades),
    ]:
        missing = required.difference(table.columns)
        if missing:
            raise ValueError(f"{name} is missing required columns: {sorted(missing)}")

    # 2. This demonstration requires all 288 prices, even though the production
    #    backtest only needs actual prices within each trade's chosen windows.
    #    Never drop a missing interval or fill an unknown price with zero.
    prices = predictions.loc[
        predictions["forecast_origin"].eq(origin), price_columns,
    ].copy()
    if prices.empty:
        raise ValueError(f"{origin.date()}: no saved prediction rows were found.")
    starts = pd.DatetimeIndex(pd.to_datetime(prices["interval_start"]))
    if starts.tz is None:
        raise ValueError(f"{origin.date()}: interval_start must contain timezone-aware timestamps; found {len(prices)} rows.")
    starts = starts.tz_convert(market_time)
    prices["interval_start"] = starts
    prices = prices.sort_values("interval_start").reset_index(drop=True)
    expected = pd.date_range(origin, periods=288, freq="5min")
    observed = pd.DatetimeIndex(prices["interval_start"])
    if observed.has_duplicates:
        raise ValueError(f"{origin.date()}: duplicate five-minute prediction intervals were found.")
    if not observed.equals(expected):
        raise ValueError(
            f"{origin.date()}: expected 288 intervals from 00:00 through 23:55 UTC+10; "
            f"found {len(prices)} rows, {len(expected.difference(observed))} missing slots "
            f"and {len(observed.difference(expected))} unexpected slots."
        )
    for column in ["predicted_rrp", "actual_rrp"]:
        values = pd.to_numeric(prices[column], errors="coerce").to_numpy(dtype=float, na_value=np.nan)
        invalid_count = int((~np.isfinite(values)).sum())
        if invalid_count:
            raise ValueError(f"{origin.date()}: {invalid_count} unavailable or non-finite values in {column}; this walkthrough requires all 288.")
        prices[column] = values
    prices["minute"] = (prices["interval_start"] - origin).dt.total_seconds() / 60

    # 3. Read and check the recorded decisions. Rejected candidates below use
    #    forecast prices only; actual outcomes never choose candidate windows.
    strategies = {}
    window_columns = ["charge_start", "charge_end", "discharge_start", "discharge_end"]
    for strategy in ["hgb", "heuristic"]:
        rows = daily_trades.loc[
            daily_trades["origin"].eq(origin) & daily_trades["strategy"].eq(strategy),
        ]
        if len(rows) != 1:
            raise ValueError(f"{origin.date()}: expected one {strategy} result; found {len(rows)}.")
        result = rows.iloc[0].copy()
        decision = result["trading_decision"]
        status = result["realised_margin_status"]
        if pd.isna(result["realised_margin_aud"]) or not np.isfinite(float(result["realised_margin_aud"])):
            raise ValueError(f"{strategy}: realised_margin_aud is unavailable or non-finite (status: {status}).")
        if decision == "idle":
            if status != "zero_from_idle" or result["realised_margin_aud"] != 0:
                raise ValueError(f"{strategy}: idle must have a known zero realised margin (zero_from_idle).")
            if result[window_columns].notna().any():
                raise ValueError(f"{strategy}: an idle result must not contain trading windows.")
        elif decision == "trade":
            if status != "calculated":
                raise ValueError(f"{strategy}: realised margin is unavailable (status: {status}).")
            numeric_fields = [
                "grid_input_mwh", "grid_output_mwh", "wear_cost_aud",
                "realised_charge_cost_aud", "realised_revenue_aud", "realised_margin_aud",
            ]
            if strategy == "hgb":
                numeric_fields += ["predicted_charge_cost_aud", "predicted_revenue_aud", "predicted_margin_aud"]
            for field in numeric_fields:
                if pd.isna(result[field]) or not np.isfinite(float(result[field])):
                    raise ValueError(f"{strategy}: {field} must be available and finite.")
            if result["grid_input_mwh"] <= 0 or result["grid_output_mwh"] <= 0 or result["wear_cost_aud"] < 0:
                raise ValueError(f"{strategy}: traded energy must be positive and wear cost nonnegative.")
            for field in window_columns:
                boundary = pd.Timestamp(result[field])
                if pd.isna(boundary) or boundary.tzinfo is None:
                    raise ValueError(f"{strategy}: {field} must contain a timezone-aware window boundary.")
                result[field] = boundary.tz_convert(market_time)
            if not (
                origin <= result["charge_start"] < result["charge_end"]
                <= result["discharge_start"] < result["discharge_end"] <= origin + pd.Timedelta(days=1)
            ):
                raise ValueError(f"{strategy}: windows must be within the day, with charging completed before discharge.")
            for prefix in (["realised", "predicted"] if strategy == "hgb" else ["realised"]):
                calculated = result[f"{prefix}_revenue_aud"] - result[f"{prefix}_charge_cost_aud"] - result["wear_cost_aud"]
                if not np.isclose(calculated, result[f"{prefix}_margin_aud"], rtol=1e-9, atol=1e-6):
                    raise ValueError(f"{strategy}: saved {prefix} margin does not match revenue minus purchase and wear costs.")
            if strategy == "hgb" and result["predicted_margin_aud"] <= 0:
                raise ValueError("HGB trade must have a strictly positive predicted margin.")
        else:
            raise ValueError(f"{strategy}: no usable trading decision is available ({decision}).")
        strategies[strategy] = result

    # 4. Idle records contain no rejected windows. Rebuild that candidate for
    #    explanation in a separate value, preserving the original zero outcome.
    candidate = strategies["hgb"]
    if candidate["trading_decision"] == "idle":
        candidate = reconstruct_best_trade_candidate(
            prices[["interval_start", "predicted_rrp"]], origin,
            battery=recorded_battery, policy=policy,
        )
        if candidate["predicted_margin_aud"] > 0:
            raise ValueError("Reconstructed candidate is profitable but the saved HGB decision is idle.")
    return {"origin": origin, "prices": prices, "battery": recorded_battery,
            "best_candidate": candidate, **strategies}


def reconstruct_best_trade_candidate(
    forecasts: pd.DataFrame, origin: pd.Timestamp, *, battery: dict, policy: dict,
) -> pd.Series:
    """Rank allowed trades by predicted margin, retaining even a losing winner.

    Input is a prepared complete day's forecasts. Actual prices are deliberately
    absent. The returned candidate is explanatory, not a replacement decision.
    """
    # 1. Recover the recorded duration/start grid; do not silently substitute
    #    today's config or hard-code the prototype's 1/2/3-hour choices.
    durations = [float(value) * 60 for value in policy["charge_durations"]]
    discharge_minutes = float(policy["discharge_duration"]) * 60
    start_minutes = float(policy["start_step_minutes"])
    minutes = durations + [discharge_minutes, start_minutes]
    if not durations or any(not np.isfinite(value) or value <= 0 or value > 1440
                            or not (value / 5).is_integer() for value in minutes):
        raise ValueError("Recorded durations/start spacing must be positive multiples of five minutes within one day.")
    prices = forecasts["predicted_rrp"].to_numpy(dtype=float)
    if len(prices) != 288 or not np.isfinite(prices).all():
        raise ValueError("Candidate reconstruction requires all 288 finite forecast prices.")
    discharge_slots, start_slots = int(discharge_minutes / 5), int(start_minutes / 5)
    efficiency = battery["charge_efficiency"] * battery["discharge_efficiency"]
    best, best_key = None, None

    # 2. For each duration, calculate the feasible energy once, then try every
    #    nonoverlapping buy-before-sell pair. Constant power gives equal energy
    #    per interval, so ordinary window means determine purchase/sales amounts.
    for duration_minutes in durations:
        charge_slots = int(duration_minutes / 5)
        bought = min(
            battery["capacity_mwh"] / battery["charge_efficiency"],
            battery["max_charge_power_mw"] * duration_minutes / 60,
            battery["max_discharge_power_mw"] * discharge_minutes / 60 / efficiency,
        )
        sold = bought * efficiency
        wear = sold * battery["wear_cost_per_mwh"]
        for charge_start in range(0, 289 - charge_slots, start_slots):
            charge_end = charge_start + charge_slots
            cost = bought * float(prices[charge_start:charge_end].mean())
            for discharge_start in range(0, 289 - discharge_slots, start_slots):
                if discharge_start < charge_end:
                    continue
                discharge_end = discharge_start + discharge_slots
                revenue = sold * float(prices[discharge_start:discharge_end].mean())
                margin = revenue - cost - wear
                # Match production's exact tie order: earliest buying, earliest
                # selling, shortest buying duration. Never round for selection.
                key = (-margin, charge_start, discharge_start, charge_slots)
                if best_key is None or key < best_key:
                    best_key = key
                    best = {
                        "trading_decision": "candidate",
                        "charge_start": origin + pd.Timedelta(minutes=5 * charge_start),
                        "charge_end": origin + pd.Timedelta(minutes=5 * charge_end),
                        "discharge_start": origin + pd.Timedelta(minutes=5 * discharge_start),
                        "discharge_end": origin + pd.Timedelta(minutes=5 * discharge_end),
                        "grid_input_mwh": bought, "grid_output_mwh": sold,
                        "predicted_charge_cost_aud": cost, "predicted_revenue_aud": revenue,
                        "wear_cost_aud": wear, "predicted_margin_aud": margin,
                    }
    if best is None:
        raise ValueError("Recorded policy permits no buying block followed by a selling block.")
    return pd.Series(best)


def get_window_accounting(prices: pd.DataFrame, result: pd.Series, price_column: str) -> dict | None:
    """Connect the selected windows' average prices to the saved money amounts."""
    # 1. Idle itself has no selected windows. A separately reconstructed
    #    candidate can supply its forecast accounting without changing idle.
    if result["trading_decision"] == "idle":
        return None
    basis = "predicted" if price_column == "predicted_rrp" else "realised"
    averages = {}
    for operation in ["charge", "discharge"]:
        window = prices.loc[
            prices["interval_start"].ge(result[f"{operation}_start"])
            & prices["interval_start"].lt(result[f"{operation}_end"]), price_column,
        ]
        if window.empty or not np.isfinite(window.to_numpy(dtype=float)).all():
            raise ValueError(f"{operation}: cannot explain the margin without every selected window price.")
        # Constant power means equal energy in each five-minute interval, so
        #    the ordinary window mean is the appropriate price for accounting.
        averages[operation] = float(window.mean())
    bought, sold = float(result["grid_input_mwh"]), float(result["grid_output_mwh"])
    received = sold * averages["discharge"]
    spent = bought * averages["charge"]
    wear = float(result["wear_cost_aud"])
    margin = received - spent - wear

    # 2. Check against recorded or reconstructed accounting before displaying it.
    #    This function explains a candidate/trade; it does not choose new times.
    expected = [result[f"{basis}_revenue_aud"], result[f"{basis}_charge_cost_aud"], result[f"{basis}_margin_aud"]]
    if not np.allclose([received, spent, margin], expected, rtol=1e-9, atol=1e-6):
        raise ValueError(f"Window-average prices do not reproduce the saved {basis} accounting.")
    return {"buy_average": averages["charge"], "sell_average": averages["discharge"],
            "bought": bought, "sold": sold, "received": received, "spent": spent,
            "wear": wear, "margin": margin}


def format_margin_calculation(
    account: dict, *, title: str, predicted: bool, muted: bool = False, precision: int = 2,
) -> str:
    """Explain the selling and buying amounts first, then combine the margin."""
    # Static labels and validated numbers form the HTML. Forecast price inputs
    #    stay orange, including the grey recall of the calculation in step 3.
    text_colour = "#767676" if muted else "#333333"
    price_colour = "#c25100" if predicted else "#111111"
    buy_price = f'<span style="color:{price_colour};font-weight:700">AUD {account["buy_average"]:,.{precision}f}/MWh</span>'
    sell_price = f'<span style="color:{price_colour};font-weight:700">AUD {account["sell_average"]:,.{precision}f}/MWh</span>'
    received = f'AUD {account["received"]:,.{precision}f}'
    spent = f'AUD {account["spent"]:,.{precision}f}'
    wear = f'AUD {account["wear"]:,.{precision}f}'
    spent_term = f'({spent})' if account["spent"] < 0 else spent
    wear_rate = account["wear"] / account["sold"]
    return (
        f'<div style="background:#ffffff;color:{text_colour};border:1px solid #dddddd;'
        'border-radius:6px;padding:10px 14px;line-height:1.7;margin:8px 0">'
        f'<strong>{title}</strong><br>'
        f'Money received from selling 💰: {account["sold"]:.4f} MWh sold &times; {sell_price} '
        f'&asymp; {received}.<br>'
        f'Money spent buying ⚡: {account["bought"]:.6f} MWh bought &times; {buy_price} '
        f'&asymp; {spent}.<br>'
        f'Battery wear cost: {account["sold"]:.4f} MWh sold &times; AUD {wear_rate:,.2f}/MWh '
        f'= {wear}.'
        '<div style="display:grid;grid-template-columns:max-content 1fr;column-gap:6px;margin:6px 0">'
        '<strong>Margin</strong><span>= money received from selling - money spent buying - battery wear cost</span>'
        f'<span></span><span>= {received} - {spent_term} - {wear}</span>'
        f'<span></span><strong>&asymp; AUD {account["margin"]:,.2f}</strong></div>'
        '<small>Displayed prices and quantities are rounded; calculations use full precision.</small></div>'
    )


def make_window_annotation_chart(
    windows: pd.DataFrame, strategy: str, *, above: bool, tooltip: list,
) -> alt.LayerChart | None:
    """Place window labels and coloured brackets outside the price plot."""
    selected = windows.loc[windows["strategy"].eq(strategy)].copy()
    if selected.empty:
        return None

    # 1. Use the same midnight-to-midnight x scale as the price plot. Bracket
    #    endpoints remain the exact window boundaries, including overlaps.
    #    Stagger nearby buying/selling labels within this annotation area only.
    nearby = len(selected) > 1 and selected["midpoint"].max() - selected["midpoint"].min() < 200
    height = 146 if nearby else 86
    stagger = selected["activity"].eq("Selling").astype(int) * (60 if nearby else 0)
    selected["label_y"] = (4 if above else 20) + stagger
    selected["energy_y"] = selected["label_y"] + 16
    selected["average_y"] = selected["label_y"] + 32
    bracket_y, cap_y = (height - 10, height) if above else (10, 0)
    x_scale = alt.Scale(domain=[0, 1440], nice=False)
    base = alt.Chart(selected)
    horizontal = base.mark_rule(
        stroke=alt.ExprRef(expr="datum.colour"), strokeWidth=1.8,
    ).encode(
        x=alt.X("start_minute:Q", scale=x_scale, axis=None), x2="end_minute:Q",
        y=alt.value(bracket_y), tooltip=tooltip,
    )
    edges = pd.concat([
        selected.assign(edge=selected["start_minute"]),
        selected.assign(edge=selected["end_minute"]),
    ], ignore_index=True)
    caps = alt.Chart(edges).mark_rule(
        stroke=alt.ExprRef(expr="datum.colour"), strokeWidth=1.8,
    ).encode(
        x=alt.X("edge:Q", scale=x_scale, axis=None),
        y=alt.value(bracket_y), y2=alt.value(cap_y), tooltip=tooltip,
    )

    # 2. HGB's area is above the graph; the fixed routine's is below its time
    #    axis. No annotation uses the price y-axis or covers a price curve.
    labels = base.mark_text(
        baseline="top", fontSize=10, fontWeight="bold", fill=alt.ExprRef(expr="datum.colour"),
    ).encode(
        x=alt.X("midpoint:Q", scale=x_scale, axis=None),
        y=alt.Y("label_y:Q", scale=None, axis=None), text="label:N", tooltip=tooltip,
    )
    energy = base.mark_text(
        baseline="top", fontSize=10, fontWeight="normal", color="#555555",
    ).encode(
        x=alt.X("midpoint:Q", scale=x_scale, axis=None),
        y=alt.Y("energy_y:Q", scale=None, axis=None), text="energy_label:N", tooltip=tooltip,
    )
    averages = base.mark_text(
        baseline="top", lineBreak="\n", fontSize=10, fontWeight="bold",
        fill=alt.ExprRef(expr="datum.price_colour"),
    ).encode(
        x=alt.X("midpoint:Q", scale=x_scale, axis=None),
        y=alt.Y("average_y:Q", scale=None, axis=None), text="average_label:N", tooltip=tooltip,
    )
    return alt.layer(horizontal, caps, labels, energy, averages).properties(
        width=850, height=height, view=alt.ViewConfig(stroke=None),
    )


def explain_battery_losses(day: dict, step: int) -> str:
    """Explain losses with saved energy quantities, revealing each strategy in order."""
    battery = day["battery"]
    charge_efficiency = battery["charge_efficiency"]
    discharge_efficiency = battery["discharge_efficiency"]
    charge_loss = (1 - charge_efficiency) * 100
    discharge_loss = (1 - discharge_efficiency) * 100
    delivered_share = charge_efficiency * discharge_efficiency * 100
    parts = [
        f'<p>{charge_loss:g}% is lost during charging, then {discharge_loss:g}% of the stored energy '
        f'is lost during discharging. About {delivered_share:.2f}% of the electricity bought reaches the grid again.</p>'
    ]
    shown = [("HGB", day["hgb"])]
    if step >= 5:
        shown.append(("Fixed routine", day["heuristic"]))
    for label, result in shown:
        if result["trading_decision"] == "idle":
            continue
        bought = float(result["grid_input_mwh"])
        stored = bought * charge_efficiency
        sold = float(result["grid_output_mwh"])
        if stored > battery["capacity_mwh"] + 1e-6 or not np.isclose(stored * discharge_efficiency, sold, rtol=1e-9, atol=1e-6):
            raise ValueError(f"{label}: saved energy quantities do not match the recorded battery efficiencies/capacity.")
        parts.append(
            f'<p><strong>{label}</strong><br>{bought:.3f} MWh bought from the grid '
            f'&rarr; {stored:.3f} MWh stored &rarr; {sold:.3f} MWh sold to the grid.</p>'
        )
    parts.append('<p>A selected trading cycle finishes empty; the difference is energy lost during conversion. '
                 'A buying block does not always fill the battery.</p>')
    return '<div style="color:#555555;line-height:1.6">' + "".join(parts) + '</div>'


def render_walkthrough_step(day: dict, step: int) -> tuple[alt.TopLevelMixin, dict]:
    """Reveal window prices, their margin calculation, then the trade decision."""
    if step not in range(1, 7):
        raise ValueError("step must be an integer from 1 through 6.")
    titles = [
        "What did HGB predict?", "How do predicted prices become a margin?", "Should HGB trade?",
        "What actually happened?", "What did the fixed routine earn?", "Did HGB earn more than the fixed routine?",
    ]
    hgb, heuristic = day["hgb"], day["heuristic"]
    rejected_candidate = hgb["trading_decision"] == "idle" and step in (2, 3)
    displayed_hgb = day["best_candidate"] if rejected_candidate else hgb
    hgb_window_label = "Rejected HGB candidate" if rejected_candidate else "HGB"
    view = {
        "heading": f"## {day['origin'].date()} | Step {step} / 6: {titles[step - 1]}",
        "caption": "The scheduler chooses one buying block lasting 1, 2 or 3 hours, followed by one 2-hour selling block." if step == 2 else "",
        "battery_caption": "", "efficiency_html": "",
        "explanation": "", "comparison": "", "calculation_html": "", "accounting": "",
    }

    battery = day["battery"]
    if step == 2:
        if battery["max_charge_power_mw"] == battery["max_discharge_power_mw"]:
            power = f"up to {battery['max_charge_power_mw']:g} MW buying/selling power"
        else:
            power = f"up to {battery['max_charge_power_mw']:g} MW buying / {battery['max_discharge_power_mw']:g} MW selling power"
        view["battery_caption"] = f"Battery setup: {battery['capacity_mwh']:g} MWh storage capacity · {power} · starts empty each day"
    # Only explain conversion losses or detailed accounting when a revealed
    # strategy traded. In an idle example, fixed first becomes visible at 5.
    show_trade_details = hgb["trading_decision"] == "trade" or (
        step >= 5 and heuristic["trading_decision"] == "trade"
    )
    if step >= 2 and show_trade_details:
        view["efficiency_html"] = explain_battery_losses(day, step)

    # 1. Before step 4, neither chart data nor calculations contain actual price
    #    values. Window means are computed only for the prices revealed so far.
    visible = day["prices"][["minute", "predicted_rrp"]].rename(columns={"predicted_rrp": "price"})
    visible["series"] = "HGB forecast"
    series, colours = ["HGB forecast"], ["#ff7f0e"]
    if step >= 4:
        actual = day["prices"][["minute", "actual_rrp"]].rename(columns={"actual_rrp": "price"})
        actual["series"] = "Actual price"
        visible = pd.concat([visible, actual], ignore_index=True)
        series.append("Actual price")
        colours.append("#111111")
    visible["time"] = visible["minute"].map(lambda minute: f"{int(minute) // 60:02d}:{int(minute) % 60:02d}")
    axis = alt.Axis(values=[0, 360, 720, 1080, 1440], labelExpr="format(datum.value / 60, '02d') + ':00'")
    price_chart = alt.Chart(visible).mark_line(interpolate="step-after").encode(
        x=alt.X("minute:Q", title="Interval-start time (fixed UTC+10)",
                scale=alt.Scale(domain=[0, 1440], nice=False), axis=axis),
        y=alt.Y("price:Q", title="Electricity price (AUD/MWh)", scale=alt.Scale(zero=False)),
        color=alt.Color("series:N", title="Prices", scale=alt.Scale(domain=series, range=colours),
                        legend=alt.Legend(orient="bottom", direction="horizontal")),
        tooltip=[alt.Tooltip("series:N", title="Prices"),
                 alt.Tooltip("time:N", title="Interval start (UTC+10)"),
                 alt.Tooltip("price:Q", title="AUD/MWh", format=",.2f")],
    )
    chart = price_chart
    hgb_account = None
    fixed_account = None

    # 2. Keep translucent windows on the graph, but move their text outside:
    #    HGB above, fixed routine below, each with its own coloured brackets.
    #    Explicit dark legend strokes keep buying/selling symbols visible.
    if step >= 2:
        price_column = "predicted_rrp" if step < 4 else "actual_rrp"
        hgb_account = get_window_accounting(day["prices"], displayed_hgb, price_column)
        shown = [(hgb_window_label, displayed_hgb, hgb_account, "#ff7f0e")]
        if step >= 5:
            fixed_account = get_window_accounting(day["prices"], heuristic, "actual_rrp")
            shown.append(("Fixed schedule", heuristic, fixed_account, "#9467bd"))
        windows = []
        for label, result, account, colour in shown:
            if account is None:
                continue
            for activity, prefix, average in [
                ("Buying", "charge", account["buy_average"]),
                ("Selling", "discharge", account["sell_average"]),
            ]:
                start, end = result[f"{prefix}_start"], result[f"{prefix}_end"]
                start_minute = (start - day["origin"]).total_seconds() / 60
                end_minute = (end - day["origin"]).total_seconds() / 60
                basis = "Predicted" if step < 4 else "Actual"
                is_candidate = label == "Rejected HGB candidate"
                prefix_label = "Candidate" if is_candidate else "HGB" if label == "HGB" else "Fixed"
                buying = activity == "Buying"
                action = ("buying" if buying else "selling") if is_candidate else ("buys ⚡" if buying else "sells 💰")
                quantity = account["bought"] if buying else account["sold"]
                energy_word = ("to buy" if buying else "to sell") if is_candidate else ("bought" if buying else "sold")
                windows.append({
                    "strategy": label, "activity": activity,
                    "start_minute": start_minute, "end_minute": end_minute,
                    "midpoint": (start_minute + end_minute) / 2,
                    "start_time": start.strftime("%H:%M"),
                    "end_time": "24:00" if end == day["origin"] + pd.Timedelta(days=1) else end.strftime("%H:%M"),
                    "label": f"{prefix_label} {action}",
                    "energy_label": f"{'🔋' if buying else '🪫'} {quantity:.4f} MWh {energy_word}",
                    "energy_mwh": account["bought"] if activity == "Buying" else account["sold"],
                    "average_price": average, "price_basis": basis,
                    "average_label": f"{basis} avg\nAUD {average:,.2f}/MWh",
                    "price_colour": "#c25100" if step < 4 else "#111111",
                    "colour": colour,
                })
        if windows:
            window_data = pd.DataFrame(windows)
            # Include only displayed windows in the legend. Idle examples show
            # their rejected candidate at 2–3, then no HGB band at 4–6.
            labels = window_data["strategy"].drop_duplicates().tolist()
            strategy_colours = {label: colour for label, _, _, colour in shown}
            band_colours = [strategy_colours[label] for label in labels]
            window_tooltip = [
                alt.Tooltip("strategy:N", title="Strategy"),
                alt.Tooltip("activity:N", title="Window"),
                alt.Tooltip("start_time:N", title="Start (UTC+10)"),
                alt.Tooltip("end_time:N", title="End (UTC+10)"),
                alt.Tooltip("energy_mwh:Q", title="Energy bought/sold (MWh)", format=".3f"),
                alt.Tooltip("price_basis:N", title="Prices used"),
                alt.Tooltip("average_price:Q", title="Average price (AUD/MWh)", format=",.2f"),
            ]
            bands = alt.Chart(window_data).mark_rect(fillOpacity=0.12).encode(
                x=alt.X("start_minute:Q", title="Interval-start time (fixed UTC+10)",
                        scale=alt.Scale(domain=[0, 1440], nice=False), axis=axis),
                x2="end_minute:Q",
                fill=alt.Fill("strategy:N", title="Trading windows",
                              scale=alt.Scale(domain=labels, range=band_colours),
                              legend=alt.Legend(orient="bottom", direction="horizontal")),
                tooltip=window_tooltip,
            )
            boundary_data = pd.concat([
                window_data.assign(boundary=window_data["start_minute"]),
                window_data.assign(boundary=window_data["end_minute"]),
            ], ignore_index=True)
            boundaries = alt.Chart(boundary_data).mark_rule(
                stroke=alt.ExprRef(expr="datum.colour"), strokeWidth=1.2, opacity=0.8,
            ).encode(
                x=alt.X("boundary:Q", title="Interval-start time (fixed UTC+10)", axis=axis),
                strokeDash=alt.StrokeDash("activity:N", title="Window boundaries",
                    scale=alt.Scale(domain=["Buying", "Selling"], range=[[1, 0], [5, 3]]),
                    legend=alt.Legend(orient="bottom", direction="horizontal", symbolStrokeColor="#333333",
                                     symbolStrokeWidth=2, symbolType="stroke", symbolSize=300, symbolOpacity=1)),
                tooltip=window_tooltip,
            )
            main_plot = alt.layer(bands, boundaries, price_chart).properties(width=850, height=300)
            above = make_window_annotation_chart(window_data, hgb_window_label, above=True, tooltip=window_tooltip)
            below = make_window_annotation_chart(window_data, "Fixed schedule", above=False, tooltip=window_tooltip)
            panels = ([above] if above is not None else []) + [main_plot] + ([below] if below is not None else [])
            # Shared positional scales align brackets with the shaded windows.
            # Shared non-positional scales put the legends below the whole view,
            # after the fixed routine's labels rather than between the panels.
            chart = alt.vconcat(*panels, spacing=5).resolve_scale(
                x="shared", color="shared", fill="shared", strokeDash="shared",
            )
    if isinstance(chart, alt.Chart):
        chart = chart.properties(width=850, height=300)

    # 3. Step 2 exposes the arithmetic; step 3 recalls it in grey while keeping
    #    forecast prices orange, then applies the positive-margin decision rule.
    if step in [2, 3] and hgb_account is not None:
        view["calculation_html"] = format_margin_calculation(
            hgb_account,
            title="Highest predicted trade margin — rejected candidate" if rejected_candidate else "Highest predicted trade margin",
            predicted=True, muted=step == 3, precision=4 if rejected_candidate else 2,
        )
    elif step == 4 and hgb_account is not None:
        view["calculation_html"] = format_margin_calculation(
            hgb_account, title="HGB: actual margin in the original windows", predicted=False,
        )
    elif step == 5 and fixed_account is not None:
        view["calculation_html"] = format_margin_calculation(
            fixed_account, title="Fixed routine: actual margin", predicted=False,
        )
    notes = [
        "At midnight, HGB forecast the coming day's 288 five-minute prices.",
        "This pair had the **highest** predicted margin among the allowed window pairs." if hgb["trading_decision"] == "trade" else "These are the best candidate windows, reconstructed from saved forecasts. The candidate was rejected; HGB actually idled.",
        f"**AUD {hgb['predicted_margin_aud']:,.2f} is positive, so HGB trades.**" if hgb["trading_decision"] == "trade"
        else f"**The best candidate's predicted margin is AUD {day['best_candidate']['predicted_margin_aud']:,.2f}, which is not positive. HGB idles and earns zero from doing nothing.**",
        "Actual prices are now revealed. HGB remained idle, so no electricity was bought or sold and its actual margin is zero." if hgb["trading_decision"] == "idle" else "Actual prices are now revealed. The original windows and energy quantities stay fixed.",
        "The fixed routine buys from 02:00-04:00 and sells from 18:00-20:00 every day.",
        "",
    ]
    view["explanation"] = notes[step - 1]
    summary = []
    if step >= 4:
        expected = float(hgb["predicted_margin_aud"]) if hgb["trading_decision"] == "trade" else 0.0
        summary.append(
            "| Strategy | Predicted margin (AUD) | Realised margin (AUD) |\n"
            "|:--|--:|--:|\n"
            f"| HGB ({hgb['trading_decision']}) | {expected:,.2f} | {hgb['realised_margin_aud']:,.2f} |"
        )
        if step >= 5:
            summary[-1] += f"\n| Fixed schedule | Not applicable | {heuristic['realised_margin_aud']:,.2f} |"
    if step == 6:
        difference = hgb["realised_margin_aud"] - heuristic["realised_margin_aud"]
        own = "HGB made money" if hgb["realised_margin_aud"] > 0 else "HGB lost money" if hgb["realised_margin_aud"] < 0 else "HGB earned zero"
        if difference == 0:
            conclusion = f"{own}; both strategies earned the same margin."
        else:
            direction = "less" if difference < 0 else "more"
            conclusion = f"{own}, and earned AUD {abs(difference):,.2f} {direction} than the fixed routine."
        view["explanation"] = f"**🎯 HGB minus fixed routine: AUD {difference:+,.2f}.** {conclusion}"
    view["comparison"] = "\n\n".join(summary)

    # 4. Accounting is available on demand. Even inside the collapsed section,
    #    do not include actual amounts before step 4 or the fixed routine before
    #    step 5: collapsing content is not the same as keeping it unrevealed.
    if step >= 3 and show_trade_details:
        accounting = ["**Margin = sales revenue - electricity purchase cost - battery wear cost.**"]
        entries, energy = [], []
        shown = [("HGB", hgb)] + ([("Fixed schedule", heuristic)] if step >= 5 else [])
        for label, result in shown:
            if result["trading_decision"] == "idle":
                continue
            energy.append(f"| {label} | {result['grid_input_mwh']:.3f} | {result['grid_output_mwh']:.3f} |")
            bases = (["predicted"] if label == "HGB" else []) + (["realised"] if step >= 4 else [])
            for basis in bases:
                entries.append(
                    f"| {label} | {basis.capitalize()} | {result[f'{basis}_revenue_aud']:,.2f} | "
                    f"{result[f'{basis}_charge_cost_aud']:,.2f} | {result['wear_cost_aud']:,.2f} | "
                    f"{result[f'{basis}_margin_aud']:,.2f} |"
                )
        if entries:
            accounting.append(
                "| Strategy | Prices used | Revenue (AUD) | Purchase cost (AUD) | Wear (AUD) | Margin (AUD) |\n"
                "|:--|:--|--:|--:|--:|--:|\n" + "\n".join(entries)
            )
        if energy:
            accounting.append(
                "| Strategy | Bought from grid (MWh) | Delivered to grid (MWh) |\n"
                "|:--|--:|--:|\n" + "\n".join(energy)
            )
        view["accounting"] = "\n\n".join(accounting)
    # Keep axis/legend titles quiet; bold remains on the step and key result.
    chart = chart.configure_axis(titleFontWeight="normal").configure_legend(titleFontWeight="normal")
    return chart, view
