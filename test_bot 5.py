import os
import tempfile
import unittest
from unittest import mock

import numpy as np
import pandas as pd

import backtest as B
import bot
import strategy as S

C = {"spread": 0.3, "slip": 0.1, "comm": 0.07}


def walk(n=12000, seed=1):
    """SÜNİ təsadüfi gəzinti. Yalnız kodu yoxlamaq üçün; bazar sübutu DEYİL."""
    idx = pd.date_range("2025-01-06", periods=n * 2, freq="5min", tz="UTC")
    idx = idx[idx.dayofweek < 5][:n]
    rng = np.random.default_rng(seed)
    ticks = 3000 + rng.normal(0, 0.45, (n, 10)).cumsum().reshape(n, 10)
    o = np.r_[3000, ticks[:-1, -1]]
    return pd.DataFrame({"open": o, "high": np.maximum(o, ticks.max(1)),
                         "low": np.minimum(o, ticks.min(1)), "close": ticks[:, -1]}, index=idx)


def bars(rows):
    idx = pd.date_range("2025-01-06 08:00", periods=len(rows), freq="5min", tz="UTC")
    return S.arrays(pd.DataFrame(rows, columns=["open", "high", "low", "close"], index=idx))


def plan(side=1):
    return {"side": side, "limit": 100 + side * 1.0, "sl": 100 - side * 5, "tp1": 100 + side * 5,
            "tp2": 100 + side * 10}


FLAT = (100, 100.5, 99.5, 100)


class Execution(unittest.TestCase):
    def test_same_bar_sl_and_tp_is_loss(self):
        r = S.simulate(bars([FLAT, (100, 112, 90, 100)]), 0, plan(), C)
        self.assertEqual(r["reason"], "SL")
        self.assertLess(r["r"], -1)   # xərclərlə birlikdə -1R-dən pis

    def test_tp2_long_and_short(self):
        for side, row in ((1, (100, 111, 99, 110)), (-1, (100, 101, 89, 90))):
            r = S.simulate(bars([FLAT, row]), 0, plan(side), C)
            self.assertEqual(r["reason"], "TP2")
            self.assertTrue(1.2 < r["r"] < 1.5)

    def test_gap_through_stop_fills_worse(self):
        r = S.simulate(bars([FLAT, FLAT, (90, 91, 89, 90)]), 0, plan(), C)
        self.assertLess(r["exit"], 90)

    def test_breakeven_after_tp1(self):
        r = S.simulate(bars([FLAT, (100, 106, 99, 105), (105, 105, 99, 99)]), 0, plan(), C)
        self.assertEqual(r["reason"], "BE")
        self.assertGreater(r["r"], 0)

    def test_chased_price_is_skipped(self):
        r = S.simulate(bars([FLAT, (103, 104, 102, 103)]), 0, plan(), C)
        self.assertEqual(r["status"], "skipped")


class NoLookahead(unittest.TestCase):
    def test_truncated_data_gives_same_signals(self):
        df = walk()
        full = S.features(df)
        for n in (6000, 8011, 10007):
            part = S.features(df.iloc[:n])
            for v in S.VARIANTS:
                a, sa = S.signals(full, v)
                b, sb = S.signals(part, v)
                pd.testing.assert_series_equal(a.iloc[:n], b)
                pd.testing.assert_series_equal(sa.iloc[:n], sb)

    def test_random_walk_has_no_edge(self):
        f = S.features(walk(30000, 3))
        t = pd.concat([S.backtest(f, v, C) for v in S.VARIANTS])
        self.assertGreater(len(t), 200)
        self.assertLess(t.r.mean(), 0.05)


class Research(unittest.TestCase):
    def test_metrics(self):
        m = S.metrics(pd.DataFrame({"r": [1.0, -1.0, -1.0, 2.0]}))
        self.assertEqual((m["net_r"], m["pf"], m["max_dd_r"], m["win_rate"]), (1.0, 1.5, 2.0, 50.0))

    def test_short_history_gives_no_verdict(self):
        self.assertGreater(len(B.coverage(walk(3000))), 40)


class Loaders(unittest.TestCase):
    """Əl ilə yazılmış kiçik fayllar: yalnız format yoxlanışı."""

    def test_duka_bid_ask_to_mid_and_spread(self):
        with tempfile.TemporaryDirectory() as d:
            for side, p in (("bid", 100.0), ("ask", 100.4)):
                with open(f"{d}/xauusd-m5-{side}-x.csv", "w") as fh:
                    fh.write(f"timestamp,open,high,low,close\n1736150400000,{p},{p + 1},{p - 1},{p}\n")
            df = B.read_duka(d)
        self.assertAlmostEqual(df.close.iloc[0], 100.2)
        self.assertAlmostEqual(df.spread.iloc[0], 0.4)

    def test_mt5_server_time_to_utc(self):
        with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False) as fh:
            fh.write("<DATE>\t<TIME>\t<OPEN>\t<HIGH>\t<LOW>\t<CLOSE>\t<SPREAD>\n"
                     "2025.01.06\t10:00:00\t100\t101\t99\t100\t30\n")
        with mock.patch.dict(os.environ, {"BROKER_TZ": "Europe/Athens"}):
            df = B.read_mt5(fh.name)
        os.unlink(fh.name)
        self.assertEqual(df.index[0].hour, 8)
        self.assertAlmostEqual(df.close.iloc[0], 100.15)

    def test_no_real_data_no_result(self):
        with self.assertRaises(SystemExit):
            B.read_duka("/nonexistent")


class Live(unittest.TestCase):
    def setUp(self):
        self.old = os.getcwd()
        self.tmp = tempfile.TemporaryDirectory()
        os.chdir(self.tmp.name)
        os.environ.pop("GITHUB_ACTIONS", None)
        self.df = walk()
        self.v = {"setup": "sweep", "filter": "none", "rr": 2.0}
        self.f = S.features(S.clean(self.df))
        sig, _ = S.signals(self.f, self.v)
        self.i = int([k for k in np.flatnonzero(sig.values) if k > 5000][0])
        t = self.f.index[self.i]
        self.data = self.df[self.df.index <= t]
        self.now = t + S.BAR + pd.Timedelta("20s")
        self.verdict = {"status": "APPROVED", "variant": self.v}

    def tearDown(self):
        os.chdir(self.old)
        self.tmp.cleanup()

    def test_signal_sent_once(self):
        state = {}
        with mock.patch.object(bot, "send", return_value=True) as s:
            bot.step(self.data, state, self.verdict, self.now)
            bot.step(self.data, state, self.verdict, self.now)
        self.assertEqual(s.call_count, 1)
        self.assertIn("DEMO", s.call_args[0][0])
        self.assertTrue(os.path.exists(bot.JOURNAL))

    def test_stale_data_waits(self):
        with mock.patch.object(bot, "send") as s:
            out = bot.step(self.data, {}, self.verdict, self.now + pd.Timedelta("1h"))
        self.assertIn("köhnə", out)
        s.assert_not_called()

    def test_not_persisted_means_not_sent(self):
        with mock.patch.object(bot, "save", return_value=False), mock.patch.object(bot, "send") as s:
            state = {}
            bot.step(self.data, state, self.verdict, self.now)
        s.assert_not_called()
        self.assertIsNone(state["open"])

    def test_outcome_is_recorded(self):
        state = {}
        with mock.patch.object(bot, "send", return_value=True):
            bot.step(self.data, state, self.verdict, self.now)
            later = self.df.iloc[:self.df.index.get_loc(self.f.index[self.i]) + 80]
            bot.step(later, state, self.verdict, later.index[-1] + S.BAR)
        self.assertIsNone(state["open"])
        row = pd.read_csv(bot.JOURNAL).iloc[0]
        self.assertIn(row.status, ("closed", "skipped"))

    def test_unapproved_sends_nothing(self):
        with mock.patch.object(bot, "send") as s, mock.patch.object(bot, "fetch") as f:
            bot.main("check")
        s.assert_not_called()
        f.assert_not_called()


if __name__ == "__main__":
    unittest.main()
