import unittest, tempfile
from quant import lab, feed
from quant.store import Store
from test_quant import market, quotes, NOW
from unittest.mock import patch, MagicMock


class LabTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.db = Store(t.name + "/test.sqlite")
        lab.setup(self.db)

    def test_pairs(self):
        m = market()
        ideas = {}
        for i in (0, 1, 2, 3):
            lab.pair_tick(self.db, [m], quotes([m], NOW + i), ideas, NOW + i)
        self.assertEqual(lab.summary(self.db, "pair")["closed"], 1)
        self.assertGreater(lab.summary(self.db, "pair")["pnl"], 0)
        self.assertIsNone(self.db.get("ledger"))

    def test_frozen_leg_and_pause(self):
        m = market()
        ideas = {}
        q = quotes([m])
        lab.pair_tick(self.db, [m], q, ideas, NOW)
        q["10"]["ts"] += 1
        lab.pair_tick(self.db, [m], q, ideas, NOW + 1)
        self.assertFalse(lab.summary(self.db, "pair")["n"])
        self.assertFalse(lab.pair_tick(self.db, [m], q, ideas, NOW + 7))
        self.db.put("paused", True)
        self.assertFalse(lab.record(self.db, "x", "y", NOW, 5, {}))

    def test_book_reconnect(self):
        a, b = MagicMock(), MagicMock()
        a.request.side_effect = ConnectionResetError()
        b.getresponse.return_value.status = 200
        b.getresponse.return_value.read.return_value = b"[]"
        with (
            patch("quant.feed.HTTPSConnection", side_effect=[a, b]),
            patch.object(feed._pool, "conn", None, create=True),
        ):
            feed.book_request(["12"])
            feed.book_request(["22"])
            a.close.assert_called_once()
            self.assertEqual(b.request.call_count, 2)
