import os
import tempfile
import unittest
from unittest.mock import patch

from quant import evidence, feed, ledger, model, signals
from quant.store import Store
from quant.worker import Worker

NOW = 1797960000


def market(k="1"):
    return dict(
        id=k,
        tokens=[k + "0", k + "1"],
        condition=k,
        title="A" + k,
        sides=["Yes", "No"],
        outcome="A" + k,
        event="10",
        end=NOW + 86400,
        rate=0.01,
        neg="e",
        slug="event",
        category="",
    )


def quotes(rows, ts=NOW, prices=(0.4, 0.55)):
    return {
        token: dict(ts=ts, minimum=5, asks=[(price, 500)], bids=[(price - 0.01, 500)])
        for m in rows
        for token, price in zip(m["tokens"], prices)
    }


def trade():
    rows = [market()]
    return signals.scan(rows, quotes(rows), NOW, {})[0][0]


class TestSignals(unittest.TestCase):
    def test_pair(self):
        t = trade()
        self.assertTrue(t["eligible"])
        self.assertEqual(t["kind"], signals.PAIR)
        self.assertEqual(t["qty"], 10)
        self.assertAlmostEqual(t["fee"], 0.04875, places=4)
        self.assertAlmostEqual(t["cost"], 9.5 + 0.04875 + 0.02, places=4)

    def test_thin_book_clip_and_minimum(self):
        m = market()
        q = quotes([m])
        q["10"]["asks"] = [(0.4, 100), (0.7, 300)]
        t = signals.scan([m], q, NOW, {})[0][0]
        self.assertEqual(t["qty"], 10)
        self.assertTrue(t["eligible"])
        self.assertTrue(ledger.allowed(ledger.empty(), t, NOW))
        q["10"]["minimum"] = 11
        self.assertFalse(signals.scan([m], q, NOW, {})[0])
        q["10"]["minimum"] = 5
        q["10"]["asks"] = [(0.4, 50)]
        for book in q.values():
            book["ts"] += 1
        new = signals.scan([m], q, NOW + 1, {})[0][0]
        self.assertEqual(new["qty"], 5)
        self.assertFalse(signals.confirmed(t, new))

    def test_fee_removes_apparent_profit(self):
        m = market()
        m["rate"] = 0.05
        t = signals.scan([m], quotes([m], prices=(0.49, 0.5)), NOW, {})[0][0]
        self.assertFalse(t["eligible"])
        self.assertLess(t["edge"], 0)

    def test_asks_sorted_depth(self):
        m = market()
        q = quotes([m])
        q["10"]["asks"] = [(0.2, 100), (0.6, 100)]
        self.assertAlmostEqual(signals.quote(m, 0, q, NOW)["price"], 0.4)
        q["10"]["asks"].pop()
        self.assertIsNone(signals.quote(m, 0, q, NOW))

    def test_require_both_legs_fresh_and_costed(self):
        m = market()
        for q in (quotes([m], NOW - 31), quotes([m], NOW + 60), {}):
            self.assertFalse(signals.scan([m], q, NOW, {})[0])
        q = quotes([m])
        q["11"]["ts"] -= 4
        self.assertFalse(signals.scan([m], q, NOW, {})[0])
        m["rate"] = None
        self.assertFalse(signals.scan([m], quotes([m]), NOW, {})[0])

    def test_neg_risk_scope(self):
        rows = [market(), market("2")]

        def check():
            return [
                p
                for p in signals.scan(rows, quotes(rows, prices=(0.6, 0.41)), NOW, {})[0]
                if p["kind"] == signals.CROSS
            ]

        self.assertTrue(check()[0]["eligible"])
        rows[0]["event"] = "else"
        self.assertFalse(check())
        rows[0]["event"] = "10"
        rows[0]["neg"] = None
        self.assertFalse(check())

    def test_confirmation(self):
        t = trade()
        self.assertFalse(signals.confirmed(t, t))
        self.assertFalse(signals.confirmed(t, None))
        m = market()
        second = signals.scan([m], quotes([m], NOW + 1), NOW + 1, {})[0][0]
        self.assertTrue(signals.confirmed(t, second))
        second["legs"][0]["token"] = "different"
        self.assertFalse(signals.confirmed(t, second))

    def test_model_gated(self):
        m = dict(market(), category="天气")
        base = dict(slope=1, intercept=2, updated=NOW, ready=False)

        def test():
            return [
                r
                for r in signals.scan([m], quotes([m]), NOW, {"天气": base})[0]
                if r["kind"] == signals.MODEL
            ]

        self.assertFalse(test())
        base["ready"] = True
        self.assertFalse(test())  # Stored models from before forward validation are stale.
        base["version"] = 2
        self.assertTrue(test()[0]["eligible"])
        self.assertTrue(test()[0]["observe"])
        self.assertTrue(test()[0]["pilot"])
        self.assertTrue(ledger.allowed(ledger.empty(), test()[0], NOW))
        base["updated"] -= 86401
        self.assertFalse(test())

    def test_missing_unknown_bad_fee(self):
        raw = dict(
            clobTokenIds='["1","2"]',
            outcomes='["Yes","No"]',
            id="2",
            question="t",
            endDate=feed.iso(NOW),
            conditionId="cid",
            feesEnabled=True,
        )
        self.assertIsNone(feed.market(raw)["rate"])
        self.assertIsNone(feed.market(dict(raw, feeSchedule={"exponent": 2, "rate": 0.01}))["rate"])
        self.assertEqual(feed.market(dict(raw, feesEnabled=False))["rate"], 0)

    def test_resolution_guard(self):
        m = dict(closed=True, outcomePrices='["1","0"]')
        self.assertIsNone(feed.resolution(m))
        m.update(resolutionStatus="resolved")
        self.assertEqual(feed.resolution(m), [1, 0])
        self.assertEqual(feed.resolution(dict(m, outcomePrices="[0.5,0.5]")), [0.5, 0.5])
        self.assertIsNone(feed.resolution(dict(m, outcomePrices="[0.9,0.1]")))


class TestLedger(unittest.TestCase):
    def test_balance(self):
        state = ledger.empty()
        self.assertTrue(ledger.enter(state, trade(), NOW))
        self.assertFalse(ledger.enter(state, trade(), NOW))
        self.assertAlmostEqual(state["cash"], ledger.INITIAL + trade()["qty"] - trade()["cost"])
        self.assertEqual(ledger.daily(state, NOW)["wins"], 1)

    def test_no_early_credit(self):
        state = ledger.empty()
        t = dict(trade(), kind=signals.CROSS)
        self.assertFalse(ledger.enter(state, t, NOW))
        # Pre-upgrade positions continue to settle on the original terms.
        state["orders"].append(dict(t, opened=NOW, closed=None))
        state["cash"] -= t["cost"]
        ledger.daily(state, NOW)
        ledger.resolve(state, NOW, lambda leg: 1 if leg["side"] == "Yes" else None)
        self.assertEqual(len(ledger.pending(state)), 1)
        self.assertEqual(ledger.daily(state, NOW)["closed"], 0)
        ledger.resolve(state, NOW + 86400, lambda leg: 1)
        ledger.resolve(state, NOW + 86400, lambda leg: 1)
        self.assertAlmostEqual(state["cash"], ledger.INITIAL + t["qty"] * 2 - t["cost"])
        self.assertEqual(ledger.daily(state, NOW + 86400)["closed"], 1)
        self.assertEqual(ledger.daily(state, NOW)["closed"], 0)

    @staticmethod
    def direction(i=0, cost=10):
        t = trade()
        leg = dict(t["legs"][0], cost=cost, qty=20)
        return dict(
            t,
            key=str(i),
            event=str(i),
            kind=signals.MODEL,
            legs=[leg],
            qty=20,
            proven=False,
            pilot=True,
            observe=True,
            cost=cost,
            edge=0.1,
        )

    def test_starting_budget_cost_slots_and_duplicate_event(self):
        state = ledger.empty()
        self.assertEqual(ledger.budget(state), 300)
        self.assertFalse(ledger.enter(state, self.direction(cost=10.000001), NOW))
        t = self.direction()
        for override in (
            dict(edge=0.049),
            dict(eligible=False),
            dict(pilot=False),
            dict(observe=False),
            dict(cost=9),
        ):
            self.assertFalse(ledger.enter(state, dict(t, **override), NOW))
        self.assertTrue(ledger.enter(state, t, NOW))
        self.assertEqual(ledger.budget(state), 290)
        self.assertFalse(ledger.enter(state, dict(t, key="other"), NOW))
        for i in range(1, 10):
            self.assertTrue(ledger.enter(state, self.direction(i, 3), NOW))
        self.assertFalse(ledger.enter(state, self.direction(10, 1), NOW))
        self.assertEqual(ledger.summary(state, NOW)["active"], 10)
        ledger.close(state, state["orders"][0], 1, NOW)
        self.assertEqual(ledger.budget(state), 273)
        self.assertFalse(ledger.enter(state, dict(t, key="duplicate"), NOW))
        self.assertTrue(
            ledger.enter(state, dict(self.direction(11), pilot=False, proven=True), NOW)
        )

    def test_daily_stop_latches_and_resets_at_beijing_midnight(self):
        state = ledger.empty()
        midnight = (NOW + 28800) // 86400 * 86400 + 86400 - 28800
        for i in range(4):
            self.assertTrue(ledger.enter(state, self.direction(i), NOW))
        for order in state["orders"][:3]:
            ledger.close(state, order, 0, NOW)
        self.assertFalse(ledger.enter(state, trade(), NOW))
        ledger.close(state, state["orders"][3], 1, NOW)
        self.assertFalse(ledger.enter(state, self.direction(5), midnight - 1))
        self.assertTrue(ledger.enter(state, self.direction(5), midnight))
        self.assertAlmostEqual(state["drawdown"], 0.003)

    def test_lifetime_reserves_pending_cost_and_survives_restart(self):
        state = ledger.empty()
        for i in range(10):
            self.assertTrue(ledger.enter(state, self.direction(i), NOW))
        ledger.close(state, state["orders"][0], 0, NOW)
        self.assertEqual(ledger.risk(state, NOW)["next_limit"], 0)
        self.assertFalse(ledger.enter(state, self.direction(11, 1), NOW))
        ledger.resolve(state, NOW, lambda leg: 0)
        self.assertEqual(ledger.summary(state, NOW)["pnl"], -100)
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "test.db")
            Store(path).put("ledger", state)
            reloaded = Store(path).get("ledger")
            self.assertTrue(reloaded["loss_stop"])
            self.assertFalse(ledger.enter(reloaded, trade(), NOW + 86400))
            self.assertFalse(ledger.enter(reloaded, self.direction(12), NOW + 86400))

    def test_only_forward_sample_shortage_permits_pilot(self):
        m = dict(market(), category="天气")
        base = {"天气": dict(slope=1, intercept=-2, updated=NOW, ready=True, version=2)}
        for evidence_row, expected in [
            ({"passed": False, "pilot": True}, True),
            ({"passed": True}, True),
            ({"passed": False}, False),
        ]:
            packets = signals.scan(
                [m],
                quotes([m], prices=(0.5, 0.51)),
                NOW,
                base,
                {"天气": {"No": evidence_row}},
            )[0]
            t = next(p for p in packets if p["kind"] == signals.MODEL)
            self.assertEqual(t["qty"], 10)
            self.assertLessEqual(t["cost"], 10)
            self.assertEqual(ledger.allowed(ledger.empty(), t, NOW), expected)

    def test_pair_requires_verified_same_condition_and_positive_margin(self):
        for key in ("id", "condition", "side", "token"):
            t = trade()
            t["legs"][1][key] = "other" if key in ("id", "condition") else t["legs"][0][key]
            self.assertFalse(ledger.allowed(ledger.empty(), t, NOW))
        self.assertFalse(ledger.allowed(ledger.empty(), dict(trade(), cost=10), NOW))
        expensive = signals.scan([market()], quotes([market()], prices=(0.5, 0.5)), NOW, {})[0][0]
        self.assertFalse(ledger.allowed(ledger.empty(), dict(expensive, eligible=True), NOW))

    def test_restart_and_pause(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "store.db")
            worker = Worker(Store(path))
            worker.store.put("paused", True)
            with (
                patch("quant.worker.time.time", return_value=NOW),
                patch("quant.feed.books", return_value=quotes([market()])),
            ):
                worker.process([market()], "轮询")
            reloaded = Store(path)
            self.assertEqual(reloaded.get("ledger")["orders"], [])
            self.assertEqual(reloaded.get("stats")["quoted"], 1)

    def test_engine_recheck(self):
        with tempfile.TemporaryDirectory() as d:
            w = Worker(Store(os.path.join(d, "store.db")))
            m = market()
            with (
                patch("quant.worker.time.time", return_value=NOW + 2),
                patch.object(w.stop, "wait"),
                patch(
                    "quant.feed.books",
                    side_effect=[quotes([m]), {}, quotes([m]), quotes([m], NOW + 1)],
                ),
            ):
                w.process([m], "轮询")
                w.process([m], "轮询")
            self.assertEqual(len(w.store.get("ledger")["orders"]), 1)
            self.assertEqual(ledger.daily(w.store.get("ledger"), NOW)["rejected"], 1)


class TestModel(unittest.TestCase):
    def test_holdout_no_leaks(self):
        rows = [
            dict(
                event=str(i),
                price=0.42,
                label=i % 2,
                at=i * 86400,
                known=i * 86400 + 60,
            )
            for i in range(400)
        ]
        rows[10]["known"] = 350 * 86400
        rows[15]["event"] = "356"
        rows.append(dict(event="future", price=0.8, label=1, at=401 * 86400, known=402 * 86400))
        result = model.train(rows, 400 * 86400)
        self.assertEqual((result["train"], result["test"]), (298, 100))
        self.assertLess(result["brier"], result["base"])
        self.assertTrue(result["ready"])

    def test_no_future_prices(self):
        row = dict(market(), category="经济", label=1, known=NOW + 86400)
        points = [
            dict(price=p, timestamp=t, resolution_seconds=3600)
            for p, t in ((0.2, NOW - 3600), (0.8, NOW - 1))
        ]
        with patch("quant.feed.read", return_value={"data": points}):
            self.assertEqual(feed.historical(row)["price"], 0.2)

    def test_missing_class(self):
        rows = [
            dict(event=str(i), price=0.8, label=1, at=i * 86400, known=i * 86400 + 100)
            for i in range(400)
        ]
        self.assertFalse(model.train(rows, 400 * 86400)["ready"])

    def test_no_order_access(self):
        with self.assertRaises(ValueError):
            feed.read("https://clob.polymarket.com/order", payload=[{}])


class TestCollection(unittest.TestCase):
    def test_new_round_order(self):
        with tempfile.TemporaryDirectory() as d:
            w = Worker(Store(os.path.join(d, "store.db")))
            with patch("quant.feed.page", side_effect=[([], "next", 100), ([], "", 5)]) as read:
                w.markets()
                w.markets()
                first, second = read.call_args_list
                self.assertEqual(first.kwargs["order"], "id")
                self.assertEqual(second.args, ("next",))
                self.assertEqual(first.kwargs["start"], second.kwargs["start"])
            self.assertEqual(w.store.get("cycle")["last"], 105)
            self.assertEqual(w.store.get("cycle")["rounds"], 1)

    def test_ignore_wrong_condition_book(self):
        with patch("quant.feed.batch", return_value=[{"asset_id": "10", "market": "wrong"}]):
            self.assertEqual(feed.books([market()]), {})

    def test_winner_matches_token_identity(self):
        leg = trade()["legs"][0]
        raw = dict(
            closed=True,
            resolutionStatus="resolved",
            conditionId=leg["condition"],
            outcomePrices="[0,1]",
            clobTokenIds='["11","10"]',
        )
        with patch("quant.feed.read", return_value=raw):
            self.assertEqual(feed.payout(leg), 1)
            self.assertIsNone(feed.payout(dict(leg, condition="other")))

    def test_dashboard_excludes_history(self):
        with tempfile.TemporaryDirectory() as d:
            db = Store(os.path.join(d, "state.db"))
            db.put("training:84", {"sensitive": "internal"})
            db.put("model:天气", {"samples": 3})
            self.assertEqual(db.dashboard(), {"model:天气": {"samples": 3}})


class TestEvidence(unittest.TestCase):
    def cohort(self):
        return {
            str(i): dict(
                group="天气",
                leg=dict(side="No", end=NOW - 1),
                cost=10,
                qty=20,
                selected=True,
                raw=0.8,
                forecast=0.77,
                opened=NOW - (3 + i % 15) * 86400,
                closed=NOW - 86400,
                payout=0 if i % 4 == 0 else 1,
            )
            for i in range(60)
        }

    def result(self, rows):
        return evidence.report(rows, NOW)["天气"]["No"]

    def test_minimum_events_dates_and_pnl(self):
        rows = self.cohort()
        report = self.result(rows)
        self.assertTrue(report["passed"])
        self.assertEqual(report["pnl"], 300)
        self.assertAlmostEqual(report["actual"], 0.75)
        self.assertGreater(report["bias"], 0)
        for x in rows.values():
            x["cost"] = 16
        self.assertFalse(self.result(rows)["passed"])
        for x in rows.values():
            x.update(opened=NOW - 4 * 86400, cost=10)
        self.assertFalse(self.result(rows)["passed"])

    def test_block_incomplete_and_isolate_sides(self):
        rows = self.cohort()
        rows["late"] = dict(rows["0"], closed=None)
        rows["future"] = dict(rows["0"], closed=NOW + 100)
        rows["new"] = dict(rows["1"], opened=NOW - 100, closed=NOW - 10)
        rows["other"] = dict(rows["0"], leg=dict(side="Yes"))
        r = self.result(rows)
        self.assertEqual((r["count"], r["waiting"], r["overdue"]), (60, 3, 2))
        self.assertFalse(r["pilot"])
        self.assertTrue(evidence.report(rows, NOW)["天气"]["Yes"]["pilot"])
        self.assertFalse(r["passed"])
        self.assertFalse(evidence.report(rows, NOW)["天气"]["Yes"]["passed"])

    def test_observed_but_rejected_not_in_qualifying_sample(self):
        rows = self.cohort()
        rows["0"]["selected"] = False
        result = self.result(rows)
        self.assertEqual(result["count"], 59)
        self.assertFalse(result["passed"])

    def test_high_dispersion_blocks_positive_mean(self):
        rows = self.cohort()
        for i, x in enumerate(rows.values()):
            x["payout"] = int(i % 15 < 8)
        r = self.result(rows)
        self.assertGreater(r["pnl"], 0)
        self.assertLess(r["lower"], 0)
        self.assertFalse(r["pilot"])
        self.assertFalse(r["passed"])

    def test_adjustment_toward_market_and_tracking_continues(self):
        m = dict(market(), category="天气")
        base = {"天气": dict(slope=1, intercept=-2, updated=NOW, ready=True, version=2)}
        packets, projections, _ = signals.scan(
            [m],
            quotes([m], prices=(0.5, 0.51)),
            NOW,
            base,
            {"天气": {"No": {"bias": 0.6, "passed": True}}},
        )
        t = next(p for p in packets if p["kind"] == signals.MODEL)
        self.assertAlmostEqual(projections[0]["probability"], 0.495)
        self.assertTrue(t["observe"])
        self.assertFalse(t["eligible"])

    def test_pilot_recheck_dedup_and_settle_only_once(self):
        with tempfile.TemporaryDirectory() as d:
            w = Worker(Store(os.path.join(d, "study.db")))
            m = dict(market(), category="天气")
            w.store.put(
                "model:天气",
                dict(version=2, updated=NOW, slope=1, intercept=-2, ready=True),
            )
            q = quotes([m], prices=(0.5, 0.51))
            q2 = quotes([m], NOW + 1, prices=(0.5, 0.51))
            with (
                patch("quant.worker.time.time", return_value=NOW + 2),
                patch.object(w.stop, "wait"),
                patch("quant.feed.books", side_effect=[q, q, q, q2, q]),
            ):
                w.process([m], "天气")
                self.assertIsNone(w.store.get("trial:orders"))
                w.process([m], "天气")
                w.process([m], "天气")
            self.assertEqual(len(w.store.get("trial:orders")), 1)
            state = w.store.get("ledger")
            self.assertEqual(len(state["orders"]), 1)
            order = state["orders"][0]
            self.assertTrue(order["pilot"])
            self.assertFalse(order["proven"])
            self.assertEqual(order["qty"], 10)
            self.assertEqual(state["cash"], ledger.INITIAL - order["cost"])
            self.assertEqual(ledger.summary(state, NOW)["pnl"], 0)
            with (
                patch("quant.worker.time.time", return_value=NOW + 90000),
                patch("quant.feed.payout", side_effect=[None, None, 1, 1]) as payoff,
            ):
                w.settle()
                self.assertIsNone(w.store.get("trial:orders")["10"]["closed"])
                w.settle()
                w.settle()
                self.assertEqual(payoff.call_count, 4)
            self.assertEqual(w.store.get("trial:orders")["10"]["payout"], 1)
            final = w.store.get("ledger")
            self.assertEqual(len(final["orders"]), 1)
            self.assertEqual(final["cash"], ledger.INITIAL + order["qty"] - order["cost"])
            self.assertEqual(ledger.budget(final), 300)

    def test_v2_observations_never_become_retroactive_orders(self):
        with tempfile.TemporaryDirectory() as d:
            w = Worker(Store(os.path.join(d, "study.db")))
            m = dict(market(), category="天气")
            w.store.put(
                "model:天气",
                dict(version=2, updated=NOW, slope=1, intercept=-2, ready=True),
            )
            existing = {
                "10": dict(group="天气", leg=dict(side="No"), opened=NOW - 300, closed=None)
            }
            w.store.put("trial:orders", existing)
            with (
                patch("quant.worker.time.time", return_value=NOW),
                patch("quant.feed.books", return_value=quotes([m], prices=(0.5, 0.51))),
            ):
                w.process([m], "天气")
            self.assertEqual(w.store.get("ledger")["orders"], [])
            self.assertEqual(w.store.get("trial:orders"), existing)
