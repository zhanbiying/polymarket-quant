"""Paper only. All money belongs to one simulated $10,000 account."""

import copy
from datetime import datetime, timedelta, timezone

from .signals import MIN_MODEL_EDGE, MIN_PAIR_EDGE, MODEL, PAIR, PAIR_SIZES, STRATEGIES

INITIAL = 10000.0
ZONE = timezone(timedelta(hours=8))


def day(ts):
    return datetime.fromtimestamp(ts, ZONE).date().isoformat()


def empty():
    return dict(cash=INITIAL, high=INITIAL, drawdown=0.0, orders=[], daily={})


def daily(state, now):
    return state["daily"].setdefault(
        day(now), dict(opened=0, closed=0, wins=0, pnl=0.0, fees=0.0, rejected=0, scanned=0)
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
    balance = INITIAL + sum(d["pnl"] for d in state["daily"].values())
    state["high"] = max(state["high"], balance)
    state["drawdown"] = max(state["drawdown"], 1 - balance / state["high"])


def budget(state):
    # Cap the worst-case cost of all pending orders at 25% of realised surplus.
    locked = sum(o["cost"] for o in pending(state))
    surplus = state["cash"] + locked - INITIAL
    return max(0.0, min(surplus * 0.25 - locked, state["cash"] - INITIAL))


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
    live = pending(state)
    cost = order["cost"]
    if not order["eligible"] or not 0 < cost <= INITIAL * 0.005 or cost > state["cash"]:
        return False
    if order["kind"] == PAIR:
        if not complete_pair(order):
            return False
    elif order["kind"] == MODEL:
        if (
            not order.get("proven")
            or order["edge"] < MIN_MODEL_EDGE
            or cost > budget(state)
            or len(order["legs"]) != 1
            or any(o["event"] == order["event"] for o in state["orders"])
        ):
            return False
    else:
        # Cross-market exclusivity is not a same-condition merge.
        return False
    if any(o["key"] == order["key"] for o in state["orders"]):
        return False
    # Assume every open trade can lose its entire cost, including an impaired exit.
    if sum(o["cost"] for o in live if o["event"] == order["event"]) + cost > INITIAL * 0.02:
        return False
    losses = sum(
        max(-o["pnl"], 0.0)
        for o in state["orders"]
        if o.get("closed") and day(o["closed"]) == day(now)
    )
    return losses + sum(o["cost"] for o in live) + cost <= INITIAL * 0.02


def enter(state, order, now):
    if not allowed(state, order, now):
        return False
    order = copy.deepcopy(order)
    order.update(opened=now, closed=None)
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
        cash=state["cash"],
        active=len(active),
        locked=sum(o["cost"] for o in active),
        pnl=sum(i["pnl"] for i in days),
        drawdown=state["drawdown"],
        strategies=strategies,
        days=days[:90],
        orders=list(reversed(state["orders"][-100:])),
        today=day(now),
    )
