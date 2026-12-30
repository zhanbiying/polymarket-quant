"""Forward observations: one confirmed, costed quote per event, never account cash."""

from collections import defaultdict
from math import sqrt

DAY = 86400
MIN_EVENTS = 60
MIN_DAYS = 14
WINDOW = 90
DELAY = 3
PRIOR = 30


def day(ts):
    return int((ts + 8 * 3600) // DAY)


def resolve(rows, now, lookup):
    # Bounded work, oldest retry first. Keep missing settlements visible.
    due = sorted(
        (x for x in rows.values() if x.get("closed") is None and x["leg"]["end"] <= now),
        key=lambda x: x.get("checked", 0),
    )
    for x in due[:12]:
        x["checked"] = now
        payout = lookup(x["leg"])
        if payout in (0, 0.5, 1):
            x.update(closed=now, payout=payout)


def observe(rows, order, now):
    rows.setdefault(
        order["event"],
        dict(
            group=order["group"],
            leg=order["legs"][0],
            qty=order["qty"],
            cost=order["cost"],
            raw=order["raw"],
            forecast=order["value"],
            opened=now,
            closed=None,
            selected=order["eligible"],
        ),
    )


def report(rows, now):
    grouped = defaultdict(list)
    for x in rows.values():
        if 0 <= day(now) - day(x["opened"]) < WINDOW:
            grouped[(x["group"], x["leg"]["side"])].append(x)
    result = {}
    for (group, side), cohort in grouped.items():
        mature = [x for x in cohort if day(now) - day(x["opened"]) >= DELAY]
        done = [x for x in mature if x["closed"] is not None and x["closed"] <= now]
        # Keep rejected quotes for calibration, but never count them as qualifying trades.
        bias = max(0, sum(x["raw"] - x["payout"] for x in done) / (len(done) + PRIOR))
        unresolved = len(mature) - len(done)
        waiting = len(cohort) - len(done)
        done = [x for x in done if x["selected"]]
        n = len(done)
        by_day = defaultdict(list)
        for x in done:
            by_day[day(x["opened"])].append(x["payout"] - x["cost"] / x["qty"])
        days = len(by_day)
        gains = [sum(values) / len(values) for values in by_day.values()]
        mean = sum(gains) / days if days else None
        # Equal weight per opening day. A stress margin, not a confidence guarantee.
        lower = None
        if days > 1:
            lower = mean - 2 * sqrt(sum((x - mean) ** 2 for x in gains) / (days * (days - 1)))
        pnl = sum(x["payout"] * x["qty"] - x["cost"] for x in done)
        passed = pilot = False
        if unresolved:
            reason = "等待结算完整"
        elif n < MIN_EVENTS or days < MIN_DAYS:
            reason = "积累独立事件"
            # Validation samples cannot spend account cash.
        elif day(now) - max(by_day) > MIN_DAYS:
            reason = "近期样本不足"
        elif pnl <= 0 or lower <= 0:
            reason = "扣费后优势不足"
        else:
            passed = True
            reason = "前瞻验证通过"
        result.setdefault(group, {})[side] = dict(
            count=n,
            days=days,
            waiting=waiting,
            overdue=unresolved,
            pnl=round(pnl, 6),
            lower=lower,
            bias=bias,
            reason=reason,
            passed=passed,
            pilot=pilot,
            forecast=sum(x["forecast"] for x in done) / n if n else None,
            actual=sum(x["payout"] for x in done) / n if n else None,
        )
    return result
