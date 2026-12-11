"""
GOLD SƏVİYYƏ BOTU — qiymətə ən yaxın BUY və SELL səviyyəsini, SL, TP1, TP2 ilə göndərir.
M15 trend istiqaməti "əsas" kimi işarələnir. AL/GÖZLƏ/KEÇ, xəbər, hesabat, şəkil YOXDUR. Brokerdə avtomatik əməliyyat YOXDUR.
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
BOT_VERSION = "levels-2026-12-11"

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
MIN_SEND_GAP_MIN = 60
MIN_DIR_GAP_MIN = 30
BREAK_MIN_STRENGTH = int(os.environ.get("BREAK_MIN_STRENGTH", "4"))   # qırılma siqnalı üçün səviyyənin minimum gücü
BREAK_MIN_BODY = 0.5        # qırılma şamının gövdəsi diapazonun >=50%-i (fitil deyil)
BREAK_MAX_EXT = 0.6         # qiymət səviyyədən 0.6R-dən çox uzaqlaşıbsa qırılma gecdir
BREAK_COOLDOWN_MIN = 120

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


# ---------------- SƏVİYYƏ PLANI ----------------
def zone_direction(ana):
    """M15 trendi əsasdır. M15 neytraldırsa H1 zəif istiqamət verir."""
    tr = ana["trends"]
    if tr["M15"] in ("BUY", "SELL"):
        return tr["M15"], "M15"
    if tr["H1"] in ("BUY", "SELL"):
        return tr["H1"], "H1 (M15 neytral)"
    return None, ""


def level_plan(ana, side, L):
    """SL = səviyyədən R məsafə kənarda (R = 0.8×ATR15, 5$–20$). TP1/TP2 = növbəti real səviyyələr (TP2 >= 2R)."""
    a15 = ana.get("atr15") or 6.0
    R = min(max(0.8 * a15, ZSL_MIN), 20.0)
    buy = side == "BUY"
    s = 1 if buy else -1
    cands = sorted(abs(l["price"] - L) - LEVEL_BUFFER for l in ana["levels"]
                   if l["strength"] >= 3 and ((l["price"] > L + 1.0) if buy else (l["price"] < L - 1.0)))
    d1 = next((c for c in cands if 1.0 * R <= c <= 2.5 * R), 1.0 * R)
    d2 = next((c for c in cands if max(2.0 * R, d1 + 0.8 * R) <= c <= 4.5 * R), max(2.0 * R, d1 + R))
    return {"side": side, "price": round(L, 2), "sl": round(L - s * R, 2),
            "tp1": round(L + s * d1, 2), "tp2": round(L + s * d2, 2)}


def pick_levels(ana):
    price = ana["price"]
    out = {}
    for side in ("BUY", "SELL"):
        c = [l for l in ana["levels"] if l["strength"] >= ZONE_MIN_STRENGTH and abs(l["price"] - price) <= ZONE_NEAR
             and ((l["price"] < price - 1.0) if side == "BUY" else (l["price"] > price + 1.0))]
        if c:
            lv = min(c, key=lambda l: abs(l["price"] - price))
            p = level_plan(ana, side, float(lv["price"]))
            p["strength"] = int(lv["strength"])
            out[side] = p
    return out


def break_plan(ana, side, level, entry):
    """Qırılma planı: SL səviyyənin əks tərəfində R məsafədə, TP-lər növbəti real səviyyələrdə (TP2 >= 2R)."""
    a15 = ana.get("atr15") or 6.0
    R0 = min(max(0.8 * a15, ZSL_MIN), 20.0)
    buy = side == "BUY"
    s = 1 if buy else -1
    sl = level - s * R0
    risk = max(abs(entry - sl), ZSL_MIN)
    cands = sorted(abs(l["price"] - entry) - LEVEL_BUFFER for l in ana["levels"]
                   if l["strength"] >= 3 and ((l["price"] > entry + 1.0) if buy else (l["price"] < entry - 1.0)))
    d1 = next((c for c in cands if 1.0 * risk <= c <= 2.5 * risk), 1.0 * risk)
    d2 = next((c for c in cands if max(2.0 * risk, d1 + 0.8 * risk) <= c <= 4.5 * risk), max(2.0 * risk, d1 + risk))
    return {"sl": round(sl, 2), "tp1": round(entry + s * d1, 2), "tp2": round(entry + s * d2, 2), "risk": round(risk, 1)}


def check_breakouts(state, df, ana, now):
    """Hər yeni bağlanmış M15 şamında: güclü səviyyə şam gövdəsi ilə qırılıbsa, ayrıca xəbər verir."""
    b15 = closed_bars(df, 15)
    if len(b15) < 3:
        return
    last = str(b15.index[-1])
    first = state.get("brk_last") is None
    if state.get("brk_last") == last:
        return
    state["brk_last"] = last
    if first:
        return
    c, p = b15.iloc[-1], b15.iloc[-2]
    rng = max(float(c.high - c.low), 0.01)
    body = abs(float(c.close - c.open)) / rng
    a15 = ana.get("atr15") or 6.0
    tol = 0.2 * a15
    hits = []
    for l in ana["levels"]:
        if l["strength"] < BREAK_MIN_STRENGTH:
            continue
        L = float(l["price"])
        if p.close <= L and c.close > L + tol and c.close > c.open:
            hits.append(("BUY", L, l["strength"]))
        elif p.close >= L and c.close < L - tol and c.close < c.open:
            hits.append(("SELL", L, l["strength"]))
    if not hits or body < BREAK_MIN_BODY:
        return
    side, L, strength = max(hits, key=lambda h: (h[2], -abs(h[1] - float(c.close))))
    price = ana["price"]
    R0 = min(max(0.8 * a15, ZSL_MIN), 20.0)
    if abs(price - L) > BREAK_MAX_EXT * R0:
        return
    seen = [s for s in state.get("brk_seen", []) if (now - pd.Timestamp(s["t"])) < pd.Timedelta(minutes=BREAK_COOLDOWN_MIN)]
    state["brk_seen"] = seen
    near = [s for s in seen if abs(s["p"] - L) <= 3.0]
    if any(s.get("failed") for s in near):                 # bu səviyyədə saxta qırılma olub: sakitlik
        return
    if any(s["s"] == side for s in near):
        return
    if near:                                               # əks istiqamətdə qırılma olmuşdu -> indi saxta oldu
        prev = near[-1]["s"]
        sent_ok = send(f"⚠️ {prev} QIRILMA SAXTA OLDU: M15 şamı {L:.2f}-dən {'yuxarı' if side == 'BUY' else 'aşağı'} geri qayıtdı\n"
                       f"{prev} planını ləğv et (girmisənsə SL-ə bax). Yeni giriş yoxdur, qiymət diapazon içindədir.\n"
                       f"Bu səviyyə üçün növbəti qırılma xəbəri {BREAK_COOLDOWN_MIN // 60} saat susacaq.")
        if sent_ok:
            seen.append({"t": str(now), "s": side, "p": L, "failed": True})
        return
    pl = break_plan(ana, side, L, price)
    tr = ana["trends"]
    buy = side == "BUY"
    rel = "trendlə" if tr["M15"] == side else ("trendə qarşı, riskli" if tr["M15"] in ("BUY", "SELL") else "trend aydın deyil")
    txt = (f"⚡ {'🟢' if buy else '🔴'} {side} QIRILMA: M15 şamı {L:.2f}-dən {'yuxarı' if buy else 'aşağı'} bağlandı\n"
           f"Giriş ≈ {price:.2f}\nSL {pl['sl']:.2f} | TP1 {pl['tp1']:.2f} | TP2 {pl['tp2']:.2f}\n"
           f"Güc ×{strength} | şam gövdəsi {body * 100:.0f}% | {rel} (M15 {ARROW[tr['M15']]}, H1 {ARROW[tr['H1']]}, H4 {ARROW[tr['H4']]})")
    if send(txt):
        seen.append({"t": str(now), "s": side, "p": L})


def fmt_plan(price, plans, direction, why, ana, other=None):
    """Sadə mesaj: yalnız M15 trendinə uyğun BİR plan."""
    tr = ana["trends"]
    p = plans[direction]
    sell = direction == "SELL"
    dist = abs(p["price"] - price)
    txt = f"{'🔴' if sell else '🟢'} {direction} {p['price']:.2f}\n"
    txt += f"SL {p['sl']:.2f} | TP1 {p['tp1']:.2f} | TP2 {p['tp2']:.2f}\n\n"
    txt += f"Qiymət {price:.2f} (səviyyəyə {dist:.1f}$). M15 {'eniş ↓' if sell else 'yüksəliş ↑'}.\n"
    txt += (f"Qiymət {p['price']:.2f}-ə {'qalxanda' if sell else 'enəndə'}, M5 şamı {'aşağı' if sell else 'yuxarı'} bağlananda "
            f"{'sat' if sell else 'al'}.")
    if tr["H4"] not in ("NEUTRAL", direction):
        txt += "\n⚠️ H4 əks istiqamətdədir, lotu kiçik seç."
    if other and abs(other["price"] - p["price"]) < 8.0:
        txt += f"\n⚠️ Dar diapazon ({min(p['price'], other['price']):.1f}–{max(p['price'], other['price']):.1f}): ortada girmə."
    return txt


def changed(old, new, direction, old_dir):
    if old_dir != direction:
        return True
    a, b = (old or {}).get(direction), new.get(direction)
    if bool(a) != bool(b):
        return True
    return bool(a and b and abs(a["price"] - b["price"]) >= 6.0)


def update_plan(state, ana, t, force=False):
    now = pd.Timestamp(t)
    price = ana["price"]
    raw, why = zone_direction(ana)
    zd = state.setdefault("zdir", {"cur": None, "cand": None, "n": 0, "why": ""})
    if raw == zd["cur"]:
        zd["cand"], zd["n"], zd["why"] = None, 0, why
    else:
        zd["n"] = zd["n"] + 1 if zd["cand"] == raw else 1
        zd["cand"] = raw
        if zd["n"] >= 3:
            zd["cur"], zd["cand"], zd["n"], zd["why"] = raw, None, 0, why
    direction, dwhy = zd["cur"], zd["why"]
    allp = pick_levels(ana)
    if not direction or direction not in allp:
        return
    plans = {direction: allp[direction]}
    other = allp.get("BUY" if direction == "SELL" else "SELL")
    last = state.get("plan") or {}
    gap = (now - pd.Timestamp(last["ts"])) if last.get("ts") else pd.Timedelta(days=1)
    wait_ok = gap >= pd.Timedelta(minutes=MIN_SEND_GAP_MIN)
    dir_ok = last.get("dir") != direction and gap >= pd.Timedelta(minutes=MIN_DIR_GAP_MIN)
    if force or (changed(last.get("plans"), plans, direction, last.get("dir")) and (wait_ok or dir_ok)):
        if send(fmt_plan(price, plans, direction, dwhy, ana, other)):
            state["plan"] = {"plans": plans, "dir": direction, "ts": str(now)}


def _run(state):
    full, now, src = get_m5()
    t = full.index[-1]
    age = (now - (t + pd.Timedelta(minutes=5))).total_seconds() / 60
    print(f"Versiya {BOT_VERSION} | son şam {t} | {src}")
    manual = os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
    if weekend(t) and not manual:
        print("Bazar bağlıdır.")
        return
    if age > MAX_DATA_AGE_MIN and not manual:
        print(f"Məlumat köhnədir ({age:.0f} dəq).")
        return
    ana = analyze(full)
    if manual:
        send(f"TEST — BOT İŞLƏYİR (siqnal deyil). Qiymət {ana['price']:.2f}")
    check_breakouts(state, full, ana, pd.Timestamp(now))
    update_plan(state, ana, t, force=manual)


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
