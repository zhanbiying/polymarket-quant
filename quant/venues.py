"""Paired spread study. Different oracles can produce a double loss."""

from concurrent.futures import ThreadPoolExecutor
import math
import re
import time
from . import feed, lab, signals
from .rapid_stream import reason

from .rapid import COINS as SYMBOLS

URL = "https://external-api-read.kalshi.com/trade-api/v2/markets"
COINS = {s: ("BRTI" if s == "BTC" else s + "USDRTI") for s in SYMBOLS}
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
        and re.search(r"\b" + COINS[coin] + r"\b", rule)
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
        if not 0 < bid < 1 or not 50 <= depth < 1e12:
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
    errors = []
    for key, q, _ in lab.pending(db, "spread"):
        if q["end"] <= time.time():
            try:
                pnl = result(q, feed.read(URL + "/" + q["ticker"])["market"])
                if pnl is not None:
                    lab.settle(db, "spread", key, time.time(), pnl)
            except Exception as exc:
                errors.append(reason(exc))
    lab.publish(db, "venueClose", missing=len(lab.pending(db, "spread")), error=errors[0] if errors else None)


class Spreads:
    def __init__(self):
        self.contracts = {}
        self.previous = {}

    def check(self, db, coin):
        old = self.previous.pop(coin, None)
        if coin not in tape:
            return "等待场次", None
        m, books = tape[coin]
        if m["end"] < time.time() + 60:
            return "临近截止", None
        if min(b["ts"] for b in books.values()) < time.time() - 6:
            return "行情过期", None
        key = m["slug"]
        k = self.contracts.get(coin)
        if not k or not matches(m, k):
            universe = feed.read(URL, dict(status="open", series_ticker="KX" + coin + "15M", limit=4))
            k = next((v for v in universe["markets"] if matches(m, v)), None)
            if not k:
                return "无同场合约", None
            self.contracts[coin] = k
        start = time.time()
        fp = feed.read(URL + "/" + k["ticker"] + "/orderbook", dict(depth=2))["orderbook_fp"]
        current, books = tape[coin]
        now = time.time()
        if current["slug"] != key or current["condition"] != m["condition"]:
            return "切换场次", None
        q = price(current, books, fp, now, start)
        if not q:
            return "时效或深度不足", None
        q.update(ticker=k["ticker"], end=m["end"], at=now)
        row = dict(
            coin=coin,
            side=q["side"],
            poly=q["poly"]["price"],
            ask=q["ask"],
            gap=q["gap"],
            end=m["end"],
            source=COINS[coin],
            ticker=k["ticker"],
            at=int(now),
            risk=q["cost"],
        )
        status = "观察"
        if q["gap"] >= 0.05:
            status = "等复核"
            if (
                old
                and old["ticker"] == q["ticker"]
                and old["side"] == q["side"]
                and old["poly"]["token"] == q["poly"]["token"]
                and 1 <= now - old["at"] <= 35
                and old["poly"]["ts"] < q["poly"]["ts"]
                and q["poly"]["cost"] <= old["poly"]["cost"]
                and q["ask"] <= old["ask"]
                and q["cost"] <= old["cost"]
            ):
                status = "模拟成交" if lab.record(db, "spread", key, now, q["cost"], q) else "重复或受限"
            self.previous[coin] = q
        return status, row

    def __call__(self, db):
        rows = []
        coverage = {}
        with ThreadPoolExecutor(max_workers=3) as pool:
            jobs = {coin: pool.submit(self.check, db, coin) for coin in COINS}
            for coin, job in jobs.items():
                try:
                    status, row = job.result()
                    coverage[coin] = status
                    if row:
                        rows.append(row)
                except Exception as exc:
                    coverage[coin] = reason(exc)
        now = time.time()
        for row in rows:
            if now - row["at"] > 35:
                coverage[row["coin"]] = "行情过期"
        fresh = [r for r in rows if now - r["at"] <= 35]
        lab.publish(
            db,
            "spread",
            coverage=coverage,
            rows=sorted(fresh, key=lambda r: -r["gap"]),
            **lab.summary(db, "spread"),
        )
