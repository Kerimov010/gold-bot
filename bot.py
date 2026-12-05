import collections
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

TG_TOKEN = os.environ["TG_TOKEN"]
TG_CHAT = os.environ["TG_CHAT_ID"]
TD_KEY = os.environ.get("TD_API_KEY", "")

SL, TP1, TP2 = 9.0, 7.0, 15.0
SL_ATR_MULT = 1.5          # YENİ: SL = M15 ATR(14) × bu əmsal (SL_MODE=FIXED ilə köhnə 9$)
SL_MIN = 6.0
SL_MAX = float(os.environ.get("SL_MAX", "8.0"))   # siqnalda SL məsafəsi ən çox bu qədər dollar
TOUCH = 3.0
CLUSTER = 4.0
BREAK_BUFFER = 1.0
BREAK_LOOKBACK = 36
BUY_TREND_M5 = True   # YENİ: BUY üçün M5 trendi də yuxarı olmalıdır
DROP_LOOKBACK = 36
PLAN_EXPIRE_CANDLES = 24   # YENİ: plan 24 şam (2 saat) qüvvədədir
PLAN_ALERT_WINDOW = 3      # giriş toxunuşu bu qədər şamdan köhnədirsə bildiriş verilmir
ZONE_REPEAT_DIST = 6.0      # YENİ: eyni tərəf, bu qədər yaxın qiymət = eyni zona
ZONE_REPEAT_HOURS = 4       # ...və bu müddət ərzində təkrar siqnal verilmir
DAILY_REPORT_HOUR = 20      # UTC: gündəlik hesabat bu saatdan sonra bir dəfə göndərilir
PLAN_MIN_INVAL = 5.0       # YENİ: ləğv səviyyəsi giriş zonasından ən azı bu qədər uzaq olmalıdır
REPORT_EVERY_MIN = 30      # qısa hesabat 30 dəqiqədən bir
REPORT_CHART_EVERY_MIN = 240   # şəkilli tam xəritə 4 saatdan bir
CONFIRM_BUY = os.environ.get("CONFIRM_BUY", "0") == "1"  # BUY/SELL eyni qaydada: əlavə gecikmə yoxdur
MAX_PRICE_DRIFT = float(os.environ.get("MAX_PRICE_DRIFT", "2.5"))  # canlı qiymət girişdən bu qədər uzaqlaşıbsa siqnal göndərilmir

NEWS_EVENTS = [
    ("2026-12-04 13:30", "NFP"),
    ("2026-12-09 19:00", "FOMC"),
    ("2026-12-10 13:30", "CPI"),
    ("2026-12-15 13:30", "PPI"),
    ("2027-01-08 13:30", "NFP"),
    ("2027-01-13 13:30", "CPI"),
    ("2027-01-14 13:30", "PPI"),
    ("2027-01-27 19:00", "FOMC"),
    ("2027-02-05 13:30", "NFP"),
    ("2027-02-11 13:30", "CPI"),
    ("2027-03-10 13:30", "CPI"),
    ("2027-03-17 18:00", "FOMC"),
]

NEWS_BEFORE, NEWS_AFTER = 30, 60
STATE_FILE = os.environ.get("STATE_FILE", "state.json")
MAX_HOLD = 72


# ---------------- REJİMLƏR: FAST / NORMAL / STRICT ----------------
# BÜTÜN AKTİV PARAMETRLƏR AŞAĞIDAKI _MODES CƏDVƏLİNDƏDİR (başqa yerdə köhnə dəyər qalmayıb).
#                         FAST   NORMAL   STRICT
# MIN_SCORE (min bal)       5       4        7
# COOLDOWN_CANDLES (şam)    4       5        6
# MAX_SIGNALS_PER_DAY       5       5        4
# MAX_OPEN (paralel)        2       2        1
# M15_SOFT (M15 yumşaq)    hə      hə       yox
# H1_HARD (H1 məcburi)     yox     yox      hə
# MOMENTUM_SETUP (FAST)    hə      hə       yox   (PULLBACK hər üç rejimdə var)
# MAX_PRICE_DRIFT = 2.5 | PLAN_EXPIRE_CANDLES = 24 (yuxarıda, bütün rejimlər üçün)
# FAST   : daha çevik giriş (momentum setup açıqdır), keyfiyyət filtri qorunur
# NORMAL : balanslı
# STRICT : yalnız güclü təsdiqli siqnallar
PROFILE = os.environ.get("PROFILE", "NORMAL").upper()
if PROFILE not in ("FAST", "NORMAL", "STRICT"):
    PROFILE = "NORMAL"

_MODES = {
    "FAST": dict(
        MIN_SCORE=5, MAX_SIGNALS_PER_DAY=5, COOLDOWN_CANDLES=4, PLAN_COOLDOWN_MIN=20, PLAN_MIN_SCORE=1,
        PLAN_MIN_GAP=1.0, PLAN_MAX_DIST=15.0, BUY_MAX_DROP=30.0, PLAN_NEED_H1=False,
        H1_HARD=False, M15_SOFT=True, MOMENTUM_SETUP=True, EXT_ZONE_MULT=1.0, FRESH_ENTRY_MIN=6.0,
        PAUSE_AFTER_SL=3, PAUSE_MIN=60, DAILY_MAX_LOSS=40.0, MAX_OPEN=2, TOTAL_RISK_LIMIT=28.0,
        MIN_RR1=0.55, MIN_RR2=0.9, NO_TRADE_UTC=["22:00-23:59", "00:00-02:59"],
    ),
    "NORMAL": dict(
        MIN_SCORE=4, MAX_SIGNALS_PER_DAY=5, COOLDOWN_CANDLES=5, PLAN_COOLDOWN_MIN=25, PLAN_MIN_SCORE=1,
        PLAN_MIN_GAP=1.0, PLAN_MAX_DIST=15.0, BUY_MAX_DROP=30.0, PLAN_NEED_H1=False,
        H1_HARD=False, M15_SOFT=True, MOMENTUM_SETUP=True, EXT_ZONE_MULT=0.8, FRESH_ENTRY_MIN=7.0,
        PAUSE_AFTER_SL=2, PAUSE_MIN=90, DAILY_MAX_LOSS=30.0, MAX_OPEN=2, TOTAL_RISK_LIMIT=24.0,
        MIN_RR1=0.6, MIN_RR2=1.0, NO_TRADE_UTC=["22:00-23:59", "00:00-03:59"],
    ),
    "STRICT": dict(
        MIN_SCORE=7, MAX_SIGNALS_PER_DAY=4, COOLDOWN_CANDLES=6, PLAN_COOLDOWN_MIN=30, PLAN_MIN_SCORE=2,
        PLAN_MIN_GAP=2.0, PLAN_MAX_DIST=12.0, BUY_MAX_DROP=20.0, PLAN_NEED_H1=True,
        H1_HARD=True, M15_SOFT=False, MOMENTUM_SETUP=False, EXT_ZONE_MULT=0.6, FRESH_ENTRY_MIN=5.0,
        PAUSE_AFTER_SL=2, PAUSE_MIN=120, DAILY_MAX_LOSS=20.0, MAX_OPEN=1, TOTAL_RISK_LIMIT=14.0,
        MIN_RR1=0.7, MIN_RR2=1.2, NO_TRADE_UTC=["22:00-23:59", "00:00-06:59"],
    ),
}
globals().update(_MODES[PROFILE])
BOT_VERSION = "r10-sadə-qərar-2026-12-03"

if os.environ.get("MIN_SCORE"):
    MIN_SCORE = int(os.environ["MIN_SCORE"])

FRESH_MINUTES = FRESH_ENTRY_MIN      # yeni giriş üçün məlumat bu qədər dəqiqədən köhnə olmamalıdır
SPREAD_EST = float(os.environ.get("SPREAD_EST", "0.4"))   # fərziyyə: bot real spreadi ölçə bilmir
PLAN_RUNAWAY_MULT = 2.0     # qiymət zonadan SL məsafəsinin bu qədər qatı uzaqlaşsa plan ləğv olur


def day_count(state, t):
    d = state.get("day") or {}
    return d.get("n", 0) if d.get("d") == t.strftime("%Y-%m-%d") else 0


def from_twelve(end_date=None):
    params = {
        "symbol": "XAU/USD",
        "interval": "5min",
        "outputsize": 5000,
        "timezone": "UTC",
        "apikey": TD_KEY,
    }
    if end_date:
        params["end_date"] = end_date

    r = requests.get(
        "https://api.twelvedata.com/time_series",
        params=params,
        timeout=20,
    )
    j = r.json()
    if "values" not in j:
        raise RuntimeError(str(j.get("message", j))[:200])

    df = pd.DataFrame(j["values"])
    df["datetime"] = pd.to_datetime(df["datetime"])

    for c in ["open", "high", "low", "close"]:
        df[c] = df[c].astype(float)

    cols = ["datetime", "open", "high", "low", "close"]
    if "volume" in df.columns:
        df["volume"] = pd.to_numeric(df["volume"], errors="coerce")
        cols.append("volume")

    return df[cols].set_index("datetime").sort_index()


def get_m5():
    if not TD_KEY:
        raise RuntimeError("TD_API_KEY yoxdur")

    df = from_twelve()

    if df.empty:
        raise RuntimeError("XAU/USD məlumatı boşdur")

    now = pd.Timestamp.now(tz="UTC").tz_localize(None)

    if df.index[-1] + pd.Timedelta(minutes=5) > now:
        df = df.iloc[:-1]

    if df.empty:
        raise RuntimeError("Bağlanmış M5 şamı yoxdur")

    return df, now, "Twelve Data XAU/USD"


# YENİ: canlı qiymət (https://twelvedata.com/docs/api, /price endpoint)
def live_price():
    r = requests.get(
        "https://api.twelvedata.com/price",
        params={"symbol": "XAU/USD", "apikey": TD_KEY},
        timeout=10,
    )
    j = r.json()
    if "price" not in j:
        raise RuntimeError(str(j.get("message", j))[:200])
    return float(j["price"])


def closed_bars(df, minutes):
    rule = f"{minutes}min"

    bars = pd.DataFrame({
        "open": df["open"].resample(rule).first(),
        "high": df["high"].resample(rule).max(),
        "low": df["low"].resample(rule).min(),
        "close": df["close"].resample(rule).last(),
    }).dropna()

    last_start = df.index[-1]
    bucket_start = last_start.floor(rule)
    bucket_end = bucket_start + pd.Timedelta(minutes=minutes)

    if (
        len(bars)
        and bars.index[-1] == bucket_start
        and last_start + pd.Timedelta(minutes=5) < bucket_end
    ):
        bars = bars.iloc[:-1]

    return bars


def bias_closed(df, minutes):
    b = closed_bars(df, minutes)["close"]

    if len(b) < 55:
        return "NEUTRAL"

    gap = (
        b.ewm(span=20).mean().iloc[-1]
        - b.ewm(span=50).mean().iloc[-1]
    )

    threshold = 1.0 if minutes <= 15 else 2.0

    if gap < -threshold:
        return "SELL"
    if gap > threshold:
        return "BUY"

    return "NEUTRAL"


def pivots(df, kind, n=5):
    m15 = df.resample("15min").agg({
        "high": "max",
        "low": "min",
    }).dropna()

    s = m15["high"] if kind == "high" else m15["low"]
    roll = s.rolling(2 * n + 1, center=True)
    ref = roll.max() if kind == "high" else roll.min()

    return list(s[s == ref])


def cluster(levels):
    out, grp = [], []

    for level in sorted(levels):
        if grp and level - grp[0] > CLUSTER:
            out.append(sum(grp) / len(grp))
            grp = []

        grp.append(level)

    if grp:
        out.append(sum(grp) / len(grp))

    return out


# YENİ: BUY üçün əlavə güvənlik filtri
def buy_ok(df):
    if not BUY_TREND_M5:
        return True

    close = df["close"]
    e20 = close.ewm(span=20).mean()
    e50 = close.ewm(span=50).mean()

    # M5 EMA20 EMA50-dən yuxarı və yüksələn olmalıdır
    if not (e20.iloc[-1] > e50.iloc[-1] and e20.iloc[-1] > e20.iloc[-4]):
        return False

    # qiymət EMA50-nin altında olmamalıdır
    if close.iloc[-1] < e50.iloc[-1]:
        return False

    # sərt düşüşdən sonrakı sıçrayışa girmə
    recent_high = df["high"].iloc[-DROP_LOOKBACK:].max()
    if recent_high - close.iloc[-1] > BUY_MAX_DROP:
        return False

    return True


# YENİ: trend davamı (EMA20-yə geri çəkilmə) - yalnız BUY, ayrı etiketlə
def pullback_buy(df):
    if H1_HARD and bias_closed(df, 60) != "BUY":
        return None

    ema = df["close"].ewm(span=20).mean()
    e = float(ema.iloc[-1])
    c = df.iloc[-1]
    prev = df.iloc[-2]

    if (
        prev.close < prev.open
        and c.low <= e + 0.5
        and c.close > e
        and c.close - e < 3.0
        and c.close > c.open
    ):
        return ("BUY", c.close, e, "EMA pullback BUY")

    return None


def momentum_setup(df, side):
    # tez impuls: son 1 saatın zirvəsini/dibini güclü şamla qırmaq (yalnız FAST rejimi)
    a5 = atr5(df)
    c = df.iloc[-1]
    prev = df.iloc[-13:-1]
    body = abs(c.close - c.open)
    rng = max(float(c.high - c.low), 0.01)
    r = rsi14(df)

    if side == "BUY":
        lvl = float(prev["high"].max())
        if (
            c.close > lvl and c.close > c.open and body >= 0.5 * a5
            and (c.close - c.low) / rng >= 0.7 and 52 <= r <= 78
        ):
            return ("BUY", c.close, lvl, "MOM BUY")
    else:
        lvl = float(prev["low"].min())
        if (
            c.close < lvl and c.close < c.open and body >= 0.5 * a5
            and (c.high - c.close) / rng >= 0.7 and 22 <= r <= 48
        ):
            return ("SELL", c.close, lvl, "MOM SELL")

    return None


def pullback_sell(df):
    # pullback_buy-ın güzgü əksi
    if H1_HARD and bias_closed(df, 60) != "SELL":
        return None

    e = float(df["close"].ewm(span=20).mean().iloc[-1])
    c = df.iloc[-1]
    prev = df.iloc[-2]

    if (
        prev.close > prev.open
        and c.high >= e - 0.5
        and c.close < e
        and e - c.close < 3.0
        and c.close < c.open
    ):
        return ("SELL", c.close, e, "EMA pullback SELL")

    return None


def check_raw(df):
    bias = bias_closed(df, 15)

    if len(df) < 5:
        return None

    # FAST ENTRY: güclü impuls, geri çəkilmə zonasını gözləmir; M15 məcburi deyil, balda əlavə təsdiqdir
    if MOMENTUM_SETUP:
        for sd in ("BUY", "SELL"):
            if sd == "BUY" and not buy_ok(df):
                continue
            if sd == "SELL" and not sell_ok(df):
                continue
            m = momentum_setup(df, sd)
            if m:
                return m

    if bias in ("BUY", "SELL"):
        sides = [bias]
    elif M15_SOFT:
        sides = ["BUY", "SELL"]   # M15 neytraldır: M5 trendi hansı tərəfi göstərirsə o yoxlanır
    else:
        return None

    for sd in sides:
        r = _setup_side(df, sd)
        if r:
            return r

    return None


def _setup_side(df, side):
    # PULLBACK ENTRY setup-ları: EMA20 geri çəkilməsi və qırılma + retest
    if side == "BUY" and not buy_ok(df):
        return None

    if side == "SELL" and not sell_ok(df):
        return None

    if side == "BUY":
        pb = pullback_buy(df)
        if pb:
            return pb
    else:
        ps = pullback_sell(df)
        if ps:
            return ps

    last3 = df.iloc[-3:]
    c = df.iloc[-1]
    prev = df.iloc[-2]

    if side == "BUY" and not (last3["close"] > last3["open"]).all():
        return None

    if side == "SELL" and not (last3["close"] < last3["open"]).all():
        return None

    sup = cluster(pivots(df, "low"))
    res = cluster(pivots(df, "high"))
    recent = df.iloc[-BREAK_LOOKBACK - 2:-2]

    if side == "SELL":
        for lv in sup:
            broke = (
                (recent["close"].shift(1) >= lv)
                & (recent["close"] < lv - BREAK_BUFFER)
            ).any()

            if (
                broke
                and prev.close < lv - BREAK_BUFFER
                and c.high >= lv - TOUCH
                and c.high <= lv + TOUCH
                and c.close < lv
                and c.close < c.open
            ):
                return ("SELL", c.close, lv, "Qırılma + retest + M5 təsdiqi")

    if side == "BUY":
        for lv in res:
            broke = (
                (recent["close"].shift(1) <= lv)
                & (recent["close"] > lv + BREAK_BUFFER)
            ).any()

            if (
                broke
                and prev.close > lv + BREAK_BUFFER
                and c.low <= lv + TOUCH
                and c.low >= lv - TOUCH
                and c.close > lv
                and c.close > c.open
            ):
                return ("BUY", c.close, lv, "Qırılma + retest + M5 təsdiqi")

    return None


def check(df):
    # SELL: dəyişməyib. BUY: CONFIRM_BUY açıqdırsa, siqnal şamından sonrakı
    # şam onun high-ını yuxarı bağlayıb yaşıl olarsa göndərilir.
    if CONFIRM_BUY and len(df) > 6:
        prev_sig = check_raw(df.iloc[:-1])

        if prev_sig and prev_sig[0] == "BUY":
            p = df.iloc[-2]
            c = df.iloc[-1]

            if c.close > p.high and c.close > c.open:
                return (
                    "BUY",
                    c.close,
                    prev_sig[2],
                    prev_sig[3] + " (təsdiqli)",
                )

    sig = check_raw(df)

    if sig and sig[0] == "BUY" and CONFIRM_BUY:
        return None

    return sig


def levels_for(side, entry, risk=None):
    d = -1 if side == "SELL" else 1
    sl_d = risk["sl"] if risk else SL
    tp1_d = risk["tp1"] if risk else TP1
    tp2_d = risk["tp2"] if risk else TP2
    return (
        entry - d * sl_d,
        entry + d * tp1_d,
        entry + d * tp2_d,
    )


def atr_abs(df, period=14):
    b = closed_bars(df, 15)

    if len(b) < period + 2:
        return None

    pc = b["close"].shift(1)
    tr = pd.concat(
        [b["high"] - b["low"], (b["high"] - pc).abs(), (b["low"] - pc).abs()],
        axis=1,
    ).max(axis=1)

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


def atr_ratio(df, period=14):
    b = closed_bars(df, 15)

    if len(b) < period * 3:
        return -1.0

    pc = b["close"].shift(1)

    tr = pd.concat(
        [
            b["high"] - b["low"],
            (b["high"] - pc).abs(),
            (b["low"] - pc).abs(),
        ],
        axis=1,
    ).max(axis=1)

    atr = tr.rolling(period).mean().dropna()

    return float(atr.iloc[-1] / atr.median())


def weekend(ts):
    wd = ts.weekday()
    return (
        wd == 5
        or (wd == 4 and ts.hour >= 21)
        or (wd == 6 and ts.hour < 22)
    )


def in_blackout(ts):
    for rng in NO_TRADE_UTC:
        a, b = rng.split("-")
        if a <= ts.strftime("%H:%M") <= b:
            return True

    return False


EXTRA_NEWS = os.environ.get("EXTRA_NEWS", "")   # nümunə: "2026-12-10 15:00|Fed çıxışı;2026-12-11 13:30|PCE"


def _events():
    ev = [(pd.Timestamp(a), b) for a, b in NEWS_EVENTS]
    for item in EXTRA_NEWS.split(";"):
        if "|" in item:
            try:
                a, b = item.split("|", 1)
                ev.append((pd.Timestamp(a.strip()), b.strip()))
            except Exception:
                pass
    return ev


def news_block(ts):
    for et, name in _events():

        if (
            et - pd.Timedelta(minutes=NEWS_BEFORE)
            <= ts
            <= et + pd.Timedelta(minutes=NEWS_AFTER)
        ):
            return et, name

    return None


STATS = {"raw": 0, "block": collections.Counter()}   # tapılan fürsətlər və bloklanma səbəbləri (replay üçün)
_SENT = []   # bu run-da Telegram-a göndərilənlər (state.json-da tarixçə kimi saxlanılır)


def _log_sent(kind, text):
    try:
        _SENT.append({
            "ts": pd.Timestamp.now(tz="UTC").strftime("%Y-%m-%d %H:%M:%S"),
            "kind": kind,
            "text": str(text)[:600],
        })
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


def send(text):
    def go():
        r = requests.post(
            f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
            json={"chat_id": TG_CHAT, "text": text},
            timeout=20,
        )

        if not r.ok:
            raise RuntimeError("sendMessage: " + r.text[:200])

        _log_sent("text", text)

    _retry(go)


def send_photo(buf, caption):
    def go():
        buf.seek(0)

        r = requests.post(
            f"https://api.telegram.org/bot{TG_TOKEN}/sendPhoto",
            data={
                "chat_id": TG_CHAT,
                "caption": caption[:1000],
            },
            files={
                "photo": ("signal.png", buf, "image/png"),
            },
            timeout=30,
        )

        if not r.ok:
            raise RuntimeError("sendPhoto: " + r.text[:200])

        _log_sent("photo", caption)

    _retry(go)


def _base_chart(df, count):
    d = df.iloc[-count:]

    fig, ax = plt.subplots(figsize=(9, 6), dpi=110)
    fig.patch.set_facecolor("#0d1117")
    ax.set_facecolor("#0d1117")

    w = 0.6

    for i, (_, r) in enumerate(d.iterrows()):
        col = "#26a69a" if r.close >= r.open else "#ef5350"

        ax.plot(
            [i, i],
            [r.low, r.high],
            color=col,
            lw=1,
        )

        ax.add_patch(
            Rectangle(
                (i - w / 2, min(r.open, r.close)),
                w,
                max(abs(r.close - r.open), 0.05),
                color=col,
            )
        )

    return d, fig, ax


def _finish(d, fig, ax, n, title, ys):
    ax.set_xlim(-1, n + 16)

    ax.set_ylim(
        min(list(ys) + [d.low.min()]) - 3,
        max(list(ys) + [d.high.max()]) + 3,
    )

    ax.set_title(title, color="white", fontsize=12)
    ax.tick_params(colors="#8b949e")

    xt = list(range(0, n, 15))
    ax.set_xticks(xt)
    ax.set_xticklabels(
        [d.index[i].strftime("%H:%M") for i in xt],
        color="#8b949e",
    )

    ax.set_xlabel("UTC", color="#8b949e")

    for sp in ax.spines.values():
        sp.set_color("#30363d")

    buf = io.BytesIO()

    fig.savefig(
        buf,
        format="png",
        bbox_inches="tight",
        facecolor=fig.get_facecolor(),
    )

    plt.close(fig)
    buf.seek(0)

    return buf


def make_chart(df, side, entry, zone, label):
    d, fig, ax = _base_chart(df, 90)

    sl, tp1, tp2 = levels_for(side, entry)
    n = len(d)

    lines = [
        (zone, "#f0b90b", "--", f"Zona {zone:.2f}"),
        (entry, "#58a6ff", "-", f"Giriş {entry:.2f}"),
        (sl, "#ff5252", "-", f"SL {sl:.2f}"),
        (tp1, "#00e676", "-", f"TP1 {tp1:.2f}"),
        (tp2, "#00e676", "--", f"TP2 {tp2:.2f}"),
    ]

    for y, col, ls, txt in lines:
        ax.hlines(
            y,
            -1,
            n,
            colors=col,
            linestyles=ls,
            linewidth=1.2,
        )

        ax.text(
            n + 1,
            y,
            txt,
            color=col,
            va="center",
            fontsize=9,
        )

    return _finish(
        d,
        fig,
        ax,
        n,
        f"XAUUSD M5 | {side} | {label}",
        [sl, tp1, tp2],
    )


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
            continue

    if s is None:
        s = {}

    s.setdefault("next_id", 1)
    s.setdefault("open", [])
    s.setdefault("closed", [])
    s.setdefault("pending", [])
    s.setdefault("next_plan", 1)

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

    o, h, l, c = (
        df[x].values
        for x in ["open", "high", "low", "close"]
    )

    d = -1 if sig["side"] == "SELL" else 1

    entry = float(sig.get("entry", o[i + 1]))

    sl_d = float(sig.get("sl_d") or SL)
    tp1_d = float(sig.get("tp1_d") or TP1)
    tp2_d = float(sig.get("tp2_d") or TP2)

    sl = entry - d * sl_d
    tp1 = entry + d * tp1_d
    tp2 = entry + d * tp2_d

    tp1_hit = False
    last = min(i + MAX_HOLD, n - 1)

    for j in range(i + 1, last + 1):
        if d == -1:
            adverse = h[j] >= (entry if tp1_hit else sl)
            f1, f2 = l[j] <= tp1, l[j] <= tp2
        else:
            adverse = l[j] <= (entry if tp1_hit else sl)
            f1, f2 = h[j] >= tp1, h[j] >= tp2

        if not tp1_hit:
            if adverse:
                return True, False, -sl_d, "SL"

            if f1:
                tp1_hit = True

                if f2:
                    return (
                        True,
                        True,
                        0.5 * tp1_d + 0.5 * tp2_d,
                        "TP2",
                    )
        else:
            if adverse:
                return True, True, 0.5 * tp1_d, "BE"

            if f2:
                return (
                    True,
                    True,
                    0.5 * tp1_d + 0.5 * tp2_d,
                    "TP2",
                )

    if i + MAX_HOLD <= n - 1:
        open_pnl = d * (c[i + MAX_HOLD] - entry)
        pnl = (
            0.5 * tp1_d + 0.5 * open_pnl
            if tp1_hit
            else open_pnl
        )

        return True, tp1_hit, pnl, "TIME"

    return False, tp1_hit, 0.0, None


def process_open(df, state):
    still = []
    today = df.index[-1].strftime("%Y-%m-%d")

    for s in state["open"]:
        done, tp1, pnl, out = resolve(df, s)

        head = f"#{s['id']} {s['side']}"

        if not done:
            if tp1 and not s.get("tp1_notified"):
                send(
                    f"🎯 {head}: TP1 vuruldu. Yarısını bağla, SL-i girişə "
                    f"({float(s.get('entry', 0.0)):.2f}) çək."
                )

                s["tp1_notified"] = True

            still.append(s)
            continue

        if out == "TP2":
            msg = f"✅ {head}: TP2 vuruldu ({pnl:+.1f}$). Hamısını bağla."
        elif out == "BE":
            msg = f"🟡 {head}: girişə qayıtdı, qalanı bağla ({pnl:+.1f}$)."
        elif out == "SL":
            msg = f"❌ {head}: SL vuruldu ({pnl:+.1f}$)."
        elif out == "TIME":
            msg = f"⌛ {head}: vaxt bitdi, mövqeni bağla ({pnl:+.1f}$)."
        else:
            msg = None

        if msg:
            send(msg)

        state["closed"].append({
            "id": s["id"],
            "ts": s["ts"],
            "side": s["side"],
            "label": s["label"],
            "outcome": out,
            "entry": float(s.get("entry", 0.0)),
            "score": s.get("score"),
            "etype": s.get("etype"),
            "sl_d": s.get("sl_d"),
            "tp1": bool(tp1),
            "vol": bool(s.get("vol", False)),
            "gross": float(pnl),
            "closed_at": today,
            "closed_ts": str(df.index[-1]),
        })

    state["open"] = still


# ---------------- YENİ: TAM BAZAR ANALİZİ ----------------
TF_NAMES = [(5, "M5", 1), (15, "M15", 2), (60, "H1", 3), (240, "H4", 4), (1440, "D1", 3)]
TF_SPANS = {5: (20, 50), 15: (20, 50), 60: (20, 50), 240: (20, 50), 1440: (5, 10)}
TF_THR = {5: 0.5, 15: 1.0, 60: 2.0, 240: 4.0, 1440: 8.0}
LEVEL_TFS = [(15, 5, 1), (60, 4, 2), (240, 3, 3), (1440, 2, 4)]
ARROW = {"BUY": "↑", "SELL": "↓", "NEUTRAL": "↔"}


def tf_trend(df, minutes):
    b = closed_bars(df, minutes)
    fast, slow = TF_SPANS[minutes]

    if len(b) < slow + 5:
        return "NEUTRAL"

    close = b["close"]
    gap = (
        close.ewm(span=fast).mean().iloc[-1]
        - close.ewm(span=slow).mean().iloc[-1]
    )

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

            out.append({
                "price": sum(x[0] for x in g) / len(g),
                "weight": sum(x[1] for x in g),
                # nümayiş üçün məhdud güc: hər timeframe bir dəfə sayılır (+ ən çox 3 əlavə toxunuş)
                "strength": sum(best.values()) + min(len(g) - 1, 3),
                "n": len(g),
                "last_ts": max(x[4] for x in g),
            })

    for p in pts:
        if grp and p[0] - grp[0][0] > gap:
            flush(grp)
            grp = []
        grp.append(p)

    flush(grp)
    return out


def liquidity_pools(pts, gap=2.5):
    # bərabər zirvələr / bərabər dibləri: stop-lossların yığıldığı yerlər
    res = {"high": [], "low": []}

    for kind in ("high", "low"):
        ps = sorted(
            (p for p in pts if p[2] == kind and p[3] in (15, 60)),
            key=lambda x: x[0],
        )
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
    cands = [l["price"] for l in levels if l["weight"] >= 3]
    cands += pools["high"] + pools["low"]

    for k in range(1, 7):
        c = df.iloc[-k]
        for L in cands:
            if c.high > L + 0.5 and c.close < L:
                return f"{df.index[-k].strftime('%H:%M')} UTC: {L:.1f} zirvə likvidliyi süpürüldü (aşağı işarə)"
            if c.low < L - 0.5 and c.close > L:
                return f"{df.index[-k].strftime('%H:%M')} UTC: {L:.1f} dib likvidliyi süpürüldü (yuxarı işarə)"

    return None


def level_touches(df, price, since):
    # səviyyə yarandıqdan 1 saat sonra qiymətin neçə dəfə ona toxunduğu
    seg = df[df.index > since + pd.Timedelta(minutes=60)]

    if seg.empty:
        return 0

    hit = ((seg["low"] <= price + 0.5) & (seg["high"] >= price - 0.5)).values
    runs = int((hit[1:] & ~hit[:-1]).sum()) + (1 if hit[0] else 0)
    return runs


def zone_map(price, levels, score):
    # Cassandra tipli xəritə: qərar nöqtəsi + bias + biasın istiqamətində zonalar
    cands = [l for l in levels if l["strength"] >= 5 and abs(l["price"] - price) <= 30]

    if not cands:
        return {"bias": "NEUTRAL", "qn": None, "zones": [], "counter": [], "nearest": None}

    qn = max(cands, key=lambda l: (l["strength"], -abs(l["price"] - price)))
    q = qn["price"]

    if price > q + 2 and score >= 1:
        bias = "BUY"
    elif price < q - 2 and score <= -1:
        bias = "SELL"
    else:
        bias = "NEUTRAL"

    zones, counter = [], []

    if bias == "BUY":
        zones = sorted(
            [l for l in levels if q <= l["price"] < price - 1.0 and l is not qn],
            key=lambda l: -l["price"],
        )[:4]
        counter = sorted([l for l in levels if l["price"] > price + 1.0], key=lambda l: l["price"])[:2]
    elif bias == "SELL":
        zones = sorted(
            [l for l in levels if price + 1.0 < l["price"] <= q and l is not qn],
            key=lambda l: l["price"],
        )[:4]
        counter = sorted([l for l in levels if l["price"] < price - 1.0], key=lambda l: -l["price"])[:2]

    return {
        "bias": bias,
        "qn": qn,
        "zones": zones,
        "counter": counter,
        "nearest": zones[0] if zones else None,
    }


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

    sup = sorted(
        [l for l in levels if l["price"] < price - 0.5],
        key=lambda l: -l["price"],
    )
    res = sorted(
        [l for l in levels if l["price"] > price + 0.5],
        key=lambda l: l["price"],
    )

    direction = "BUY" if score >= 4 else ("SELL" if score <= -4 else "NEUTRAL")

    for l in levels:
        l["touches"] = level_touches(full, l["price"], l["last_ts"])
        l["fresh"] = l["touches"] == 0

    zmap = zone_map(price, levels, score)

    return {
        "price": price,
        "trends": trends,
        "score": score,
        "total": total,
        "direction": direction,
        "sup": sup,
        "res": res,
        "liq_above": min((p for p in pools["high"] if p > price), default=None),
        "liq_below": max((p for p in pools["low"] if p < price), default=None),
        "sweep": detect_sweep(full, levels, pools),
        "zmap": zmap,
        "risk": risk_dists(full),
        "levels": levels,
    }


def trend_line(ana):
    return " | ".join(f"{k} {ARROW[v]}" for k, v in ana["trends"].items())


def fmt_levels(lst, n=3):
    if not lst:
        return "yoxdur"
    return ", ".join(f"{l['price']:.1f}(×{l['strength']})" for l in lst[:n])


def ana_summary(ana):
    return (
        f"Trend: {trend_line(ana)}\n"
        f"Müqavimət: {fmt_levels(ana['res'], 2)}\n"
        f"Dəstək: {fmt_levels(ana['sup'], 2)}"
    )


def zone_line(l):
    tag = "🆕 fresh" if l.get("fresh") else f"{l.get('touches', 0)} toxunuş"
    return f"• {l['price']:.1f} (×{l['strength']}) {tag}"


def action_line(ana, state, t):
    z = ana["zmap"]
    tr = ana["trends"]

    if state is not None:
        if state["open"]:
            return "Açıq: " + ", ".join(f"#{o['id']} {o['side']} ({o['entry']:.2f})" for o in state["open"]) + ". TP1/SL-i gözlə."

        hr, _ = risk_halt(state, t)
        if hr:
            return f"Fasilə: {hr}."

        if state["pending"]:
            p = state["pending"][0]
            return f"Plan #P{p['pid']} {p['side']}: {p['entry']:.2f} zonası gözlənilir."

    if z["bias"] == "NEUTRAL":
        return "Girmə: bias aydın deyil."

    if (z["bias"] == "BUY" and tr["M5"] == "SELL" and tr["M15"] == "SELL") or (
        z["bias"] == "SELL" and tr["M5"] == "BUY" and tr["M15"] == "BUY"
    ):
        return "Girmə: geri çəkilmə mərhələsidir, təsdiq gözlə."

    n = z["nearest"]
    txt = f"İzlə: {z['bias']} fürsəti"
    if n:
        txt += f", ən yaxın zona {n['price']:.1f}" + (" (fresh)" if n.get("fresh") else "")
    return txt + "."


def make_report(ana, t, state=None):
    z = ana["zmap"]
    word = {"BUY": "BUY", "SELL": "SELL", "NEUTRAL": "NEYTRAL"}[z["bias"]]
    tr = " ".join(f"{k}{ARROW[ana['trends'][k]]}" for k in ("M5", "M15", "H1", "H4"))

    txt = f"📊 GOLD {t.strftime('%H:%M')} UTC | {ana['price']:.2f}\n"
    txt += f"Bias: {word} | {tr}\n"
    txt += f"👉 {action_line(ana, state, t)}\n"

    parts = []
    if z["qn"]:
        parts.append(f"Qərar nöqtəsi {z['qn']['price']:.1f}")
    parts.append(f"Müqavimət {fmt_levels(ana['res'], 2)}")
    parts.append(f"Dəstək {fmt_levels(ana['sup'], 2)}")
    txt += " | ".join(parts)
    return txt


def maybe_report(state, t, ana, df=None):
    lr = state.get("last_report")

    if lr and (t - pd.Timestamp(lr)) < pd.Timedelta(minutes=REPORT_EVERY_MIN):
        return

    text = make_report(ana, t, state)
    lc = state.get("last_chart")
    chart_due = (not lc) or (t - pd.Timestamp(lc)) >= pd.Timedelta(minutes=REPORT_CHART_EVERY_MIN)

    sent_photo = False
    if chart_due and df is not None:
        try:
            send_photo(make_chart_pro(df, ana, title="BAZAR XƏRİTƏSİ"), text)
            state["last_chart"] = str(t)
            sent_photo = True
        except Exception as e:
            print("Hesabat şəkli göndərilmədi:", e)

    if not sent_photo:
        send(text)

    state["last_report"] = str(t)


# ---------------- YENİ: VAHİD SİSTEM (plan + setup + təsdiq) ----------------
CONFIRM_WAIT_CANDLES = 6   # toxunuşdan sonra təsdiq şamını gözləmə (30 dəq)


def sell_ok(df):
    if not BUY_TREND_M5:
        return True

    close = df["close"]
    e20 = close.ewm(span=20).mean()
    e50 = close.ewm(span=50).mean()

    if not (e20.iloc[-1] < e50.iloc[-1] and e20.iloc[-1] < e20.iloc[-4]):
        return False

    if close.iloc[-1] > e50.iloc[-1]:
        return False

    recent_low = df["low"].iloc[-DROP_LOOKBACK:].min()
    if close.iloc[-1] - recent_low > BUY_MAX_DROP:
        return False

    return True


LEVEL_BUFFER = 0.5   # TP səviyyənin bu qədər qarşısında qoyulur


def fit_risk(ana, side, entry):
    # TP1/TP2 real müqavimət və dəstəyə uyğunlaşdırılır, SL ATR-dan gəlir
    base = ana["risk"]
    sl, tp1, tp2 = base["sl"], base["tp1"], base["tp2"]
    levels = ana["res"] if side == "BUY" else ana["sup"]
    L = next(
        (
            l for l in levels
            if l["strength"] >= 3 and ((l["price"] > entry) if side == "BUY" else (l["price"] < entry))
        ),
        None,
    )

    if L is not None:
        cap = abs(L["price"] - entry) - LEVEL_BUFFER
        if cap < tp2:
            if cap >= tp1 * 1.2:
                tp2 = round(cap, 1)
            else:
                tp1 = round(max(cap, 0.0), 1)
                tp2 = tp1

    return {"sl": sl, "tp1": tp1, "tp2": tp2}


def rr_ok(risk):
    return (
        risk["tp1"] / risk["sl"] >= MIN_RR1
        and risk["tp2"] / risk["sl"] >= MIN_RR2
        and risk["tp2"] - risk["tp1"] >= 1.0
    )


def erratic(df):
    # kəskin sıçrayış və ya nizamsız (əks istiqamətli iri şamlar) hərəkət
    a5 = atr5(df)
    c = df.iloc[-1]
    p = df.iloc[-2]
    r1 = float(c.high - c.low)
    r2 = float(p.high - p.low)
    spike = r1 >= 3.0 * a5
    whip = r1 >= 2.0 * a5 and r2 >= 2.0 * a5 and (c.close - c.open) * (p.close - p.open) < 0
    return bool(spike or whip)


def can_open(state, side, risk_sl):
    opens = state["open"]

    if len(opens) >= MAX_OPEN:
        return False, f"açıq əməliyyat limiti ({MAX_OPEN}) dolub"

    if any(o["side"] != side for o in opens):
        return False, "əks istiqamətdə açıq əməliyyat var"

    total = sum(float(o.get("sl_d") or SL) for o in opens) + risk_sl
    if total > TOTAL_RISK_LIMIT:
        return False, f"ümumi risk limiti ({TOTAL_RISK_LIMIT:.0f}$) aşılır"

    return True, ""


def entry_gates(df, ana, side, entry):
    # bütün giriş mənbələri (plan və köhnə setup) eyni qapılardan keçir
    opp = "SELL" if side == "BUY" else "BUY"
    if H1_HARD and ana["trends"]["H1"] == opp:
        return False, "H1 əsas trend əks istiqamətdədir"

    if ana["risk"]["tp1"] < 6 * SPREAD_EST:
        return False, "spread TP1-ə görə çoxdur"

    if erratic(df):
        return False, "kəskin və nizamsız şam hərəkəti, gözlə"

    if side == "BUY":
        if H1_HARD and ana["score"] < PLAN_MIN_SCORE:
            return False, "ümumi istiqamət BUY deyil"
        if not buy_ok(df):
            return False, "M5 trend və ya sərt düşüş filtri"
    else:
        if H1_HARD and ana["score"] > -PLAN_MIN_SCORE:
            return False, "ümumi istiqamət SELL deyil"
        if not sell_ok(df):
            return False, "M5 trend və ya sərt qalxış filtri"

    risk = fit_risk(ana, side, entry)
    if not rr_ok(risk):
        return False, f"risk/mükafat zəifdir (SL {risk['sl']:.1f}$, TP1 {risk['tp1']:.1f}$, TP2 {risk['tp2']:.1f}$)"

    return True, ""


def rsi14(df, period=14):
    d = df["close"].diff()
    up = d.clip(lower=0).ewm(alpha=1 / period, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / period, adjust=False).mean()
    last_dn = float(dn.iloc[-1])
    if last_dn == 0:
        return 100.0
    rs = float(up.iloc[-1]) / last_dn
    return 100.0 - 100.0 / (1.0 + rs)


def atr5(df, period=14):
    pc = df["close"].shift(1)
    tr = pd.concat(
        [df["high"] - df["low"], (df["high"] - pc).abs(), (df["low"] - pc).abs()],
        axis=1,
    ).max(axis=1)
    v = tr.rolling(period).mean().iloc[-1]
    return float(v) if pd.notna(v) else 1.0


def signal_score(df, ana, side, entry):
    # 0-10: trend 0-3 (M15/H1/H4), momentum 0-2, qiymət hərəkəti 0-2, boşluq 0-2, volatillik 0-1
    tr = ana["trends"]
    opp = "SELL" if side == "BUY" else "BUY"
    risk = ana["risk"]

    t = sum(1 for k in ("M15", "H1", "H4") if tr[k] == side)
    if tr["H1"] == opp:
        t -= 1
    if tr["H4"] == opp:
        t -= 1
    trend = max(0, min(3, t))

    close = df["close"]
    e20 = close.ewm(span=20).mean()
    slope = float(e20.iloc[-1] - e20.iloc[-4])
    r = rsi14(df)
    if side == "BUY":
        mom = (1 if slope > 0 else 0) + (1 if 50 <= r <= 75 else 0)
    else:
        mom = (1 if slope < 0 else 0) + (1 if 25 <= r <= 50 else 0)

    same = ana["sup"] if side == "BUY" else ana["res"]
    at_level = any(
        l["strength"] >= 3
        and 0 <= ((entry - l["price"]) if side == "BUY" else (l["price"] - entry)) <= 3.0
        for l in same
    )
    sw = ana.get("sweep") or ""
    sweep = (side == "BUY" and "dib likvidliyi" in sw) or (side == "SELL" and "zirvə likvidliyi" in sw)
    action = (1 if at_level else 0) + (1 if (sweep or ana["zmap"]["bias"] == side) else 0)

    opp_levels = ana["res"] if side == "BUY" else ana["sup"]
    near = next(
        (
            l for l in opp_levels
            if l["strength"] >= 3
            and ((l["price"] > entry) if side == "BUY" else (l["price"] < entry))
        ),
        None,
    )
    if near is None:
        room = 2
    else:
        dist = abs(near["price"] - entry)
        room = 2 if dist >= risk["tp2"] + 1.0 else (1 if dist >= risk["tp1"] + 1.0 else 0)

    vol = 1 if atr_ratio(df) <= 2.0 else 0

    comp = {"trend": trend, "momentum": mom, "action": action, "room": room, "vol": vol}
    return max(0, min(10, sum(comp.values()))), comp


def score_grade(sc):
    if sc >= 8:
        return "Çox güclü"
    if sc >= 6:
        return "Güclü"
    return "Normal" if sc >= MIN_SCORE else "Zəif"


def score_gate(df, ana, side, entry):
    sc, comp = signal_score(df, ana, side, entry)
    tr = ana["trends"]
    opp = "SELL" if side == "BUY" else "BUY"
    opposing = [k for k in ("M15", "H1", "H4") if tr[k] == opp]
    need = MIN_SCORE

    if opposing:
        # əks timeframe girişi bloklamır, amma daha güclü M5/M15 təsdiqi və daha yüksək bal tələb olunur
        if tr["M5"] != side:
            return False, "əks timeframe (" + "/".join(opposing) + ") var, M5 təsdiqi yoxdur", sc, comp
        if ("H1" in opposing or "H4" in opposing) and "M15" not in opposing and tr["M15"] != side:
            return False, "H1/H4 əksdir, M15 təsdiqi yoxdur", sc, comp
        need += 2 if "M15" in opposing else 1
        if len(opposing) >= 2:
            need += 1

    if sc < need:
        extra = f", əks timeframe {'/'.join(opposing)} üçün tələb {need}" if opposing else ""
        return False, f"zəif siqnal ({sc}/10, minimum {MIN_SCORE}{extra})", sc, comp

    return True, "", sc, comp


def risk_halt(state, t):
    # gündəlik zərər limiti və ardıcıl SL-dən sonra fasilə
    today = t.strftime("%Y-%m-%d")
    day_pnl = sum(r["gross"] for r in state["closed"] if r.get("closed_at") == today)
    if day_pnl <= -DAILY_MAX_LOSS:
        return f"gündəlik zərər limiti dolub ({day_pnl:+.1f}$)", "loss:" + today

    rows = sorted(state["closed"], key=lambda r: r.get("closed_ts") or r["ts"])
    if len(rows) >= PAUSE_AFTER_SL and all(r["outcome"] == "SL" for r in rows[-PAUSE_AFTER_SL:]):
        lt = pd.Timestamp(rows[-1].get("closed_ts") or rows[-1]["ts"])
        if (t - lt) < pd.Timedelta(minutes=PAUSE_MIN):
            until = (lt + pd.Timedelta(minutes=PAUSE_MIN)).strftime("%H:%M")
            return f"ardıcıl {PAUSE_AFTER_SL} SL, fasilə {until} UTC-dək", "sl:" + str(rows[-1]["id"])

    return None, None


def in_cooldown(state, t):
    le = state.get("last_entry_ts")
    return bool(le) and (t - pd.Timestamp(le)) < pd.Timedelta(minutes=PLAN_COOLDOWN_MIN)


def make_plan(df, ana):
    close = df["close"]
    e20 = float(close.ewm(span=20).mean().iloc[-1])
    e50 = float(close.ewm(span=50).mean().iloc[-1])
    c = float(close.iloc[-1])

    b15 = bias_closed(df, 15)
    b60 = bias_closed(df, 60)

    for side in ("BUY", "SELL"):
        opp = "SELL" if side == "BUY" else "BUY"
        if b15 == opp or (not M15_SOFT and b15 != side) or (H1_HARD and b60 == opp):
            continue
        if PLAN_NEED_H1 and b60 != side:
            continue

        gap = c - e20 if side == "BUY" else e20 - c
        if not (PLAN_MIN_GAP <= gap <= PLAN_MAX_DIST):
            continue

        ok, _ = entry_gates(df, ana, side, e20)
        if not ok:
            continue

        ok2, _, _, _ = score_gate(df, ana, side, e20)
        if not ok2:
            continue

        # EMA20 ilə EMA50 bir-birinə yaxındırsa ləğv səviyyəsi girişin dibində qalırdı
        dist = max(abs(e20 - e50) + 1.0, PLAN_MIN_INVAL)
        inval = e20 - dist if side == "BUY" else e20 + dist
        return {"side": side, "entry": round(e20, 2), "inval": round(inval, 2)}

    return None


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
        ax.add_patch(
            Rectangle(
                (i - 0.3, min(r.open, r.close)),
                0.6,
                max(abs(r.close - r.open), 0.05),
                color=col,
            )
        )

    ax.plot(range(n), e20, color="#58a6ff", lw=1.3, label="EMA20")
    ax.plot(range(n), e50, color="#f0883e", lw=1.3, label="EMA50")

    ys = [float(d.low.min()), float(d.high.max())]
    trade = None

    if side and entry is not None:
        trade = levels_for(side, entry, risk or ana.get("risk"))
        ys += [trade[0], trade[2], entry]

    lo, hi = min(ys) - 4, max(ys) + 4
    lbl = dict(facecolor=bg, edgecolor="none", pad=1.0, alpha=0.75)

    qn = ana["zmap"]["qn"]
    if qn and lo <= qn["price"] <= hi:
        ax.hlines(qn["price"], 0, n - 1, colors="#f0b90b", linewidth=2.4, alpha=0.9)
        ax.text(n - 1, qn["price"], "QƏRAR NÖQTƏSİ " + format(qn["price"], ".1f"),
                color="#f0b90b", ha="right", va="bottom", fontsize=8.5, bbox=lbl)

    for l in ana["res"][:5]:
        if lo <= l["price"] <= hi:
            ax.hlines(l["price"], 0, n - 1, colors="#ff7b72", linestyles="--",
                      linewidth=0.7 + 0.2 * min(l["strength"], 8), alpha=0.85)
            ax.text(0.5, l["price"], "R " + format(l["price"], ".1f") + " ×" + str(l["strength"]) + (" ★" if l.get("fresh") else ""),
                    color="#ff7b72", va="bottom", fontsize=7.5, bbox=lbl)

    for l in ana["sup"][:5]:
        if lo <= l["price"] <= hi:
            ax.hlines(l["price"], 0, n - 1, colors="#3fb950", linestyles="--",
                      linewidth=0.7 + 0.2 * min(l["strength"], 8), alpha=0.85)
            ax.text(0.5, l["price"], "S " + format(l["price"], ".1f") + " ×" + str(l["strength"]) + (" ★" if l.get("fresh") else ""),
                    color="#3fb950", va="top", fontsize=7.5, bbox=lbl)

    for key, arrow in (("liq_above", "↑"), ("liq_below", "↓")):
        v = ana.get(key)
        if v and lo <= v <= hi:
            ax.hlines(v, 0, n - 1, colors="#d2a8ff", linestyles=":", linewidth=1.3)
            ax.text(n - 1, v, "LİK" + arrow + " " + format(v, ".1f"), color="#d2a8ff",
                    ha="right", va="bottom", fontsize=7.5, bbox=lbl)

    if zone is not None and lo <= zone <= hi:
        ax.hlines(zone, 0, n - 1, colors="#f0b90b", linestyles="--", linewidth=1.0)

    if trade:
        sl, tp1, tp2 = trade
        ax.fill_between([n - 30, n + 12], sl, entry, color="#ff5252", alpha=0.15)
        ax.fill_between([n - 30, n + 12], entry, tp2, color="#00e676", alpha=0.12)
        for y, col, ls, txt in (
            (entry, "#58a6ff", "-", entry_label + " " + format(entry, ".2f")),
            (sl, "#ff5252", "-", "SL " + format(sl, ".2f")),
            (tp1, "#00e676", "-", "TP1 " + format(tp1, ".2f")),
            (tp2, "#00e676", "--", "TP2 " + format(tp2, ".2f")),
        ):
            ax.hlines(y, n - 30, n + 12, colors=col, linestyles=ls, linewidth=1.3)
            ax.text(n + 13, y, txt, color=col, va="center", fontsize=8.5)

    last = float(d["close"].iloc[-1])
    ax.hlines(last, 0, n + 12, colors="#8b949e", linestyles=":", linewidth=0.8)
    if not (trade and abs(last - entry) < 2.5):
        ax.text(n + 13, last, format(last, ".2f"), color="white", va="center", fontsize=8,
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

    ax.set_title(
        "XAUUSD M5 | " + title + " | " + d.index[-1].strftime("%d.%m %H:%M") + " UTC",
        color="white", fontsize=11,
    )
    ax.text(0.01, 0.985,
            trend_line(ana) + "   →   " + ana["direction"] + " (" + format(ana["score"], "+d") + "/" + str(ana["total"]) + ")",
            transform=ax.transAxes, color="white", va="top", fontsize=8.5,
            bbox=dict(facecolor="#161b22", edgecolor="#30363d", pad=3))
    ax.legend(loc="upper left", bbox_to_anchor=(0.0, 0.925), facecolor=bg, edgecolor="#30363d", labelcolor="white", fontsize=8)

    buf = io.BytesIO()
    fig.savefig(buf, format="png", bbox_inches="tight", facecolor=fig.get_facecolor())
    plt.close(fig)
    buf.seek(0)
    return buf


def emit_entry(df, state, ana, side, entry, zone, label, ts, confirm_text, plan_id=None):
    risk = fit_risk(ana, side, entry)
    sl, tp1, tp2 = levels_for(side, entry, risk)
    sid = state["next_id"]
    vol = atr_ratio(df) > 2.0
    score, comp = signal_score(df, ana, side, entry)

    note = (confirm_text or "").strip()

    caption = (
        f"✅ GİR | #{sid}\n"
        f"GOLD — {side}\n"
        f"{entry:.2f}\n"
        f"STOP LOSS\n"
        f"{sl:.2f}\n"
        f"TAKE PROFIT 1\n"
        f"{tp1:.2f}\n"
        f"TAKE PROFIT 2\n"
        f"{tp2:.2f}\n"
        f"Keyfiyyət balı: {score_grade(score)} ({score}/10)\n"
        f"Timeframe: M5\n\n"
        f"{entry - MAX_PRICE_DRIFT:.2f}-{entry + MAX_PRICE_DRIFT:.2f} aralığındadırsa gir. "
        f"TP1 vurulanda SL girişə çəkilir."
    )

    if vol:
        caption += "\n⚠️ Volatillik yüksək."

    if note:
        caption += "\n⚠️ Bildiriş " + note

    caption += "\nMaliyyə məsləhəti deyil."

    try:
        send_photo(
            make_chart_pro(df, ana, side=side, entry=entry, zone=zone, title=side + " GİRİŞ", risk=risk),
            caption,
        )
    except Exception as e:
        print("Şəkil göndərilmədi:", e)
        send(caption)

    state["open"].append({
        "id": sid,
        "ts": str(ts),
        "side": side,
        "label": label,
        "zone": float(zone),
        "entry": float(entry),
        "tp1_notified": False,
        "vol": bool(vol),
        "sl_d": float(risk["sl"]),
        "tp1_d": float(risk["tp1"]),
        "tp2_d": float(risk["tp2"]),
        "score": int(score),
        "etype": "FAST" if str(label).startswith("MOM") else "PULLBACK",
    })
    state["next_id"] = sid + 1
    state["last_entry_ts"] = str(ts)
    dkey = pd.Timestamp(ts).strftime("%Y-%m-%d")
    state["day"] = {"d": dkey, "n": day_count(state, pd.Timestamp(ts)) + 1}
    print(caption)


def maybe_create_plan(df, state, t, ana):
    if state["pending"] or in_cooldown(state, t):
        return

    lp = state.get("last_plan_ts")
    if lp and (t - pd.Timestamp(lp)) < pd.Timedelta(minutes=PLAN_COOLDOWN_MIN):
        return

    plan = make_plan(df, ana)
    if not plan:
        return

    if repeat_zone(state, plan["side"], plan["entry"], t):
        print("Eyni zonada yaxın vaxtda siqnal olub, plan yaradılmadı.")
        return

    ok_o, why_o = can_open(state, plan["side"], ana["risk"]["sl"])
    if not ok_o:
        print("Plan yaradılmadı:", why_o)
        return

    side, entry, inval = plan["side"], plan["entry"], plan["inval"]
    risk = fit_risk(ana, side, entry)
    sl, tp1, tp2 = levels_for(side, entry, risk)
    sc, _ = signal_score(df, ana, side, entry)
    pid = state["next_plan"]
    c = float(df["close"].iloc[-1])
    col = "yaşıl" if side == "BUY" else "qırmızı"

    move = "enib" if side == "BUY" else "çıxıb"

    text = (
        f"📋 HAZIRLIQ #P{pid} | GOLD — {side}\n"
        f"⏳ Hələ girmə: qiymət {entry:.2f}-ə {move} {col} şamla bağlananda \"GİR\" yazacam.\n"
        f"Hazırkı: {c:.2f} | Ləğv: {inval:.2f} keçilərsə\n"
        f"SL {sl:.2f} | TP1 {tp1:.2f} | TP2 {tp2:.2f}\n"
        f"Bal: {score_grade(sc)} ({sc}/10) | Plan {PLAN_EXPIRE_CANDLES * 5 // 60} saat qüvvədədir."
    )

    try:
        send_photo(
            make_chart_pro(df, ana, side=side, entry=entry, zone=entry, title="HAZIRLIQ " + side, risk=risk),
            text,
        )
    except Exception as e:
        print("Şəkil göndərilmədi:", e)
        send(text)

    state["pending"].append({
        "pid": pid,
        "ts": str(t),
        "side": side,
        "entry": float(entry),
        "inval": float(inval),
        "touch_notified": False,
    })
    state["next_plan"] = pid + 1
    state["last_plan_ts"] = str(t)
    print(f"Plan yaradıldı: {side} @ {entry:.2f}")


def repeat_zone(state, side, price, t):
    # eyni tərəf və eyni qiymət zonasında yaxın vaxtda siqnal olubmu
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


def side_stats(rows):
    n = len(rows)
    return {
        "n": n,
        "ok": sum(1 for r in rows if r.get("tp1")),
        "tp2": sum(1 for r in rows if r["outcome"] == "TP2"),
        "be": sum(1 for r in rows if r["outcome"] == "BE"),
        "sl": sum(1 for r in rows if r["outcome"] == "SL"),
        "tm": sum(1 for r in rows if r["outcome"] == "TIME"),
        "pnl": sum(r["gross"] for r in rows),
    }


def daily_report(state, t):
    today = t.strftime("%Y-%m-%d")
    since = (t - pd.Timedelta(days=30)).strftime("%Y-%m-%d")
    closed = state["closed"]
    day_rows = [r for r in closed if r.get("closed_at") == today]
    opened = [r for r in closed + state["open"] if str(r["ts"])[:10] == today]
    mon_rows = [r for r in closed if r.get("closed_at", "") >= since]

    def pct(a_, b_):
        return f"{100.0 * a_ / b_:.0f}%" if b_ else "-"

    tot = side_stats(day_rows)
    cancel = (state.get("plan_cancel") or {}).get(today, 0)

    txt = f"📅 GÜNLÜK HESABAT | {today}\n"
    txt += f"BUY siqnalları: {sum(1 for r in opened if r['side'] == 'BUY')}\n"
    txt += f"SELL siqnalları: {sum(1 for r in opened if r['side'] == 'SELL')}\n"
    txt += f"TP1: {tot['ok']}\n"
    txt += f"TP2: {tot['tp2']}\n"
    txt += f"SL: {tot['sl']}\n"
    txt += f"Ləğv edilmiş planlar: {cancel}\n"
    txt += f"Uğur faizi: {pct(tot['ok'], tot['n'])}\n"
    txt += f"Ümumi nəticə: {tot['pnl']:+.1f}$\n"

    for side in ("BUY", "SELL"):
        st = side_stats([r for r in day_rows if r["side"] == side])
        if st["n"]:
            txt += f"{side}: uğurlu {st['ok']} | uğursuz {st['sl']} | ≈ {st['pnl']:+.1f}$\n"

    res = {sd: side_stats([r for r in mon_rows if r["side"] == sd]) for sd in ("BUY", "SELL")}
    b_, s_ = res["BUY"], res["SELL"]
    txt += "\nSon 30 gün: "
    txt += " | ".join(
        f"{sd} {res[sd]['n']} giriş, SL {res[sd]['sl']}, {res[sd]['pnl']:+.1f}$" for sd in ("BUY", "SELL") if res[sd]["n"]
    ) or "məlumat yoxdur"
    txt += "\n"

    if b_["n"] and s_["n"]:
        a_b, a_s = b_["pnl"] / b_["n"], s_["pnl"] / s_["n"]
        better = "BUY" if a_b > a_s else ("SELL" if a_s > a_b else "bərabər")
        note = " (nümunə azdır)" if min(b_["n"], s_["n"]) < 5 else ""
        txt += f"Daha yaxşı istiqamət: {better}{note}\n"

    allm = side_stats(mon_rows)
    if allm["n"]:
        sl_pct = 100.0 * allm["sl"] / allm["n"]
        if allm["n"] >= 10 and (allm["pnl"] < 0 or sl_pct > 55):
            txt += "⚠️ Son 30 gündə nəticə zəifdir: real girmə, qaydaları yenidən yoxla.\n"

    txt += "(spreadsiz, 0.01 lot). Maliyyə məsləhətçisi deyiləm."
    return txt


def lag_text(candle_start):
    # yalnız 5 dəqiqədən çox gecikmə olarsa göstərilir
    try:
        now = pd.Timestamp.now(tz="UTC").tz_localize(None)
        m = (now - (pd.Timestamp(candle_start) + pd.Timedelta(minutes=5))).total_seconds() / 60
        return f" (gecikmə ≈ {m:.0f} dəq)" if m >= 5 else ""
    except Exception:
        return ""


def process_pending(df, state, ana, block_reason=None):
    still = []
    emitted = 0
    n_before = len(state["pending"])

    for p in state["pending"]:
        pts = pd.Timestamp(p["ts"])
        side = p["side"]
        entry = p["entry"]
        inval = p["inval"]
        tag = f"#P{p['pid']}"
        after = df[df.index > pts]

        # 1) ləğv: M5 şam ləğv səviyyəsini keçib bağlanıb
        if len(after):
            broken = (
                (after["close"] < inval).any()
                if side == "BUY"
                else (after["close"] > inval).any()
            )
            if broken:
                brk = (
                    after.index[after["close"] < inval][0]
                    if side == "BUY"
                    else after.index[after["close"] > inval][0]
                )
                send(
                    f"⛔ GİRMƏ | {tag}: plan ləğv, M5 şam {brk.strftime('%H:%M')} UTC-də "
                    f"{inval:.2f}-i keçib bağlandı{lag_text(brk)}."
                )
                continue

        # 1b) M15 trend əks tərəfə dönübsə plan ləğv olur
        if bias_closed(df, 15) == ("SELL" if side == "BUY" else "BUY"):
            send(f"⛔ GİRMƏ | {tag}: M15 trend dəyişdi, plan ləğv.")
            continue

        # 2) toxunuş
        if len(after):
            touched = (
                after[after["low"] <= entry]
                if side == "BUY"
                else after[after["high"] >= entry]
            )
        else:
            touched = after

        if not len(touched):
            sl_ref = ana["risk"]["sl"] if ana else SL
            last_c = float(df["close"].iloc[-1])
            far = (last_c - entry) if side == "BUY" else (entry - last_c)
            if far > PLAN_RUNAWAY_MULT * sl_ref:
                send(f"⛔ GİRMƏ | {tag}: qiymət zonadan çox uzaqlaşdı, plan ləğv.")
                continue

            if len(after) > PLAN_EXPIRE_CANDLES:
                send(f"⛔ GİRMƏ | {tag}: vaxt bitdi, qiymət zonaya gəlmədi.")
                continue

            if not p.get("touch_notified"):
                # qiymət zonaya çatan kimi izləmə başlasın (şam bağlanmasını gözləmədən)
                try:
                    lv = live_price()
                    if (side == "BUY" and lv <= entry + 0.3) or (side == "SELL" and lv >= entry - 0.3):
                        send(
                            f"📍 {tag}: qiymət ({lv:.2f}) {entry:.2f} zonasına çatdı. "
                            f"Təsdiq şamı gözlənilir, hələ girmə."
                        )
                        p["touch_notified"] = True
                except Exception:
                    pass
            still.append(p)
            continue

        tt = touched.index[0]
        cands = df[df.index >= tt]

        # 3) təsdiq şamı: toxunuş şamı və ya sonrakı şam giriş səviyyəsinin düzgün tərəfində bağlanmalıdır
        if side == "BUY":
            conf = cands[(cands["close"] > entry) & (cands["close"] > cands["open"])]
        else:
            conf = cands[(cands["close"] < entry) & (cands["close"] < cands["open"])]

        if not len(conf):
            if len(cands) > CONFIRM_WAIT_CANDLES:
                send(f"⛔ GİRMƏ | {tag}: toxunuşdan sonra təsdiq şamı gəlmədi.")
                continue

            if not p.get("touch_notified"):
                send(
                    f"📍 {tag}: qiymət {entry:.2f} zonasına çatdı{lag_text(tt)}. "
                    f"Təsdiq şamı gözlənilir, hələ girmə."
                )
                p["touch_notified"] = True

            still.append(p)
            continue

        cc = conf.index[0]
        age = int((df.index > cc).sum())

        if age >= PLAN_ALERT_WINDOW:
            send(f"⛔ GİRMƏ | {tag}: təsdiq gəlmişdi, amma bildiriş gecikdi.")
            continue

        if ana is None:
            still.append(p)
            continue

        if block_reason:
            send(f"⛔ GİRMƏ | {tag}: təsdiq gəldi, amma {block_reason}.")
            continue

        ccl = float(conf["close"].iloc[0])

        # filtrlər təsdiq şamının öz anındakı məlumatla yoxlanır (ən son şamla yox)
        df_cc = df[df.index <= cc]
        ok, why = entry_gates(df_cc, ana, side, ccl)
        if ok and bias_closed(df_cc, 15) != side:
            ok, why = False, "M15 trend dəyişib"

        # təsdiqdən sonrakı şam girişi pozubsa, təsdiq köhnəlib
        later = df[df.index > cc]
        if ok and len(later):
            back = (
                (later["close"] < entry).any()
                if side == "BUY"
                else (later["close"] > entry).any()
            )
            if back:
                ok, why = False, "təsdiqdən sonrakı şam giriş zonasına qayıtdı"

        if not ok:
            send(f"⛔ GİRMƏ | {tag}: təsdiq gəldi, amma {why}.")
            continue

        try:
            live = live_price()
        except Exception as e:
            print("Canlı qiymət alınmadı, giriş göndərilmir:", e)
            still.append(p)
            continue

        if abs(live - ccl) > MAX_PRICE_DRIFT:
            send(f"⛔ GİRMƏ | {tag}: təsdiq gəldi, amma qiymət qaçıb ({live:.2f}).")
            continue

        if repeat_zone(state, side, ccl, cc):
            send(f"⛔ GİRMƏ | {tag}: eyni zonada yaxın vaxtda siqnal olub.")
            continue

        if abs(ccl - entry) > EXT_ZONE_MULT * ana["risk"]["sl"]:
            send(f"⛔ GİRMƏ | {tag}: qiymət zonadan çox uzaqlaşıb.")
            continue

        ok2, why2, _, _ = score_gate(df_cc, ana, side, ccl)
        if not ok2:
            send(f"⛔ GİRMƏ | {tag}: {why2}.")
            continue

        ok_o, why_o = can_open(state, side, ana["risk"]["sl"])
        if not ok_o:
            send(f"⛔ GİRMƏ | {tag}: {why_o}.")
            continue

        if day_count(state, cc) >= MAX_SIGNALS_PER_DAY:
            send(f"⛔ GİRMƏ | {tag}: gündəlik limit ({MAX_SIGNALS_PER_DAY}) dolub.")
            continue

        confirm_text = lag_text(cc)

        emit_entry(df, state, ana, side, live, entry, f"PLAN {side}", cc, confirm_text, plan_id=p["pid"])
        emitted += 1

    cancelled = n_before - len(still) - emitted
    if cancelled > 0:
        day = df.index[-1].strftime("%Y-%m-%d")
        pc = state.setdefault("plan_cancel", {})
        pc[day] = pc.get(day, 0) + cancelled

    state["pending"] = still


# ---------------- ZONA REJİMİ: bot giriş əmri vermir, BUY/SELL zonalarını göstərir ----------------
ZONE_ONLY = os.environ.get("ZONE_ONLY", "1") != "0"
ZONE_NEAR = 20.0            # qiymətdən bu qədər yaxın zonalar elan olunur
ZONE_CAP_STRENGTH = 4       # TP yalnız bu gücdə və ya daha güclü səviyyənin qarşısında qısaldılır
ZONE_STATUS_EMPTY_EVERY_MIN = 60   # aktiv zona yoxdursa status 60 dəqiqədən bir
ZONE_ALERT_DIST = 1.5       # qiymət zonaya bu qədər yaxınlaşanda xəbər verilir
ZONE_EXPIRE_HOURS = 6       # zona bu müddətdən sonra köhnəlir
ZONE_RUNAWAY = 30.0         # qiymət zonadan bu qədər uzaqlaşsa zona aktiv sayılmır
ZONE_MAX_PER_SIDE = 2
ZONE_REPEAT_MIN = 120       # ləğv olunan zona eyni qiymətdə bu müddət ərzində təkrar elan edilmir
ZONE_STATUS_EVERY_MIN = 30


def zone_risk(ana, side, z):
    # SL ATR-dan, TP1/TP2 real səviyyələrə uyğun
    base = ana["risk"]
    sl, tp1, tp2 = base["sl"], base["tp1"], base["tp2"]
    lv = [
        l for l in ana["levels"]
        if l["strength"] >= ZONE_CAP_STRENGTH and ((l["price"] > z + 1.0) if side == "BUY" else (l["price"] < z - 1.0))
    ]
    L = min(lv, key=lambda l: abs(l["price"] - z)) if lv else None

    if L is not None:
        cap = abs(L["price"] - z) - LEVEL_BUFFER
        if cap < tp2:
            if cap >= tp1 * 1.2:
                tp2 = round(cap, 1)
            else:
                tp1 = round(max(cap, 0.0), 1)
                tp2 = tp1

    return {"sl": sl, "tp1": tp1, "tp2": tp2}


def zone_score(ana, side, lvl, risk):
    tr = ana["trends"]
    opp = "SELL" if side == "BUY" else "BUY"
    t = sum(1 for k in ("M15", "H1", "H4") if tr[k] == side) - sum(1 for k in ("H1", "H4") if tr[k] == opp)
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
        if lvl["strength"] < 3:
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

        risk = zone_risk(ana, side, z)
        if not rr_ok(risk):
            diag["rr"] = diag.get("rr", 0) + 1
            continue

        sc = zone_score(ana, side, lvl, risk)
        if sc < MIN_SCORE:
            diag["bal"] = diag.get("bal", 0) + 1
            continue

        d = 1 if side == "BUY" else -1
        inval_d = max(2.0, 0.6 * risk["sl"])
        out.append({
            "side": side,
            "price": round(z, 2),
            "sl": round(z - d * risk["sl"], 2),
            "tp1": round(z + d * risk["tp1"], 2),
            "tp2": round(z + d * risk["tp2"], 2),
            "sl_d": float(risk["sl"]),
            "inval": round(z - d * inval_d, 2),
            "score": int(sc),
            "fresh": bool(lvl.get("fresh")),
            "strength": int(lvl["strength"]),
            "touches": int(lvl.get("touches", 0)),
            "key": f"{side}:{int(round(z / 2.0) * 2)}",
        })

    picked = []
    for side in ("BUY", "SELL"):
        zs = sorted((z for z in out if z["side"] == side), key=lambda z: abs(z["price"] - price))
        picked += zs[:ZONE_MAX_PER_SIDE]

    return picked


def zone_name(zn):
    return "BUY ZONE" if zn["side"] == "BUY" else "SELL ZONE"


ZONE_AL = os.environ.get("ZONE_AL", "1") != "0"   # 0 olarsa bot "AL" demir, yalnız GÖZLƏ/KEÇ


def scanner(df):
    # qeyri-adi həcm (varsa) və güclü qiymət hərəkətini aşkarlayır
    d = df.iloc[-120:]
    rng = d["high"] - d["low"]
    r_last = float(rng.iloc[-1])
    r_med = max(float(rng.iloc[:-1].median()), 0.01)
    ratio = r_last / r_med
    a5 = max(atr5(df), 0.01)
    move = float(df["close"].iloc[-1] - df["close"].iloc[-7])
    mv = abs(move) / a5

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
    dirn = "up" if move > 0 else "down"

    if level == "normal":
        text = "normal hərəkət"
    else:
        text = (
            f"{level} {'yüksəliş' if move > 0 else 'düşüş'} impulsu ({move:+.1f}$ / 6 şam, "
            f"şam ×{ratio:.1f}" + (f", həcm ×{vr:.1f}" if vr is not None else "") + ")"
        )

    return {"level": level, "dir": dirn, "text": text, "has_volume": vr is not None}


def newsreader(t):
    # vacib xəbər təqvimi (NFP, FOMC, CPI, PPI və EXTRA_NEWS); başlıqları oxumur
    now = t + pd.Timedelta(minutes=5)
    cur = news_block(now)
    if cur:
        et, name = cur
        return {"veto": True, "soon": True, "text": f"{name} ({et.strftime('%H:%M')} UTC) ətrafındadır, xəbər vaxtı girmə"}

    nxt = next(((et, nm) for et, nm in sorted(_events(), key=lambda e: e[0]) if et > now), None)
    if nxt:
        mins = int((nxt[0] - now).total_seconds() / 60)
        if mins <= 120:
            return {"veto": False, "soon": True, "text": f"{nxt[1]} {nxt[0].strftime('%H:%M')} UTC ({mins} dəq sonra), diqqətli ol"}
        return {
            "veto": False,
            "soon": False,
            "text": f"2 saatda vacib xəbər yoxdur (növbəti: {nxt[1]} {nxt[0].strftime('%d.%m %H:%M')} UTC)",
        }

    return {"veto": False, "soon": False, "text": "təqvimdə yaxın xəbər yoxdur"}


DIR_CONFIRM_RUNS = 2        # istiqamət dəyişməsi bu qədər ardıcıl yoxlamada təsdiqlənməlidir
CLEAR_RUNS = 2              # KEÇ səbəbi bu qədər ardıcıl yoxlamada yox olmalıdır
AL_LOCK_MIN = 90            # AL verildikdən sonra istiqamət bu müddət kilidlənir
ZONE_HEARTBEAT_MIN = int(os.environ.get("ZONE_HEARTBEAT_MIN", "120"))   # mesaj yoxdursa qısa vəziyyət bildirişi


def reversal_confirmed(df, side, ana):
    # impulsa qarşı dönüş: son 2 şam əks tərəfdə bağlanıb və uyğun likvidlik süpürməsi var
    c = df.iloc[-2:]
    sw = ana.get("sweep") or ""
    if side == "SELL":
        return bool((c["close"] < c["open"]).all()) and "zirvə likvidliyi" in sw
    return bool((c["close"] > c["open"]).all()) and "dib likvidliyi" in sw


def direction_vote(ana, scan, df):
    # bütün modulların nəticəsi bir yerdə: trend, bias, scanner impulsu
    tr = ana["trends"]
    w = {"M5": 1, "M15": 2, "H1": 2, "H4": 2, "D1": 1}
    net = sum(w[k] * (1 if tr[k] == "BUY" else (-1 if tr[k] == "SELL" else 0)) for k in w)
    bias = ana["zmap"]["bias"]
    net += 2 if bias == "BUY" else (-2 if bias == "SELL" else 0)

    imp = None
    if scan["level"] != "normal":
        imp = "BUY" if scan["dir"] == "up" else "SELL"
        k = 4 if scan["level"] == "qeyri-adi" else 3
        net += k if imp == "BUY" else -k

    d = "BUY" if net >= 3 else ("SELL" if net <= -3 else None)
    why = f"xal {net:+d}"

    # Scanner bir tərəfə impuls göstərirsə, əks tərəfə səbəbsiz qərar çıxmır
    if d and imp and d != imp and not reversal_confirmed(df, d, ana):
        return None, net, f"Scanner {imp} impulsu var, {d} üçün təsdiqli dönüş yoxdur"

    if d is None:
        why = f"istiqamət aydın deyil ({why})"

    return d, net, why


def skeptic(df, ana, zn, scan, news):
    # hər zonanı sorğulayır: zəif və riskli olanları dayandırır (veto)
    side = zn["side"]
    opp = "SELL" if side == "BUY" else "BUY"
    tr = ana["trends"]
    veto, notes = [], []

    if news["veto"]:
        veto.append("xəbər vaxtıdır")
    if erratic(df):
        veto.append("kəskin və nizamsız şam hərəkəti")

    vol_high = atr_ratio(df) > 2.0
    touches = zn.get("touches", 0)
    weak = touches >= 6 or zn.get("strength", 3) < 4

    if vol_high and weak:
        veto.append(f"yüksək volatillik və zəif zona ({touches} toxunuş)")
    elif vol_high and scan["level"] != "normal":
        veto.append("volatillik yüksəkdir və impuls güclüdür")
    elif vol_high:
        notes.append("volatillik yüksəkdir")

    against = (side == "BUY" and scan["dir"] == "down") or (side == "SELL" and scan["dir"] == "up")
    if scan["level"] != "normal" and against and not reversal_confirmed(df, side, ana):
        veto.append("Scanner əks impuls göstərir")

    # H4 (yoxsa H1) əks tərəfdədirsə əlavə güclü təsdiq tələb olunur
    big_opp = tr["H4"] == opp or (tr["H4"] not in ("BUY", "SELL") and tr["H1"] == opp)
    if big_opp:
        extra = (
            tr["M5"] == side and tr["M15"] == side
            and zn.get("strength", 3) >= 5 and zn["score"] >= MIN_SCORE + 2
            and not (scan["level"] != "normal" and against)
        )
        if not extra:
            veto.append(f"{'H4' if tr['H4'] == opp else 'H1'} əks istiqamətdədir, əlavə güclü təsdiq yoxdur")

    if ana["zmap"]["bias"] == opp:
        notes.append("bias əks tərəfdədir")
    if touches >= 4 and not any("zəif zona" in v for v in veto):
        notes.append(f"zona {touches} dəfə toxunulub")
    if zn["score"] <= MIN_SCORE:
        notes.append(f"bal sərhəddədir ({zn['score']}/10)")
    if abs(zn["tp1"] - zn["price"]) / zn["sl_d"] < MIN_RR1 + 0.1:
        notes.append("TP1 məsafəsi qısadır")

    return {"veto": veto, "notes": notes[:3]}


def decide_zone(zn, df, ana):
    # veto yoxdursa: AL (şərt ödənib) və ya GÖZLƏ
    buy = zn["side"] == "BUY"
    z = zn["price"]
    price = ana["price"]
    c = df.iloc[-1]
    recent = df.iloc[-3:]
    touched = bool((recent["low"] <= z + 1.0).any()) if buy else bool((recent["high"] >= z - 1.0).any())
    confirm = bool(c.close > z and c.close > c.open) if buy else bool(c.close < z and c.close < c.open)
    beyond = (price - z) if buy else (z - price)

    if ZONE_AL and touched and confirm and 0 <= beyond <= MAX_PRICE_DRIFT:
        return "AL", f"M5 şam zonadan {'yuxarı' if buy else 'aşağı'} bağlandı"

    dist = abs(price - z)
    if dist <= 1.0:
        return "GÖZLƏ", "qiymət zonadadır, təsdiq şamı gözlənilir"

    return "GÖZLƏ", f"qiymət zonadan {dist:.1f}$ {'yuxarıdadır' if price > z else 'aşağıdadır'}"


def zone_message(zn, ana, scan, news, skp, dec, why, cleared=False):
    buy = zn["side"] == "BUY"
    z = zn["price"]
    icon = {"AL": "✅", "GÖZLƏ": "⏳", "KEÇ": "⛔"}[dec]

    txt = ""
    if cleared:
        txt += "✅ Risk aradan qalxdı\n"
    txt += f"{'🟢 ' if buy else '🔴 '}{zone_name(zn)} {z:.2f}\n"
    txt += f"SL {zn['sl']:.2f} | TP1 {zn['tp1']:.2f} | TP2 {zn['tp2']:.2f}\n"

    if scan["level"] != "normal":
        txt += f"📡 {scan['text']}\n"
    if news.get("soon"):
        txt += f"📰 {news['text']}\n"
    if skp["notes"]:
        txt += "🧐 " + "; ".join(skp["notes"]) + "\n"

    txt += f"{icon} QƏRAR: {dec} — {why}"

    if dec == "GÖZLƏ":
        txt += (
            f"\nAL: {'yaşıl' if buy else 'qırmızı'} M5 şam {z:.2f}-dən {'yuxarı' if buy else 'aşağı'} bağlananda. "
            f"Ləğv: {zn['inval']:.2f}-dən {'aşağı' if buy else 'yuxarı'} bağlanarsa."
        )

    return txt


def zone_cancel_message(zn, reason):
    if zn.get("al_sent"):
        return (
            f"⚠️ AL LƏĞV OLUNDU\n"
            f"{zone_name(zn)} {zn['price']:.2f}\n"
            f"Səbəb: {reason}.\n"
            f"Giriş etmisənsə SL qaydasına bax. Yeni giriş yoxdur."
        )
    return (
        f"⛔ ZONA LƏĞV OLUNDU\n"
        f"{zone_name(zn)} {zn['price']:.2f}\n"
        f"Səbəb: {reason}.\n"
        f"Bu zonadan girmə."
    )


def al_levels(zn, entry):
    d = 1 if zn["side"] == "BUY" else -1
    return {
        "sl": zn["sl_d"],
        "tp1": abs(zn["tp1"] - zn["price"]),
        "tp2": abs(zn["tp2"] - zn["price"]),
    }, (entry - d * zn["sl_d"], entry + d * abs(zn["tp1"] - zn["price"]), entry + d * abs(zn["tp2"] - zn["price"]))


def update_zones(state, df, ana, t, allow_new=True):
    # TƏK QƏRAR MƏRKƏZİ: bütün modullar burada birləşir, Telegram-a yalnız uyğun yekun qərar çıxır
    dc = state.setdefault("dc", {})
    zones = state.setdefault("zones", [])
    seen = state.setdefault("zone_seen", {})
    price = ana["price"]
    last = df.iloc[-1]
    scan = scanner(df)
    news = newsreader(t)

    def emit(text, chart=None):
        if chart is not None:
            try:
                send_photo(make_chart_pro(df, ana, **chart), text)
            except Exception as e:
                print("Şəkil göndərilmədi:", e)
                send(text)
        else:
            send(text)
        dc["last_msg_ts"] = str(t)

    # 1) istiqamət (hysteresis ilə, tez-tez dəyişməsin)
    raw, net, why_dir = direction_vote(ana, scan, df)
    lock = dc.get("lock")
    if lock:
        if pd.Timestamp(lock["until"]) > t:
            raw, why_dir = lock["side"], "AL aktivdir"
        else:
            dc.pop("lock", None)

    rawk = raw or "NONE"
    if rawk == dc.get("dir", "NONE"):
        dc["cand"], dc["cand_cnt"] = None, 0
    else:
        dc["cand_cnt"] = dc.get("cand_cnt", 0) + 1 if dc.get("cand") == rawk else 1
        dc["cand"] = rawk
        if dc["cand_cnt"] >= DIR_CONFIRM_RUNS:
            dc["dir"], dc["cand"], dc["cand_cnt"] = rawk, None, 0

    direction = None if dc.get("dir", "NONE") == "NONE" else dc["dir"]
    dc["why"] = why_dir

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
                reason = (
                    f"M5 şam {bt.strftime('%H:%M')} UTC-də {zn['inval']:.2f}-dən "
                    f"{'aşağı' if buy else 'yuxarı'} bağlandı{lag_text(bt)}"
                )

        if reason is None and (t - zt) > pd.Timedelta(hours=ZONE_EXPIRE_HOURS):
            reason = f"{ZONE_EXPIRE_HOURS} saat keçdi, zona köhnəldi"
        if reason is None and abs(price - zn["price"]) > ZONE_RUNAWAY:
            reason = "qiymət zonadan çox uzaqlaşdı"
        if reason is None and allow_new and not zn.get("al_sent") and zn["side"] != direction:
            reason = "bazar istiqaməti dəyişdi" if direction else "bazar istiqaməti aydın deyil"

        if reason:
            emit(zone_cancel_message(zn, reason))
            seen[zn["key"]] = str(t)
            if zn.get("al_sent"):
                dc.pop("lock", None)
            continue

        if allow_new and not zn.get("al_sent"):
            skp = skeptic(df, ana, zn, scan, news)
            vet = skp["veto"]
            prev = zn.get("last_dec")
            touched = float(last.low) - ZONE_ALERT_DIST <= zn["price"] <= float(last.high) + ZONE_ALERT_DIST
            near = abs(price - zn["price"]) <= 3 * ZONE_ALERT_DIST
            notes = "; ".join(skp["notes"]) if skp["notes"] else "əsas etiraz yoxdur"
            cleared = False

            if zn.get("latch"):
                # bir dəfə KEÇ verilibsə, risk aradan qalxmadan GÖZLƏ/AL şərti verilmir
                if vet:
                    zn["latch"], zn["clear_cnt"] = vet, 0
                    dec, why = "KEÇ", "; ".join(vet)
                else:
                    zn["clear_cnt"] = zn.get("clear_cnt", 0) + 1
                    if zn["clear_cnt"] >= CLEAR_RUNS:
                        zn["latch"], cleared = [], True
                        dec, why = decide_zone(zn, df, ana)
                    else:
                        dec, why = "KEÇ", "risk hələ tam aradan qalxmayıb"
            elif vet:
                zn["latch"], zn["clear_cnt"] = vet, 0
                dec, why = "KEÇ", "; ".join(vet)
            else:
                dec, why = decide_zone(zn, df, ana)

            if dec == "AL" and not zn.get("al_sent"):
                risk, (sl, tp1, tp2) = al_levels(zn, price)
                emit(
                    f"✅ QƏRAR: AL | {zone_name(zn)} {zn['price']:.2f}\n"
                    f"Giriş ≈ {price:.2f}\n"
                    f"SL {sl:.2f}\n"
                    f"TP1 {tp1:.2f}\n"
                    f"TP2 {tp2:.2f}\n"
                    f"{why}. 🧐 {notes}\n"
                    f"TP1 vurulanda SL girişə çəkilir.",
                    chart=dict(side=zn["side"], entry=price, zone=zn["price"], title=zone_name(zn) + " AL", risk=risk),
                )
                zn["al_sent"] = True
                zn["kec_ann"] = False
                dc["lock"] = {"side": zn["side"], "until": str(t + pd.Timedelta(minutes=AL_LOCK_MIN))}
            elif dec == "KEÇ" and not zn.get("kec_ann") and (touched or near):
                emit(f"⛔ QƏRAR: KEÇ | {zone_name(zn)} {zn['price']:.2f}\nSəbəb: {why}.")
                zn["kec_ann"] = True
            elif dec != "KEÇ" and zn.get("kec_ann") and (touched or near):
                # KEÇ elan olunubsa, risk aradan qalxdığı da açıq elan olunur (təkrar KEÇ mesajı yoxdur)
                emit(
                    f"✅ Risk aradan qalxdı | {zone_name(zn)} {zn['price']:.2f}\n"
                    f"⏳ QƏRAR: {dec} — {why}\n"
                    f"SL {zn['sl']:.2f} | TP1 {zn['tp1']:.2f} | TP2 {zn['tp2']:.2f}"
                )
                zn["kec_ann"] = False
            elif dec == "GÖZLƏ" and touched and not zn.get("touched"):
                emit(
                    f"📍 Qiymət {zone_name(zn)}-a çatdı: {zn['price']:.2f} (qiymət {price:.2f}).\n"
                    f"⏳ QƏRAR: GÖZLƏ — {'yaşıl' if buy else 'qırmızı'} M5 şam {zn['price']:.2f}-dən "
                    f"{'yuxarı' if buy else 'aşağı'} bağlananda AL.\n"
                    f"🧐 Şübhəçi: {notes}\n"
                    f"SL {zn['sl']:.2f} | TP1 {zn['tp1']:.2f} | TP2 {zn['tp2']:.2f}"
                )

            if touched:
                zn["touched"] = True
            zn["last_dec"] = dec

        keep.append(zn)

    # 3) yeni zonalar: yalnız yekun istiqamətə uyğun və veto olmayanlar elan olunur
    blocked = []
    if allow_new and direction:
        active = {z["key"] for z in keep}
        for c in build_zones(ana):
            if c["side"] != direction or c["key"] in active:
                continue

            ls = seen.get(c["key"])
            if ls and (t - pd.Timestamp(ls)) < pd.Timedelta(minutes=ZONE_REPEAT_MIN):
                continue

            if sum(1 for z in keep if z["side"] == c["side"]) >= ZONE_MAX_PER_SIDE:
                continue

            skp = skeptic(df, ana, c, scan, news)
            vk = dc.setdefault("veto_keys", {})
            if skp["veto"]:
                vk[c["key"]] = {"reasons": skp["veto"], "clear": 0, "price": c["price"], "side": c["side"], "ts": str(t)}
                blocked.append((c, skp["veto"]))
                continue

            after_clear = False
            if c["key"] in vk:
                vk[c["key"]]["clear"] += 1
                if vk[c["key"]]["clear"] < CLEAR_RUNS:
                    blocked.append((c, vk[c["key"]]["reasons"]))
                    continue
                vk.pop(c["key"], None)
                after_clear = True

            dec, why = decide_zone(c, df, ana)
            text = zone_message(c, ana, scan, news, skp, dec, why, cleared=after_clear)
            risk = {"sl": c["sl_d"], "tp1": abs(c["tp1"] - c["price"]), "tp2": abs(c["tp2"] - c["price"])}
            emit(text, chart=dict(side=c["side"], entry=c["price"], zone=c["price"],
                                  title=zone_name(c), risk=risk, entry_label="Zona"))

            c["ts"] = str(t)
            c["touched"] = float(last.low) - ZONE_ALERT_DIST <= c["price"] <= float(last.high) + ZONE_ALERT_DIST
            c["al_sent"] = dec == "AL"
            c["last_dec"] = dec
            c["latch"] = []
            seen[c["key"]] = str(t)
            if dec == "AL":
                dc["lock"] = {"side": c["side"], "until": str(t + pd.Timedelta(minutes=AL_LOCK_MIN))}
            keep.append(c)

    state["zones"] = keep

    # 4) mesaj uzun müddət yoxdursa: bir sətirlik yekun vəziyyət
    if allow_new:
        lm = dc.get("last_msg_ts")
        if (not lm) or (t - pd.Timestamp(lm)) >= pd.Timedelta(minutes=ZONE_HEARTBEAT_MIN):
            txt = f"📊 GOLD {t.strftime('%H:%M')} UTC | {price:.2f}\n"
            if news["veto"]:
                txt += f"⛔ QƏRAR: KEÇ — {news['text']}"
            elif direction is None:
                cand = dc.get("cand")
                if cand in ("BUY", "SELL"):
                    txt += f"⏳ QƏRAR: GÖZLƏ — {cand} istiqaməti təsdiqlənir ({why_dir})"
                else:
                    txt += f"⏳ QƏRAR: GÖZLƏ — {why_dir}"
            elif (not keep) and blocked:
                bz, br = blocked[0]
                txt += f"⛔ QƏRAR: KEÇ — {zone_name(bz)} {bz['price']:.2f}: {'; '.join(br)}"
            elif keep:
                for z in sorted(keep, key=lambda z: -z["price"]):
                    icon = {"AL": "✅", "GÖZLƏ": "⏳", "KEÇ": "⛔"}.get(z.get("last_dec", "GÖZLƏ"), "⏳")
                    txt += (
                        f"{icon} {zone_name(z)} {z['price']:.2f} | SL {z['sl']:.2f} | "
                        f"TP1 {z['tp1']:.2f} | TP2 {z['tp2']:.2f} | {z.get('last_dec', 'GÖZLƏ')}\n"
                    )
                txt = txt.rstrip()
            else:
                diag = {}
                build_zones(ana, diag)
                why = ", ".join(
                    x for x in (
                        f"{diag['rr']} səviyyə risk/mükafata görə" if diag.get("rr") else "",
                        f"{diag['bal']} səviyyə bal görə" if diag.get("bal") else "",
                    ) if x
                ) or "yaxında güclü səviyyə yoxdur"
                txt += f"⏳ QƏRAR: GÖZLƏ — {direction} istiqaməti var, keyfiyyətli zona yoxdur ({why})"
            emit(txt)


def _run(state):
    full, now, src = get_m5()
    df = full.iloc[-1500:]
    t = df.index[-1]

    closed_ago = (
        now - (t + pd.Timedelta(minutes=5))
    ).total_seconds() / 60

    print(f"Versiya {BOT_VERSION} | profil {PROFILE} | min bal {MIN_SCORE} | cooldown {COOLDOWN_CANDLES} şam | paralel {MAX_OPEN} | limit {MAX_SIGNALS_PER_DAY}")
    print(f"Son şam: {t}, mənbə: {src}")

    process_open(df, state)

    today = t.strftime("%Y-%m-%d")
    if (not ZONE_ONLY) and t.hour >= DAILY_REPORT_HOUR and not weekend(t) and state.get("last_daily") != today:
        if state["closed"] or state["open"]:
            send(daily_report(state, t))
        state["last_daily"] = today

    if weekend(t):
        print("Bazar bağlıdır.")
        return

    try:
        ana = analyze(full)
    except Exception as e:
        print("Analiz xətası:", e)
        ana = None

    news = news_block(t + pd.Timedelta(minutes=5))
    quiet = in_blackout(t)

    if ZONE_ONLY:
        # giriş əmri yoxdur: yalnız BUY/SELL zonaları, SL, TP1, TP2 və zonanın ləğvi
        state["pending"] = []
        if ana:
            allow_new = not (news or quiet or closed_ago > FRESH_ENTRY_MIN)
            update_zones(state, df, ana, t, allow_new)
            if not allow_new:
                print("Yeni zona elan edilmir (xəbər, qeyri-işlək seans və ya köhnə məlumat).")
        else:
            print("Analiz yoxdur.")
        return

    halt_reason, halt_key = risk_halt(state, t)
    if halt_reason and state.get("halt_key") != halt_key:
        send(f"⏸ FASİLƏ: {halt_reason}. Yeni giriş yoxdur.")
        state["halt_key"] = halt_key

    if news:
        block = "xəbər vaxtıdır"
    elif quiet:
        block = "qeyri-işlək seans"
    elif closed_ago > FRESH_ENTRY_MIN:
        block = f"məlumat {closed_ago:.0f} dəq gecikib"
    else:
        block = halt_reason

    # ləğv və giriş bildirişləri gec işləyən run-da da itmir (yeni siqnal yoxlamasından əvvəl)
    process_pending(df, state, ana, block_reason=block)

    if closed_ago > FRESH_MINUTES:
        print("Şam köhnədir (yeni siqnal axtarılmır).")
        return

    if news:
        print("Xəbər vaxtıdır.")
        return

    if quiet:
        print("Qeyri-işlək seans (Asiya).")
        return

    if ana:
        maybe_report(state, t, ana, df)

    if state["open"]:
        ok_o, why_o = can_open(state, state["open"][0]["side"], ana["risk"]["sl"] if ana else SL)
        if not ok_o:
            print("Açıq əməliyyat məhdudiyyəti:", why_o)
            return

    if halt_reason:
        print("Risk fasiləsi:", halt_reason)
        return

    if in_cooldown(state, t):
        print("Son girişdən sonra gözləmə müddəti.")
        return

    if day_count(state, t) >= MAX_SIGNALS_PER_DAY:
        print("Gündəlik siqnal limiti dolub.")
        return

    if ana is None:
        print("Analiz yoxdur, yeni giriş axtarılmır.")
        return

    cool = any(check(df.iloc[:-k]) for k in range(1, COOLDOWN_CANDLES + 1))
    sig = None if cool else check(df)

    if sig:
        side, entry, zone, label = sig
        STATS["raw"] += 1

        if any(x["ts"] == str(t) for x in state["open"] + state["closed"]):
            print("Bu siqnal artıq göndərilib.")
            sig = None
        elif state["pending"] and any(p["side"] != side for p in state["pending"]):
            print("Əks istiqamətli plan var, setup keçildi.")
            sig = None

    if sig:
        ok, why = entry_gates(df, ana, side, entry)
        if not ok:
            print("Setup qapıdan keçmədi:", why)
            STATS["block"][why.split(" (")[0]] += 1
            sig = None
        elif repeat_zone(state, side, entry, t):
            print("Eyni zonada yaxın vaxtda siqnal olub, setup keçildi.")
            STATS["block"]["eyni zona"] += 1
            sig = None
        elif abs(entry - zone) > EXT_ZONE_MULT * ana["risk"]["sl"]:
            print("Qiymət zonadan çox uzaqlaşıb, setup keçildi.")
            STATS["block"]["zonadan uzaq"] += 1
            sig = None
        else:
            ok2, why2, _, _ = score_gate(df, ana, side, entry)
            if not ok2:
                print("Setup keçmədi:", why2)
                STATS["block"][why2.split(" (")[0]] += 1
                sig = None
            else:
                ok3, why3 = can_open(state, side, ana["risk"]["sl"])
                if not ok3:
                    print("Setup keçmədi:", why3)
                    STATS["block"][why3.split(" (")[0]] += 1
                    sig = None

    if sig:
        try:
            live = live_price()
        except Exception as e:
            print("Canlı qiymət alınmadı:", e)
            return

        if abs(live - entry) > MAX_PRICE_DRIFT:
            print(f"Qiymət qaçıb: {live:.2f} vs {entry:.2f}")
            return

        state["pending"] = []
        emit_entry(
            df, state, ana, side, live, zone, label, t,
            "M5 şam təsdiqi, setup şərtləri tamamdır",
        )
        return

    if cool:
        print("Cooldown, siqnal ötürüldü.")

    maybe_create_plan(df, state, t, ana)
    print("Siqnal yoxdur.")


def run_replay(days=10):
    # tarixi məlumatda botu şam-şam təkrar işlədir və siqnal tezliyini/nəticəni göstərir
    import contextlib

    g = globals()
    full, _, _ = get_m5()

    chunks = int(os.environ.get("REPLAY_CHUNKS", "1"))
    got, hist_err = 1, None
    for _ in range(chunks - 1):
        end = (full.index[0] - pd.Timedelta(minutes=1)).strftime("%Y-%m-%d %H:%M:%S")
        time.sleep(8)
        try:
            older = from_twelve(end_date=end)
        except Exception as e:
            hist_err = repr(e)[:150]
            print("Tarix yüklənmədi:", e)
            break
        if older.empty:
            break
        got += 1
        full = pd.concat([older, full])
        full = full[~full.index.duplicated()].sort_index()

    if chunks > 1:
        days = max(days, len(full) // 288)

    mirror = os.environ.get("REPLAY_MIRROR") == "1"
    if mirror:
        # aynalı test: qiymət əksinə çevrilir, BUY qaydaları SELL-in yaşadığı bazarda yoxlanır
        K = float(full["high"].max() + full["low"].min())
        full = pd.DataFrame(
            {
                "open": K - full["open"],
                "high": K - full["low"],
                "low": K - full["high"],
                "close": K - full["close"],
            },
            index=full.index,
        )

    STATS["raw"] = 0
    STATS["block"].clear()
    keep = {k: g[k] for k in ("send", "send_photo", "live_price", "get_m5", "make_chart_pro", "REPORT_EVERY_MIN", "ZONE_ONLY")}
    g["ZONE_ONLY"] = False   # təkrar test giriş məntiqini yoxlayır (canlı bot zona rejimindədir)
    real_send = keep["send"]
    state = {"next_id": 1, "open": [], "closed": [], "pending": [], "next_plan": 1}
    cur = {"i": 0, "t": None}
    errs = {"n": 0, "first": None}

    g["send"] = lambda x: None
    g["send_photo"] = lambda b, c: None
    g["make_chart_pro"] = lambda *a, **k: None
    g["REPORT_EVERY_MIN"] = 10 ** 6
    g["get_m5"] = lambda: (full.iloc[max(0, cur["i"] + 1 - 5000):cur["i"] + 1], cur["t"], "replay")
    g["live_price"] = lambda: float(full["close"].iloc[cur["i"]])

    start = max(len(full) - days * 288, 1600)

    try:
        with contextlib.redirect_stdout(io.StringIO()):
            for i in range(start, len(full)):
                cur["i"] = i
                cur["t"] = full.index[i] + pd.Timedelta(minutes=6)
                try:
                    _run(state)
                except Exception as e:
                    errs["n"] += 1
                    if errs["first"] is None:
                        import traceback
                        fr = traceback.extract_tb(e.__traceback__)[-1]
                        errs["first"] = f"{repr(e)[:120]} ({fr.name}:{fr.lineno})"

            cur["i"] = len(full) - 1
            process_open(full.iloc[-1500:], state)
    finally:
        for k, v in keep.items():
            g[k] = v

    rows = state["closed"] + state["open"]
    by_day = {}
    for r in rows:
        d = str(r["ts"])[:10]
        by_day[d] = by_day.get(d, 0) + 1

    n_days = len({str(x)[:10] for x in full.index[start:]}) or 1
    cnt = {k: sum(1 for r in state["closed"] if r["outcome"] == k) for k in ("TP2", "BE", "SL", "TIME")}
    pnl = sum(r["gross"] for r in state["closed"])

    spread = float(os.environ.get("REPLAY_SPREAD", "0.4"))
    net = pnl - spread * len(state["closed"])
    wins = cnt["TP2"] + cnt["BE"]
    sl_pct = 100.0 * cnt["SL"] / max(1, len(state["closed"]))

    lines = [
        f"🔁 TƏKRAR TEST{' (AYNA)' if mirror else ''} | profil {PROFILE} | {full.index[start].strftime('%d.%m.%y')}-{full.index[-1].strftime('%d.%m.%y')}",
        f"Cəmi giriş: {len(rows)} ({len(rows) / n_days:.1f}/gün, {n_days} gün)",
        f"TP2: {cnt['TP2']} | BE: {cnt['BE']} | SL: {cnt['SL']} ({sl_pct:.0f}%) | vaxt: {cnt['TIME']}",
        f"Nəticə ≈ {pnl:+.1f}$ spreadsiz | {net:+.1f}$ spreadlə (≈{spread}$/giriş, fərziyyə)",
    ]

    lines.append(
        f"Məlumat: {len(full)} şam ({got}/{chunks} hissə), addım: {len(full) - start}, xəta: {errs['n']}"
    )
    if hist_err:
        lines.append(f"Tarix xətası: {hist_err}")
    if errs["first"]:
        lines.append(f"İlk xəta: {errs['first']}")

    ordered = sorted(state["closed"], key=lambda r: r["ts"])
    if len(ordered) >= 6:
        h = len(ordered) // 2
        a1, a2 = sum(r["gross"] for r in ordered[:h]), sum(r["gross"] for r in ordered[h:])
        lines.append(f"İlk yarı: {a1:+.1f}$ ({h}) | ikinci yarı: {a2:+.1f}$ ({len(ordered) - h})")

    for side in ("BUY", "SELL"):
        sub = [r for r in state["closed"] if r["side"] == side]
        if sub:
            sl = sum(1 for r in sub if r["outcome"] == "SL")
            lines.append(f"{side}: {len(sub)} giriş, SL {sl}, nəticə {sum(r['gross'] for r in sub):+.1f}$")

    def met(rows_):
        n_ = len(rows_)
        wins = [r["gross"] for r in rows_ if r["gross"] > 0]
        loss = [r["gross"] for r in rows_ if r["gross"] < 0]
        gp, gl = sum(wins), -sum(loss)
        pf = (gp / gl) if gl else (float("inf") if gp else 0.0)
        return {
            "n": n_,
            "win": 100.0 * len(wins) / n_ if n_ else 0.0,
            "pf": pf,
            "avgw": gp / len(wins) if wins else 0.0,
            "avgl": -gl / len(loss) if loss else 0.0,
            "net": sum(r["gross"] for r in rows_),
        }

    def pf_txt(v):
        return "∞" if v == float("inf") else f"{v:.2f}"

    last_ts = full.index[-1]
    cur_m = {}
    for dd in (30, 90):
        cut = last_ts - pd.Timedelta(days=dd)
        rw = [r for r in state["closed"] if pd.Timestamp(r["ts"]) >= cut]
        m = met(rw)
        cur_m[str(dd)] = m
        lines.append(
            f"Son {dd} gün: {m['n']} giriş | qazanc {m['win']:.0f}% | PF {pf_txt(m['pf'])} | "
            f"orta qazanc {m['avgw']:+.1f}$ | orta zərər {-m['avgl']:+.1f}$ | "
            f"cəmi {m['net']:+.1f}$ ({m['net'] - spread * m['n']:+.1f}$ spreadlə)"
        )
        for side in ("BUY", "SELL"):
            ms = met([r for r in rw if r["side"] == side])
            if ms["n"]:
                lines.append(
                    f"  {side}: {ms['n']} | qazanc {ms['win']:.0f}% | PF {pf_txt(ms['pf'])} | {ms['net']:+.1f}$"
                )

    sig_now = {
        "profile": PROFILE,
        "sl_mode": os.environ.get("SL_MODE", "ATR"),
        "mirror": mirror,
        "min_score": MIN_SCORE,
    }
    fname = f"replay_last_{PROFILE}_{'M' if mirror else 'N'}.json"
    try:
        with open(fname, encoding="utf-8") as f:
            prev = json.load(f)
    except Exception:
        prev = None

    if prev and prev.get("m", {}).get("90"):
        pm, cm = prev["m"]["90"], cur_m["90"]
        ps = prev.get("sig", {})
        lines.append(
            f"Əvvəlki test (SL {ps.get('sl_mode')}, bal≥{ps.get('min_score')}): 90 gün "
            f"{pm['net']:+.1f}$ → {cm['net']:+.1f}$ (Δ {cm['net'] - pm['net']:+.1f}$), "
            f"giriş {pm['n']} → {cm['n']}"
        )

    if os.environ.get("REPLAY_SAVE") == "1":
        try:
            with open(fname, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "sig": sig_now,
                        "at": str(last_ts),
                        "m": {
                            k: {kk: (None if vv == float("inf") else vv) for kk, vv in v.items()}
                            for k, v in cur_m.items()
                        },
                    },
                    f, ensure_ascii=False, indent=1,
                )
        except Exception as e:
            print("replay nəticəsi yazılmadı:", e)

    def bucket(name, rows_):
        if rows_:
            sl_n = sum(1 for r in rows_ if r["outcome"] == "SL")
            lines.append(
                f"{name}: {len(rows_)} giriş, SL {100 * sl_n // len(rows_)}%, "
                f"nəticə {sum(r['gross'] for r in rows_):+.1f}$"
            )

    bucket("FAST ENTRY", [r for r in state["closed"] if r.get("etype") == "FAST"])
    bucket("PULLBACK ENTRY", [r for r in state["closed"] if r.get("etype") == "PULLBACK"])
    lines.append(
        f"Fürsət (setup tapıldı): {STATS['raw']} ({STATS['raw'] / n_days:.1f}/gün) | giriş: {len(rows)} | "
        f"ləğv olunan plan: {sum((state.get('plan_cancel') or {}).values())}"
    )
    if STATS["block"]:
        lines.append("Əsas bloklar: " + "; ".join(f"{k} {v}" for k, v in STATS["block"].most_common(4)))

    scored = [r for r in state["closed"] if r.get("score") is not None]
    bucket("Güclü (6+)", [r for r in scored if r["score"] >= 6])
    bucket(f"Normal ({MIN_SCORE}-5)", [r for r in scored if r["score"] < 6])

    by_label = {}
    for r in state["closed"]:
        k = str(r["label"]).split(" (")[0]
        by_label.setdefault(k, []).append(r)
    for k, v in sorted(by_label.items(), key=lambda kv: -len(kv[1]))[:5]:
        bucket("Setup " + k, v)

    sl_ds = [r["sl_d"] for r in state["closed"] if r.get("sl_d")]
    if sl_ds:
        lines.append(f"Orta SL məsafəsi: {sum(sl_ds) / len(sl_ds):.1f}$ (rejim: {os.environ.get('SL_MODE', 'ATR')})")

    lines.append("Gündəlik: " + ", ".join(f"{d[5:]}:{n}" for d, n in sorted(by_day.items())))
    lines.append("Bu yalnız keçmiş məlumatdır, gələcəyi göstərmir. Maliyyə məsləhəti deyil.")

    text = "\n".join(lines)
    print(text)
    real_send(text[:3900])


def loop_forever():
    # fasiləsiz rejim: server/kompüterdə işləyəndə hər M5 şamından sonra bir dəfə analiz
    while True:
        try:
            main()
        except Exception as e:
            print("Dövrə xətası:", repr(e)[:300])

        now = pd.Timestamp.now(tz="UTC")
        nxt = now.floor("5min") + pd.Timedelta(minutes=5, seconds=20)
        time.sleep(max(15, (nxt - now).total_seconds()))


def main():
    state = load_state()

    try:
        _run(state)
    finally:
        if _SENT:
            state["sent"] = (state.get("sent", []) + _SENT)[-300:]
            _SENT.clear()

        save_state(state)


if __name__ == "__main__":
    if os.environ.get("REPLAY") == "1":
        run_replay(int(os.environ.get("REPLAY_DAYS", "10")))
        raise SystemExit

    if os.environ.get("LOOP") == "1":
        loop_forever()
        raise SystemExit

    try:
        main()
        if os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch":
            send(f"TEST — BOT ISLEYIR — REAL SIQNAL DEYIL\nVersiya {BOT_VERSION} | profil {PROFILE} | min bal {MIN_SCORE} | cooldown {COOLDOWN_CANDLES} şam | paralel {MAX_OPEN} | gündəlik limit {MAX_SIGNALS_PER_DAY}")
    except Exception as e:
        manual = (
            os.environ.get("GITHUB_EVENT_NAME")
            == "workflow_dispatch"
        )

        if manual or pd.Timestamp.now(tz="UTC").minute < 5:
            try:
                send("XETA: " + repr(e)[:400])
            except Exception:
                pass

        raise
