"""Isolated strategy experiments. Never debit the legacy ledgers."""

import json
import logging
import threading
import time

from . import feed, ledger, signals, trial_risk
from .rapid_stream import Stream, reason

log = logging.getLogger(__name__)


def setup(db):
    db.execute("""CREATE TABLE IF NOT EXISTS lab_trades(
      strategy TEXT NOT NULL, identity TEXT NOT NULL, opened BIGINT NOT NULL,
      cost DOUBLE PRECISION NOT NULL, closed BIGINT, pnl DOUBLE PRECISION, details TEXT NOT NULL,
      PRIMARY KEY(strategy,identity))""")
    db.execute("CREATE INDEX IF NOT EXISTS lab_closed ON lab_trades(strategy,closed)")
    db.execute("CREATE INDEX IF NOT EXISTS lab_recent ON lab_trades(opened DESC)")


def record(db, strategy, identity, now, cost, details, pnl=None):
    # A single worker owns each strategy. Refuse duplicates across retries/restarts.
    if not 0 < cost <= 10 or (pnl is not None and not -cost <= pnl <= 1e4):
        return False
    # Recheck actual losses and outstanding exposure in the insert itself.
    # Several coins can confirm in the same tick, well before the next review.
    risk = ""
    args = ()
    if strategy in trial_risk.KEYS:
        risk = """AND ? <= ? + (SELECT coalesce(sum(coalesce(pnl,-cost)),0)
                  FROM lab_trades WHERE strategy=? AND (closed IS NULL OR closed>=?))"""
        args = (cost, trial_risk.LIMIT, strategy, int(now) - trial_risk.DAY)
    result = db.execute(
        f"""INSERT INTO lab_trades(strategy,identity,opened,cost,closed,pnl,details)
        SELECT ?,?,?,?,?,?,? WHERE NOT EXISTS (SELECT 1 FROM snapshots WHERE name='paused' AND payload='true')
        AND NOT EXISTS (SELECT 1 FROM snapshots WHERE name=? AND payload='true')
        AND NOT EXISTS (SELECT 1 FROM snapshots WHERE name=? AND payload='true')
        AND (SELECT count(*) FROM lab_trades WHERE strategy=? AND closed IS NULL)<10
        AND ? <= ? + (SELECT coalesce(sum(coalesce(pnl,-cost)),0) FROM lab_trades WHERE strategy=?)
        {risk}
        ON CONFLICT(strategy,identity) DO NOTHING RETURNING identity""",
        (
            strategy,
            identity,
            int(now),
            cost,
            int(now) if pnl is not None else None,
            pnl,
            json.dumps(details, allow_nan=False),
            "retired:" + strategy,
            "rapid_paused"
            if strategy.startswith("trial_")
            or strategy.startswith("spot_lead_")
            or strategy in ("horizon", "fair5", "fair15")
            else "paused",
            strategy,
            cost,
            ledger.INITIAL,
            strategy,
            *args,
        ),
    )
    return bool(result)


def pending(db, strategy):
    return [
        (i, json.loads(d), cost)
        for i, d, cost in db.execute(
            "SELECT identity,details,cost FROM lab_trades WHERE strategy=? AND closed IS NULL ORDER BY opened",
            (strategy,),
            many=True,
        )
    ]


def settle(db, strategy, identity, now, pnl):
    return bool(
        db.execute(
            "UPDATE lab_trades SET closed=?,pnl=? WHERE strategy=? AND identity=? AND closed IS NULL RETURNING identity",
            (int(now), round(pnl, 6), strategy, identity),
        )
    )


def summary(db, strategy):
    n, closed, pnl, locked = db.execute(
        """SELECT count(*),count(closed),coalesce(sum(pnl),0),
        coalesce(sum(CASE WHEN closed IS NULL THEN cost ELSE 0 END),0)
        FROM lab_trades WHERE strategy=?""",
        (strategy,),
    )
    return dict(
        n=n,
        closed=closed,
        pnl=round(pnl, 5),
        initial=ledger.INITIAL,
        cash=round(ledger.INITIAL + pnl - locked, 6),
        locked=round(locked, 6),
    )


def publish(db, k, **fields):
    db.put("lab:" + k, dict(at=int(time.time()), **fields))


def schedule(db, stop, name, job, every):
    def run():
        while not stop.is_set():
            try:
                job(db)
                delay = every
            except Exception as exc:
                log.warning("%s: %s", name, reason(exc))
                try:
                    state = db.get("lab:" + name, {})
                    db.put("lab:" + name, dict(state, error=reason(exc), failed=int(time.time())))
                except Exception:
                    log.exception("Unable to write error")
                delay = min(every, 75)
            stop.wait(delay)

    threading.Thread(target=run, name=name, daemon=True).start()


def pair_tick(db, markets, books, ideas, now):
    current = {}
    quotes = []
    for m in markets:
        if m["end"] <= now + 8 or not all(t in books for t in m["tokens"]):
            continue
        if any(
            not books[t]["bids"]
            or not books[t]["asks"]
            or not 0 < books[t]["bids"][0][0] < books[t]["asks"][0][0] < 1
            or not -1 <= now - books[t]["ts"] <= 3
            for t in m["tokens"]
        ):
            continue
        if abs(books[m["tokens"][0]]["ts"] - books[m["tokens"][1]]["ts"]) > 1:
            continue
        a, b = (signals.quote(m, s, books, now) for s in [0, 1])
        q = signals.best_pair(m, books, now, a, b)
        if not q:
            continue
        quotes.append(
            dict(
                title=m["title"],
                cost=q["cost"] / q["qty"],
                edge=q["edge"],
                qty=q["qty"],
                lag=round(max(0, now - min(l["ts"] for l in q["legs"])), 2),
            )
        )
        if not q["eligible"]:
            continue
        key = m["condition"]
        old = ideas.get(key)
        current[key] = (now, q)
        if old and now - old[0] < 0.8:
            current[key] = old
        elif old and now - old[0] <= 3 and signals.confirmed(old[1], q):
            record(db, "pair", key, now, q["cost"], q, round(q["qty"] - q["cost"], 6))
            current.pop(key, None)
    ideas.clear()
    ideas.update(current)
    return sorted(quotes, key=lambda z: -z["edge"])


class Pairs:
    def __init__(self):
        from .making import Adaptive, Bands

        self.maker = Bands()
        self.adaptive = Adaptive()
        self.stream = Stream()
        self.reduced_until = 0
        self.ideas = {}
        self.markets = []
        self.next = 0
        self.checks = 0

    def __call__(self, db):
        now = time.time()
        report = now >= self.next
        if report:
            self.next = now + 5
            catalog = db.get("training:pairs", {})
            self.markets = catalog.get("rows", []) if now - catalog.get("at", 0) < 600 else []
            if now < self.reduced_until:
                self.markets = self.markets[:5]
            self.stream.watch(self.markets)
        books, err = self.stream.read()
        db.pair_marks = books
        if err:
            self.reduced_until = now + 180
        ticks = self.stream.drain()
        edges = self.maker.update(db, self.markets, books, ticks, now)
        try:
            self.adaptive.update(db, self.markets, books, ticks, now)
            if report:
                self.adaptive.report(db)
        except Exception as exc:
            self.adaptive.orders.clear()
            self.adaptive.windows.clear()
            publish(db, "adaptive", error=reason(exc), bids=0)
        rows = pair_tick(db, self.markets, books, self.ideas, now)
        self.checks += len(rows)
        if report:
            self.maker.report(db, edges)
            publish(
                db,
                "pair",
                total=len(self.markets),
                fresh=len(rows),
                rows=rows[:6],
                checks=self.checks,
                error=err,
                **summary(db, "pair"),
            )


def resolve_singles(db):
    errors = []
    from . import experiments

    payments = {}
    for strategy in (
        "weather",
        "copy",
        "maker",
        "adaptive",
        "exclusive",
        "logic",
        "fair15",
        "fair5",
        "horizon",
        *experiments.ORDINARY.values(),
        *experiments.WEATHER,
    ):
        for identity, m, cost in pending(db, strategy):
            legs = m.get("legs") or [m]
            if max(l["end"] for l in legs) > time.time():
                continue
            try:
                values = []
                for leg in legs:
                    key = (leg.get("condition"), leg.get("token")) if leg.get("token") else (strategy, identity)
                    if key not in payments:
                        payments[key] = feed.payout(leg)
                    values.append(payments[key])
                if None not in values:
                    settle(db, strategy, identity, time.time(), m["qty"] * sum(values) - cost)
            except Exception as exc:
                errors.append(reason(exc))
    publish(db, "settlements", error=errors[0] if errors else None, missing=len(errors))


def start(db, stop):
    setup(db)
    from . import aligned, fair, logic

    schedule(db, stop, "fair", fair.Fair(), 1.5)

    schedule(db, stop, "logic", logic.scan, 2)

    schedule(db, stop, "horizon", aligned.Aligned(), 2)
    pairs = Pairs()
    schedule(db, stop, "pair", pairs, 0.5)
    from . import weather

    schedule(db, stop, "weather", weather.live, 900)
    schedule(db, stop, "history", weather.replay, 1800)
    from . import copier

    schedule(db, stop, "leaders", copier.rank, 1800)
    schedule(db, stop, "copy", copier.follow, 60)
    schedule(db, stop, "settlements", resolve_singles, 180)
    from . import venues

    schedule(db, stop, "spread", venues.Spreads(), 15)
    schedule(db, stop, "venueClose", venues.close, 75)
    from . import competition, experiments

    schedule(db, stop, "trialClose", experiments.settle_fast, 10)
    schedule(db, stop, "regularTrials", experiments.regular, 180)

    schedule(db, stop, "competition", competition.report, 120)
    from . import valuation

    schedule(db, stop, "balances", valuation.publish, 4)
    schedule(db, stop, "markFeed", valuation.refresh, 6)
    return pairs
