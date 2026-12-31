"""Dukascopy XAUUSD M1 (bid, ask) -> M5 CSV. Hər gün ayrıca yüklənir və təkrar cəhd edilir."""
import datetime as dt
import lzma
import os
import struct
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import pandas as pd
import requests

URL = "https://datafeed.dukascopy.com/datafeed/XAUUSD/{y}/{m:02d}/{d:02d}/{side}_candles_min_1.bi5"


def fetch(day, side, tries=8):
    path = f"cache/{side}-{day}.bi5"
    if os.path.exists(path):
        return True
    url = URL.format(y=day.year, m=day.month - 1, d=day.day, side=side)   # ay 0-dan başlayır
    for n in range(tries):
        try:
            r = requests.get(url, timeout=30, headers={"User-Agent": "Mozilla/5.0"})
            if r.status_code in (200, 404):
                body = r.content if r.status_code == 200 else b""
                if body:
                    lzma.decompress(body)   # yarımçıq faylı qəbul etmə
                with open(path, "wb") as fh:
                    fh.write(body)
                return True
            error = f"HTTP {r.status_code}"
        except (requests.RequestException, lzma.LZMAError) as e:
            error = type(e).__name__
        time.sleep(min(2 ** n, 30))
    print(f"alınmadı: {side} {day} ({error})", flush=True)
    return False


def decode(day, body):
    """24 baytlıq sətir: saniyə, open, close, low, high (x1000), həcm."""
    start = int(dt.datetime(day.year, day.month, day.day, tzinfo=dt.timezone.utc).timestamp())
    rows = []
    for sec, o, c, low, high, vol in struct.iter_unpack(">5If", lzma.decompress(body)):
        if vol <= 0:
            continue
        if not (low <= min(o, c) and max(o, c) <= high and 500_000 < low and high < 20_000_000):
            raise ValueError(f"{day}: qiymət formatı gözlənilən kimi deyil ({o}, {high}, {low}, {c})")
        rows.append(((start + sec) * 1000, o / 1000, high / 1000, low / 1000, c / 1000))
    return rows


def build(days, side):
    rows = []
    for day in days:
        with open(f"cache/{side}-{day}.bi5", "rb") as fh:
            body = fh.read()
        if body:
            rows += decode(day, body)
    df = pd.DataFrame(rows, columns=["timestamp", "open", "high", "low", "close"])
    g = df.groupby(df.timestamp // 300_000 * 300_000)
    m5 = g.agg({"open": "first", "high": "max", "low": "min", "close": "last"})
    m5.to_csv(f"data/duka/xauusd-m5-{side.lower()}-all.csv", index_label="timestamp")
    print(f"{side}: {len(df)} M1, {len(m5)} M5 şam")


def main():
    os.makedirs("cache", exist_ok=True)
    os.makedirs("data/duka", exist_ok=True)
    end = min(dt.datetime.now(dt.timezone.utc).date(), dt.date(2027, 1, 1))
    days = [d.date() for d in pd.date_range("2022-12-01", end, inclusive="left")]
    jobs = [(d, s) for s in ("BID", "ASK") for d in days if d.weekday() != 5]
    for attempt in range(3):
        with ThreadPoolExecutor(3) as pool:
            ok = list(pool.map(lambda j: fetch(*j), jobs))
        jobs = [j for j, good in zip(jobs, ok) if not good]
        print(f"mərhələ {attempt + 1}: çatışmayan fayl {len(jobs)}", flush=True)
        if not jobs:
            break
        time.sleep(60)
    if jobs:
        sys.exit("Bütün günlər alınmadı. Yarımçıq məlumatla nəticə verilmir. Yenidən işə salın.")
    for side in ("BID", "ASK"):
        build([d for d in days if d.weekday() != 5], side)


if __name__ == "__main__":
    main()
