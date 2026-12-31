"""One scanner plus independent wallet and model refresh jobs."""

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from . import evidence, feed, ledger, model, signals

log = logging.getLogger(__name__)
INTERVAL = 6


class Worker:
    def __init__(self, store):
        self.store = store
        self.stop = threading.Event()
        self.wake = threading.Event()
        self.control = threading.Lock()
        self.threads = []
        self.focus = {}
        self.settle_at = 0
        self.last_refresh = 0
        self.hot_at = 0

    def task(self, name, action):
        try:
            action()
            self.store.put("health:" + name, dict(at=int(time.time()), error=None))
            return True
        except Exception as exc:
            log.exception("Failed %s", name)
            self.store.put(
                "health:" + name,
                dict(
                    at=int(time.time()),
                    error=type(exc).__name__
                    + (" " + str(exc.code) if hasattr(exc, "code") else ""),
                ),
            )
            return False

    def markets(self):
        state = self.store.get("cycle", {})
        if state.get("order") != "id":
            state = {}
        start = state.get("started", int(time.time()))
        rows, cursor, count = feed.page(state.get("cursor", ""), start=start, order="id", limit=100)
        if not count and not state.get("cursor"):
            raise RuntimeError("空目录")
        now = int(time.time())
        rows = [m for m in rows if m["end"] > now]
        detail = self.process(rows, "轮询")
        total = state.get("processed", 0) + count
        self.store.put(
            "cycle",
            dict(
                order="id",
                cursor=cursor,
                processed=total if cursor else 0,
                started=start if cursor else now,
                last=state.get("last", None) if cursor else total,
                rounds=state.get("rounds", 0) + int(not cursor),
            ),
        )
        self.store.put("latest", detail)

    def process(self, rows, source):
        books = feed.books(rows) if rows else {}
        now = time.time()
        models = {g: self.store.get("model:" + g, {}) for g in feed.TAGS}
        track = any(m["category"] for m in rows)
        trials = self.store.get("trial:orders", {}) if track else {}
        report = evidence.report(trials, now)
        packets, projections, quoted = signals.scan(rows, books, now, models, report)
        state = self.store.get("ledger", ledger.empty())
        today = ledger.daily(state, now)
        today["scanned"] += len(rows)
        stats = self.store.get("stats", {})
        stats["checks"] = stats.get("checks", 0) + len(rows)
        stats["quoted"] = stats.get("quoted", 0) + quoted
        to_check, used = [], set()
        events = set(trials) | {o["event"] for o in state["orders"]} if track else set()
        # Account opportunities get priority over purely observational quotes.
        for packet in sorted(packets, key=lambda p: p["kind"] != signals.PAIR):
            if len(to_check) >= 10:
                break
            tokens = {leg["token"] for leg in packet["legs"]}
            if tokens & used:
                continue
            if packet.get("observe"):
                if packet["event"] in events:
                    continue
                events.add(packet["event"])
            elif not ledger.allowed(state, packet, now):
                continue
            to_check.append(packet)
            used.update(tokens)
        initial_count = sum(ledger.allowed(state, p, now) for p in to_check)
        unconfirmed = set()
        if to_check and not self.store.get("paused", False):
            self.stop.wait(1)
            subset = [m for m in rows if used.intersection(m["tokens"])]
            second = feed.books(subset)
            checked = time.time()
            again = {r["key"]: r for r in signals.scan(subset, second, checked, models, report)[0]}
            with self.control:
                changed = False
                if not self.stop.is_set() and not self.store.get("paused", False):
                    for packet in to_check:
                        refreshed = again.get(packet["key"])
                        if packet.get("observe"):
                            if not signals.confirmed(packet, refreshed, observation=True):
                                unconfirmed.add(packet["event"])
                                if ledger.allowed(state, packet, checked):
                                    ledger.daily(state, checked)["rejected"] += 1
                                continue
                            evidence.observe(trials, refreshed, checked)
                            changed = True
                            if not ledger.allowed(state, packet, checked):
                                continue
                        strategy = "v3_pair" if packet["kind"] == signals.PAIR else "v3_model"
                        if self.store.get("retired:" + strategy, False):
                            continue
                        if signals.confirmed(packet, refreshed) and ledger.enter(
                            state, refreshed, checked
                        ):
                            continue
                        ledger.daily(state, checked)["rejected"] += 1
                if changed:
                    self.store.put("trial:orders", trials)
        self.store.put("ledger", state)

        kept = self.store.get("opportunities", [])
        kept = {
            r["key"]: r
            for r in kept
            if now - r["at"] <= 300 and all(leg["end"] > now for leg in r["legs"])
        }
        for p in packets:
            kept.pop(p["key"], None)
            if p["kind"] != signals.MODEL:
                kept[p["key"]] = dict(p, at=now)
        # Keep the closest spreads for diagnosis, including negative ones.
        watch = sorted(kept.values(), key=lambda p: -p["edge"])
        self.store.put(
            "opportunities",
            [
                p
                for kind in (signals.PAIR, signals.CROSS)
                for p in [r for r in watch if r["kind"] == kind][:12]
            ],
        )
        self.store.put("stats", stats)
        detail = dict(
            at=int(now),
            source=source,
            markets=len(rows),
            books=len(books),
            quoted=quoted,
            eligible=initial_count,
        )
        self.store.put("history", ([detail] + self.store.get("history", []))[:90])
        if source in feed.TAGS:
            traded = {o["event"] for o in state["orders"] if o["kind"] == signals.MODEL}
            paused = self.store.get("paused", False)
            limits = ledger.risk(state, now)
            for f in projections:
                if f["status"] not in ("验证期试单待复核", "待风控复核"):
                    continue
                event = f["event"]
                if event in traded:
                    f["status"] = "该事件已模拟成交"
                elif event in unconfirmed:
                    f["status"] = "二次核价未通过"
                elif event in trials:
                    f["status"] = "已记录观察，不重复开仓"
                elif self.store.get("retired:v3_model", False):
                    f["status"] = "策略已淘汰 · 仅观察"
                elif paused:
                    f["status"] = "模拟已暂停"
                elif limits["block"]:
                    f["status"] = limits["block"]
            self.store.put("focus:" + source, dict(detail, projections=projections))
        return detail

    def hot(self):
        now = int(time.time())
        rows = feed.page(start=now, limit=50)[0]
        # Bound live subscriptions; the existing paginated scanner still covers other markets.
        hot = [m for m in rows if m["rate"] is not None and m["condition"] and m["sides"]==["Yes","No"]]
        self.store.put("training:pairs",dict(at=now,rows=hot[:18]))
        self.process(rows, "热门")

    def subject(self, group):
        now = int(time.time())
        focus = self.focus.get(group, {})
        if now - focus.get("at", 0) > 300:
            rows = feed.page(group=group, start=now + 20 * 3600, end=now + 28 * 3600, limit=40)[0]
            if not rows:
                rows = feed.page(group=group, start=now, end=now + 7 * 86400, limit=40)[0]
            focus = dict(at=now, rows=rows)
            self.focus[group] = focus
        self.process(focus["rows"], group)

    def settle(self):
        state = self.store.get("ledger", ledger.empty())
        now = time.time()
        ledger.daily(state, now)
        errors = []

        def lookup(leg):
            try:
                return feed.payout(leg)
            except Exception as exc:
                errors.append(exc)
                return None

        ledger.resolve(state, now, lookup)
        self.store.put("ledger", state)
        trials = self.store.get("trial:orders", {})
        if trials:
            evidence.resolve(trials, now, lookup)
            self.store.put("trial:orders", trials)
        if errors:
            raise errors[0]

    def wallets(self):
        rows = feed.leaderboard()
        output = []
        with ThreadPoolExecutor(max_workers=3) as pool:
            for future in [pool.submit(feed.wallet, row) for row in rows]:
                try:
                    output.append(future.result())
                except Exception:
                    log.exception("Wallet data unavailable")
        if not output:
            raise RuntimeError("钱包数据不可用")
        self.store.put(
            "wallets",
            dict(rows=output, at=int(time.time()), missing=len(rows) - len(output)),
        )

    def loop(self):
        while not self.stop.is_set():
            self.wake.clear()
            if time.time() >= self.settle_at:
                self.task("结算", self.settle)
                self.settle_at = time.time() + 300
            ok = self.task("全市场", self.markets)
            if not ok:
                cycle = self.store.get("cycle", {})
                if cycle.get("cursor") and self.store.get("health:全市场", {}).get("error") in (
                    "HTTPError 400",
                    "HTTPError 422",
                ):
                    self.store.put("cycle", {})
            if time.time() >= self.hot_at and not self.stop.is_set():
                self.task("热门", self.hot)
                self.hot_at = time.time() + 60
            for group in feed.TAGS:
                if self.stop.is_set():
                    break
                if time.time() - self.store.get("focus:" + group, {}).get("at", 0) > 120:
                    self.task(group, lambda group=group: self.subject(group))
            self.wake.wait(INTERVAL if ok else 60)

    def research(self):
        while not self.stop.is_set():
            for g in feed.TAGS:
                if not self.stop.is_set():
                    self.task(g + "训练", lambda g=g: model.collect(self.store, g))
            self.stop.wait(180)

    def track(self):
        while not self.stop.is_set():
            ok = self.task("钱包", self.wallets)
            self.stop.wait(900 if ok else 120)

    def supervise(self, target):
        # A temporary database outage must not permanently stop collection.
        while not self.stop.is_set():
            try:
                target()
            except Exception:
                log.exception("Restarting %s", target.__name__)
                self.stop.wait(30)

    def start(self):
        for fn in (self.loop, self.research, self.track):
            thread = threading.Thread(target=self.supervise, args=(fn,), daemon=True)
            self.threads.append(thread)
            thread.start()

    def close(self):
        self.stop.set()
        self.wake.set()
        for thread in self.threads:
            thread.join(2)
