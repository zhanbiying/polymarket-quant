import unittest
import tempfile
from quant import lab, competition
from quant.making import Adaptive
from quant.store import Store
from test_quant import NOW, market, quotes


class AdaptiveTest(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.db = Store(t.name + "/a")
        lab.setup(self.db)
        self.b = Adaptive()
        self.m = market()
        for i in range(4):
            self.update(i)

    def update(self, i, ticks=(), skew=False):
        q = quotes([self.m], NOW + i, (0.42, 0.59))
        for book in q.values():
            book["tick"] = 0.01
            book["bids"].append((round(book["bids"][0][0] - 0.01, 2), 40))
            if skew:
                book["asks"] = [(book["asks"][0][0], 1)]
        self.b.update(self.db, [self.m], q, ticks, NOW + i)

    def test_queue_and_inventory_survive_restart(self):
        order = self.b.orders["10"]
        self.assertEqual(order["queue"], 40)
        self.update(4, [("10", NOW + 4, 0.3, 89)])
        self.assertFalse(lab.pending(self.db, "adaptive"))
        self.update(5, [("10", NOW + 5, 0.3, 90), ("11", NOW + 5, 0.3, 100)])
        self.assertEqual(len(lab.pending(self.db, "adaptive")), 1)
        self.assertFalse(self.b.orders)
        self.b = Adaptive()
        for i in range(6, 11):
            self.update(i)
        self.assertFalse(self.b.orders)
        self.assertFalse(lab.pending(self.db, "maker"))

    def test_cancels_and_controls(self):
        self.assertEqual(len(self.b.orders), 2)
        self.update(4, skew=True)
        self.assertFalse(self.b.orders)
        self.assertEqual(self.b.cancels, 2)
        self.db.put("retired:adaptive", True)
        self.update(7)
        self.assertTrue(self.b.paused)
        self.assertFalse(self.b.orders)

    def test_two_weeks_and_volatility(self):
        today = competition.bucket(NOW)
        rows = [
            (competition.midnight(today - i), 1, 0.15 if i % 2 else -0.33) for i in range(1, 15) for _ in range(5)
        ]
        s = competition.stats(rows)
        self.assertGreater(s["uncertainty"], 0)
        self.assertEqual(competition.decision(s)[0], "观察")
        self.assertTrue(competition.losing_weeks(rows, today))
        self.assertEqual(competition.decision(s, True)[0], "淘汰")
        self.assertFalse(competition.losing_weeks(rows[:60], today))
        self.assertFalse(competition.losing_weeks(rows, today + 14))
        volatile = [(NOW + i * 86400, 3, 0.9 if i % 2 else -0.6) for i in range(40)]
        s = competition.stats(volatile)
        self.assertGreater(s["net"], s["draw"])
        self.assertEqual(competition.decision(s)[0], "观察")
