"""
Supplementary tables for London Fix manga vol.01 (numbers-v2).
Extends london_fix_manga_audit.py with the two tables numbers-v1 lacked:
  (1) post30 (T->T+30) mid and exact long exec (buy at ask(T), sell at bid(T+30))
  (2) big-day (|pre30| top quartile) fade gross (mid), per pair
Same definitions/window as the audit: 16:00 Europe/London, bar-open prices,
2020-10-01..2026-10-28 (EUR_USD from 2020-01-01), Mon-Fri.
"""
import sqlite3, os
from math import sqrt
from datetime import date, timedelta
from zoneinfo import ZoneInfo
import statistics as st

DB = os.path.expanduser("~/workspace/oanda_json/m1.db")
LON = ZoneInfo("Europe/London")
PAIRS = {"GBP_USD": 10000.0, "EUR_USD": 10000.0, "USD_JPY": 100.0,
         "EUR_GBP": 10000.0, "GBP_JPY": 100.0, "AUD_USD": 10000.0, "USD_CHF": 10000.0}
START, END = date(2020, 10, 1), date(2026, 10, 28)
START_EUR = date(2020, 1, 1)

def stats(v):
    v = [x for x in v if x is not None]
    if len(v) < 3: return (len(v), float('nan'), float('nan'))
    m = st.mean(v); sd = st.stdev(v)
    return (len(v), m, m/(sd/sqrt(len(v))) if sd > 0 else float('nan'))

def fmt(name, v):
    n, m, t = stats(v)
    print(f"  {name:<30} n={n:>5} mean={m:+7.2f} t={t:+.2f}")

def fix_epoch(d):
    import datetime
    return int(datetime.datetime(d.year, d.month, d.day, 16, 0, tzinfo=LON).timestamp())

con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
for inst, pip in PAIRS.items():
    start = START_EUR if inst == "EUR_USD" else START
    t0 = fix_epoch(start) - 3*3600; t1 = fix_epoch(END) + 3*3600
    rows = con.execute("SELECT t,bo,ao FROM m1 WHERE inst=? AND t>=? AND t<=? ORDER BY t", (inst, t0, t1)).fetchall()
    price = {int(t): (bo, ao) for t, bo, ao in rows}
    dates = []
    d = start
    while d <= END:
        if d.weekday() <= 4: dates.append(d)
        d += timedelta(days=1)
    recs = []
    for d in dates:
        T = fix_epoch(d)
        p_m30, p_0, p_p30, p_m5 = price.get(T-1800), price.get(T), price.get(T+1800), price.get(T-300)
        if None in (p_m30, p_0, p_p30, p_m5): continue  # same sample as the audit script
        mid = lambda p: (p[0]+p[1])/2
        pre_mid = (mid(p_0)-mid(p_m30))*pip
        post_mid = (mid(p_p30)-mid(p_0))*pip
        post_long_exec = (p_p30[0]-p_0[1])*pip  # buy ask(T), sell bid(T+30)
        sgn = 1 if pre_mid > 0 else -1 if pre_mid < 0 else 0
        fade_gross = -sgn * post_mid
        recs.append((pre_mid, post_mid, post_long_exec, fade_gross))
    thr = sorted(abs(r[0]) for r in recs)[int(len(recs)*0.75)]
    big = [r for r in recs if abs(r[0]) >= thr]
    print(f"\n=== {inst} (window {start}..{END}, big thr={thr:.1f}pip) ===")
    fmt("post30 mid", [r[1] for r in recs])
    fmt("post30 long exec exact", [r[2] for r in recs])
    fmt("FADE30 big mid gross", [r[3] for r in big])
con.close()
print("\nTABLES DONE")
