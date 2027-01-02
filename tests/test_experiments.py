import tempfile
import unittest
from unittest.mock import patch

from quant import competition, copier, experiments as exp, feed, lab, model, rapid, signals, valuation, weather
from quant.rapid_worker import confirm
from quant.store import Store
from test_rapid import T, M, DONE, book, row


class MockModel:
    def __init__(self, p):
        self.p = p

    def predict_proba(self, x, *, thread_count):
        return [[1 - self.p, self.p]]


def pair(p):
    return [MockModel(p), MockModel(1-p)]


def validated(db, at):
    """Fixture for tests exercising the order lifecycle after forward validation."""
    from quant import trial_policy, trial_risk
    trial_policy.setup(db)
    report = trial_risk.review(db, at, "震荡")
    for item in report["rows"].values():
        for side in item["sides"].values():
            side["7"] = dict(ready=True, passed=True)
    db.trial_risk = report
    return report


def validated_fits(fast, policy):
    policy.risk = validated(fast.db, T)
    fast.validation[5] = dict(scores={
        name: {s: {str(i): dict(passed=True) for i in range(5)} for s in ("Up", "Down")}
        for name in ("LightGBM", "CatBoost")
    })
    fast.review(policy)


class TestTrials(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Store(folder.name + "/trials.sqlite")
        lab.setup(self.db)
        self.j = rapid.Journal(self.db)
        self.fast = exp.FastTrials(self.db, confirm)
        self.fast.models[5] = T, {"LightGBM": pair(0.82), "CatBoost": pair(0.19)}
        validated_fits(self.fast, exp.trial_policy.Policy(T))
        self.fast.refresh([M["slug"]], False)
        self.keys = ["trial_" + k + "_5" for k in exp.MODELS]
        self.market = dict(M, sides=["Yes", "No"], event="test", station="ABC", date="2027-01-01", end=T + 86400)

    def tick(self, delay, stamp=None):
        now = T + delay
        with (
            patch("time.time", return_value=now),
            patch.object(rapid, "features", return_value=[0.5, 0.02, 0.95, 0.1, 0.1, 9, 0.2]),
        ):
            self.fast.observe(M, book(stamp or now), now)

    def test_separate_requoted_orders_and_official_settlement(self):
        self.tick(31)
        self.tick(32, T + 31)
        for k in self.keys:
            self.assertFalse(lab.pending(self.db, k))
        self.tick(33)
        self.fast.refresh([], False)
        self.fast.refresh([M["slug"]], False)
        self.tick(47)
        self.tick(49)
        for k in self.keys:
            self.assertEqual(lab.summary(self.db, k)["n"], 1)
            self.assertEqual(lab.summary(self.db, k)["initial"], 10000)
        self.assertEqual(self.j.summary(T + 50)["active"], 0)
        self.assertIsNone(self.db.get("ledger"))
        self.j.record(dict(row(), order=None))
        self.assertTrue(self.j.settle(DONE, T + 335))
        with patch("time.time", return_value=T + 340), patch.object(feed, "read") as get:
            exp.settle_fast(self.db)
            exp.settle_fast(self.db)
            get.assert_not_called()
            valuation.publish(self.db)
            competition.report(self.db)
        rows = self.db.get("lab:balances")["rows"]
        for k in self.keys:
            self.assertEqual(rows[k]["closed"], 1)
            self.assertEqual(rows[k]["pending"], 0)
            self.assertEqual(rows[k]["cash"], rows[k]["equity"])
            self.assertEqual(rows[k]["pnl"] > 0, "cat" not in k)
        self.assertEqual(len(self.db.get("lab:competition")["rows"]), len(competition.NAMES))

    def test_stale_fit_and_pause(self):
        self.fast.models[5] = T - 1200, self.fast.models[5][1]
        self.tick(31)
        self.tick(33)
        self.assertEqual(self.fast.snapshot()[self.keys[1]]["status"], "等待有效训练")
        self.assertFalse(lab.pending(self.db, self.keys[1]))
        self.db.put("rapid_paused", True)
        self.assertFalse(lab.record(self.db, self.keys[1], "pause", T, 1, {}))
        self.assertTrue(lab.record(self.db, "wx04", "unrelated", T, 1, {}))
        self.db.put("rapid_paused", False)
        self.db.put("retired:" + self.keys[1], True)
        self.assertFalse(lab.record(self.db, self.keys[1], "retired", T, 1, {}))
        self.db.put("paused", True)
        self.assertFalse(lab.record(self.db, "wx04", "global", T, 1, {}))

    def test_fallback_checks_identity_and_settles_once_per_market(self):
        self.tick(31)
        self.tick(33)
        with (
            patch("time.time", return_value=T + 400),
            patch.object(feed, "read", return_value=dict(DONE, conditionId="other")) as get,
        ):
            exp.settle_fast(self.db)
            self.assertEqual(get.call_count, 1)
            self.assertEqual(lab.summary(self.db, self.keys[0])["closed"], 0)
            get.return_value = DONE
            exp.settle_fast(self.db)
            self.assertEqual(get.call_count, 2)
            self.assertEqual(lab.summary(self.db, self.keys[0])["closed"], 1)

    def test_valuation(self):
        self.tick(31)
        self.tick(33)
        self.db.stream_marks = book(T + 35)
        with patch("time.time", return_value=T + 35):
            valuation.publish(self.db)
        snap = self.db.get("lab:balances")
        first = snap["rows"][self.keys[0]]
        self.assertLess(first["floating"], 0)
        self.assertAlmostEqual(first["cash"] + first["locked"], 10000)
        self.assertAlmostEqual(first["equity"], 10000 + first["floating"])
        self.assertEqual(len(snap["recent"]), 3)
        with patch("time.time", return_value=T + 45):
            valuation.publish(self.db)
        stale = self.db.get("lab:balances")["rows"][self.keys[0]]
        self.assertIsNone(stale["floating"])
        self.assertIsNone(stale["equity"])
        self.assertEqual(stale["cash"], first["cash"])
        leg = dict(qty=5, end=T + 500, rate=0)
        shallow = dict(book(T)["1"], bids=[(0.51, 40)])
        self.assertIsNone(valuation.liquidation(leg, shallow, T))
        shallow["bids"].append((0.45, 10))
        self.assertAlmostEqual(valuation.liquidation(leg, shallow, T), 4 * 0.51 + 0.45 - 5 * signals.BUFFER)
        self.assertIsNone(valuation.liquidation(dict(leg, rate=None), shallow, T))

    def test_weather_bands_and_regular(self):
        self.db.put("training:wx-fc", {"ABC2027-01-01": dict(end=T + 86400, run=T - 50, maxima=[30] * 3)})
        with (
            patch("time.time", return_value=T),
            patch.object(feed, "books", return_value=book(T)),
            patch.object(weather, "contracts", return_value=([self.market], None)),
            patch.object(weather, "probability", return_value=0.57),
        ):
            weather.live(self.db)
            self.assertEqual(lab.summary(self.db, "wx04")["n"], 1)
            self.assertEqual(lab.summary(self.db, "weather")["n"], 0)
            self.assertEqual(lab.summary(self.db, "wx12")["n"], 0)
            for group in exp.ORDINARY:
                self.db.put("model:" + group, dict(version=2, slope=0.7, ready=False, updated=T))
            with (
                patch.object(feed, "page", return_value=([self.market], None)),
                patch.object(model, "predict", return_value=0.59),
            ):
                exp.regular(self.db)
                exp.regular(self.db)
            for key in exp.ORDINARY.values():
                self.assertEqual(lab.summary(self.db, key)["n"], 1)
        with patch("time.time", return_value=T + 86410), patch.object(feed, "payout", return_value=1) as payout:
            lab.resolve_singles(self.db)
            payout.assert_called_once()
            for key in ["wx04", *exp.ORDINARY.values()]:
                self.assertEqual(lab.summary(self.db, key)["closed"], 1)

    def test_wider_wallet_check(self):
        top = [dict(user_id=str(i)) for i in range(100)]
        with (
            patch.object(feed, "leaderboard", return_value=top) as get,
            patch.object(feed, "wallet", side_effect=lambda r, trades: r),
            patch.object(
                copier, "evaluate", side_effect=lambda r: dict(eligible=True, address=r["user_id"], robust=10)
            ),
        ):
            copier.rank(self.db)
        get.assert_called_once_with(100)
        self.assertEqual(self.db.get("lab:ranking")["checked"], 100)
        self.assertEqual(self.db.get("lab:leaders")["qualified"], 100)
