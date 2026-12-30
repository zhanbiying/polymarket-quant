"""Public CLOB feed. Only a fresh, verified pair of books is usable."""

from collections import deque
import json
import math
import threading
import time

from . import feed

WS = "wss://ws-subscriptions-clob.polymarket.com/ws/market"


class Books:
    def __init__(self, markets):
        self.tokens = {token: m for m in markets for token in m["tokens"]}
        self.levels = {}
        self.prints = deque(maxlen=256)

    def update(self, event):
        kind = event.get("event_type")
        if kind == "last_trade_price":
            t = event.get("asset_id")
            if t in self.levels and self.tokens[t]["condition"] == event.get("market") and event.get("side")=="SELL":
                self.prints.append((t,int(event["timestamp"])/1000,float(event["price"]),float(event["size"])))
            return
        if kind == "tick_size_change" and event.get("asset_id") in self.levels:
            self.levels[event["asset_id"]]["tick"] = float(event["new_tick_size"])
            return
        if kind not in ("book", "price_change"):
            return
        stamp = int(event["timestamp"]) / 1000
        for item in [event] if kind == "book" else event["price_changes"]:
            t = item["asset_id"]
            if t not in self.tokens or self.tokens[t]["condition"] != event.get("market"):
                continue
            seq = item.get("seq")
            epoch = item.get("epoch")
            if stamp < self.levels.get(t, {}).get("ts", 0):
                continue
            if kind == "book":
                self.levels[t] = dict(
                    ts=stamp,
                    tick=float(event.get("tick_size") or 0),
                    minimum=self.tokens[t].get("minimum",0),
                    seq=seq,
                    epoch=epoch,
                    **{
                        s: {float(level["price"]): float(level["size"]) for level in item[s]}
                        for s in ("asks", "bids")
                    },
                )
                continue
            b = self.levels.get(t)
            if b is None:
                continue
            if b["seq"] is not None and seq is not None:
                if b["epoch"] != epoch or seq > b["seq"] + 1:
                    self.levels.clear()
                    raise ValueError("盘口序列中断")
                if seq <= b["seq"]:
                    continue
            elif stamp < b["ts"]:
                continue
            side = {"BUY": "bids", "SELL": "asks"}[item["side"]]
            p, q = float(item["price"]), float(item["size"])
            if q == 0:
                b[side].pop(p, None)
            else:
                b[side][p] = q
            b.update(ts=max(stamp, b["ts"]), seq=seq, epoch=epoch)

    def snapshot(self):
        result = {}
        for t, b in self.levels.items():
            sides = {
                s: sorted(book.items(), reverse=s == "bids")[:15] for s, book in b.items() if s in ("asks", "bids")
            }
            if any(
                not (0 < p < 1 and 0 < q < 1e12 and math.isfinite(q)) for side in sides.values() for p, q in side
            ):
                continue
            result[t] = dict(ts=b["ts"], tick=b.get("tick",0), minimum=b["minimum"], **sides)
        return result


def reason(exc):
    err = getattr(exc, "reason", exc)
    if isinstance(err, TimeoutError):
        return "网络超时"
    if getattr(err, "errno", None) in (-2, -3, 8):
        return "域名解析失败"
    code = getattr(exc, "code", None)
    return "HTTP " + str(code) if code else type(exc).__name__


class Stream:
    def __init__(self):
        self.guard = threading.Lock()
        self.current = ()
        self.books = Books([])
        self.error = None
        self.ready = False
        self.ends = threading.Event()
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def watch(self, markets):
        ids = tuple(sorted(t for m in markets for t in m["tokens"]))
        with self.guard:
            if ids != self.current:
                self.current = ids
                self.books = Books(markets)
                self.ready = False

    def read(self):
        with self.guard:
            return self.books.snapshot() if self.ready else {}, self.error

    def drain(self):
        with self.guard:
            ticks=list(self.books.prints) if self.ready else []
            self.books.prints.clear()
            return ticks

    def run(self):
        from websockets.sync.client import connect

        delay = 1
        while not self.ends.is_set():
            ids = self.current
            if not ids:
                self.ends.wait(0.5)
                continue
            try:
                with connect(
                    WS, ssl=feed.CTX, open_timeout=10, close_timeout=1, ping_interval=None, max_size=4 * 1024 * 1024
                ) as sock:
                    sock.send(json.dumps(dict(assets_ids=ids, type="market")))
                    last = ping = time.monotonic()
                    while not self.ends.is_set() and ids == self.current:
                        now = time.monotonic()
                        if now - last > 14:
                            raise TimeoutError()
                        if now - ping >= 10:
                            sock.send("PING")
                            ping = now
                        try:
                            payload = sock.recv(timeout=1)
                        except TimeoutError:
                            continue
                        if payload == "PONG":
                            last = time.monotonic()
                            continue
                        last = time.monotonic()
                        events = json.loads(payload)
                        with self.guard:
                            if ids != self.current:
                                break
                            for evt in events if isinstance(events, list) else [events]:
                                self.books.update(evt)
                            if self.books.levels:
                                self.ready = True
                                self.error = None
                                delay = 1
            except Exception as exc:
                with self.guard:
                    self.ready = False
                    self.books.levels.clear()
                    self.books.prints.clear()
                    self.error = reason(exc)
                until = time.monotonic() + delay
                while ids == self.current and time.monotonic() < until and not self.ends.wait(0.25):
                    pass
                delay = min(8, 2 * delay)
