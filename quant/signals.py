"""Detect candidates and price whole paper orders against visible asks."""

import math
from itertools import combinations

from .model import predict

SHARES = 20
PAIR_SIZES = (SHARES, 10, 5)
MAX_ORDER = 10.0
MIN_MODEL_EDGE = 0.05
MIN_PAIR_EDGE = 0.005
BUFFER = 0.001  # additional execution cost per share per leg
PAIR = "同市场合并"
CROSS = "互斥事件"
MODEL = "概率偏差"
STRATEGIES = (PAIR, CROSS, MODEL)


def quote(m, side, books, now, qty=SHARES):
    token = m["tokens"][side]
    book = books.get(token)
    if (
        m["end"] <= now
        or not book
        or m["rate"] is None
        or not -2 <= now - book["ts"] <= 30
        or not 0 < book["minimum"] <= qty
    ):
        return None
    left = qty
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
        qty=qty,
        price=total / qty,
        fee=fee,
        cost=total + fee + BUFFER * qty,
    )


def packet(kind, event, legs, value=1.0):
    if any(not leg for leg in legs) or len({leg["token"] for leg in legs}) != len(legs):
        return None
    if max(leg["ts"] for leg in legs) - min(leg["ts"] for leg in legs) > 3:
        return None
    key = kind + ":" + ",".join(sorted(leg["id"] for leg in legs))
    cost = sum(leg["cost"] for leg in legs)
    qty = legs[0]["qty"]
    if any(x["qty"] != qty for x in legs):
        return None
    edge = value - cost / qty
    return dict(
        key=key,
        kind=kind,
        event=event,
        legs=legs,
        qty=qty,
        cost=round(cost, 6),
        fee=round(sum(leg["fee"] for leg in legs), 6),
        edge=edge,
        value=value,
        eligible=edge >= (MIN_MODEL_EDGE if kind == MODEL else MIN_PAIR_EDGE),
    )


def capped_quote(m, side, books, now, full):
    """Reprice the actual clip, including depth, minimums and fee rounding."""
    for qty in PAIR_SIZES:
        leg = full if qty == SHARES else quote(m, side, books, now, qty)
        if leg and leg["cost"] <= MAX_ORDER:
            return leg
    return None


def pair_rank(pair):
    # Rank tradable clips by total gain, diagnostic quotes by per-share edge.
    if pair["eligible"]:
        return (True, pair["qty"] - pair["cost"])
    return (False, pair["edge"])


def best_pair(m, books, now, a, b):
    best = None
    for qty in PAIR_SIZES:
        legs = [a, b] if qty == SHARES else [quote(m, s, books, now, qty) for s in (0, 1)]
        candidate = packet(PAIR, m["event"], legs)
        if not candidate or candidate["cost"] > MAX_ORDER:
            continue
        if best is None or pair_rank(candidate) > pair_rank(best):
            best = candidate
    return best


def scan(markets, books, now, models, evidence=None):
    pairs, groups, projections = [], {}, []
    quoted = 0
    for m in markets:
        a, b = (quote(m, side, books, now) for side in (0, 1))
        pair = best_pair(m, books, now, a, b)
        if pair:
            quoted += 1
            pairs.append(pair)
        if m["neg"] and b:
            groups.setdefault((m["event"], m["neg"]), []).append((m, b))
        if m["category"] and m["sides"] == ["Yes", "No"]:
            a = capped_quote(m, 0, books, now, a)
            b = capped_quote(m, 1, books, now, b)
            if not a or not b:
                continue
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
                leg, value = max(
                    ((a, p), (b, 1 - p)),
                    key=lambda x: x[1] - x[0]["cost"] / x[0]["qty"],
                )
                side = leg["side"]
                track = (evidence or {}).get(m["category"], {}).get(side, {})
                midpoint = mid if side == "Yes" else 1 - mid
                # Never reverse a signal just because the selected side was overconfident.
                adjusted = value - min(max(0, value - midpoint), track.get("bias", 0))
                trade = packet(MODEL, m["event"], [leg], adjusted)
                trade.update(group=m["category"], raw=value, proven=track.get("passed", False))
                forecast.update(
                    edge=trade["edge"],
                    side=side,
                    raw_probability=p,
                    probability=adjusted if side == "Yes" else 1 - adjusted,
                )
                if not 20 * 3600 <= m["end"] - now <= 28 * 3600:
                    forecast["status"] = "时距不符"
                elif now - model.get("updated", 0) > 86400:
                    forecast["status"] = "模型过期"
                elif model.get("ready") and model.get("version") == 2:
                    if value - leg["cost"] / leg["qty"] >= MIN_MODEL_EDGE:
                        trade["observe"] = True
                        if not trade["eligible"]:
                            forecast["status"] = "校正后价差不足"
                        elif not trade["proven"]:
                            # Only a lack of independent samples admits a pilot.
                            # Failed or stale forward evidence stays observation-only.
                            trade["pilot"] = not track or track.get("pilot", False)
                            forecast["status"] = (
                                "验证期试单待复核"
                                if trade["pilot"]
                                else track.get("reason", "仅观察")
                            )
                        else:
                            forecast["status"] = "待风控复核"
                        forecast["event"] = trade["event"]
                        pairs.append(trade)
                    else:
                        forecast["status"] = "价差不足"
                else:
                    forecast["status"] = "仅观察"
            projections.append(forecast)
    for (event, _), group in groups.items():
        # Two mutually exclusive named outcomes cannot both resolve YES.
        for (m, left), (n, right) in combinations(group, 2):
            if m["condition"] != n["condition"] and m["outcome"] != n["outcome"]:
                pair = packet(CROSS, event, [left, right])
                if pair:
                    pairs.append(pair)
    return sorted(pairs, key=lambda x: -x["edge"]), projections, quoted


def confirmed(first, second, *, observation=False):
    flag = "observe" if observation else "eligible"
    return (
        second
        and first.get(flag)
        and second.get(flag)
        and len(first["legs"]) == len(second["legs"])
        and first["qty"] == second["qty"]
        and first["key"] == second["key"]
        and second["event"] == first["event"]
        and second["cost"] <= first["cost"]
        and all(
            a["token"] == b["token"] and a["ts"] < b["ts"] and b["cost"] <= a["cost"]
            for a, b in zip(first["legs"], second["legs"])
        )
    )
