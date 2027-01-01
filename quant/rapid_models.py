"""Per-horizon walk-forward check against an observable order-book baseline."""

from .rapid import baseline

MIN_ROWS = 140


class LightModel:
    """Use LightGBM's native API so the worker doesn't require scikit-learn."""

    def fit(self, x, y):
        import lightgbm as lgb
        import numpy as np

        self.model = lgb.train(
            dict(
                objective="binary",
                num_threads=1,
                num_leaves=7,
                max_depth=3,
                learning_rate=0.055,
                min_data_in_leaf=12,
                seed=47,
                verbosity=-1,
            ),
            lgb.Dataset(np.asarray(x, dtype=float), label=np.asarray(y)),
            num_boost_round=45,
        )

    def predict_proba(self, x, *, thread_count=1):
        import numpy as np

        p = self.model.predict(np.asarray(x, dtype=float), num_threads=thread_count)
        return np.column_stack((1 - p, p))


def classifiers():
    from catboost import CatBoostClassifier

    return {
        "LightGBM": LightModel(),
        "CatBoost": CatBoostClassifier(
            iterations=50,
            depth=3,
            learning_rate=0.06,
            random_seed=47,
            thread_count=1,
            verbose=False,
            allow_writing_files=False,
        ),
    }


def train(rows):
    fit, report, _ = train_comparison(rows)
    return fit, report


def train_comparison(rows):
    """Select the strict winner on the holdout. Keep both refits for isolated paper accounts."""
    samples = sorted((r for r in rows if r["label"] in (0, 1)), key=lambda r: r["end"])
    report = dict(n=len(samples), minimum=MIN_ROWS, using="盘口动量", scores={}, valid=0, reason="积累已结算样本")
    if len(samples) < MIN_ROWS:
        return {}, report, {}
    cut = samples[3 * len(samples) // 4]["end"]
    valid = [r for r in samples if r["end"] >= cut]
    first = min(r["at"] for r in valid)
    # Entire correlated time buckets go to the same side. Purge late settlements.
    earlier = [r for r in samples if r["end"] < cut and r["closed"] < first]
    if (
        len(earlier) < 80
        or len(valid) < 30
        or len({r["end"] for r in valid}) < 5
        or min(sum(r["label"] == c for r in earlier) for c in (0, 1)) < 12
    ):
        report["reason"] = "等待独立时间段和双向样本"
        return {}, report, {}

    def score(ps):
        return round(sum((p - r["label"]) ** 2 for p, r in zip(ps, valid)) / len(valid), 6)

    scores = report["scores"]
    scores["市场中价"] = score([r["x"][0] for r in valid])
    scores["盘口动量"] = score([baseline(r["x"]) for r in valid])
    report.update(valid=len(valid), reason="验证未优于两项基准")
    candidates = classifiers()
    for name, model in candidates.items():
        model.fit([r["x"] for r in earlier], [int(r["label"]) for r in earlier])
        ps = model.predict_proba([r["x"] for r in valid], thread_count=1)[:, 1]
        scores[name] = float(score(ps))
    winner = min(scores, key=scores.get)
    # Fit on all confirmed observations only after a chronological comparison.
    for candidate in candidates.values():
        candidate.fit([r["x"] for r in samples], [int(r["label"]) for r in samples])
    fit = {}
    if winner in candidates:
        report.update(using=winner, reason="本次时间验证领先")
        fit[winner] = candidates[winner]
    return fit, report, candidates


def predict(fit, x):
    if not fit:
        return baseline(x)
    p = float(next(iter(fit.values())).predict_proba([x], thread_count=1)[0][1])
    if not 0 <= p <= 1:
        raise ValueError("invalid model probability")
    return round(p, 6)
