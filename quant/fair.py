"""Isolated proxy-price research. Never substitute the exchange for the settlement oracle."""

import math
import time
from concurrent.futures import ThreadPoolExecutor
from statistics import NormalDist
from . import feed, lab, rapid, signals, trial_risk
from .rapid_stream import reason

URL = "https://data-api.binance.vision/api/v3/klines"
SAMPLES = 90
MIN_EDGE = 0.08
WINDOW = 25


def candles(coin, cut):
    if coin not in rapid.COINS:
        raise ValueError("unknown symbol")
    raw = feed.read(URL, dict(symbol=coin + "USDT", interval="1m", limit=SAMPLES + 1, endTime=cut * 1000 - 1))
    closes = {}
    for r in raw:
        end = int(r[0]) // 1000 + 60
        prices = [float(v) for v in r[1:5]]
        if end > cut or end % 60 or int(r[0]) != (end - 60) * 1000 or int(r[6]) != end * 1000 - 1 or end in closes:
            raise ValueError("unexpected candle")
        if not all(math.isfinite(x) and x > 0 for x in prices) or not 0 < float(r[5]) < 1e15:
            raise ValueError("invalid price")
        if not prices[2] <= min(prices[0], prices[3]) <= max(prices[0], prices[3]) <= prices[1]:
            raise ValueError("price outside bar")
        closes[end] = (prices[3], sum(prices) / 4)
    if sorted(closes) != list(range(cut - 60 * SAMPLES, cut + 1, 60)):
        raise ValueError("incomplete history")
    return closes


def estimate(m, data, cut):
    # Close-to-close realized variance with a short-term EWMA stress estimate.
    start = m["start"]
    left = (m["end"] - cut) / 60
    if not start < cut or left < 1 or m["end"] - start != m["minutes"] * 60 or max(data) != cut:
        return
    p = [data[t][0] for t in range(cut - 60 * SAMPLES, cut + 1, 60)]
    sq = [math.log(y / x) ** 2 for x, y in zip(p, p[1:])]
    rv = math.sqrt(sum(sq) / SAMPLES)
    fast = rv**2
    for v in sq:
        fast = 0.94 * fast + 0.06 * v
    sigma = max(rv, math.sqrt(fast))
    if not 0.00001 < sigma < 0.03:
        return
    ref = data[start][1]
    move = math.log(p[-1] / ref)
    # Approximate the opening TWAP by the preceding minute's OHLC mean.
    # Under a log random walk the final 1-minute average has variance (left-2/3)*sigma^2.
    # Reserve an extra minute of uncertainty for proxy and timing errors.
    z = move / (sigma * math.sqrt(left - 2 / 3 + 1))
    prob = 0.5 + 0.8 * (NormalDist().cdf(z) - 0.5)
    return dict(
        at=cut,
        coin=m["coin"],
        minutes=m["minutes"],
        end=m["end"],
        reference=ref,
        spot=p[-1],
        rv=rv * math.sqrt(365 * 1440),
        ewma=math.sqrt(fast * 365 * 1440),
        p=prob,
    )


def choice(m, row, books, now):
    if not 0 <= now - row["at"] <= WINDOW or m["end"] <= now + 30 or m["end"] != row["end"]:
        return
    options = []
    for i, p in enumerate((row["p"], 1 - row["p"])):
        leg = signals.quote(m, i, books, now, 5)
        if not leg or not 0 <= now - leg["ts"] <= 3:
            return
        options.append(dict(leg, model=row, edge=p - leg["cost"] / 5))
    if abs(options[0]["ts"] - options[1]["ts"]) > 1:
        return
    return max(options, key=lambda l: l["edge"])


class Fair:
    def __init__(self):
        self.cut = 0
        self.checked = 0
        self.rows = []
        self.errors = {}
        self.last = 0
        self.done = set()
        self.previous = {}

    def __call__(self, db):
        now = time.time()
        cut = int(now) // 60 * 60
        if now - cut >= 1 and now - cut < WINDOW and self.cut != cut:
            self.errors = {}
            self.previous = {}
            self.done = set()
            self.cut = cut
            self.rows = []
            with ThreadPoolExecutor(max_workers=3) as pool:
                jobs = {c: pool.submit(candles, c, cut) for c in rapid.COINS}
                for c, j in jobs.items():
                    try:
                        data = j.result()
                        for m in getattr(db, "stream_markets", {}).values():
                            if (
                                m["coin"] != c
                                or m.get("oracle")
                                != f"https://data.chain.link/streams/{c.lower()}-usd-twap-60s-streams"
                                or m["slug"] not in rapid.slots(cut)
                            ):
                                continue
                            row = estimate(m, data, cut)
                            if row:
                                self.rows.append((m, row))
                    except Exception as exc:
                        self.errors[c] = reason(exc)
        now = time.time()
        current = {}
        rows = []
        for m, row in self.rows:
            slug = m["slug"]
            best = choice(m, row, getattr(db, "stream_marks", {}), now)
            state = "已记录" if slug in self.done else ("快照已过期" if now - row["at"] > WINDOW else "待报价")
            display = dict(row)
            if best and slug not in self.done:
                self.checked += 1
                display.update(side=best["side"], edge=best["edge"], ask=best["cost"] / 5)
                state = "观察"
                if best["edge"] >= MIN_EDGE:
                    state = "待复核"
                    t, prev = self.previous.get(slug, (0, None))
                    if (
                        prev
                        and 1 <= now - t <= 6
                        and prev["ts"] < best["ts"]
                        and prev["token"] == best["token"]
                        and best["cost"] <= prev["cost"]
                    ):
                        key = "fair" + str(m["minutes"])
                        prob = row["p"] if best["side"] == "Up" else 1-row["p"]
                        state = trial_risk.check(db, key, m, db.stream_marks, now, best, prob)
                        if not state:
                            ok = lab.record(db, key, slug, now, best["cost"], best)
                            if ok:
                                self.done.add(slug)
                            state = "模拟成交" if ok else "重复或受限"
                    else:
                        current[slug] = (now, best)
            rows.append(dict(display, status=state))
        self.previous = current
        if now - self.last >= 4:
            self.last = now
            lab.publish(db, "fair", asOf=self.cut, rows=rows, errors=self.errors, checks=self.checked)
