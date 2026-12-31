"""A (indiki qayda) və yeni mexanizmi eyni tarixi məlumatda müqayisə edir. state.json-a toxunmur, siqnal göndərmir."""
import logging
import os
from unittest import mock

import pandas as pd

import bot

COSTS = (0.6, 1.2)   # $: spread; spread + sürüşmə


class Current(bot.Engine):
    name = "A) indiki qayda"
    re_entry = False


class New(bot.Engine):
    name = "B) yeni: ləğvdən sonra yenidən giriş"
    re_entry = True


def fetch(pages):
    df = bot.from_twelve()
    for _ in range(pages - 1):
        older = bot.from_twelve(end_date=str(df.index[0]))
        df = pd.concat([older, df])
        df = df[~df.index.duplicated(keep="last")].sort_index()
    return df.iloc[:-1]


def metrics(signals, cost):
    entered = sorted((s for s in signals if s.get("entry_px") is not None), key=lambda s: s.get("end_ts") or "9999")
    results = []
    for s in entered:
        r = bot.signal_r(s, cost)
        if r is None:
            r = bot.signal_partial_r(s, cost)
        if r is not None:
            results.append(r)
    equity = peak = drawdown = 0.0
    for r in results:
        equity += r
        peak = max(peak, equity)
        drawdown = max(drawdown, peak - equity)
    gain = sum(r for r in results if r > 0)
    loss = -sum(r for r in results if r < 0)
    return {"signals": len(signals), "entered": len(entered), "no_result": len(entered) - len(results),
            "tp": sum(any(h[0] in ("TP1_HIT", "TP2_HIT") for h in s["hist"]) for s in entered),
            "sl": sum(s["status"] == "SL_HIT" for s in entered),
            "cancelled": sum(s["status"] == "CANCELLED" for s in signals),
            "new": sum(s.get("src") == "M5" for s in signals),
            "total": equity, "avg": equity / len(results) if results else 0.0,
            "pf": gain / loss if loss else None, "dd": drawdown}


def summary(name, signals):
    lines = [name]
    for cost in COSTS:
        m = metrics(signals, cost)
        if cost == COSTS[0]:
            lines.append(f"siqnal {m['signals']} | girən {m['entered']} | TP {m['tp']} | SL {m['sl']}")
            lines.append(f"ləğv {m['cancelled']} | yeni M5 planı {m['new']} | nəticəsiz {m['no_result']}")
        pf = "—" if m["pf"] is None else f"{m['pf']:.2f}"
        lines.append(f"xərc {cost}$: cəm {m['total']:+.1f}R | orta {m['avg']:+.2f}R | PF {pf} | maks. düşüş {m['dd']:.1f}R")
    return "\n".join(lines)


def compare(df, step=3, warmup=1600):
    engines = [cls(bot.new_state()) for cls in (Current, New)]
    cache = {}
    real_analyze, real_context = bot.analyze, bot.asof_context

    def analyze(sub):                       # variantlar eyni analizi paylaşır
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
