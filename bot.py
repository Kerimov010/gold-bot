"""
GOLD ZONA BOTU — yalnız BUY / SELL zonaları, SL, TP1, TP2 göndərir.
Giriş əmri, AL/GÖZLƏ/KEÇ, xəbər, hesabat YOXDUR.
Brokerdə avtomatik əməliyyat YOXDUR.

Tələb olunan mühit dəyişənləri:
  TG_TOKEN, TG_CHAT_ID, TD_API_KEY

Könüllü:
  ZONE_MIN_STRENGTH=3
  ZONE_MAX_PER_SIDE=2
  ZONE_NEAR=25
  ZONE_CANCEL_MSG=1
  SL_MAX=8
  SL_MODE=ATR  (və ya FIXED)
  CHECK=1      (məlumat yoxlaması)
  LOOP=1       (fasiləsiz rejim)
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
BOT_VERSION = "zones-only-2026-12-10"

SL, TP1, TP2 = 9.0, 7.0, 15.0
SL_ATR_MULT = 1.5
SL_MIN = 6.0
SL_MAX = float(os.environ.get("SL_MAX", "8.0"))
CLUSTER = 4.0
LEVEL_BUFFER = 0.5
STATE_FILE = os.environ.get("STATE_FILE", "state.json")

ZONE_NEAR = float(os.environ.get("ZONE_NEAR", "25"))
ZONE_MIN_STRENGTH = int(os.environ.get("ZONE_MIN_STRENGTH", "3"))
ZONE_MAX_PER_SIDE = int(os.environ.get("ZONE_MAX_PER_SIDE", "2"))
ZSL_MIN = 5.0
ZONE_EXPIRE_HOURS = float(os.environ.get("ZONE_EXPIRE_HOURS", "8"))
ZONE_RUNAWAY = float(os.environ.get("ZONE_RUNAWAY", "35"))
ZONE_REPEAT_MIN = int(os.environ.get("ZONE_REPEAT_MIN", "120"))
ZONE_SAME_DIST = float(os.environ.get("ZONE_SAME_DIST", "3"))
ZONE_CANCEL_MSG = os.environ.get("ZONE_CANCEL_MSG", "1") != "0"
MAX_DATA_AGE_MIN = float(os.environ.get("MAX_DATA_AGE_MIN", "20"))

TF_NAMES = [(5, "M5", 1), (15, "M15", 2), (60, "H1", 3),
            (240, "H4", 4), (1440, "D1", 3)]
TF_SPANS = {5: (20, 50), 15: (20, 50), 60: (20, 50),
            240: (20, 50), 1440: (5, 10)}
TF_THR = {5: 0.5, 15: 1.0, 60: 2.0, 240: 4.0, 1440: 8.0}
LEVEL_TFS = [(15, 5, 1), (60, 4, 2), (240, 3, 3), (1440, 2, 4)]
ARROW = {"BUY": "↑", "SELL": "↓", "NEUTRAL": "↔"}


class RateLimitError(RuntimeError):
    pass


def closed_bars(df, minutes):
    """M5 məlumatından yalnız tam bağlanmış yuxarı timeframe şamlarını yaradır."""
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
    if (len(bars) and bars.index[-1] == bucket_start
            and last_start + pd.Timedelta(minutes=5) < bucket_end):
        bars = bars.iloc[:-1]
    return bars


def atr_abs(df, period=14):
    b = closed_bars(df, 15)
    if len(b) < period + 2:
        return None
    pc = b["close"].shift(1)
    tr = pd.concat([
        b["high"] - b["low"],
        (b["high"] - pc).abs(),
        (b["low"] - pc).abs()
    ], axis=1).max(axis=1)
    value = tr.rolling(period).mean().iloc[-1]
    return float(value) if pd.notna(value) else None


def risk_dists(df):
    fixed = {"sl": SL, "tp1": TP1, "tp2": TP2}
    if os.environ.get("SL_MODE", "ATR").upper() == "FIXED":
        return fixed
    if SL_MAX < SL_MIN:
        raise ValueError("SL_MAX, SL_MIN-dən kiçik ola bilməz.")
    a = atr_abs(df)
    if not a:
        return fixed
    sl = min(max(round(SL_ATR_MULT * a, 1), SL_MIN), SL_MAX)
    factor = sl / SL
    return {"sl": sl, "tp1": round(TP1 * factor, 1),
            "tp2": round(TP2 * factor, 1)}


def weekend(ts):
    wd = ts.weekday()
    return wd == 5 or (wd == 4 and ts.hour >= 21) or (wd == 6 and ts.hour < 22)


def _retry(fn, tries=3):
    last = None
    for k in range(tries):
        try:
            return fn()
        except Exception as exc:
            last = exc
            print(f"Telegram xətası ({k + 1}/{tries}):", exc)
            if k + 1 < tries:
                time.sleep(2 * (k + 1))
    raise last


def tf_trend(df, minutes):
    b = closed_bars(df, minutes)
    fast, slow = TF_SPANS[minutes]
    if len(b) < slow + 5:
        return "NEUTRAL"
    close = b["close"]
    gap = (close.ewm(span=fast).mean().iloc[-1]
           - close.ewm(span=slow).mean().iloc[-1])
    if gap > TF_THR[minutes]:
        return "BUY"
    if gap < -TF_THR[minutes]:
        return "SELL"
    return "NEUTRAL"


def collect_points(df):
    points = []
    for minutes, n, weight in LEVEL_TFS:
        bars = closed_bars(df, minutes)
        if len(bars) < 2 * n + 3:
            continue
        for kind in ("high", "low"):
            series = bars[kind]
            rolling = series.rolling(2 * n + 1, center=True)
            reference = rolling.max() if kind == "high" else rolling.min()
            for ts, value in series[series == reference].dropna().items():
                points.append((float(value), weight, kind, minutes, ts))
    return points


def day_levels(df):
    out = []
    today = df.index[-1].floor("1D")
    counts = df.groupby(df.index.floor("1D")).size()
    previous = [d for d in counts.index if d < today and counts[d] >= 100]
    if previous:
        day = df[df.index.floor("1D") == previous[-1]]
        out.append((float(day["high"].max()), 3, "high", 1440,
                    day["high"].idxmax()))
        out.append((float(day["low"].min()), 3, "low", 1440,
                    day["low"].idxmin()))
    asia = df[(df.index >= today) &
              (df.index < today + pd.Timedelta(hours=7))]
    if len(asia) >= 12:
        out.append((float(asia["high"].max()), 2, "high", 60,
                    asia["high"].idxmax()))
        out.append((float(asia["low"].min()), 2, "low", 60,
                    asia["low"].idxmin()))
    return out


def cluster_levels(points, gap=CLUSTER):
    points = sorted(points, key=lambda x: x[0])
    out, group = [], []

    def flush(items):
        if not items:
            return
        best = {}
        for item in items:
            best[item[3]] = max(best.get(item[3], 0), item[1])
        out.append({
            "price": sum(x[0] for x in items) / len(items),
            "weight": sum(x[1] for x in items),
            "strength": sum(best.values()) + min(len(items) - 1, 3),
            "n": len(items),
            "last_ts": max(x[4] for x in items),
        })

    for point in points:
        if group and point[0] - group[0][0] > gap:
            flush(group)
            group = []
        group.append(point)
    flush(group)
    return out


def liquidity_pools(points, gap=2.5):
    result = {"high": [], "low": []}
    for kind in ("high", "low"):
        selected = sorted(
            (p for p in points if p[2] == kind and p[3] in (15, 60)),
            key=lambda x: x[0]
        )
        group = []
        for point in selected + [None]:
            if point is not None and (not group or
                                      point[0] - group[0][0] <= gap):
                group.append(point)
                continue
            if len(group) >= 2:
                result[kind].append(sum(x[0] for x in group) / len(group))
            group = [point] if point is not None else []
    return result


def detect_sweep(df, levels, pools):
    candidates = ([level["price"] for level in levels if level["weight"] >= 3]
                  + pools["high"] + pools["low"])
    for k in range(1, min(7, len(df))):
        candle = df.iloc[-k]
        for level in candidates:
            if candle.high > level + 0.5 and candle.close < level:
                return (f"{df.index[-k].strftime('%H:%M')} UTC: "
                        f"{level:.1f} zirvə likvidliyi süpürüldü")
            if candle.low < level - 0.5 and candle.close > level:
                return (f"{df.index[-k].strftime('%H:%M')} UTC: "
                        f"{level:.1f} dib likvidliyi süpürüldü")
    return None


def level_touches(df, price, since):
    segment = df[df.index > since + pd.Timedelta(minutes=60)]
    if segment.empty:
        return 0
    hit = ((segment["low"] <= price + 0.5) &
           (segment["high"] >= price - 0.5)).values
    return int((hit[1:] & ~hit[:-1]).sum()) + (1 if hit[0] else 0)


def zone_map(price, levels, score):
    candidates = ([x for x in levels if x["strength"] >= 5
                   and abs(x["price"] - price) <= 30]
                  or [x for x in levels if x["strength"] >= 3
                      and abs(x["price"] - price) <= 30])
    if not candidates:
        return {"bias": "NEUTRAL", "qn": None}
    nearest = max(candidates,
                  key=lambda x: (x["strength"], -abs(x["price"] - price)))
    level_price = nearest["price"]
    bias = ("BUY" if price > level_price + 2 and score >= 1 else
            "SELL" if price < level_price - 2 and score <= -1 else
            "NEUTRAL")
    return {"bias": bias, "qn": nearest}


def _gap(df, minutes):
    close = closed_bars(df, minutes)["close"]
    if len(close) < 55:
        return 0.0
    return float(close.ewm(span=20).mean().iloc[-1]
                 - close.ewm(span=50).mean().iloc[-1])


def analyze(full):
    price = float(full["close"].iloc[-1])
    trends, score, total = {}, 0, 0
    for minutes, name, weight in TF_NAMES:
        trend = tf_trend(full, minutes)
        trends[name] = trend
        total += weight
        score += weight if trend == "BUY" else (
            -weight if trend == "SELL" else 0)

    points = collect_points(full) + day_levels(full)
    levels = cluster_levels(points)
    pools = liquidity_pools(points)
    support = sorted([x for x in levels if x["price"] < price - 0.5],
                     key=lambda x: -x["price"])
    resistance = sorted([x for x in levels if x["price"] > price + 0.5],
                        key=lambda x: x["price"])
    for level in levels:
        level["touches"] = level_touches(full, level["price"],
                                         level["last_ts"])
        level["fresh"] = level["touches"] == 0

    return {
        "price": price, "trends": trends, "score": score, "total": total,
        "direction": ("BUY" if score >= 4 else
                      "SELL" if score <= -4 else "NEUTRAL"),
        "sup": support, "res": resistance,
        "liq_above": min((p for p in pools["high"] if p > price),
                         default=None),
        "liq_below": max((p for p in pools["low"] if p < price),
                         default=None),
        "sweep": detect_sweep(full, levels, pools),
        "zmap": zone_map(price, levels, score),
        "risk": risk_dists(full), "levels": levels,
        "atr15": atr_abs(full), "m15_gap": _gap(full, 15),
    }


def trend_line(analysis):
    return " | ".join(f"{key} {ARROW[value]}"
                     for key, value in analysis["trends"].items())


def levels_for(side, entry, risk):
    direction = -1 if side == "SELL" else 1
    return (entry - direction * risk["sl"],
            entry + direction * risk["tp1"],
            entry + direction * risk["tp2"])


def make_chart_pro(df, analysis, side=None, entry=None, zone=None,
                   title="", count=120, risk=None, entry_label="Zona"):
    data = df.iloc[-count:]
    n = len(data)
    close = df["close"]
    ema20 = close.ewm(span=20).mean().iloc[-count:].values
    ema50 = close.ewm(span=50).mean().iloc[-count:].values
    background = "#0d1117"
    fig, ax = plt.subplots(figsize=(10, 6.5), dpi=120)
    fig.patch.set_facecolor(background)
    ax.set_facecolor(background)

    for i, (_, row) in enumerate(data.iterrows()):
        color = "#26a69a" if row.close >= row.open else "#ef5350"
        ax.plot([i, i], [row.low, row.high], color=color, lw=1)
        ax.add_patch(Rectangle(
            (i - 0.3, min(row.open, row.close)), 0.6,
            max(abs(row.close - row.open), 0.05), color=color
        ))
    ax.plot(range(n), ema20, color="#58a6ff", lw=1.3, label="EMA20")
    ax.plot(range(n), ema50, color="#f0883e", lw=1.3, label="EMA50")

    y_values = [float(data.low.min()), float(data.high.max())]
    trade = None
    if side and entry is not None:
        trade = levels_for(side, entry, risk or analysis["risk"])
        y_values += [trade[0], trade[2], entry]
    low, high = min(y_values) - 4, max(y_values) + 4
    label_box = dict(facecolor=background, edgecolor="none",
                     pad=1.0, alpha=0.75)

    decision = analysis["zmap"]["qn"]
    if decision and low <= decision["price"] <= high:
        ax.hlines(decision["price"], 0, n - 1, colors="#f0b90b",
                  linewidth=2.4, alpha=0.9)
        ax.text(n - 1, decision["price"],
                f"QƏRAR NÖQTƏSİ {decision['price']:.1f}",
                color="#f0b90b", ha="right", va="bottom",
                fontsize=8.5, bbox=label_box)

    for levels, color, tag, vertical in (
        (analysis["res"][:5], "#ff7b72", "R", "bottom"),
        (analysis["sup"][:5], "#3fb950", "S", "top")
    ):
        for level in levels:
            if low <= level["price"] <= high:
                ax.hlines(level["price"], 0, n - 1, colors=color,
                          linestyles="--",
                          linewidth=0.7 + 0.2 * min(level["strength"], 8),
                          alpha=0.85)
                suffix = " ★" if level.get("fresh") else ""
                ax.text(0.5, level["price"],
                        f"{tag} {level['price']:.1f} ×{level['strength']}{suffix}",
                        color=color, va=vertical, fontsize=7.5,
                        bbox=label_box)

    for key, arrow in (("liq_above", "↑"), ("liq_below", "↓")):
        value = analysis.get(key)
        if value and low <= value <= high:
            ax.hlines(value, 0, n - 1, colors="#d2a8ff",
                      linestyles=":", linewidth=1.3)
            ax.text(n - 1, value, f"LİK{arrow} {value:.1f}",
                    color="#d2a8ff", ha="right", va="bottom",
                    fontsize=7.5, bbox=label_box)

    if zone is not None and low <= zone <= high:
        ax.hlines(zone, 0, n - 1, colors="#f0b90b",
                  linestyles="--", linewidth=1.0)

    if trade:
        stop, target1, target2 = trade
        ax.fill_between([n - 30, n + 12], stop, entry,
                        color="#ff5252", alpha=0.15)
        ax.fill_between([n - 30, n + 12], entry, target2,
                        color="#00e676", alpha=0.12)
        for value, color, style, label in (
            (entry, "#58a6ff", "-", f"{entry_label} {entry:.2f}"),
            (stop, "#ff5252", "-", f"SL {stop:.2f}"),
            (target1, "#00e676", "-", f"TP1 {target1:.2f}"),
            (target2, "#00e676", "--", f"TP2 {target2:.2f}")
        ):
            ax.hlines(value, n - 30, n + 12, colors=color,
                      linestyles=style, linewidth=1.3)
            ax.text(n + 13, value, label, color=color,
                    va="center", fontsize=8.5)

    last = float(data["close"].iloc[-1])
    ax.hlines(last, 0, n + 12, colors="#8b949e",
              linestyles=":", linewidth=0.8)
    if not (trade and abs(last - entry) < 2.5):
        ax.text(n + 13, last, f"{last:.2f}", color="white",
                va="center", fontsize=8,
                bbox=dict(facecolor="#30363d", edgecolor="none", pad=1.5))

    ax.set_xlim(-1, n + 22)
    ax.set_ylim(low, high)
    ticks = list(range(0, n, 12))
    ax.set_xticks(ticks)
    ax.set_xticklabels(
        [data.index[i].strftime("%d %H:%M") for i in ticks],
        color="#8b949e", fontsize=8
    )
    ax.tick_params(colors="#8b949e")
    ax.grid(color="#21262d", linewidth=0.5)
    for spine in ax.spines.values():
        spine.set_color("#30363d")
    ax.set_title(
        f"XAUUSD M5 | {title} | {data.index[-1].strftime('%d.%m %H:%M')} UTC",
        color="white", fontsize=11
    )
    ax.text(
        0.01, 0.985,
        f"{trend_line(analysis)}   →   "
        f"{analysis['direction']} ({analysis['score']:+d}/{analysis['total']})",
        transform=ax.transAxes, color="white", va="top", fontsize=8.5,
        bbox=dict(facecolor="#161b22", edgecolor="#30363d", pad=3)
    )
    ax.legend(loc="upper left", bbox_to_anchor=(0.0, 0.925),
              facecolor=background, edgecolor="#30363d",
              labelcolor="white", fontsize=8)
    buffer = io.BytesIO()
    fig.savefig(buffer, format="png", bbox_inches="tight",
                facecolor=fig.get_facecolor())
    plt.close(fig)
    buffer.seek(0)
    return buffer


def load_state():
    state = None
    for path in (STATE_FILE, STATE_FILE + ".bak"):
        try:
            with open(path, encoding="utf-8") as file:
                state = json.load(file)
            break
        except FileNotFoundError:
            continue
        except Exception as exc:
            print("state oxunmadı:", path, repr(exc)[:120])
    state = state or {}
    state.setdefault("next_id", 1)
    state.setdefault("open", [])
    state.setdefault("closed", [])
    state.setdefault("zones2", [])
    state.setdefault("zseen", [])
    state.setdefault("zdir", {"cur": None, "cand": None,
                               "n": 0, "why": ""})
    return state


def save_state(state):
    state["closed"] = state.get("closed", [])[-500:]
    temp_path = STATE_FILE + ".tmp"
    with open(temp_path, "w", encoding="utf-8") as file:
        json.dump(state, file, ensure_ascii=False, indent=1)
    if os.path.exists(STATE_FILE):
        try:
            shutil.copyfile(STATE_FILE, STATE_FILE + ".bak")
        except Exception:
            pass
    os.replace(temp_path, STATE_FILE)


def from_twelve(end_date=None):
    if not TD_KEY:
        raise RuntimeError("TD_API_KEY yoxdur")
    params = {
        "symbol": "XAU/USD", "interval": "5min", "outputsize": 5000,
        "timezone": "UTC", "apikey": TD_KEY
    }
    if end_date:
        params["end_date"] = end_date
    response = requests.get(
        "https://api.twelvedata.com/time_series",
        params=params, timeout=25
    )
    response.raise_for_status()
    payload = response.json()
    if "values" not in payload:
        message = str(payload.get("message", payload))[:250]
        if (payload.get("code") == 429 or "credits" in message.lower()
                or "limit" in message.lower()):
            raise RateLimitError(message)
        raise RuntimeError("Twelve Data cavabı: " + message)

    frame = pd.DataFrame(payload["values"])
    if frame.empty:
        raise RuntimeError("Twelve Data boş şam siyahısı qaytardı")
    frame["datetime"] = pd.to_datetime(frame["datetime"], errors="coerce")
    for column in ("open", "high", "low", "close"):
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    columns = ["datetime", "open", "high", "low", "close"]
    if "volume" in frame.columns:
        frame["volume"] = pd.to_numeric(frame["volume"], errors="coerce")
        columns.append("volume")
    frame = frame[columns].dropna(subset=columns[:5])
    return frame.set_index("datetime").sort_index()


def validate_data(df, now):
    critical, warnings = [], []
    if not df.index.is_monotonic_increasing:
        critical.append("şamlar zaman sırasında deyil")
    if df.index.duplicated().any():
        critical.append("təkrarlanan şamlar var")
    if df[["open", "high", "low", "close"]].isna().any().any():
        critical.append("boş (NaN) qiymətlər var")

    bad = (
        (df["high"] < df["low"])
        | (df["high"] < df[["open", "close"]].max(axis=1) - 1e-6)
        | (df["low"] > df[["open", "close"]].min(axis=1) + 1e-6)
    ).sum()
    if bad:
        critical.append(f"{int(bad)} şamda OHLC məntiqi pozulub")

    last = float(df["close"].iloc[-1])
    if not (300 <= last <= 20000):
        critical.append(f"XAU/USD qiyməti qeyri-adidir ({last:.2f})")
    if (df.index.minute % 5 != 0).any():
        warnings.append("bəzi M5 şamları 5 dəqiqəlik şəbəkəyə uyğun deyil")

    tail = df.iloc[-600:]
    gaps = tail.index.to_series().diff()
    gap_count = sum(
        1 for timestamp, delta in gaps.items()
        if pd.notna(delta) and delta > pd.Timedelta(minutes=30)
        and not weekend(timestamp - delta)
    )
    if gap_count:
        warnings.append(f"son 600 şamda {gap_count} boşluq (30 dəq+) var")
    return critical, warnings


def get_m5():
    frame = from_twelve()
    if frame.empty:
        raise RuntimeError("XAU/USD məlumatı boşdur")
    now = pd.Timestamp.now(tz="UTC").tz_localize(None)

    # Son şamın 5 dəqiqəsi tamamlanmayıbsa, onu analizdən çıxar.
    if frame.index[-1] + pd.Timedelta(minutes=5) > now:
        frame = frame.iloc[:-1]
    if frame.empty:
        raise RuntimeError("Bağlanmış M5 şamı yoxdur")

    critical, warnings = validate_data(frame, now)
    for warning in warnings:
        print("Məlumat xəbərdarlığı:", warning)
    if critical:
        raise RuntimeError("Məlumat yoxlanışı uğursuz: "
                           + "; ".join(critical))
    return frame, now, "Twelve Data XAU/USD"


def data_check():
    frame, now, source = get_m5()
    print(
        f"Mənbə: {source} | şam sayı: {len(frame)} | "
        f"{frame.index[0]} -> {frame.index[-1]} | "
        f"indi (UTC): {now:%Y-%m-%d %H:%M}"
    )
    print(
        f"Son bağlanmış M5 şamı açılış {frame.index[-1]}, "
        f"bağlanış {frame.index[-1] + pd.Timedelta(minutes=5)}"
    )
    for minutes, name in ((15, "M15"), (60, "H1"), (240, "H4")):
        bars = closed_bars(frame, minutes)
        if bars.empty:
            print(name, ": kifayət qədər məlumat yoxdur")
        else:
            print(
                f"{name}: son bağlanmış şam açılış {bars.index[-1]}, "
                f"bağlanış {bars.index[-1] + pd.Timedelta(minutes=minutes)}, "
                f"close {bars['close'].iloc[-1]:.2f}"
            )
    critical, warnings = validate_data(frame, now)
    print("Kritik:", critical or "yoxdur",
          "| Xəbərdarlıq:", warnings or "yoxdur")
    print("Qeyd: H1/H4 şamları UTC şəbəkəsində M5-dən yığılır; "
          "brokerin şam sərhədləri fərqli ola bilər.")


def _telegram_request(method, **kwargs):
    if not TG_TOKEN or not TG_CHAT:
        raise RuntimeError("TG_TOKEN və ya TG_CHAT_ID təyin edilməyib")
    url = f"https://api.telegram.org/bot{TG_TOKEN}/{method}"
    response = requests.post(url, timeout=35, **kwargs)
    response.raise_for_status()
    try:
        payload = response.json()
    except ValueError as exc:
        raise RuntimeError("Telegram JSON cavabı qaytarmadı") from exc
    # Telegram bəzi hallarda HTTP uğurlu olsa da JSON-da ok=false qaytara bilər.
    if not payload.get("ok"):
        raise RuntimeError("Telegram API: " +
                           str(payload.get("description", payload))[:250])
    return payload


def send(message):
    def go():
        _telegram_request("sendMessage",
                          json={"chat_id": TG_CHAT, "text": message})
    try:
        _retry(go)
        return True
    except Exception as exc:
        print("TELEGRAM GÖNDƏRİLMƏDİ:", repr(exc)[:200])
        return False


def send_photo(buffer, caption):
    def go():
        buffer.seek(0)
        _telegram_request(
            "sendPhoto",
            data={"chat_id": TG_CHAT, "caption": caption[:1000]},
            files={"photo": ("signal.png", buffer, "image/png")}
        )
    try:
        _retry(go)
        return True
    except Exception as exc:
        print("TELEGRAM ŞƏKİL GÖNDƏRİLMƏDİ:", repr(exc)[:200])
        return False


# ---------------- ZONALAR: M15 istiqamət + dəstək/müqavimət ----------------
def zone_direction(analysis):
    """M15 əsas istiqamətdir; M15 neytraldırsa H1 ehtiyat istiqamət verir."""
    trends = analysis["trends"]
    if trends["M15"] in ("BUY", "SELL"):
        return trends["M15"], "M15"
    if trends["H1"] in ("BUY", "SELL"):
        return trends["H1"], "H1 (M15 neytral)"
    return None, ""


def zone_targets(analysis, side, zone_low, zone_high):
    """SL zonadan kənarda, TP-lər isə istiqamətə uyğun məsafədə."""
    atr15 = analysis.get("atr15") or 6.0
    is_buy = side == "BUY"
    midpoint = (zone_low + zone_high) / 2
    buffer = max(2.0, 0.35 * atr15)
    stop = zone_low - buffer if is_buy else zone_high + buffer
    risk_r = max(abs(midpoint - stop), ZSL_MIN)
    stop = midpoint - risk_r if is_buy else midpoint + risk_r

    candidates = sorted(
        abs(level["price"] - midpoint) - LEVEL_BUFFER
        for level in analysis["levels"]
        if level["strength"] >= 3
        and ((level["price"] > zone_high + 1.0) if is_buy
             else (level["price"] < zone_low - 1.0))
    )
    target1_distance = next(
        (distance for distance in candidates
         if 1.0 * risk_r <= distance <= 2.5 * risk_r),
        1.0 * risk_r
    )
    target2_distance = next(
        (distance for distance in candidates
         if max(2.0 * risk_r, target1_distance + 0.8 * risk_r)
         <= distance <= 4.5 * risk_r),
        max(2.0 * risk_r, target1_distance + risk_r)
    )
    sign = 1 if is_buy else -1
    return (
        round(stop, 2),
        round(midpoint + sign * target1_distance, 2),
        round(midpoint + sign * target2_distance, 2),
        risk_r
    )


def build_zones(analysis, direction):
    price = analysis["price"]
    atr15 = analysis.get("atr15") or 6.0
    half_width = max(0.8, 0.25 * atr15)
    output = []

    for level in analysis["levels"]:
        if level["strength"] < ZONE_MIN_STRENGTH:
            continue
        zone_price = float(level["price"])
        if direction == "BUY" and not zone_price < price - 1.0:
            continue
        if direction == "SELL" and not zone_price > price + 1.0:
            continue
        if abs(zone_price - price) > ZONE_NEAR:
            continue

        zone_low = zone_price - half_width
        zone_high = zone_price + half_width
        stop, target1, target2, risk_r = zone_targets(
            analysis, direction, zone_low, zone_high
        )
        output.append({
            "side": direction,
            "lo": round(zone_low, 2),
            "hi": round(zone_high, 2),
            "price": round(zone_price, 2),
            "sl": stop, "tp1": target1, "tp2": target2,
            "R": round(risk_r, 2),
            "strength": int(level["strength"]),
            "fresh": bool(level.get("fresh")),
        })

    output.sort(key=lambda zone: abs(zone["price"] - price))
    return output[:max(0, ZONE_MAX_PER_SIDE)]


def format_zone(zone, analysis, price, reason):
    trends = analysis["trends"]
    is_buy = zone["side"] == "BUY"
    message = (
        f"{'🟢' if is_buy else '🔴'} {zone['side']} ZONE "
        f"{zone['lo']:.2f} – {zone['hi']:.2f}\n"
        f"SL {zone['sl']:.2f} | TP1 {zone['tp1']:.2f} | "
        f"TP2 {zone['tp2']:.2f}\n"
        f"Trend: {reason} {ARROW[zone['side']]} "
        f"(H1 {ARROW[trends['H1']]}, H4 {ARROW[trends['H4']]}) | "
        f"Güc ×{zone['strength']}"
        f"{' (təzə)' if zone.get('fresh') else ''}\n"
        f"Qiymət {price:.2f}. Qiymət zonaya "
        f"{'enəndə' if is_buy else 'qalxanda'} M5 reaksiyasını gözlə."
    )
    return message


def update_zones(state, df, analysis, timestamp):
    zones = state.setdefault("zones2", [])
    seen = state.setdefault("zseen", [])
    price = analysis["price"]
    now = pd.Timestamp(timestamp)

    # Köhnə təkrar-blok qeydlərini təmizlə.
    recent_seen = []
    for item in seen:
        try:
            if now - pd.Timestamp(item["t"]) < pd.Timedelta(minutes=ZONE_REPEAT_MIN):
                recent_seen.append(item)
        except (KeyError, TypeError, ValueError):
            continue
    state["zseen"] = seen = recent_seen

    raw_direction, raw_reason = zone_direction(analysis)
    direction_state = state.setdefault(
        "zdir", {"cur": None, "cand": None, "n": 0, "why": ""}
    )
    if raw_direction == direction_state.get("cur"):
        direction_state.update(cand=None, n=0, why=raw_reason)
    else:
        count = (direction_state.get("n", 0) + 1
                 if direction_state.get("cand") == raw_direction else 1)
        direction_state["cand"] = raw_direction
        direction_state["n"] = count
        if count >= 2:
            direction_state.update(cur=raw_direction, cand=None, n=0,
                                   why=raw_reason)

    direction = direction_state.get("cur")
    direction_reason = direction_state.get("why", "")
    m15_bars = closed_bars(df, 15)
    keep = []

    for zone in zones:
        try:
            zone_time = pd.Timestamp(zone["ts"])
            is_buy = zone["side"] == "BUY"
            after = m15_bars[
                m15_bars.index + pd.Timedelta(minutes=15) > zone_time
            ]
            breached = ((after["close"] < zone["sl"]) if is_buy
                        else (after["close"] > zone["sl"]))
            reason = None
            if len(after) and breached.any():
                reason = (
                    f"M15 şam SL səviyyəsindən ({zone['sl']:.2f}) "
                    f"{'aşağı' if is_buy else 'yuxarı'} bağlandı"
                )
            elif direction != zone["side"]:
                reason = ("M15 trend dəyişdi" if direction
                          else "M15 istiqaməti aydın deyil")

            if reason:
                if ZONE_CANCEL_MSG:
                    send(f"⚪ {zone['side']} ZONE "
                         f"{zone['lo']:.2f} – {zone['hi']:.2f} "
                         f"ləğv: {reason}.")
                seen.append({"t": str(now), "p": zone["price"],
                             "s": zone["side"]})
                continue

            age = now - zone_time
            runaway = abs(price - zone["price"]) > ZONE_RUNAWAY
            if age > pd.Timedelta(hours=ZONE_EXPIRE_HOURS) or runaway:
                if ZONE_CANCEL_MSG:
                    why = ("qiymət zonadan çox uzaqlaşdı"
                           if runaway else "zona vaxtı bitdi")
                    send(f"⚪ {zone['side']} ZONE "
                         f"{zone['lo']:.2f} – {zone['hi']:.2f} "
                         f"ləğv: {why}.")
                seen.append({"t": str(now), "p": zone["price"],
                             "s": zone["side"]})
                continue
            keep.append(zone)
        except (KeyError, TypeError, ValueError) as exc:
            print("Zədələnmiş zona state-dən çıxarıldı:", repr(exc)[:120])

    if direction in ("BUY", "SELL"):
        for candidate in build_zones(analysis, direction):
            if any(abs(zone["price"] - candidate["price"]) <= ZONE_SAME_DIST
                   for zone in keep):
                continue
            if any(item["s"] == candidate["side"]
                   and abs(item["p"] - candidate["price"]) <= ZONE_SAME_DIST
                   for item in seen):
                continue
            side_count = sum(1 for zone in keep
                             if zone["side"] == candidate["side"])
            if side_count >= ZONE_MAX_PER_SIDE:
                continue

            candidate["ts"] = str(now)
            message = format_zone(candidate, analysis, price, direction_reason)
            chart_risk = {
                "sl": candidate["R"],
                "tp1": abs(candidate["tp1"] - candidate["price"]),
                "tp2": abs(candidate["tp2"] - candidate["price"]),
            }
            sent = False
            try:
                chart = make_chart_pro(
                    df, analysis, side=candidate["side"],
                    entry=candidate["price"], zone=candidate["price"],
                    title=f"{candidate['side']} ZONE",
                    risk=chart_risk, entry_label="Zona"
                )
                sent = send_photo(chart, message)
            except Exception as exc:
                print("Şəkil hazırlanmadı:", repr(exc)[:200])
            if not sent:
                sent = send(message)
            if sent:
                keep.append(candidate)

    state["zones2"] = keep


def _run(state):
    full, now, source = get_m5()
    df = full.iloc[-1500:]
    timestamp = df.index[-1]

    age_minutes = (
        now - (timestamp + pd.Timedelta(minutes=5))
    ).total_seconds() / 60

    print(f"Versiya {BOT_VERSION} | son şam {timestamp} | {source}")

    if weekend(timestamp):
        print("Bazar bağlıdır.")
        return

    if age_minutes > MAX_DATA_AGE_MIN:
        print(
            f"Məlumat köhnədir ({age_minutes:.0f} dəq), "
            "yeni zona elan edilmir."
        )
        return

    analysis = analyze(full)
    update_zones(state, df, analysis, timestamp)

    if os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch":

        # Bütün zonaları yoxla, zədələnmişləri sil
        active = []
        raw_zones = state.get("zones2", [])

        if not isinstance(raw_zones, list):
            raw_zones = []

        for zone in raw_zones:
            if not isinstance(zone, dict):
                continue

            try:
                side = zone.get("side")

                lo = float(zone["lo"])
                hi = float(zone["hi"])
                price = float(zone["price"])
                sl = float(zone["sl"])
                tp1 = float(zone["tp1"])
                tp2 = float(zone["tp2"])

                values = (lo, hi, price, sl, tp1, tp2)

                if not all(pd.notna(v) for v in values):
                    continue

                if side not in ("BUY", "SELL"):
                    continue

                if lo >= hi:
                    continue

                zone.update({
                    "lo": lo,
                    "hi": hi,
                    "price": price,
                    "sl": sl,
                    "tp1": tp1,
                    "tp2": tp2,
                })

                active.append(zone)

            except (KeyError, TypeError, ValueError, OverflowError):
                continue

        active.sort(key=lambda zone: -zone["price"])

        state["zones2"] = active

        lines = "\n".join(
            f"{'🟢' if zone['side'] == 'BUY' else '🔴'} "
            f"{zone['side']} {zone['lo']:.2f}–{zone['hi']:.2f} | "
            f"SL {zone['sl']:.2f} | TP1 {zone['tp1']:.2f} | "
            f"TP2 {zone['tp2']:.2f}"
            for zone in active
        ) or "hazırda aktiv zona yoxdur"

        direction = (
            state.get("zdir", {}).get("cur") or "aydın deyil"
        )

        send(
            "TEST — BOT İŞLƏYİR (siqnal deyil)\n"
            f"Qiymət {analysis['price']:.2f} | "
            f"M15 istiqamət: {direction}\n"
            f"Aktiv zonalar:\n{lines}"
        )



def main():
    missing = [
        key for key, value in (
            ("TG_TOKEN", TG_TOKEN),
            ("TG_CHAT_ID", TG_CHAT),
            ("TD_API_KEY", TD_KEY)
        ) if not value
    ]
    if missing:
        raise SystemExit(
            "Çatışmayan dəyişənlər (.env): " + ", ".join(missing)
        )

    state = load_state()
    try:
        _run(state)
    except RateLimitError as exc:
        print("Twelve Data API limiti:", exc)
    finally:
        save_state(state)


def loop_forever():
    while True:
        try:
            main()
        except Exception as exc:
            print("Dövrə xətası:", repr(exc)[:300])
        now = pd.Timestamp.now(tz="UTC")
        next_run = now.floor("5min") + pd.Timedelta(minutes=5, seconds=20)
        time.sleep(max(15, (next_run - now).total_seconds()))


if __name__ == "__main__":
    if os.environ.get("CHECK") == "1":
        data_check()
        raise SystemExit
    if os.environ.get("LOOP") == "1":
        loop_forever()
        raise SystemExit
    try:
        main()
    except Exception as exc:
        if (os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
                or pd.Timestamp.now(tz="UTC").minute < 5):
            send("XƏTA: " + repr(exc)[:400])
        raise
