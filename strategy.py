"""Ortaq məntiq: həm backtest, həm canlı bot bunu istifadə edir."""
import os
import numpy as np
import pandas as pd

BAR = pd.Timedelta("5min")
SETUPS = ["structure", "sweep", "retest", "momentum"]
FILTERS = ["none", "H1", "H1+M15"]
VARIANTS = [{"setup": s, "filter": f, "rr": r} for s in SETUPS for f in FILTERS for r in (2.0, 3.0)]
MAX_HOLD, CHASE, MIN_RISK_USD = 48, 0.3, 2.0


def costs(mult=1.0):
    return {"spread": float(os.getenv("SPREAD") or 0.30) * mult,
            "slip": float(os.getenv("SLIPPAGE") or 0.10) * mult,
            "comm": float(os.getenv("COMMISSION") or 0.07) * mult, "mult": mult}


def clean(df):
    """UTC indeks (şamın açılışı); dublikat, həftəsonu və xarab şamları sil."""
    df = df[[x for x in ("open", "high", "low", "close", "spread") if x in df]].astype(float).sort_index()
    df = df[~df.index.duplicated(keep="last")].dropna()
    d, h = df.index.dayofweek, df.index.hour
    closed_market = (d == 5) | ((d == 6) & (h < 22)) | ((d == 4) & (h >= 22))
    flat = df.high == df.low
    valid = (df.low > 0) & (df.high >= df[["open", "close"]].max(axis=1)) & \
            (df.low <= df[["open", "close"]].min(axis=1))
    return df[~closed_market & ~flat & valid]


def _higher(df, rule):
    """Üst taymfreym; hər sətir yalnız BAĞLANDIĞI vaxtdan görünür."""
    x = df.resample(rule).agg({"open": "first", "high": "max", "low": "min", "close": "last"}).dropna()
    e20, e50 = x.close.ewm(span=20, adjust=False).mean(), x.close.ewm(span=50, adjust=False).mean()
    x["trend"] = np.where((e20 > e50) & (x.close > e50), 1, np.where((e20 < e50) & (x.close < e50), -1, 0))
    x.iloc[:50, x.columns.get_loc("trend")] = 0
    for col, roll in (("high", "max"), ("low", "min")):
        # 5 şamlıq fraktal: yalnız 2 şam sonra təsdiqlənir (repaint yoxdur)
        piv = x[col].where(x[col] == getattr(x[col].rolling(5, center=True), roll)()).shift(2)
        s = piv.dropna()
        x[f"{col}_last"] = s.reindex(x.index).ffill()
        x[f"{col}_prev"] = s.shift(1).reindex(x.index).ffill()
    up = (x.high_last > x.high_prev) & (x.low_last > x.low_prev)
    down = (x.high_last < x.high_prev) & (x.low_last < x.low_prev)
    x["structure"] = np.where(up, 1, np.where(down, -1, 0))
    x.index = x.index + pd.Timedelta(rule)
    return x[["trend", "structure"]]


def features(df):
    f = df.copy()
    pc = f.close.shift()
    tr = pd.concat([f.high - f.low, (f.high - pc).abs(), (f.low - pc).abs()], axis=1).max(axis=1)
    f["atr"], f["atr100"] = tr.rolling(14).mean(), tr.rolling(100).mean()
    f["ema20"] = f.close.ewm(span=20, adjust=False).mean()
    close_time = f.index + BAR
    for rule, name in (("15min", "m15"), ("1h", "h1")):
        h = _higher(df, rule).reindex(close_time, method="ffill")
        f[f"{name}_trend"] = h.trend.fillna(0).values
        f[f"{name}_struct"] = h.structure.fillna(0).values
    day = f.index.normalize()
    daily = f.groupby(day).agg(high=("high", "max"), low=("low", "min")).shift(1)
    asia_bars = f[f.index.hour < 7]
    asia = asia_bars.groupby(asia_bars.index.normalize()).agg(high=("high", "max"), low=("low", "min"))
    for name, table in (("pd", daily), ("asia", asia)):
        t = table.reindex(day)
        f[f"{name}_high"], f[f"{name}_low"] = t.high.values, t.low.values
    gap = f.index.to_series().diff() > BAR
    f["gap_ok"] = gap.astype(int).rolling(12, min_periods=12).sum().eq(0)
    return f


def signals(f, v):
    """+1 BUY, -1 SELL, 0 WAIT; və hər siqnal üçün SL."""
    out, stop = pd.Series(0, index=f.index), pd.Series(np.nan, index=f.index)
    rng = (f.high - f.low).replace(0, np.nan)
    session = (f.index.hour >= 7) & (f.index.hour < 17)
    for d in (1, -1):
        # "fav" = siqnal istiqamətində uc, "adv" = əks uc; SELL üçün güzgü
        c, o = f.close * d, f.open * d
        fav = f.high if d == 1 else -f.low
        adv = f.low if d == 1 else -f.high
        side = "high" if d == 1 else "low"
        opp = "low" if d == 1 else "high"
        if v["setup"] == "structure":
            cond = (f.m15_struct == d) & (c > fav.shift().rolling(6).max()) & \
                   ((adv - f.ema20 * d).rolling(6).min() <= 0)
        elif v["setup"] == "sweep":
            cond = False
            for lvl in (f[f"pd_{opp}"] * d, f[f"asia_{opp}"] * d):
                cond = cond | ((adv < lvl) & (c > lvl) & (c > o))
        elif v["setup"] == "retest":
            lvl = f[f"asia_{side}"] * d
            broke = sum(((c.shift(k) > lvl).astype(int) for k in range(1, 13))) > 0
            cond = broke & (adv <= lvl + 0.2 * f.atr) & (c > lvl) & (c > o)
        else:
            cond = ((c - o) > f.atr) & ((c - adv) / rng >= 0.75) & \
                   (c > fav.shift().rolling(12).max()) & (f.atr > f.atr100)
        sl = adv.rolling(3).min() - 0.2 * f.atr
        risk = c - sl
        cond = cond & session & f.gap_ok & (risk >= np.maximum(0.5 * f.atr, MIN_RISK_USD)) & (risk <= 3 * f.atr)
        if v["filter"] != "none":
            cond = cond & (f.h1_trend == d)
        if v["filter"] == "H1+M15":
            cond = cond & (f.m15_trend == d)
        out[cond] = d
        stop[cond] = (sl * d)[cond]
    return out, stop


def make_plan(f, i, side, sl, rr):
    """Siqnal anında elan olunan səviyyələr (dəyişmir)."""
    c = costs()
    close, atr = float(f.close.iat[i]), float(f.atr.iat[i])
    spread = max(c["spread"], float(f.spread.iat[i])) if "spread" in f else c["spread"]
    entry = close + side * (spread / 2 + c["slip"])
    risk = abs(entry - sl)
    return {"side": int(side), "time": f.index[i].isoformat(), "close": close, "atr": atr,
            "entry": entry, "limit": entry + side * CHASE * atr, "sl": float(sl),
            "tp1": entry + side * risk, "tp2": entry + side * rr * risk, "rr": rr}


def arrays(df):
    spread = df.spread.values if "spread" in df else np.zeros(len(df))
    return df.index, df.open.values, df.high.values, df.low.values, df.close.values, spread


def simulate(a, i, p, c):
    """i = siqnal şamı. status: skipped / open / closed. Konservativ icra."""
    idx, o, h, l, cl, sp = a
    d, j = p["side"], i + 1
    if j >= len(idx):
        return {"status": "open", "tp1_hit": False}
    # tarixi spread (varsa), lakin SPREAD minimumundan az deyil
    halves = np.maximum(c["spread"], sp[j:j + MAX_HOLD + 1] * c.get("mult", 1.0)) / 2
    half = halves[0]
    entry = o[j] + d * (half + c["slip"])
    if idx[j] - idx[i] != BAR or d * (entry - p["limit"]) > 1e-9 or d * (o[j] - d * half - p["sl"]) <= 0 \
            or d * (p["tp1"] - entry) <= 0:
        return {"status": "skipped", "exit_i": i}
    risk = d * (entry - p["sl"])
    stop, tp1_hit, pnl, left = p["sl"], False, 0.0, 1.0

    def done(k, price, reason):
        total = pnl + left * d * (price - entry) - c["comm"]
        return {"status": "closed", "exit_i": k, "exit_time": idx[k].isoformat(), "entry": float(entry),
                "exit": float(price), "r": float(total / risk), "reason": reason, "tp1_hit": tp1_hit}

    for k in range(j, len(idx)):
        half = halves[min(k - j, len(halves) - 1)]
        adv = (l[k] if d == 1 else h[k]) - d * half   # çıxış tərəfinin qiyməti
        fav = (h[k] if d == 1 else l[k]) - d * half
        if d * (adv - stop) <= 0:
            opening = o[k] - d * half
            price = (opening if d * (opening - stop) < 0 else stop) - d * c["slip"]
            return done(k, price, "BE" if tp1_hit else "SL")
        if not tp1_hit and d * (fav - p["tp1"]) >= 0:
            pnl, left, tp1_hit = 0.5 * d * (p["tp1"] - entry), 0.5, True
            stop = entry   # növbəti şamdan qüvvədədir
            if d * (fav - p["tp2"]) >= 0:
                return done(k, p["tp2"], "TP2")
        elif tp1_hit and d * (fav - p["tp2"]) >= 0:
            return done(k, p["tp2"], "TP2")
        if k - j + 1 >= MAX_HOLD or idx[k] - idx[j] >= BAR * MAX_HOLD:
            return done(k, cl[k] - d * (half + c["slip"]), "TIME")
    return {"status": "open", "tp1_hit": tp1_hit, "entry": float(entry)}


def backtest(f, v, c=None):
    c = c or costs()
    sig, stop = signals(f, v)
    a, s, st = arrays(f), sig.values, stop.values
    trades, busy = [], -1
    for i in np.flatnonzero(s):
        if i <= busy:
            continue
        res = simulate(a, i, make_plan(f, i, s[i], st[i], v["rr"]), c)
        if res["status"] == "closed":
            trades.append({"time": f.index[i], "side": int(s[i]), "r": res["r"], "reason": res["reason"]})
            busy = res["exit_i"]
    return pd.DataFrame(trades, columns=["time", "side", "r", "reason"])


def metrics(t):
    n = len(t)
    if not n:
        return {"trades": 0, "win_rate": 0.0, "pf": 0.0, "net_r": 0.0, "avg_r": 0.0, "max_dd_r": 0.0}
    r = t.r.values.astype(float)
    gain, loss = r[r > 0].sum(), -r[r < 0].sum()
    eq = np.concatenate([[0], r.cumsum()])
    return {"trades": n, "win_rate": float((r > 0).mean() * 100),
            "pf": float(gain / loss) if loss else (99.0 if gain else 0.0),
            "net_r": float(r.sum()), "avg_r": float(r.mean()),
            "max_dd_r": float((np.maximum.accumulate(eq) - eq).max())}
