"""Üç giriş qaydasını eyni tarixi məlumatda müqayisə edir. state.json-a toxunmur, siqnal göndərmir."""
import logging
import os
from unittest import mock

import pandas as pd

import bot

COST = 0.6   # spread, $ (bir əməliyyat)


class Current(bot.Engine):
    name = "A) indiki qayda"


class Soft(bot.Engine):
    name = "B) yumşaq M5 təsdiqi"

    def _wait_step(self, sig, ts, c, tol):
        with mock.patch.multiple(bot, MAX_ENTRY_DRIFT=6.0, MIN_RR1=0.5, MIN_RR2=1.0):
            super()._wait_step(sig, ts, c, tol)


class Touch(bot.Engine):
    name = "C) təsdiqsiz, səviyyədən giriş"

    def _wait_step(self, sig, ts, c, tol):
        buy = sig["side"] == "BUY"
        level = sig["level"]
        if not (c["low"] <= level if buy else c["high"] >= level):
            return
        sig.update(touched=True, entry_px=level, status="ACTIVE", act_ts=str(ts + pd.Timedelta(minutes=5)))
        if c["low"] <= sig["sl"] if buy else c["high"] >= sig["sl"]:      # eyni şamda SL: zərər sayılır
            self._set(sig, "SL_HIT", "SL")
            self._cool_add(sig["side"], level)


def fetch(pages):
    df = bot.from_twelve()
    for _ in range(pages - 1):
        older = bot.from_twelve(end_date=str(df.index[0]))
        df = pd.concat([older, df])
        df = df[~df.index.duplicated(keep="last")].sort_index()
    return df.iloc[:-1]


def summary(name, signals):
    entered = [s for s in signals if s.get("entry_px") is not None]
    results = []
    for s in entered:
        r = bot.signal_r(s, COST)
        if r is None:
            r = bot.signal_partial_r(s, COST)
        if r is not None:
            results.append(r)
    tp = sum(any(h[0] in ("TP1_HIT", "TP2_HIT") for h in s["hist"]) for s in entered)
    sl = sum(s["status"] == "SL_HIT" for s in entered)
    return (f"{name}\nsiqnal {len(signals)} | girən {len(entered)} | TP {tp} | SL {sl}\n"
            f"cəm {sum(results):+.1f}R" + (f" | orta {sum(results) / len(results):+.2f}R" if results else ""))


def compare(df, step=3, warmup=1600):
    engines = [cls(bot.new_state()) for cls in (Current, Soft, Touch)]
    cache = {}
    real_analyze, real_context = bot.analyze, bot.asof_context

    def analyze(sub):                       # üç variant eyni analizi paylaşır
        key = ("a", sub.index[-1])
        if key not in cache:
            cache.clear()
            cache[key] = real_analyze(sub)
        return cache[key]

    contexts = {}

    def context(sub, bar):
        if bar not in contexts:
            contexts[bar] = real_context(sub, bar)
        return contexts[bar]

    with mock.patch.multiple(bot, analyze=analyze, asof_context=context, level_touches=lambda *a: 0):
        for n, i in enumerate(range(warmup, len(df), step)):
            sub = df.iloc[max(0, i - 2999):i + 1]
            if bot.weekend(sub.index[-1]):
                continue
            for e in engines:
                try:
                    e.step(sub, sub.index[-1] + pd.Timedelta(minutes=5))
                except bot.DataError:
                    pass
                e.st["sent_keys"] = [o["key"] for o in e.st["outbox"]] + e.st["sent_keys"][:200]
                e.st["outbox"] = []
            if n % 500 == 0:
                print(f"{i}/{len(df)}", flush=True)
    head = f"📊 SINAQ {df.index[warmup]:%d.%m.%Y} – {df.index[-1]:%d.%m.%Y}"
    return "\n\n".join([head] + [summary(e.name, e.st["signals"]) for e in engines]
                       + ["R = bir əməliyyatın riski. Keçmiş nəticə gələcəyə zəmanət deyil."])


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    text = compare(fetch(int(os.environ.get("PAGES") or 3)))
    print(text)
    bot.tg_send(text)
