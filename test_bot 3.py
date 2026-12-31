import importlib
import json
import math
import os
import random
import tempfile
import unittest
from unittest import mock

import pandas as pd
import requests

import bot

T = pd.Timestamp
M = lambda n: pd.Timedelta(minutes=n)


def candles(rows, start="2026-12-15 10:00"):
    idx = pd.date_range(start, periods=len(rows), freq="5min")
    return pd.DataFrame(rows, columns=["open", "high", "low", "close"], index=idx)


def market(n=3000, seed=1, start="2026-12-01 00:00"):
    rnd, p, rows, idx = random.Random(seed), 2600.0, [], []
    t = T(start)
    while len(rows) < n:
        if not bot.weekend(t):
            o = p
            p += rnd.gauss(0, 1.3) + 0.9 * math.sin(len(rows) / 90)
            rows.append((o, max(o, p) + rnd.random(), min(o, p) - rnd.random(), p))
            idx.append(t)
        t += M(5)
    return pd.DataFrame(rows, columns=["open", "high", "low", "close"], index=pd.DatetimeIndex(idx))


def lvl(price, strength=6):
    return {"price": price, "strength": strength}


def ana(price=2600.0, levels=(), ts="2026-12-15 10:00", atr=6.0):
    return {"price": price, "levels": list(levels), "atr15": atr, "ts": T(ts),
            "trends": {k: "BUY" for k in ("M5", "M15", "H1", "H4", "D1")}}


BOTH = [lvl(p) for p in (2567, 2574, 2581, 2588, 2595, 2605, 2612, 2619, 2626, 2633)]


def engine(now="2026-12-15 10:05", d="BUY"):
    e = bot.Engine(bot.new_state())
    e.now = T(now)
    e.st["dir"]["cur"] = d
    return e


def plan_sig(e, side="BUY", L=2595.0):
    a = ana(levels=BOTH)
    return e._new_sig("LEVEL", side, L, bot.make_level_plan(a, side, L), a)


class Plans(unittest.TestCase):
    def test_geometry_and_sl_limit(self):
        for side, L in (("BUY", 2595), ("SELL", 2605)):
            p = bot.make_level_plan(ana(levels=BOTH), side, L)
            s = 1 if side == "BUY" else -1
            self.assertLess(s * p["sl"], s * p["entry"])
            self.assertLess(s * p["entry"], s * p["tp1"])
            self.assertLess(s * p["tp1"], s * p["tp2"])
            self.assertLessEqual(p["R"], bot.SL_MAX_R)

    def test_breakout_risk_never_exceeds_sl_max(self):
        with mock.patch.object(bot, "SL_MAX_R", 6.0):
            self.assertIsNone(bot.make_break_plan(ana(levels=BOTH), "BUY", 2595, 2603))

    def test_both_sides_and_counter_label(self):
        e = engine()
        e.create_level(ana(levels=BOTH))
        got = {s["side"]: s for s in e.st["signals"]}
        self.assertEqual((got["BUY"]["level"], got["SELL"]["level"]), (2595, 2605))
        self.assertFalse(got["BUY"]["counter"])
        self.assertTrue(got["SELL"]["counter"])

    def test_counter_off(self):
        e = engine()
        with mock.patch.object(bot, "ALLOW_COUNTER", False):
            e.create_level(ana(levels=BOTH))
        self.assertEqual([s["side"] for s in e.st["signals"]], ["BUY"])

    def test_max_per_side(self):
        for k in (1, 2):
            e = engine()
            with mock.patch.multiple(bot, ZONE_MAX_PER_SIDE=k, MAX_LIVE=9, PLAN_MAX_DIST=25):
                e.create_level(ana(levels=BOTH))
            self.assertEqual(sum(s["side"] == "BUY" for s in e.st["signals"]), k)

    def test_nearer_level_replaces_far_plan(self):
        e = engine()
        plan_sig(e, "BUY", 2588.0)
        e.create_level(ana(levels=BOTH))
        live = [s["level"] for s in e.st["signals"] if bot.live(s) and s["side"] == "BUY"]
        self.assertEqual(live, [2595])

    def test_m5_confirmation_required(self):
        e = engine()
        s = plan_sig(e)
        touch_red = {"open": 2597, "high": 2597, "low": 2594, "close": 2594.5}
        e._wait_step(s, T("2026-12-15 10:05"), touch_red, 1.0)
        self.assertEqual(s["status"], "WAITING")
        e._wait_step(s, T("2026-12-15 10:10"), {"open": 2594.5, "high": 2596.5, "low": 2594.4, "close": 2596.2}, 1.0)
        self.assertEqual(s["status"], "ACTIVE")

    def test_sl_wins_when_same_candle(self):
        e = engine()
        s = plan_sig(e)
        s.update(status="ACTIVE", entry_px=2595.0)
        e._act_step(s, e.now, {"high": 2700, "low": 2500})
        self.assertEqual(s["status"], "SL_HIT")


class Tracking(unittest.TestCase):
    def test_candle_after_expiry_cannot_activate(self):
        e = engine(now="2026-12-15 20:00")
        s = plan_sig(e)
        s.update(created="2026-12-15 10:00:00", last_ts="2026-12-15 15:55:00", c_ts="2026-12-15 10:05:00")
        df = candles([(2594.5, 2596.5, 2594, 2596)] * 3, "2026-12-15 16:00")
        e.track(df, ana(levels=BOTH))
        self.assertEqual(s["status"], "EXPIRED")

    def test_m15_break_checked_in_time_order(self):
        e = engine(now="2026-12-15 11:00")
        s = plan_sig(e)
        s.update(last_ts="2026-12-15 10:00:00", c_ts="2026-12-15 10:15:00", created="2026-12-15 10:05:00")
        rows = [(2600, 2601, 2599, 2600)] * 3 + [(2597, 2597, 2591, 2592)] * 3 + [(2594.5, 2596.5, 2594, 2596)] * 3
        e.track(candles(rows), ana(levels=BOTH))
        self.assertEqual(s["status"], "CANCELLED")
        self.assertIsNone(s["entry_px"])

    def test_cancel_msg_switch(self):
        for flag, n in ((True, 1), (False, 0)):
            e = engine()
            s = plan_sig(e)
            e.st["outbox"] = []
            with mock.patch.object(bot, "ZONE_CANCEL_MSG", flag):
                e.cancel(s, "test")
            self.assertEqual(len(e.st["outbox"]), n)


class History(unittest.TestCase):
    def setUp(self):
        self.df = market(2000)

    def test_no_look_ahead(self):
        t = self.df.index[1500].floor("15min")
        a = bot.asof_context(self.df, t)
        b = bot.asof_context(self.df[self.df.index < t + M(15)], t)
        self.assertEqual(a, b)
        for p in bot.collect_points(self.df):
            self.assertGreaterEqual(p[5], p[4] + M(p[3]))

    def test_every_missed_bar_is_checked(self):
        e = engine()
        b15 = bot.closed_bars(self.df, 15)
        e.st["brk_last"] = str(b15.index[-21])
        for _ in range(3):
            e.now = self.df.index[-1] + M(5)
            e.check_breakouts(self.df, ana(levels=()))
        self.assertEqual(e.brk_log, list(b15.index[-20:]))

    def test_error_does_not_skip_bar(self):
        e = engine()
        b15 = bot.closed_bars(self.df, 15)
        e.st["brk_last"] = before = str(b15.index[-3])
        with mock.patch.object(e, "_bar_ctx", side_effect=RuntimeError("x")):
            e.check_breakouts(self.df, ana())
            self.assertEqual(e.st["brk_last"], before)
            e.check_breakouts(self.df, ana())
            e.check_breakouts(self.df, ana())
        self.assertEqual(e.st["brk_last"], str(b15.index[-2]))
        self.assertTrue(any("yoxlanmadı" in o["text"] for o in e.st["outbox"]))

    def test_asia_levels_only_after_0700_and_stable(self):
        df = market(3000)
        day = T("2026-12-08")
        asia = lambda end: [p for p in bot.day_levels(df[df.index < end]) if p[3] == 60]
        self.assertEqual(asia(day + M(6 * 60)), [])
        self.assertEqual(asia(day + M(8 * 60)), asia(day + M(15 * 60)))
        self.assertEqual(len(asia(day + M(8 * 60))), 2)

    def test_same_peak_is_not_counted_twice(self):
        t = T("2026-12-15 10:00")
        one = [(2600.0, w, "high", tf, t, t) for tf, w in ((15, 1), (60, 2))]
        self.assertEqual(bot.cluster_levels(one)[0]["strength"], 3)

    def test_end_to_end_invariants(self):
        res, sigs, _ = bot.backtest(market(2300), step=3, warmup=1600, quiet=True)
        self.assertGreater(res["m15_bars_checked"], 0)
        for s in sigs:
            k = 1 if s["side"] == "BUY" else -1
            self.assertTrue(k * s["sl"] < k * s["entry"] < k * s["tp1"] < k * s["tp2"], s)


class Data(unittest.TestCase):
    def test_weekend_winter_and_summer(self):
        self.assertFalse(bot.weekend(T("2026-12-18 21:30")))
        self.assertTrue(bot.weekend(T("2026-12-18 22:00")))
        self.assertTrue(bot.weekend(T("2026-12-20 22:30")))
        self.assertFalse(bot.weekend(T("2026-12-20 23:00")))
        self.assertTrue(bot.weekend(T("2026-07-17 21:00")))
        self.assertFalse(bot.weekend(T("2026-07-19 22:00")))

    def test_weekend_gap_is_not_incomplete(self):
        df = candles([(1, 1, 1, 1)] * 2)
        df.index = pd.DatetimeIndex(["2026-12-18 21:55", "2026-12-20 23:00"])
        self.assertFalse(bot.data_incomplete(df, hours=72))

    def test_bad_data_and_duplicates(self):
        df = candles([(2600, 2599, 2601, 2600)] * 2)
        self.assertTrue(bot.validate_data(df)[0])
        row = {"datetime": "2026-12-15 10:00:00", "open": "1", "high": "1", "low": "1", "close": "1"}
        with mock.patch.object(bot, "_td_get", return_value=[row, row]):
            self.assertEqual(len(bot.from_twelve()), 1)

    def test_check_mode(self):
        df = market(2000)
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(bot, "STATE_FILE", os.path.join(d, "s.json")), \
                mock.patch.object(bot, "get_m5", return_value=(df, df.index[-1] + M(5))), \
                mock.patch.dict(os.environ, {"CHECK": "1", "LOOP": "", "BACKTEST": ""}), \
                mock.patch.object(bot, "TD_KEY", "testkey123"), mock.patch("builtins.print"), \
                mock.patch.object(bot, "setup_logging"), mock.patch.object(bot.requests, "post") as post:
            bot.main()
            post.assert_not_called()


class Config(unittest.TestCase):
    def test_every_setting_is_read(self):
        env = {"ZONE_MAX_PER_SIDE": "2", "ZONE_CANCEL_MSG": "0", "ZONE_EXPIRE_HOURS": "3", "ZONE_RUNAWAY": "9",
               "ZONE_REPEAT_MIN": "30", "ZONE_SAME_DIST": "2", "ZONE_NEAR": "8", "SL_MAX": "11", "ZONE_MIN_STRENGTH": ""}
        try:
            with mock.patch.dict(os.environ, env):
                importlib.reload(bot)
                self.assertEqual((bot.ZONE_MAX_PER_SIDE, bot.ZONE_CANCEL_MSG, bot.WAIT_HOURS, bot.RUNAWAY, bot.COOLDOWN_MIN,
                                  bot.SAME_DIST, bot.PLAN_MAX_DIST, bot.SL_MAX_R, bot.ZONE_MIN_STRENGTH),
                                 (2, False, 3, 9, 30, 2, 8, 11, 3))
                self.assertEqual(bot.config_errors(), [])
        finally:
            importlib.reload(bot)

    def test_invalid(self):
        with mock.patch.object(bot, "SL_MAX_R", 1.0):
            self.assertTrue(bot.config_errors())


class Resp:
    def __init__(self, code, body):
        self.status_code, self.body, self.text = code, body, str(body)

    def json(self):
        if self.body is None:
            raise ValueError
        return self.body


class Telegram(unittest.TestCase):
    def send(self, *effects):
        with mock.patch.multiple(bot, TG_TOKEN="t" * 20, TG_CHAT="1"), mock.patch.object(bot.time, "sleep"), \
                mock.patch.object(bot.requests, "post", side_effect=list(effects)) as p:
            return bot.tg_send("x"), p.call_count

    def test_responses(self):
        self.assertEqual(self.send(Resp(200, {"ok": True})), (True, 1))
        self.assertEqual(self.send(Resp(200, {"ok": False})), (False, 1))
        self.assertEqual(self.send(Resp(200, None)), ("unknown", 1))
        self.assertEqual(self.send(Resp(400, {})), ("rejected", 1))
        self.assertEqual(self.send(Resp(502, None)), ("unknown", 1))
        self.assertEqual(self.send(Resp(429, {})), (False, 1))
        self.assertEqual(self.send(requests.ReadTimeout()), ("unknown", 1))
        self.assertEqual(self.send(requests.ConnectTimeout(), Resp(200, {"ok": True})), (True, 2))

    def test_outbox(self):
        e = engine()
        e.notify("a", "A")
        e.notify("b", "B")
        e.notify("a", "A")
        sent = []
        bot.flush_outbox(e.st, lambda t: sent.append(t) or ("rejected" if t == "A" else True), e.now)
        self.assertEqual((sent, e.st["outbox"]), (["A", "B"], []))
        e.notify("c", "C")
        bot.flush_outbox(e.st, lambda t: "unknown", e.now)
        bot.flush_outbox(e.st, lambda t: sent.append(t) or True, e.now)
        self.assertIn("Təkrar ola bilər", sent[-1])
        self.assertFalse(e.notify("c", "C"))


class State(unittest.TestCase):
    def test_recovery(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "s.json")
            st, w = bot.load_state(p)
            self.assertEqual((w, st["pause_until"]), ([], None))
            st["seq"] = 7
            bot.save_state(st, p)
            bot.save_state(st, p)
            with open(p, "w") as f:
                f.write("{pozuq")
            st2, w = bot.load_state(p)
            self.assertEqual(st2["seq"], 7)
            self.assertTrue(w)
            os.remove(p + ".bak")
            st3, w = bot.load_state(p)
            self.assertIsNotNone(st3["pause_until"])
            e = bot.Engine(st3)
            e.now = T(st3["pause_until"]) - M(1)
            e.create_level(ana(levels=BOTH))
            self.assertEqual(st3["signals"], [])

    def test_wrong_structure(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "s.json")
            with open(p, "w") as f:
                json.dump({"v": bot.STATE_VERSION, "signals": {}}, f)
            self.assertTrue(bot.load_state(p)[1])

    def test_run_once_api_error(self):
        def fail():
            raise bot.RateLimitError("429")
        with tempfile.TemporaryDirectory() as d, mock.patch.object(bot, "STATE_FILE", os.path.join(d, "s.json")):
            sent = []
            st = bot.run_once(sender=lambda t: sent.append(t) or True, fetch=fail)
        self.assertEqual((st["fail_streak"], len(sent)), (1, 1))


class ZoneBehaviour(unittest.TestCase):
    """Parametrlər mühit dəyişəni kimi verilir və nəticəyə təsiri yoxlanılır."""

    def run_with(self, env, fn):
        try:
            with mock.patch.dict(os.environ, env):
                importlib.reload(bot)
                return fn()
        finally:
            importlib.reload(bot)

    def created(self):
        e = engine()
        e.create_level(ana(levels=BOTH))
        return e.st["signals"]

    def test_min_strength(self):
        self.assertEqual(len(self.run_with({"ZONE_MIN_STRENGTH": "3"}, self.created)), 2)
        self.assertEqual(self.run_with({"ZONE_MIN_STRENGTH": "7"}, self.created), [])

    def test_near(self):
        self.assertEqual(self.run_with({"ZONE_NEAR": "4"}, self.created), [])

    def test_sl_max_changes_sl_and_keeps_tp_order(self):
        def plan():
            return bot.make_level_plan(ana(levels=BOTH, atr=20.0), "BUY", 2595)
        wide = self.run_with({}, plan)
        tight = self.run_with({"SL_MAX": "6"}, plan)
        self.assertEqual((wide["sl"], tight["sl"]), (2583.0, 2589.0))
        self.assertEqual((tight["tp1"], tight["tp2"]), (2604.5, 2611.5))

    def test_exact_sl_tp_values(self):
        for side, L, want in (("BUY", 2595, (2590.0, 2604.5, 2611.5)), ("SELL", 2605, (2610.0, 2595.5, 2588.5))):
            p = bot.make_level_plan(ana(levels=BOTH), side, L)
            self.assertEqual((p["sl"], p["tp1"], p["tp2"]), want)

    def expired_after(self, hours):
        e = engine()
        s = plan_sig(e)
        e.now += pd.Timedelta(hours=hours)
        e.track(candles([(2600, 2601, 2599, 2600)], "2026-12-15 10:00"), ana(levels=BOTH))
        return s["status"]

    def test_expire_hours(self):
        self.assertEqual(self.run_with({"ZONE_EXPIRE_HOURS": "1"}, lambda: self.expired_after(2)), "EXPIRED")
        self.assertEqual(self.run_with({"ZONE_EXPIRE_HOURS": "3"}, lambda: self.expired_after(2)), "WAITING")

    def test_runaway(self):
        def go():
            e = engine()
            s = plan_sig(e)
            e.track(candles([(2606, 2607, 2605, 2606)]), ana(price=2606, levels=BOTH))
            return s["status"]
        self.assertEqual(self.run_with({"ZONE_RUNAWAY": "8"}, go), "CANCELLED")
        self.assertEqual(self.run_with({"ZONE_RUNAWAY": "20"}, go), "WAITING")

    def test_repeat_minutes(self):
        def go():
            e = engine()
            e._cool_add("BUY", 2595)
            e.now += M(45)
            return e.allowed("BUY", 2595)[0]
        self.assertTrue(self.run_with({"ZONE_REPEAT_MIN": "30"}, go))
        self.assertFalse(self.run_with({"ZONE_REPEAT_MIN": "60"}, go))

    def test_same_dist(self):
        def go():
            e = engine()
            plan_sig(e)
            return e.allowed("BUY", 2597.5)[0]
        self.assertTrue(self.run_with({"ZONE_SAME_DIST": "2"}, go))
        self.assertFalse(self.run_with({"ZONE_SAME_DIST": "3"}, go))


class HistoricBreakout(unittest.TestCase):
    def test_historic_plan_ignores_later_analysis(self):
        """Eyni tarixi şam, fərqli 'indiki' səviyyə və ATR: SL/TP dəyişməməlidir."""
        bars = bot.closed_bars(candles([(2594, 2595, 2593, 2594)] * 3 + [(2594, 2598, 2594, 2597)] * 3), 15)
        ctx = {"a15": 6.0, "trends": {"M15": "BUY", "H1": "BUY", "H4": "BUY"}, "known": [], "plan_levels": BOTH}
        out = []
        for later, atr in ((BOTH, 6.0), ([lvl(2599), lvl(2601)], 40.0)):
            e = engine(now="2026-12-15 11:00")
            df = candles([(2597, 2598, 2596.5, 2597)], "2026-12-15 10:30")
            with mock.patch.object(bot, "find_breakout", return_value=("BUY", 2595.0, 6, 0.9)):
                e._check_bar(df, bars, 1, ana(price=2597, levels=later, atr=atr), ctx, "BUY", False)
            s = e.st["signals"][0]
            out.append((s["entry_px"], s["sl"], s["tp1"], s["tp2"], s["a15"], s["created"]))
        self.assertEqual(out[0], out[1])


class ApiAndSafety(unittest.TestCase):
    def test_api_errors(self):
        for resp, err in ((Resp(429, {}), bot.RateLimitError), (Resp(401, "x"), bot.DataError), (Resp(200, None), bot.DataError),
                          (Resp(200, {"status": "error", "message": "bad key"}), bot.DataError), (Resp(503, "x"), bot.DataError)):
            with mock.patch.object(bot.requests, "get", return_value=resp), mock.patch.object(bot.time, "sleep"):
                with self.assertRaises(err):
                    bot._td_get({})

    def test_unclosed_candle_is_dropped(self):
        now = pd.Timestamp.now(tz="UTC").tz_localize(None).floor("5min")
        df = candles([(2600, 2601, 2599, 2600)] * 3, now - M(10))
        with mock.patch.object(bot, "from_twelve", return_value=df), mock.patch.object(bot, "TD_KEY", "k" * 10):
            self.assertEqual(bot.get_m5()[0].index[-1], now - M(5))

    def test_secrets_are_hidden_in_log(self):
        rec = bot.logging.LogRecord("g", 20, "f", 1, "url apikey=%s", ("SECRET123",), None)
        bot._RedactFilter().filter(rec)
        self.assertNotIn("SECRET123", rec.getMessage())

    def test_result_math(self):
        s = {"entry_px": 100, "status": "TP2_HIT", "R": 5, "rr1": 1.0, "rr2": 2.0}
        self.assertAlmostEqual(bot.signal_r(s, cost=0), 1.5)
        s["status"] = "SL_HIT"
        self.assertAlmostEqual(bot.signal_r(s, cost=0), -1.0)


LOW = [lvl(p) for p in (2567, 2574, 2581)]


def swing(kind, now="2026-12-15 11:40"):
    """Təsdiqlənmiş M5 zirvəsi (2590) və ya dibi (2582) olan şamlar."""
    base = 2586.0
    rows = [(base, base + 0.5, base - 0.5, base)] * 20
    rows[14] = (base, 2590.0, base - 0.5, base) if kind == "high" else (base, base + 0.5, 2582.0, base)
    return candles(rows, "2026-12-15 10:00")


class Reanalysis(unittest.TestCase):
    def cancelled(self, d="SELL", on=True):
        e = engine(now="2026-12-15 11:40", d=d)
        e.re_entry = on
        a = ana(levels=BOTH)
        old = e._new_sig("LEVEL", "SELL", 2612, bot.make_level_plan(a, "SELL", 2612), a)
        e.cancel(old, "qiymət səviyyədən 25$ uzaqlaşdı")
        return e, old

    def rescan(self, e, df, levels=LOW, price=2586.0):
        a = ana(price=price, levels=levels)
        a["trends"] = dict.fromkeys(a["trends"], e.st["dir"]["cur"])
        pos, seq = len(e.st["outbox"]), e.st["seq"]
        e.create_level(a, df)
        e.report_rescan(df, a, pos, seq)
        return [s for s in e.st["signals"] if s.get("src") == "M5"]

    def test_1_new_sell_after_drop(self):
        e, old = self.cancelled()
        new = self.rescan(e, swing("high"))
        self.assertEqual([(s["side"], s["level"]) for s in new], [("SELL", 2590.0)])
        self.assertNotEqual(new[0]["id"], old["id"])
        keys = [o["key"] for o in e.st["outbox"]]
        self.assertLess(keys.index("rescan:" + old["id"]), keys.index(new[0]["id"] + ":WAITING"))

    def test_2_pullback_then_confirmation(self):
        e, _ = self.cancelled()
        s = self.rescan(e, swing("high"))[0]
        e.now = T("2026-12-15 11:50")
        e.track(candles([(2589, 2590.2, 2588.0, 2588.2)], "2026-12-15 11:40"), ana(price=2588.2, levels=LOW))
        self.assertEqual(s["status"], "ACTIVE")

    def test_m5_plan_not_dropped_as_missing_level(self):
        e, _ = self.cancelled()
        s = self.rescan(e, swing("high"))[0]
        for i in range(4):
            e.track(candles([(2586, 2586.5, 2585.5, 2586)], f"2026-12-15 11:{40 + 5 * i}"), ana(price=2586, levels=LOW))
        self.assertEqual(s["status"], "WAITING")

    def test_3_reversal_gives_buy(self):
        e, _ = self.cancelled()
        e.st["dir"]["cur"] = "BUY"
        new = self.rescan(e, swing("low"), levels=[lvl(p) for p in (2590, 2597, 2604)])
        self.assertEqual([(s["side"], s["level"], s["counter"]) for s in new], [("BUY", 2582.0, False)])
        self.assertTrue(any("Trend dönüşü" in o["text"] for o in e.st["outbox"]))

    def test_4_no_opportunity(self):
        e, _ = self.cancelled()
        self.assertEqual(self.rescan(e, swing("high"), levels=[]), [])
        self.assertIn("Yeni giriş təsdiqlənmədi", e.st["outbox"][-1]["text"])

    def test_5_no_duplicates(self):
        e, _ = self.cancelled()
        self.rescan(e, swing("high"))
        self.rescan(e, swing("high"))
        self.assertEqual(len([s for s in e.st["signals"] if s.get("src") == "M5" and s["side"] == "SELL"]), 1)
        self.assertEqual(sum(o["key"].startswith("rescan:") for o in e.st["outbox"]), 1)

    def test_6_restart_keeps_state(self):
        e, _ = self.cancelled()
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "s.json")
            bot.save_state(e.st, p)
            st = bot.load_state(p)[0]
        for k in ("watch", "dead", "rescan"):
            self.assertEqual(st[k], e.st[k])
            self.assertTrue(st[k])

    def test_7_api_error_keeps_m15_position(self):
        def fail():
            raise bot.DataError("x")
        with tempfile.TemporaryDirectory() as d, mock.patch.object(bot, "STATE_FILE", os.path.join(d, "s.json")):
            st = bot.new_state()
            st["brk_last"] = "2026-12-15 10:00:00"
            bot.save_state(st)
            self.assertEqual(bot.run_once(sender=lambda t: True, fetch=fail)["brk_last"], "2026-12-15 10:00:00")

    def test_8_old_level_blocked_new_one_allowed(self):
        e, old = self.cancelled()
        e.now += pd.Timedelta(hours=3)                     # adi cooldown bitib
        e.create_level(ana(price=2607, levels=BOTH), swing("high"))
        sells = [s["level"] for s in e.st["signals"] if bot.live(s) and s["side"] == "SELL"]
        self.assertTrue(sells)
        self.assertNotIn(2612, sells)

    def test_strong_counter_impulse(self):
        e, _ = self.cancelled()
        df = swing("low")
        df.iloc[-7, df.columns.get_loc("close")] = 2610.0   # güclü eniş
        self.assertEqual([s for s in self.rescan(e, df) if s["side"] == "BUY"], [])

    def test_off_by_default(self):
        self.assertFalse(bot.RE_ENTRY)
        e, _ = self.cancelled(on=None)
        self.assertEqual(self.rescan(e, swing("high")), [])
        self.assertTrue(any("YENİ BAZAR ANALİZİ" in o["text"] for o in e.st["outbox"]))


if __name__ == "__main__":
    unittest.main()
