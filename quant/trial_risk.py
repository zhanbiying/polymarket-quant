"""Forward-only validation and independent risk limits for directional paper trials."""

import json
import math

from . import rapid
from .directional import SIDES

DAY = 86400
LIMIT = float(rapid.DAY_STOP)
MIN_EV = 0.10
MAX_AGE = 150
KEYS = tuple(
    f"{prefix}{m}"
    for m in rapid.MINUTES
    for prefix in ("trial_momentum_", "trial_lgb_", "trial_cat_", "spot_lead_", "fair")
)


def setup(db):
    # One paired quote per strategy and contract, including while a strategy is blocked.
    # Values are frozen before the outcome. No cash or eligibility is stored here.
    db.execute("""CREATE TABLE IF NOT EXISTS direction_checks(
        strategy TEXT NOT NULL, slug TEXT NOT NULL, observed BIGINT NOT NULL,
        ends BIGINT NOT NULL, market_id TEXT NOT NULL, condition_id TEXT NOT NULL,
        token TEXT NOT NULL, side TEXT NOT NULL, coin TEXT NOT NULL,
        regime TEXT NOT NULL, remaining TEXT NOT NULL,
        prob DOUBLE PRECISION NOT NULL, midpoint DOUBLE PRECISION NOT NULL,
        qty INTEGER NOT NULL, cost DOUBLE PRECISION NOT NULL,
        win INTEGER, closed BIGINT, PRIMARY KEY(strategy,slug))""")
    db.execute("CREATE INDEX IF NOT EXISTS check_settlement ON direction_checks(closed,ends)")


def remaining(seconds):
    return "≤1 分钟" if seconds <= 60 else "1–3 分钟" if seconds <= 180 else ">3 分钟"


def resolve(db, at):
    rows = db.execute(
        """SELECT c.strategy,c.slug,c.market_id,c.condition_id,c.token,c.side,c.coin,r.payload,r.closed
           FROM direction_checks c JOIN learning_rounds r ON c.slug=r.slug AND c.ends=r.ends
           WHERE c.closed IS NULL AND c.observed<c.ends AND c.ends<=r.closed AND r.closed<?""",
        (at,),
        many=True,
    )
    for key, slug, mid, condition, token, side, coin, payload, closed in rows:
        m = json.loads(payload)
        if (
            side not in SIDES
            or m["label"] not in (0, 1)
            or m["coin"] != coin
            or m["slug"] != slug
            or m["id"] != mid
            or m["condition"] != condition
            or m["tokens"][side == "Down"] != token
        ):
            continue
        win = int(m["label"]) ^ (side == "Down")
        db.execute(
            """UPDATE direction_checks SET win=?,closed=?
                      WHERE strategy=? AND slug=? AND closed IS NULL""",
            (win, closed, key, slug),
        )


def _stats(db, at, days, dimension=None):
    group = "strategy,side" + ("," + dimension if dimension else "")
    for row in db.execute(
        f"""SELECT {group},count(*),count(DISTINCT ends),sum(win),sum(qty*win-cost),
            avg((prob-win)*(prob-win)),avg((midpoint-win)*(midpoint-win))
            FROM direction_checks WHERE closed>=? AND closed<? GROUP BY {group}""",
        (at - days * DAY, at),
        many=True,
    ):
        n, periods, wins, net, loss, market = row[-6:]
        ready = n >= 30 and periods >= 10
        yield (
            row[:-6],
            dict(
                n=n,
                periods=periods,
                wins=wins,
                net=round(net, 4),
                brier=round(loss, 6),
                market=round(market, 6),
                ready=ready,
                passed=ready and net > 0 and loss < market,
            ),
        )


def review(db, at, regime):
    resolve(db, at)
    result = {
        key: dict(net=0, locked=0, bias=None, windows={}, slices={}, sides={s: {} for s in SIDES})
        for key in KEYS
    }
    # Cash, circuit-breaker and actual trade statistics are local to this validation.
    for days in (1, 7, 30):
        for key, n, wins, net in db.execute(
            """SELECT strategy,count(*),sum(CASE WHEN pnl>0 THEN 1 ELSE 0 END),sum(pnl)
               FROM lab_trades WHERE closed>=? AND closed<? GROUP BY strategy""",
            (at - days * DAY, at),
            many=True,
        ):
            if key in result:
                result[key]["windows"][str(days)] = dict(n=n, wins=wins, net=round(net, 4))
        for (key, side), stats in _stats(db, at, days):
            if key in result:
                result[key]["sides"][side][str(days)] = stats
    for dim in ("coin", "regime", "remaining"):
        for (key, side, value), stats in _stats(db, at, 7, dim):
            if key in result:
                result[key]["slices"].setdefault(side, {}).setdefault(dim, {})[value] = stats

    counts = {k: dict(Up=0, Down=0) for k in KEYS}
    for key, closed, cost, details in db.execute(
        """SELECT strategy,closed,cost,details FROM lab_trades
           WHERE (closed IS NULL OR closed>=?) AND opened<?""",
        (at - DAY, at),
        many=True,
    ):
        if key not in result:
            continue
        if closed is None or closed >= at:
            result[key]["locked"] += cost
        side = json.loads(details).get("side")
        if side in SIDES:
            counts[key][side] += 1
    for key, row in result.items():
        row["net"] = row["windows"].get("1", {}).get("net", 0)
        row["locked"] = round(row["locked"], 4)
        row["counts"] = counts[key]
        total = sum(counts[key].values())
        if total >= 20:
            row["bias"] = next((s for s in SIDES if counts[key][s] >= total * 0.8), None)
        row["blocked"] = row["net"] <= -LIMIT
        row["reasons"] = {s: restriction(row, s) for s in SIDES}
        row["status"] = (
            "亏损熔断"
            if row["blocked"]
            else (
                "风险额度不足"
                if LIMIT + row["net"] - row["locked"] <= 0
                else "按方向复核"
                if any(not restriction(row, s) for s in SIDES)
                else "仅观察 · 等待验证"
            )
        )
    return dict(at=at, regime=regime, rows=result, limit=LIMIT)


def restriction(row, side):
    if row["bias"] == side:
        return "同向过度集中"
    windows = row["sides"][side]
    week = windows.get("7", {})
    if not week.get("ready"):
        return "积累独立验证"
    if not week["passed"]:
        return "验证净亏损" if week["net"] <= 0 else "未优于盘口中价"
    recent = windows.get("1", {})
    if recent.get("ready") and not recent["passed"]:
        return "近一天验证转弱"
    return ""


def check(db, key, m, books, now, leg, prob, *, qualified=True):
    """Record a paired signal before applying safety checks. Empty reason permits a paper order."""
    report = getattr(db, "trial_risk", None)
    if not report or not 0 <= now - report["at"] <= MAX_AGE:
        return "等待最新风控复盘"
    side = leg["side"]
    qty, cost = leg["qty"], leg["cost"]
    if (
        not 0 <= prob <= 1
        or not 0 < cost <= 10
        or qty <= 0
        or side not in SIDES
        or leg["token"] != m["tokens"][side == "Down"]
        or not m["start"] <= now < m["end"]
    ):
        return "信号无效"
    book = books[leg["token"]]
    if not book.get("bids") or not book.get("asks") or not -1 <= now - book["ts"] <= 6:
        return "报价已失效"
    bid, ask = book["bids"][0][0], book["asks"][0][0]
    if not 0 < bid < ask < 1:
        return "盘口无效"
    expected = qty * prob - cost
    if not math.isfinite(expected) or expected < MIN_EV:
        return "扣费后预期收益不足"
    leg["expectedNet"] = round(expected, 6)
    regime = report["regime"]
    left = remaining(m["end"] - now)
    db.execute(
        """INSERT INTO direction_checks(strategy,slug,observed,ends,market_id,condition_id,
           token,side,coin,regime,remaining,prob,midpoint,qty,cost)
           SELECT ?,?,?,?,?,?,?,?,?,?,?,?,?,?,? WHERE NOT EXISTS
           (SELECT 1 FROM snapshots WHERE name IN ('paused','rapid_paused') AND payload='true')
           ON CONFLICT(strategy,slug) DO NOTHING""",
        (
            key,
            m["slug"],
            int(now),
            m["end"],
            m["id"],
            m["condition"],
            leg["token"],
            side,
            m["coin"],
            regime,
            left,
            prob,
            (bid + ask) / 2,
            qty,
            cost,
        ),
    )
    row = report["rows"][key]
    if row["blocked"]:
        return "亏损熔断"
    if not qualified:
        return "该方向与入场分钟未通过验证"
    reason = restriction(row, side)
    if reason:
        return reason
    for dim, value in (("coin", m["coin"]), ("regime", regime), ("remaining", left)):
        stats = row["slices"].get(side, {}).get(dim, {}).get(value, {})
        if stats.get("ready") and not stats["passed"]:
            return value + "分组未通过验证"
    if LIMIT + row["net"] - row["locked"] < cost:
        return "风险额度不足"
    return ""
