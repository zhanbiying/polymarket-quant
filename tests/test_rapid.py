import time
import unittest
import tempfile
from unittest.mock import patch
from concurrent.futures import Future
from importlib.util import find_spec

from quant import feed, rapid, rapid_models
from quant.rapid_stream import Books
from quant.rapid_worker import Engine, candidate, confirm, usable
from quant.store import Store

T = 1798383600
SLUG = f"btc-updown-5m-{T}"
RAW = dict(
    slug=SLUG,
    id="51",
    conditionId="cond",
    clobTokenIds=["1", "2"],
    outcomes=["Up", "Down"],
    active=True,
    closed=False,
    enableOrderBook=True,
    acceptingOrders=True,
    orderMinSize=5,
    question="BTC",
    endDate=feed.iso(T + 300),
    eventStartTime=feed.iso(T),
    feeSchedule={"rate": 0.01, "exponent": 1},
)
M = rapid.discover(RAW, rapid.slots(T))
DONE = dict(RAW, closed=True, resolutionStatus="resolved", outcomePrices=["1", "0"])


def book(t):
    return {k: dict(asks=[(0.51, 500)], bids=[(0.49, 500)], ts=t, minimum=5) for k in ("1", "2")}


def row():
    return dict(
        M,
        p=0.61,
        at=T + 61,
        model="盘口动量",
        order=rapid.choose(M, book(T + 61), T + 61, 0.61),
        status="模拟成交",
        x=[0.5, 0.02, 0.1, 0.01, 0.01, 8, 0.2],
    )


class TestRapid(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Store(folder.name + "/tmp.sqlite")
        self.j = rapid.Journal(self.db)

    @unittest.skipUnless(find_spec("httpx") and find_spec("fastapi"), "install httpx for API tests")
    def test_rapid_api_and_controls(self):
        from fastapi.testclient import TestClient
        from quant.main import application

        with TestClient(application(self.db, run=False)) as client:
            api = "/api/rapid"
            control = "/api/control/rapid-"
            headers = {"X-Paper-Control": "1"}
            self.assertTrue(client.get(api).json()["stale"])
            self.db.put("rapid", {"at": int(time.time())})
            self.assertFalse(client.get(api).json()["stale"])
            self.assertNotIn("rapid", self.db.dashboard())
            self.assertEqual(client.post(control + "pause").status_code, 403)
            self.assertEqual(client.post(control + "pause", headers=headers).status_code, 200)
            self.assertTrue(client.get(api).json()["paused"])
            self.assertFalse(client.get("/api/state").json()["paused"])
            self.db.put("paused", True)
            client.post(control + "resume", headers=headers)
            current = client.get(api).json()
            self.assertTrue(current["global_paused"])
            self.assertFalse(current["paused"])
            self.assertFalse(self.j.record(row()))
            self.db.put("rapid", {"at": int(time.time()) - 40})
            self.assertTrue(client.get(api).json()["stale"])

    def test_forward_gate(self):
        from quant.rapid_worker import forward_ok
        import json

        rows = [
            (T + i * 86400, T + i * 86400 + 1, json.dumps(dict(label=1, shadow=row()["order"]))) for i in range(60)
        ]
        self.assertTrue(forward_ok(rows))
        self.assertFalse(forward_ok(rows[:9] * 20))
        self.assertFalse(forward_ok(rows + [(T + 10000000, None, None)]))

    def test_slots(self):
        self.assertEqual(len(rapid.slots(T)), 14)
        self.assertEqual(len(rapid.slots(T).keys() & rapid.slots(T + 300).keys()), 7)
        self.assertEqual(M["minutes"], 5)
        for change in [
            dict(closed=True),
            dict(outcomes=["Down", "Up"]),
            dict(endDate=feed.iso(T + 600)),
            dict(orderMinSize=None),
            dict(slug="test"),
            dict(acceptingOrders=False),
        ]:
            self.assertIsNone(rapid.discover(dict(RAW, **change), rapid.slots(T)))

    def test_stream(self):
        b = Books([M])
        snap = dict(
            event_type="book",
            market="cond",
            timestamp=T * 1000,
            epoch="a",
            seq=10,
            asset_id="1",
            bids=[dict(price=".49", size="8")],
            asks=[dict(price=".55", size="5")],
        )
        b.update(snap)
        event = dict(
            event_type="price_change",
            market="cond",
            timestamp=T * 1000,
            price_changes=[dict(asset_id="1", price=".49", size="0", side="BUY", seq=11, epoch="a")],
        )
        b.update(event)
        self.assertFalse(b.snapshot()["1"]["bids"])
        event["price_changes"][0].update(seq=13)
        with self.assertRaises(ValueError):
            b.update(event)
        self.assertFalse(b.snapshot())

    def test_depth_imbalance_momentum(self):
        hist = []
        for t in range(31):
            x = rapid.features(M, book(T + t), T + t, hist)
            if t < 30:
                self.assertIsNone(x)
        self.assertEqual(rapid.baseline(x), 0.5)
        self.assertGreater(rapid.baseline([0.5, 0.01, 0.5, 0.1, 0.05]), 0.5)
        self.assertFalse(usable(M, book(T), T + 7))
        self.assertIsNone(rapid.choose(dict(M, rate=None), book(T), T, 0.7))
        thin = book(T)
        thin["1"]["asks"] = [(0.5, 10)]
        self.assertIsNone(rapid.choose(M, thin, T, 0.7))

    def test_recheck(self):
        idea = candidate(M, book(T + 31), [0.5, 0.01, 0.90, 0.11, 0.2], T + 31, rapid_models.train([]))
        self.assertIsNotNone(idea["leg"])
        budget = self.j.summary(T)
        self.assertIsNone(confirm(M, idea, book(T + 31), T + 33, budget)[0])
        self.assertIsNone(confirm(M, idea, book(T + 33), T + 33, budget)[0])
        self.assertIsNone(confirm(M, idea, book(T + 33), T + 33, budget, dict(idea, at=T + 33, p=0.50))[0])
        order, _ = confirm(M, idea, book(T + 33), T + 33, budget, dict(idea, at=T + 33))
        self.assertTrue(5 <= order["cost"] <= 10)
        self.assertGreater(order["cost"], order["qty"] * order["price"] + order["fee"])
        self.assertIsNone(confirm(M, idea, book(T + 45), T + 45, budget)[0])
        self.assertIsNone(confirm(M, idea, book(T + 33), T + 33, dict(budget, capacity=3))[0])

    def test_persistence(self):
        self.db.put("ledger", dict(cash=9977.88))
        r = row()
        self.assertTrue(self.j.record(r))
        self.assertFalse(self.j.record(r))
        s = self.j.summary(T + 69)
        self.assertAlmostEqual(s["cash"] + s["locked"], 10000)
        j = rapid.Journal(self.db)
        for change in [
            dict(resolutionStatus="pending"),
            dict(closed=False),
            dict(conditionId="x"),
            dict(clobTokenIds=["2", "1"]),
            dict(id="99"),
        ]:
            self.assertFalse(j.settle(dict(DONE, **change), T + 320))
        self.assertFalse(j.settle(DONE, T + 290))
        self.db.put("rapid_paused", True)
        self.assertTrue(j.settle(DONE, T + 320))
        self.assertFalse(j.settle(DONE, T + 321))
        s = rapid.Journal(self.db).summary(T + 340)
        self.assertEqual(s["active"], 0)
        self.assertEqual(s["wins"], 1)
        self.assertAlmostEqual(s["cash"], 10000 + r["order"]["qty"] - r["order"]["cost"])
        self.assertEqual(s["hours"][0]["hits"], 1)
        self.assertEqual(self.db.get("ledger")["cash"], 9977.88)

    def test_pause_and_missing_result(self):
        for key in ["paused", "rapid_paused"]:
            self.db.put(key, True)
            self.assertFalse(self.j.record(row()))
            self.db.put(key, False)
        self.assertTrue(self.j.record(dict(row(), order=None)))
        self.assertTrue(self.j.settle(DONE, T + 341))
        s = self.j.summary(T + 343)
        self.assertEqual(s["closed"], 0)
        self.assertEqual(s["hours"][0]["pred"], 1)
        self.assertEqual(s["cash"], 10000)

    def test_ledger_loss_and_day_reset(self):
        rows = [dict(row(), pnl=-10, closed=T, label=0)] * 3
        s = rapid.review(rows, [], rows, T)
        self.assertTrue(s["block"])
        self.assertEqual(s["draw"], 30)
        self.assertEqual(s["hours"][0]["draw"], 30)
        self.assertFalse(rapid.review(rows, [], rows, T + 86400)["block"])
        self.assertTrue(rapid.review(rows * 4, [], [], T + 86400)["block"])
        self.assertTrue(rapid.review([], [row()] * 3, [], T)["block"])

    def test_resolver(self):
        self.j.record(row())
        e = Engine(self.db, None)
        self.addCleanup(e.pool.shutdown)
        self.addCleanup(e.resolver.shutdown)

        def answer(*args):
            f = Future()
            f.set_result(RAW)
            return f

        with patch.object(e.resolver, "submit", side_effect=answer) as submit:
            e.settle(T + 300)
            e.settle(T + 301)
            e.settle(T + 309)
            submit.assert_called_once_with(feed.read, feed.GAMMA + "/markets/51")
            e.settle(T + 310)
            self.assertEqual(submit.call_count, 2)

    def test_warmup_and_leakage(self):
        _, stats = rapid_models.train([])
        self.assertEqual(stats["using"], "盘口动量")
        data = [
            dict(end=T + i * 300, closed=T + 999999, at=T + i * 300 - 100, label=i % 2, x=[0.5, 0, 0, 0, 0])
            for i in range(160)
        ]
        with patch.object(rapid_models, "classifiers") as factory:
            self.assertFalse(rapid_models.train(data)[0])
            factory.assert_not_called()

    @unittest.skipUnless(find_spec("lightgbm") and find_spec("catboost"), "install rapid requirements")
    def test_both_trainers(self):
        data = [
            dict(
                end=T + i * 300,
                closed=T + i * 300 + 5,
                at=T + i * 300 - 100,
                label=i % 2,
                x=[0.5, 0, 0, 0, 0, i % 2],
            )
            for i in range(160)
        ]
        fitted, stats = rapid_models.train(data)
        self.assertEqual(stats["valid"], 40)
        self.assertLess(stats["scores"]["CatBoost"], 0.25)
        self.assertLess(stats["scores"]["LightGBM"], 0.25)
        self.assertGreater(rapid_models.predict(fitted, data[1]["x"]), 0.5)
