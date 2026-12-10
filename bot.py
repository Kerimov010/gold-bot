"""
GOLD ZONA BOTU — yalnız BUY / SELL zonaları, SL, TP1, TP2 göndərir.
Giriş əmri, AL/GÖZLƏ/KEÇ, xəbər, hesabat YOXDUR. Brokerdə avtomatik əməliyyat YOXDUR.
Tokenlər: .env və ya mühit dəyişənləri (TG_TOKEN, TG_CHAT_ID, TD_API_KEY).
Könüllü: ZONE_MIN_STRENGTH (3), ZONE_MAX_PER_SIDE (2), ZONE_NEAR (25), ZONE_CANCEL_MSG=0 (ləğv mesajını söndür), SL_MAX.
CHECK=1 məlumat yoxlaması | LOOP=1 fasiləsiz rejim.
"""
import io
import json
import os
import shutil
import time
import requests
import pandas as pd
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle


def _load_env(path=".env"):
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    except FileNotFoundError:
        pass


_load_env()
TG_TOKEN = os.environ.get("TG_TOKEN", "")
TG_CHAT = os.environ.get("TG_CHAT_ID", "")
TD_KEY = os.environ.get("TD_API_KEY", "")
BOT_VERSION = "zones-only-2026-12-09"

SL, TP1, TP2 = 9.0, 7.0, 15.0
SL_ATR_MULT = 1.5
SL_MIN = 6.0
SL_MAX = float(os.environ.get("SL_MAX", "8.0"))
CLUSTER = 4.0
LEVEL_BUFFER = 0.5
STATE_FILE = os.environ.get("STATE_FILE", "state.json")

ZONE_NEAR = float(os.environ.get("ZONE_NEAR", "25"))
ZONE_CAP_STRENGTH = 5
ZONE_MIN_STRENGTH = int(os.environ.get("ZONE_MIN_STRENGTH", "3"))
ZONE_MAX_PER_SIDE = int(os.environ.get("ZONE_MAX_PER_SIDE", "2"))
ZSL_MIN = 5.0
ZONE_EXPIRE_HOURS = 8
ZONE_RUNAWAY = 35.0
ZONE_REPEAT_MIN = 120
ZONE_SAME_DIST = 3.0
ZONE_CANCEL_MSG = os.environ.get("ZONE_CANCEL_MSG", "1") != "0"
MAX_DATA_AGE_MIN = 20

TF_NAMES = [(5, "M5", 1), (15, "M15", 2), (60, "H1", 3), (240, "H4", 4), (1440, "D1", 3)]
TF_SPANS = {5: (20, 50), 15: (20, 50), 60: (20, 50), 240: (20, 50), 1440: (5, 10)}
TF_THR = {5: 0.5, 15: 1.0, 60: 2.0, 240: 4.0, 1440: 8.0}
LEVEL_TFS = [(15, 5, 1), (60, 4, 2), (240, 3, 3), (1440, 2, 4)]
ARROW = {"BUY": "↑", "SELL": "↓", "NEUTRAL": "↔"}


class RateLimitError(RuntimeError):
    pass


_SENT = []
_TGFAIL = []


def closed_bars(df, minutes):
    rule = f"{minutes}min"
    bars = pd.DataFrame({
        "open": df["open"].resample(rule).first(), "high": df["high"].resample(rule).max(),
        "low": df["low"].resample(rule).min(), "close": df["close"].resample(rule).last(),
    }).dropna()
    last_start = df.index[-1]
    bucket_start = last_start.floor(rule)
    bucket_end = bucket_start + pd.Timedelta(minutes=minutes)
    if len(bars) and bars.index[-1] == bucket_start and last_start + pd.Timedelta(minutes=5) < bucket_end:
        bars = bars.iloc[:-1]
    return bars


def atr_abs(df, period=14):
    b = closed_bars(df, 15)
    if len(b) < period + 2:
        return None
    pc = b["close"].shift(1)
    tr = pd.concat([b["high"] - b["low"], (b["high"] - pc).abs(), (b["low"] - pc).abs()], axis=1).max(axis=1)
    v = tr.rolling(period).mean().iloc[-1]
    return float(v) if pd.notna(v) else None


def risk_dists(df):
    fixed = {"sl": SL, "tp1": TP1, "tp2": TP2}
    if os.environ.get("SL_MODE", "ATR").upper() == "FIXED":
        return fixed
    a = atr_abs(df)
    if not a:
        return fixed
    sl = min(max(round(SL_ATR_MULT * a, 1), SL_MIN), SL_MAX)
    k = sl / SL
    return {"sl": sl, "tp1": round(TP1 * k, 1), "tp2": round(TP2 * k, 1)}


def weekend(ts):
    wd = ts.weekday()
    return wd == 5 or (wd == 4 and ts.hour >= 21) or (wd == 6 and ts.hour < 22)


def _log_sent(kind, text):
    try:
        _SENT.append({"ts": pd.Timestamp.now(tz="UTC").strftime("%Y-%m-%d %H:%M:%S"), "kind": kind, "text": str(text)[:600]})
    except Exception:
        pass


def _retry(fn, tries=3):
    last = None
    for k in range(tries):
        try:
            return fn()
        except Exception as e:
            last = e
            print(f"Telegram xətası ({k + 1}/{tries}):", e)
            time.sleep(2 * (k + 1))
    raise last


def tf_trend(df, minutes):
    b = closed_bars(df, minutes)
    fast, slow = TF_SPANS[minutes]
    if len(b) < slow + 5:
        return "NEUTRAL"
    close = b["close"]
    gap = close.ewm(span=fast).mean().iloc[-1] - close.ewm(span=slow).mean().iloc[-1]
    if gap > TF_THR[minutes]:
        return "BUY"
    if gap < -TF_THR[minutes]:
        return "SELL"
    return "NEUTRAL"


def collect_points(df):
    pts = []
    for minutes, n, w in LEVEL_TFS:
        b = closed_bars(df, minutes)
        if len(b) < 2 * n + 3:
            continue
        for kind in ("high", "low"):
            ser = b[kind]
            roll = ser.rolling(2 * n + 1, center=True)
            ref = roll.max() if kind == "high" else roll.min()
            for ts, v in ser[ser == ref].dropna().items():
                pts.append((float(v), w, kind, minutes, ts))
    return pts


def day_levels(df):
    out = []
    today = df.index[-1].floor("1D")
    cnt = df.groupby(df.index.floor("1D")).size()
    prev_days = [d for d in cnt.index if d < today and cnt[d] >= 100]
    if prev_days:
        d = df[df.index.floor("1D") == prev_days[-1]]
        out.append((float(d["high"].max()), 3, "high", 1440, d["high"].idxmax()))
        out.append((float(d["low"].min()), 3, "low", 1440, d["low"].idxmin()))
    asia = df[(df.index >= today) & (df.index < today + pd.Timedelta(hours=7))]
    if len(asia) >= 12:
        out.append((float(asia["high"].max()), 2, "high", 60, asia["high"].idxmax()))
        out.append((float(asia["low"].min()), 2, "low", 60, asia["low"].idxmin()))
    return out


def cluster_levels(pts, gap=CLUSTER):
    pts = sorted(pts, key=lambda x: x[0])
    out, grp = [], []

    def flush(g):
        if g:
            best = {}
            for x in g:
                best[x[3]] = max(best.get(x[3], 0), x[1])
            out.append({"price": sum(x[0] for x in g) / len(g), "weight": sum(x[1] for x in g),
                        "strength": sum(best.values()) + min(len(g) - 1, 3), "n": len(g),
                        "last_ts": max(x[4] for x in g)})

    for p in pts:
        if grp and p[0] - grp[0][0] > gap:
            flush(grp)
            grp = []
        grp.append(p)
    flush(grp)
    return out


def liquidity_pools(pts, gap=2.5):
    res = {"high": [], "low": []}
    for kind in ("high", "low"):
        ps = sorted((p for p in pts if p[2] == kind and p[3] in (15, 60)), key=lambda x: x[0])
        grp = []
        for p in ps + [None]:
            if p is not None and (not grp or p[0] - grp[0][0] <= gap):
                grp.append(p)
                continue
            if len(grp) >= 2:
                res[kind].append(sum(x[0] for x in grp) / len(grp))
            grp = [p] if p is not None else []
    return res


def detect_sweep(df, levels, pools):
    cands = [l["price"] for l in levels if l["weight"] >= 3] + pools["high"] + pools["low"]
    for k in range(1, 7):
        c = df.iloc[-k]
        for L in cands:
            if c.high > L + 0.5 and c.close < L:
                return f"{df.index[-k].strftime('%H:%M')} UTC: {L:.1f} zirvə likvidliyi süpürüldü (aşağı işarə)"
            if c.low < L - 0.5 and c.close > L:
                return f"{df.index[-k].strftime('%H:%M')} UTC: {L:.1f} dib likvidliyi süpürüldü (yuxarı işarə)"
    return None


def level_touches(df, price, since):
    seg = df[df.index > since + pd.Timedelta(minutes=60)]
    if seg.empty:
        return 0
    hit = ((seg["low"] <= price + 0.5) & (seg["high"] >= price - 0.5)).values
    return int((hit[1:] & ~hit[:-1]).sum()) + (1 if hit[0] else 0)


def zone_map(price, levels, score):
    cands = ([l for l in levels if l["strength"] >= 5 and abs(l["price"] - price) <= 30]
             or [l for l in levels if l["strength"] >= 3 and abs(l["price"] - price) <= 30])
    if not cands:
        return {"bias": "NEUTRAL", "qn": None}
    qn = max(cands, key=lambda l: (l["strength"], -abs(l["price"] - price)))
    q = qn["price"]
    bias = "BUY" if (price > q + 2 and score >= 1) else ("SELL" if (price < q - 2 and score <= -1) else "NEUTRAL")
    return {"bias": bias, "qn": qn}


def _gap(df, minutes):
    c = closed_bars(df, minutes)["close"]
    if len(c) < 55:
        return 0.0
    return float(c.ewm(span=20).mean().iloc[-1] - c.ewm(span=50).mean().iloc[-1])


def analyze(full):
    price = float(full["close"].iloc[-1])
    trends, score, total = {}, 0, 0
    for minutes, name, w in TF_NAMES:
        tr = tf_trend(full, minutes)
        trends[name] = tr
        total += w
        score += w if tr == "BUY" else (-w if tr == "SELL" else 0)

    pts = collect_points(full) + day_levels(full)
    levels = cluster_levels(pts)
    pools = liquidity_pools(pts)
    sup = sorted([l for l in levels if l["price"] < price - 0.5], key=lambda l: -l["price"])
    res = sorted([l for l in levels if l["price"] > price + 0.5], key=lambda l: l["price"])
    for l in levels:
        l["touches"] = level_touches(full, l["price"], l["last_ts"])
        l["fresh"] = l["touches"] == 0

    return {
        "price": price, "trends": trends, "score": score, "total": total,
        "direction": "BUY" if score >= 4 else ("SELL" if score <= -4 else "NEUTRAL"),
        "sup": sup, "res": res,
        "liq_above": min((p for p in pools["high"] if p > price), default=None),
        "liq_below": max((p for p in pools["low"] if p < price), default=None),
        "sweep": detect_sweep(full, levels, pools),
        "zmap": zone_map(price, levels, score), "risk": risk_dists(full), "levels": levels,
        "atr15": atr_abs(full), "m15_gap": _gap(full, 15),
    }


def trend_line(ana):
    return " | ".join(f"{k} {ARROW[v]}" for k, v in ana["trends"].items())


def levels_for(side, entry, risk):
    d = -1 if side == "SELL" else 1
    return entry - d * risk["sl"], entry + d * risk["tp1"], entry + d * risk["tp2"]


def make_chart_pro(df, ana, side=None, entry=None, zone=None, title="", count=120, risk=None, entry_label="Giriş"):
    d = df.iloc[-count:]
    n = len(d)
    allc = df["close"]
    e20 = allc.ewm(span=20).mean().iloc[-count:].values
    e50 = allc.ewm(span=50).mean().iloc[-count:].values
    bg = "#0d1117"
    fig, ax = plt.subplots(figsize=(10, 6.5), dpi=120)
    fig.patch.set_facecolor(bg)
    ax.set_facecolor(bg)
    for i, (_, r) in enumerate(d.iterrows()):
        col = "#26a69a" if r.close >= r.open else "#ef5350"
        ax.plot([i, i], [r.low, r.high], color=col, lw=1)
        ax.add_patch(Rectangle((i - 0.3, min(r.open, r.close)), 0.6, max(abs(r.close - r.open), 0.05), color=col))
    ax.plot(range(n), e20, color="#58a6ff", lw=1.3, label="EMA20")
    ax.plot(range(n), e50, color="#f0883e", lw=1.3, label="EMA50")

    ys = [float(d.low.min()), float(d.high.max())]
    trade = None
    if side and entry is not None:
        trade = levels_for(side, entry, risk or ana["risk"])
        ys += [trade[0], trade[2], entry]
    lo, hi = min(ys) - 4, max(ys) + 4
    lbl = dict(facecolor=bg, edgecolor="none", pad=1.0, alpha=0.75)

    qn = ana["zmap"]["qn"]
    if qn and lo <= qn["price"] <= hi:
        ax.hlines(qn["price"], 0, n - 1, colors="#f0b90b", linewidth=2.4, alpha=0.9)
        ax.text(n - 1, qn["price"], "QƏRAR NÖQTƏSİ " + format(qn["price"], ".1f"),
                color="#f0b90b", ha="right", va="bottom", fontsize=8.5, bbox=lbl)
    for lst, col, tag, va in ((ana["res"][:5], "#ff7b72", "R", "bottom"), (ana["sup"][:5], "#3fb950", "S", "top")):
        for l in lst:
            if lo <= l["price"] <= hi:
                ax.hlines(l["price"], 0, n - 1, colors=col, linestyles="--",
                          linewidth=0.7 + 0.2 * min(l["strength"], 8), alpha=0.85)
                ax.text(0.5, l["price"], f"{tag} {l['price']:.1f} ×{l['strength']}" + (" ★" if l.get("fresh") else ""),
                        color=col, va=va, fontsize=7.5, bbox=lbl)
    for key, arrow in (("liq_above", "↑"), ("liq_below", "↓")):
        v = ana.get(key)
        if v and lo <= v <= hi:
            ax.hlines(v, 0, n - 1, colors="#d2a8ff", linestyles=":", linewidth=1.3)
            ax.text(n - 1, v, f"LİK{arrow} {v:.1f}", color="#d2a8ff", ha="right", va="bottom", fontsize=7.5, bbox=lbl)
    if zone is not None and lo <= zone <= hi:
        ax.hlines(zone, 0, n - 1, colors="#f0b90b", linestyles="--", linewidth=1.0)

    if trade:
        sl, tp1, tp2 = trade
        ax.fill_between([n - 30, n + 12], sl, entry, color="#ff5252", alpha=0.15)
        ax.fill_between([n - 30, n + 12], entry, tp2, color="#00e676", alpha=0.12)
        for y, col, ls, txt in ((entry, "#58a6ff", "-", f"{entry_label} {entry:.2f}"), (sl, "#ff5252", "-", f"SL {sl:.2f}"),
                                (tp1, "#00e676", "-", f"TP1 {tp1:.2f}"), (tp2, "#00e676", "--", f"TP2 {tp2:.2f}")):
            ax.hlines(y, n - 30, n + 12, colors=col, linestyles=ls, linewidth=1.3)
            ax.text(n + 13, y, txt, color=col, va="center", fontsize=8.5)

    last = float(d["close"].iloc[-1])
    ax.hlines(last, 0, n + 12, colors="#8b949e", linestyles=":", linewidth=0.8)
    if not (trade and abs(last - entry) < 2.5):
        ax.text(n + 13, last, f"{last:.2f}", color="white", va="center", fontsize=8,
                bbox=dict(facecolor="#30363d", edgecolor="none", pad=1.5))
    ax.set_xlim(-1, n + 22)
    ax.set_ylim(lo, hi)
    xt = list(range(0, n, 12))
    ax.set_xticks(xt)
    ax.set_xticklabels([d.index[i].strftime("%d %H:%M") for i in xt], color="#8b949e", fontsize=8)
    ax.tick_params(colors="#8b949e")
    ax.grid(color="#21262d", linewidth=0.5)
    for sp in ax.spines.values():
        sp.set_color("#30363d")
    ax.set_title(f"XAUUSD M5 | {title} | {d.index[-1].strftime('%d.%m %H:%M')} UTC", color="white", fontsize=11)
    ax.text(0.01, 0.985, f"{trend_line(ana)}   →   {ana['direction']} ({ana['score']:+d}/{ana['total']})",
            transform=ax.transAxes, color="white", va="top", fontsize=8.5,
            bbox=dict(facecolor="#161b22", edgecolor="#30363d", pad=3))
    ax.legend(loc="upper left", bbox_to_anchor=(0.0, 0.925), facecolor=bg, edgecolor="#30363d", labelcolor="white", fontsize=8)
    buf = io.BytesIO()
    fig.savefig(buf, format="png", bbox_inches="tight", facecolor=fig.get_facecolor())
    plt.close(fig)
    buf.seek(0)
    return buf


def load_state():
    s = None
    for path in (STATE_FILE, STATE_FILE + ".bak"):
        try:
            with open(path, encoding="utf-8") as f:
                s = json.load(f)
            break
        except FileNotFoundError:
            continue
        except Exception as e:
            print("state oxunmadı:", path, repr(e)[:120])
    s = s or {}
    s.setdefault("next_id", 1)
    s.setdefault("open", [])
    s.setdefault("closed", [])
    return s


def save_state(s):
    s["closed"] = s["closed"][-500:]
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(s, f, ensure_ascii=False, indent=1)
    if os.path.exists(STATE_FILE):
        try:
            shutil.copyfile(STATE_FILE, STATE_FILE + ".bak")
        except Exception:
            pass
    os.replace(tmp, STATE_FILE)


def loop_forever():
    while True:
        try:
            main()
        except Exception as e:
            print("Dövrə xətası:", repr(e)[:300])
        now = pd.Timestamp.now(tz="UTC")
        nxt = now.floor("5min") + pd.Timedelta(minutes=5, seconds=20)
        time.sleep(max(15, (nxt - now).total_seconds()))


def from_twelve(end_date=None):
    params = {"symbol": "XAU/USD", "interval": "5min", "outputsize": 5000, "timezone": "UTC", "apikey": TD_KEY}
    if end_date:
        params["end_date"] = end_date
    j = requests.get("https://api.twelvedata.com/time_series", params=params, timeout=20).json()
    if "values" not in j:
        msg = str(j.get("message", j))[:200]
        if j.get("code") == 429 or "credits" in msg.lower() or "limit" in msg.lower():
            raise RateLimitError(msg)
        raise RuntimeError(msg)
    df = pd.DataFrame(j["values"])
    df["datetime"] = pd.to_datetime(df["datetime"])
    for c in ["open", "high", "low", "close"]:
        df[c] = df[c].astype(float)
    cols = ["datetime", "open", "high", "low", "close"]
    if "volume" in df.columns:
        df["volume"] = pd.to_numeric(df["volume"], errors="coerce")
        cols.append("volume")
    return df[cols].set_index("datetime").sort_index()


def validate_data(df, now):
    """Qaytarır (kritik, xəbərdarlıq) siyahıları."""
    crit, warn = [], []
    if not df.index.is_monotonic_increasing:
        crit.append("şamlar zaman sırasında deyil")
    if df.index.duplicated().any():
        crit.append("təkrarlanan şamlar var")
    if df[["open", "high", "low", "close"]].isna().any().any():
        crit.append("boş (NaN) qiymətlər var")
    bad = ((df["high"] < df["low"]) | (df["high"] < df[["open", "close"]].max(axis=1) - 1e-6)
           | (df["low"] > df[["open", "close"]].min(axis=1) + 1e-6)).sum()
    if bad:
        crit.append(f"{int(bad)} şamda OHLC məntiqi pozulub")
    last = float(df["close"].iloc[-1])
    if not (300 <= last <= 20000):
        crit.append(f"XAU/USD qiyməti qeyri-adidir ({last:.2f})")
    if (df.index.minute % 5 != 0).any():
        warn.append("bəzi M5 şamları 5 dəqiqəlik şəbəkəyə uyğun deyil")
    tail = df.iloc[-600:]
    gaps = tail.index.to_series().diff()
    n_gaps = sum(1 for ts, dd in gaps.items() if pd.notna(dd) and dd > pd.Timedelta(minutes=30) and not weekend(ts - dd))
    if n_gaps:
        warn.append(f"son 600 şamda {n_gaps} boşluq (30 dəq+) var")
    return crit, warn


def get_m5():
    if not TD_KEY:
        raise RuntimeError("TD_API_KEY yoxdur")
    df = from_twelve()
    if df.empty:
        raise RuntimeError("XAU/USD məlumatı boşdur")
    now = pd.Timestamp.now(tz="UTC").tz_localize(None)
    if df.index[-1] + pd.Timedelta(minutes=5) > now:      # hələ bağlanmamış şamı at
        df = df.iloc[:-1]
    if df.empty:
        raise RuntimeError("Bağlanmış M5 şamı yoxdur")
    crit, warn = validate_data(df, now)
    for w in warn:
        print("Məlumat xəbərdarlığı:", w)
    if crit:
        raise RuntimeError("Məlumat yoxlanışı uğursuz: " + "; ".join(crit))
    return df, now, "Twelve Data XAU/USD"


def data_check():
    """CHECK=1: məlumat və şam bağlanma vaxtlarını çap edir."""
    df, now, src = get_m5()
    print(f"Mənbə: {src} | şam sayı: {len(df)} | {df.index[0]} -> {df.index[-1]} | indi (UTC): {now:%Y-%m-%d %H:%M}")
    print(f"Son bağlanmış M5 şamı açılış {df.index[-1]}, bağlanış {df.index[-1] + pd.Timedelta(minutes=5)}")
    for m, name in ((15, "M15"), (60, "H1"), (240, "H4")):
        b = closed_bars(df, m)
        print(f"{name}: son bağlanmış şam açılış {b.index[-1]}, bağlanış {b.index[-1] + pd.Timedelta(minutes=m)}, close {b['close'].iloc[-1]:.2f}")
    crit, warn = validate_data(df, now)
    print("Kritik:", crit or "yoxdur", "| Xəbərdarlıq:", warn or "yoxdur")
    print("Qeyd: H1/H4 şamları UTC şəbəkəsində M5-dən yığılır; brokerin H4 şamları fərqli saatda başlaya bilər.")


def send(text):
    def go():
        r = requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
                          json={"chat_id": TG_CHAT, "text": text}, timeout=20)
        if not r.ok:
            raise RuntimeError("sendMessage: " + r.text[:200])
        _log_sent("text", text)
    try:
        _retry(go)
        return True
    except Exception as e:
        _TGFAIL.append({"ts": str(pd.Timestamp.now(tz="UTC")), "err": repr(e)[:200]})
        print("TELEGRAM GÖNDƏRİLMƏDİ:", repr(e)[:200])
        return False


def send_photo(buf, caption):
    def go():
        buf.seek(0)
        r = requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/sendPhoto",
                          data={"chat_id": TG_CHAT, "caption": caption[:1000]},
                          files={"photo": ("signal.png", buf, "image/png")}, timeout=30)
        if not r.ok:
            raise RuntimeError("sendPhoto: " + r.text[:200])
        _log_sent("photo", caption)
    try:
        _retry(go)
        return True
    except Exception as e:
        _TGFAIL.append({"ts": str(pd.Timestamp.now(tz="UTC")), "err": repr(e)[:200]})
        print("TELEGRAM ŞƏKİL GÖNDƏRİLMƏDİ:", repr(e)[:200])
        return False


# ---------------- ZONALAR (M15 istiqamət + M15 səviyyələri) ----------------
def zone_direction(ana):
    """M15 trendi əsasdır. M15 neytraldırsa H1 zəif istiqamət verir. Heç biri yoxdursa zona yoxdur."""
    tr = ana["trends"]
    if tr["M15"] in ("BUY", "SELL"):
        return tr["M15"], "M15"
    if tr["H1"] in ("BUY", "SELL"):
        return tr["H1"], "H1 (M15 neytral)"
    return None, ""


def zone_targets(ana, side, zlo, zhi):
    """SL zonanın xaricində; TP1/TP2 qarşıdakı real səviyyələrdə (TP2 həmişə >= 2R)."""
    a15 = ana.get("atr15") or 6.0
    buy = side == "BUY"
    mid = (zlo + zhi) / 2
    buf = max(2.0, 0.35 * a15)
    sl = (zlo - buf) if buy else (zhi + buf)
    R = max(abs(mid - sl), ZSL_MIN)
    sl = mid - R if buy else mid + R
    cands = sorted(abs(l["price"] - mid) - LEVEL_BUFFER for l in ana["levels"]
                   if l["strength"] >= 3 and ((l["price"] > zhi + 1.0) if buy else (l["price"] < zlo - 1.0)))
    d1 = next((c for c in cands if 1.0 * R <= c <= 2.5 * R), 1.0 * R)
    d2 = next((c for c in cands if max(2.0 * R, d1 + 0.8 * R) <= c <= 4.5 * R), max(2.0 * R, d1 + R))
    s = 1 if buy else -1
    return round(sl, 2), round(mid + s * d1, 2), round(mid + s * d2, 2), R


def build_zones(ana, direction):
    price = ana["price"]
    a15 = ana.get("atr15") or 6.0
    half = max(0.8, 0.25 * a15)
    out = []
    for lvl in ana["levels"]:
        if lvl["strength"] < ZONE_MIN_STRENGTH:
            continue
        z = float(lvl["price"])
        if direction == "BUY" and not z < price - 1.0:
            continue
        if direction == "SELL" and not z > price + 1.0:
            continue
        if abs(z - price) > ZONE_NEAR:
            continue
        zlo, zhi = z - half, z + half
        sl, tp1, tp2, R = zone_targets(ana, direction, zlo, zhi)
        out.append({"side": direction, "lo": round(zlo, 2), "hi": round(zhi, 2), "price": round(z, 2),
                    "sl": sl, "tp1": tp1, "tp2": tp2, "R": round(R, 2), "strength": int(lvl["strength"]),
                    "fresh": bool(lvl.get("fresh"))})
    out.sort(key=lambda z: abs(z["price"] - price))
    return out[:ZONE_MAX_PER_SIDE]


def fmt_zone(zn, ana, price, why):
    tr = ana["trends"]
    buy = zn["side"] == "BUY"
    txt = f"{'🟢' if buy else '🔴'} {zn['side']} ZONE {zn['lo']:.2f} – {zn['hi']:.2f}\n"
    txt += f"SL {zn['sl']:.2f} | TP1 {zn['tp1']:.2f} | TP2 {zn['tp2']:.2f}\n"
    txt += f"Trend: {why} {ARROW[zn['side']]} (H1 {ARROW[tr['H1']]}, H4 {ARROW[tr['H4']]}) | Güc ×{zn['strength']}" + (" (təzə)" if zn.get("fresh") else "") + "\n"
    txt += f"Qiymət {price:.2f}. Qiymət zonaya {'enəndə' if buy else 'qalxanda'} M5 şamının təsdiqini gözlə."
    return txt


def update_zones(state, df, ana, t):
    zones = state.setdefault("zones2", [])
    seen = state.setdefault("zseen", [])
    price = ana["price"]
    now = pd.Timestamp(t)
    state["zseen"] = seen = [s for s in seen if (now - pd.Timestamp(s["t"])) < pd.Timedelta(minutes=ZONE_REPEAT_MIN)]

    # istiqamət (M15), 2 ardıcıl yoxlama ilə dəyişir
    raw, why = zone_direction(ana)
    zd = state.setdefault("zdir", {"cur": None, "cand": None, "n": 0, "why": ""})
    if raw == zd["cur"]:
        zd["cand"], zd["n"], zd["why"] = None, 0, why
    else:
        zd["n"] = zd["n"] + 1 if zd["cand"] == raw else 1
        zd["cand"] = raw
        if zd["n"] >= 2:
            zd["cur"], zd["cand"], zd["n"], zd["why"] = raw, None, 0, why
    direction, dwhy = zd["cur"], zd["why"]

    b15 = closed_bars(df, 15)
    keep = []
    for zn in zones:
        zt = pd.Timestamp(zn["ts"])
        buy = zn["side"] == "BUY"
        after = b15[b15.index + pd.Timedelta(minutes=15) > zt]
        hit = (after["close"] < zn["sl"]) if buy else (after["close"] > zn["sl"])
        reason = None
        if len(after) and hit.any():
            reason = f"M15 şam SL səviyyəsindən ({zn['sl']:.2f}) {'aşağı' if buy else 'yuxarı'} bağlandı"
        elif direction != zn["side"]:
            reason = "M15 trend dəyişdi" if direction else "M15 istiqaməti aydın deyil"
        if reason:
            if ZONE_CANCEL_MSG:
                send(f"⚪ {zn['side']} ZONE {zn['lo']:.2f} – {zn['hi']:.2f} ləğv: {reason}.")
            seen.append({"t": str(now), "p": zn["price"], "s": zn["side"]})
            continue
        if (now - zt) > pd.Timedelta(hours=ZONE_EXPIRE_HOURS) or abs(price - zn["price"]) > ZONE_RUNAWAY:
            seen.append({"t": str(now), "p": zn["price"], "s": zn["side"]})
            continue
        keep.append(zn)

    if direction:
        for c in build_zones(ana, direction):
            if any(abs(z["price"] - c["price"]) <= ZONE_SAME_DIST for z in keep):
                continue
            if any(s["s"] == c["side"] and abs(s["p"] - c["price"]) <= ZONE_SAME_DIST for s in seen):
                continue
            if sum(1 for z in keep if z["side"] == c["side"]) >= ZONE_MAX_PER_SIDE:
                continue
            c["ts"] = str(now)
            text = fmt_zone(c, ana, price, dwhy)
            risk = {"sl": c["R"], "tp1": abs(c["tp1"] - c["price"]), "tp2": abs(c["tp2"] - c["price"])}
            ok = False
            try:
                ok = send_photo(make_chart_pro(df, ana, side=c["side"], entry=c["price"], zone=c["price"],
                                               title=f"{c['side']} ZONE", risk=risk, entry_label="Zona"), text)
            except Exception as e:
                print("Şəkil hazırlanmadı:", e)
            if not ok:
                ok = send(text)
            if ok:
                keep.append(c)
    state["zones2"] = keep


def _run(state):
    full, now, src = get_m5()
    df = full.iloc[-1500:]
    t = df.index[-1]
    age = (now - (t + pd.Timedelta(minutes=5))).total_seconds() / 60
    print(f"Versiya {BOT_VERSION} | son şam {t} | {src}")
    if weekend(t):
        print("Bazar bağlıdır.")
        return
    if age > MAX_DATA_AGE_MIN:
        print(f"Məlumat köhnədir ({age:.0f} dəq), yeni zona elan edilmir.")
        return
    ana = analyze(full)
    update_zones(state, df, ana, t)
    if os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch":
        zs = sorted(state.get("zones2", []), key=lambda z: -z["price"])
        lines = "\n".join(f"{'🟢' if z['side'] == 'BUY' else '🔴'} {z['side']} {z['lo']:.2f}–{z['hi']:.2f} | SL {z['sl']:.2f} | "
                          f"TP1 {z['tp1']:.2f} | TP2 {z['tp2']:.2f}" for z in zs) or "hazırda aktiv zona yoxdur"
        zd = state.get("zdir", {})
        send(f"TEST — BOT İŞLƏYİR (siqnal deyil)\nQiymət {ana['price']:.2f} | M15 istiqamət: {zd.get('cur') or 'aydın deyil'}\nAktiv zonalar:\n{lines}")


def main():
    missing = [k for k, v in (("TG_TOKEN", TG_TOKEN), ("TG_CHAT_ID", TG_CHAT), ("TD_API_KEY", TD_KEY)) if not v]
    if missing:
        raise SystemExit("Çatışmayan dəyişənlər (.env): " + ", ".join(missing))
    state = load_state()
    try:
        _run(state)
    except RateLimitError as e:
        print("Twelve Data API limiti:", e)
    finally:
        _SENT.clear()
        if _TGFAIL:
            state["tg_errors"] = (state.get("tg_errors", []) + _TGFAIL)[-20:]
            _TGFAIL.clear()
        save_state(state)


if __name__ == "__main__":
    if os.environ.get("CHECK") == "1":
        data_check()
        raise SystemExit
    if os.environ.get("LOOP") == "1":
        loop_forever()
        raise SystemExit
    try:
        main()
    except Exception as e:
        if os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch" or pd.Timestamp.now(tz="UTC").minute < 5:
            send("XƏTA: " + repr(e)[:400])
        raise
