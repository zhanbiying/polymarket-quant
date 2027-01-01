"""Point-in-time wallet selection and delayed paper fills. Public data only."""

import math
import re
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from . import feed, lab, signals
from .rapid_stream import reason

DAY = 86400


def score(w, positions, now):
    by_event = defaultdict(float)
    seen = set()
    addr = w["address"].lower()
    days = set()
    for r in positions:
        when = int(r["last_event_at"])
        key = (r["condition_id"], str(r["token_id"]))
        if (
            r.get("status") != "CLOSED"
            or r["proxy_wallet"].lower() != addr
            or not r.get("event_id")
            or key in seen
            or not 0 <= now - when <= 90 * DAY
        ):
            continue
        v = float(r["realized_pnl"])
        if not math.isfinite(v):
            raise ValueError("invalid PnL")
        by_event[r["event_id"]] += v
        seen.add(key)
        days.add(when // DAY)
    wins = [v for v in by_event.values() if v > 0]
    losses = -sum(min(0, v) for v in by_event.values())
    pf = sum(wins) / losses if losses else None
    n, pnl = len(by_event), sum(by_event.values())
    robust = pnl - max(wins, default=0)
    reasons = []
    if n < 200 or len(days) < 7:
        reasons.append("事件不足 200 或不足 7 天")
    if pf is None or pf < 1.5 or robust <= 0:
        reasons.append("盈亏比或稳定性不足")
    if w["days"] < 20 or w["positive"] < w["days"] * 0.55 or float(w["pnl"]) <= 0:
        reasons.append("月度表现待验证")
    return dict(
        address=addr,
        name=w["name"],
        events=n,
        days=len(days),
        pf=pf,
        hit=len(wins) / n if n else None,
        net=round(pnl, 4),
        robust=round(robust, 4),
        eligible=not reasons,
        why=" · ".join(reasons) or "可观察",
    )


def evaluate(w):
    addr = w["address"]
    if not re.fullmatch(r"0x[\da-fA-F]{40}", addr):
        raise ValueError("invalid wallet")
    rows = feed.read(
        feed.DATA + "/positions",
        dict(user=addr, status="CLOSED", sort_by="TIMESTAMP", sort_direction="DESC", limit=500),
    )["data"]
    return score(w, rows, int(time.time()))


def rank(db):
    # This wider universe is independent of the lightweight recent-trades widget.
    month = feed.leaderboard(100)[:100]
    candidates = {w["user_id"].lower(): w for w in month}
    if not candidates:
        raise ValueError("钱包榜未更新")
    out, errors = [], []

    def load(row):
        return evaluate(feed.wallet(row, trades=False))

    def progress(n):
        lab.publish(db, "ranking", target=len(candidates), checked=n, failedCount=len(errors))

    progress(0)
    with ThreadPoolExecutor(max_workers=3) as pool:
        for i, f in enumerate(as_completed([pool.submit(load, w) for w in candidates.values()]), 1):
            try:
                out.append(f.result())
            except Exception as exc:
                errors.append(reason(exc))
            if i % 5 == 0 or i == len(candidates):
                progress(i)
    if not out:
        raise RuntimeError("wallet history unavailable")
    out.sort(key=lambda w: (w["eligible"], w["robust"], w["address"]), reverse=True)
    lab.publish(
        db,
        "leaders",
        rows=out,
        qualified=sum(w["eligible"] for w in out),
        failedCount=len(errors),
        target=len(candidates),
        error=errors[0] if errors else None,
    )


def consensus(trades, ranked, now):
    groups = defaultdict(dict)
    for addr, values in trades.items():
        for t in values:
            when = int(t["timestamp"])
            if (
                t["proxy_wallet"].lower() != addr
                or not ranked < when <= now
                or now - when > 180
                or not t.get("condition_id")
                or not t.get("token_id")
                or not t.get("event_slug")
            ):
                continue
            groups[t["event_slug"]].setdefault(addr, []).append(t)
    for event, wallets in groups.items():
        if len(wallets) < 2:
            continue
        ticks = [t for ts in wallets.values() for t in ts]
        sides = {(t["condition_id"], str(t["token_id"])) for t in ticks}
        if len(sides) != 1 or any(t["side"] != "BUY" for t in ticks):
            continue
        cid, token = sides.pop()
        yield dict(
            event=event,
            cid=cid,
            token=token,
            n=len(wallets),
            wallets=sorted(wallets),
            price=min(float(t["price"]) for t in ticks),
            first=min(int(t["timestamp"]) for t in ticks),
        )


def attempt(db, c):
    markets = feed.read(feed.GAMMA + "/markets", {"condition_ids": c["cid"]})
    for raw in markets:
        if (
            raw.get("conditionId") != c["cid"]
            or raw.get("closed")
            or not raw.get("active")
            or not raw.get("acceptingOrders")
            or not raw.get("enableOrderBook")
            or raw.get("tradingEligible") is False
        ):
            continue
        m = feed.market(raw)
        if not m or m["slug"] != c["event"] or c["token"] not in m["tokens"]:
            continue
        books = feed.books([m])
        now = time.time()
        if now - c["first"] > 180 or not 300 < m["end"] - now < 30 * DAY:
            return False
        leg = signals.quote(m, m["tokens"].index(c["token"]), books, now, 5)
        if not leg or leg["ts"] < c["first"] or leg["cost"] / 5 > c["price"] + 0.02:
            return False
        return lab.record(db, "copy", c["event"], now, leg["cost"], dict(leg, signal=c))
    return False


def follow(db):
    leaders = db.get("lab:leaders", {})
    now = int(time.time())
    fresh = 0 <= now - leaders.get("at", 0) < 2700 and not leaders.get("failed")
    trades = {}
    if fresh:
        with ThreadPoolExecutor(max_workers=3) as pool:
            calls = {
                w["address"]: pool.submit(feed.read, feed.DATA + "/trades", dict(user=w["address"], limit=100))
                for w in leaders["rows"]
                if w["eligible"]
            }
            trades = {a: f.result()["data"] for a, f in calls.items()}
        if time.time() - leaders["at"] >= 2700 or db.get("lab:leaders", {}).get("at") != leaders["at"]:
            return
    ideas = list(consensus(trades, leaders.get("at", now), int(time.time())))
    for c in ideas[:4]:
        attempt(db, c)
    lab.publish(db, "copy", watching=len(trades), signals=len(ideas), fresh=fresh, **lab.summary(db, "copy"))
