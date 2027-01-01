"""Non-binding mark-to-bid estimates. No balance changes or synthetic closes."""

from collections import defaultdict
import json
import math
import time
from . import feed, lab, ledger, signals, venues, experiments
from .rapid_stream import reason


def liquidation(leg, book, now):
    """Only show a mark if a full exit fits inside 10% of the recent bid depth."""
    rate = leg.get("rate")
    qty = leg.get("qty", 0)
    if (
        not book
        or rate is None
        or not 0 <= rate <= 1
        or leg.get("end", 0) <= now
        or not -1 <= now - book["ts"] <= 6
        or not 0 < book["minimum"] <= qty
    ):
        return None
    remaining, value = qty, 0
    for p, volume in book["bids"]:
        if not 0 < p < 1 or not 0 < volume < 1e12:
            return None
        take = min(remaining, 0.1 * volume)
        value += take * p - math.ceil(take * rate * p * (1 - p) * 1e5) / 1e5
        remaining -= take
        if remaining < 1e-9:
            return max(0, value - signals.BUFFER * qty)
    return None


def legs(item):
    if "poly" in item:
        return [item["poly"]]
    return item.get("legs") or [item]


def pending(db, opened=None):
    if opened is None:
        opened = db.execute("SELECT strategy,identity,cost,details FROM lab_trades WHERE closed IS NULL", many=True)
    for k, identity, cost, data in opened:
        yield k, identity, cost, json.loads(data)
    for o in ledger.pending(db.get("ledger", ledger.empty())):
        yield "normal", o["key"], o["cost"], o
    for (payload,) in db.execute("SELECT payload FROM rapid_rounds WHERE filled=1 AND closed IS NULL", many=True):
        m = json.loads(payload)
        yield (
            "rapid",
            m["slug"],
            m["order"]["cost"],
            dict(m["order"], end=m["end"], condition=m["condition"], minutes=m["minutes"]),
        )


def refresh(db):
    # Secondary polling stays off the rapid prediction and settlement threads.
    markets = {}
    kalshi = {}
    errors = []
    for k, _, _, o in pending(db):
        for leg in legs(o):
            if leg.get("end", 0) <= time.time() or not leg.get("token") or leg.get("rate") is None:
                continue
            t = leg["token"]
            if t not in getattr(db, "stream_marks", {}) and t not in getattr(db, "pair_marks", {}):
                markets[t] = dict(tokens=[t], condition=leg["condition"])
        if k == "spread" and o["end"] > time.time():
            try:
                start = time.time()
                book = feed.read(venues.URL + "/" + o["ticker"] + "/orderbook", dict(depth=2))["orderbook_fp"]
                if time.time() - start <= 3:
                    kalshi[o["ticker"]] = (start, book)
            except Exception as exc:
                errors.append(reason(exc))
    db.kalshi_marks = kalshi
    db.rest_marks = feed.books(list(markets.values())) if markets else {}
    lab.publish(db, "markFeed", error=errors[0] if errors else None)


def floating(item, cost, books, kalshi, now):
    total = 0
    for leg in legs(item):
        value = liquidation(leg, books.get(leg.get("token")), now)
        if value is None:
            return None
        total += value
    if "poly" in item:
        at, other = kalshi.get(item["ticker"], (0, {}))
        if not 0 <= now - at <= 6:
            return None
        p, q = max(((float(a), float(b)) for a, b in other.get(item["side"] + "_dollars", [])), default=(0, 0))
        if not 0 < p < 1 or q < 50:
            return None
        total += 5 * p - math.ceil(0.07 * 5 * p * (1 - p) * 100) / 100 - 0.005
    return round(total - cost, 6)


def publish(db):
    now = time.time()
    books = {}
    for source in ("stream_marks", "pair_marks", "rest_marks"):
        for t, b in getattr(db, source, {}).items():
            if b["ts"] >= books.get(t, {}).get("ts", 0):
                books[t] = b
    exposures = defaultdict(list)
    marks = {}
    # Read realized and open balances together so a concurrent close cannot count twice.
    totals, opened = {}, []
    for k, n, wins, pnl, identity, cost, data in db.execute(
        """
        SELECT strategy,count(*),sum(CASE WHEN pnl>0 THEN 1 ELSE 0 END),sum(pnl),NULL,NULL,NULL
        FROM lab_trades WHERE closed IS NOT NULL GROUP BY strategy
        UNION ALL
        SELECT strategy,NULL,NULL,NULL,identity,cost,details FROM lab_trades WHERE closed IS NULL""",
        many=True,
    ):
        if identity is None:
            totals[k] = n, wins, pnl
        else:
            opened.append((k, identity, cost, data))
    for key, identity, cost, item in pending(db, opened):
        try:
            value = floating(item, cost, books, getattr(db, "kalshi_marks", {}), now)
        except (KeyError, TypeError, ValueError, ArithmeticError):
            value = None
        exposures[key].append((cost, value))
        marks[key, identity] = value
        if key == "rapid":
            exposures["fast" + str(item["minutes"])].append((cost, value))
        elif key == "normal":
            exposures["v3_pair" if item["kind"] == signals.PAIR else "v3_model"].append((cost, value))
    rows = {}
    for key in dict.fromkeys([*experiments.NAMES, "weather", "normal", "rapid", *totals, *exposures]):
        positions = exposures[key]
        missing = sum(p is None for _, p in positions)
        floating_pnl = None if missing else round(sum(p for _, p in positions), 6)
        locked = round(sum(c for c, _ in positions), 6)
        data = dict(pending=len(positions), locked=locked, missing=missing, floating=floating_pnl)
        if key not in ("normal", "rapid", "v3_model", "v3_pair", "fast5", "fast15"):
            n, wins, pnl = totals.get(key, (0, 0, 0))
            data.update(
                initial=ledger.INITIAL,
                closed=n,
                wins=wins,
                pnl=round(pnl, 6),
                cash=round(ledger.INITIAL + pnl - locked, 6),
                equity=None if missing else round(ledger.INITIAL + pnl + floating_pnl, 6),
            )
        rows[key] = data
    recent = []
    for k, i, t, c, closed, pnl, d in db.execute(
        """SELECT strategy,identity,opened,cost,closed,pnl,details FROM lab_trades
        ORDER BY opened DESC,strategy,identity LIMIT 60""",
        many=True,
    ):
        o = json.loads(d)
        leg = legs(o)[0]
        recent.append(
            dict(
                key=k,
                id=i,
                opened=t,
                cost=c,
                closed=closed,
                pnl=pnl,
                side=leg.get("side", "—") if "legs" not in o else "组合",
                qty=leg.get("qty"),
                title=leg.get("title", i),
                end=leg.get("end"),
                price=leg.get("price"),
                floating=marks.get((k, i)),
            )
        )
    lab.publish(db, "balances", rows=rows, recent=recent, atQuotes=int(now))
