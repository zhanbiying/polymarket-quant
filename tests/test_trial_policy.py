import tempfile
import unittest
from unittest.mock import patch

from test_experiments import pair, validated_fits
from test_rapid import DONE, M, T, book, row

from quant import experiments, lab, learning, rapid, trial_policy
from quant.rapid_worker import confirm
from quant.store import Store

LGB = "trial_lgb_5"
CAT = "trial_cat_5"


def history(n=36, periods=12, matched=36, wins=0, candidate=None):
    breadth = trial_policy.Breadth()
    for end in (T - 300, T - 600):
        for coin in rapid.COINS[:5]:
            breadth.add(end, coin, end + 10, 0)
    policy = trial_policy.Policy(T, breadth)
    for i in range(n):
        end = T - (i % periods + 1) * 300
        policy.add(LGB, str(i), end, end - 45, 2, "下跌", "Up", 0.65, int(i < wins), 10, 6, candidate)
        policy.add(CAT, str(i), end, end - 46, 2, "下跌", "Up" if i < matched else "Down", 0.65, 0, 10, 6)
    return policy.finish()


class TestEvidence(unittest.TestCase):
    def test_environment_requires_distinct_coins_and_known_results(self):
        for winners, name in [(4, "上涨"), (0, "下跌"), (2, "震荡")]:
            b = trial_policy.Breadth()
            for end in (T - 300, T - 600):
                for i in range(4):
                    for _ in range(3):
                        b.add(end, rapid.COINS[i], T, int(i < winners))
                b.add(end, "DOGE", T - 1, 0.5)
            self.assertEqual(b.at(T)[0], "待确认")
            self.assertEqual(b.at(T + 1)[0], name)
            self.assertEqual(b.at(T + 620)[0], "待确认")

    def test_entry_boundaries_and_separate_sides(self):
        self.assertEqual([trial_policy.window(t) for t in (59.9, 60, 119, 120)], [0, 1, 1, 2])
        p = history()
        weak = p.decide(LGB, 2, "Up", 0.69)
        self.assertEqual(weak["timing"], 0.05)
        self.assertEqual(weak["context"], 0.05)
        self.assertEqual(weak["required"], 0.06)
        self.assertEqual(p.decide(LGB, 0, "Up", 0.69)["timing"], 0)
        self.assertEqual(p.decide(LGB, 2, "Down", 0.69)["required"], 0.01)
        self.assertEqual(p.decide("trial_lgb_15", 2, "Up", 0.69)["required"], 0.01)
        self.assertEqual(p.decide(LGB, 2, "Up", 0.85)["samples"], 0)
        self.assertEqual(p.report([LGB])["rows"][LGB]["windows"][2]["pnl"], -216)

    def test_candidate_only_activates_after_forward_improvement(self):
        for p in (history(29), history(periods=9, candidate=0.5), history(), history(wins=36, candidate=0.5)):
            d = p.decide(LGB, 2, "Up", 0.65)
            self.assertFalse(d["calibrated"])
            self.assertEqual(d["adjusted"], 0.65)
        d = history(candidate=0.5).decide(LGB, 2, "Up", 0.65)
        self.assertTrue(d["calibrated"])
        self.assertEqual(d["adjusted"], 0.50)
        self.assertEqual(history(wins=36, candidate=0.8).decide(LGB, 2, "Up", 0.65)["adjusted"], 0.80)

    def test_overlap_needs_history_and_counts_one_market_once(self):
        for p in (history(29), history(periods=9), history(matched=28)):
            self.assertFalse(p.linked[CAT])
        self.assertIn(CAT, history(n=30, matched=24).linked[LGB])
        p = trial_policy.Policy(T)
        for phase in range(3):
            for key in (LGB, CAT):
                p.add(key, "same", T, T - 200 + phase * 60, phase, "震荡", "Up", 0.6, 1, 10, 5)
        p.finish()
        self.assertEqual(p.pairs[CAT, LGB]["common"], 1)
        self.assertEqual(p.report([CAT])["rows"][CAT]["markets"][2]["n"], 1)


class TestForwardTrials(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Store(folder.name + "/paper.db")
        lab.setup(self.db)
        self.journal = rapid.Journal(self.db)
        self.restart()

    def restart(self, cat=0.82):
        self.fast = experiments.FastTrials(self.db, confirm)
        self.fast.models[5] = T, {"LightGBM": pair(0.76), "CatBoost": pair(cat)}
        self.fast.refresh([M["slug"]], False)
        validated_fits(self.fast, history())

    def tick(self, *delays):
        for delay in delays:
            now = T + delay
            with (
                patch("time.time", return_value=now),
                patch.object(rapid, "features", return_value=[0.5, 0.02, 0, 0, 0, 9, 0.2]),
            ):
                self.fast.observe(M, book(now), now)

    def test_only_best_same_side_fills_even_after_restart(self):
        self.tick(31, 33)
        self.assertEqual(lab.summary(self.db, CAT)["n"], 1)
        self.assertEqual(lab.summary(self.db, LGB)["n"], 0)
        self.assertEqual(self.fast.snapshot()[LGB]["duplicates"], 1)
        self.restart()
        self.tick(41, 44, 63, 65, 123, 125)
        self.assertEqual(lab.summary(self.db, CAT)["n"], 1)
        self.assertEqual(lab.summary(self.db, LGB)["n"], 0)
        self.assertEqual(self.db.execute("SELECT count(*) FROM rapid_probes")[0], 6)
        self.assertFalse(self.journal.pending)
        self.assertIsNone(self.db.get("ledger"))
        self.assertTrue(self.journal.record(dict(row(), order=None)))
        self.journal.settle(DONE, T + 365)
        self.assertEqual(
            trial_policy.load(self.db, T + 365, experiments.FAST).report([LGB])["rows"][LGB]["windows"][0][
                "n"
            ],
            0,
        )
        with patch("time.time", return_value=T + 370):
            experiments.settle_fast(self.db)
        p = trial_policy.load(self.db, T + 380, experiments.FAST)
        self.assertEqual(p.legacy, 0)
        self.assertEqual(p.report([CAT])["rows"][CAT]["executed"]["n"], 1)
        self.assertEqual(p.report([LGB])["rows"][LGB]["executed"]["n"], 0)
        self.assertEqual(p.pairs[CAT, LGB]["common"], 1)
        for k in (LGB, CAT):
            r = p.report([k])["rows"][k]
            self.assertEqual([s["n"] for s in r["windows"]], [1, 1, 1])
        self.db.execute("UPDATE learning_probes SET condition_id='wrong' WHERE strategy=?", (LGB,))
        self.assertFalse(trial_policy.load(self.db, T + 380, experiments.FAST).pairs)

    def test_different_directions_allowed_and_review_api_snapshot(self):
        self.restart(0.2)
        self.tick(31, 33)
        for k, side in [(CAT, "Down"), (LGB, "Up")]:
            leg = lab.pending(self.db, k)[0][1]
            self.assertEqual(leg["side"], side)
            self.assertEqual(leg["decision"]["regime"], "下跌")
            self.assertAlmostEqual(leg["prob"], 0.80 if k == CAT else 0.76)
        self.assertEqual(self.db.get("lab:trialReview")["regime"], "下跌")

    def test_window_boundary_paused_and_stale(self):
        self.tick(59, 61)
        self.assertFalse(lab.pending(self.db, LGB))
        self.db.put("rapid_paused", True)
        self.tick(63)
        self.db.put("rapid_paused", False)
        self.tick(156, 158)
        self.assertEqual(self.db.execute("SELECT count(*) FROM rapid_probes")[0], 0)
        self.assertFalse(lab.pending(self.db, CAT))

    def test_legacy_only_uses_settled_matches(self):
        self.journal.record(dict(row(), order=None))
        self.journal.settle(DONE, T + 335)
        raw = dict(row()["order"], id=M["id"], condition=M["condition"], prob=0.61)
        lab.record(self.db, LGB, M["slug"], T + 61, raw["cost"], raw)
        self.assertEqual(trial_policy.load(self.db, T + 360, experiments.FAST).legacy, 0)
        lab.settle(self.db, LGB, M["slug"], T + 360, raw["qty"] - raw["cost"])
        self.assertEqual(trial_policy.load(self.db, T + 361, experiments.FAST).legacy, 1)
        # A new validation round no longer clamps the learning window.
        self.db.put("validation", dict(started=T + 75))
        self.assertEqual(trial_policy.load(self.db, T + 361, experiments.FAST).legacy, 1)

    def test_learning_survives_reset_and_restores_prior_round(self):
        self.journal.record(dict(row(), order=None))
        self.journal.settle(DONE, T + 335)
        raw = dict(row()["order"], id=M["id"], condition=M["condition"], prob=0.61)
        lab.record(self.db, LGB, M["slug"], T + 61, raw["cost"], raw)
        lab.settle(self.db, LGB, M["slug"], T + 360, raw["qty"] - raw["cost"])
        for name in ("rapid_rounds", "lab_trades", "rapid_probes"):
            self.db.execute(f"CREATE TABLE archive_{name} AS SELECT * FROM {name}")
            self.db.execute(f"DELETE FROM {name}")
        self.db.put("validation", dict(started=T + 361))
        self.db.put("paused", True)
        self.assertEqual(learning.sync(self.db, table_prefix="archive_")["fills"], 1)
        p = trial_policy.load(self.db, T + 361, experiments.FAST)
        self.assertEqual(p.legacy, 1)
        self.assertEqual(sum(s["n"] for s in p.report([LGB])["rows"][LGB]["windows"]), 1)
        learning.sync(self.db, table_prefix="archive_")
        self.assertEqual(self.db.execute("SELECT count(*) FROM learning_fills")[0], 1)
        self.db.put("validation", dict(started=T + 500))
        self.assertEqual(trial_policy.load(self.db, T + 361, experiments.FAST).legacy, 1)
        cols = {c[1] for c in self.db.execute("PRAGMA table_info(learning_fills)", many=True)}
        self.assertNotIn("pnl", cols)
        self.assertNotIn("cash", cols)

    def test_rejected_signal_preserved_and_no_money_debited(self):
        self.fast.models[5] = T, {"LightGBM": pair(0.54)}
        self.tick(36, 38)
        self.assertEqual(self.fast.snapshot()[LGB]["filtered"], 1)
        self.assertEqual(lab.summary(self.db, LGB)["cash"], 10000)
        self.assertEqual(self.db.execute("SELECT count(*) FROM rapid_probes")[0], 1)
