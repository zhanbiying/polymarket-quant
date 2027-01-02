import tempfile
import unittest
from importlib.util import find_spec
from unittest.mock import patch

from test_rapid import M, T, book, row, DONE
from test_experiments import pair, validated_fits

from quant import directional, experiments, lab, learning, rapid, trial_policy, trial_risk
from quant.rapid_worker import confirm
from quant.store import Store

KEY = "trial_lgb_5"
DAY = trial_risk.DAY


def dataset():
    return [
        dict(
            slug=str(i),
            at=T + i * 300 + 30 + minute * 60,
            end=T + (i + 1) * 300,
            closed=T + (i + 1) * 300 + 2,
            minute=minute,
            y=i % 2,
            x=[[0.5, i % 2, minute], [0.5, 1 - i % 2, minute]],
        )
        for i in range(160)
        for minute in range(3)
    ]


class TestDirectional(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Store(folder.name + "/paper.db")
        lab.setup(self.db)
        self.j = rapid.Journal(self.db)
        trial_policy.setup(self.db)

    def check(self, key=KEY, prob=0.72, qualified=True):
        now = T + 33
        leg = rapid.choose(M, book(now), now, 0.72)
        return trial_risk.check(self.db, key, M, book(now), now, leg, prob, qualified=qualified)

    def seed(self, n=30, periods=10, prob=0.8, cost=5, age=60, side="Up", offset=0):
        for i in range(n):
            end = T - age - 300 * (i % periods)
            self.db.execute(
                """INSERT INTO direction_checks VALUES
                (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    KEY,
                    str(i + offset),
                    end - 100,
                    end,
                    "51",
                    "cond",
                    "1",
                    side,
                    "BTC",
                    "震荡",
                    "1–3 分钟",
                    prob,
                    0.5,
                    10,
                    cost,
                    int(i % 5 != 0),
                    end + 1,
                ),
            )

    def refresh(self, at=T):
        report = trial_risk.review(self.db, at, "震荡")
        self.db.trial_risk = report
        return report["rows"][KEY]

    def test_all_minutes_collected_after_first_record_and_no_label_leakage(self):
        fast = experiments.FastTrials(self.db, confirm)
        self.j.record(dict(row(), order=None))
        fast.refresh([M["slug"]], False)
        fast.review(trial_policy.Policy(T))
        for age in (31, 32, 72, 125, 181, 260, 285):
            now = T + age
            with (
                patch.object(rapid, "features", return_value=row()["x"]),
                patch("time.time", return_value=now),
            ):
                fast.observe(M, book(now), now)
        self.assertEqual(self.db.execute("SELECT count(*) FROM minute_features")[0], 5)
        self.assertFalse(directional.samples(self.db, 5, T + 310))
        self.j.settle(DONE, T + 350)
        learning.sync(self.db, T + 360)
        self.assertFalse(directional.samples(self.db, 5, T + 350))
        data = directional.samples(self.db, 5, T + 351)
        self.assertEqual([r["minute"] for r in data], list(range(5)))
        self.assertTrue(all(r["y"] == 1 for r in data))
        self.db.execute("UPDATE minute_features SET condition_id='wrong'")
        self.assertFalse(directional.samples(self.db, 5, T + 355))

    def test_duplicates_do_not_inflate_support_and_purge_late_results(self):
        data = dataset()
        with patch.object(directional.rapid_models, "classifiers") as factory:
            self.assertFalse(directional.train(data[:300])[0])
            self.assertFalse(directional.train([dict(r, closed=T + 999999) for r in data])[0])
            factory.assert_not_called()

    @unittest.skipUnless(find_spec("lightgbm") and find_spec("catboost"), "install rapid requirements")
    def test_directional_fits_use_separate_targets_and_expiry_holdout(self):
        data = dataset()
        fits, info = directional.train(data)
        self.assertEqual(set(fits), {"LightGBM", "CatBoost"})
        for name, models in fits.items():
            self.assertIsNot(models[0], models[1])
            for side in directional.SIDES:
                metric = info["scores"][name][side]["1"]
                self.assertEqual(metric["n"], 40)
                self.assertTrue(metric["passed"])
            up, down = directional.probabilities(models, data[3]["x"])
            self.assertGreater(up, down)
            self.assertLessEqual(up + down, 1.000001)

    def test_only_qualified_side_trades_and_net_includes_fees(self):
        self.seed()
        state = self.refresh()
        self.assertTrue(state["sides"]["Up"]["7"]["passed"])
        self.assertEqual(self.check(), "")
        self.assertIn("积累", trial_risk.restriction(state, "Down"))
        self.assertIn("收益不足", self.check(prob=0.515))
        self.assertIn("分钟", self.check(qualified=False))
        self.assertEqual(self.db.execute("SELECT count(*) FROM direction_checks")[0], 31)
        self.assertFalse(lab.pending(self.db, KEY))

    def test_benchmark_and_coverage_fail_closed(self):
        self.seed(periods=9)
        self.refresh()
        self.assertIn("积累", self.check())
        self.db.execute("DELETE FROM direction_checks")
        self.seed(prob=0.4)
        r = self.refresh()
        self.assertGreater(r["sides"]["Up"]["7"]["net"], 0)
        self.assertIn("中价", self.check())
        self.db.execute("UPDATE direction_checks SET prob=0.8,cost=9")
        self.refresh()
        self.assertIn("净亏损", self.check())
        self.refresh(T - 160)
        self.assertIn("等待最新", self.check())

    def test_rolling_statistics_and_context_gate(self):
        self.seed(n=60)
        self.seed(age=2 * DAY, offset=100)
        self.seed(age=10 * DAY, offset=200)
        self.seed(age=31 * DAY, offset=300)
        r = self.refresh()
        self.assertEqual([r["sides"]["Up"][str(i)]["n"] for i in (1, 7, 30)], [60, 90, 120])
        self.db.execute("UPDATE direction_checks SET coin='ETH'")
        self.seed(cost=9, offset=400)
        self.refresh()
        self.assertIn("BTC", self.check())

    def test_same_tick_exposure_and_restored_losing_session_keep_shadow_observations(self):
        for i in range(3):
            self.assertTrue(lab.record(self.db, KEY, str(i), T - 20, 10, dict(side="Down")))
        self.assertFalse(lab.record(self.db, KEY, "extra", T - 20, 1, {}))
        for i in range(3):
            lab.settle(self.db, KEY, str(i), T - 5, -10)
        self.assertFalse(lab.record(self.db, KEY, "extra", T, 1, {}))
        self.assertTrue(lab.record(self.db, "fair5", "other", T, 1, {}))
        self.assertTrue(self.refresh()["blocked"])
        self.assertEqual(self.check(), "亏损熔断")
        self.assertEqual(self.db.execute("SELECT count(*) FROM direction_checks")[0], 1)
        self.assertFalse(lab.pending(self.db, KEY))
        self.j.record(dict(row(), order=None))
        self.j.settle(DONE, T + 370)
        learning.sync(self.db, T + 371)
        self.assertFalse(self.refresh(T + 370)["sides"]["Up"])
        self.assertEqual(self.refresh(T + 371)["sides"]["Up"]["1"]["wins"], 1)
        self.assertEqual(self.refresh(T + 372)["windows"]["1"]["net"], -30)
        recent = self.refresh(T + DAY + 30)
        self.assertFalse(recent["blocked"])
        self.assertEqual(recent["windows"]["7"]["net"], -30)
        self.assertIn("积累", trial_risk.restriction(recent, "Up"))

    def test_one_sided_history_blocks_only_dominant_direction(self):
        for i in range(20):
            self.assertTrue(
                lab.record(self.db, KEY, str(i), T - 30, 1, dict(side="Up" if i < 16 else "Down"), 0)
            )
        self.seed()
        self.seed(side="Down", offset=50)
        r = self.refresh()
        self.assertEqual(r["bias"], "Up")
        self.assertIn("集中", self.check())
        self.assertEqual(trial_risk.restriction(r, "Down"), "")

    def test_unvalidated_fit_cannot_open_despite_high_prediction(self):
        fast = experiments.FastTrials(self.db, confirm)
        fast.models[5] = T, {"LightGBM": pair(0.9)}
        fast.refresh([M["slug"]], False)
        validated_fits(fast, trial_policy.Policy(T))
        fast.validation[5]["scores"]["LightGBM"]["Up"]["0"]["passed"] = False
        with patch.object(rapid, "features", return_value=row()["x"]):
            for age in (31, 33):
                with patch("time.time", return_value=T + age):
                    fast.observe(M, book(T + age), T + age)
        self.assertFalse(lab.pending(self.db, KEY))
        self.assertIn("分钟", fast.snapshot()[KEY]["status"])
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM direction_checks WHERE strategy=?", (KEY,))[0], 1
        )

    def test_calibration_does_not_grant_permission_to_opposite_side(self):
        p = trial_policy.Policy(T)
        for i in range(36):
            p.add(KEY, str(i), T - i * 300, T - i * 300 - 40, 2, "震荡", "Up", 0.6, 0, 10, 5, 0.50)
            p.add(KEY, "d" + str(i), T - i * 300, T - i * 300 - 40, 2, "震荡", "Down", 0.6, 0, 10, 5)
        self.assertTrue(p.decide(KEY, 2, "Up", 0.6)["calibrated"])
        self.assertFalse(p.decide(KEY, 2, "Down", 0.6)["calibrated"])

    def test_shadow_mismatches_and_pause_cannot_create_evidence(self):
        self.refresh()
        self.db.put("paused", True)
        self.check()
        self.assertEqual(self.db.execute("SELECT count(*) FROM direction_checks")[0], 0)
        self.db.put("paused", False)
        self.check()
        self.j.record(dict(row(), order=None))
        self.j.settle(DONE, T + 310)
        self.db.execute("UPDATE direction_checks SET token='wrong'")
        learning.sync(self.db, T + 315)
        self.refresh(T + 320)
        self.assertEqual(self.db.execute("SELECT count(closed) FROM direction_checks")[0], 0)
