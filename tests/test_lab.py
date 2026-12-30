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
