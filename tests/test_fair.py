import unittest, tempfile
from unittest.mock import patch
from quant import fair, lab, feed
from quant.store import Store
from test_experiments import validated
from test_rapid import M, T, book

CUT = T + 120


def bars():
    rows = []
    for i in range(91):
        p = 100 + i * 0.02
        rows.append([(CUT - 60 * (91 - i)) * 1000, p, p, p, p, 100, (CUT - 60 * (90 - i)) * 1000 - 1])
    return rows


class FairTest(unittest.TestCase):
    def test_contiguous_and_known_only(self):
        for rows in [
            bars()[1:],
            bars()[:-1] + [bars()[-2]],
            bars() + [[CUT * 1000, 1, 1, 1, 1, 1, CUT * 1000 + 59999]],
        ]:
            with patch.object(feed, "read", return_value=rows), self.assertRaises(ValueError):
                fair.candles("BTC", CUT)
        with patch.object(feed, "read", return_value=bars()):
            data = fair.candles("BTC", CUT)
        row = fair.estimate(M, data, CUT)
        self.assertGreater(row["p"], 0.6)
        self.assertGreater(row["rv"], 0)
        self.assertIsNone(fair.choice(M, row, book(CUT + 30), CUT + 30))
        self.assertIsNone(fair.choice(M, row, book(CUT - 5), CUT))
        self.assertIsNone(fair.estimate(M, data, CUT + 60))
        self.assertIsNone(fair.estimate(M, {k: (4, 4) for k in data}, CUT))

    def test_reprice_and_pause(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(feed, "read", return_value=bars()):
            db = Store(tmp + "/db")
            lab.setup(db)
            validated(db, CUT)
            engine = fair.Fair()
            db.stream_markets = {"btc": dict(M, oracle="https://data.chain.link/streams/btc-usd-twap-60s-streams")}
            for n in (1, 3, 5, 7, 9, 11):
                db.stream_marks = book(CUT + n if n != 3 else CUT + 1)
                db.put("rapid_paused", n == 5)
                with patch("time.time", return_value=CUT + n):
                    engine(db)
                self.assertEqual(lab.summary(db, "fair5")["n"], int(n >= 9))
            self.assertEqual(lab.pending(db, "fair5")[0][1]["side"], "Up")
            self.assertFalse(lab.pending(db, "fair15"))
            self.assertIsNone(db.get("ledger"))
