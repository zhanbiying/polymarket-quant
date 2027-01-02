import tempfile
import unittest
from unittest.mock import patch

from test_experiments import validated
from test_rapid import DONE, M, T, book, row

from quant import experiments, lab, rapid, spot_lead
from quant.store import Store

REF = 100.0
SIGMA = 0.0006
K = "spot_lead_5"


class TestSpotLead(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Store(folder.name + "/spot.sqlite")
        lab.setup(self.db)
        rapid.Journal(self.db)
        validated(self.db, T + 220)
        self.lead = spot_lead.SpotLead()
        self.spot = spot_lead.Feed()
        self.spot.prices = {"BTC": REF * 1.004}
        self.spot.ts = T + 220
        self.lead.refs[("BTC", M["start"])] = (REF, SIGMA, T + 200)

    def feed(self, now):
        return self.spot

    def test_probability_tracks_spot_move_and_basis(self):
        now = T + 220
        flat = spot_lead.probability(M, REF, REF, SIGMA, now)
        up = spot_lead.probability(M, REF * 1.004, REF, SIGMA, now)
        down = spot_lead.probability(M, REF * 0.996, REF, SIGMA, now)
        self.assertAlmostEqual(flat, 0.5)
        self.assertGreater(up, 0.70)
        self.assertLess(down, 0.30)
        self.assertAlmostEqual(up + down, 1.0, places=5)
        # A wider basis allowance shrinks the same move toward 0.5.
        self.assertLess(spot_lead.probability(M, REF * 1.004, REF, SIGMA, now, basis=0.01), up)
        self.assertIsNone(spot_lead.probability(M, REF, REF, SIGMA, M["end"] + 1))
        self.assertIsNone(spot_lead.probability(M, REF, REF, 0.1, now))

    def test_guard_rejects_stale_tiny_move_and_late_entry(self):
        now = T + 220
        self.assertIsNone(spot_lead.guard(M, REF * 1.004, REF, SIGMA, now, now))
        self.assertEqual(spot_lead.guard(M, REF * 1.004, REF, SIGMA, now - 10, now), "现货报价过期")
        self.assertEqual(spot_lead.guard(M, REF, REF, SIGMA, now, now), "现货领先不足")
        self.assertEqual(
            spot_lead.guard(M, REF * 1.004, REF, SIGMA, M["end"] - 20, M["end"] - 20),
            "临近截止不进场",
        )
        self.assertEqual(spot_lead.guard(M, REF * 1.004, REF, 0.1, now, now), "波动率异常")

    def test_choose_requires_ask_and_fee_edge(self):
        now = T + 220
        p = spot_lead.probability(M, REF * 1.004, REF, SIGMA, now)
        # Asks at 0.99 leave no positive edge even with a strong prediction.
        rich = {t: dict(asks=[(0.99, 500)], bids=[(0.98, 500)], ts=now, minimum=5) for t in M["tokens"]}
        self.assertIsNone(spot_lead.choose(M, rich, now, p))
        leg = spot_lead.choose(M, book(now), now, p)
        self.assertEqual(leg["side"], "Up")
        self.assertGreater(leg["cost"], 0)

    def test_two_quote_confirmation_and_isolated_ledger(self):
        now = T + 220
        with patch("time.time", return_value=now):
            self.assertEqual(self.lead.observe(self.db, M, book(now), now, self.feed(now)), "等待双边新报价")
            self.assertFalse(lab.pending(self.db, K))
            self.assertEqual(
                self.lead.observe(self.db, M, book(now + 3), now + 3, self.feed(now + 3)), "模拟成交"
            )
        open_legs = lab.pending(self.db, K)
        self.assertEqual(len(open_legs), 1)
        self.assertEqual(open_legs[0][1]["model"], "现货领先")
        self.assertEqual(self.db.execute("SELECT count(*) FROM lab_trades WHERE strategy LIKE 'trial_%'")[0], 0)

    def test_pause_and_rapid_pause_block_entry(self):
        now = T + 220
        for flag in ("paused", "rapid_paused"):
            with self.subTest(flag=flag):
                self.db.put(flag, True)
                with patch("time.time", return_value=now):
                    self.lead.observe(self.db, M, book(now), now, self.feed(now))
                    self.assertEqual(
                        self.lead.observe(self.db, M, book(now + 3), now + 3, self.feed(now + 3)),
                        "暂停、重复或达到上限",
                    )
                self.assertFalse(lab.pending(self.db, K))
                self.db.put(flag, False)

    def test_settlement_uses_identity_checked_result(self):
        now = T + 220
        with patch("time.time", return_value=now):
            self.lead.observe(self.db, M, book(now), now, self.feed(now))
            self.lead.observe(self.db, M, book(now + 3), now + 3, self.feed(now + 3))
        self.assertEqual(len(lab.pending(self.db, K)), 1)
        journal = rapid.Journal(self.db)
        journal.record(dict(row(), order=None))
        journal.settle(DONE, T + 365)
        with patch("time.time", return_value=T + 365):
            experiments.settle_fast(self.db)
        self.assertEqual(lab.pending(self.db, K), [])
        settled = self.db.execute("SELECT pnl FROM lab_trades WHERE strategy=?", (K,))[0]
        self.assertGreater(settled, 0)

    def test_spot_prices_parses_batch(self):
        with patch.object(
            spot_lead.feed,
            "read",
            return_value=[{"symbol": "BTCUSDT", "price": "47000.5"}, {"symbol": "UNKNOWN", "price": "1"}],
        ):
            self.assertEqual(spot_lead.spot_prices(), {"BTC": 47000.5})
