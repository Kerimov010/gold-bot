"""Araşdırma: məlumat -> train -> validation -> tək OOS -> hesabat + approved.json"""
import glob
import hashlib
import json
import os
import sys
from datetime import datetime, timezone

import numpy as np
import pandas as pd

import strategy as S

PERIODS = {"train": ("2023-01-01", "2025-01-01"), "validation": ("2025-01-01", "2026-01-01"),
           "oos": ("2026-01-01", "2027-01-01")}
MIN_BARS_PER_MONTH = 4500


def read_mt5(path):
    """MT5 'History Center' ixracı. Qiymətlər BID, vaxt broker serverinin vaxtıdır."""
    tz = os.getenv("BROKER_TZ")
    if not tz:
        raise SystemExit("MT5 faylı üçün BROKER_TZ lazımdır (məs. Europe/Athens).")
    df = pd.read_csv(path, sep="\t")
    df.columns = [x.strip("<>").lower() for x in df.columns]
    t = pd.to_datetime(df["date"] + " " + df["time"], format="%Y.%m.%d %H:%M:%S")
    df.index = pd.DatetimeIndex(t).tz_localize(tz, ambiguous="NaT", nonexistent="NaT").tz_convert("UTC")
    df["spread"] = df["spread"] * float(os.getenv("MT5_POINT") or 0.01)
    for col in ("open", "high", "low", "close"):
        df[col] = df[col] + df["spread"] / 2   # bid -> mid
    return df[df.index.notna()][["open", "high", "low", "close", "spread"]]


def read_duka(folder):
    """dukascopy-node CSV: ayrıca bid və ask faylları -> mid + real spread."""
    sides = {}
    for side in ("bid", "ask"):
        files = glob.glob(f"{folder}/*-{side}-*.csv")
        if len(files) != 1:
            raise SystemExit(f"Real məlumat yoxdur: {folder} içində bir {side} faylı olmalıdır. Nəticə verilmir.")
        df = pd.read_csv(files[0])
        df.index = pd.to_datetime(df.pop("timestamp"), unit="ms", utc=True)
        sides[side] = df[["open", "high", "low", "close"]][~df.index.duplicated()]
    bid, ask = sides["bid"].align(sides["ask"], join="inner")
    mid = (bid + ask) / 2
    mid["spread"] = (ask.close - bid.close).clip(lower=0)
    return mid


def load():
    """Yalnız iki real mənbə qəbul edilir."""
    if os.path.exists("data/broker_m5.csv"):
        raw, source, files = read_mt5("data/broker_m5.csv"), "broker-mt5", ["data/broker_m5.csv"]
    else:
        raw, source = read_duka("data/duka"), "dukascopy"
        files = sorted(glob.glob("data/duka/*.csv"))
    hashes = [f"{os.path.basename(p)} sha256={hashlib.sha256(open(p, 'rb').read()).hexdigest()[:16]}"
              for p in files]
    return S.clean(raw), source, raw, hashes


def quality(raw, df):
    gaps = df.index.to_series().diff()
    hole = gaps[(gaps > pd.Timedelta("75min")) & (gaps < pd.Timedelta("40h"))]
    days = pd.bdate_range(df.index.min(), df.index.max(), tz="UTC")
    missing = days.difference(df.index.normalize().unique())
    return ["## Məlumatın keyfiyyəti",
            f"- Xam sətir: {len(raw)}; istifadə olunan: {len(df)}; dublikat vaxt: {int(raw.index.duplicated().sum())}",
            f"- 75 dəqiqədən uzun iş günü boşluğu: {len(hole)}; məlumatsız iş günü (bayramlar daxil): {len(missing)}",
            f"- Tarixi spread (USD): median {df.spread.median():.2f}, 95% {df.spread.quantile(0.95):.2f}"]


def coverage(df):
    """Hər ay dolu olmalıdır, əks halda hökm verilmir."""
    problems = []
    for name, (a, b) in PERIODS.items():
        for m in pd.date_range(a, b, freq="MS", inclusive="left", tz="UTC"):
            have = int(((df.index >= m) & (df.index < m + pd.offsets.MonthBegin(1))).sum())
            if have < MIN_BARS_PER_MONTH:
                problems.append(f"{name} {m:%Y-%m}: {have} şam (ən azı {MIN_BARS_PER_MONTH})")
    return problems


def cut(t, name):
    a, b = (pd.Timestamp(x, tz="UTC") for x in PERIODS[name])
    return t[(t.time >= a) & (t.time < b)] if len(t) else t


def boot_low(t, n=2000):
    """Gün bloklu bootstrap: orta R-in aşağı 5% sərhədi."""
    if not len(t):
        return 0.0
    g = t.groupby(t.time.dt.date).r.agg(["sum", "count"]).values
    rng = np.random.default_rng(7)
    pick = rng.integers(0, len(g), (n, len(g)))
    return float(np.quantile(g[pick, 0].sum(1) / g[pick, 1].sum(1), 0.05))


def passes(m, trades, pf, avg):
    return m["trades"] >= trades and m["pf"] >= pf and m["avg_r"] > avg


def row(label, m):
    return (f"| {label} | {m['trades']} | {m['win_rate']:.1f}% | {m['pf']:.2f} | {m['net_r']:.1f} "
            f"| {m['avg_r']:.3f} | {m['max_dd_r']:.1f} |")


HEAD = "| Variant | Sayı | Win rate | PF | Net R | Orta R | Maks DD (R) |\n|---|---|---|---|---|---|---|"


def research(f):
    lines, candidates = ["## Train və Validation (bütün variantlar)", HEAD], []
    for v in S.VARIANTS:
        t = S.backtest(f, v)
        name = f"{v['setup']} / {v['filter']} / {v['rr']:.0f}R"
        tr, va = S.metrics(cut(t, "train")), S.metrics(cut(t, "validation"))
        lines += [row(name + " [train]", tr), row(name + " [val]", va)]
        if passes(tr, 150, 1.15, 0.05) and passes(va, 60, 1.10, 0):
            candidates.append((va["avg_r"], name, v, t))
    verdict = {"status": "REJECTED", "variant": None}
    passed = bool(candidates)
    if not passed:   # OOS yalnız məlumat üçün; APPROVED mümkün deyil
        for v in S.VARIANTS:
            t = S.backtest(f, v)
            va = S.metrics(cut(t, "validation"))
            if va["trades"] >= 60:
                candidates.append((va["avg_r"], f"{v['setup']} / {v['filter']} / {v['rr']:.0f}R", v, t))
        if not candidates:
            return lines + ["", "## HÖKM: REJECTED (validation-da kifayət qədər əməliyyat yoxdur)"], verdict
        lines += ["", "**Heç bir variant train+validation şərtlərini keçmədi.** Aşağıdakı OOS yalnız məlumat üçündür."]
    _, name, v, t = max(candidates, key=lambda x: x[0])
    test = cut(t, "oos")
    m, low = S.metrics(test), boot_low(test)
    stress = S.metrics(cut(S.backtest(f, v, S.costs(1.5)), "oos"))
    checks = {"≥60 əməliyyat": m["trades"] >= 60, "PF≥1.10": m["pf"] >= 1.10, "orta R>0": m["avg_r"] > 0,
              "bootstrap 5%>0": low > 0, "DD≤20R": m["max_dd_r"] <= 20, "1.5x xərcdə orta R>0": stress["avg_r"] > 0}
    ok = passed and all(checks.values())
    lines += ["", f"## Seçilən variant: {name}", "### Out-of-sample 2026", HEAD, row("OOS", m),
              row("OOS, 1.5x xərc", stress), row("OOS BUY", S.metrics(test[test.side == 1])),
              row("OOS SELL", S.metrics(test[test.side == -1])), "",
              f"Orta R, bootstrap aşağı 5%: {low:.3f}", "",
              *[f"- {'✅' if val else '❌'} {key}" for key, val in checks.items()], "",
              f"## HÖKM: {'APPROVED (yalnız demo üçün)' if ok else 'REJECTED'}"]
    verdict = {"status": "APPROVED" if ok else "REJECTED", "variant": v,
               "oos": {k: round(x, 4) for k, x in m.items()}}
    with open("oos_log.txt", "a") as fh:
        fh.write(f"{datetime.now(timezone.utc).isoformat()} {name} {verdict['status']} {m}\n")
    return lines, verdict


def main():
    df, source, raw, hashes = load()
    c = S.costs()
    head = ["# Backtest hesabatı",
            f"Yaradılıb: {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC. Mənbə: {source}.",
            f"Tarix aralığı: {df.index.min()} — {df.index.max()}.", *[f"- Fayl: {h}" for h in hashes], *quality(raw, df),
            f"Xərclər (USD/unsiya): spread = tarixi, minimum {c['spread']}, slippage {c['slip']}, komissiya {c['comm']}.", ""]
    problems = coverage(df)
    if problems:
        lines, verdict = ["## HÖKM: MƏLUMAT KİFAYƏT DEYİL", *[f"- {p}" for p in problems]], \
            {"status": "NO_DATA", "variant": None}
    else:
        lines, verdict = research(S.features(df))
    verdict["source"] = source
    text = "\n".join(head + lines) + "\n\nKeçmiş nəticələr gələcək qazanca zəmanət vermir.\n"
    with open("BACKTEST_REPORT.md", "w", encoding="utf-8") as fh:
        fh.write(text)
    with open("approved.json", "w") as fh:
        json.dump(verdict, fh, indent=2)
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
