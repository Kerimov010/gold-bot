"""
GOLD zona botu v2 — YALNIZ Telegram siqnalı verir (brokerdə avtomatik əməliyyat YOXDUR).

Axın: M15 istiqamət -> Scanner + zona analizi -> M5 giriş təsdiqi -> ENTRY/SL/TP1/TP2 -> Skeptic -> AL / GÖZLƏ / KEÇ
Tokenlər .env faylında saxlanılır (TG_TOKEN, TG_CHAT_ID, TD_API_KEY). Fayl yoxdursa mühit dəyişənləri oxunur.
Rejimlər: PROFILE=FAST|NORMAL|STRICT.  CHECK=1 məlumat yoxlaması.  REPLAY=1 tarixi test (Telegram-a göndərmir).
"""
import io
import re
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
MAX_PRICE_DRIFT = float(os.environ.get("MAX_PRICE_DRIFT", "3.0"))   # zonadan icazə verilən maksimum məsafə ($)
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
    "FAST":   dict(MIN_SCORE=3, MIN_QUALITY=60, MIN_RR1=0.55, MIN_RR2=1.5, FRESH_ENTRY_MIN=8.0, NO_TRADE_UTC=["22:00-23:30"]),
    "NORMAL": dict(MIN_SCORE=3, MIN_QUALITY=65, MIN_RR1=0.6,  MIN_RR2=1.5, FRESH_ENTRY_MIN=9.0, NO_TRADE_UTC=["22:00-23:59", "00:00-00:59"]),
    "STRICT": dict(MIN_SCORE=5, MIN_QUALITY=78, MIN_RR1=0.7,  MIN_RR2=1.8, FRESH_ENTRY_MIN=6.0, NO_TRADE_UTC=["22:00-23:59", "00:00-02:59"]),
}
globals().update(_MODES[PROFILE])
if os.environ.get("MIN_SCORE"):
    MIN_SCORE = int(os.environ["MIN_SCORE"])
if os.environ.get("MIN_QUALITY"):
    MIN_QUALITY = int(os.environ["MIN_QUALITY"])

# ---------------- ZONA PARAMETRLƏRİ ----------------
ZONE_AL = os.environ.get("ZONE_AL", "1") != "0"
ZONE_NEAR = 20.0
ZONE_CAP_STRENGTH = 5      # TP yalnız bu gücdə (və ya daha güclü) səviyyənin qarşısında qısaldılır
ZONE_MIN_STRENGTH = 2      # zona qurmaq üçün minimum səviyyə gücü (əvvəl 3 idi)
TOUCH_WINDOW = 6           # zonaya toxunuş axtarışı: son N M5 şamı
NOSIGNAL_ALERT_HOUR = 17   # UTC: bu saata qədər AL yoxdursa bloklayıcılar hesabatı
ZONE_ALERT_DIST = 1.5
ZONE_EXPIRE_HOURS = 6
ZONE_RUNAWAY = 30.0
ZONE_MAX_PER_SIDE = 3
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


# ---------------- XƏBƏR: canlı iqtisadi təqvim (USD, yüksək təsir) ----------------
def news_events(state, now=None):
    """CPI, NFP, FOMC, faiz qərarları, işsizlik və s. — təqvimdəki bütün USD 'High' hadisələri.
    Yüklənmə alınmasa Telegram-a bildirilir. Köhnə sabit siyahı istifadə OLUNMUR."""
    now = now or pd.Timestamp.now(tz="UTC").tz_localize(None)
    nc = state.setdefault("news", {})

    def age(k):
        return (now - pd.Timestamp(nc[k])) if nc.get(k) else None

    a_ok, a_try = age("ts"), age("try")
    if a_ok is None or (a_ok >= pd.Timedelta(minutes=NEWS_REFRESH_MIN) and (a_try is None or a_try >= pd.Timedelta(minutes=5))):
        nc["try"] = str(now)
        try:
            r = requests.get(NEWS_URL, timeout=15, headers={"User-Agent": "Mozilla/5.0"})
            r.raise_for_status()
            ev = []
            for e in r.json():
                if e.get("country") == "USD" and str(e.get("impact", "")).lower() == "high":
                    dt = pd.to_datetime(e["date"], utc=True).tz_localize(None)
                    ev.append([str(dt), str(e.get("title", ""))])
            nc.update(ts=str(now), events=ev, err=None)
        except Exception as ex:
            nc["err"] = repr(ex)[:160]
            print("Xəbər təqvimi alınmadı:", nc["err"])
    a_ok = age("ts")
    ok = a_ok is not None and a_ok <= pd.Timedelta(hours=NEWS_MAX_AGE_H)
    if not ok and not nc.get("alerted"):
        if send("⚠️ Xəbər təqvimi alına bilmir (" + str(nc.get("err") or "məlumat yoxdur") + ").\n"
                "Xəbər riski yoxlanıla bilmir, siqnallarda bu qeyd olunacaq."
                + (" Yeni AL siqnalları dayandırılıb." if NEWS_FAIL_BLOCK else "")):
            nc["alerted"] = True
    elif ok and nc.get("alerted"):
        if send("✅ Xəbər təqvimi bərpa olundu."):
            nc["alerted"] = False
    ev = [(pd.Timestamp(a), b) for a, b in nc.get("events", [])] if ok else []
    for item in EXTRA_NEWS.split(";"):
        if "|" in item:
            try:
                a, b = item.split("|", 1)
                ev.append((pd.Timestamp(a.strip()), b.strip()))
            except Exception:
                pass
    return ev, ok


def news_block(ts, state):
    ev, _ = news_events(state)
    for et, name in ev:
        if et - pd.Timedelta(minutes=NEWS_BEFORE) <= ts <= et + pd.Timedelta(minutes=NEWS_AFTER):
            return et, name
    return None


def newsreader(t, state):
    now = t + pd.Timedelta(minutes=5)
    ev, ok = news_events(state)
    if not ok and not ev:
        return {"veto": False, "soon": False, "ok": False, "text": "xəbər məlumatı yoxdur"}
    for et, name in ev:
        if et - pd.Timedelta(minutes=NEWS_BEFORE) <= now <= et + pd.Timedelta(minutes=NEWS_AFTER):
            return {"veto": True, "soon": True, "ok": ok, "text": f"{name} ({et.strftime('%H:%M')} UTC) ətrafındadır"}
    nxt = next(((et, nm) for et, nm in sorted(ev, key=lambda e: e[0]) if et > now), None)
    if nxt:
        mins = int((nxt[0] - now).total_seconds() / 60)
        if mins <= 120:
            return {"veto": False, "soon": True, "ok": ok, "text": f"{nxt[1]} {nxt[0].strftime('%H:%M')} UTC ({mins} dəq sonra)"}
        return {"veto": False, "soon": False, "ok": ok, "text": f"növbəti: {nxt[1]} {nxt[0].strftime('%d.%m %H:%M')} UTC"}
    return {"veto": False, "soon": False, "ok": ok, "text": "bu həftə qalan vacib USD xəbəri yoxdur"}


# ---------------- SCANNER ----------------
def scanner(df, ana=None):
    d = df.iloc[-120:]
    rng = d["high"] - d["low"]
    r_last = float(rng.iloc[-1])
    ratio = r_last / max(float(rng.iloc[:-1].median()), 0.01)
    a5 = max(atr5(df), 0.01)
    move = float(df["close"].iloc[-1] - df["close"].iloc[-7])
    mv = abs(move) / a5
    c = df.iloc[-1]
    rg = max(r_last, 0.01)
    body_pct = abs(c.close - c.open) / rg
    close_pos = (c.close - c.low) / rg
    upper = (c.high - max(c.open, c.close)) / rg
    lower = (min(c.open, c.close) - c.low) / rg
    vr = None
    if "volume" in df.columns:
        try:
            v = df["volume"].iloc[-120:]
            med = float(v.iloc[:-1].median())
            if med > 0 and pd.notna(v.iloc[-1]):
                vr = float(v.iloc[-1]) / med
        except Exception:
            vr = None
    extreme = (vr is not None and vr >= 2.5) or ratio >= 3.0 or mv >= 4.0
    strong = (vr is not None and vr >= 1.6) or ratio >= 2.0 or mv >= 2.5
    level = "qeyri-adi" if extreme else ("güclü" if strong else "normal")

    ev = {"BUY": [], "SELL": []}                       # hər tərəf üçün sübutlar (tək böyük şam kifayət deyil)
    if mv >= 1.5:
        ev["BUY" if move > 0 else "SELL"].append("impuls")
    if c.close > c.open and body_pct >= 0.5 and close_pos >= 0.65:
        ev["BUY"].append("güclü alıcı şam")
    if c.close < c.open and body_pct >= 0.5 and close_pos <= 0.35:
        ev["SELL"].append("güclü satıcı şam")
    if lower >= 0.5 and close_pos >= 0.6:
        ev["BUY"].append("aşağı fitil rədd")
    if upper >= 0.5 and close_pos <= 0.4:
        ev["SELL"].append("yuxarı fitil rədd")
    if vr is not None and vr >= 1.5:
        ev["BUY" if c.close >= c.open else "SELL"].append("həcm artımı")
    sw = (ana or {}).get("sweep") or ""
    if "dib likvidliyi" in sw:
        ev["BUY"].append("likvidlik süpürüldü")
    if "zirvə likvidliyi" in sw:
        ev["SELL"].append("likvidlik süpürüldü")
    if len(df) >= 40:
        hi_ref = float(df["high"].iloc[-38:-8].max())
        lo_ref = float(df["low"].iloc[-38:-8].min())
        mid = df.iloc[-8:-1]
        if (mid["close"] > hi_ref + 0.5).any() and c.low <= hi_ref + 1.0 and c.close > hi_ref:
            ev["BUY"].append("qırılma + geri test")
        if (mid["close"] < lo_ref - 0.5).any() and c.high >= lo_ref - 1.0 and c.close < lo_ref:
            ev["SELL"].append("qırılma + geri test")

    text = "normal hərəkət" if level == "normal" else (
        f"{level} {'yüksəliş' if move > 0 else 'düşüş'} impulsu ({move:+.1f}$ / 6 şam, şam ×{ratio:.1f}"
        + (f", həcm ×{vr:.1f}" if vr is not None else "") + ")")
    move2 = float(df["close"].iloc[-1] - df["close"].iloc[-3]) / a5      # son 2 şamın ATR-lə hərəkəti
    return {"level": level, "dir": "up" if move > 0 else "down", "text": text, "ev": ev, "move2": move2,
            "vol_high": atr_ratio(df) > 2.0, "has_volume": vr is not None}


def scan_view(scan, side):
    opp = "SELL" if side == "BUY" else "BUY"
    own, other = len(scan["ev"][side]), len(scan["ev"][opp])
    if own >= 2 and own > other:
        return "Müsbət"
    if other >= 2 and other > own:
        return "Mənfi"
    return "Neytral"


# ---------------- AL SİQNALININ İZLƏNMƏSİ (konservativ) ----------------
def resolve(df, sig):
    ts = pd.Timestamp(sig["ts"])
    if ts not in df.index:
        if df.index[0] > ts:
            return True, False, 0.0, "NAMƏLUM"
        return False, False, 0.0, None
    i = df.index.get_loc(ts)
    n = len(df)
    if i + 1 >= n:
        return False, False, 0.0, None
    o, h, l, c = (df[x].values for x in ["open", "high", "low", "close"])
    d = -1 if sig["side"] == "SELL" else 1
    entry = float(sig.get("entry", o[i + 1]))
    sl_d = float(sig.get("sl_d") or SL)
    tp1_d = float(sig.get("tp1_d") or TP1)
    tp2_d = float(sig.get("tp2_d") or TP2)
    sl, tp1, tp2 = entry - d * sl_d, entry + d * tp1_d, entry + d * tp2_d
    tp1_hit = False
    last = min(i + MAX_HOLD, n - 1)
    for j in range(i + 1, last + 1):
        if d == -1:
            adverse = h[j] >= (entry if tp1_hit else sl)
            f1, f2 = l[j] <= tp1, l[j] <= tp2
            back_to_entry = h[j] >= entry
        else:
            adverse = l[j] <= (entry if tp1_hit else sl)
            f1, f2 = h[j] >= tp1, h[j] >= tp2
            back_to_entry = l[j] <= entry
        if not tp1_hit:
            if adverse:                                   # eyni şamda SL və TP toxunarsa: SL (konservativ)
                return True, False, -sl_d, "SL"
            if f1:
                tp1_hit = True
                if back_to_entry:                         # TP1 və giriş eyni şamda: konservativ BE
                    return True, True, 0.5 * tp1_d, "BE"
                if f2:
                    return True, True, 0.5 * tp1_d + 0.5 * tp2_d, "TP2"
        else:
            if adverse:
                return True, True, 0.5 * tp1_d, "BE"
            if f2:
                return True, True, 0.5 * tp1_d + 0.5 * tp2_d, "TP2"
    if i + MAX_HOLD <= n - 1:
        open_pnl = d * (c[i + MAX_HOLD] - entry)
        return True, tp1_hit, (0.5 * tp1_d + 0.5 * open_pnl if tp1_hit else open_pnl), "TIME"
    return False, tp1_hit, 0.0, None


# ---------------- İSTİQAMƏT: M15 əsas, zəif istiqamət ayrıca ----------------
def _gap(df, minutes):
    c = closed_bars(df, minutes)["close"]
    if len(c) < 55:
        return 0.0
    return float(c.ewm(span=20).mean().iloc[-1] - c.ewm(span=50).mean().iloc[-1])


def m15_direction(ana):
    """(istiqamət, növ, səbəb). növ: strong (M15 aydın), weak (M15 neytral, H1/M5 ilə zəif istiqamət), range (diapazon)."""
    tr = ana["trends"]
    extra = f"H1 {ARROW[tr['H1']]}, H4 {ARROW[tr['H4']]}"
    if tr["M15"] in ("BUY", "SELL"):
        return tr["M15"], "strong", f"M15 {tr['M15']} ({extra})"
    g = ana.get("m15_gap", 0.0)
    sg = lambda x: 1 if x == "BUY" else (-1 if x == "SELL" else 0)
    pts = (1 if g > 0.2 else -1 if g < -0.2 else 0) + sg(tr["H1"]) + sg(tr["M5"])
    if pts >= 2:
        return "BUY", "weak", f"M15 zəif BUY ({extra})"
    if pts <= -2:
        return "SELL", "weak", f"M15 zəif SELL ({extra})"
    return "RANGE", "range", "M15 aydın deyil (diapazon): yalnız güclü zonalarda reaksiya yoxlanılır"


def dir_label(direction, kind):
    if direction == "RANGE":
        return "diapazon (BUY/SELL zonalarından reaksiya)"
    if direction in ("BUY", "SELL"):
        return direction + (" (zəif)" if kind == "weak" else "")
    return "yoxdur"


def rr_ok(risk):
    return (risk["tp2"] / risk["sl"] >= MIN_RR2 and risk["tp1"] / risk["sl"] >= MIN_RR1 and risk["tp2"] > risk["tp1"])


def erratic(df):
    a5 = atr5(df)
    c, p = df.iloc[-1], df.iloc[-2]
    r1, r2 = float(c.high - c.low), float(p.high - p.low)
    spike = r1 >= 3.5 * a5
    whip = r1 >= 2.5 * a5 and r2 >= 2.5 * a5 and (c.close - c.open) * (p.close - p.open) < 0
    return bool(spike or whip)


def zone_map(price, levels, score):
    cands = ([l for l in levels if l["strength"] >= 5 and abs(l["price"] - price) <= 30]
             or [l for l in levels if l["strength"] >= 3 and abs(l["price"] - price) <= 30])
    if not cands:
        return {"bias": "NEUTRAL", "qn": None}
    qn = max(cands, key=lambda l: (l["strength"], -abs(l["price"] - price)))
    q = qn["price"]
    bias = "BUY" if (price > q + 2 and score >= 1) else ("SELL" if (price < q - 2 and score <= -1) else "NEUTRAL")
    return {"bias": bias, "qn": qn}


# ---------------- SÜZGƏC STATİSTİKASI (hansı filtr fürsəti kəsir) ----------------
def _norm(txt):
    return re.sub(r"\s+", " ", re.sub(r"[\d\.\$%]+", "", str(txt)).split("(")[0]).strip()[:45]


def bump(state, key, n=1):
    day = pd.Timestamp.now(tz="UTC").strftime("%Y-%m-%d")
    f = state.setdefault("funnel", {})
    d = f.setdefault(day, {})
    d[key] = d.get(key, 0) + n
    for old in sorted(f)[:-7]:
        f.pop(old, None)


def funnel_top(state, k=4):
    day = pd.Timestamp.now(tz="UTC").strftime("%Y-%m-%d")
    d = (state.get("funnel") or {}).get(day, {})
    items = sorted(((v, key) for key, v in d.items() if key != "AL"), reverse=True)[:k]
    return "\n".join(f"• {key} ×{v}" for v, key in items)


def nosignal_report(state, t):
    today = t.strftime("%Y-%m-%d")
    if t.hour < NOSIGNAL_ALERT_HOUR or weekend(t) or state.get("nosig_day") == today:
        return
    d = (state.get("funnel") or {}).get(pd.Timestamp.now(tz="UTC").strftime("%Y-%m-%d"), {})
    if d.get("AL", 0) > 0 or any(str(r.get("ts", ""))[:10] == today for r in state["open"] + state["closed"]):
        state["nosig_day"] = today
        return
    top = funnel_top(state, 5) or "• məlumat toplanmayıb (bot az işləyib)"
    if send(fmt_status("GÖZLƏ", dir_label(*(((state.get("dc") or {}).get("dirk", "NONE|strong").split("|") + ["strong"])[:2])),
                       "bu gün hələ AL siqnalı olmayıb", "Əsas bloklayıcılar (bu gün):\n" + top)):
        state["nosig_day"] = today


def ema_candidate(df, ana, side):
    """M5-də trend geri çəkilməsi: qiymət EMA20-yə qayıdıb. Yalnız güclü M15 trendində yoxlanılır."""
    d = 1 if side == "BUY" else -1
    close = df["close"]
    e20s, e50s = close.ewm(span=20).mean(), close.ewm(span=50).mean()
    e20, e50 = float(e20s.iloc[-1]), float(e50s.iloc[-1])
    slope = float(e20s.iloc[-1] - e20s.iloc[-4])
    if (side == "BUY" and not (e20 > e50 and slope > 0)) or (side == "SELL" and not (e20 < e50 and slope < 0)):
        return None
    plan = plan_levels(ana, side, e20, e20)
    if not rr_ok(plan):
        return None
    return {"side": side, "price": round(e20, 2), "sl": round(e20 - d * plan["sl"], 2), "tp1": round(e20 + d * plan["tp1"], 2),
            "tp2": round(e20 + d * plan["tp2"], 2), "sl_d": float(plan["sl"]), "inval": round(e20 - d * max(2.0, 0.6 * plan["sl"]), 2),
            "score": 5, "fresh": False, "strength": 3, "touches": 2, "key": f"EMA:{side}", "ema": True, "name": "M5 PULLBACK"}


# ---------------- ZONA, SL/TP ----------------
def plan_levels(ana, side, z, entry):
    """SL: ATR əsaslı, amma zona strukturu (entry zonadan uzaqdırsa) tələb edərsə daha geniş.
    TP1/TP2: real müqavimət/dəstəyə görə (ENTRY-dən) uyğunlaşdırılır."""
    d = 1 if side == "BUY" else -1
    base = ana["risk"]
    a15 = ana.get("atr15") or 5.0
    buf = max(1.0, 0.25 * a15)
    beyond = max(0.0, (entry - z) * d)
    sl = round(max(base["sl"], beyond + buf), 1)
    k = sl / SL
    tp1, tp2 = round(TP1 * k, 1), round(TP2 * k, 1)
    tr_ = ana["trends"]
    cap_s = ZONE_CAP_STRENGTH if (tr_.get("H1") == side and tr_.get("H4") == side) else ZONE_CAP_STRENGTH - 1
    lv = [l for l in ana["levels"] if l["strength"] >= cap_s
          and ((l["price"] > entry + 1.0) if side == "BUY" else (l["price"] < entry - 1.0))]
    L = min(lv, key=lambda l: abs(l["price"] - entry)) if lv else None
    if L is not None:
        cap = abs(L["price"] - entry) - LEVEL_BUFFER
        if cap < tp2:
            tp2 = round(max(cap, 0.0), 1)
            tp1 = round(min(tp1, 0.6 * tp2), 1)
    return {"sl": sl, "tp1": tp1, "tp2": tp2, "entry": float(entry)}


def zone_score(ana, side, lvl, risk):
    tr = ana["trends"]
    opp = "SELL" if side == "BUY" else "BUY"
    trend_tfs = ("M15", "H1", "H4")
    t = (sum(1 for k in trend_tfs if tr[k] == side) - sum(1 for k in trend_tfs if tr[k] == opp))
    trend = max(0, min(3, t))
    stren = 2 if lvl["strength"] >= 5 else 1
    fresh = 1 if lvl.get("fresh") else 0
    room = 2 if risk["tp2"] >= ana["risk"]["tp2"] - 0.05 else 1
    conf = 1 if ana["zmap"]["bias"] == side else 0
    pool = ana.get("liq_below" if side == "BUY" else "liq_above")
    pl = 1 if (pool and abs(pool - lvl["price"]) <= 2.0) else 0
    return max(0, min(10, trend + stren + fresh + room + conf + pl))


def build_zones(ana, diag=None):
    price = ana["price"]
    out = []
    diag = diag if diag is not None else {}
    for lvl in ana["levels"]:
        if lvl["strength"] < ZONE_MIN_STRENGTH:
            continue
        z = float(lvl["price"])
        if z < price - 1.0:
            side = "BUY"
        elif z > price + 1.0:
            side = "SELL"
        else:
            continue
        if abs(z - price) > ZONE_NEAR:
            continue
        risk = plan_levels(ana, side, z, z)
        if not rr_ok(risk):
            diag["rr"] = diag.get("rr", 0) + 1
            continue
        sc = zone_score(ana, side, lvl, risk)
        if sc < MIN_SCORE:
            diag["bal"] = diag.get("bal", 0) + 1
            continue
        d = 1 if side == "BUY" else -1
        out.append({
            "side": side, "price": round(z, 2),
            "sl": round(z - d * risk["sl"], 2), "tp1": round(z + d * risk["tp1"], 2), "tp2": round(z + d * risk["tp2"], 2),
            "sl_d": float(risk["sl"]), "inval": round(z - d * max(2.0, 0.6 * risk["sl"]), 2),
            "score": int(sc), "fresh": bool(lvl.get("fresh")), "strength": int(lvl["strength"]),
            "touches": int(lvl.get("touches", 0)), "key": f"{side}:{int(round(z / 2.0) * 2)}",
        })
    picked = []
    for side in ("BUY", "SELL"):
        zs = sorted((z for z in out if z["side"] == side), key=lambda z: abs(z["price"] - price))
        picked += zs[:ZONE_MAX_PER_SIDE]
    return picked


# ---------------- M5 GİRİŞ TƏSDİQİ ----------------
def m5_confirm(df, zn, price, atr15=None):
    """M5 giriş təsdiqi: zonaya toxunuş (son TOUCH_WINDOW şam) + toxunuşdan sonra son 3 şamdan birində təsdiq şamı.
    Təsdiq şamı: zonadan yuxarı/aşağı bağlanır, gövdə >=35% və ya güclü rədd fitili."""
    buy = zn["side"] == "BUY"
    z = zn["price"]
    tol = max(1.0, 0.25 * (atr15 or 4.0))
    tk = [k for k in range(1, TOUCH_WINDOW + 1)
          if (buy and df["low"].iloc[-k] <= z + tol) or ((not buy) and df["high"].iloc[-k] >= z - tol)]
    first_k = max(tk) if tk else None
    approach = True                      # qiymət zonaya DÜZGÜN tərəfdən yaxınlaşıb? (BUY: yuxarıdan, SELL: aşağıdan)
    if first_k is not None and len(df) > first_k + 1:
        pc = float(df["close"].iloc[-(first_k + 1)])
        approach = (pc > z) if buy else (pc < z)
    confirm = strong = False
    body = 0.0
    for k in (1, 2, 3):
        c, p = df.iloc[-k], df.iloc[-k - 1]
        rg = max(float(c.high - c.low), 0.01)
        bd = abs(float(c.close - c.open)) / rg
        up_w = float(c.high - max(c.open, c.close)) / rg
        lo_w = float(min(c.open, c.close) - c.low) / rg
        if buy:
            ok = c.close > z and c.close > c.open and (bd >= 0.35 or lo_w >= 0.5)
            st = ok and ((c.close > p.high and bd >= 0.5) or lo_w >= 0.55)
            kept = all(df["close"].iloc[-j] > z for j in range(1, k))
        else:
            ok = c.close < z and c.close < c.open and (bd >= 0.35 or up_w >= 0.5)
            st = ok and ((c.close < p.low and bd >= 0.5) or up_w >= 0.55)
            kept = all(df["close"].iloc[-j] < z for j in range(1, k))
        if ok and kept and approach and first_k is not None and first_k >= k:
            confirm, strong, body = True, bool(st), bd
            break
    beyond = (price - z) if buy else (z - price)
    return {"touched": bool(tk), "approach": approach, "confirm": confirm, "strong": strong, "beyond": float(beyond), "body": float(body)}


# ---------------- SKEPTIC ----------------
def skeptic(df, ana, zn, scan, news, plan, m5, touched, state, t):
    side = zn["side"]
    opp = "SELL" if side == "BUY" else "BUY"
    tr = ana["trends"]
    veto, notes, terminal = [], [], False

    # giriş gecikməyib?
    if touched and not zn.get("al_sent") and m5["beyond"] > MAX_PRICE_DRIFT:
        veto.append(f"Qiymət giriş zonasından uzaqlaşıb ({m5['beyond']:.1f}$)")
        terminal = True
    # trendə zidd deyil?
    kind = (state.get("dc") or {}).get("kind", "strong")
    if tr["M15"] == opp:
        veto.append(f"M15 {opp} istiqamətindədir")
    elif tr["M15"] != side and kind == "strong":
        veto.append(f"M15 hələ {side} təsdiq etmir")
    if kind in ("weak", "range") and zn.get("strength", 3) < 3:
        veto.append("M15 aydın deyil, zəif zona ilə girilmir")
    big_opp = tr["H4"] == opp and tr["H1"] == opp          # yalnız H1 və H4 BİRLİKDƏ əksdirsə
    if (tr["H4"] == opp or tr["H1"] == opp) and not big_opp:
        notes.append(f"{'H4' if tr['H4'] == opp else 'H1'} əks istiqamətdədir")
    if big_opp:
        extra = (tr["M5"] == side and tr["M15"] == side and zn.get("strength", 3) >= 4
                 and zn["score"] >= MIN_SCORE + 2 and scan_view(scan, side) != "Mənfi")
        if not extra:
            veto.append(f"{'H4' if tr['H4'] == opp else 'H1'} əks istiqamətdədir, əlavə güclü təsdiq yoxdur")
    # xəbər riski
    if news["veto"]:
        veto.append("xəbər riski: " + news["text"])
    elif not news.get("ok", True):
        if NEWS_FAIL_BLOCK:
            veto.append("xəbər məlumatı yoxdur")
        else:
            notes.append("xəbər məlumatı yoxdur")
    # ani/nizamsız hərəkət və volatillik
    if erratic(df):
        veto.append("kəskin və nizamsız şam hərəkəti")
    touches = zn.get("touches", 0)
    weak = touches >= 6 or zn.get("strength", 3) < 4
    if scan["vol_high"] and weak:
        veto.append(f"yüksək volatillik və zəif zona ({touches} toxunuş)")
    elif scan["vol_high"] and scan["level"] != "normal":
        veto.append("volatillik yüksəkdir və impuls güclüdür")
    elif scan["vol_high"]:
        notes.append("volatillik yüksəkdir")
    # Scanner əks istiqamət
    against_now = (side == "BUY" and scan["move2"] <= -1.5) or (side == "SELL" and scan["move2"] >= 1.5)
    scan_neg = scan_view(scan, side) == "Mənfi"
    if (against_now or scan_neg) and not m5["confirm"]:
        veto.append("Scanner əks istiqaməti göstərir")
    elif against_now or scan_neg:
        notes.append("Scanner əks siqnal verir, amma M5 təsdiqi var")
    # SL çox geniş deyil?
    a15 = ana.get("atr15")
    if plan["sl"] > SL_MAX * 1.25:
        veto.append(f"SL çox genişdir ({plan['sl']:.1f}$)")
    elif a15 and plan["sl"] > 3.5 * a15:
        veto.append("SL bazar dəyişkənliyinə görə çox genişdir")
    if a15 and plan["sl"] < 1.0 * a15:
        veto.append(f"SL ({plan['sl']:.1f}$) M15 ATR-dən ({a15:.1f}$) kiçikdir, bazar çox dəyişkəndir")
    # TP-yə məsafə + risk/mükafat
    if not rr_ok(plan):
        veto.append(f"TP-yə məsafə / risk-mükafat zəifdir (SL {plan['sl']:.1f}$, TP1 {plan['tp1']:.1f}$, TP2 {plan['tp2']:.1f}$)")
    # eyni anda əks siqnal / təkrar siqnal
    if any(o["side"] != side for o in state["open"]):
        veto.append("əks istiqamətdə açıq siqnal var")
    if not zn.get("al_sent") and repeat_zone(state, side, zn["price"], t):
        veto.append("eyni zonadan yaxın vaxtda siqnal verilib")
    # yumşaq qeydlər
    if ana["zmap"]["bias"] == opp:
        notes.append("bias əks tərəfdədir")
    if touches >= 4 and not any("zəif zona" in v for v in veto):
        notes.append(f"zona {touches} dəfə toxunulub")
    if zn["score"] <= MIN_SCORE:
        notes.append(f"zona balı sərhəddədir ({zn['score']}/10)")
    return {"veto": veto, "notes": notes[:3], "terminal": terminal}


# ---------------- KEYFİYYƏT BALI (100) ----------------
def quality100(ana, zn, plan, scan, news, m5, kind="strong"):
    tr = ana["trends"]
    side = zn["side"]
    p = {}
    p["M15 istiqaməti"] = ((20 if tr["M15"] == side else 6 if tr["M15"] == "NEUTRAL" else 0) if kind == "strong"
                           else (13 if kind == "weak" else 8))
    p["M5 təsdiqi"] = (12 if m5["strong"] else 7 if m5["confirm"] else 0) + (8 if tr["M5"] == side else 4 if tr["M5"] == "NEUTRAL" else 0)
    p["H1/H4 struktur"] = ((8 if tr["H1"] == side else 4 if tr["H1"] == "NEUTRAL" else 0)
                           + (7 if tr["H4"] == side else 3 if tr["H4"] == "NEUTRAL" else 0))
    t = zn.get("touches", 0)
    pool = ana.get("liq_below" if side == "BUY" else "liq_above")
    zq = ((6 if zn.get("strength", 3) >= 5 else 4 if zn.get("strength", 3) >= 3 else 2)
          + (4 if zn.get("fresh") else 3 if t <= 2 else 1 if t <= 4 else 0)
          + (3 if (pool and abs(pool - zn["price"]) <= 2.0) else 0) + (2 if m5["beyond"] <= 1.0 else 0))
    p["Zona keyfiyyəti"] = min(zq, 15)
    p["Scanner"] = {"Müsbət": 10, "Neytral": 5, "Mənfi": 0}[scan_view(scan, side)]
    p["Xəbər/risk"] = 0 if news["veto"] else (5 if (news["soon"] or not news.get("ok", True)) else 10)
    p["Risk/mükafat"] = min(10, round(plan["tp2"] / plan["sl"] / 2.0 * 10))
    return min(sum(p.values()), 100), p


# ---------------- ZONANIN QİYMƏTLƏNDİRİLMƏSİ ----------------
def eval_zone(state, df, ana, zn, scan, news, t):
    side = zn["side"]
    z = zn["price"]
    price = ana["price"]
    m5 = m5_confirm(df, zn, price, ana.get("atr15"))
    touched = bool(m5["touched"] or zn.get("touched"))
    entry = price if (touched and m5["beyond"] >= 0) else z      # AL-da ENTRY = cari qiymət
    plan = plan_levels(ana, side, z, entry)
    kind = (state.get("dc") or {}).get("kind", "strong")
    skp = skeptic(df, ana, zn, scan, news, plan, m5, touched, state, t)
    r = {"kind": kind, "m5": m5, "plan": plan, "skp": skp, "touched": touched, "entry": entry, "q": None, "parts": None,
         "sv": scan_view(scan, side), "terminal": skp["terminal"]}
    if skp["veto"]:
        r.update(dec="KEÇ", why="; ".join(skp["veto"]))
        return r
    if ZONE_AL and m5["touched"] and m5["confirm"] and 0 <= m5["beyond"] <= MAX_PRICE_DRIFT:
        q, parts = quality100(ana, zn, plan, scan, news, m5, kind)
        r["q"], r["parts"] = q, parts
        need = MIN_QUALITY + (8 if ana["trends"]["H4"] == ("SELL" if side == "BUY" else "BUY") else 0)
        if q >= need:
            r.update(dec="AL", why="M5 şam zonadan " + ("yuxarı" if side == "BUY" else "aşağı") + " güclü bağlandı"
                     if m5["strong"] else "M5 şam zonadan " + ("yuxarı" if side == "BUY" else "aşağı") + " bağlandı")
        else:
            r.update(dec="GÖZLƏ", why=f"keyfiyyət balı {q}/100 (minimum {need})")
    elif not m5["touched"]:
        r.update(dec="GÖZLƏ", why=f"qiymət zonaya çatmayıb ({abs(price - z):.1f}$ aralıq)")
    elif not m5["approach"]:
        r.update(dec="GÖZLƏ", why="qiymət zonaya əks tərəfdən yaxınlaşıb (qırılmadır, reaksiya deyil); geri test gözlənilir")
    elif ana["trends"]["M5"] == ("SELL" if side == "BUY" else "BUY"):
        r.update(dec="GÖZLƏ", why=f"M15 {side}, M5 hələ əks istiqamətdədir; M5 təsdiqi gözlənilir")
    else:
        r.update(dec="GÖZLƏ", why="M5 təsdiqi gözlənilir")
    return r


# ---------------- TELEGRAM MESAJLARI (vahid format) ----------------
def zone_name(zn):
    return zn.get("name") or ("BUY ZONE" if zn["side"] == "BUY" else "SELL ZONE")


def fmt_al(zn, ana, r, sid, price, why):
    side = zn["side"]
    sl, tp1, tp2 = levels_for(side, price, r["plan"])
    tr = ana["trends"]
    txt = f"{'🟢' if side == 'BUY' else '🔴'} GOLD {side}  #{sid}\n\n"
    txt += f"ENTRY:  {price:.2f}\nSL:     {sl:.2f}\nTP1:    {tp1:.2f}\nTP2:    {tp2:.2f}\n\n"
    k = r.get("kind", "strong")
    m15t = f"M15 {side}" if k == "strong" else (f"M15 zəif {side}" if k == "weak" else "M15 diapazon (zonadan reaksiya)")
    txt += (f"Trend: {m15t} (H1 {ARROW[tr['H1']]}, H4 {ARROW[tr['H4']]})\nTəsdiq: M5 {side}\n"
            f"Zona: Təsdiqləndi ({zn['price']:.2f})\nScanner: {r['sv']}\nSkeptic: Keçdi\n\n")
    txt += f"Keyfiyyət: {r['q']}/100\nSəbəb: {why}\n"
    notes = r["skp"]["notes"]
    if notes:
        txt += "🧐 " + "; ".join(notes) + "\n"
    txt += "TP1 vurulanda SL girişə çəkilir."
    return txt


def fmt_wait(zn, why, r=None, note=None):
    buy = zn["side"] == "BUY"
    touched = bool(r and r["touched"])
    txt = "🟡 GOLD GÖZLƏ\n\n"
    txt += f"İstiqamət: {zn['side']}\n"
    txt += f"Zona: {zn['price']:.2f} (SL {zn['sl']:.2f} | TP1 {zn['tp1']:.2f} | TP2 {zn['tp2']:.2f})\n"
    txt += f"Təsdiq: {'Zonaya çatıb, M5 təsdiqi hələ yoxdur' if touched else 'Hələ yoxdur'}\n\n"
    txt += f"Səbəb: {why}.\n"
    if note:
        txt += note + "\n"
    txt += (f"AL: {'yaşıl' if buy else 'qırmızı'} M5 şam {zn['price']:.2f}-dən {'yuxarı' if buy else 'aşağı'} bağlananda. "
            f"Ləğv: {zn['inval']:.2f}-dən {'aşağı' if buy else 'yuxarı'} bağlanarsa.")
    return txt


def fmt_skip(zn, why, final=True):
    txt = "🔴 GOLD KEÇ\n\n"
    txt += f"İstiqamət: {zn['side']}\nZona: {zn['price']:.2f}\n\n"
    txt += f"Səbəb: {why}.\n"
    txt += "Bu siqnal artıq aktiv deyil." if final else "Risk aradan qalxana qədər girmə."
    return txt


def fmt_cancel(zn, reason):
    if zn.get("al_sent"):
        return (f"🔴 GOLD KEÇ\n\nİstiqamət: {zn['side']}\nZona: {zn['price']:.2f}\n\n"
                f"Səbəb: {reason}.\nAL ləğv olundu. Giriş etmisənsə SL qaydasına bax, yeni giriş yoxdur.")
    return fmt_skip(zn, reason, final=True)


def fmt_status(dec, direction, reason, extra=""):
    return (f"{'🟡' if dec == 'GÖZLƏ' else '🔴'} GOLD {dec}\n\nİstiqamət: {direction or 'yoxdur'}\n\n"
            f"Səbəb: {reason}" + (("\n" + extra) if extra else ""))


def register_open(state, zn, price, plan, t, q):
    sid = state["next_id"]
    state["next_id"] = sid + 1
    state["open"].append({
        "id": sid, "ts": str(t), "side": zn["side"], "label": zone_name(zn), "zone": float(zn["price"]),
        "entry": float(price), "tp1_notified": False, "sl_d": float(plan["sl"]), "tp1_d": float(plan["tp1"]),
        "tp2_d": float(plan["tp2"]), "score": int(q or 0),
    })
    return sid


# ---------------- ƏSAS QƏRAR MƏRKƏZİ ----------------
def update_zones(state, df, ana, t, allow_new=True):
    dc = state.setdefault("dc", {})
    zones = state.setdefault("zones", [])
    seen = state.setdefault("zone_seen", {})
    price = ana["price"]
    last = df.iloc[-1]
    scan = scanner(df, ana)
    news = newsreader(t, state)

    def emit(text, chart=None):
        ok = False
        if chart is not None:
            try:
                ok = send_photo(make_chart_pro(df, ana, **chart), text)
            except Exception as e:
                print("Şəkil hazırlanmadı:", e)
        if not ok:
            ok = send(text)
        if ok:
            dc["last_msg_ts"] = str(t)
        return bool(ok)

    def touched_now(zp):
        return float(last.low) - ZONE_ALERT_DIST <= zp <= float(last.high) + ZONE_ALERT_DIST

    def do_al(zn, r, why):
        sid = state["next_id"]
        risk = {k: r["plan"][k] for k in ("sl", "tp1", "tp2")}
        text = fmt_al(zn, ana, r, sid, price, why)
        if emit(text, chart=dict(side=zn["side"], entry=price, zone=zn["price"], title=zone_name(zn) + " AL", risk=risk)):
            register_open(state, zn, price, r["plan"], t, r["q"])
            zn["al_sent"], zn["kec_ann"] = True, False
            dc["lock"] = {"side": zn["side"], "until": str(t + pd.Timedelta(minutes=AL_LOCK_MIN))}
            return True
        return False

    # 1) istiqamət: M15 əsas, zəif istiqamət ayrıca (hysteresis ilə)
    raw, rkind, why_dir = m15_direction(ana)
    lock = dc.get("lock")
    if lock:
        if pd.Timestamp(lock["until"]) > t:
            raw, rkind, why_dir = lock["side"], "strong", "AL aktivdir"
        else:
            dc.pop("lock", None)
    rawk = f"{raw}|{rkind}"
    if rawk == dc.get("dirk", "NONE|strong"):
        dc["cand"], dc["cand_cnt"] = None, 0
    else:
        dc["cand_cnt"] = dc.get("cand_cnt", 0) + 1 if dc.get("cand") == rawk else 1
        dc["cand"] = rawk
        if dc["cand_cnt"] >= DIR_CONFIRM_RUNS or dc.get("dirk") is None:
            dc["dirk"], dc["cand"], dc["cand_cnt"] = rawk, None, 0
    direction, kind = dc.get("dirk", "NONE|strong").split("|")
    direction = None if direction == "NONE" else direction
    dc["kind"], dc["dir"], dc["why"] = kind, direction, why_dir
    allowed = ("BUY", "SELL") if direction == "RANGE" else ((direction,) if direction else ())
    dlabel = dir_label(direction, kind)

    # 2) mövcud zonalar
    keep = []
    for zn in zones:
        zt = pd.Timestamp(zn["ts"])
        after = df[df.index > zt]
        buy = zn["side"] == "BUY"
        reason = None
        if len(after):
            hit = (after["close"] < zn["inval"]) if buy else (after["close"] > zn["inval"])
            if hit.any():
                bt = after.index[hit][0]
                reason = f"Zona etibarsızdır: M5 şam {bt.strftime('%H:%M')} UTC-də {zn['inval']:.2f}-dən {'aşağı' if buy else 'yuxarı'} bağlandı{lag_text(bt)}"
        if reason is None and (t - zt) > pd.Timedelta(hours=ZONE_EXPIRE_HOURS):
            reason = f"Zonanın müddəti bitdi ({ZONE_EXPIRE_HOURS} saat)"
        if reason is None and abs(price - zn["price"]) > ZONE_RUNAWAY:
            reason = "Qiymət zonadan çox uzaqlaşıb"
        if reason is None and allow_new and not zn.get("al_sent") and zn["side"] not in allowed:
            reason = "Bazar istiqaməti dəyişib, zona etibarsızdır"
        if reason:
            emit(fmt_cancel(zn, reason))
            seen[zn["key"]] = str(t)
            if zn.get("al_sent"):
                dc.pop("lock", None)
            continue

        if allow_new and not zn.get("al_sent"):
            r = eval_zone(state, df, ana, zn, scan, news, t)
            if r["terminal"]:                                 # gecikmiş zona: KEÇ + silinir
                emit(fmt_skip(zn, r["why"], final=True))
                seen[zn["key"]] = str(t)
                continue
            vet = r["skp"]["veto"]
            dec, why = r["dec"], r["why"]
            for v_ in (vet or ([] if dec == "AL" else [dec + ": " + why])):
                bump(state, ("veto: " + _norm(v_)) if vet else (_norm(v_) if dec == "AL" else _norm(v_)))
            if dec == "AL":
                bump(state, "AL")
            if zn.get("latch"):
                if vet:
                    zn["latch"], zn["clear_cnt"] = vet, 0
                else:
                    zn["clear_cnt"] = zn.get("clear_cnt", 0) + 1
                    if zn["clear_cnt"] >= CLEAR_RUNS:
                        zn["latch"] = []
                    else:
                        dec, why = "KEÇ", "risk hələ tam aradan qalxmayıb"
            elif vet:
                zn["latch"], zn["clear_cnt"] = vet, 0
            near = abs(price - zn["price"]) <= 3 * ZONE_ALERT_DIST
            tn = touched_now(zn["price"])
            if dec == "AL":
                do_al(zn, r, why)
            elif dec == "KEÇ" and not zn.get("kec_ann") and (tn or near):
                if emit(fmt_skip(zn, why, final=False)):
                    zn["kec_ann"] = True
            elif dec != "KEÇ" and zn.get("kec_ann") and (tn or near):
                if emit(fmt_wait(zn, why, r, note="✅ Risk aradan qalxdı.")):
                    zn["kec_ann"] = False
            elif dec == "GÖZLƏ" and tn and not zn.get("touched"):
                emit(fmt_wait(zn, why, r))
            if tn:
                zn["touched"] = True
            zn["last_dec"] = dec
        keep.append(zn)

    # 3) yeni zonalar: yalnız M15 istiqamətinə uyğun
    blocked = []
    if allow_new and allowed:
        active = {z["key"] for z in keep}
        diag = {}
        built = build_zones(ana, diag)
        if diag.get("rr"):
            bump(state, "zona yoxdur: risk/mükafat 1:1.5-dən aşağı", diag["rr"])
        if diag.get("bal"):
            bump(state, "zona yoxdur: zona balı aşağı", diag["bal"])
        if not built:
            bump(state, "zona yoxdur: yaxında səviyyə yoxdur")
        for c in built:
            if c["side"] not in allowed or c["key"] in active:
                continue
            ls = seen.get(c["key"])
            if ls and (t - pd.Timestamp(ls)) < pd.Timedelta(minutes=ZONE_REPEAT_MIN):
                continue
            if sum(1 for z in keep if z["side"] == c["side"]) >= ZONE_MAX_PER_SIDE:
                continue
            c["ts"] = str(t)
            r = eval_zone(state, df, ana, c, scan, news, t)
            if r["terminal"]:
                seen[c["key"]] = str(t)
                continue
            vk = dc.setdefault("veto_keys", {})
            for v_ in (r["skp"]["veto"] or ([] if r["dec"] == "AL" else [r["dec"] + ": " + r["why"]])):
                bump(state, ("veto: " + _norm(v_)) if r["skp"]["veto"] else _norm(v_))
            if r["dec"] == "AL":
                bump(state, "AL")
            if r["skp"]["veto"]:
                vk[c["key"]] = {"reasons": r["skp"]["veto"], "clear": 0, "price": c["price"], "side": c["side"], "ts": str(t)}
                blocked.append((c, r["skp"]["veto"]))
                continue
            after_clear = False
            if c["key"] in vk:
                vk[c["key"]]["clear"] += 1
                if vk[c["key"]]["clear"] < CLEAR_RUNS:
                    blocked.append((c, vk[c["key"]]["reasons"]))
                    continue
                vk.pop(c["key"], None)
                after_clear = True
            c.update(touched=touched_now(c["price"]), al_sent=False, last_dec=r["dec"], latch=[])
            if r["dec"] == "AL":
                if do_al(c, r, r["why"]):
                    seen[c["key"]] = str(t)
                    keep.append(c)
                continue
            chart = dict(side=c["side"], entry=c["price"], zone=c["price"], title=zone_name(c), entry_label="Zona",
                         risk={"sl": c["sl_d"], "tp1": abs(c["tp1"] - c["price"]), "tp2": abs(c["tp2"] - c["price"])})
            if emit(fmt_wait(c, r["why"], r, note="✅ Risk aradan qalxdı." if after_clear else None), chart=chart):
                seen[c["key"]] = str(t)
                keep.append(c)

    # 3b) M5 EMA pullback girişi (yalnız aydın M15 trendində)
    if allow_new and kind == "strong" and direction in ("BUY", "SELL"):
        c = ema_candidate(df, ana, direction)
        ls = seen.get("EMA:" + direction)
        if c and not (ls and (t - pd.Timestamp(ls)) < pd.Timedelta(minutes=45)):
            c["ts"] = str(t)
            r = eval_zone(state, df, ana, c, scan, news, t)
            if r["dec"] == "AL" and not r["terminal"]:
                if do_al(c, r, "M5 EMA20 geri çəkilməsi + təsdiq şamı"):
                    bump(state, "AL")
                    seen[c["key"]] = str(t)
            elif r["skp"]["veto"]:
                for v_ in r["skp"]["veto"]:
                    bump(state, "veto(pullback): " + _norm(v_))

    state["zones"] = keep

    # 4) uzun müddət mesaj yoxdursa: qısa vəziyyət
    if allow_new:
        lm = dc.get("last_msg_ts")
        if (not lm) or (t - pd.Timestamp(lm)) >= pd.Timedelta(minutes=ZONE_HEARTBEAT_MIN):
            extra = "" if news.get("ok", True) else "⚠️ Xəbər məlumatı yoxdur."
            ft = funnel_top(state, 3)
            extra = (extra + "\n" if extra else "") + ("📊 Bu gün bloklayıcılar:\n" + ft if ft else "")
            if news["veto"]:
                emit(fmt_status("KEÇ", dlabel, "xəbər riski: " + news["text"], extra))
            elif direction is None:
                cand = (dc.get("cand") or "").split("|")[0]
                emit(fmt_status("GÖZLƏ", None, (f"{cand} istiqaməti təsdiqlənir" if cand in ("BUY", "SELL") else why_dir), extra))
            elif (not keep) and blocked:
                bz, br = blocked[0]
                emit(fmt_status("KEÇ", dlabel, f"{zone_name(bz)} {bz['price']:.2f}: {'; '.join(br)}", extra))
            elif keep:
                lines = "\n".join(f"• {zone_name(z)} {z['price']:.2f} | SL {z['sl']:.2f} | TP1 {z['tp1']:.2f} | TP2 {z['tp2']:.2f} | {z.get('last_dec', 'GÖZLƏ')}"
                                  for z in sorted(keep, key=lambda z: -z["price"]))
                emit(fmt_status("GÖZLƏ", dlabel, "aktiv zonalar gözlənilir", lines + ("\n" + extra if extra else "")))
            else:
                diag = {}
                build_zones(ana, diag)
                why = ", ".join(x for x in (
                    f"{diag['rr']} səviyyə risk/mükafata görə" if diag.get("rr") else "",
                    f"{diag['bal']} səviyyə bal görə" if diag.get("bal") else "") if x) or "yaxında güclü səviyyə yoxdur"
                emit(fmt_status("GÖZLƏ", dlabel, f"keyfiyyətli zona yoxdur ({why})", extra))


# ---------------- ƏSAS DÖVRƏ ----------------
def _run(state):
    full, now, src = get_m5()
    df = full.iloc[-1500:]
    t = df.index[-1]
    closed_ago = (now - (t + pd.Timedelta(minutes=5))).total_seconds() / 60
    print(f"Versiya {BOT_VERSION} | profil {PROFILE} | zona bal≥{MIN_SCORE} | keyfiyyət≥{MIN_QUALITY} | son şam {t} | {src}")

    process_open(df, state)
    if weekend(t):
        print("Bazar bağlıdır.")
        return
    try:
        ana = analyze(full)
    except Exception as e:
        print("Analiz xətası:", e)
        return
    nb = news_block(t + pd.Timedelta(minutes=5), state)
    if nb and state.get("news_sent") != str(nb[0]):
        if send(fmt_status("KEÇ", (state.get("dc") or {}).get("dir"), f"{nb[1]} xəbəri ətrafındadır, yeni siqnal verilmir")):
            state["news_sent"] = str(nb[0])
    allow_new = not (nb or in_blackout(t) or closed_ago > FRESH_ENTRY_MIN)
    if not allow_new:
        bump(state, "yeni siqnal bağlı: " + ("xəbər" if nb else "qeyri-işlək seans" if in_blackout(t) else "məlumat köhnədir"))
    update_zones(state, df, ana, t, allow_new)
    nosignal_report(state, t)
    if not allow_new:
        print("Yeni siqnal verilmir (xəbər, qeyri-işlək seans və ya köhnə məlumat).")


def run_replay(days=10):
    """Aktiv zona strategiyasını tarixi məlumatda şam-şam işlədir. Telegram-a HEÇ NƏ göndərilmir."""
    import contextlib
    g = globals()
    full, _, _ = get_m5()
    chunks = int(os.environ.get("REPLAY_CHUNKS", "1"))
    for _ in range(chunks - 1):
        end = (full.index[0] - pd.Timedelta(minutes=1)).strftime("%Y-%m-%d %H:%M:%S")
        time.sleep(8)
        try:
            older = from_twelve(end_date=end)
        except Exception as e:
            print("Tarix yüklənmədi:", e)
            break
        if older.empty:
            break
        full = pd.concat([older, full])
        full = full[~full.index.duplicated()].sort_index()
    if chunks > 1:
        days = max(days, len(full) // 288)

    keep = {k: g[k] for k in ("send", "send_photo", "make_chart_pro", "get_m5", "newsreader", "news_block")}
    real_send = keep["send"]
    state = {"next_id": 1, "open": [], "closed": []}
    cur = {"i": 0, "t": None}
    errs = {"n": 0, "first": None}
    g["send"] = lambda x: True
    g["send_photo"] = lambda b, c: True
    g["make_chart_pro"] = lambda *a, **k: None
    g["newsreader"] = lambda t, st=None: {"veto": False, "soon": False, "ok": True, "text": "replay"}
    g["news_block"] = lambda ts, st=None: None
    g["get_m5"] = lambda: (full.iloc[max(0, cur["i"] + 1 - 5000):cur["i"] + 1], cur["t"], "replay")
    start = max(len(full) - days * 288, 1600)
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            for i in range(start, len(full)):
                cur["i"], cur["t"] = i, full.index[i] + pd.Timedelta(minutes=6)
                try:
                    _run(state)
                except Exception as e:
                    errs["n"] += 1
                    errs["first"] = errs["first"] or repr(e)[:150]
            cur["i"] = len(full) - 1
            process_open(full.iloc[-1500:], state)
    finally:
        for k, v in keep.items():
            g[k] = v

    cl = sorted(state["closed"], key=lambda r: r.get("closed_ts") or r["ts"])
    n_days = len({str(x)[:10] for x in full.index[start:]}) or 1
    cost = REPLAY_SPREAD + REPLAY_SLIPPAGE + REPLAY_COMMISSION
    nets = [r["gross"] - cost for r in cl]
    eq = peak = dd = 0.0
    for x in nets:
        eq += x
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    gp, gl = sum(x for x in nets if x > 0), -sum(x for x in nets if x < 0)
    cnt = {k: sum(1 for r in cl if r["outcome"] == k) for k in ("TP2", "BE", "SL", "TIME")}
    n_all = len(cl) + len(state["open"])
    lines = [f"🔁 TƏKRAR TEST | profil {PROFILE} | {full.index[start].strftime('%d.%m.%y')}-{full.index[-1].strftime('%d.%m.%y')} ({n_days} gün)"]
    if len(cl) < REPLAY_MIN_TRADES or n_days < REPLAY_MIN_DAYS:
        lines.append(f"⚠️ NƏTİCƏ ETİBARSIZDIR: az məlumat ({len(cl)} bağlanmış siqnal / {n_days} gün; minimum {REPLAY_MIN_TRADES} siqnal və {REPLAY_MIN_DAYS} gün).")
    lines += [
        f"Siqnal sayı: {n_all} ({n_all / n_days:.1f}/gün) | bağlanmış: {len(cl)}",
        f"TP2: {cnt['TP2']} | BE: {cnt['BE']} | SL: {cnt['SL']} | vaxt: {cnt['TIME']}",
        f"Qazanma faizi (xərcdən sonra): {100.0 * sum(1 for x in nets if x > 0) / len(nets):.0f}%" if nets else "Qazanma faizi: -",
        f"Profit Factor: {(gp / gl if gl else float('inf')):.2f} | maksimum drawdown: {dd:.1f}$",
        f"Nəticə: {sum(r['gross'] for r in cl):+.1f}$ xərcsiz | {sum(nets):+.1f}$ xərclə "
        f"(spread {REPLAY_SPREAD}$ + slippage {REPLAY_SLIPPAGE}$ + komissiya {REPLAY_COMMISSION}$ / giriş)",
        "Eyni şamda SL və TP toxunarsa SL (konservativ) sayılır. Xəbər filtri replay-də tətbiq olunmur.",
        f"Xəta: {errs['n']}" + (f" (ilk: {errs['first']})" if errs["first"] else ""),
    ]
    for side in ("BUY", "SELL"):
        sub = [r for r in cl if r["side"] == side]
        if sub:
            lines.append(f"{side}: {len(sub)} giriş, SL {sum(1 for r in sub if r['outcome'] == 'SL')}, "
                         f"nəticə {sum(r['gross'] - cost for r in sub):+.1f}$")
    agg = {}
    for dd in (state.get("funnel") or {}).values():
        for k_, v_ in dd.items():
            agg[k_] = agg.get(k_, 0) + v_
    top_ = sorted(((v_, k_) for k_, v_ in agg.items() if k_ != "AL"), reverse=True)[:6]
    if top_:
        lines.append("Əsas bloklayıcılar (replay, son 7 gün): " + "; ".join(f"{k_} ×{v_}" for v_, k_ in top_))
    lines.append("Bu yalnız keçmiş məlumatdır, gələcəyi göstərmir. Maliyyə məsləhəti deyil.")
    text = "\n".join(lines)
    print(text)
    real_send(text[:3900])


def main():
    missing = [k for k, v in (("TG_TOKEN", TG_TOKEN), ("TG_CHAT_ID", TG_CHAT), ("TD_API_KEY", TD_KEY)) if not v]
    if missing:
        raise SystemExit("Çatışmayan dəyişənlər (.env): " + ", ".join(missing))
    state = load_state()
    try:
        _run(state)
    except RateLimitError as e:
        print("Twelve Data API limiti:", e)
        now = pd.Timestamp.now(tz="UTC")
        la = state.get("rl_alert")
        if not la or (now - pd.Timestamp(la)) >= pd.Timedelta(minutes=RATE_LIMIT_ALERT_MIN):
            if send(f"⚠️ Twelve Data API limitinə çatıldı: {str(e)[:150]}\nLimit açılana qədər yeni siqnal yoxdur."):
                state["rl_alert"] = str(now)
    finally:
        if _SENT:
            state["sent"] = (state.get("sent", []) + _SENT)[-300:]
            _SENT.clear()
        if _TGFAIL:
            state["tg_errors"] = (state.get("tg_errors", []) + _TGFAIL)[-20:]
            _TGFAIL.clear()
        save_state(state)


if __name__ == "__main__":
    if os.environ.get("CHECK") == "1":
        data_check()
        raise SystemExit
    if os.environ.get("REPLAY") == "1":
        run_replay(int(os.environ.get("REPLAY_DAYS", "10")))
        raise SystemExit
    if os.environ.get("LOOP") == "1":
        loop_forever()
        raise SystemExit
    try:
        main()
        if os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch":
            send(f"TEST — BOT İŞLƏYİR — REAL SİQNAL DEYİL\nVersiya {BOT_VERSION} | profil {PROFILE} | keyfiyyət≥{MIN_QUALITY}")
    except Exception as e:
        if os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch" or pd.Timestamp.now(tz="UTC").minute < 5:
            send("XƏTA: " + repr(e)[:400])
        raise
