import io
import json
import os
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
SL_MIN, SL_MAX = 6.0, 14.0
MIN_SCORE = int(os.environ.get("MIN_SCORE", "5"))   # YENİ: bundan aşağı keyfiyyət balı olan giriş göndərilmir
TOUCH = 3.0
CLUSTER = 4.0
COOLDOWN_CANDLES = 12
FRESH_MINUTES = 4.5
BREAK_BUFFER = 1.0
BREAK_LOOKBACK = 36
BUY_TREND_M5 = True   # YENİ: BUY üçün M5 trendi də yuxarı olmalıdır
BUY_MAX_DROP = 20.0   # YENİ: son 3 saatın zirvəsindən bu qədərdən çox düşübsə BUY yoxdur
DROP_LOOKBACK = 36
PLAN_EXPIRE_CANDLES = 24   # YENİ: plan 24 şam (2 saat) qüvvədədir
PLAN_MIN_GAP = 2.0         # qiymət EMA20-dən ən azı bu qədər uzaq olmalıdır
PLAN_MAX_DIST = 12.0       # ...amma bundan çox uzaq olmamalıdır
PLAN_ALERT_WINDOW = 3      # giriş toxunuşu bu qədər şamdan köhnədirsə bildiriş verilmir
PLAN_COOLDOWN_MIN = 60
ZONE_REPEAT_DIST = 6.0      # YENİ: eyni tərəf, bu qədər yaxın qiymət = eyni zona
ZONE_REPEAT_HOURS = 4       # ...və bu müddət ərzində təkrar siqnal verilmir
DAILY_REPORT_HOUR = 20      # UTC: gündəlik hesabat bu saatdan sonra bir dəfə göndərilir
PLAN_MIN_INVAL = 5.0       # YENİ: ləğv səviyyəsi giriş zonasından ən azı bu qədər uzaq olmalıdır
PLAN_MIN_SCORE = 2         # YENİ: bütün timeframe-lərin çəkili səsi (BUY ≥ +2, SELL ≤ -2)
REPORT_EVERY_MIN = 240     # YENİ: bazar analizi hesabatı 4 saatdan bir
CONFIRM_BUY = os.environ.get("CONFIRM_BUY", "0") == "1"  # BUY/SELL eyni qaydada: əlavə gecikmə yoxdur
MAX_PRICE_DRIFT = 1.5  # YENİ: canlı qiymət girişdən bu qədər uzaqlaşıbsa siqnal göndərilmir

# YENİ: Asiya seansı bağlıdır (gecə yarısını keçən aralıq iki hissəyə bölünüb)
NO_TRADE_UTC = ["22:00-23:59", "00:00-06:59"]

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


# ---------------- YENİ: PROFİL (siqnal tezliyi) ----------------
# NORMAL: gündə təxminən 2-4 siqnal hədəfi (filtrlər yüngülləşdirilib)
# STRICT: az siqnal, sərt filtrlər (PROFILE=STRICT ilə işə salınır)
PROFILE = os.environ.get("PROFILE", "NORMAL").upper()
MAX_SIGNALS_PER_DAY = 4   # artıq giriş bir UTC günündə bu qədərdən çox göndərilmir
PLAN_NEED_H1 = True

if PROFILE == "NORMAL":
    PLAN_MIN_SCORE = 1
    PLAN_MIN_GAP = 1.0
    PLAN_MAX_DIST = 15.0
    BUY_MAX_DROP = 30.0
    PLAN_COOLDOWN_MIN = 30
    PLAN_NEED_H1 = False
    NO_TRADE_UTC = ["22:00-23:59", "00:00-03:59"]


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

    return (
        df[["datetime", "open", "high", "low", "close"]]
        .set_index("datetime")
        .sort_index()
    )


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
    if bias_closed(df, 60) != "BUY":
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


def pullback_sell(df):
    # pullback_buy-ın güzgü əksi
    if bias_closed(df, 60) != "SELL":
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

    if bias not in ("BUY", "SELL") or len(df) < 5:
        return None

    if bias == "BUY" and not buy_ok(df):
        return None

    if bias == "BUY":
        pb = pullback_buy(df)
        if pb:
            return pb

    if bias == "SELL" and not sell_ok(df):
        return None

    if bias == "SELL":
        ps = pullback_sell(df)
        if ps:
            return ps

    last3 = df.iloc[-3:]
    c = df.iloc[-1]
    prev = df.iloc[-2]

    if bias == "BUY" and not (
        last3["close"] > last3["open"]
    ).all():
        return None

    if bias == "SELL" and not (
        last3["close"] < last3["open"]
    ).all():
        return None

    sup = cluster(pivots(df, "low"))
    res = cluster(pivots(df, "high"))

    recent = df.iloc[-BREAK_LOOKBACK - 2:-2]

    if bias == "SELL":
        for s in sup:
            broke = (
                (recent["close"].shift(1) >= s)
                & (recent["close"] < s - BREAK_BUFFER)
            ).any()

            if (
                broke
                and prev.close < s - BREAK_BUFFER
                and c.high >= s - TOUCH
                and c.high <= s + TOUCH
                and c.close < s
                and c.close < c.open
            ):
                return (
                    "SELL",
                    c.close,
                    s,
                    "Qırılma + retest + M5 təsdiqi",
                )

    if bias == "BUY":
        for r in res:
            broke = (
                (recent["close"].shift(1) <= r)
                & (recent["close"] > r + BREAK_BUFFER)
            ).any()

            if (
                broke
                and prev.close > r + BREAK_BUFFER
                and c.low <= r + TOUCH
                and c.low >= r - TOUCH
                and c.close > r
                and c.close > c.open
            ):
                return (
                    "BUY",
                    c.close,
                    r,
                    "Qırılma + retest + M5 təsdiqi",
                )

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


def news_block(ts):
    for event_time, name in NEWS_EVENTS:
        et = pd.Timestamp(event_time)

        if (
            et - pd.Timedelta(minutes=NEWS_BEFORE)
            <= ts
            <= et + pd.Timedelta(minutes=NEWS_AFTER)
        ):
            return et, name

    return None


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
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            s = json.load(f)
    except FileNotFoundError:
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

        head = f"Siqnal #{s['id']} ({s['side']}, {s['label']})"

        if not done:
            if tp1 and not s.get("tp1_notified"):
                send(
                    f"🎯 {head}: TP1 vuruldu. Yarısını bağla, SL-i girişə "
                    f"({float(s.get('entry', 0.0)):.2f}) çək: artıq zərər yoxdur (spread xaric)."
                )

                s["tp1_notified"] = True

            still.append(s)
            continue

        if out == "TP2":
            msg = f"✅ {head}: TP2 vuruldu. Nəticə ≈ {pnl:+.1f}$"

        elif out == "BE":
            msg = (
                f"🟡 {head}: TP1 vuruldu, sonra girişə qayıtdı "
                f"(breakeven). Nəticə ≈ {pnl:+.1f}$"
            )

        elif out == "SL":
            msg = f"❌ {head}: SL vuruldu. Nəticə ≈ {pnl:+.1f}$"

        elif out == "TIME":
            msg = (
                f"⌛ {head}: siqnal köhnəldi (vaxt bitdi), mövqeni bağla. "
                f"Nəticə ≈ {pnl:+.1f}$"
            )

        else:
            # NAMƏLUM Telegram-a göndərilmir.
            msg = None

        if msg:
            send(msg + "\n(0.01 lotda, spreadsiz)")

        state["closed"].append({
            "id": s["id"],
            "ts": s["ts"],
            "side": s["side"],
            "label": s["label"],
            "outcome": out,
            "entry": float(s.get("entry", 0.0)),
            "score": s.get("score"),
            "sl_d": s.get("sl_d"),
            "tp1": bool(tp1),
            "vol": bool(s.get("vol", False)),
            "gross": float(pnl),
            "closed_at": today,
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


def make_report(ana, t):
    z = ana["zmap"]
    la = f"{ana['liq_above']:.1f}" if ana["liq_above"] else "yoxdur"
    lb = f"{ana['liq_below']:.1f}" if ana["liq_below"] else "yoxdur"
    icon = {"BUY": "📈", "SELL": "📉", "NEUTRAL": "⚖️"}[z["bias"]]
    word = {"BUY": "BUY", "SELL": "SELL", "NEUTRAL": "NEYTRAL"}[z["bias"]]

    txt = f"📊 BAZAR XƏRİTƏSİ | GOLD | {t.strftime('%H:%M')} UTC\n"
    txt += f"{icon} Bias: {word}\n"
    txt += f"Qiymət: {ana['price']:.2f}"

    if z["qn"]:
        txt += f" | Qərar nöqtəsi: {z['qn']['price']:.1f} (×{z['qn']['strength']})"

    txt += f"\nTrend: {trend_line(ana)} ({ana['score']:+d}/{ana['total']})\n\n"

    if z["bias"] == "BUY":
        txt += "🟢 Alış zonaları (bias istiqamətində):\n"
    elif z["bias"] == "SELL":
        txt += "🔴 Satış zonaları (bias istiqamətində):\n"

    if z["zones"]:
        txt += "\n".join(zone_line(l) for l in z["zones"]) + "\n"
        n = z["nearest"]
        txt += f"🎯 Ən yaxın zona: {n['price']:.1f}"
        txt += " (fresh)\n" if n.get("fresh") else "\n"
    elif z["bias"] == "NEUTRAL":
        txt += (
            "Bias aydın deyil: qiymət qərar nöqtəsinə yaxındır, ya da "
            "timeframe-lər ziddiyyətlidir. Girmə, gözlə.\n"
            f"Müqavimət: {fmt_levels(ana['res'], 2)}\n"
            f"Dəstək: {fmt_levels(ana['sup'], 2)}\n"
        )
    else:
        txt += "Biasın istiqamətində yaxın zona yoxdur.\n"

    tr = ana["trends"]
    if (z["bias"] == "BUY" and tr["M5"] == "SELL" and tr["M15"] == "SELL") or (
        z["bias"] == "SELL" and tr["M5"] == "BUY" and tr["M15"] == "BUY"
    ):
        txt += "⚠️ M5 və M15 biasın əksinədir: geri çəkilmə mərhələsidir, təsdiq şamı olmadan girmə.\n"

    if z["counter"]:
        txt += "⛔ Bias tərsi (girmə): " + ", ".join(f"{l['price']:.1f}" for l in z["counter"]) + "\n"

    txt += f"Likvidlik: yuxarıda {la}, aşağıda {lb}\n"

    if ana["sweep"]:
        txt += f"Son süpürmə: {ana['sweep']}\n"

    txt += "(×N: çəki, fresh: səviyyəyə hələ toxunulmayıb)\n"
    txt += "Maliyyə məsləhəti deyil."
    return txt


def maybe_report(state, t, ana, df=None):
    lr = state.get("last_report")

    if lr and (t - pd.Timestamp(lr)) < pd.Timedelta(minutes=REPORT_EVERY_MIN):
        return

    text = make_report(ana, t)

    try:
        if df is None:
            raise ValueError("df yoxdur")
        send_photo(make_chart_pro(df, ana, title="BAZAR ANALİZİ"), text)
    except Exception as e:
        print("Hesabat şəkli göndərilmədi:", e)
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


def entry_gates(df, ana, side, entry):
    # bütün giriş mənbələri (plan və köhnə setup) eyni qapılardan keçir
    opp = "SELL" if side == "BUY" else "BUY"
    if ana["trends"]["H1"] == opp:
        return False, "H1 əsas trend əks istiqamətdədir"

    if side == "BUY":
        if ana["score"] < PLAN_MIN_SCORE:
            return False, "ümumi istiqamət BUY deyil"
        if not buy_ok(df):
            return False, "M5 trend və ya sərt düşüş filtri"
        r = next((l for l in ana["res"] if l["weight"] >= 3 and l["price"] > entry), None)
        if r and r["price"] - entry < ana["risk"]["tp1"] + 1.0:
            return False, "yaxında güclü müqavimət " + format(r["price"], ".1f")
    else:
        if ana["score"] > -PLAN_MIN_SCORE:
            return False, "ümumi istiqamət SELL deyil"
        if not sell_ok(df):
            return False, "M5 trend və ya sərt qalxış filtri"
        sp = next((l for l in ana["sup"] if l["weight"] >= 3 and l["price"] < entry), None)
        if sp and entry - sp["price"] < ana["risk"]["tp1"] + 1.0:
            return False, "yaxında güclü dəstək " + format(sp["price"], ".1f")

    return True, ""


def signal_score(df, ana, side, entry):
    # 0-10: trend 0-4, boşluq 0-2, səviyyə 0-2, volatillik 0-1, likvidlik süpürməsi 0-1
    tr = ana["trends"]
    opp = "SELL" if side == "BUY" else "BUY"
    risk = ana["risk"]

    t = sum(1 for k in ("M5", "M15", "H1", "H4") if tr[k] == side)
    if tr["H4"] == opp:
        t -= 1
    trend = max(0, min(4, t))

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

    same = ana["sup"] if side == "BUY" else ana["res"]
    at_level = any(
        l["strength"] >= 3
        and 0 <= ((entry - l["price"]) if side == "BUY" else (l["price"] - entry)) <= 3.0
        for l in same
    )
    level = (1 if at_level else 0) + (1 if ana["zmap"]["bias"] == side else 0)

    vol = 1 if atr_ratio(df) <= 2.0 else 0

    sw = ana.get("sweep") or ""
    sweep = 1 if (
        (side == "BUY" and "dib likvidliyi" in sw)
        or (side == "SELL" and "zirvə likvidliyi" in sw)
    ) else 0

    comp = {"trend": trend, "room": room, "level": level, "vol": vol, "sweep": sweep}
    return max(0, min(10, sum(comp.values()))), comp


def score_grade(sc):
    return "💪 GÜCLÜ" if sc >= 7 else ("🟡 ORTA" if sc >= MIN_SCORE else "⚠️ ZƏİF")


def score_gate(df, ana, side, entry):
    sc, comp = signal_score(df, ana, side, entry)
    if sc < MIN_SCORE:
        return False, f"zəif siqnal ({sc}/10, minimum {MIN_SCORE})", sc, comp
    return True, "", sc, comp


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
        if b15 != side or b60 == opp:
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


def make_chart_pro(df, ana, side=None, entry=None, zone=None, title="", count=120):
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
        trade = levels_for(side, entry, ana.get("risk"))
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
            (entry, "#58a6ff", "-", "Giriş " + format(entry, ".2f")),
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
    risk = ana["risk"]
    sl, tp1, tp2 = levels_for(side, entry, risk)
    sid = state["next_id"]
    vol = atr_ratio(df) > 2.0
    score, comp = signal_score(df, ana, side, entry)

    src_line = "Mənbə: " + label
    if plan_id:
        src_line += " (plan #P" + str(plan_id) + ")"

    caption = (
        f"✅ QƏRAR: GİR | GOLD M5 | {side} | #{sid}\n"
        f"{src_line}\n"
        f"Təsdiq: {confirm_text}\n\n"
        f"Giriş: {entry:.2f}\n"
        f"SL: {sl:.2f}\n"
        f"TP1: {tp1:.2f} (yarısını bağla, SL-i girişə çək)\n"
        f"TP2: {tp2:.2f}\n"
        f"Zona: {zone:.2f}\n"
        f"Risk/mükafat: 1:{risk['tp1'] / risk['sl']:.1f} (TP1), 1:{risk['tp2'] / risk['sl']:.1f} (TP2) | SL məsafəsi {risk['sl']:.1f}$ (ATR)\n"
        f"Keyfiyyət: {score}/10 {score_grade(score)} (trend {comp['trend']}/4, boşluq {comp['room']}/2, "
        f"səviyyə {comp['level']}/2, vol {comp['vol']}/1, süpürmə {comp['sweep']}/1)\n"
        f"{ana_summary(ana)}\n"
        f"Qiymət mənbəyi: Twelve Data XAU/USD (broker fərqlənə bilər)\n"
        f"Yalnız qiymət {entry - MAX_PRICE_DRIFT:.2f}-{entry + MAX_PRICE_DRIFT:.2f} aralığındadırsa gir.\n"
        f"Maliyyə məsləhəti deyil."
    )

    if vol:
        caption += "\n⚠️ Volatillik yüksəkdir."

    try:
        send_photo(
            make_chart_pro(df, ana, side=side, entry=entry, zone=zone, title=side + " GİRİŞ"),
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
    })
    state["next_id"] = sid + 1
    state["last_entry_ts"] = str(ts)
    dkey = pd.Timestamp(ts).strftime("%Y-%m-%d")
    state["day"] = {"d": dkey, "n": day_count(state, pd.Timestamp(ts)) + 1}
    print(caption)


def maybe_create_plan(df, state, t, ana):
    if state["pending"] or state["open"] or in_cooldown(state, t):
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

    side, entry, inval = plan["side"], plan["entry"], plan["inval"]
    risk = ana["risk"]
    sl, tp1, tp2 = levels_for(side, entry, risk)
    sc, _ = signal_score(df, ana, side, entry)
    pid = state["next_plan"]
    c = float(df["close"].iloc[-1])
    col = "yaşıl" if side == "BUY" else "qırmızı"

    text = (
        f"📋 HAZIRLIQ #P{pid} | GOLD M5 | {side}\n"
        f"⏳ QƏRAR: HƏLƏ GİRMƏ, gözlə.\n"
        f"Giriş zonası: {entry:.2f} (EMA20).\n"
        f"Qiymət zonaya toxunub {col} şamla bağlananda ayrıca "
        f"\"QƏRAR: GİR\" və ya \"QƏRAR: GİRMƏ\" yazacam.\n\n"
        f"Hazırkı qiymət: {c:.2f}\n"
        f"Təxmini giriş: {entry:.2f}\n"
        f"SL: {sl:.2f} | TP1: {tp1:.2f} | TP2: {tp2:.2f} (1:{risk['tp1'] / risk['sl']:.1f} / 1:{risk['tp2'] / risk['sl']:.1f})\n"
        f"Keyfiyyət (təxmini): {sc}/10 {score_grade(sc)}\n"
        f"Ləğv: M5 şam {inval:.2f}-i keçib bağlanarsa\n"
        f"{ana_summary(ana)}\n"
        f"Plan {PLAN_EXPIRE_CANDLES * 5 // 60} saat qüvvədədir.\n"
        f"Maliyyə məsləhəti deyil."
    )

    try:
        send_photo(
            make_chart_pro(df, ana, side=side, entry=entry, zone=entry, title="HAZIRLIQ " + side),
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
    mon_rows = [r for r in closed if r.get("closed_at", "") >= since]

    def pct(a, b):
        return f"{100.0 * a / b:.0f}%" if b else "-"

    txt = f"📅 GÜNLÜK HESABAT | {today}\n"

    if not day_rows:
        txt += "Bu gün bağlanan siqnal yoxdur.\n"
    else:
        txt += f"Bu gün bağlanan: {len(day_rows)}\n"
        for side in ("BUY", "SELL"):
            st = side_stats([r for r in day_rows if r["side"] == side])
            if st["n"]:
                txt += (
                    f"{side}: {st['n']} | uğurlu (TP1 vurulan): {st['ok']} ({pct(st['ok'], st['n'])}) | "
                    f"TP2 {st['tp2']} | BE {st['be']} | SL {st['sl']} | ≈ {st['pnl']:+.1f}$\n"
                )
        tot = side_stats(day_rows)
        txt += f"Cəmi: TP1 {tot['ok']} | TP2 {tot['tp2']} | SL {tot['sl']}\n"

    txt += "\nSon 30 gün:\n"
    res = {}
    for side in ("BUY", "SELL"):
        st = side_stats([r for r in mon_rows if r["side"] == side])
        res[side] = st
        if st["n"]:
            txt += (
                f"{side}: {st['n']} giriş | uğurlu {pct(st['ok'], st['n'])} | "
                f"SL {st['sl']} | nəticə {st['pnl']:+.1f}$\n"
            )

    b, sl_ = res["BUY"], res["SELL"]
    if b["n"] and sl_["n"]:
        a_b, a_s = b["pnl"] / b["n"], sl_["pnl"] / sl_["n"]
        better = "BUY" if a_b > a_s else ("SELL" if a_s > a_b else "bərabər")
        note = " (nümunə azdır, ehtiyatla)" if min(b["n"], sl_["n"]) < 5 else ""
        txt += (
            f"Daha yaxşı istiqamət: {better} (giriş başına BUY {a_b:+.1f}$, SELL {a_s:+.1f}$){note}\n"
        )
    elif b["n"] or sl_["n"]:
        txt += "Yalnız bir istiqamətdə giriş olub, müqayisə üçün məlumat yoxdur.\n"

    sc_rows = [r for r in mon_rows if r.get("score") is not None]
    for name, rows_ in (
        ("Güclü (7+)", [r for r in sc_rows if r["score"] >= 7]),
        ("Orta", [r for r in sc_rows if r["score"] < 7]),
    ):
        if rows_:
            st_ = side_stats(rows_)
            txt += f"{name}: {st_['n']} giriş | uğurlu {pct(st_['ok'], st_['n'])} | nəticə {st_['pnl']:+.1f}$\n"

    allm = side_stats(mon_rows)
    if allm["n"]:
        sl_pct = 100.0 * allm["sl"] / allm["n"]
        txt += f"Keyfiyyət: giriş başına ≈ {allm['pnl'] / allm['n']:+.1f}$ | SL {sl_pct:.0f}%\n"
        if allm["n"] >= 10 and (allm["pnl"] < 0 or sl_pct > 55):
            txt += "⚠️ Son 30 gündə nəticə zəifdir: real girmə, qaydaları yenidən yoxla.\n"

    txt += "(spreadsiz, 0.01 lot). Maliyyə məsləhəti deyil."
    return txt


def lag_text(candle_start):
    # şam bağlandıqdan bildirişə qədər neçə dəqiqə keçdi
    try:
        now = pd.Timestamp.now(tz="UTC").tz_localize(None)
        m = (now - (pd.Timestamp(candle_start) + pd.Timedelta(minutes=5))).total_seconds() / 60
        return f"bildiriş gecikməsi ≈ {max(m, 0):.0f} dəq"
    except Exception:
        return ""


def process_pending(df, state, ana, allow_entry=True):
    still = []

    for p in state["pending"]:
        pts = pd.Timestamp(p["ts"])
        side = p["side"]
        entry = p["entry"]
        inval = p["inval"]
        tag = f"#P{p['pid']} ({side})"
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
                    f"⛔ QƏRAR: GİRMƏ. Plan {tag} ləğv oldu: M5 şam {brk.strftime('%H:%M')} UTC-də "
                    f"{inval:.2f} səviyyəsini keçib bağlandı ({lag_text(brk)}). Girmə."
                )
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
            if len(after) > PLAN_EXPIRE_CANDLES:
                send(f"⛔ QƏRAR: GİRMƏ. Plan {tag} vaxtı bitdi: qiymət zonaya gəlmədi.")
                continue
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
                send(f"⛔ QƏRAR: GİRMƏ. Plan {tag}: toxunuşdan sonra təsdiq şamı gəlmədi. Girmə.")
                continue

            if not p.get("touch_notified"):
                send(
                    f"📍 Plan {tag}: ⏳ QƏRAR: HƏLƏ GİRMƏ. Qiymət {tt.strftime('%H:%M')} UTC-də giriş zonasına "
                    f"({entry:.2f}) çatdı ({lag_text(tt)}). Təsdiq şamı gözlənilir."
                )
                p["touch_notified"] = True

            still.append(p)
            continue

        cc = conf.index[0]
        age = int((df.index > cc).sum())

        if age >= PLAN_ALERT_WINDOW:
            send(f"⛔ QƏRAR: GİRMƏ. Plan {tag}: təsdiq gəlmişdi, amma bildiriş gecikdi. Girmə.")
            continue

        if ana is None:
            still.append(p)
            continue

        if not allow_entry:
            send(f"⛔ QƏRAR: GİRMƏ. Plan {tag}: təsdiq xəbər və ya qeyri-işlək seans vaxtına düşdü. Girmə.")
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
            send(f"⛔ QƏRAR: GİRMƏ. Plan {tag}: təsdiq gəldi, amma {why}. Girmə.")
            continue

        try:
            live = live_price()
        except Exception as e:
            print("Canlı qiymət alınmadı:", e)
            live = ccl

        if abs(live - ccl) > MAX_PRICE_DRIFT:
            send(f"⛔ QƏRAR: GİRMƏ. Plan {tag}: təsdiq gəldi, amma qiymət qaçıb ({live:.2f}). Girmə.")
            continue

        if repeat_zone(state, side, ccl, cc):
            send(f"⛔ QƏRAR: GİRMƏ. Plan {tag}: eyni zonada yaxın vaxtda siqnal olub.")
            continue

        ok2, why2, _, _ = score_gate(df_cc, ana, side, ccl)
        if not ok2:
            send(f"⛔ QƏRAR: GİRMƏ. Plan {tag}: {why2}.")
            continue

        if day_count(state, cc) >= MAX_SIGNALS_PER_DAY:
            send(f"⛔ QƏRAR: GİRMƏ. Plan {tag}: gündəlik limit ({MAX_SIGNALS_PER_DAY}) dolub. Girmə.")
            continue

        col = "yaşıl" if side == "BUY" else "qırmızı"
        word = "yuxarı" if side == "BUY" else "aşağı"
        confirm_text = (
            f"toxunuş {tt.strftime('%H:%M')}, {col} şam {cc.strftime('%H:%M')} UTC "
            f"giriş zonasından {word} bağlandı ({lag_text(cc)})"
        )

        emit_entry(df, state, ana, side, live, entry, f"PLAN {side}", cc, confirm_text, plan_id=p["pid"])

    state["pending"] = still


def _run(state):
    full, now, src = get_m5()
    df = full.iloc[-1500:]
    t = df.index[-1]

    closed_ago = (
        now - (t + pd.Timedelta(minutes=5))
    ).total_seconds() / 60

    print(f"Son şam: {t}, mənbə: {src}")

    process_open(df, state)

    today = t.strftime("%Y-%m-%d")
    if t.hour >= DAILY_REPORT_HOUR and not weekend(t) and state.get("last_daily") != today:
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

    # ləğv və giriş bildirişləri gec işləyən run-da da itmir (yeni siqnal yoxlamasından əvvəl)
    process_pending(df, state, ana, allow_entry=not (news or quiet))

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
        print("Açıq siqnal var, yeni giriş axtarılmır.")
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
            sig = None
        elif repeat_zone(state, side, entry, t):
            print("Eyni zonada yaxın vaxtda siqnal olub, setup keçildi.")
            sig = None
        else:
            ok2, why2, _, _ = score_gate(df, ana, side, entry)
            if not ok2:
                print("Setup keçmədi:", why2)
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

    keep = {k: g[k] for k in ("send", "send_photo", "live_price", "get_m5", "make_chart_pro", "REPORT_EVERY_MIN")}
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

    def bucket(name, rows_):
        if rows_:
            sl_n = sum(1 for r in rows_ if r["outcome"] == "SL")
            lines.append(
                f"{name}: {len(rows_)} giriş, SL {100 * sl_n // len(rows_)}%, "
                f"nəticə {sum(r['gross'] for r in rows_):+.1f}$"
            )

    scored = [r for r in state["closed"] if r.get("score") is not None]
    bucket("Güclü (7+)", [r for r in scored if r["score"] >= 7])
    bucket(f"Orta ({MIN_SCORE}-6)", [r for r in scored if r["score"] < 7])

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
            send("TEST — BOT ISLEYIR — REAL SIQNAL DEYIL")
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
