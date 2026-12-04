#!/usr/bin/env python3
"""Nakane: enter at the 08:54 valley, exit at the 09:55 fixing?

The average path (2026-10-28) bottoms at 08:54 JST and rises into 09:55.
Question (user, 2026-12-04): can't we just buy at the valley?
Prior check (2026-11-03, morning-path-eras) tested 08:00 / 09:00 entries
and both lost on executable prices; this measures the exact 08:54 minute.

Definitions:
- Population: JST Tue/Wed/Fri (Thu excluded, as in the path studies),
  2015-01-01 .. 2026-11-27, m1.db.
- Entry 08:54 ask-open, exit 09:55 bid-open (executable). Mid version also
  shown: mid-open at both ends (gross rise before spread).
- Eras: FULL / PRE (<2020-10) / POST (>=2020-10). Gotobi split for USD_JPY.
"""
import sqlite3, math, os
from datetime import datetime, timedelta, timezone

JST = timezone(timedelta(hours=9))
DB = os.environ.get("M1_DB_PATH", os.path.expanduser("~/workspace/oanda_json/m1.db"))
PAIRS = ["USD_JPY", "EUR_JPY", "GBP_JPY", "AUD_JPY", "CHF_JPY"]
PIP = 0.01
POST = datetime(2020, 10, 1, tzinfo=JST).date()


def epoch_jst(d, hh, mm):
    return int(datetime(d.year, d.month, d.day, hh, mm, tzinfo=JST).timestamp())


def stats(vals):
    n = len(vals)
    if n == 0:
        return None
    mean = sum(vals) / n
    pos = sum(v for v in vals if v > 0)
    neg = -sum(v for v in vals if v < 0)
    pf = (pos / neg) if neg > 0 else float("inf")
    if n > 1:
        var = sum((v - mean) ** 2 for v in vals) / (n - 1)
        sd = math.sqrt(var)
        t = mean / (sd / math.sqrt(n)) if sd > 0 else 0.0
    else:
        t = 0.0
    return n, mean, pf, t


def fmt(label, vals):
    s = stats(vals)
    if not s:
        return f"  {label:36s} n=0"
    return f"  {label:36s} n={s[0]:4d} mean={s[1]:+7.2f}pip PF={s[2]:.3f} t={s[3]:+.2f}"


def main():
    con = sqlite3.connect(DB)
    cur = con.cursor()
    start = datetime(2015, 1, 1, tzinfo=JST).date()
    end = datetime(2026, 11, 27, tzinfo=JST).date()
    days = []
    d = start
    while d <= end:
        if d.weekday() in (1, 2, 4):  # Tue/Wed/Fri
            days.append(d)
        d += timedelta(days=1)
    ts_list = sorted({epoch_jst(d, 8, 54) for d in days} | {epoch_jst(d, 9, 55) for d in days})
    for pair in PAIRS:
        rows = {}
        for i in range(0, len(ts_list), 20000):
            chunk = ts_list[i:i + 20000]
            q = f"SELECT t, bo, ao FROM m1 WHERE inst=? AND t IN ({','.join('?' * len(chunk))})"
            for t, bo, ao in cur.execute(q, [pair] + chunk):
                rows[t] = (bo, ao)
        buckets = {"FULL": ([], []), "PRE": ([], []), "POST": ([], [])}
        gotobi = {"PRE": [], "POST": []}
        for d in days:
            t1, t2 = epoch_jst(d, 8, 54), epoch_jst(d, 9, 55)
            if t1 not in rows or t2 not in rows:
                continue
            bo1, ao1 = rows[t1]
            bo2, ao2 = rows[t2]
            exe = (bo2 - ao1) / PIP
            mid = (((bo2 + ao2) / 2) - ((bo1 + ao1) / 2)) / PIP
            era = "POST" if d >= POST else "PRE"
            buckets["FULL"][0].append(exe); buckets["FULL"][1].append(mid)
            buckets[era][0].append(exe); buckets[era][1].append(mid)
            if pair == "USD_JPY" and d.day % 5 == 0:
                gotobi[era].append(exe)
        print(f"\n===== {pair} =====")
        for era in ["FULL", "PRE", "POST"]:
            print(fmt(f"{era} exec 08:54ask->09:55bid", buckets[era][0]))
            print(fmt(f"{era} mid  08:54->09:55", buckets[era][1]))
        if pair == "USD_JPY":
            for era in ["PRE", "POST"]:
                print(fmt(f"GOTOBI {era} exec", gotobi[era]))
    con.close()


if __name__ == "__main__":
    main()
