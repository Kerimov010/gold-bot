"""
GOLD XAUUSD TELEGRAM SİQNAL BOTU — v3.3
Yalnız Telegram siqnalı. Brokerdə avtomatik əməliyyat YOXDUR, MT5 inteqrasiyası YOXDUR.

Mənbə: Twelve Data XAU/USD (M5). M15/H1/H4/D1 yalnız BAĞLANMIŞ M5 şamlarından UTC sərhədləri ilə yığılır.
Siqnal tipləri: LEVEL (səviyyə planı) və BREAKOUT (M15 qırılma). Statuslar:
WAITING, ACTIVE, TP1_HIT, TP2_HIT, SL_HIT, CANCELLED, EXPIRED.
M15 trendi əsas istiqamətdir. Qarşı tərəfin planı "TRENDƏ QARŞI, RİSKLİ" qeydi ilə göstərilir.
Telegram exactly-once zəmanəti YOXDUR.
Rejimlər: (boş)=bir dəfə | CHECK=1 yoxlama | LOOP=1 fasiləsiz | BACKTEST=fayl.csv tarixi sınaq
"""
import copy
import json
import logging
import math
import os
import re
import shutil
import sys
import time
from logging.handlers import RotatingFileHandler
from zoneinfo import ZoneInfo

import pandas as pd
import requests

BOT_VERSION = "v3.4"
STATE_VERSION = 3


# ───────────────────────── Konfiqurasiya ─────────────────────────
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


def _s(*names, default=""):
    """Boş olmayan ilk dəyər. GitHub-da təyin edilməmiş dəyişən boş sətir kimi gəlir."""
    for n in names:
        v = os.environ.get(n, "").strip()
        if v:
            return v
    return default


def _f(*names, default):
    raw = _s(*names, default=str(default))
    try:
        v = float(raw.replace(",", "."))
    except ValueError:
        raise SystemExit(f"Konfiqurasiya xətası: {names[0]} rəqəm olmalıdır, verilən: {raw!r}")
    if not math.isfinite(v):
        raise SystemExit(f"Konfiqurasiya xətası: {names[0]} sonlu rəqəm olmalıdır")
    return v


TG_TOKEN = _s("TG_TOKEN")
TG_CHAT = _s("TG_CHAT_ID")
TD_KEY = _s("TD_API_KEY")
STATE_FILE = _s("STATE_FILE", default="state.json")
LOG_FILE = _s("LOG_FILE", default="bot.log")

ZONE_MIN_STRENGTH = int(_f("ZONE_MIN_STRENGTH", default=3))
ZONE_MAX_PER_SIDE = int(_f("ZONE_MAX_PER_SIDE", default=1))
ZONE_CANCEL_MSG = _s("ZONE_CANCEL_MSG", default="1") == "1"
PLAN_MAX_DIST = _f("ZONE_NEAR", "PLAN_MAX_DIST", default=12)
ZSL_MIN = _f("ZSL_MIN", default=5.0)
SL_ATR_K = _f("SL_ATR_K", default=0.6)
SL_MAX_R = _f("SL_MAX", "SL_MAX_R", default=15.0)
MIN_RR1, MAX_RR1 = _f("MIN_RR1", default=0.8), _f("MAX_RR1", default=2.0)
MIN_RR2, MAX_RR2 = _f("MIN_RR2", default=1.5), _f("MAX_RR2", default=5.0)
LEVEL_BUFFER = 0.5
CLUSTER = 4.0
MAX_ENTRY_DRIFT = _f("MAX_ENTRY_DRIFT", default=3.0)
WAIT_HOURS = _f("ZONE_EXPIRE_HOURS", "WAIT_HOURS", default=6)
ACTIVE_HOURS = _f("ACTIVE_HOURS", default=12)
RUNAWAY = _f("ZONE_RUNAWAY", "RUNAWAY", default=20)
COOLDOWN_MIN = _f("ZONE_REPEAT_MIN", "COOLDOWN_MIN", default=120)
SAME_DIST = _f("ZONE_SAME_DIST", default=3.0)
OPP_DIST = 4.0
MAX_LIVE = int(_f("MAX_LIVE", default=max(3, 2 * ZONE_MAX_PER_SIDE + 1)))
ALLOW_COUNTER = _s("ALLOW_COUNTER", default="1") == "1"
DIR_CONFIRM_RUNS = 2
BREAK_MIN_STRENGTH = int(_f("BREAK_MIN_STRENGTH", default=4))
BREAK_MIN_BODY = 0.5
BREAK_MAX_EXT = 0.6
MAX_CATCHUP = 8
BRK_FAIL_BARS = 4
MAX_DATA_AGE_MIN = _f("MAX_DATA_AGE_MIN", default=20)
MIN_M5_BARS = 300
OUTBOX_MAX_AGE_H = 4
KEEP_TERMINAL_H = 48
NY = ZoneInfo("America/New_York")
RE_ENTRY = _s("RE_ENTRY", default="0") == "1"     # ləğvdən sonra yeni M5 strukturundan giriş (sınaqdan sonra aç)
WATCH_H = 6                                       # ləğvdən sonra yeni struktur neçə saat axtarılır
DEAD_H = 12                                       # ləğv edilmiş giriş səviyyəsi neçə saat təkrar istifadə olunmur
IMPULSE_ATR = 2.0                                 # 30 dəqiqəlik hərəkət >= 2×ATR15: güclü impuls

TF_NAMES = [(5, "M5"), (15, "M15"), (60, "H1"), (240, "H4"), (1440, "D1")]
TF_SPANS = {5: (20, 50), 15: (20, 50), 60: (20, 50), 240: (20, 50), 1440: (5, 10)}
TF_THR = {5: 0.5, 15: 1.0, 60: 2.0, 240: 4.0, 1440: 8.0}
LEVEL_TFS = [(15, 5, 1), (60, 4, 2), (240, 3, 3), (1440, 2, 4)]
ARROW = {"BUY": "↑", "SELL": "↓", "NEUTRAL": "↔"}
STATUS_AZ = {"WAITING": "GÖZLƏYİR", "ACTIVE": "AKTİV", "TP1_HIT": "TP1 VURULDU", "TP2_HIT": "TP2 VURULDU",
             "SL_HIT": "SL VURULDU", "CANCELLED": "LƏĞV EDİLDİ", "EXPIRED": "VAXTI BİTDİ"}
TERMINAL = {"TP2_HIT", "SL_HIT", "CANCELLED", "EXPIRED"}

log = logging.getLogger("goldbot")


def config_errors():
    e = []
    if ZONE_MAX_PER_SIDE < 1:
        e.append("ZONE_MAX_PER_SIDE ən azı 1 olmalıdır")
    if not 0 < ZSL_MIN <= SL_MAX_R:
        e.append("0 < ZSL_MIN <= SL_MAX olmalıdır")
    if not 0 < MIN_RR1 <= MAX_RR1:
        e.append("0 < MIN_RR1 <= MAX_RR1 olmalıdır")
    if not 0 < MIN_RR2 <= MAX_RR2:
        e.append("0 < MIN_RR2 <= MAX_RR2 olmalıdır")
    if min(WAIT_HOURS, ACTIVE_HOURS, PLAN_MAX_DIST, RUNAWAY) <= 0 or min(COOLDOWN_MIN, SAME_DIST) < 0:
        e.append("vaxt və məsafə parametrləri mənfi/sıfır ola bilməz")
    return e


class RateLimitError(RuntimeError):
    pass


class DataError(RuntimeError):
    pass


class LockError(RuntimeError):
    pass


# ───────────────────────── Log və sirlərin gizlədilməsi ─────────────────────────
_PATS = [(re.compile(r"bot\d{6,}:[A-Za-z0-9_\-]{20,}"), "bot***"), (re.compile(r"(apikey=)[^&\s'\"]+", re.I), r"\1***")]


def redact(s):
    s = str(s)
    for sec in (TG_TOKEN, TD_KEY):
        if sec and len(sec) >= 6:
            s = s.replace(sec, "***")
    for p, rep in _PATS:
        s = p.sub(rep, s)
    return s


class _RedactFilter(logging.Filter):
    def filter(self, record):
        record.msg = redact(record.getMessage())
        record.args = ()
        return True


def setup_logging():
    if log.handlers:
        return
    log.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    sh.addFilter(_RedactFilter())
    log.addHandler(sh)
    try:
        fh = RotatingFileHandler(LOG_FILE, maxBytes=500_000, backupCount=2, encoding="utf-8")
        fh.setFormatter(fmt)
        fh.addFilter(_RedactFilter())
        log.addHandler(fh)
    except Exception as e:
        print("Log faylı açılmadı:", redact(e))


# ───────────────────────── Məlumat (Twelve Data) ─────────────────────────
TD_URL = "https://api.twelvedata.com/time_series"


def _td_get(params):
    for attempt in range(3):
        try:
            r = requests.get(TD_URL, params=params, timeout=(5, 20))
        except (requests.Timeout, requests.ConnectionError) as e:
            if attempt < 2:
                time.sleep(2 * (attempt + 1))
                continue
            raise DataError("API bağlantı xətası: " + redact(repr(e))[:150])
        except Exception as e:
            raise DataError("API sorğusu alınmadı: " + redact(repr(e))[:200])
        sc = r.status_code
        if sc == 429:
            raise RateLimitError("HTTP 429 (API limiti)")
        if sc >= 500:
            if attempt < 2:
                time.sleep(2 * (attempt + 1))
                continue
            raise DataError(f"API server xətası: HTTP {sc}")
        if sc != 200:
            raise DataError(f"API HTTP {sc}: {redact(r.text[:120])}")
        try:
            j = r.json()
        except ValueError:
            raise DataError("API cavabı JSON deyil")
        if not isinstance(j, dict):
            raise DataError("API cavabı gözlənilməz formatdadır")
        if j.get("status") == "error" or "values" not in j:
            msg = str(j.get("message", j))[:200]
            code = j.get("code")
            if code == 429 or "credits" in msg.lower() or "limit" in msg.lower():
                raise RateLimitError(msg)
            raise DataError(f"API xətası (code {code}): {msg}")
        vals = j["values"]
        if not isinstance(vals, list) or not vals:
            raise DataError("API boş məlumat qaytardı")
        return vals
    raise DataError("API cavab vermədi")


def from_twelve(end_date=None):
    params = {"symbol": "XAU/USD", "interval": "5min", "outputsize": 5000, "timezone": "UTC", "apikey": TD_KEY}
    if end_date:
        params["end_date"] = end_date
    vals = _td_get(params)
    try:
        df = pd.DataFrame(vals)
        df["datetime"] = pd.to_datetime(df["datetime"])
        if df["datetime"].dt.tz is not None:
            df["datetime"] = df["datetime"].dt.tz_convert("UTC").dt.tz_localize(None)
        for c in ["open", "high", "low", "close"]:
            df[c] = df[c].astype(float)
        out = df[["datetime", "open", "high", "low", "close"]].set_index("datetime").sort_index()
        if out.index.duplicated().any():
            log.warning("API təkrarlanan şamlar qaytardı (%d)", int(out.index.duplicated().sum()))
            out = out[~out.index.duplicated(keep="last")]
        return out
    except (KeyError, ValueError, TypeError) as e:
        raise DataError("API məlumat formatı yanlışdır: " + redact(repr(e))[:120])


def weekend(ts):
    """ts UTC (tz-siz). Qızıl bazarı: cümə 17:00 – bazar 18:00 New York vaxtı bağlıdır (yay/qış vaxtı nəzərə alınır)."""
    t = pd.Timestamp(ts).tz_localize("UTC").tz_convert(NY)
    wd = t.weekday()
    return wd == 5 or (wd == 4 and t.hour >= 17) or (wd == 6 and t.hour < 18)


def _gap_is_weekend(start, end):
    return weekend(start + (end - start) / 2)


def validate_data(df):
    crit, warn = [], []
    cols = df[["open", "high", "low", "close"]]
    if not df.index.is_monotonic_increasing:
        crit.append("şamlar zaman sırasında deyil")
    if df.index.duplicated().any():
        crit.append("təkrarlanan şamlar var")
    if cols.isna().any().any():
        crit.append("boş (NaN) qiymətlər var")
    if (cols <= 0).any().any() or (cols == float("inf")).any().any():
        crit.append("mənfi, sıfır və ya sonsuz qiymət var")
    bad = ((df["high"] < df["low"]) | (df["high"] < df[["open", "close"]].max(axis=1) - 1e-6)
           | (df["low"] > df[["open", "close"]].min(axis=1) + 1e-6)).sum()
    if bad:
        crit.append(f"{int(bad)} şamda OHLC məntiqi pozulub")
    last = float(df["close"].iloc[-1])
    if not (300 <= last <= 20000):
        crit.append(f"XAU/USD qiyməti qeyri-adidir ({last:.2f})")
    if (df.index.minute % 5 != 0).any():
        warn.append("bəzi M5 şamları 5 dəqiqəlik şəbəkəyə uyğun deyil")
    gaps = df.iloc[-600:].index.to_series().diff()
    n = sum(1 for ts, dd in gaps.items() if pd.notna(dd) and dd > pd.Timedelta(minutes=30) and not _gap_is_weekend(ts - dd, ts))
    if n:
        warn.append(f"son 600 şamda {n} boşluq (30 dəq+) var")
    return crit, warn


def get_m5():
    if not TD_KEY:
        raise DataError("TD_API_KEY yoxdur")
    df = from_twelve()
    if df.empty:
        raise DataError("XAU/USD məlumatı boşdur")
    now = pd.Timestamp.now(tz="UTC").tz_localize(None)
    df = df[df.index + pd.Timedelta(minutes=5) <= now]
    if df.empty:
        raise DataError("Bağlanmış M5 şamı yoxdur")
    crit, warn = validate_data(df)
    for w in warn:
        log.warning("Məlumat xəbərdarlığı: %s", w)
    if crit:
        raise DataError("Məlumat yoxlanışı uğursuz: " + "; ".join(crit))
    return df, now


def data_incomplete(df, hours=2):
    tail = df[df.index >= df.index[-1] - pd.Timedelta(hours=hours)]
    for ts, dd in tail.index.to_series().diff().items():
        if pd.isna(dd) or dd <= pd.Timedelta(minutes=10):
            continue
        start = ts - dd
        if _gap_is_weekend(start, ts):
            continue
        if dd <= pd.Timedelta(minutes=75) and 20 <= start.hour <= 22:
            continue
        return True
    return False


def data_age_min(df, now):
    return (now - (df.index[-1] + pd.Timedelta(minutes=5))).total_seconds() / 60


# ───────────────────────── Şamlar və göstəricilər ─────────────────────────
def closed_bars(df, minutes):
    rule = f"{minutes}min"
    bars = pd.DataFrame({
        "open": df["open"].resample(rule).first(), "high": df["high"].resample(rule).max(),
        "low": df["low"].resample(rule).min(), "close": df["close"].resample(rule).last(),
    }).dropna()
    if len(bars) and df.index[0] > bars.index[0]:
        bars = bars.iloc[1:]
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


def tf_trend(df, minutes):
    b = closed_bars(df, minutes)
    fast, slow = TF_SPANS[minutes]
    if len(b) < slow + 5:
        return "NEUTRAL"
    c = b["close"]
    gap = c.ewm(span=fast).mean().iloc[-1] - c.ewm(span=slow).mean().iloc[-1]
    if gap > TF_THR[minutes]:
        return "BUY"
    if gap < -TF_THR[minutes]:
        return "SELL"
    return "NEUTRAL"


# ───────────────────────── Səviyyələr (look-ahead YOXDUR) ─────────────────────────
def pivots_tf(df, minutes, n, w):
    """Pivot i yalnız i+n şamı bağlandıqdan sonra təsdiqlənir."""
    b = closed_bars(df, minutes)
    if len(b) < 2 * n + 1:
        return []
    hi, lo, idx = b["high"].values, b["low"].values, b.index
    out = []
    for i in range(n, len(b) - n):
        conf = idx[i + n] + pd.Timedelta(minutes=minutes)
        if hi[i] > hi[i - n:i].max() and hi[i] >= hi[i + 1:i + n + 1].max():
            out.append((float(hi[i]), w, "high", minutes, idx[i], conf))
        if lo[i] < lo[i - n:i].min() and lo[i] <= lo[i + 1:i + n + 1].min():
            out.append((float(lo[i]), w, "low", minutes, idx[i], conf))
    return out


def collect_points(df):
    pts = []
    for minutes, n, w in LEVEL_TFS:
        pts += pivots_tf(df, minutes, n, w)
    return pts


def _session_complete(g, start, end, min_bars, max_gap_min, edge_min):
    if len(g) < min_bars:
        return False
    if g.index[0] > start + pd.Timedelta(minutes=edge_min):
        return False
    if g.index[-1] + pd.Timedelta(minutes=5) < end - pd.Timedelta(minutes=edge_min):
        return False
    if len(g) > 1 and g.index.to_series().diff().max() > pd.Timedelta(minutes=max_gap_min):
        return False
    return True


def day_levels(df):
    """Sonuncu TAM əvvəlki gün və bu günün Asiya sessiyası (yalnız 07:00 UTC-dən sonra)."""
    out = []
    last = df.index[-1]
    today = last.floor("1D")
    recent = df[(df.index >= today - pd.Timedelta(days=4)) & (df.index < today)]
    for day in sorted({t.floor("1D") for t in recent.index}, reverse=True):
        g = recent[recent.index.floor("1D") == day]
        if _session_complete(g, day, day + pd.Timedelta(days=1), 240, 90, 180):
            conf = day + pd.Timedelta(days=1)
            out.append((float(g["high"].max()), 3, "high", 1440, g["high"].idxmax(), conf))
            out.append((float(g["low"].min()), 3, "low", 1440, g["low"].idxmin(), conf))
            break
    if last >= today + pd.Timedelta(hours=7):
        asia = df[(df.index >= today) & (df.index < today + pd.Timedelta(hours=7))]
        if _session_complete(asia, today, today + pd.Timedelta(hours=7), 72, 30, 60):
            conf = today + pd.Timedelta(hours=7)
            out.append((float(asia["high"].max()), 2, "high", 60, asia["high"].idxmax(), conf))
            out.append((float(asia["low"].min()), 2, "low", 60, asia["low"].idxmin(), conf))
    return out


def cluster_levels(pts, gap=CLUSTER):
    pts = sorted(pts, key=lambda x: x[0])
    out, grp = [], []

    def flush(g):
        if not g:
            return
        best, count = {}, {}
        for x in g:
            best[x[3]] = max(best.get(x[3], 0), x[1])
            count.setdefault(x[3], set()).add((x[2], x[4]))
        # eyni zirvə müxtəlif taymfreymlərdə təkrar "toxunuş" sayılmır
        repeats = max(len(v) for v in count.values()) - 1
        out.append({"price": sum(x[0] for x in g) / len(g), "strength": sum(best.values()) + min(repeats, 3),
                    "n": len(g), "last_ts": max(x[4] for x in g),
                    "first_conf": min(x[5] for x in g), "last_conf": max(x[5] for x in g)})

    for p in pts:
        if grp and p[0] - grp[0][0] > gap:
            flush(grp)
            grp = []
        grp.append(p)
    flush(grp)
    return out


def asof_levels(points, t):
    return cluster_levels([p for p in points if p[5] <= t])


def level_touches(df, price, since):
    seg = df[df.index > since + pd.Timedelta(minutes=60)]
    if seg.empty:
        return 0
    hit = ((seg["low"] <= price + 0.5) & (seg["high"] >= price - 0.5)).values
    return int((hit[1:] & ~hit[:-1]).sum()) + (1 if hit[0] else 0)


def analyze(df):
    if len(df) < MIN_M5_BARS:
        raise DataError(f"kifayət qədər məlumat yoxdur ({len(df)} şam)")
    price = float(df["close"].iloc[-1])
    trends = {name: tf_trend(df, m) for m, name in TF_NAMES}
    levels = cluster_levels(collect_points(df) + day_levels(df))
    for l in levels:
        l["touches"] = level_touches(df, l["price"], l["last_ts"])
        l["fresh"] = l["touches"] == 0
    return {"price": price, "trends": trends, "levels": levels, "atr15": atr_abs(df), "ts": df.index[-1]}


def zone_direction(ana):
    tr = ana["trends"]
    if tr["M15"] in ("BUY", "SELL"):
        return tr["M15"]
    if tr["H1"] in ("BUY", "SELL"):
        return tr["H1"]
    return None


# ───────────────────────── SL/TP ─────────────────────────
def _targets(ana, side, ref, risk):
    buy = side == "BUY"
    cands = sorted(abs(l["price"] - ref) - LEVEL_BUFFER for l in ana["levels"]
                   if l["strength"] >= 3 and ((l["price"] > ref + 1.0) if buy else (l["price"] < ref - 1.0)))
    d1 = next((c for c in cands if MIN_RR1 * risk <= c <= MAX_RR1 * risk), None)
    if d1 is None:
        return None
    d2 = next((c for c in cands if c >= max(MIN_RR2 * risk, d1 + 0.5 * risk) and c <= MAX_RR2 * risk), None)
    if d2 is None:
        return None
    s = 1 if buy else -1
    return round(ref + s * d1, 2), round(ref + s * d2, 2), d1 / risk, d2 / risk


def level_risk(ana):
    a15 = ana.get("atr15") or 6.0
    return min(max(SL_ATR_K * a15, ZSL_MIN), SL_MAX_R)


def make_level_plan(ana, side, L):
    s = 1 if side == "BUY" else -1
    R = level_risk(ana)
    t = _targets(ana, side, L, R)
    if not t:
        return None
    tp1, tp2, rr1, rr2 = t
    plan = {"entry": round(L, 2), "sl": round(L - s * R, 2), "tp1": tp1, "tp2": tp2, "R": round(R, 2),
            "rr1": round(rr1, 2), "rr2": round(rr2, 2)}
    return plan if plan_valid(side, plan) else None


def make_break_plan(ana, side, level, entry):
    a15 = ana.get("atr15") or 6.0
    s = 1 if side == "BUY" else -1
    sl = level - s * min(max(0.5 * a15, ZSL_MIN), SL_MAX_R)
    risk = s * (entry - sl)
    if risk <= 0 or risk > SL_MAX_R:          # SL_MAX faktiki girişə görə də keçilmir
        return None
    t = _targets(ana, side, entry, risk)
    if not t:
        return None
    tp1, tp2, rr1, rr2 = t
    plan = {"entry": round(entry, 2), "sl": round(sl, 2), "tp1": tp1, "tp2": tp2, "R": round(risk, 2),
            "rr1": round(rr1, 2), "rr2": round(rr2, 2)}
    return plan if plan_valid(side, plan) else None


def actual_rr(side, entry, sl, tp1, tp2):
    buy = side == "BUY"
    risk = (entry - sl) if buy else (sl - entry)
    d1 = (tp1 - entry) if buy else (entry - tp1)
    d2 = (tp2 - entry) if buy else (entry - tp2)
    if risk <= 0 or d1 <= 0 or d2 <= d1:
        return None
    return {"risk": risk, "rr1": d1 / risk, "rr2": d2 / risk}


def plan_valid(side, p):
    if side == "BUY":
        ok = p["sl"] < p["entry"] < p["tp1"] < p["tp2"]
    else:
        ok = p["sl"] > p["entry"] > p["tp1"] > p["tp2"]
    return bool(ok and p["rr2"] >= MIN_RR2 and p["rr1"] >= MIN_RR1)


# ───────────────────────── State ─────────────────────────
def new_state():
    return {"v": STATE_VERSION, "seq": 0, "signals": [], "outbox": [], "sent_keys": [], "cool": [],
            "dir": {"cur": None, "cand": None, "n": 0}, "brk_last": None, "fail_streak": 0, "pause_until": None, "rescan": [], "watch": [], "dead": [], "re_bar": {},
            "created": str(pd.Timestamp.now(tz="UTC"))}


def _read_json(path):
    with open(path, encoding="utf-8") as f:
        d = json.load(f)
    if not isinstance(d, dict):
        raise ValueError("state obyekt deyil")
    if d.get("v") == STATE_VERSION:
        for k in ("signals", "outbox", "sent_keys", "cool"):
            if not isinstance(d.get(k), list):
                raise ValueError(f"state sahəsi pozulub: {k}")
    return d


def load_state(path=None):
    """(state, xəbərdarlıqlar). Bərpa mümkün deyilsə yeni siqnallar müvəqqəti dayandırılır."""
    path = path or STATE_FILE
    warns = []
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    stamp = pd.Timestamp.now(tz="UTC").strftime("%Y%m%d-%H%M%S")
    st = None
    if os.path.exists(path):
        try:
            st = _read_json(path)
            if st.get("v") != STATE_VERSION:
                shutil.copyfile(path, f"{path}.old-format-{stamp}")
                warns.append("state köhnə formatda idi, nüsxəsi saxlanıldı")
                st = None
        except Exception as e:
            shutil.copyfile(path, f"{path}.corrupt-{stamp}")
            warns.append(f"state faylı zədələnib ({redact(repr(e))[:80]}), nüsxəsi saxlanıldı")
            st = None
    if st is None and os.path.exists(path + ".bak"):
        try:
            b = _read_json(path + ".bak")
            if b.get("v") == STATE_VERSION:
                st = b
                warns.append("state ehtiyat nüsxədən (.bak) bərpa olundu")
        except Exception:
            pass
    if st is None:
        st = new_state()
        if warns:
            until = pd.Timestamp.now(tz="UTC").tz_localize(None) + pd.Timedelta(minutes=COOLDOWN_MIN)
            st["pause_until"] = str(until)
            warns.append(f"yeni boş state yaradıldı; təkrar siqnal olmasın deyə {COOLDOWN_MIN:g} dəq yeni siqnal verilməyəcək. "
                         "Əvvəlki siqnallar izlənmir")
    for k, v in new_state().items():
        st.setdefault(k, v)
    return st, warns


def save_state(st, path=None):
    path = path or STATE_FILE
    cut = pd.Timestamp.now(tz="UTC").tz_localize(None) - pd.Timedelta(hours=KEEP_TERMINAL_H)
    st["signals"] = [s for s in st["signals"] if not (s["status"] in TERMINAL or s.get("closed")) or pd.Timestamp(s.get("end_ts") or s["created"]) > cut][-300:]
    st["sent_keys"] = st["sent_keys"][-600:]
    st["saved_at"] = str(pd.Timestamp.now(tz="UTC"))
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=1, default=str)
        f.flush()
        os.fsync(f.fileno())
    if os.path.exists(path):
        try:
            _read_json(path)
            shutil.copyfile(path, path + ".bak")
        except Exception:
            pass
    os.replace(tmp, path)


class StateLock:
    def __init__(self, path, timeout=60):
        self.path = path + ".lock"
        self.timeout = timeout
        self.fh = None
        self.mode = None

    def __enter__(self):
        d = os.path.dirname(self.path)
        if d:
            os.makedirs(d, exist_ok=True)
        t0 = time.time()
        try:
            import fcntl
            self.fh = open(self.path, "a+")
            while True:
                try:
                    fcntl.flock(self.fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    self.mode = "flock"
                    return self
                except OSError:
                    if time.time() - t0 > self.timeout:
                        self.fh.close()
                        raise LockError("state kilidi alınmadı (başqa proses işləyir)")
                    time.sleep(0.5)
        except ImportError:
            while True:
                try:
                    fd = os.open(self.path + ".x", os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                    os.close(fd)
                    self.mode = "excl"
                    return self
                except FileExistsError:
                    try:
                        if time.time() - os.path.getmtime(self.path + ".x") > 600:
                            os.remove(self.path + ".x")
                            continue
                    except OSError:
                        pass
                    if time.time() - t0 > self.timeout:
                        raise LockError("state kilidi alınmadı (başqa proses işləyir)")
                    time.sleep(0.5)

    def __exit__(self, *a):
        if self.mode == "flock" and self.fh:
            import fcntl
            fcntl.flock(self.fh, fcntl.LOCK_UN)
            self.fh.close()
        elif self.mode == "excl":
            try:
                os.remove(self.path + ".x")
            except OSError:
                pass


# ───────────────────────── Telegram + outbox ─────────────────────────
def tg_send(text):
    """True: çatdırıldı | False: göndərilmədi | "rejected": mesaj qəbul edilmir (400) | "unknown": nəticə bilinmir.
    Nəticə bilinmirsə dərhal təkrar göndərilmir."""
    if not (TG_TOKEN and TG_CHAT):
        log.warning("Telegram konfiqurasiya olunmayıb")
        return False
    text = str(text)[:4000]
    for _ in range(2):
        try:
            r = requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
                              json={"chat_id": TG_CHAT, "text": text}, timeout=20)
        except requests.exceptions.ConnectTimeout as e:      # serverə çatmayıb: təkrar təhlükəsizdir
            log.error("Telegram bağlantısı qurulmadı: %s", redact(repr(e))[:200])
            time.sleep(2)
            continue
        except Exception as e:
            log.error("Telegram xətası: %s", redact(repr(e))[:200])
            return "unknown"
        try:
            j = r.json()
        except ValueError:
            j = None
        if r.status_code == 200:
            if isinstance(j, dict) and j.get("ok") is True:
                return True
            log.error("Telegram 200 qaytardı, amma ok=true deyil")
            return "unknown" if not isinstance(j, dict) else False
        log.error("Telegram cavabı: HTTP %s %s", r.status_code, redact(r.text[:200]))
        if r.status_code == 400:
            return "rejected"
        if r.status_code >= 500:
            return "unknown"
        return False
    return False


def flush_outbox(st, sender=None, now=None, persist=None):
    sender = sender or tg_send
    now = now or pd.Timestamp.now(tz="UTC").tz_localize(None)
    persist = persist or (lambda: None)
    sent = 0
    failed = False
    for o in list(st["outbox"]):
        if (now - pd.Timestamp(o["ts"])).total_seconds() / 3600 > OUTBOX_MAX_AGE_H:
            log.error("Outbox mesajı köhnəldi və atıldı: %s", o["key"])
            st["outbox"].remove(o)
            continue
        if failed:
            continue
        if o.get("inflight"):
            o["maybe_sent"] = True
        text = o["text"]
        if o.get("maybe_sent"):
            text = "🔁 Təkrar ola bilər (əvvəlki göndərişin nəticəsi təsdiqlənməyib)\n" + text
        o["inflight"] = True
        persist()
        res = sender(text)
        if res is True:
            st["outbox"].remove(o)
            st["sent_keys"].append(o["key"])
            if o.get("sig") and o.get("flag"):
                for s in st["signals"]:
                    if s["id"] == o["sig"]:
                        s.setdefault("ann", {})[o["flag"]] = True
            sent += 1
        elif res == "rejected":                              # bir pis mesaj bütün növbəni bağlamasın
            log.error("Telegram mesajı rədd etdi, atıldı: %s", o["key"])
            st["outbox"].remove(o)
        else:
            o["att"] = o.get("att", 0) + 1
            o["inflight"] = False
            if res == "unknown":
                o["maybe_sent"] = True
            failed = True
        persist()
    return sent


# ───────────────────────── Mesajlar ─────────────────────────
def fmt_new(sig, price):
    buy = sig["side"] == "BUY"
    head = f"{'🟢' if buy else '🔴'} {sig['side']} #{sig['id']} — {STATUS_AZ[sig['status']]}"
    if sig["type"] == "BREAKOUT":
        head = "⚡ " + head.replace(f"#{sig['id']}", f"QIRILMA #{sig['id']}")
    if sig.get("counter"):
        head += " | TRENDƏ QARŞI, RİSKLİ"
    lines = [head]
    if sig["type"] == "BREAKOUT":
        lines.append(f"Giriş ≈ {sig['entry_px']:.2f} | SL {sig['sl']:.2f}")
    else:
        lines.append(f"Giriş {sig['entry']:.2f} | SL {sig['sl']:.2f}")
    lines.append(f"TP1 {sig['tp1']:.2f} | TP2 {sig['tp2']:.2f} (RR {sig['rr1']:.1f} / {sig['rr2']:.1f})")
    t = sig["trend"]
    warn = " ⚠️ H4 əks" if sig.get("h4_warn") else ""
    lines.append(f"Əsas trend M15 {ARROW[t['M15']]} | H1 {ARROW[t['H1']]} | H4 {ARROW[t['H4']]}{warn}")
    lines.append(f"Qiymət {price:.2f}, səviyyəyə {abs(price - sig['level']):.1f}$")
    if sig.get("late_min"):
        now_txt = f" (indiki qiymət {sig['price_now']:.2f})" if sig.get("price_now") is not None else ""
        lines.append(f"⏱ Qırılma {sig['late_min']} dəq əvvəl baş verib; giriş həmin M15 şamının bağlanış qiymətidir{now_txt}.")
    if sig["type"] == "LEVEL":
        lines.append(f"Qiymət {sig['level']:.2f}-ə {'enəndə' if buy else 'qalxanda'}, M5 şamı {'yuxarı' if buy else 'aşağı'} bağlananda aktiv olacaq.")
    else:
        lines.append("M15 şamı səviyyəni bağlanışla keçdi. Qırılma sonrakı M15 şamları ilə yoxlanılır.")
    return "\n".join(lines)


# ───────────────────────── Ləğvdən sonra yenidən analiz ─────────────────────────
def impulse(df, a15):
    """Son 30 dəqiqədə güclü hərəkət: "BUY" (yuxarı), "SELL" (aşağı) və ya None."""
    if len(df) < 7:
        return None
    move = float(df["close"].iloc[-1] - df["close"].iloc[-7])
    if abs(move) < IMPULSE_ATR * (a15 or 6.0):
        return None
    return "BUY" if move > 0 else "SELL"


def market_state(df, ana, direction, old_direction):
    if ana["trends"]["M15"] == "NEUTRAL":
        return "RANGE"
    if old_direction and direction and direction != old_direction:
        return "Trend dönüşü"
    if impulse(df, ana.get("atr15")):
        return "İmpuls"
    if len(df) >= 4 and direction:
        move = float(df["close"].iloc[-1] - df["close"].iloc[-4]) * (1 if direction == "BUY" else -1)
        if move <= -0.5 * (ana.get("atr15") or 6.0):
            return "Geri çəkilmə"
    return "Trend davam edir"


def structure_levels(df, since):
    """Ləğv edilən hərəkətdən sonra təsdiqlənmiş M5 zirvə/dibləri (yalnız bağlanmış şamlar)."""
    start = pd.Timestamp(since) - pd.Timedelta(hours=1)
    return [{"price": p[0], "strength": ZONE_MIN_STRENGTH, "kind": p[2], "src": "M5"}
            for p in pivots_tf(df.iloc[-300:], 5, 3, 1) if p[4] >= start]


# ───────────────────────── Siqnal mühərriki ─────────────────────────
def live(sig):
    return sig["status"] not in TERMINAL and not sig.get("closed")


def _hyst_step(d, raw):
    if d["cur"] is None and d["cand"] is None:
        d["cur"] = raw
        return
    if raw == d["cur"]:
        d["cand"], d["n"] = None, 0
    else:
        d["n"] = d["n"] + 1 if d["cand"] == raw else 1
        d["cand"] = raw
        if d["n"] >= DIR_CONFIRM_RUNS:
            d["cur"], d["cand"], d["n"] = raw, None, 0


def find_breakout(b15, levels, a15):
    c, p = b15.iloc[-1], b15.iloc[-2]
    rng = max(float(c["high"] - c["low"]), 0.01)
    body = abs(float(c["close"] - c["open"])) / rng
    tol = 0.2 * a15
    hits = []
    for l in levels:
        if l["strength"] < BREAK_MIN_STRENGTH:
            continue
        L = float(l["price"])
        if p["close"] <= L and c["close"] > L + tol and c["close"] > c["open"]:
            hits.append(("BUY", L, l["strength"]))
        elif p["close"] >= L and c["close"] < L - tol and c["close"] < c["open"]:
            hits.append(("SELL", L, l["strength"]))
    if not hits or body < BREAK_MIN_BODY:
        return None
    side, L, strength = max(hits, key=lambda h: (h[2], -abs(h[1] - float(c["close"]))))
    return side, L, strength, body


def asof_context(df, bar_open):
    """Yalnız həmin M15 şamının bağlanışına qədər olan məlumatdan tarixi kontekst."""
    bar_close = bar_open + pd.Timedelta(minutes=15)
    sub = df[df.index < bar_close]
    pts = collect_points(sub) + day_levels(sub)
    trends = None
    if len(closed_bars(sub, 15)) >= TF_SPANS[15][1] + 5:
        trends = {"M15": tf_trend(sub, 15), "H1": tf_trend(sub, 60), "H4": tf_trend(sub, 240)}
    return {"a15": atr_abs(sub), "known": asof_levels(pts, bar_open), "plan_levels": asof_levels(pts, bar_close),
            "trends": trends, "raw": zone_direction({"trends": trends}) if trends else None, "close": float(sub["close"].iloc[-1])}


class Engine:
    re_entry = None                                    # None: RE_ENTRY ayarı

    @property
    def reentry(self):
        return RE_ENTRY if self.re_entry is None else self.re_entry

    def __init__(self, state):
        self.st = state
        self.now = None
        self.brk_log = []

    def notify(self, key, text, sig=None, flag=None):
        st = self.st
        if key in st["sent_keys"] or any(o["key"] == key for o in st["outbox"]):
            return False
        st["outbox"].append({"key": key, "text": text, "ts": str(self.now), "sig": sig, "flag": flag, "att": 0})
        return True

    def sys_msg(self, key, text):
        return self.notify("SYS:" + key, "ℹ️ " + text)

    def paused(self):
        p = self.st.get("pause_until")
        return bool(p) and self.now < pd.Timestamp(p)

    def _cool_add(self, side, level, minutes=None, radius=None):
        minutes = COOLDOWN_MIN if minutes is None else minutes
        radius = SAME_DIST if radius is None else radius
        self.st["cool"].append({"side": side, "p": float(level), "r": float(radius), "until": str(self.now + pd.Timedelta(minutes=minutes))})

    def _cooling(self, side, L):
        self.st["cool"] = [c for c in self.st["cool"] if pd.Timestamp(c["until"]) > self.now]
        return any((c["side"] in (side, "*")) and abs(c["p"] - L) <= c.get("r", SAME_DIST) for c in self.st["cool"])

    def _set(self, sig, status, text, end=False):
        sig["status"] = status
        sig.setdefault("hist", []).append([status, str(self.now)])
        if end or status in TERMINAL:
            sig["end_ts"] = str(self.now)
        quiet = not ZONE_CANCEL_MSG and status in ("CANCELLED", "EXPIRED") and sig.get("entry_px") is None
        if not quiet:
            self.notify(f"{sig['id']}:{status}" + (":BE" if sig.get("closed") else ""), text, sig["id"], "status:" + status)

    def cancel(self, sig, reason, failed=False):
        if not live(sig):
            return
        sig["cancel_reason"] = reason
        was_active = sig.get("entry_px") is not None
        txt = (f"⚠️ {sig['side']} QIRILMA UĞURSUZ #{sig['id']}: {reason}." if failed else f"⚪ {sig['side']} #{sig['id']} LƏĞV: {reason}.")
        if was_active:
            txt += " Girmisənsə SL-ə bax."
        self._set(sig, "CANCELLED", txt)
        self._cool_add("*" if failed else sig["side"], sig["level"])
        if not was_active and not reason.startswith("qiymətə daha yaxın"):
            st = self.st
            st["rescan"].append({"id": sig["id"], "side": sig["side"], "dir": st["dir"]["cur"], "reason": reason})
            st["watch"].append({"since": str(self.now), "until": str(self.now + pd.Timedelta(hours=WATCH_H))})
            st["dead"].append({"level": sig["level"], "until": str(self.now + pd.Timedelta(hours=DEAD_H))})

    def update_direction(self, ana):
        _hyst_step(self.st["dir"], zone_direction(ana))

    def allowed(self, side, L, ignore=None):
        sigs = [s for s in self.st["signals"] if live(s) and s is not ignore]
        if len(sigs) >= MAX_LIVE:
            return False, "limit"
        opp = "SELL" if side == "BUY" else "BUY"
        for s in sigs:
            if s["side"] == side and abs(s["level"] - L) <= SAME_DIST:
                return False, "təkrar"
            if s["side"] == opp and abs(s["level"] - L) <= OPP_DIST:
                return False, "ziddiyyət (eyni səviyyə)"
            if s["side"] == opp and s["status"] in ("ACTIVE", "TP1_HIT"):
                return False, "ziddiyyət (əks tərəfdə aktiv siqnal)"
        if self._cooling(side, L):
            return False, "cooldown"
        return True, ""

    def _new_sig(self, typ, side, L, plan, ana, counter=False, entry_px=None, status="WAITING", last_ts=None, t0=None, late_min=None, price_now=None):
        st = self.st
        st["seq"] += 1
        hist = t0 is not None
        t0 = pd.Timestamp(t0) if hist else self.now
        opp = "SELL" if side == "BUY" else "BUY"
        tr = ana["trends"]
        sig = {"id": f"S{st['seq']:04d}", "type": typ, "side": side, "level": round(float(L), 2), "entry": plan["entry"],
               "entry_px": entry_px, "sl": plan["sl"], "tp1": plan["tp1"], "tp2": plan["tp2"], "R": plan["R"],
               "rr1": plan["rr1"], "rr2": plan["rr2"], "status": status, "created": str(t0),
               "act_ts": str(t0) if status == "ACTIVE" else None, "closed": False, "touched": False,
               "counter": bool(counter), "h4_warn": tr["H4"] == opp, "strength": 0,
               "trend": {"M15": tr["M15"], "H1": tr["H1"], "H4": tr["H4"]},
               "last_ts": str(last_ts if last_ts else ((t0 - pd.Timedelta(minutes=5)) if hist else ana["ts"])),
               "hist": [[status, str(t0)]], "ann": {}, "price0": ana["price"],
               "c_ts": str(t0 if hist else pd.Timestamp(ana["ts"]) + pd.Timedelta(minutes=5)), "lvl_missing": 0}
        if late_min is not None:
            sig["late_min"] = int(late_min)
        if price_now is not None:
            sig["price_now"] = round(float(price_now), 2)
        st["signals"].append(sig)
        self.notify(f"{sig['id']}:{status}", fmt_new(sig, ana["price"]), sig["id"], "status:" + status)
        return sig

    def create_level(self, ana, df=None):
        """Hər tərəfdə qiymətə ən yaxın, planı keçərli səviyyə(lər)."""
        for k in ("watch", "dead"):
            self.st[k] = [x for x in self.st[k] if pd.Timestamp(x["until"]) > self.now]
        if self.paused():
            return
        d = self.st["dir"]["cur"]
        price = ana["price"]
        extra, push = [], None
        if self.reentry and df is not None:
            push = impulse(df, ana.get("atr15"))
            if self.st["watch"]:
                extra = structure_levels(df, min(w["since"] for w in self.st["watch"]))
        bar = str(self.now.floor("15min"))
        for side in ("BUY", "SELL"):
            if push and side != push:                  # güclü əks impulsa qarşı plan açılmır
                continue
            counter = bool(d) and side != d
            if not ALLOW_COUNTER and side != d:
                continue
            pool = ana["levels"] + [l for l in extra if l["kind"] == ("low" if side == "BUY" else "high")]
            if self.reentry:
                pool = [l for l in pool if not any(abs(l["price"] - x["level"]) <= CLUSTER for x in self.st["dead"])]
                if self.st["re_bar"].get(side) == bar:
                    continue
            cands = [l for l in pool if l["strength"] >= ZONE_MIN_STRENGTH and abs(l["price"] - price) <= PLAN_MAX_DIST
                     and ((l["price"] < price - 1.0) if side == "BUY" else (l["price"] > price + 1.0))]
            for lv in sorted(cands, key=lambda l: abs(l["price"] - price)):
                L = float(lv["price"])
                mine = [s for s in self.st["signals"] if live(s) and s["side"] == side and s["type"] == "LEVEL"]
                if any(abs(s["level"] - L) <= SAME_DIST for s in mine):
                    continue
                old = None
                if len(mine) >= ZONE_MAX_PER_SIDE:
                    free = [s for s in mine if s["status"] == "WAITING" and not s["touched"]]
                    if not free:
                        break
                    old = max(free, key=lambda s: abs(s["level"] - price))
                    if abs(old["level"] - price) - abs(L - price) <= CLUSTER:
                        break
                plan = make_level_plan(ana, side, L)
                if not plan:
                    log.info("LEVEL %s %.2f: real TP səviyyəsi/RR uyğun deyil", side, L)
                    continue
                ok, why = self.allowed(side, L, ignore=old)
                if not ok:
                    log.info("LEVEL %s %.2f buraxıldı: %s", side, L, why)
                    continue
                if old:
                    self.cancel(old, "qiymətə daha yaxın səviyyə yarandı")
                sig = self._new_sig("LEVEL", side, L, plan, ana, counter=counter)
                sig["strength"] = int(lv["strength"])
                if lv.get("src") == "M5":
                    sig["src"] = "M5"
                    self.st["re_bar"][side] = bar

    def _wait_step(self, sig, ts, c, tol):
        buy = sig["side"] == "BUY"
        L, s = sig["level"], (1 if buy else -1)
        if (buy and c["low"] <= sig["sl"]) or ((not buy) and c["high"] >= sig["sl"]):
            self.cancel(sig, "SL səviyyəsinə çatdı, giriş təsdiqlənməmişdi")
            return
        if (buy and c["low"] <= L + tol) or ((not buy) and c["high"] >= L - tol):
            sig["touched"] = True
        if not sig["touched"]:
            return
        rg = max(float(c["high"] - c["low"]), 0.01)
        body = abs(float(c["close"] - c["open"])) / rg
        ok = ((buy and c["close"] > L and c["close"] > c["open"]) or ((not buy) and c["close"] < L and c["close"] < c["open"])) and body >= 0.35
        if not ok:
            return
        beyond = (float(c["close"]) - L) * s
        if beyond > MAX_ENTRY_DRIFT:
            self.cancel(sig, f"giriş gecikib (qiymət səviyyədən {beyond:.1f}$ uzaqlaşıb)")
            return
        px = float(c["close"])
        act = actual_rr(sig["side"], px, sig["sl"], sig["tp1"], sig["tp2"])
        if act is None:
            self.cancel(sig, f"faktiki giriş ({px:.2f}) SL/TP ilə uyğun deyil (qiymət artıq TP1-i keçib və ya SL tərəfindədir)")
            return
        if act["rr1"] < MIN_RR1 or act["rr2"] < MIN_RR2:
            self.cancel(sig, f"faktiki RR aşağıdır (giriş {px:.2f}: RR1 {act['rr1']:.2f} / RR2 {act['rr2']:.2f}, minimum {MIN_RR1:g} / {MIN_RR2:g})")
            return
        if act["risk"] > SL_MAX_R:
            self.cancel(sig, f"faktiki risk SL_MAX-dan böyükdür ({act['risk']:.2f}$)")
            return
        sig["entry_px"] = px
        sig["risk_act"], sig["rr1_act"], sig["rr2_act"] = round(act["risk"], 2), round(act["rr1"], 2), round(act["rr2"], 2)
        sig["act_ts"] = str(ts + pd.Timedelta(minutes=5))
        late = int((self.now - ts - pd.Timedelta(minutes=5)).total_seconds() // 60)
        note = f"\n⏱ Diqqət: təsdiq {late} dəq əvvəl olub, indiki qiyməti yoxla." if late > 15 else ""
        self._set(sig, "ACTIVE", f"✅ {sig['side']} #{sig['id']} AKTİV: M5 şamı {L:.2f} səviyyəsini təsdiqlədi. Giriş ≈ {px:.2f}\n"
                                 f"SL {sig['sl']:.2f} | TP1 {sig['tp1']:.2f} | TP2 {sig['tp2']:.2f}\n"
                                 f"Faktiki RR: {sig['rr1_act']:.2f} / {sig['rr2_act']:.2f} (risk {sig['risk_act']:.2f}$){note}")

    def _act_step(self, sig, ts, c):
        buy = sig["side"] == "BUY"
        hi, lo = float(c["high"]), float(c["low"])
        sl, tp1, tp2 = sig["sl"], sig["tp1"], sig["tp2"]
        hit_tp1 = hi >= tp1 if buy else lo <= tp1
        hit_tp2 = hi >= tp2 if buy else lo <= tp2
        if sig["status"] == "ACTIVE":
            if (buy and lo <= sl) or ((not buy) and hi >= sl):
                self._set(sig, "SL_HIT", f"❌ {sig['side']} #{sig['id']}: SL ({sl:.2f}) vuruldu. Siqnal bağlandı.")
                self._cool_add(sig["side"], sig["level"], radius=max(SAME_DIST, 2.0 * sig["R"]))
            elif hit_tp2:
                self._set(sig, "TP2_HIT", f"🏁 {sig['side']} #{sig['id']}: TP2 ({tp2:.2f}) vuruldu. Hamısını bağla.")
                self._cool_add(sig["side"], sig["level"])
            elif hit_tp1:
                self._set(sig, "TP1_HIT", f"🎯 {sig['side']} #{sig['id']}: TP1 ({tp1:.2f}) vuruldu. Yarısını bağla, SL-i girişə ({sig['entry_px']:.2f}) çək.")
        elif sig["status"] == "TP1_HIT":
            be = sig["entry_px"]
            if (buy and lo <= be) or ((not buy) and hi >= be):
                sig["closed"] = True
                sig["close_reason"] = "BE"
                sig["end_ts"] = str(self.now)
                self.notify(f"{sig['id']}:TP1_HIT:BE", f"🟡 {sig['side']} #{sig['id']}: TP1-dən sonra girişə qayıtdı, qalanını bağla.", sig["id"], "be")
                self._cool_add(sig["side"], sig["level"])
            elif hit_tp2:
                self._set(sig, "TP2_HIT", f"🏁 {sig['side']} #{sig['id']}: TP2 ({tp2:.2f}) vuruldu. Hamısını bağla.")
                self._cool_add(sig["side"], sig["level"])

    def _m15_check(self, sig, upto, b15, a15):
        """upto anına qədər bağlanmış M15 şamları səviyyəni pozubmu (zaman sırasına uyğun)."""
        L, buy = sig["level"], sig["side"] == "BUY"
        s = 1 if buy else -1
        q = pd.Timedelta(minutes=15)
        side_txt = "aşağı" if buy else "yuxarı"
        if sig["status"] == "WAITING":
            c_ts = pd.Timestamp(sig.get("c_ts") or sig["created"])
            bars = b15[(b15.index >= c_ts) & (b15.index + q <= upto)]
            if ((bars["close"] - L) * s < -0.25 * a15).any():
                self.cancel(sig, f"səviyyə qırıldı (M15 şamı {L:.2f}-dən {side_txt} bağlandı)")
        elif sig["type"] == "BREAKOUT" and sig["status"] == "ACTIVE" and sig.get("brk_bar"):
            bb = pd.Timestamp(sig["brk_bar"])
            bars = b15[(b15.index > bb) & (b15.index <= bb + BRK_FAIL_BARS * q) & (b15.index + q <= upto)]
            if ((bars["close"] - L) * s < -0.1 * sig.get("a15", a15)).any():
                self.cancel(sig, f"M15 şamı {L:.2f}-dən geri {side_txt} bağlandı", failed=True)

    def track(self, df, ana):
        b15 = closed_bars(df, 15)
        a15 = ana.get("atr15") or 6.0
        tol = max(1.0, 0.15 * a15)
        d = self.st["dir"]["cur"]
        for sig in [s for s in self.st["signals"] if live(s)]:
            for ts, c in df[df.index > pd.Timestamp(sig["last_ts"])].iterrows():
                if sig["status"] == "WAITING":
                    if ts >= pd.Timestamp(sig["created"]) + pd.Timedelta(hours=WAIT_HOURS):
                        break                                # vaxtı bitəndən sonrakı şam planı aktiv etmir
                    self._wait_step(sig, ts, c, tol)
                else:
                    if ts >= pd.Timestamp(sig["act_ts"] or sig["created"]) + pd.Timedelta(hours=ACTIVE_HOURS):
                        break
                    self._act_step(sig, ts, c)
                sig["last_ts"] = str(ts)
                if live(sig):
                    self._m15_check(sig, ts + pd.Timedelta(minutes=5), b15, a15)
                if not live(sig):
                    break
            if not live(sig):
                continue
            L, buy = sig["level"], sig["side"] == "BUY"
            s_ = 1 if buy else -1
            if sig["status"] == "WAITING":
                if self.now - pd.Timestamp(sig["created"]) > pd.Timedelta(hours=WAIT_HOURS):
                    self._set(sig, "EXPIRED", f"⌛ {sig['side']} #{sig['id']}: {WAIT_HOURS:g} saat ərzində giriş təsdiqlənmədi. Siqnal bitdi.")
                    continue
                if not sig["touched"] and (ana["price"] - L) * s_ > RUNAWAY:
                    self.cancel(sig, f"qiymət səviyyədən {abs(ana['price'] - L):.0f}$ uzaqlaşdı")
                    continue
                if d and sig["side"] == d:
                    sig["counter"] = False
                elif d and not sig.get("counter"):
                    if not ALLOW_COUNTER:
                        self.cancel(sig, "M15 trend dəyişdi")
                        continue
                    sig["counter"] = True
                    self.notify(f"{sig['id']}:counter", f"⚠️ #{sig['id']} {sig['side']} {L:.2f}: trend dəyişdi, bu plan indi TRENDƏ QARŞIDIR, riskli.", sig["id"], "warn")
                if sig["type"] == "LEVEL" and sig.get("src") != "M5":
                    if any(abs(l["price"] - L) <= 4.0 for l in ana["levels"]):
                        sig["lvl_missing"] = 0
                    else:
                        sig["lvl_missing"] = sig.get("lvl_missing", 0) + 1
                        if sig["lvl_missing"] >= 3:
                            self.cancel(sig, "səviyyə artıq aktual deyil")
            else:
                if self.now - pd.Timestamp(sig["act_ts"] or sig["created"]) > pd.Timedelta(hours=ACTIVE_HOURS):
                    self._set(sig, "EXPIRED", f"⌛ {sig['side']} #{sig['id']}: {ACTIVE_HOURS:g} saat keçdi, siqnalın izlənməsi bitdi.")
                    continue
                if d and sig["side"] != d and not sig.get("counter") and not sig.get("warned_trend"):
                    sig["warned_trend"] = True
                    self.notify(f"{sig['id']}:trendwarn", f"⚠️ #{sig['id']} {sig['side']}: M15 trend əks tərəfə döndü. Mövqeyi yenidən qiymətləndir.", sig["id"], "warn")

    def check_breakouts(self, df, ana):
        """Hər bağlanmış M15 şamı köhnədən yeniyə bir dəfə; brk_last yalnız uğurlu emaldan sonra irəliləyir."""
        b15 = closed_bars(df, 15)
        if len(b15) < 3:
            return
        lp = self.st.get("brk_last")
        if lp is None:
            self.st["brk_last"] = str(b15.index[-1])
            self.st["brk_dir"] = {"cur": None, "cand": None, "n": 0}
            return
        lp = pd.Timestamp(lp)
        newer = [i for i in range(1, len(b15)) if b15.index[i] > lp]
        if not newer:
            return
        batch = newer[:MAX_CATCHUP]
        if len(newer) > len(batch):
            log.warning("%d M15 şamı növbəti icraya saxlanıldı (icra başına limit %d)", len(newer) - len(batch), MAX_CATCHUP)
        bd = copy.deepcopy(self.st.get("brk_dir") or {"cur": None, "cand": None, "n": 0})
        fails = self.st.setdefault("brk_fail", {})
        for i in batch:
            ts = b15.index[i]
            latest = (i == len(b15) - 1)
            ok = True
            try:
                ctx = self._bar_ctx(df, ts)
                bd_try = copy.deepcopy(bd)
                if ctx["raw"] is not None:
                    _hyst_step(bd_try, ctx["raw"])
                self._check_bar(df, b15, i, ana, ctx, bd_try["cur"], latest)
            except Exception as e:
                n = fails.get(str(ts), 0) + 1
                fails[str(ts)] = n
                log.error("M15 şamı %s emal olunmadı (cəhd %d/3): %s", ts, n, redact(repr(e))[:200])
                if n < 3:
                    return
                log.error("M15 şamı %s 3 uğursuz cəhddən sonra buraxıldı", ts)
                self.sys_msg(f"brk:{ts}", f"M15 şamı {ts} (UTC) 3 cəhddən sonra yoxlanmadı. Qrafiki əl ilə yoxla.")
                ok = False
            if ok:
                bd = bd_try
                self.st["brk_dir"] = bd
                self.brk_log.append(ts)
            fails.pop(str(ts), None)
            self.st["brk_last"] = str(ts)

    def _bar_ctx(self, df, bar_open):
        return asof_context(df, bar_open)

    def _break_valid_since(self, df, b15_all, bar_open, side, L, plan, a15_bar):
        s = 1 if side == "BUY" else -1
        bar_close = bar_open + pd.Timedelta(minutes=15)
        for ts, c in df[df.index >= bar_close].iterrows():
            if (side == "BUY" and c["low"] <= plan["sl"]) or (side == "SELL" and c["high"] >= plan["sl"]):
                return False, "şamdan sonra SL səviyyəsinə toxunulub"
            if (side == "BUY" and c["high"] >= plan["tp1"]) or (side == "SELL" and c["low"] <= plan["tp1"]):
                return False, "şamdan sonra TP1 artıq vurulub"
        win_end = bar_open + pd.Timedelta(minutes=15 * (BRK_FAIL_BARS + 1))
        for bts, bc in b15_all[(b15_all.index > bar_open) & (b15_all.index + pd.Timedelta(minutes=15) <= win_end)].iterrows():
            if (bc["close"] - L) * s < -0.1 * a15_bar:
                return False, "qırılma sonrakı M15 şamında geri qayıdıb (uğursuz)"
        return True, ""

    def _check_bar(self, df, b15_all, i, ana, ctx, hist_dir, latest):
        if self.paused():
            return
        b15 = b15_all.iloc[:i + 1]
        bar_open = b15.index[-1]
        bar_close = bar_open + pd.Timedelta(minutes=15)
        last = str(bar_open)
        if any(s.get("brk_bar") == last for s in self.st["signals"]):
            return
        if latest:
            d = self.st["dir"]["cur"]
            a15_bar = ctx["a15"] if ctx["a15"] is not None else (ana.get("atr15") or 6.0)
        else:
            if ctx["a15"] is None or ctx["trends"] is None or hist_dir is None:
                log.info("Tarixi M15 şamı %s: etibarlı kontekst yoxdur", bar_open)
                return
            d, a15_bar = hist_dir, ctx["a15"]
        res = find_breakout(b15, ctx["known"], a15_bar)
        if not res:
            return
        side, L, strength, body = res
        if d != side:
            self._cool_add("*", L)
            log.info("Trendə qarşı qırılma (%s %.2f): siqnal verilmir", side, L)
            return
        if latest:
            sig_ana, entry, t0, late, p_now = ana, ana["price"], None, None, None
            plan = make_break_plan(ana, side, L, entry)
        else:
            entry = float(b15.iloc[-1]["close"])
            sig_ana = {"trends": dict(ctx["trends"], M5="NEUTRAL", D1="NEUTRAL"), "price": entry, "ts": bar_close - pd.Timedelta(minutes=5),
                       "atr15": a15_bar, "levels": ctx["plan_levels"]}
            plan = make_break_plan(sig_ana, side, L, entry)
            t0 = bar_close
            late = max(0, int((self.now - bar_close).total_seconds() // 60))
            p_now = ana["price"]
        if not plan:
            log.info("BREAKOUT %s %.2f: plan uyğun deyil", side, L)
            return
        if not latest:
            valid, why = self._break_valid_since(df, b15_all, bar_open, side, L, plan, a15_bar)
            if not valid:
                log.info("Tarixi BREAKOUT %s %.2f qüvvədən düşüb: %s", side, L, why)
                return
        price = ana["price"]
        if (price - L) * (1 if side == "BUY" else -1) <= 0:
            log.info("Qırılma (%s %.2f) indi aktual deyil", side, L)
            return
        R0 = min(max(0.8 * a15_bar, ZSL_MIN), 20.0)
        if abs(price - L) > BREAK_MAX_EXT * R0:
            log.info("Qırılma gecikib (%.1f$ uzaqlaşıb)", abs(price - L))
            return
        ok, why = self.allowed(side, L)
        if not ok:
            log.info("BREAKOUT %s %.2f buraxıldı: %s", side, L, why)
            return
        sig = self._new_sig("BREAKOUT", side, L, plan, sig_ana, entry_px=entry, status="ACTIVE", t0=t0, late_min=late, price_now=p_now)
        sig["risk_act"], sig["rr1_act"], sig["rr2_act"] = plan["R"], plan["rr1"], plan["rr2"]
        sig["strength"] = int(strength)
        sig["brk_bar"] = last
        sig["a15"] = float(a15_bar)
        self._cool_add(side, L)

    def step(self, df, now):
        self.now = pd.Timestamp(now)
        ana = analyze(df)
        self.update_direction(ana)
        self.track(df, ana)
        self.check_breakouts(df, ana)
        first_new = len(self.st["outbox"])
        seq = self.st["seq"]
        self.create_level(ana, df)
        self.report_rescan(df, ana, first_new, seq)
        return ana

    def report_rescan(self, df, ana, position, seq):
        """Ləğvdən sonra bir ümumi analiz mesajı; yeni planlardan əvvəl göndərilir."""
        items, self.st["rescan"] = self.st["rescan"], []
        if not items or not ZONE_CANCEL_MSG:
            return
        t = ana["trends"]
        d = self.st["dir"]["cur"]
        new = [s for s in self.st["signals"] if int(s["id"][1:]) > seq]
        waiting = [s for s in self.st["signals"] if live(s) and s not in new]
        if new:
            tail = "Yeni plan: " + ", ".join(f"{s['side']} #{s['id']}" for s in new) + " (M5 təsdiqi gözlənilir)."
        elif waiting:
            tail = "Yeni plan yoxdur. İzlənən: " + ", ".join(f"{s['side']} #{s['id']}" for s in waiting) + "."
        else:
            tail = "⚪ Yeni giriş təsdiqlənmədi. Bazar izlənilir."
        text = (f"🔄 YENİ BAZAR ANALİZİ ({', '.join('#' + i['id'] for i in items)} ləğvindən sonra)\n"
                f"Cari qiymət: {ana['price']:.2f}\nM15 {ARROW[t['M15']]} | H1 {ARROW[t['H1']]} | H4 {ARROW[t['H4']]}\n"
                f"Bazar vəziyyəti: {market_state(df, ana, d, items[0]['dir'])}\n{tail}")
        if self.notify("rescan:" + "+".join(i["id"] for i in items), text):
            box = self.st["outbox"]
            box.insert(position, box.pop())


# ───────────────────────── İş rejimləri ─────────────────────────
def run_once(sender=None, fetch=None):
    fetch = fetch or get_m5
    with StateLock(STATE_FILE):
        st, warns = load_state()
        eng = Engine(st)
        eng.now = pd.Timestamp.now(tz="UTC").tz_localize(None)
        for w in warns:
            eng.sys_msg("state:" + str(eng.now.floor("1h")) + ":" + w[:40], "STATE: " + w)
        try:
            df, now = fetch()
            age = data_age_min(df, now)
            if weekend(now):
                log.info("Bazar bağlıdır.")
            elif age > MAX_DATA_AGE_MIN:
                log.warning("Məlumat köhnədir (%.0f dəq): siqnal yoxlanmır", age)
            elif data_incomplete(df):
                log.warning("Son 2 saatda şam boşluğu var: siqnal yoxlanmır")
            else:
                eng.step(df, now)
            st["fail_streak"] = 0
        except RateLimitError as e:
            st["fail_streak"] = st.get("fail_streak", 0) + 1
            log.error("Twelve Data API limiti: %s", redact(e))
            eng.sys_msg("ratelimit:" + str(eng.now.floor("1h")), "Twelve Data API limitinə çatıldı. Limit açılana qədər yeni siqnal yoxdur.")
        except Exception as e:
            st["fail_streak"] = st.get("fail_streak", 0) + 1
            log.error("Dövrə xətası (%d): %s", st["fail_streak"], redact(repr(e))[:300])
            if st["fail_streak"] in (6, 24):
                eng.sys_msg(f"fail:{st['fail_streak']}:{eng.now.floor('1h')}", f"Bot {st['fail_streak']} dəfə ardıcıl xəta verdi: {redact(e)[:120]}.")
        finally:
            try:
                n = flush_outbox(st, sender, eng.now, persist=lambda: save_state(st))
                if n:
                    log.info("Telegram-a %d mesaj göndərildi", n)
            finally:
                save_state(st)
    return st


def data_check():
    df, now = get_m5()
    print(f"Versiya {BOT_VERSION} | Mənbə: Twelve Data XAU/USD | şam sayı: {len(df)} | {df.index[0]} -> {df.index[-1]} | indi (UTC): {now:%Y-%m-%d %H:%M}")
    print(f"Son bağlanmış M5: açılış {df.index[-1]}, bağlanış {df.index[-1] + pd.Timedelta(minutes=5)} | yaş {data_age_min(df, now):.1f} dəq | bazar {'BAĞLI' if weekend(now) else 'açıq'}")
    for m, name in ((15, "M15"), (60, "H1"), (240, "H4"), (1440, "D1")):
        b = closed_bars(df, m)
        if len(b):
            print(f"{name}: son bağlanmış açılış {b.index[-1]}, bağlanış {b.index[-1] + pd.Timedelta(minutes=m)}, close {b['close'].iloc[-1]:.2f}")
    crit, warn = validate_data(df)
    print("Kritik:", crit or "yoxdur", "| Xəbərdarlıq:", warn or "yoxdur")
    print("Qeyd: bütün vaxtlar UTC-dir. Broker (MT5) serveri çox vaxt UTC+2/+3 göstərir; H4 şamları brokerdə fərqli saatda başlaya bilər.")
    ana = analyze(df)
    print("Qiymət:", ana["price"], "| Trendlər:", ana["trends"], "| ATR15:", ana["atr15"], "| səviyyə sayı:", len(ana["levels"]))
    try:
        st, w = load_state()
        print("State:", STATE_FILE, "| siqnal:", len(st["signals"]), "| outbox:", len(st["outbox"]), "| xəbərdarlıq:", w or "yoxdur")
    except Exception as e:
        print("State oxunmadı:", redact(e))


def loop_forever():
    while True:
        try:
            run_once()
        except Exception as e:
            log.error("LOOP xətası: %s", redact(repr(e))[:300])
        now = pd.Timestamp.now(tz="UTC")
        nxt = now.floor("5min") + pd.Timedelta(minutes=5, seconds=20)
        time.sleep(max(15, (nxt - now).total_seconds()))


def prepare_df(df5):
    info = {"rows_in": len(df5), "unsorted": not df5.index.is_monotonic_increasing, "dupes": int(df5.index.duplicated().sum())}
    d = df5.sort_index()
    d = d[~d.index.duplicated(keep="last")]
    d = d.dropna(subset=["open", "high", "low", "close"])
    gaps = d.index.to_series().diff()
    info["gaps_over_30m"] = int(sum(1 for ts, dd in gaps.items() if pd.notna(dd) and dd > pd.Timedelta(minutes=30) and not _gap_is_weekend(ts - dd, ts)))
    info["rows_out"] = len(d)
    return d, info


def _act_rr(s, cost):
    risk = s.get("risk_act") or s["R"]
    return s.get("rr1_act", s["rr1"]), s.get("rr2_act", s["rr2"]), cost / max(risk, 1e-9)


def signal_r(s, cost=0.6):
    if s.get("entry_px") is None:
        return None
    rr1, rr2, c = _act_rr(s, cost)
    st = s["status"]
    if st == "SL_HIT":
        return -1.0 - c
    if st == "TP2_HIT":
        return 0.5 * rr1 + 0.5 * rr2 - c
    if st == "TP1_HIT" and s.get("close_reason") == "BE":
        return 0.5 * rr1 - c
    return None


def signal_partial_r(s, cost=0.6):
    if s.get("entry_px") is None:
        return None
    rr1, rr2, c = _act_rr(s, cost)
    tp1_seen = any(h[0] == "TP1_HIT" for h in s.get("hist", []))
    if (s["status"] == "TP1_HIT" and not s.get("closed")) or (s["status"] == "EXPIRED" and tp1_seen):
        return 0.5 * rr1 - c
    return None


def summarize_signals(sigs, cost=0.6):
    cnt, closed, partial, no_result = {}, [], [], 0
    for s in sigs:
        cnt[s["status"]] = cnt.get(s["status"], 0) + 1
        r = signal_r(s, cost)
        if r is not None:
            closed.append(r)
            continue
        p = signal_partial_r(s, cost)
        if p is not None:
            partial.append(p)
        elif s.get("entry_px") is not None and s["status"] in ("ACTIVE", "EXPIRED"):
            no_result += 1
    return {"status": cnt, "closed_with_result": len(closed), "sum_R": round(sum(closed), 2),
            "avg_R": round(sum(closed) / len(closed), 3) if closed else None,
            "partial_open_remainder": len(partial), "partial_realized_R": round(sum(partial), 2), "no_result_entered": no_result}


def backtest(df5, step=3, warmup=1600, cost=0.6, quiet=False):
    """Tarixi mexanika sınağı. Gəlirlilik zəmanəti DEYİL."""
    df5, info = prepare_df(df5)
    if (info["unsorted"] or info["dupes"] or info["gaps_over_30m"]) and not quiet:
        print("Məlumat xəbərdarlığı:", info)
    st = new_state()
    eng = Engine(st)
    msgs = []
    for i in range(warmup, len(df5), step):
        sub = df5.iloc[max(0, i - 2999):i + 1]
        now = sub.index[-1] + pd.Timedelta(minutes=5)
        if weekend(sub.index[-1]):
            continue
        try:
            eng.step(sub, now)
        except DataError:
            continue
        msgs += [o["text"] for o in st["outbox"]]
        st["sent_keys"] += [o["key"] for o in st["outbox"]]
        st["outbox"] = []
    sigs = st["signals"]
    res = {"signals": len(sigs), **summarize_signals(sigs, cost), "messages": len(msgs), "m15_bars_checked": len(eng.brk_log), "data": info}
    if not quiet:
        print(json.dumps(res, ensure_ascii=False, indent=1))
        print("Bu yalnız mexanika sınağıdır, gələcək gəlirliliyi göstərmir. Spread/komissiya ≈ %.2f$/siqnal nəzərə alınıb." % cost)
        print("sum_R/avg_R YALNIZ tam bağlanmış siqnalları əhatə edir; TP1 sonrası açıq/EXPIRED qalanlar 'partial_*', nəticəsiz girişlər 'no_result_entered' kimi ayrıca göstərilir.")
    return res, sigs, msgs


def missing_env(check=False):
    req = [("TD_API_KEY", TD_KEY)] if check else [("TG_TOKEN", TG_TOKEN), ("TG_CHAT_ID", TG_CHAT), ("TD_API_KEY", TD_KEY)]
    return [k for k, v in req if not v]


def main():
    setup_logging()
    errs = config_errors()
    if errs:
        raise SystemExit("Konfiqurasiya xətası: " + "; ".join(errs))
    check, loop, bt = _s("CHECK") == "1", _s("LOOP") == "1", _s("BACKTEST")
    if bt:
        d = pd.read_csv(bt)
        d["datetime"] = pd.to_datetime(d["datetime"])
        backtest(d.set_index("datetime").sort_index()[["open", "high", "low", "close"]])
        return
    missing = missing_env(check)
    if missing:
        raise SystemExit("Çatışmayan dəyişənlər: " + ", ".join(missing))
    if check:
        data_check()
    elif loop:
        loop_forever()
    else:
        log.info("Versiya %s", BOT_VERSION)
        st = run_once()
        if _s("GITHUB_EVENT_NAME") == "workflow_dispatch":
            ok = not st.get("fail_streak")
            tg_send(f"TEST — {'BOT İŞLƏYİR' if ok else 'XƏTA VAR, GitHub log-una bax'} (siqnal deyil). Versiya {BOT_VERSION}")


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception as e:
        print("XƏTA:", redact(repr(e))[:400])
        if _s("GITHUB_EVENT_NAME") == "workflow_dispatch":
            tg_send("XƏTA: " + redact(repr(e))[:300])
        raise
