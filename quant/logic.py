"""Walk the open catalogue. Only compose payoffs justified by explicit rules."""

from collections import defaultdict
import math
import re
import time

from . import aligned, feed, lab, signals
from .rapid_stream import reason

KEY = "training:logic-scan"


def groups(event, now):
    pools = defaultdict(list)
    if not event.get("id") or event.get("closed") or event.get("archived"):
        return {}
    seen = set()
    for raw in event.get("markets") or []:
        try:
            if (
                not (raw.get("active") and raw.get("acceptingOrders") and raw.get("enableOrderBook"))
                or raw.get("closed")
                or raw.get("archived")
                or raw.get("tradingEligible") is False
            ):
                continue
            m = feed.market(dict(raw, events=[event]))
            if (
                not m
                or m["rate"] is None
                or m["end"] <= now + 15
                or m["sides"] != ["Yes", "No"]
                or m["condition"] in seen
            ):
                continue
            seen.add(m["condition"])
            if m["neg"]:
                pools["exclusive", m["neg"], m["end"]].append(m)
                continue
            match = re.fullmatch(
                r"Will the price of (.+?) be above \$([0-9][0-9,]*(?:\.\d+)?) on (.+)\?", m["title"]
            )
            src = raw.get("resolutionSource", "")
            pair = re.fullmatch(r"https://www\.binance\.com/en/trade/([A-Z0-9]+)_USDT", src)
            rule = " ".join(raw.get("description", "").split())
            if not match or not pair or f"Binance 1 minute candle for {pair[1]}/USDT closing at 12:00" not in rule:
                continue
            if (
                'higher than the price specified in the title. Otherwise, this market will resolve to "No".'
                not in rule
            ):
                continue
            price = match[2].replace(",", "")
            if (
                price != m["outcome"].lstrip("$").replace(",", "")
                or not math.isfinite(float(price))
                or float(price) <= 0
            ):
                continue
            m.update(strike=float(price))
            pools["above", src, m["end"], match[1], match[3], rule].append(m)
        except (ValueError, TypeError, KeyError, AttributeError, IndexError):
            continue
    return {k: v for k, v in pools.items() if len(v) >= 2}


def candidates(groups, books, now):
    # For fixed size and depth, cheapest distinct No legs dominate other subsets.
    for key, items in groups.items():
        event = items[0]["event"]
        if key[0] == "exclusive":
            options = []
            for m in items:
                leg = signals.quote(m, 1, books, now, aligned.QTY)
                if leg and now - leg["ts"] <= 3:
                    options.append((leg["cost"], m))
            chosen = {}
            for cost, m in sorted(options, key=lambda v: (v[0], v[1]["id"])):
                chosen.setdefault(m["outcome"].casefold(), m)
                if len(chosen) == 3:
                    break
            for size in (2, 3):
                if len(chosen) >= size:
                    legs = (
                        sorted(chosen.values(), key=lambda m: m["id"])
                        if len(chosen) == size
                        else list(chosen.values())[:size]
                    )
                    yield event, f"互斥 · {size} 个否", [(m, 1) for m in legs], size - 1
        else:
            # Each higher No can be paired with the cheapest lower Yes.
            best = None
            for m in sorted(items, key=lambda m: m["strike"]):
                if best and best[1]["strike"] < m["strike"]:
                    yield event, "同源价格阶梯", [(best[1], 0), (m, 1)], 1
                q = signals.quote(m, 0, books, now, aligned.QTY)
                if q and now - q["ts"] <= 3 and (not best or q["cost"] < best[0]):
                    best = q["cost"], m


def scan(db):
    state = db.get(KEY, {})
    cursor = state.get("cursor")
    rounds = state.get("rounds", 0)
    params = dict(active="true", closed="false", limit=18, order="id", ascending="false")
    if cursor:
        params["after_cursor"] = cursor
    else:
        state = dict(events=0, markets=0, groups=0, skipped=0, checked=0, qualified=0, unpriced=0, rows=[])
    page = feed.read(feed.GAMMA + "/events/keyset", params)
    events = page["events"]
    nxt = page.get("next_cursor")
    if not isinstance(events, list) or (cursor and cursor == nxt):
        raise ValueError("目录分页异常")
    pools = []
    for e in events:
        state["events"] += 1
        state["markets"] += len(e.get("markets") or [])
        matches = groups(e, time.time())
        if not matches:
            state["skipped"] += 1
        state["groups"] += len(matches)
        pools.extend(matches.items())
    # Bound each order book request even for very large events.
    errors = []
    batch = []
    for key, items in pools:
        for i in range(0, len(items), 45):
            part = items[i : i + 45]
            if not batch or sum(len(g) for g in batch[-1].values()) + len(part) > 50:
                batch.append({})
            batch[-1][(key[0], items[0]["event"], key, i)] = part
    for pack in batch:
        markets = [m for group in pack.values() for m in group]
        try:
            books = feed.books(markets)
        except Exception as exc:
            state["unpriced"] += len(pack)
            errors.append(reason(exc))
            continue
        now = time.time()
        top = {}
        for key, items in pack.items():
            found = False
            for spec in candidates({key: items}, books, now):
                q = aligned.quote(spec, books, now)
                if not q:
                    continue
                found = True
                state["checked"] += 1
                if spec[0] not in top or top[spec[0]][0]["edge"] < q["edge"]:
                    top[spec[0]] = q, spec
            if not found:
                state["unpriced"] += 1
        good = []
        for q, spec in top.values():
            state["rows"].append(
                dict(
                    at=int(now),
                    name=spec[1],
                    title=q["legs"][0]["title"],
                    edge=q["edge"],
                    cost=q["cost"] / aligned.QTY,
                    floor=spec[3],
                )
            )
            if q["eligible"]:
                state["qualified"] += 1
                good.append((q, spec))
        state["rows"] = sorted(state["rows"], key=lambda r: -r["edge"])[:5]
        if good:
            time.sleep(1.1)
            try:
                again = feed.books([m for _, spec in good for m, i in spec[2]])
            except Exception as exc:
                errors.append(reason(exc))
                continue
            ts = time.time()
            for first, spec in good:
                aligned.confirm(db, "logic", first, aligned.quote(spec, again, ts), ts, ts - now)
    state.update(rounds=rounds + int(not nxt))
    state.pop("cursor", None)
    db.put(KEY, dict(state, cursor=nxt))
    lab.publish(db, "logic", **state, error=errors[0] if errors else None, **lab.summary(db, "logic"))
