"""Spot-lead paper strategy: price the settlement from live spot vs opening reference.

Public research only. No wallet, no order routing. The signal is conservative:
it accounts for the 60s TWAP settlement, Binance/Chainlink basis, visible ask
and taker fee, and refuses to enter in the final seconds or on stale quotes.
"""

import json
import math
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from itertools import pairwise
from statistics import NormalDist

from . import fair, feed, lab, rapid, trial_risk
from .rapid_stream import reason

SPOT_URL = "https://data-api.binance.vision/api/v3/ticker/price"
SHRINK = 0.8
BASIS = 0.0007          # 7bp conservative allowance for Binance/Chainlink basis and TWAP timing
MIN_MOVE = 0.0010       # 10bp spot move before considering a directional bet
MIN_LEFT = 45           # seconds before expiry: skip the final-seconds / latency window
MAX_SPOT_AGE = 4        # seconds
MAX_REF_AGE = 120       # seconds since opening reference was fetched
MIN_EDGE = rapid.MIN_EDGE
CONFIRM_MIN = 1
CONFIRM_MAX = 6
KEYS = {f"spot_lead_{m}": f"现货领先 · {m} 分钟" for m in rapid.MINUTES}


def spot_prices():
    """One compact batch request for all supported spot symbols."""
    symbols = json.dumps([c + "USDT" for c in rapid.COINS], separators=(",", ":"))
    url = SPOT_URL + "?symbols=" + urllib.parse.quote(symbols, safe="")
    rows = feed.read(url)
    prices = {}
    for row in rows:
        symbol, price = row.get("symbol"), row.get("price")
        coin = symbol[:-4] if symbol and symbol.endswith("USDT") else None
        if coin in rapid.COINS:
            value = float(price)
            if math.isfinite(value) and value > 0:
                prices[coin] = value
    return prices


def volatility(data, cut):
    """Per-minute log-return sigma, with the same EWMA stress term as fair.py."""
    p = [data[t][0] for t in range(cut - 60 * fair.SAMPLES, cut + 1, 60)]
    sq = [math.log(y / x) ** 2 for x, y in pairwise(p)]
    rv = math.sqrt(sum(sq) / fair.SAMPLES)
    fast = rv**2
    for v in sq:
        fast = 0.94 * fast + 0.06 * v
    return max(rv, math.sqrt(fast))


def probability(m, spot, ref, sigma, now, basis=BASIS):
    """P(Up) from the log spot move versus the opening reference and remaining time."""
    left = (m["end"] - now) / 60
    if (
        not m["start"] < now < m["end"]
        or left < 0.5
        or not 0.00001 < sigma < 0.03
        or not spot > 0
        or not ref > 0
        or not math.isfinite(spot + ref + sigma + basis)
        or basis < 0
    ):
        return None
    move = math.log(spot / ref)
    # Variance of the final 1-minute average under a log random walk, plus basis.
    horizon = max(1 / 3, left - 2 / 3 + 1)
    scale = math.sqrt(sigma**2 * horizon + basis**2)
    z = move / scale
    return 0.5 + SHRINK * (NormalDist().cdf(z) - 0.5)


def guard(m, spot, ref, sigma, spot_ts, now):
    """Refuse stale quotes, tiny moves, invalid volatility and late entries."""
    if not 0 <= now - spot_ts <= MAX_SPOT_AGE:
        return "现货报价过期"
    if m["end"] - now < MIN_LEFT or now < m["start"]:
        return "临近截止不进场"
    if not 0.00001 < sigma < 0.03:
        return "波动率异常"
    if not spot > 0 or not ref > 0:
        return "缺少现货基准"
    move = math.log(spot / ref)
    if abs(move) < MIN_MOVE:
        return "现货领先不足"
    return None


def choose(m, books, now, p, min_edge=MIN_EDGE):
    """Pay visible asks, include taker fee, 10% depth participation and buffer."""
    if p is None or not 0 < p < 1:
        return None
    return rapid.choose(m, books, now, p, min_edge)


class Feed:
    """Cached spot prices refreshed by the worker's job pool."""

    def __init__(self):
        self.prices = {}
        self.ts = 0
        self.error = None

    def refresh(self):
        self.prices = spot_prices()
        self.ts = time.time()
        self.error = None
        return self.prices, self.ts

    def accept(self, result):
        self.prices, self.ts = result

    def get(self, coin, now):
        price = self.prices.get(coin)
        if price is None or now - self.ts > MAX_SPOT_AGE:
            return None, 0
        return price, self.ts


class SpotLead:
    """Isolated paper ledger for spot-lead entries with two-quote confirmation."""

    def __init__(self):
        self.refs = {}
        self.pending = {}
        self.done = set()
        self.checked = 0
        self.filled = 0
        self.last = 0
        self.rows = {}
        self.errors = {}

    def reference(self, coin, start):
        key = (coin, start)
        entry = self.refs.get(key)
        if entry and time.time() - entry[2] <= MAX_REF_AGE:
            return entry[0], entry[1]
        data = fair.candles(coin, start)
        ref, sigma = data[start][1], volatility(data, start)
        self.refs[key] = (ref, sigma, time.time())
        if len(self.refs) > 40:
            for old in [k for k, v in self.refs.items() if time.time() - v[2] > MAX_REF_AGE]:
                self.refs.pop(old, None)
        return ref, sigma

    def prepare(self, expected):
        """Warm opening references off the tick path for the current slots."""
        pairs = {(coin, start) for coin, _, start in expected.values()}
        with ThreadPoolExecutor(max_workers=3) as pool:
            jobs = {p: pool.submit(self.reference, *p) for p in pairs if p not in self.refs or time.time() - self.refs[p][2] > MAX_REF_AGE - 30}
            for p, job in jobs.items():
                try:
                    job.result()
                    self.errors.pop(str(p), None)
                except Exception as exc:
                    self.errors[str(p)] = reason(exc)

    def observe(self, db, m, books, now, feed_state):
        key = f"spot_lead_{m['minutes']}"
        slug = m["slug"]
        spot, spot_ts = feed_state.get(m["coin"], now)
        state = "等待现货报价"
        if spot is not None:
            entry = self.refs.get((m["coin"], m["start"]))
            if not entry or now - entry[2] > MAX_REF_AGE:
                state = "等待现货基准"
            else:
                try:
                    ref, sigma = entry[0], entry[1]
                    blocked = guard(m, spot, ref, sigma, spot_ts, now)
                    if blocked:
                        state = blocked
                    else:
                        state = self._quote(db, key, m, books, now, spot, ref, sigma)
                except Exception as exc:
                    state = "现货基准重试中"
                    self.errors[m["coin"]] = reason(exc)
        self.rows[slug] = dict(
            coin=m["coin"], minutes=m["minutes"], end=m["end"], spot=spot, status=state
        )
        return state

    def _quote(self, db, key, m, books, now, spot, ref, sigma):
        slug = m["slug"]
        if slug in self.done:
            return "已记录"
        p = probability(m, spot, ref, sigma, now)
        leg = choose(m, books, now, p)
        if not leg:
            return "净优势或深度不足"
        self.checked += 1
        state = "等待双边新报价"
        t, prev = self.pending.get(slug, (0, None))
        if (
            prev
            and CONFIRM_MIN <= now - t <= CONFIRM_MAX
            and prev["ts"] < leg["ts"]
            and prev["token"] == leg["token"]
            and leg["cost"] / leg["qty"] <= prev["cost"] / prev["qty"]
        ):
            why = trial_risk.check(db, key, m, books, now, leg, p if leg["side"] == "Up" else 1-p)
            if why:
                self.pending.pop(slug, None)
                return why
            details = dict(
                leg,
                id=m["id"],
                condition=m["condition"],
                slug=slug,
                title=m["title"],
                end=m["end"],
                prob=round(p if leg["side"] == "Up" else 1-p, 6),
                upProbability=round(p, 6),
                spot=spot,
                ref=ref,
                sigma=sigma,
                model="现货领先",
                tokens=m["tokens"],
                coin=m["coin"],
                minutes=m["minutes"],
            )
            if lab.record(db, key, slug, now, leg["cost"], details):
                self.done.add(slug)
                self.filled += 1
                state = "模拟成交"
            else:
                state = "暂停、重复或达到上限"
            self.pending.pop(slug, None)
        elif slug not in self.done:
            self.pending[slug] = (now, leg)
        return state

    def publish(self, db):
        active = rapid.slots(time.time())
        self.done.intersection_update(active)
        self.pending = {k: v for k, v in self.pending.items() if k in active}
        self.rows = {k: v for k, v in self.rows.items() if k in active}
        lab.publish(
            db,
            "spotLead",
            keys=KEYS,
            checked=self.checked,
            filled=self.filled,
            errors=self.errors,
            rows=list(self.rows.values())[-12:],
        )
