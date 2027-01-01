"""Paper-only adaptation of Polymarket's open-source Bands model."""

import math
from itertools import combinations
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
    def __init__(self):
        self.orders = {}
        self.multi = {}
        self.seen = set()
        self.refresh = 0
        self.paused = False

    def update(self, db, markets, books, ticks, now):
        if now >= self.refresh:
            self.seen = {d["token"] for _, d, _ in lab.pending(db, "maker")}
            self.refresh = now + 30
        if now >= getattr(self, "next_control", 0):
            self.next_control = now + 2
            self.paused = db.get("paused", False) or db.get("retired:maker", False)
        if self.paused:
            self.orders.clear()
        active = {m["condition"]: m for m in markets if m["end"] > now + 30}
        for token, ts, price, size in ticks:
            order = self.orders.get(token)
            if not order or order["condition"] not in active or not healthy(books.get(token), now):
                continue
            if (
                not 0 <= now - ts <= 2
                or not 1 <= ts - order["placed"] <= 12
                or not 0 < price < order["price"]
                or not 10 * QTY <= size < 1e12
                or books[token].get("tick") != order["tick"]
            ):
                continue
            cost = QTY * (order["price"] + signals.BUFFER)
            if lab.record(db, "maker", token, now, cost, dict(order, trade=ts, through=price, size=size)):
                self.seen.add(token)
            self.orders.pop(token, None)
        new = {}
        groups = {}
        for m in active.values():
            a, b = (books.get(t) for t in m["tokens"])
            if not healthy(a, now) or not healthy(b, now) or abs(a["ts"] - b["ts"]) > 1:
                continue
            if abs(sum(x[s][0][0] for x in (a, b) for s in ("asks", "bids")) / 2 - 1) > 0.02:
                continue
            if m.get("neg"):
                leg = signals.quote(m, 1, books, now, QTY)
                if leg:
                    groups.setdefault((m["neg"], m["event"], m["end"]), []).append((m, leg))
            for i, t in enumerate(m["tokens"]):
                if not self.paused and t not in self.seen:
                    order = bid(m, i, books[t], now, self.orders.get(t))
                    if order:
                        new[t] = order
        self.orders = new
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
