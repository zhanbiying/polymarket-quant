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

    def test_airport_and_bands(self):
        from quant import weather
        from test_rapid import RAW

        r = dict(
            RAW,
            outcomes=["Yes", "No"],
            question="Will the highest temperature in X be 68°F on December 29?",
            resolutionSource="https://aviationweather.gov/api/data/metar?ids=KATL",
            groupItemTitle="68°F",
            endDate="2026-12-29T12:00:00Z",
        )
        m = weather.contract(r)
        self.assertEqual(m["station"], "KATL")
        self.assertAlmostEqual((m["hi"] + m["lo"]) / 2, 20)
        self.assertIsNone(weather.contract(dict(r, resolutionSource="https://example.com")))
        self.assertIsNone(weather.contract(dict(r, question=r["question"].replace("29", "28"))))
        self.assertAlmostEqual(weather.probability(dict(m, lo=20, hi=None), dict(maxima={"a": 19, "b": 21})), 0.5)

    def test_forecast_no_future_or_partial(self):
        from quant import weather

        m = dict(date="2026-12-29", station="KATL", cut=1)
        site = [dict(icaoId="KATL", lat=33, lon=-84)]
        with patch("quant.feed.read", return_value=site):
            with self.assertRaises(ValueError):
                weather.forecast(m)
        with patch("quant.feed.read", side_effect=[site, dict(hourly=dict(time=[]))]):
            with patch("quant.weather.time.time", return_value=1900000000):
                with self.assertRaises(ValueError):
                    weather.forecast(dict(m, cut=1850000000))

    def test_archive_fallback_never_uses_future(self):
        from quant import weather
        from urllib.error import HTTPError

        m = dict(date="2026-12-29", station="RKPK", cut=1850000000)
        with (
            patch("quant.feed.read", return_value=[{"icaoId": "RKPK"}]),
            patch.object(
                weather, "read_run", side_effect=[HTTPError("", 400, "", {}, None), {"run": "earlier"}]
            ) as run,
        ):
            self.assertEqual(weather.forecast(m)["run"], "earlier")
            self.assertEqual([call.args[-1] for call in run.call_args_list], [2, 3])

    def test_leader_requires_many_distinct_events(self):
        from quant import copier

        w = dict(address="a", name="winner", days=30, positive=20, pnl=100)
        rows = [
            dict(
                status="CLOSED",
                proxy_wallet="a",
                token_id=str(i),
                condition_id=str(i),
                event_id=str(i),
                last_event_at=NOW - (i % 12) * 86400,
                realized_pnl=2 if i % 2 else -1,
            )
            for i in range(210)
        ]
        self.assertTrue(copier.score(w, rows + rows, NOW)["eligible"])
        self.assertFalse(copier.score(w, [dict(r, event_id="1") for r in rows], NOW)["eligible"])
        self.assertFalse(
            copier.score(w, [dict(r, realized_pnl=1000 if i == 0 else -1) for i, r in enumerate(rows)], NOW)[
                "eligible"
            ]
        )

    def test_copy_no_lookahead_or_hedges(self):
        from quant import copier

        a = dict(
            timestamp=NOW - 20,
            side="BUY",
            price=0.3,
            condition_id="c",
            token_id="10",
            proxy_wallet="a",
            event_slug="e",
        )
        b = dict(a, proxy_wallet="b")
        for cases in (
            {"a": [a, a]},
            {"a": [a], "b": [dict(b, timestamp=NOW - 60)]},
            {"a": [a], "b": [b, dict(b, side="SELL")]},
            {"a": [a], "b": [dict(b, token_id="11")]},
        ):
            self.assertFalse(list(copier.consensus(cases, NOW - 60, NOW)))
        self.assertEqual(list(copier.consensus({"a": [a], "b": [b]}, NOW - 60, NOW))[0]["n"], 2)

    def test_single_settlements_independent(self):
        lab.record(self.db, "copy", "x", NOW, 3, dict(end=NOW, qty=5))
        lab.record(self.db, "copy", "y", NOW, 3, dict(end=NOW, qty=5))
        with patch("quant.feed.payout", side_effect=[TimeoutError(), 1]):
            with patch("quant.lab.time.time", return_value=NOW + 10):
                lab.resolve_singles(self.db)
        self.assertEqual(lab.summary(self.db, "copy")["pnl"], 2)
        self.assertEqual(len(lab.pending(self.db, "copy")), 1)

    def test_copy_execution_uses_follower_ask(self):
        from quant import copier

        src = dict(conditionId="1", active=True, acceptingOrders=True, enableOrderBook=True)
        c = dict(cid="1", token="10", event="event", first=NOW - 10, price=0.40)
        with (
            patch("quant.feed.read", return_value=[src]),
            patch("quant.feed.market", return_value=market()),
            patch("quant.feed.books", return_value=quotes([market()])),
            patch("quant.copier.time.time", return_value=NOW),
        ):
            self.assertFalse(copier.attempt(self.db, dict(c, price=0.35)))
            self.assertTrue(copier.attempt(self.db, c))
            self.assertFalse(copier.attempt(self.db, c))
            self.assertGreater(lab.pending(self.db, "copy")[0][2], 2)

    def test_maker_requires_a_real_sell_through(self):
        from quant.making import Bands

        b = Bands()
        m = market()
        q = quotes([m], NOW, (0.42, 0.59))
        for book in q.values():
            book["tick"] = 0.01
        b.update(self.db, [m], q, [], NOW)
        price = b.orders["10"]["price"]
        self.assertEqual(len(b.orders), 2)
        b.update(
            self.db,
            [m],
            q,
            [("10", NOW + 0.5, 0.1, 100), ("10", NOW + 1, price, 100), ("10", NOW + 1, price - 0.01, 49)],
            NOW + 1,
        )
        self.assertFalse(lab.pending(self.db, "maker"))
        b.update(self.db, [m], q, [("10", NOW + 2, price - 0.01, 50)] * 2, NOW + 2)
        self.assertEqual(len(lab.pending(self.db, "maker")), 1)
        self.assertNotIn("10", b.orders)
        self.assertIn("11", b.orders)
        b.update(self.db, [m], q, [], NOW + 5)
        self.assertFalse(b.orders)

    def test_prints_require_matching_asset_and_market(self):
        from quant.rapid_stream import Books

        b = Books([market()])
        b.levels["10"] = {}
        event = dict(
            event_type="last_trade_price",
            side="SELL",
            market="1",
            timestamp=NOW * 1000,
            asset_id="10",
            price=0.45,
            size=125,
        )
        for evt in [event, dict(event, side="BUY"), dict(event, market="2"), dict(event, asset_id="20")]:
            b.update(evt)
        self.assertEqual(list(b.prints), [("10", NOW, 0.45, 125)])

    def test_two_market_settlement_and_repeat(self):
        from quant.making import Bands

        b = Bands()
        ms = [market(), market("2")]
        for i in [0, 1, 2]:
            b.update(self.db, ms, quotes(ms, NOW + i, (0.56, 0.45)), [], NOW + i)
        self.assertEqual(len(lab.pending(self.db, "exclusive")), 1)
        with (
            patch("quant.feed.payout", side_effect=[0, None, 1, 0]),
            patch("quant.lab.time.time", return_value=NOW + 90000),
        ):
            lab.resolve_singles(self.db)
            self.assertEqual(lab.summary(self.db, "exclusive")["closed"], 0)
            lab.resolve_singles(self.db)
            self.assertEqual(lab.summary(self.db, "exclusive")["closed"], 1)

    def test_spread_charges_fees_and_allows_double_loss(self):
        from quant import venues

        m = dict(market(), coin="BTC", start=NOW - 5, end=NOW + 895)
        k = dict(
            ticker="KXBTC15M-0123",
            open_time=feed.iso(NOW - 5),
            close_time=feed.iso(m["end"]),
            status="active",
            strike_type="greater_or_equal",
            rules_primary="sixty seconds at least BRTI",
        )
        self.assertTrue(venues.matches(m, k))
        self.assertFalse(venues.matches(m, dict(k, open_time=feed.iso(NOW))))
        fp = dict(yes_dollars=[["0.60", "200"]])
        q = venues.price(m, quotes([m]), fp, NOW, NOW - 1)
        self.assertEqual(q["side"], "no")
        self.assertGreater(q["cost"], 4)
        self.assertIsNone(venues.price(m, quotes([m]), fp, NOW, NOW - 4))
        q.update(ticker=k["ticker"], end=m["end"])
        self.assertIsNone(venues.result(q, k))
        with patch("quant.feed.payout", return_value=0):
            self.assertEqual(
                venues.result(q, dict(k, status="finalized", settlement_value_dollars="1")), -q["cost"]
            )

    def test_multivenue_isolation_and_freshness(self):
        from quant import venues

        s = venues.Spreads()
        m = dict(
            market(),
            coin="SOL",
            minutes=15,
            start=NOW - 1,
            end=NOW + 899,
            oracle="https://data.chain.link/streams/sol-usd-twap-60s-streams",
        )
        k = dict(
            ticker="KXSOL15M-123",
            open_time=feed.iso(m["start"]),
            close_time=feed.iso(m["end"]),
            status="active",
            strike_type="greater_or_equal",
            rules_primary="sixty seconds at least SOLUSDRTI",
        )
        self.assertFalse(venues.matches(m, dict(k, rules_primary="sixty seconds at least XSOLUSDRTI")))
        self.assertEqual(len(venues.COINS), 7)
        s.contracts["SOL"] = k

        def answer(url, params):
            if url == venues.URL:
                raise TimeoutError()
            return {"orderbook_fp": {"yes_dollars": [["0.63", "200"]]}}

        with patch.dict(venues.tape, {}, clear=True), patch.object(feed, "read", side_effect=answer):
            for t in [NOW, NOW + 2, NOW + 3]:
                venues.observe(m, quotes([m], NOW if t < NOW + 3 else t))
                venues.tape["BTC"] = (dict(m, coin="BTC"), quotes([m], t))
                with patch("quant.venues.time.time", return_value=t):
                    s(self.db)
                snap = self.db.get("lab:spread")
                self.assertEqual(len(snap["coverage"]), 7)
                self.assertEqual(snap["rows"][0]["coin"], "SOL")
                self.assertEqual(snap["n"], int(t == NOW + 3))

    def test_daily_competition_and_exit(self):
        from quant import competition as review, rapid

        rapid.Journal(self.db)
        for i in range(35):
            stamp = NOW - (1 + i % 7) * 86400
            for key, value in (("weather", 0.5), ("copy", -0.5)):
                lab.record(self.db, key, str(i), stamp, 2, {}, value)
        lab.record(self.db, "copy", "pending", NOW, 5, {})
        lab.record(self.db, "pair", "today", NOW, 2, {}, 0.25)
        review.report(self.db, NOW)
        review.report(self.db, NOW)
        b = self.db.get("lab:competition")
        self.assertEqual(b["rows"][0]["key"], "weather")
        self.assertAlmostEqual(b["rows"][0]["score"], 0.25)
        self.assertEqual((b["active"], b["retired"]), (1, 1))
        c = next(r for r in b["rows"] if r["key"] == "copy")
        self.assertEqual((c["pending"], c["n"], c["net"]), (1, 35, -17.5))
        self.assertEqual(b["history"][0]["rows"][0]["net"], 0.25)
        self.assertEqual(self.db.execute("SELECT count(*) FROM strategy_reports")[0], 30)
        self.assertFalse(lab.record(self.db, "copy", "new", NOW, 1, {}))
        self.assertTrue(lab.settle(self.db, "copy", "pending", NOW + 1, 1))
        review.report(self.db, NOW + 35 * 86400)
        self.assertTrue(self.db.get("retired:copy"))
        self.assertEqual(self.db.get("lab:competition")["retired"], 1)

    def test_drawdown_small_samples_and_midnight(self):
        from quant import competition as review

        start = review.midnight(review.bucket(NOW))
        self.assertNotEqual(review.bucket(start - 1), review.bucket(start))
        self.assertEqual(review.decision(review.stats([(NOW, 10, -10)] * 20))[0], "观察")
        rows = [(NOW + i * 86400, 10, 1 if i < 25 else -7) for i in range(30)]
        self.assertEqual(review.stats(rows)["draw"], 35)
        self.assertEqual(review.decision(review.stats(rows))[0], "淘汰")

    def test_frozen_fast_and_normal_only_observe(self):
        from quant import rapid, competition
        from quant.worker import Worker

        j = rapid.Journal(self.db)
        self.db.put("retired:fast5", True)
        row = dict(slug="s", end=NOW + 10, minutes=5, order=dict(cost=3))
        self.assertFalse(j.record(row))
        self.assertTrue(j.record(dict(row, order=None)))
        self.assertTrue(j.record(dict(row, slug="long", minutes=15)))
        self.db.put("retired:v3_pair", True)
        w = Worker(self.db)
        m = market()
        with (
            patch("quant.worker.time.time", return_value=NOW + 2),
            patch.object(w.stop, "wait"),
            patch("quant.feed.books", side_effect=[quotes([m]), quotes([m], NOW + 1)]),
        ):
            w.process([m], "轮询")
        self.assertFalse(self.db.get("ledger")["orders"])
        competition.report(self.db, NOW)
        records = {r["key"]: r for r in self.db.get("lab:competition")["rows"]}
        self.assertEqual(records["fast15"]["pending"], 1)
        self.assertEqual(records["fast5"]["pending"], 0)

    def test_round_capital_and_rolling_scores_are_separate(self):
        from quant import rapid, competition, ledger

        j = rapid.Journal(self.db)
        self.assertEqual(j.summary(NOW)["cash"], 10000)
        self.assertEqual(ledger.empty()["cash"], 10000)
        self.db.put("validation", dict(started=NOW))
        competition.report(self.db, NOW)
        report = self.db.get("lab:competition")
        self.assertEqual(len(report["history"]), 1)
        self.assertEqual(len(report["rows"]), len(competition.NAMES))
        self.assertTrue(all(r["cash"] == r["equity"] == r["initial"] == 10000 for r in report["rows"]))
        self.assertTrue(lab.record(self.db, "maker", "x", NOW, 5, {}, -4))
        self.assertTrue(lab.record(self.db, "maker", "y", NOW + 1, 3, {}))
        self.assertEqual(lab.summary(self.db, "maker")["cash"], 9993)
        self.assertEqual(lab.summary(self.db, "weather")["cash"], 10000)
        competition.report(self.db, NOW + 35 * 86400)
        rows = {r["key"]: r for r in self.db.get("lab:competition")["rows"]}
        self.assertEqual(rows["maker"]["net"], 0)
        self.assertEqual(rows["maker"]["equity"], 9996)
        self.assertEqual(rows["maker"]["cash"], 9993)
        self.assertEqual(rows["maker"]["locked"], 3)
        self.assertTrue(lab.settle(self.db, "maker", "y", NOW + 36 * 86400, 2))
        self.assertEqual(lab.summary(self.db, "maker")["cash"], 9998)

    def test_old_training_labels_do_not_create_fills_or_forward_evidence(self):
        from quant import rapid

        j = rapid.Journal(self.db)
        feature = dict(at=NOW - 400, end=NOW - 90, closed=NOW - 30, x=[0.1], label=1)
        self.db.put("training:rapid:5", [feature])
        self.assertEqual(j.samples(5), [feature])
        self.assertEqual(j.samples(15), [])
        self.assertEqual(j.rows(""), [])
        self.assertEqual(j.summary(NOW)["closed"], 0)

    def test_lab_cannot_spend_another_strategys_balance(self):
        with patch("quant.ledger.INITIAL", 5.0):
            self.assertTrue(lab.record(self.db, "copy", "x", NOW, 4, {}))
            self.assertFalse(lab.record(self.db, "copy", "y", NOW, 2, {}))
            self.assertTrue(lab.record(self.db, "maker", "z", NOW, 5, {}))
