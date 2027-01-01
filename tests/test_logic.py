import tempfile, time, unittest
from unittest.mock import patch
from quant import feed, lab, logic, aligned
from quant.store import Store


def sample(i):
    return dict(
        active=True,
        acceptingOrders=True,
        enableOrderBook=True,
        conditionId=str(i),
        id=str(i),
        clobTokenIds=[str(i * 10), str(i * 10 + 1)],
        outcomes=["Yes", "No"],
        feesEnabled=False,
        question=f"Will the price of Bitcoin be above ${i} on January 1?",
        groupItemTitle=str(i),
        endDate=feed.iso(int(time.time()) + 900),
        description='Binance 1 minute candle for BTC/USDT closing at 12:00 higher than the price specified in the title. Otherwise, this market will resolve to "No".',
        resolutionSource="https://www.binance.com/en/trade/BTC_USDT",
    )


class Logic(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.db = Store(t.name + "/db")
        lab.setup(self.db)
        self.e = dict(id="e", markets=[sample(i) for i in (1, 2, 3)])
        self.t = time.time()
        self.b = {
            s: dict(ts=self.t, minimum=5, asks=[(0.54, 66)]) for m in self.e["markets"] for s in m["clobTokenIds"]
        }

    def quotes(self):
        return list(logic.candidates(logic.groups(self.e, self.t), self.b, self.t))

    def test_direction_and_rule(self):
        self.assertEqual([[i for m, i in q[2]] for q in self.quotes()], [[0, 1], [0, 1]])
        self.e["markets"][0]["description"] += " Different tie."
        self.e["markets"][2]["resolutionSource"] = "elsewhere"
        self.assertFalse(self.quotes())

    def test_distinct_no(self):
        self.e["negRisk"] = True
        for m in self.e["markets"]:
            m.update(onchainEventId="x", negRisk=True, groupItemTitle="named " + m["id"])
        spec = self.quotes()[-1]
        q = aligned.quote(spec, self.b, self.t)
        self.assertEqual((q["value"], len(q["legs"])), (2, 3))
        self.assertTrue(q["eligible"])
        self.e["markets"][2]["negRiskOther"] = True
        self.assertEqual(len(self.quotes()), 1)
        self.e["markets"][1]["onchainEventId"] = "y"
        self.assertFalse(self.quotes())

    def test_resume_after_failure(self):
        with (
            patch.object(
                feed,
                "read",
                side_effect=[dict(events=[self.e], next_cursor="a"), TimeoutError(), dict(events=[self.e])],
            ) as request,
            patch.object(feed, "books", return_value=self.b),
        ):
            logic.scan(self.db)
            with self.assertRaises(TimeoutError):
                logic.scan(self.db)
            logic.scan(self.db)
            self.assertEqual(request.call_args.args[1]["after_cursor"], "a")
            p = self.db.get("lab:logic")
            self.assertEqual((p["rounds"], p["events"], p["checked"], p["n"]), (1, 2, 4, 0))
