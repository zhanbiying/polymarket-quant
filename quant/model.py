"""Regularized logistic calibration of public midpoints, with a forward holdout."""

import hashlib
import math
import time
from concurrent.futures import ThreadPoolExecutor

from . import feed

DAY = 86400


def logit(p):
    return math.log(p / (1 - p))


def predict(model, p):
    value = model["intercept"] + model["slope"] * logit(p)
    return 1 / (1 + math.exp(-max(-35, min(35, value))))


def fit(rows):
    # Ridge prior at the unchanged market probability: intercept=0, slope=1.
    a, b = 0.0, 1.0
    for _ in range(15):
        u, v, aa, ab, bb = -8 * a, 8 * (1 - b), 8.0, 0.0, 8.0
        for row in rows:
            x = logit(row["price"])
            p = predict({"intercept": a, "slope": b}, row["price"])
            w = p * (1 - p)
            u += row["label"] - p
            v += (row["label"] - p) * x
            aa += w
            ab += w * x
            bb += w * x * x
        d = aa * bb - ab * ab
        a += (bb * u - ab * v) / d
        b += (aa * v - ab * u) / d
    return {"intercept": a, "slope": b}


def walk_forward(rows):
    """Test three earlier periods without looking at the final holdout."""
    checks = []
    borders = [rows[len(rows) * k // 6]["at"] // DAY * DAY for k in (3, 4, 5)]
    for start, end in zip(borders, borders[1:] + [rows[-1]["at"] + 1]):
        test = [r for r in rows if start <= r["at"] < end]
        events = {r["event"] for r in test}
        past = [r for r in rows if r["known"] < start and r["event"] not in events]
        if len(events) < 10 or len(past) < 30 or len({r["label"] for r in past}) < 2:
            continue
        model = fit(past)
        scores = [(predict(model, x["price"]) - x["label"]) ** 2 for x in test]
        base = [(x["price"] - x["label"]) ** 2 for x in test]
        checks.append(
            dict(
                start=start,
                count=len(test),
                brier=sum(scores) / len(test),
                base=sum(base) / len(test),
            )
        )
    return checks


def train(samples, now):
    rows = sorted(
        (r for r in samples if r["at"] < r["known"] <= now and 0 < r["price"] < 1),
        key=lambda r: r["at"],
    )
    result = dict(version=2, samples=len(rows), train=0, test=0, ready=False, status="积累历史样本")
    if len(rows) < 80:
        return result
    split = rows[len(rows) * 3 // 4]["at"] // DAY * DAY
    test = [r for r in rows if r["at"] >= split]
    events = {r["event"] for r in test}
    earlier = [r for r in rows if r["known"] < split and r["event"] not in events]
    result.update(train=len(earlier), test=len(test), split=split)
    if (
        len(earlier) < 50
        or len(events) < 20
        or min(sum(r["label"] == y for r in earlier) for y in (0, 1)) < 5
    ):
        return result
    model = fit(earlier)
    score = sum((predict(model, r["price"]) - r["label"]) ** 2 for r in test) / len(test)
    base = sum((r["price"] - r["label"]) ** 2 for r in test) / len(test)
    folds = walk_forward(earlier)
    wins = sum(f["brier"] < f["base"] for f in folds)
    result.update(folds=folds, fold_wins=wins)
    ready = (
        len(folds) == 3
        and wins >= 2
        and len(events) >= 50
        and len({r["at"] // DAY for r in test}) >= 7
        and min(sum(r["label"] == y for r in test) for y in (0, 1)) >= 5
        and score < base
        and model["slope"] > 0
    )
    return dict(
        result,
        **model,
        ready=ready,
        brier=score,
        base=base,
        status="跟踪验证" if ready else "仅观察",
    )


def collect(store, group, rounds=1):
    key = "training:" + str(feed.TAGS[group])
    state = store.get(key, {"rows": {}, "tried": [], "step": 0})
    tried = set(state["tried"])
    now = int(time.time())
    for _ in range(rounds):
        step = state["step"] % 60
        # Walk the last six months in three-day slices. Sample one contract
        # per event by ID hash, independently of winner and closing price.
        end = now // DAY * DAY - (1 + step * 3) * DAY
        raw, _, _ = feed.page(group=group, closed=True, start=end - 3 * DAY, end=end)
        choices = {}
        for r in sorted(raw, key=lambda x: hashlib.sha256(x["id"].encode()).digest()):
            if (
                r["event"] not in tried
                and r["event"] not in state["rows"]
                and r["sides"] == ["Yes", "No"]
                and r["known"] <= now
            ):
                choices.setdefault(r["event"], r)
        batch = list(choices.values())[:12]
        errors = 0
        with ThreadPoolExecutor(max_workers=3) as pool:
            pending = [(row, pool.submit(feed.historical, row)) for row in batch]
            for item, future in pending:
                try:
                    sample = future.result()
                except Exception:
                    errors += 1
                    continue
                tried.add(item["event"])
                if sample:
                    state["rows"][sample["event"]] = sample
        if batch and errors == len(batch):
            raise RuntimeError("历史价格请求全部失败")
        state["rows"] = {k: v for k, v in state["rows"].items() if v["at"] >= now - 186 * DAY}
        state["step"] += 1
        state["tried"] = sorted(tried) if state["step"] % 60 else []
        store.put(key, state)
        report = train(state["rows"].values(), now)
        store.put(
            "model:" + group,
            dict(report, updated=int(time.time()), failed=errors, pages=state["step"]),
        )
