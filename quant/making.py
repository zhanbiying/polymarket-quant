"""Paper-only adaptation of Polymarket's open-source Bands model."""

import math
from collections import deque
from itertools import combinations, pairwise
from . import lab, signals

QTY = 5


def healthy(b, now):
    return (
        b
        and -1 <= now - b["ts"] <= 3
        and b["bids"]
        and b["asks"]
        and 0 < b["bids"][0][0] < b["asks"][0][0] < 1
        and 0 < b["minimum"] <= QTY
    )


def bid(m, i, b, now, old):
    tick = b.get("tick", 0)
    if tick not in (0.1, 0.01, 0.001, 0.0001) or m["rate"] is None:
        return
    best, ask = b["bids"][0][0], b["asks"][0][0]
    mid = (best + ask) / 2
    if not 0.08 <= mid <= 0.92 or ask - best > 0.08:
        return
    margin = max(tick, 0.012)
    if (
        old
        and now - old["placed"] < 12
        and old["tick"] == tick
        and 0.5 * margin <= mid - old["price"] <= 2 * margin
    ):
        return old
    price = round(math.floor((mid - margin + 1e-9) / tick) * tick, 4)
    if not 0 < price < ask:
        return
    return dict(
        token=m["tokens"][i],
        side=m["sides"][i],
        id=m["id"],
        condition=m["condition"],
        rate=m["rate"],
        end=m["end"],
        title=m["title"],
        price=price,
        tick=tick,
        qty=QTY,
        placed=now,
    )


class Bands:
    strategy = "maker"
    lifetime = 12
    propose = staticmethod(bid)

    def can_fill(self, order, books, size, now):
        return True

    def on_fill(self, order):
        pass

    def __init__(self):
        self.orders = {}
        self.multi = {}
        self.seen = set()
        self.inventory = set()
        self.refresh = 0
        self.paused = False

    def update(self, db, markets, books, ticks, now):
        if now >= self.refresh:
            pending = lab.pending(db, self.strategy)
            self.seen = {d["token"] for _, d, _ in pending}
            self.inventory = {d.get("group") for _, d, _ in pending}
            self.refresh = now + 30
        if now >= getattr(self, "next_control", 0):
            self.next_control = now + 2
            self.paused = db.get("paused", False) or db.get("retired:" + self.strategy, False)
        if self.paused:
            self.orders.clear()
        active = {m["condition"]: m for m in markets if m["end"] > now + 30}
        for token, ts, price, size in ticks:
            order = self.orders.get(token)
            if not order or order["condition"] not in active or not healthy(books.get(token), now):
                continue
            if (
                not 0 <= now - ts <= 2
                or not 1 <= ts - order["placed"] <= self.lifetime
                or not self.can_fill(order, books, size, now)
                or not 0 < price < order["price"]
                or not 10 * QTY <= size < 1e12
                or books[token].get("tick") != order["tick"]
            ):
                continue
            cost = QTY * (order["price"] + signals.BUFFER)
            if lab.record(db, self.strategy, token, now, cost, dict(order, trade=ts, through=price, size=size)):
                self.seen.add(token)
                self.on_fill(order)
            self.orders.pop(token, None)
        new = {}
        groups = {}
        for m in active.values():
            a, b = (books.get(t) for t in m["tokens"])
            if not healthy(a, now) or not healthy(b, now) or abs(a["ts"] - b["ts"]) > 1:
                continue
            if abs(sum(x[s][0][0] for x in (a, b) for s in ("asks", "bids")) / 2 - 1) > 0.02:
                continue
            if self.strategy == "maker" and m.get("neg"):
                leg = signals.quote(m, 1, books, now, QTY)
                if leg:
                    groups.setdefault((m["neg"], m["event"], m["end"]), []).append((m, leg))
            for i, t in enumerate(m["tokens"]):
                if not self.paused and t not in self.seen:
                    order = self.propose(m, i, books[t], now, self.orders.get(t))
                    if order:
                        new[t] = order
        self.orders = new
        if self.strategy == "maker":
            return self.cross(db, groups, now)

    def cross(self, db, groups, now):
        ideas = {}
        spreads = []
        for (_, event, _), items in groups.items():
            for (m, x), (n, y) in combinations(sorted(items, key=lambda r: r[0]["id"]), 2):
                if m["condition"] == n["condition"] or m["outcome"] == n["outcome"] or abs(x["ts"] - y["ts"]) > 1:
                    continue
                q = signals.packet(signals.CROSS, event, [x, y])
                if not q:
                    continue
                spreads.append(q["edge"])
                if q["edge"] < 0.01:
                    continue
                key = q["key"]
                t, old = self.multi.get(key, (now, q))
                if 0.8 <= now - t <= 3 and signals.confirmed(old, q):
                    lab.record(db, "exclusive", event, now, q["cost"], q)
                elif now - t < 0.8:
                    ideas[key] = (t, old)
                else:
                    ideas[key] = (now, q)
        self.multi = ideas
        return dict(comparisons=len(spreads), best=max(spreads, default=None))

    def report(self, db, edges):
        lab.publish(
            db, "maker", bids=len(self.orders), rows=list(self.orders.values())[:6], **lab.summary(db, "maker")
        )
        lab.publish(db, "exclusive", **edges, **lab.summary(db, "exclusive"))


class Adaptive(Bands):
    """Parallel bands with a short quote life, measured mid risk and queue checks."""

    strategy = "adaptive"
    lifetime = 6

    def __init__(self):
        super().__init__()
        self.windows = {}
        self.cancels = 0
        self.fills = 0

    def update(self, db, markets, books, ticks, now):
        if self.paused:
            self.windows.clear()
        self.windows = {t: w for t, w in self.windows.items() if t in books and w and 0 <= now - w[-1][0] <= 3}
        old = self.orders.copy()
        filled = self.fills
        super().update(db, markets, books, ticks, now)
        changed = sum(self.orders.get(t) is not b for t, b in old.items())
        self.cancels += max(0, changed - (self.fills - filled))

    def propose(self, m, i, b, now, old):
        token = m["tokens"][i]
        # Skip the opposite side once exposed. Do not pyramid into one event.
        if self.group(m) in self.inventory or len(self.seen) >= 10 or now - b["ts"] > 2:
            return
        base = bid(m, i, b, now, None)
        if not base:
            return
        w = self.windows.setdefault(token, deque(maxlen=30))
        top = b["bids"][0][0]
        ask = b["asks"][0][0]
        mid = (top + ask) / 2
        if w and b["ts"] < w[-1][0]:
            w.clear()
            return
        if not w or w[-1][0] < b["ts"]:
            w.append((b["ts"], mid))
        while w and now - w[0][0] > 30:
            w.popleft()
        if len(w) < 4:
            return
        volatility = math.sqrt(sum((x[1] - y[1]) ** 2 for x, y in pairwise(w)) / (len(w) - 1))
        buys, sells = [sum(v for _, v in b[k][:3]) for k in ("bids", "asks")]
        if not all(0 < v < 1e12 for v in (buys, sells)):
            return
        skew = (buys - sells) / (buys + sells)
        if volatility > 0.025 or abs(skew) > 0.85 or ask - top > 0.05:
            return
        tick = base["tick"]
        margin = (
            max(0.008, tick, (ask - top) / 2) + 1.5 * volatility + 0.012 * max(0, -skew) + 0.001 * len(self.seen)
        )
        price = round(math.floor((mid - margin + 1e-9) / tick) * tick, 4)
        if not 0 < price <= top:
            return
        if old and old["tick"] == tick and old["price"] == price and now - old["placed"] < self.lifetime:
            return old
        ahead = sum(size for p, size in b["bids"] if p == price)
        return dict(
            base,
            price=price,
            queue=ahead,
            margin=margin,
            volatility=volatility,
            imbalance=skew,
            group=self.group(m),
        )

    @staticmethod
    def group(m):
        return str(m.get("event") or m["condition"])

    def can_fill(self, order, books, size, now):
        return (
            order["group"] not in self.inventory
            and size >= order["queue"] + 10 * QTY
            and now - books[order["token"]]["ts"] <= 2
        )

    def on_fill(self, order):
        self.inventory.add(order["group"])
        self.fills += 1

    def report(self, db):
        lab.publish(
            db,
            self.strategy,
            bids=len(self.orders),
            cancels=self.cancels,
            tracked=len(self.windows),
            paused=self.paused,
            rows=list(self.orders.values())[:6],
            **lab.summary(db, self.strategy),
        )
