"""Independent, public-data-only short-window paper strategy and accounting."""

import json
import math
from datetime import datetime, timezone, timedelta

from . import feed, signals
from .ledger import INITIAL

COINS = ("BTC", "ETH", "SOL", "XRP", "DOGE", "BNB", "HYPE")
MINUTES = (5, 15)
MAX_OPEN = 7
DAY_STOP = 30
TOTAL_STOP = 100
MIN_EDGE = 0.035
CN = timezone(timedelta(hours=8))


def slots(now):
    return {
        f"{coin.lower()}-updown-{m}m-{start}": (coin, m, start)
        for m in MINUTES
        for start in [int(now) // (60 * m) * (60 * m)]
        for coin in COINS
    }


def discover(raw, expected):
    """Validate exact time interval, side order and identity; never guess token IDs."""
    slug = raw.get("slug")
    if slug not in expected or not all(
        raw.get(k) is True for k in ("active", "acceptingOrders", "enableOrderBook")
    ):
        return
    if raw.get("archived") or raw.get("closed") or raw.get("tradingEligible") is False:
        return
    coin, minutes, start = expected[slug]
    m = feed.market(raw)
    if (
        not m
        or not m["condition"]
        or m["sides"] != ["Up", "Down"]
        or m["end"] != start + 60 * minutes
        or (raw.get("eventStartTime") and feed.epoch(raw["eventStartTime"]) != start)
    ):
        return
    minimum = float(raw.get("orderMinSize") or 0)
    if not 0 < minimum <= 1e6:
        return
    return dict(m, slug=slug, coin=coin, minutes=minutes, start=start, minimum=minimum)


def label(m, raw):
    if (
        str(raw.get("id")) != m["id"]
        or raw.get("conditionId") != m["condition"]
        or raw.get("slug") != m["slug"]
        or feed.array(raw.get("clobTokenIds") or []) != m["tokens"]
        or feed.array(raw.get("outcomes") or []) != ["Up", "Down"]
    ):
        return None
    prices = feed.resolution(raw)
    return prices[0] if prices is not None else None


def features(m, books, now, history):
    up, down = (books.get(t) for t in m["tokens"])
    if not up or not down or abs(up["ts"] - down["ts"]) > 3:
        return
    for b in (up, down):
        if not -1 <= now - b["ts"] <= 6 or not b["asks"] or not b["bids"]:
            return
        if not 0 < b["bids"][0][0] < b["asks"][0][0] < 1:
            return

    def depth(b, side):
        return sum(q for _, q in b[side][:3])

    pos = depth(up, "bids") + depth(down, "asks")
    neg = depth(up, "asks") + depth(down, "bids")
    bid, ask = up["bids"][0][0], up["asks"][0][0]
    mid = (bid + ask) / 2
    if not 0 < pos + neg or abs(mid + (down["bids"][0][0] + down["asks"][0][0]) / 2 - 1) > 0.04:
        return
    if not history or now - history[-1][0] >= 0.9:
        history.append((now, mid))
    while history and history[0][0] < now - 40:
        history.pop(0)

    def delta(age):
        points = [v for t, v in history if age <= now - t <= age + 6]
        return mid - points[-1] if points else None

    d10, d30 = delta(10), delta(30)
    if d10 is None or d30 is None:
        return
    return [
        mid,
        ask - bid,
        (pos - neg) / (pos + neg),
        d10,
        d30,
        math.log1p(pos + neg),
        (now - m["start"]) / (m["minutes"] * 60),
        *[int(c == m["coin"]) for c in COINS],
    ]


def baseline(x):
    mid, _, imb, fast, slow = x[:5]
    adjustment = 0.065 * imb + 0.35 * fast + 0.18 * slow
    return round(min(0.99, max(0.01, mid + min(0.12, max(-0.12, adjustment)))), 6)


def choose(m, books, now, p, min_edge=MIN_EDGE):
    """Pay visible asks, account for fees, 10% level participation and buffer."""
    if m["rate"] is None:
        return None
    best = None
    # Strict forecasts are a single Up probability. Experimental directional
    # models can decline both sides and never synthesize the other forecast.
    for i, prob in enumerate(p if isinstance(p, tuple) else (p, 1 - p)):
        b = books[m["tokens"][i]]
        if not b["asks"] or b["asks"][0][0] < 0.1 or b["asks"][0][0] > 0.9:
            continue
        # Search for largest affordable integer clip with positive net margin.
        top = b["asks"][0][0]
        for qty in range(int(10 / top), max(1, math.ceil(b["minimum"])) - 1, -1):
            leg = signals.quote(m, i, books, now, qty)
            if not leg or not 5 <= leg["cost"] <= 10:
                continue
            edge = prob - leg["cost"] / qty
            if edge >= min_edge and (not best or edge > best["edge"]):
                best = dict(
                    side=leg["side"],
                    token=leg["token"],
                    ts=leg["ts"],
                    rate=m["rate"],
                    qty=qty,
                    cost=round(leg["cost"], 6),
                    price=leg["price"],
                    fee=leg["fee"],
                    edge=edge,
                )
                break
    return best


def hour(ts):
    return datetime.fromtimestamp(ts, CN).strftime("%Y-%m-%d %H:00")


class Journal:
    """One row per market, with at most one fill and one official settlement."""

    def __init__(self, store):
        self.db = store
        store.execute("""CREATE TABLE IF NOT EXISTS rapid_rounds(
            slug TEXT PRIMARY KEY, ends BIGINT NOT NULL, minutes INTEGER NOT NULL,
            filled INTEGER NOT NULL, closed BIGINT, payload TEXT NOT NULL)""")
        store.execute("CREATE INDEX IF NOT EXISTS rapid_closed ON rapid_rounds(closed)")
        store.execute("CREATE INDEX IF NOT EXISTS rapid_filled ON rapid_rounds(filled,closed)")
        cols = (
            store.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_name='rapid_rounds' AND table_schema=current_schema()",
                many=True,
            )
            if store.dsn
            else [(c[1],) for c in store.execute("PRAGMA table_info(rapid_rounds)", many=True)]
        )
        if not any(c[0] == "policy" for c in cols):
            store.execute("ALTER TABLE rapid_rounds ADD COLUMN policy TEXT")
        store.execute("CREATE INDEX IF NOT EXISTS rapid_policy ON rapid_rounds(policy, minutes, ends)")
        self.pending = {r["slug"]: r for r in self.rows("WHERE closed IS NULL")}
        self.closed_cache = None
        self.report = None

    def rows(self, where, args=()):
        return [
            json.loads(r[0]) for r in self.db.execute("SELECT payload FROM rapid_rounds " + where, args, many=True)
        ]

    def samples(self, minutes):
        rows = self.rows("WHERE minutes=? AND closed IS NOT NULL ORDER BY closed DESC, slug LIMIT 3000", (minutes,))
        # Only training receives previous features. Forward tests read this round's journal directly.
        if len(rows) < 3000:
            rows.extend(self.db.get(f"training:rapid:{minutes}", [])[: 3000 - len(rows)])
        return rows

    def record(self, r):
        # Respect both pause controls at the database boundary, including during rechecks.
        payload = json.dumps(r, allow_nan=False)
        inserted = self.db.execute(
            """INSERT INTO rapid_rounds(slug,ends,minutes,filled,payload,policy)
            SELECT ?,?,?,?,?,? WHERE NOT EXISTS (
                SELECT 1 FROM snapshots WHERE name IN ('paused','rapid_paused') AND payload='true')
            AND NOT EXISTS (SELECT 1 FROM snapshots WHERE name=? AND payload='true')
            ON CONFLICT(slug) DO NOTHING RETURNING slug""",
            (r["slug"], r["end"], r["minutes"], int(bool(r["order"])), payload, r.get("policy"),
             "retired:fast" + str(r["minutes"]) if r["order"] else "paused"),
        )
        if not inserted:
            return False
        self.pending[r["slug"]] = r
        self.report = None
        return True

    def settle(self, raw, now):
        r = self.pending.get(raw.get("slug"))
        if not r or now < r["end"]:
            return False
        up = label(r, raw)
        if up is None:
            return False
        o = r["order"]
        payout = 0 if not o else o["qty"] * (up if o["side"] == "Up" else 1 - up)
        pnl = round(payout - o["cost"], 6) if o else None
        done = dict(r, closed=int(now), label=up, pnl=pnl)
        if not self.db.execute(
            """UPDATE rapid_rounds SET payload=?,closed=?
                WHERE slug=? AND closed IS NULL RETURNING slug""",
            (json.dumps(done, allow_nan=False), int(now), r["slug"]),
        ):
            return False
        self.closed_cache = None
        del self.pending[r["slug"]]
        self.report = None
        return True

    def summary(self, now):
        if self.report is not None and self.report["hour"] == hour(now):
            return self.report
        if not self.closed_cache or self.closed_cache[0] != hour(now):
            self.closed_cache = (
                hour(now),
                self.rows("WHERE filled=1 AND closed IS NOT NULL ORDER BY closed, slug"),
                self.rows("WHERE closed >= ? ORDER BY closed, slug", (int(now) - 86400,)),
            )
        _, trades, recent = self.closed_cache
        live = [r for r in self.pending.values() if r["order"]]
        self.report = review(trades, live, recent, now)
        return self.report


def review(trades, live, recent, now):
    # Realised balances, tracked on settlement rather than estimated intraday marks.
    pnl = peak = draw = day = 0.0
    wins = 0
    breached = False
    for r in trades:
        pnl = round(pnl + r["pnl"], 6)
        peak = max(peak, pnl)
        draw = max(draw, peak - pnl)
        wins += r["pnl"] > 0
        if hour(r["closed"])[:10] == hour(now)[:10]:
            day = round(day + r["pnl"], 6)
        breached |= pnl <= -TOTAL_STOP or day <= -DAY_STOP
    locked = round(sum(r["order"]["cost"] for r in live), 6)
    cash = round(INITIAL + pnl - locked, 6)
    capacity = min(cash, DAY_STOP + day - locked, TOTAL_STOP + pnl - locked)
    block = ""
    if breached:
        block = "已触发亏损限制"
    elif len(live) >= MAX_OPEN:
        block = "持仓已满"
    elif capacity < 5:
        block = "风险额度不足"
    groups = {}
    for r in recent:
        k = hour(r["closed"])
        g = groups.setdefault(k, dict(hour=k, n=0, wins=0, pnl=0.0, peak=0.0, draw=0.0, pred=0, hits=0))
        if r["label"] in (0, 1):
            g["pred"] += 1
            g["hits"] += int((r["p"] >= 0.5) == bool(r["label"]))
        if r["order"]:
            g["n"] += 1
            g["wins"] += r["pnl"] > 0
            g["pnl"] = round(g["pnl"] + r["pnl"], 6)
            g["peak"] = max(g["peak"], g["pnl"])
            g["draw"] = max(g["draw"], g["peak"] - g["pnl"])
    hours = [
        groups.get(
            hour(now - i * 3600), dict(hour=hour(now - i * 3600), n=0, wins=0, pnl=0, draw=0, pred=0, hits=0)
        )
        for i in range(24)
    ]
    orders = [
        {
            k: r.get(k)
            for k in ("slug", "coin", "minutes", "at", "end", "closed", "p", "label", "order", "pnl", "model")
        }
        for r in sorted(live + trades[-50:], key=lambda r: -r["at"])
    ]
    return dict(
        hour=hour(now),
        initial=INITIAL,
        pnl=pnl,
        day=day,
        draw=draw,
        locked=locked,
        cash=cash,
        active=len(live),
        cap=MAX_OPEN,
        closed=len(trades),
        wins=wins,
        capacity=round(capacity, 6),
        block=block,
        hours=hours,
        orders=orders,
    )
