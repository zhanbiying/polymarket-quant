"""Paper strategy review. Never pool balances or rank unfilled predictions."""

from collections import defaultdict
import json
import math
import statistics
import time
from . import lab, ledger, signals, experiments

DAY = 86400
OFFSET = 8 * 3600
NAMES = {
    "v3_pair": "普通 · 同市场合并",
    "v3_model": "普通 · 概率模型",
    "fast5": "极速 · 5 分钟",
    "fast15": "极速 · 15 分钟",
    "pair": "实时双边合并",
    "exclusive": "互斥合约",
    "weather": "气象 · 8%",
    "copy": "钱包跟单",
    "maker": "Bands 做市",
    "spread": "跨平台价差",
    **experiments.NAMES,
}


def bucket(stamp):
    return int((stamp + OFFSET) // DAY)


def midnight(idx):
    return idx * DAY - OFFSET


def fetch(db, start):
    for r in db.get("ledger", {}).get("orders", []):
        k = {signals.PAIR: "v3_pair", signals.MODEL: "v3_model"}.get(r["kind"])
        if k:
            yield k, r.get("closed"), r["cost"], r.get("pnl")
    for minutes, closed, data in db.execute(
        "SELECT minutes,closed,payload FROM rapid_rounds WHERE filled=1 AND (closed IS NULL OR closed>=?)",
        (start,),
        many=True,
    ):
        r = json.loads(data)
        yield "fast" + str(minutes), closed, r["order"]["cost"], r.get("pnl")
    yield from db.execute(
        "SELECT strategy,closed,cost,pnl FROM lab_trades WHERE closed IS NULL OR closed>=?", (start,), many=True
    )


def stats(trades):
    net = peak = draw = cost = wins = 0
    days = defaultdict(float)
    for ts, c, pnl in sorted(trades, key=lambda r: r[0]):
        net += pnl
        peak = max(peak, net)
        draw = max(draw, peak - net)
        cost += c
        wins += pnl > 0
        days[bucket(ts)] += pnl
    n = len(trades)
    uncertainty = 2 * statistics.stdev(days.values()) * math.sqrt(len(days)) if len(days) > 1 else 0
    return dict(
        n=n,
        uncertainty=round(uncertainty, 6),
        wins=wins,
        days=len(days),
        hit=wins / n if n else None,
        net=round(net, 6),
        draw=round(draw, 6),
        cost=round(cost, 6),
        roi=net / cost if cost else None,
        upper=(statistics.mean(days.values()) + 2 * statistics.stdev(days.values()) / math.sqrt(len(days)))
        if len(days) > 1
        else None,
    )


def losing_weeks(trades, today):
    # Require two disjoint completed weeks of negative cost-adjusted performance.
    windows = []
    for end in (today - 7, today):
        rows = [r for r in trades if end - 7 <= bucket(r[0]) < end]
        s = stats(rows)
        if s["n"] < 30 or s["days"] < 5:
            return False
        windows.append(s["roi"])
    return all(v is not None and v <= -0.05 for v in windows)


def decision(s, persistent=False):
    if s["n"] < 30 or s["days"] < 7:
        return "观察", None
    if s["draw"] >= 30:
        return "淘汰", "30 日已结算最大回撤达到 30 美元"
    if s["upper"] < 0:
        return "淘汰", "活跃日平均净收益加两倍标准误仍为负"
    if persistent and s["net"] < 0:
        return "淘汰", "连续两个 7 日窗口各至少 30 笔、5 个结算日，收益成本比均不高于 −5%，且 30 日净亏损"
    if s["net"] <= s["draw"] + s.get("uncertainty", 0):
        return "观察", None
    return "参评", None


def report(db, now=None):
    now = int(time.time() if now is None else now)
    today = bucket(now)
    started = db.get("validation", {}).get("started", 0)
    start = max(started, midnight(today - 30))
    locked = defaultdict(float)
    realized = defaultdict(float)
    closed = defaultdict(list)
    daily = defaultdict(lambda: defaultdict(list))
    pending = defaultdict(int)
    # Balances cover the entire validation round, independent of the rolling score window.
    for key, stamp, cost, pnl in fetch(db, started):
        if key not in NAMES:
            continue
        if stamp is None:
            pending[key] += 1
            locked[key] += cost
        elif started <= stamp <= now:
            if not cost > 0 or not math.isfinite(cost) or not math.isfinite(pnl):
                raise ValueError("invalid closed trade")
            realized[key] += pnl
            if stamp < start:
                continue
            d = bucket(stamp)
            daily[d][key].append((stamp, cost, pnl))
            if d < today:
                closed[key].append((stamp, cost, pnl))
    db.execute("CREATE TABLE IF NOT EXISTS strategy_reports(day TEXT PRIMARY KEY,payload TEXT NOT NULL)")
    history = []
    for d in range(today, bucket(start) - 1, -1):
        day = ledger.day(midnight(d))
        rows = [dict(key=k, name=NAMES[k], **stats(v)) for k, v in sorted(daily[d].items())]
        if d < today:
            db.execute(
                """INSERT INTO strategy_reports(day,payload) VALUES(?,?) ON CONFLICT(day)
                DO UPDATE SET payload=excluded.payload WHERE strategy_reports.payload<>excluded.payload""",
                (day, json.dumps(rows, allow_nan=False, ensure_ascii=False)),
            )
        history.append(dict(day=day, rows=rows))
    board = []
    balances = db.get("lab:balances", {})
    for key, name in NAMES.items():
        s = stats(closed[key])
        status, why = decision(s, losing_weeks(closed[key], today))
        mark = "retired:" + key
        memo = "training:exit:" + key
        if why and not db.get(mark, False):
            db.put(memo, dict(at=now, reason=why, stats=s))
            db.put(mark, True)
        retired = db.get(mark, False)
        prior = db.get(memo, {}) if retired else {}
        if retired:
            status = "淘汰"
        valuation = balances.get("rows", {}).get(key, {})
        floating = 0 if not pending[key] else None
        if (
            pending[key]
            and 0 <= now - balances.get("atQuotes", 0) <= 15
            and valuation.get("pending") == pending[key]
            and abs(valuation.get("locked", -1) - locked[key]) < 0.00001
        ):
            floating = valuation.get("floating")
        board.append(
            dict(
                key=key,
                name=name,
                pending=pending[key],
                initial=ledger.INITIAL,
                floating=floating,
                equity=round(ledger.INITIAL + realized[key], 6),
                locked=round(locked[key], 6),
                cash=round(ledger.INITIAL + realized[key] - locked[key], 6),
                status=status,
                why=prior.get("reason"),
                retiredAt=prior.get("at"),
                today=stats(daily[today][key])["net"],
                week=stats([r for r in closed[key] if bucket(r[0]) >= today - 7])["net"],
                score=(s["net"] - s["draw"] - s["uncertainty"]) / s["cost"] if status == "参评" else None,
                **s,
            )
        )
    board.sort(
        key=lambda r: ({"参评": 0, "观察": 1, "淘汰": 2}[r["status"]], -(r["score"] or 0), -r["n"], r["key"])
    )
    lab.publish(
        db,
        "competition",
        rows=board,
        valuedAt=balances.get("atQuotes"),
        started=started,
        initial=ledger.INITIAL,
        history=history,
        day=history[0]["day"],
        active=sum(r["status"] == "参评" for r in board),
        retired=sum(r["status"] == "淘汰" for r in board),
    )
