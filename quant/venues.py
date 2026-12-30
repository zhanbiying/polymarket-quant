"""Paired spread study. Different oracles can produce a double loss."""

import math
import re
import time
from . import feed, lab, signals
from .rapid_stream import reason

URL = "https://external-api-read.kalshi.com/trade-api/v2/markets"
COINS = {"BTC": "BRTI", "ETH": "ETHUSDRTI"}
# Written by the local rapid data thread, one immutable snapshot per instrument.
tape = {}


def observe(m, books):
    coin = m["coin"]
    if (
        coin in COINS
        and m["minutes"] == 15
        and m.get("oracle") == f"https://data.chain.link/streams/{coin.lower()}-usd-twap-60s-streams"
    ):
        tape[coin] = (m, {t: books[t] for t in m["tokens"]})


def matches(m, k):
    coin = m["coin"]
    rule = k.get("rules_primary", "")
    return (
        k.get("status") == "active"
        and k.get("strike_type") == "greater_or_equal"
        and re.fullmatch("KX" + coin + "15M-[A-Z0-9-]+", k["ticker"])
        and feed.epoch(k["open_time"]) == m["start"]
        and feed.epoch(k["close_time"]) == m["end"]
        and COINS[coin] in rule
        and "sixty seconds" in rule
        and "at least" in rule
    )


def price(m, books, fp, now, requested):
    if not 0 <= now - requested <= 3 or m["end"] < now + 60 or m["start"] > now:
        return
    choices = []
    for i, field in enumerate(("yes_dollars", "no_dollars")):
        # Buy opposite Kalshi outcome at the complement of its opposing bid.
        leg = signals.quote(m, i, books, now, 5)
        if not leg or not 0 <= now - leg["ts"] <= 3 or not fp.get(field):
            continue
        bid, depth = max((float(a), float(b)) for a, b in fp[field])
        if not 0 < bid < 1 or depth < 50:
            continue
        ask = round(1 - bid, 6)
        fee = math.ceil(0.07 * 5 * ask * (1 - ask) * 100 - 1e-9) / 100
        cost = leg["cost"] + ask * 5 + fee + 0.005
        choices.append(dict(poly=leg, side=("no", "yes")[i], ask=ask, fee=fee, cost=cost, gap=1 - cost / 5))
    return max(choices, key=lambda q: q["gap"], default=None)


def result(q, k):
    if k.get("ticker") != q["ticker"] or k.get("status") != "finalized" or feed.epoch(k["close_time"]) != q["end"]:
        return
    value = k.get("settlement_value_dollars")
    if value is None or not 0 <= float(value) <= 1:
        return
    yes = float(value)
    actual = feed.payout(q["poly"])
    if actual is not None:
        return 5 * (actual + (yes if q["side"] == "yes" else 1 - yes)) - q["cost"]


def close(db):
    for key, q, _ in lab.pending(db, "spread"):
        if q["end"] <= time.time():
            pnl = result(q, feed.read(URL + "/" + q["ticker"])["market"])
            if pnl is not None:
                lab.settle(db, "spread", key, time.time(), pnl)
    lab.publish(db, "venueClose", missing=len(lab.pending(db, "spread")))


class Spreads:
    def __init__(self):
        self.contracts = {}
        self.previous = {}

    def __call__(self, db):
        rows = []
        errors = []
        for coin in COINS:
            if coin not in tape:
                continue
            m, books = tape[coin]
            if m["end"] < time.time() + 60 or min(b["ts"] for b in books.values()) < time.time() - 6:
                continue
            try:
                key = m["slug"]
                k = self.contracts.get(coin)
                if not k or not matches(m, k):
                    universe = feed.read(URL, dict(status="open", series_ticker="KX" + coin + "15M", limit=4))
                    k = next((v for v in universe["markets"] if matches(m, v)), None)
                    if not k:
                        continue
                    self.contracts[coin] = k
                start = time.time()
                fp = feed.read(URL + "/" + k["ticker"] + "/orderbook", dict(depth=2))["orderbook_fp"]
                current, books = tape[coin]
                now = time.time()
                q = price(current, books, fp, now, start) if current["slug"] == key else None
                old = self.previous.pop(coin, None)
                if not q:
                    continue
                q.update(ticker=k["ticker"], end=m["end"], at=now)
                rows.append(
                    dict(
                        coin=coin, side=q["side"], poly=q["poly"]["price"], ask=q["ask"], gap=q["gap"], end=m["end"]
                    )
                )
                if q["gap"] < 0.05:
                    continue
                if (
                    old
                    and old["ticker"] == q["ticker"]
                    and old["side"] == q["side"]
                    and 1 <= now - old["at"] <= 35
                    and old["poly"]["ts"] < q["poly"]["ts"]
                    and q["cost"] <= old["cost"]
                ):
                    lab.record(db, "spread", key, now, q["cost"], q)
                self.previous[coin] = q
            except Exception as exc:
                errors.append(reason(exc))
        lab.publish(db, "spread", rows=rows, error=errors[0] if errors else None, **lab.summary(db, "spread"))
