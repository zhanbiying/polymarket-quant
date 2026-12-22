"""Detect candidates and price whole paper orders against visible asks."""

import math
from itertools import combinations

from .model import predict

SHARES = 20
BUFFER = 0.001  # additional execution cost per share per leg
PAIR = "同市场合并"
CROSS = "互斥事件"
MODEL = "概率偏差"
STRATEGIES = (PAIR, CROSS, MODEL)


def quote(m, side, books, now):
    token = m["tokens"][side]
    book = books.get(token)
    if (
        m["end"] <= now
        or not book
        or m["rate"] is None
        or not -2 <= now - book["ts"] <= 30
        or not 0 < book["minimum"] <= SHARES
    ):
        return None
    left = SHARES
    total = fee = 0.0
    for price, depth in book["asks"]:
        fill = min(left, depth * 0.10)
        total += fill * price
        fee += math.ceil(fill * price * (1 - price) * m["rate"] * 1e5) / 1e5
        left -= fill
        if left < 1e-9:
            break
    if left > 1e-9:
        return None
    return dict(
        id=m["id"],
        condition=m["condition"],
        title=m["title"],
        ts=book["ts"],
        side=m["sides"][side],
        token=token,
        end=m["end"],
        slug=m["slug"],
        price=total / SHARES,
        fee=fee,
        cost=total + fee + BUFFER * SHARES,
    )


def packet(kind, event, legs, value=1.0):
    if any(not leg for leg in legs) or len({l["token"] for l in legs}) != len(legs):
        return None
    if max(l["ts"] for l in legs) - min(l["ts"] for l in legs) > 3:
        return None
    key = kind + ":" + ",".join(sorted(l["id"] for l in legs))
    cost = sum(l["cost"] for l in legs)
    edge = value - cost / SHARES
    return dict(
        key=key,
        kind=kind,
        event=event,
        legs=legs,
        qty=SHARES,
        cost=round(cost, 6),
        fee=round(sum(l["fee"] for l in legs), 6),
        edge=edge,
        value=value,
        eligible=edge >= (0.05 if kind == MODEL else 0.005),
    )


def scan(markets, books, now, models):
    pairs, groups, projections = [], {}, []
    quoted = 0
    for m in markets:
        a, b = (quote(m, side, books, now) for side in (0, 1))
        if a and b:
            quoted += 1
            pair = packet(PAIR, m["event"], [a, b])
            if pair:
                pairs.append(pair)
        if m["neg"] and b:
            groups.setdefault((m["event"], m["neg"]), []).append((m, b))
        if m["category"] and m["sides"] == ["Yes", "No"] and a and b:
            model = models.get(m["category"], {})
            book = books[m["tokens"][0]]
            if not book["bids"]:
                continue
            mid = (book["bids"][0][0] + book["asks"][0][0]) / 2
            p = predict(model, mid) if "slope" in model else None
            forecast = dict(
                title=m["title"],
                group=m["category"],
                midpoint=mid,
                probability=p,
                end=m["end"],
                slug=m["slug"],
                status=model.get("status", "待训练"),
            )
            if p is not None:
                leg, value = max(((a, p), (b, 1 - p)), key=lambda x: x[1] - x[0]["cost"] / SHARES)
                trade = packet(MODEL, m["event"], [leg], value)
                forecast.update(edge=trade["edge"], side=leg["side"])
                if not 20 * 3600 <= m["end"] - now <= 28 * 3600:
                    forecast["status"] = "时距不符"
                elif now - model.get("updated", 0) > 86400:
                    forecast["status"] = "模型过期"
                elif model["ready"]:
                    forecast["status"] = "待复核" if trade["eligible"] else "价差不足"
                    pairs.append(trade)
            projections.append(forecast)
    for (event, _), group in groups.items():
        # Two mutually exclusive named outcomes cannot both resolve YES.
        for (m, left), (n, right) in combinations(group, 2):
            if m["condition"] != n["condition"] and m["outcome"] != n["outcome"]:
                pair = packet(CROSS, event, [left, right])
                if pair:
                    pairs.append(pair)
    return sorted(pairs, key=lambda x: -x["edge"]), projections, quoted


def confirmed(first, second):
    return (
        second
        and first["eligible"]
        and second["eligible"]
        and first["key"] == second["key"]
        and second["event"] == first["event"]
        and second["cost"] <= first["cost"]
        and all(
            a["token"] == b["token"] and a["ts"] < b["ts"] and b["cost"] <= a["cost"]
            for a, b in zip(first["legs"], second["legs"])
        )
    )
