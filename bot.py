GOLD zona botu v2 — YALNIZ Telegram siqnalı verir (brokerdə avtomatik əməliyyat YOXDUR).

Axın: M15 istiqamət -> Scanner + zona analizi -> M5 giriş təsdiqi -> ENTRY/SL/TP1/TP2 -> Skeptic -> AL / GÖZLƏ / KEÇ
Tokenlər .env faylında saxlanılır (TG_TOKEN, TG_CHAT_ID, TD_API_KEY). Fayl yoxdursa mühit dəyişənləri oxunur.
Rejimlər: PROFILE=FAST|NORMAL|STRICT.  CHECK=1 məlumat yoxlaması.  REPLAY=1 tarixi test (Telegram-a göndərmir).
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
    """Asılılıqsız .env oxuyucu (KEY=VALUE). Mövcud mühit dəyişənlərini əzmir."""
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
BOT_VERSION = "v2-zone-2026-12-08"

# ---------------- ƏSAS PARAMETRLƏR ----------------
SL, TP1, TP2 = 9.0, 7.0, 15.0          # SL_MODE=FIXED üçün baza məsafələr ($)
SL_ATR_MULT = 1.5                      # SL = M15 ATR(14) × bu əmsal (struktur tələb edərsə daha geniş)
SL_MIN = 6.0
SL_MAX = float(os.environ.get("SL_MAX", "8.0"))
CLUSTER = 4.0
LEVEL_BUFFER = 0.5                     # TP səviyyənin bu qədər qarşısında
MAX_HOLD = 72                          # şam (6 saat)
MAX_PRICE_DRIFT = float(os.environ.get("MAX_PRICE_DRIFT", "2.5"))   # zonadan icazə verilən maksimum məsafə ($)
ZONE_REPEAT_DIST = 6.0
ZONE_REPEAT_HOURS = 4
STATE_FILE = os.environ.get("STATE_FILE", "state.json")

# ---------------- XƏBƏR (canlı iqtisadi təqvim) ----------------
NEWS_URL = os.environ.get("NEWS_URL", "https://nfs.faireconomy.media/ff_calendar_thisweek.json")
NEWS_BEFORE, NEWS_AFTER = 30, 60       # dəqiqə: xəbərdən əvvəl / sonra yeni siqnal yoxdur
NEWS_REFRESH_MIN = 30
NEWS_MAX_AGE_H = 6                     # son uğurlu yükləmə bu qədər köhnəlibsə "məlumat yoxdur" sayılır
NEWS_FAIL_BLOCK = os.environ.get("NEWS_FAIL_BLOCK", "0") == "1"   # 1: xəbər məlumatı yoxdursa AL verilmir
EXTRA_NEWS = os.environ.get("EXTRA_NEWS", "")   # əlavə əl ilə: "2026-12-10 15:00|Fed çıxışı;2026-12-11 13:30|PCE"

# ---------------- REJİMLƏR ----------------
PROFILE = os.environ.get("PROFILE", "NORMAL").upper()
if PROFILE not in ("FAST", "NORMAL", "STRICT"):
    PROFILE = "NORMAL"
_MODES = {
    "FAST":   dict(MIN_SCORE=5, MIN_QUALITY=60, MIN_RR1=0.55, MIN_RR2=0.9, FRESH_ENTRY_MIN=6.0, NO_TRADE_UTC=["22:00-23:59", "00:00-02:59"]),
    "NORMAL": dict(MIN_SCORE=4, MIN_QUALITY=65, MIN_RR1=0.6,  MIN_RR2=1.0, FRESH_ENTRY_MIN=7.0, NO_TRADE_UTC=["22:00-23:59", "00:00-03:59"]),
    "STRICT": dict(MIN_SCORE=7, MIN_QUALITY=78, MIN_RR1=0.7,  MIN_RR2=1.2, FRESH_ENTRY_MIN=5.0, NO_TRADE_UTC=["22:00-23:59", "00:00-06:59"]),
}
globals().update(_MODES[PROFILE])
if os.environ.get("MIN_SCORE"):
    MIN_SCORE = int(os.environ["MIN_SCORE"])
if os.environ.get("MIN_QUALITY"):
    MIN_QUALITY = int(os.environ["MIN_QUALITY"])

# ---------------- ZONA PARAMETRLƏRİ ----------------
ZONE_AL = os.environ.get("ZONE_AL", "1") != "0"
ZONE_NEAR = 20.0
ZONE_CAP_STRENGTH = 4
ZONE_ALERT_DIST = 1.5
ZONE_EXPIRE_HOURS = 6
ZONE_RUNAWAY = 30.0
ZONE_MAX_PER_SIDE = 2
ZONE_REPEAT_MIN = 120
DIR_CONFIRM_RUNS = 2
CLEAR_RUNS = 2
AL_LOCK_MIN = 90
ZONE_HEARTBEAT_MIN = int(os.environ.get("ZONE_HEARTBEAT_MIN", "120"))
RATE_LIMIT_ALERT_MIN = 60

TF_NAMES = [(5, "M5", 1), (15, "M15", 2), (60, "H1", 3), (240, "H4", 4), (1440, "D1", 3)]
TF_SPANS = {5: (20, 50), 15: (20, 50), 60: (20, 50), 240: (20, 50), 1440: (5, 10)}
TF_THR = {5: 0.5, 15: 1.0, 60: 2.0, 240: 4.0, 1440: 8.0}
LEVEL_TFS = [(15, 5, 1), (60, 4, 2), (240, 3, 3), (1440, 2, 4)]
ARROW = {"BUY": "↑", "SELL": "↓", "NEUTRAL": "↔"}

# ---------------- REPLAY ----------------
REPLAY_SPREAD = float(os.environ.get("REPLAY_SPREAD", "0.4"))        # $ / giriş
REPLAY_SLIPPAGE = float(os.environ.get("REPLAY_SLIPPAGE", "0.2"))    # $ / giriş
REPLAY_COMMISSION = float(os.environ.get("REPLAY_COMMISSION", "0.0"))  # $ / giriş (qiymət ekvivalenti)
REPLAY_MIN_TRADES = int(os.environ.get("REPLAY_MIN_TRADES", "30"))
REPLAY_MIN_DAYS = int(os.environ.get("REPLAY_MIN_DAYS", "20"))


class RateLimitError(RuntimeError):
    pass

_SENT = []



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


def atr_ratio(df, period=14):
    b = closed_bars(df, 15)
    if len(b) < period * 3:
        return -1.0
    pc = b["close"].shift(1)
    tr = pd.concat([b["high"] - b["low"], (b["high"] - pc).abs(), (b["low"] - pc).abs()], axis=1).max(axis=1)
    atr = tr.rolling(period).mean().dropna()
    return float(atr.iloc[-1] / atr.median())


def atr5(df, period=14):
    pc = df["close"].shift(1)
    tr = pd.concat([df["high"] - df["low"], (df["high"] - pc).abs(), (df["low"] - pc).abs()], axis=1).max(axis=1)
    v = tr.rolling(period).mean().iloc[-1]
    return float(v) if pd.notna(v) else 1.0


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


def rr_ok(risk):
    return (risk["tp1"] / risk["sl"] >= MIN_RR1 and risk["tp2"] / risk["sl"] >= MIN_RR2
            and risk["tp2"] - risk["tp1"] >= 1.0)


def erratic(df):
    a5 = atr5(df)
    c, p = df.iloc[-1], df.iloc[-2]
    r1, r2 = float(c.high - c.low), float(p.high - p.low)
    spike = r1 >= 3.0 * a5
    whip = r1 >= 2.0 * a5 and r2 >= 2.0 * a5 and (c.close - c.open) * (p.close - p.open) < 0
    return bool(spike or whip)


def weekend(ts):
    wd = ts.weekday()
    return wd == 5 or (wd == 4 and ts.hour >= 21) or (wd == 6 and ts.hour < 22)


def in_blackout(ts):
    for rng in NO_TRADE_UTC:
        a, b = rng.split("-")
        if a <= ts.strftime("%H:%M") <= b:
            return True
    return False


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
    cands = [l for l in levels if l["strength"] >= 5 and abs(l["price"] - price) <= 30]
    if not cands:
        return {"bias": "NEUTRAL", "qn": None}
    qn = max(cands, key=lambda l: (l["strength"], -abs(l["price"] - price)))
    q = qn["price"]
    bias = "BUY" if (price > q + 2 and score >= 1) else ("SELL" if (price < q - 2 and score <= -1) else "NEUTRAL")
    return {"bias": bias, "qn": qn}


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
        "atr15": atr_abs(full),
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


def process_open(df, state):
    still = []
    today = df.index[-1].strftime("%Y-%m-%d")
    for s in state["open"]:
        done, tp1, pnl, out = resolve(df, s)
        head = f"#{s['id']} {s['side']}"
        if not done:
            if tp1 and not s.get("tp1_notified"):
                send(f"🎯 {head}: TP1 vuruldu. Yarısını bağla, SL-i girişə ({float(s.get('entry', 0.0)):.2f}) çək.")
                s["tp1_notified"] = True
            still.append(s)
            continue
        msg = {"TP2": f"✅ {head}: TP2 vuruldu ({pnl:+.1f}$). Hamısını bağla.",
               "BE": f"🟡 {head}: girişə qayıtdı, qalanı bağla ({pnl:+.1f}$).",
               "SL": f"❌ {head}: SL vuruldu ({pnl:+.1f}$).",
               "TIME": f"⌛ {head}: vaxt bitdi, mövqeni bağla ({pnl:+.1f}$)."}.get(out)
        if msg:
            send(msg)
        state["closed"].append({
            "id": s["id"], "ts": s["ts"], "side": s["side"], "label": s["label"], "outcome": out,
            "entry": float(s.get("entry", 0.0)), "score": s.get("score"), "sl_d": s.get("sl_d"),
            "tp1": bool(tp1), "gross": float(pnl), "closed_at": today, "closed_ts": str(df.index[-1]),
        })
    state["open"] = still


def reversal_confirmed(df, side, ana):
    c = df.iloc[-2:]
    sw = ana.get("sweep") or ""
    if side == "SELL":
        return bool((c["close"] < c["open"]).all()) and "zirvə likvidliyi" in sw
    return bool((c["close"] > c["open"]).all()) and "dib likvidliyi" in sw


def lag_text(candle_start):
    try:
        now = pd.Timestamp.now(tz="UTC").tz_localize(None)
        m = (now - (pd.Timestamp(candle_start) + pd.Timedelta(minutes=5))).total_seconds() / 60
        return f" (gecikmə ≈ {m:.0f} dəq)" if m >= 5 else ""
    except Exception:
        return ""


def loop_forever():
    while True:
        try:
            main()
        except Exception as e:
            print("Dövrə xətası:", repr(e)[:300])
        now = pd.Timestamp.now(tz="UTC")
        nxt = now.floor("5min") + pd.Timedelta(minutes=5, seconds=20)
        time.sleep(max(15, (nxt - now).total_seconds()))


# ---------------- MƏLUMAT ----------------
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


def repeat_zone(state, side, price, t):
    lim = pd.Timedelta(hours=ZONE_REPEAT_HOURS)
    for r in state["closed"] + state["open"]:
        e = r.get("entry")
        if not e or r.get("side") != side:
            continue
        try:
            if abs(float(e) - price) <= ZONE_REPEAT_DIST and (t - pd.Timestamp(r["ts"])) <= lim:
                return True
        except Exception:
            continue
    return False


# ---------------- TELEGRAM (xəta qeydə alınır, bot çökmür) ----------------
_TGFAIL = []

