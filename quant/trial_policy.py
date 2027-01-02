"""Point-in-time evidence for the six independent rapid trials only."""

import json
from collections import defaultdict
from itertools import combinations

from . import directional, learning, trial_risk

EDGE = 0.01
WINDOWS = ("首分钟", "第 2 分钟", "第 3 分钟起")
REGIMES = ("上涨", "下跌", "震荡", "待确认")
LOOKBACK = 86400
MIN_N = 30
MIN_ENDS = 10
MAX_AGE = 150


def window(seconds):
    return 0 if seconds < 60 else 1 if seconds < 120 else 2


def probability_bin(raw):
    return min(4, int(round(raw * 5, 8)))


def setup(db):
    # One raw, twice-quoted candidate per model, contract and entry window.
    # No copy of a settlement or a cash balance lives in this table.
    db.execute("""CREATE TABLE IF NOT EXISTS rapid_probes(
        strategy TEXT NOT NULL, slug TEXT NOT NULL, phase INTEGER NOT NULL,
        opened BIGINT NOT NULL, market_id TEXT NOT NULL, condition_id TEXT NOT NULL,
        token TEXT NOT NULL, side TEXT NOT NULL, regime TEXT NOT NULL,
        raw DOUBLE PRECISION NOT NULL, candidate DOUBLE PRECISION NOT NULL,
        cost DOUBLE PRECISION NOT NULL, qty INTEGER NOT NULL,
        PRIMARY KEY(strategy,slug,phase))""")
    db.execute("CREATE INDEX IF NOT EXISTS probe_time ON rapid_probes(opened)")
    db.execute("CREATE INDEX IF NOT EXISTS probe_slug ON rapid_probes(slug)")
    learning.setup(db)
    directional.setup(db)
    trial_risk.setup(db)


def save(db, key, at, m, order, decision):
    return db.execute(
        """INSERT INTO rapid_probes(strategy,slug,phase,opened,market_id,condition_id,
        token,side,regime,raw,candidate,cost,qty)
        SELECT ?,?,?,?,?,?,?,?,?,?,?,?,? WHERE NOT EXISTS
        (SELECT 1 FROM snapshots WHERE name IN ('paused','rapid_paused') AND payload='true')
        ON CONFLICT(strategy,slug,phase) DO NOTHING RETURNING slug""",
        (
            key,
            m["slug"],
            decision["phase"],
            int(at),
            m["id"],
            m["condition"],
            order["token"],
            order["side"],
            decision["regime"],
            decision["raw"],
            decision["candidate"],
            order["cost"],
            order["qty"],
        ),
    )


class Breadth:
    """Recent 5m contract outcomes, grouped by expiry so each interval weighs equally."""

    def __init__(self):
        self.bars = defaultdict(dict)

    def add(self, end, coin, closed, label):
        if label in (0, 1) and closed >= end:
            self.bars[end][coin] = (closed, label)

    def at(self, at):
        shares = []
        for end in range(int(at) // 300 * 300, int(at) - 1200, -300):
            values = [up for closed, up in self.bars.get(end, {}).values() if closed < at]
            if len(values) >= 4:
                if not shares and at - end > 600:
                    break
                shares.append(sum(values) / len(values))
                if len(shares) == 3:
                    break
        if len(shares) < 2:
            return REGIMES[-1], None
        ratio = sum(shares) / len(shares)
        name = "上涨" if ratio >= 0.60 else "下跌" if ratio <= 0.40 else "震荡"
        return name, round(ratio, 4)


class Stats:
    def __init__(self):
        self.ends = set()
        self.n = self.hits = self.qty = 0
        self.prob = self.pnl = 0.0

    def add(self, end, raw, win, qty, cost):
        self.ends.add(end)
        self.n += 1
        self.hits += win
        self.prob += raw
        self.qty += qty
        self.pnl += qty * win - cost

    def ready(self):
        return self.n >= MIN_N and len(self.ends) >= MIN_ENDS

    def penalty(self):
        # Require a larger edge in historically loss-making contexts. Do not
        # count the same trade twice if both timing and regime were weak.
        return min(0.05, max(0, -self.pnl / self.qty)) if self.ready() else 0

    def summary(self):
        return dict(
            n=self.n,
            hits=self.hits,
            pnl=round(self.pnl, 4),
            forecast=round(self.prob / self.n, 5) if self.n else None,
        )


class Policy:
    def __init__(self, at, breadth=None):
        self.at = at
        self.regime, self.ratio = (breadth or Breadth()).at(at)
        self.stats = defaultdict(Stats)
        self.first = {}
        self.pairs = {}
        self.linked = defaultdict(set)
        self.errors = defaultdict(lambda: [0, 0.0, 0.0, set()])
        self.legacy = 0
        self.risk = None
        self.executed = {}

    def add(self, key, slug, end, opened, phase, regime, side, raw, win, qty, cost, candidate=None):
        # Keep calibration conditional on both side and entry window. Each
        # contract contributes at most once to each of these probability bins.
        for group in (
            ("cal", phase, side, probability_bin(raw)),
            ("time", phase, side),
            ("time", phase),
        ):
            self.stats[key, group].add(end, raw, win, qty, cost)
        if candidate is None:
            self.legacy += 1
        elif abs(candidate - raw) > 1e-6:
            # Check the adjustment recorded before resolution, even if the
            # calibration was in shadow mode or the order was filtered.
            for scores in (self.errors[key], self.errors[key, side]):
                scores[0] += 1
                scores[1] += (raw - win) ** 2
                scores[2] += (candidate - win) ** 2
                scores[3].add(end)
        # Count one direction per market for overlap and market-specific gates.
        by_model = self.first.setdefault(slug, {})
        if key not in by_model or opened < by_model[key][0]:
            by_model[key] = (opened, side, end, regime, raw, win, qty, cost)

    def finish(self):
        common = defaultdict(Stats)
        for models in self.first.values():
            for key, (_, side, end, regime, raw, win, qty, cost) in models.items():
                self.stats[key, ("market", regime)].add(end, raw, win, qty, cost)
                self.stats[key, ("market", regime, side)].add(end, raw, win, qty, cost)
            for a, b in combinations(sorted(models), 2):
                pair = common[a, b]
                pair.n += 1
                pair.ends.add(models[a][2])
                pair.hits += models[a][1] == models[b][1]
        for (a, b), s in common.items():
            linked = s.ready() and s.hits / s.n >= 0.80
            if linked:
                self.linked[a].add(b)
                self.linked[b].add(a)
            self.pairs[a, b] = dict(a=a, b=b, common=s.n, same=s.hits, linked=linked)
        self.first.clear()
        return self

    def enabled(self, key, side):
        n, before, after, ends = self.errors[key, side]
        return n >= MIN_N and len(ends) >= MIN_ENDS and after < before

    def decide(self, key, phase, side, raw):
        group = self.stats[key, ("cal", phase, side, probability_bin(raw))]
        # Shrink the observed residual towards zero with 40 neutral observations.
        shift = (group.hits - group.prob) / (group.n + 40) if group.ready() else 0
        p = min(1.0, max(0.0, raw + max(-0.15, min(0.15, shift))))
        active = group.ready() and self.enabled(key, side)
        timing = self.stats[key, ("time", phase, side)].penalty()
        context = self.stats[key, ("market", self.regime, side)].penalty() if self.ratio is not None else 0
        return dict(
            phase=phase,
            regime=self.regime,
            raw=raw,
            candidate=round(p, 6),
            adjusted=round(p, 6) if active else raw,
            samples=group.n,
            calibrated=active,
            at=self.at,
            timing=round(timing, 6),
            context=round(context, 6),
            required=round(EDGE + max(timing, context), 6),
        )

    def report(self, keys):
        rows = {}
        for key in keys:
            n, before, after, ends = self.errors[key]
            rows[key] = dict(
                windows=[
                    dict(label=name, **self.stats[key, ("time", i)].summary())
                    for i, name in enumerate(WINDOWS)
                ],
                markets=[dict(label=name, **self.stats[key, ("market", name)].summary()) for name in REGIMES],
                executed=self.executed.get(key, dict(n=0, wins=0, pnl=0)),
                checks=n,
                periods=len(ends),
                enabled=any(self.enabled(key, side) for side in directional.SIDES),
                calibratedSides=[s for s in directional.SIDES if self.enabled(key, s)],
                before=round(before / n, 6) if n else None,
                after=round(after / n, 6) if n else None,
            )
        return dict(
            at=self.at,
            regime=self.regime,
            ratio=self.ratio,
            rows=rows,
            pairs=list(self.pairs.values()),
            legacy=self.legacy,
            risk=self.risk,
        )


def load(db, at, keys):
    """Only use matches with a known binary result strictly before the decision.

    Evidence comes from the permanent learning journal, so a principal reset
    never discards calibration, market-regime, timing or overlap history.
    """
    learning.sync(db, at, report=False)
    start = at - LOOKBACK
    breadth = Breadth()
    markets = {}
    for closed, data in db.execute(
        "SELECT closed,payload FROM learning_rounds WHERE closed<? AND ends>=? AND ends<=?",
        (at, start - 1200, at),
        many=True,
    ):
        m = json.loads(data)
        if m["label"] not in (0, 1) or not m["end"] <= closed < at:
            continue
        if m["minutes"] == 5:
            breadth.add(m["end"], m["coin"], closed, m["label"])
        markets[m["slug"]] = m

    policy = Policy(at, breadth)

    def match(key, slug, opened, mid, condition, token, side, raw, qty, cost):
        m = markets.get(slug)
        if (
            not m
            or key not in keys
            or not key.endswith("_" + str(m["minutes"]))
            or m["id"] != str(mid)
            or m["condition"] != condition
            or side not in ("Up", "Down")
            or m["tokens"][int(side == "Down")] != token
            or not 0 <= raw <= 1
            or not m["end"] - m["minutes"] * 60 <= opened < m["end"]
            or not 0 < cost <= 10
            or qty <= 0
        ):
            return None
        return m

    def include(key, slug, opened, mid, condition, token, side, raw, qty, cost, regime, candidate=None):
        m = match(key, slug, opened, mid, condition, token, side, raw, qty, cost)
        if not m:
            return
        phase = window(opened - m["end"] + m["minutes"] * 60)
        win = m["label"] if side == "Up" else 1 - m["label"]
        policy.add(key, slug, m["end"], opened, phase, regime, side, raw, win, qty, cost, candidate)

    probed = set()
    for row in db.execute(
        """SELECT strategy,slug,phase,opened,market_id,condition_id,token,side,raw,qty,cost,regime,candidate
           FROM learning_probes WHERE opened>=? AND opened<?""",
        (start, at),
        many=True,
    ):
        probed.add((row[0], row[1], row[2]))
        include(row[0], row[1], *row[3:])
    # Warm start from prior-round raw fills. Never feed the new adjusted
    # probability back as a raw observation or count a fill and its probe twice.
    for key, slug, opened, mid, condition, token, side, raw, qty, cost in db.execute(
        """SELECT strategy,slug,opened,market_id,condition_id,token,side,raw,qty,cost
           FROM learning_fills WHERE opened>=? AND closed<? AND has_decision=0""",
        (start, at),
        many=True,
    ):
        m = markets.get(slug)
        if m and (key, slug, window(opened - m["end"] + m["minutes"] * 60)) in probed:
            continue
        include(key, slug, opened, mid, condition, token, side, raw, qty, cost, breadth.at(opened)[0])
    # Executed PnL is a round-ledger display, not learning evidence: only count
    # this round's fills so a reset starts the reported PnL at zero.
    executed_start = max(start, db.get("validation", {}).get("started", 0))
    for key, slug, opened, mid, condition, token, side, raw, qty, cost in db.execute(
        """SELECT strategy,slug,opened,market_id,condition_id,token,side,raw,qty,cost
           FROM learning_fills WHERE opened>=? AND closed<? AND has_decision=1""",
        (executed_start, at),
        many=True,
    ):
        m = match(key, slug, opened, mid, condition, token, side, raw, qty, cost)
        if not m:
            continue
        win = m["label"] if side == "Up" else 1 - m["label"]
        e = policy.executed.setdefault(key, dict(n=0, wins=0, pnl=0.0))
        e["n"] += 1
        e["wins"] += int(win > 0)
        e["pnl"] += qty * win - cost
    for e in policy.executed.values():
        e["pnl"] = round(e["pnl"], 6)
    policy.risk = trial_risk.review(db, at, policy.regime)
    return policy.finish()
