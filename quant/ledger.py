"""Paper only. All money belongs to one simulated $10,000 account."""

import copy
from datetime import datetime, timedelta, timezone

from .signals import (
    MAX_ORDER,
    MIN_MODEL_EDGE,
    MIN_PAIR_EDGE,
    MODEL,
    PAIR,
    PAIR_SIZES,
    STRATEGIES,
)

INITIAL = 10000.0
DIRECTION_POOL = 300.0
MAX_OPEN = 10
DAY_STOP = 30.0
TOTAL_STOP = 100.0
ZONE = timezone(timedelta(hours=8))


def day(ts):
    return datetime.fromtimestamp(ts, ZONE).date().isoformat()


def empty():
    return dict(cash=INITIAL, high=INITIAL, drawdown=0.0, orders=[], daily={})


def daily(state, now):
    return state["daily"].setdefault(
        day(now),
        dict(opened=0, closed=0, wins=0, pnl=0.0, fees=0.0, rejected=0, scanned=0),
    )


def pending(state):
    return [o for o in state["orders"] if o.get("closed") is None]


def close(state, order, value, now):
    if order.get("closed") is not None:
        return
    amount = round(order["qty"] * value, 6)
    order.update(payout=amount, closed=now, pnl=round(amount - order["cost"], 6))
    state["cash"] = round(state["cash"] + amount, 6)
    result = daily(state, now)
    result["pnl"] = round(result["pnl"] + order["pnl"], 6)
    result["closed"] += 1
    result["wins"] += int(order["pnl"] > 0)
    realised = realised_pnl(state)
    # A later settlement must not silently unlock a breached stop.
    if result["pnl"] <= -DAY_STOP:
        result["loss_stop"] = True
    if realised <= -TOTAL_STOP:
        state["loss_stop"] = True
    balance = INITIAL + realised
    state["high"] = max(state["high"], balance)
    state["drawdown"] = max(state["drawdown"], 1 - balance / state["high"])


def realised_pnl(state):
    return round(sum(d["pnl"] for d in state["daily"].values()), 6)


def budget(state):
    locked = sum(o["cost"] for o in pending(state) if o["kind"] == MODEL)
    return max(0.0, min(round(DIRECTION_POOL - locked, 6), state["cash"]))


def risk(state, now):
    live = pending(state)
    today = state["daily"].get(day(now), {})
    day_pnl = today.get("pnl", 0.0)
    pnl = realised_pnl(state)
    # Reserve the full loss of existing positions against the lifetime limit.
    room = round(TOTAL_STOP + pnl - sum(o["cost"] for o in live), 6)
    block = ""
    if state.get("loss_stop") or pnl <= -TOTAL_STOP:
        block = "累计净亏损触线，停止开仓"
    elif today.get("loss_stop") or day_pnl <= -DAY_STOP:
        block = "今日净亏损触线，次日再评估"
    elif len(live) >= MAX_OPEN:
        block = "持仓已满，等待结算"
    elif room <= 0 or state["cash"] <= 0:
        block = "剩余风险额度不足，等待结算"
    return dict(
        version=3,
        direction_pool=DIRECTION_POOL,
        max_order=MAX_ORDER,
        max_open=MAX_OPEN,
        daily_stop=DAY_STOP,
        total_stop=TOTAL_STOP,
        day_pnl=day_pnl,
        next_limit=0.0 if block else min(room, MAX_ORDER, state["cash"]),
        block=block,
    )


def complete_pair(order):
    legs = order["legs"]
    if len(legs) != 2 or order["qty"] not in PAIR_SIZES:
        return False
    a, b = legs
    return (
        a["condition"]
        and a["condition"] == b["condition"]
        and a["qty"] == b["qty"] == order["qty"]
        and a["id"] == b["id"]
        and a["side"] != b["side"]
        and a["token"] != b["token"]
        and round(a["cost"] + b["cost"], 6) == order["cost"]
        and order["cost"] <= order["qty"] * (1 - MIN_PAIR_EDGE)
    )


def allowed(state, order, now):
    cost = order["cost"]
    if not order["eligible"] or not 0 < cost <= MAX_ORDER:
        return False
    if order["kind"] == PAIR:
        if not complete_pair(order):
            return False
    elif order["kind"] == MODEL:
        if (
            not (order.get("proven") or (order.get("pilot") and order.get("observe")))
            or order["edge"] < MIN_MODEL_EDGE
            or cost > budget(state)
            or len(order["legs"]) != 1
            or order["qty"] not in PAIR_SIZES
            or order["legs"][0]["qty"] != order["qty"]
            or round(order["legs"][0]["cost"], 6) != cost
            or any(o["event"] == order["event"] for o in state["orders"])
        ):
            return False
    else:
        return False
    return cost <= risk(state, now)["next_limit"] and not any(
        o["key"] == order["key"] for o in state["orders"]
    )


def enter(state, order, now):
    if not allowed(state, order, now):
        return False
    order = copy.deepcopy(order)
    order.update(opened=now, closed=None, policy_version=3)
    state["orders"].append(order)
    state["cash"] = round(state["cash"] - order["cost"], 6)
    d = daily(state, now)
    d["opened"] += 1
    d["fees"] = round(d["fees"] + order["fee"], 6)
    if order["kind"] == PAIR:
        close(state, order, 1.0, now)
    return True


def resolve(state, now, payout):
    for order in pending(state):
        amounts = [payout(leg) for leg in order["legs"]]
        if all(x is not None for x in amounts):
            close(state, order, sum(amounts), now)


def summary(state, now):
    active = pending(state)
    strategies = []
    for name in STRATEGIES:
        subset = [o for o in state["orders"] if o["kind"] == name]
        finished = [o for o in subset if o["closed"] is not None]
        pnl = sum(o["pnl"] for o in finished)
        cost = sum(o["cost"] for o in finished)
        qty = sum(o["qty"] for o in finished)
        strategies.append(
            dict(
                name=name,
                opened=len(subset),
                closed=len(finished),
                wins=sum(o["pnl"] > 0 for o in finished),
                pnl=pnl,
                roi=pnl / cost if cost else None,
                forecast=(
                    sum(o["value"] * o["qty"] for o in finished) / qty
                    if qty and name == MODEL
                    else None
                ),
                breakeven=cost / qty if qty and name == MODEL else None,
                actual=(
                    sum(o["payout"] for o in finished) / qty if qty and name == MODEL else None
                ),
                profit=sum(max(0, o["pnl"]) for o in finished),
                loss=sum(min(0, o["pnl"]) for o in finished),
            )
        )
    days = [{"day": key, **value} for key, value in sorted(state["daily"].items(), reverse=True)]
    return dict(
        initial=INITIAL,
        direction_budget=budget(state),
        risk=risk(state, now),
        cash=state["cash"],
        active=len(active),
        locked=sum(o["cost"] for o in active),
        pnl=realised_pnl(state),
        drawdown=state["drawdown"],
        strategies=strategies,
        days=days[:90],
        orders=list(reversed(state["orders"][-100:])),
        today=day(now),
    )
