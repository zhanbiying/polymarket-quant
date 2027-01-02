"""Per-minute observations and independent Up/Down fits for paper experiments."""

import json
import math
from collections import Counter, defaultdict

from . import rapid_models

SIDES = ("Up", "Down")


def setup(db):
    # Survives validation rotations. Labels come only from the verified journal.
    db.execute("""CREATE TABLE IF NOT EXISTS minute_features(
        slug TEXT NOT NULL, minute INTEGER NOT NULL, minutes INTEGER NOT NULL,
        ends BIGINT NOT NULL, observed BIGINT NOT NULL, market_id TEXT NOT NULL,
        condition_id TEXT NOT NULL, vectors TEXT NOT NULL, PRIMARY KEY(slug,minute))""")
    db.execute("CREATE INDEX IF NOT EXISTS minute_recent ON minute_features(minutes,ends)")


def features(market, books, x):
    """Use the actual spread and depth on the selected token, not a synthetic opposite book."""
    result = []
    for i, token in enumerate(market["tokens"]):
        book = books[token]
        bid, ask = book["bids"][0][0], book["asks"][0][0]
        sign = 1 - 2 * i
        result.append(
            [
                (ask + bid) / 2,
                ask - bid,
                *(sign * v for v in x[2:5]),
                *x[5:],
                math.log1p(sum(q for _, q in book["bids"][:3])),
                math.log1p(sum(q for _, q in book["asks"][:3])),
            ]
        )
    return result


def sample(db, market, now, vectors):
    if not market["start"] <= now < market["end"] - 20:
        return
    db.execute(
        """INSERT INTO minute_features(slug,minute,minutes,ends,observed,market_id,condition_id,vectors)
           SELECT ?,?,?,?,?,?,?,? WHERE NOT EXISTS
           (SELECT 1 FROM snapshots WHERE name IN ('paused','rapid_paused') AND payload='true')
           ON CONFLICT(slug,minute) DO NOTHING""",
        (
            market["slug"],
            int(now - market["start"]) // 60,
            market["minutes"],
            market["end"],
            int(now),
            market["id"],
            market["condition"],
            json.dumps(vectors, allow_nan=False, separators=(",", ":")),
        ),
    )


def samples(db, minutes, at):
    # Equal caps by minute. Do not flood later windows with archived opening snapshots.
    rows = db.execute(
        """SELECT minute,observed,ends,closed,vectors,market_id,condition_id,payload,slug FROM (
            SELECT f.*,r.closed,r.payload,
                   row_number() OVER (PARTITION BY f.minute ORDER BY f.ends DESC,f.slug) AS recency
            FROM minute_features f JOIN learning_rounds r
            ON f.slug=r.slug AND f.ends=r.ends AND f.minutes=r.minutes
            WHERE f.minutes=? AND f.ends>=? AND f.observed<f.ends AND r.closed>=f.ends AND r.closed<?
           ) s WHERE recency<=? ORDER BY ends,slug,minute""",
        (minutes, int(at) - 7 * 86400, int(at), 3000 // minutes),
        many=True,
    )
    result = []
    for minute, observed, end, closed, data, mid, condition, payload, slug in rows:
        m = json.loads(payload)
        if (
            m["id"] == mid
            and m["condition"] == condition
            and m["slug"] == slug
            and m["label"] in (0, 1)
            and 0 <= minute < minutes
            and (observed - end + minutes * 60) // 60 == minute
        ):
            result.append(
                dict(
                    at=observed,
                    end=end,
                    closed=closed,
                    minute=minute,
                    slug=slug,
                    y=int(m["label"]),
                    x=json.loads(data),
                )
            )
    return result


def probabilities(pair, vectors):
    values = [
        float(model.predict_proba([x], thread_count=1)[0][1])
        for model, x in zip(pair, vectors, strict=True)
    ]
    if len(values) != 2 or not all(0 <= p <= 1 for p in values):
        raise ValueError("invalid side forecasts")
    # Never inflate confidence to force a bet. Remove overlapping probability mass.
    return tuple(p / max(1.0, sum(values)) for p in values)


def train(rows):
    """Hold out entire expiries. Never fit on a label not yet available at the split."""
    contracts = {r["slug"] for r in rows}
    ends = sorted({r["end"] for r in rows})
    info = dict(
        contracts=len(contracts),
        minutes=dict(Counter(r["minute"] for r in rows)),
        scores={},
        reason="积累分时样本",
    )
    if len(contracts) < rapid_models.MIN_ROWS or len(ends) < 20:
        return {}, info
    cut = ends[len(ends) * 3 // 4]
    valid = [r for r in rows if r["end"] >= cut]
    first = min(r["at"] for r in valid)
    past = [r for r in rows if r["end"] < cut and r["closed"] < first]
    if len({r["slug"] for r in past}) < 80 or any(
        len({r["slug"] for r in past if r["y"] == y}) < 12 for y in (0, 1)
    ):
        return {}, info
    # Each side has its own features, target, fitted estimator and validation score.
    pools = [rapid_models.classifiers(), rapid_models.classifiers()]
    models = {}
    support = Counter(r["minute"] for r in past)
    for name in pools[0]:
        pair = [pool[name] for pool in pools]
        for i, model in enumerate(pair):
            model.fit([r["x"][i] for r in past], [r["y"] ^ i for r in past])
        predictions = [
            model.predict_proba([r["x"][i] for r in valid], thread_count=1) for i, model in enumerate(pair)
        ]
        scores = info["scores"][name] = {}
        for i, side in enumerate(SIDES):
            groups = defaultdict(list)
            for j, r in enumerate(valid):
                ps = [float(v[j][1]) for v in predictions]
                if not all(0 <= p <= 1 for p in ps):
                    raise ValueError("invalid validation prediction")
                pred = ps[i] / max(1.0, sum(ps))
                y = r["y"] ^ i
                groups[r["minute"]].append((r["end"], (pred - y) ** 2, (r["x"][i][0] - y) ** 2))
            scores[side] = {}
            for minute, cases in groups.items():
                n = len(cases)
                periods = len({x[0] for x in cases})
                brier = sum(x[1] for x in cases) / n
                market = sum(x[2] for x in cases) / n
                scores[side][str(minute)] = dict(
                    n=n,
                    periods=periods,
                    brier=round(brier, 6),
                    market=round(market, 6),
                    passed=support[minute] >= 80 and n >= 30 and periods >= 10 and brier < market,
                )
        # Refit only after the independent scores have been frozen.
        for i, model in enumerate(pair):
            model.fit([r["x"][i] for r in rows], [r["y"] ^ i for r in rows])
        models[name] = pair
    info["reason"] = "按方向与入场分钟验证"
    return models, info
