"""XAUUSD Telegram siqnal botu (demo). Rejimlər: check | loop | test. Order AÇMIR."""
import csv
import json
import os
import subprocess
import sys
import time

import pandas as pd
import requests

import strategy as S

STATE = "state/state.json"
JOURNAL = "state/signals.csv"
FIELDS = ["id", "signal_time", "side", "planned_entry", "sl", "tp1", "tp2", "price_at_send", "delay_sec",
          "status", "fill", "exit", "exit_time", "reason", "r", "spread", "slippage", "commission"]


def safe(e):
    text = str(e)
    for key in ("TG_TOKEN", "TD_API_KEY"):
        if os.getenv(key):
            text = text.replace(os.environ[key], "***")
    return text


def fetch(start=None, end=None, tries=4):
    params = {"symbol": "XAU/USD", "interval": "5min", "outputsize": 5000, "timezone": "UTC", "order": "ASC"}
    if start is not None:
        params["start_date"] = start.strftime("%Y-%m-%d %H:%M:%S")
        params["end_date"] = end.strftime("%Y-%m-%d %H:%M:%S")
    headers = {"Authorization": f"apikey {os.environ['TD_API_KEY']}"}
    error = "naməlum"
    for n in range(tries):
        try:
            data = requests.get("https://api.twelvedata.com/time_series", params=params,
                                headers=headers, timeout=30).json()
            if data.get("status") == "ok":
                df = pd.DataFrame(data["values"])
                df.index = pd.to_datetime(df.pop("datetime"), utc=True)
                return df[["open", "high", "low", "close"]].astype(float)
            error = f"{data.get('code')}: {data.get('message')}"
            if start is not None and "No data" in str(data.get("message")):
                return pd.DataFrame(columns=["open", "high", "low", "close"], dtype=float,
                                    index=pd.DatetimeIndex([], tz="UTC"))
            if data.get("code") in (401, 403, 404):
                break
        except (requests.RequestException, ValueError, KeyError) as e:
            error = safe(e)
        time.sleep(15 * (n + 1))
    raise RuntimeError(f"Twelve Data xətası: {error}")


def send(text):
    """Bir cəhd: cavab itərsə təkrar göndərmirik (dublikat olmasın)."""
    try:
        r = requests.post(f"https://api.telegram.org/bot{os.environ['TG_TOKEN']}/sendMessage",
                          json={"chat_id": os.environ["TG_CHAT_ID"], "text": text}, timeout=30).json()
        if not r.get("ok"):
            print("Telegram xətası:", r.get("description"))
        return bool(r.get("ok"))
    except (requests.RequestException, ValueError) as e:
        print("Telegram xətası:", safe(e))
        return False


def load_json(path, default):
    if not os.path.exists(path):
        return default
    with open(path) as fh:
        return json.load(fh)   # xarab fayl = dayan, səssiz sıfırlama yox


def save(state, journal=None):
    """Diskə yaz; GitHub-da isə commit+push. False = qorunmadı."""
    os.makedirs("state", exist_ok=True)
    with open(STATE + ".tmp", "w") as fh:
        json.dump(state, fh, indent=2)
    os.replace(STATE + ".tmp", STATE)
    if journal:
        rows = []
        if os.path.exists(JOURNAL):
            with open(JOURNAL, newline="") as fh:
                rows = [r for r in csv.DictReader(fh) if r["id"] != journal["id"]]
        with open(JOURNAL, "w", newline="") as fh:
            w = csv.DictWriter(fh, FIELDS, extrasaction="ignore")
            w.writeheader()
            w.writerows(rows + [journal])
    if not os.getenv("GITHUB_ACTIONS"):
        return True
    cmds = ["git add state",
            "git diff --cached --quiet || git commit -m 'state [skip ci]'",
            "git pull --rebase --autostash && git push"]
    for _ in range(3):
        if all(subprocess.run(c, shell=True).returncode == 0 for c in cmds):
            return True
        time.sleep(5)
    return False


WHY = {"structure": "M15 market structure istiqamətində geri çəkilmə və M5 qırılması",
       "sweep": "Likvidlik süpürülməsi (dünən/Asiya səviyyəsi) və geri qayıdış",
       "retest": "Asiya diapazonunun qırılması və retest",
       "momentum": "Volatillik genişlənməsi ilə güclü momentum qırılması"}


def message(p, v):
    side = "BUY" if p["side"] == 1 else "SELL"
    lo, hi = sorted([p["close"], p["limit"]])
    beyond = "yuxarı" if p["side"] == 1 else "aşağı"
    until = pd.Timestamp(p["time"]) + 2 * S.BAR
    trend = "" if v["filter"] == "none" else f"; {v['filter']} trend təsdiqi"
    return (f"🧪 DEMO — XAUUSD {side}\n\n"
            f"Entry: {p['entry']:.2f} (zona {lo:.2f}–{hi:.2f})\n"
            f"SL: {p['sl']:.2f}\nTP1: {p['tp1']:.2f} (50%, sonra SL → girişə)\nTP2: {p['tp2']:.2f}\n"
            f"R/R: TP1 1:1, TP2 1:{v['rr']:.0f}\n\n"
            f"Səbəb: {WHY[v['setup']]}{trend}.\n\n"
            f"Etibarsızdır: qiymət {p['limit']:.2f}-dən {beyond} qaçarsa, SL-ə girişdən əvvəl toxunarsa "
            f"və ya {until:%H:%M} UTC-ə qədər girilməyibsə.\nMaksimum saxlama: 4 saat.\n"
            f"Qazanca zəmanət yoxdur.")


def step(df, state, verdict, now):
    """Bir yoxlama. df: xam M5 şamları."""
    df = S.clean(df)
    forming = df[df.index + S.BAR > now]
    closed = df[df.index + S.BAR <= now]
    if len(closed) < 3000:
        return "WAIT: məlumat azdır"
    v, f = verdict["variant"], S.features(closed)
    a, open_trade = S.arrays(f), state.get("open")

    if open_trade:
        t = pd.Timestamp(open_trade["plan"]["time"])
        row = open_trade["row"]
        if t not in f.index:
            res = {"status": "closed", "reason": "UNKNOWN", "exit_time": now.isoformat()}
        else:
            res = S.simulate(a, f.index.get_loc(t), open_trade["plan"], S.costs())
        if res["status"] == "open":
            if res["tp1_hit"] and not open_trade.get("tp1_sent"):
                open_trade["tp1_sent"] = True
                if save(state):
                    send(f"✅ DEMO: TP1 toxundu ({t:%H:%M} UTC siqnalı). SL girişə çəkildi.")
            return "WAIT: açıq siqnal izlənir"
        skipped = res["status"] == "skipped"
        row.update(status=res["status"], fill=res.get("entry"), exit=res.get("exit"),
                   exit_time=res.get("exit_time"), reason="NO_ENTRY" if skipped else res.get("reason"),
                   r=res.get("r"))
        state["open"] = None
        state["last_exit"] = t.isoformat() if skipped else res["exit_time"]
        if save(state, row):
            result = f", {res['r']:+.2f}R" if "r" in res else ""
            send(f"📋 DEMO nəticə ({t:%d.%m %H:%M} UTC): {row['reason']}{result}")
        return "Siqnal bağlandı"

    i = len(f) - 1
    bar = f.index[i]
    age = (now - (bar + S.BAR)).total_seconds()
    if age > 240:
        return f"WAIT: şam köhnədir ({age:.0f}s)"
    if state.get("last_bar") == bar.isoformat() or \
            (state.get("last_exit") and bar <= pd.Timestamp(state["last_exit"])):
        return "WAIT: bu şam artıq yoxlanıb"
    sig, stop = S.signals(f, v)
    state["last_bar"] = bar.isoformat()
    side = int(sig.iat[i])
    if not side:
        return "WAIT: qurulma yoxdur"   # state push edilmir, commit spam olmasın
    p = S.make_plan(f, i, side, float(stop.iat[i]), v["rr"])
    price = float(forming.close.iloc[-1]) if len(forming) else p["close"]
    if side * (price - p["limit"]) > 0 or side * (price - p["sl"]) <= 0:
        return "WAIT: qiymət giriş zonasından çıxıb"
    c = S.costs()
    row = {"id": f"{bar.isoformat()}|{side}", "signal_time": bar.isoformat(), "side": side,
           "planned_entry": p["entry"], "sl": p["sl"], "tp1": p["tp1"], "tp2": p["tp2"],
           "price_at_send": price, "delay_sec": round(age), "status": "pending",
           "spread": c["spread"], "slippage": c["slip"], "commission": c["comm"]}
    state["open"] = {"plan": p, "row": row}
    if not save(state, row):   # əvvəl yaz, sonra göndər
        state["open"], row["status"] = None, "not_sent"
        save(state, row)
        return "XƏTA: state qorunmadı, siqnal göndərilmədi"
    if send(message(p, v)):
        row["status"] = "open"
    else:
        row["status"] = "send_failed"
        state["open"] = None
    save(state, row)
    return f"Siqnal: {row['status']}"


def check():
    verdict = load_json("approved.json", {})
    now = pd.Timestamp.now(tz="UTC")
    state = load_json(STATE, {})
    result = step(fetch(), state, verdict, now)
    print(now.strftime("%H:%M:%S"), result, flush=True)


def in_hours(now):
    return now.dayofweek < 5 and 7 <= now.hour < 21


def main(mode):
    if mode == "test":
        return 0 if send("✅ XAUUSD bot: Telegram bağlantısı işləyir (test mesajı, siqnal deyil).") else 1
    verdict = load_json("approved.json", {})
    if verdict.get("status") != "APPROVED" or verdict.get("source") not in ("dukascopy", "broker-mt5"):
        print("WAIT: təsdiqlənmiş strategiya yoxdur (approved.json). Siqnal göndərilmir.")
        return 0
    if mode == "check":
        check()
        return 0
    deadline = time.time() + 60 * float(os.getenv("LOOP_MINUTES") or 345)
    failures = 0
    while time.time() < deadline:
        now = pd.Timestamp.now(tz="UTC")
        if now.dayofweek >= 5 or now.hour >= 21:
            break
        if in_hours(now):
            try:
                check()
                failures = 0
            except Exception as e:   # loop bir API xətasına görə dayanmasın
                failures += 1
                print("XƏTA:", safe(e), flush=True)
                if failures == 6:
                    send("⚠️ XAUUSD bot: 6 ardıcıl xəta, Actions jurnalına baxın.")
        time.sleep(300 - time.time() % 300 + 20)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else (os.getenv("MODE") or "check").lower()))
