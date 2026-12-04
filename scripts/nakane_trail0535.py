#!/usr/bin/env python3
"""Nakane long: arm a trailing stop at 05:35 instead of a fixed exit?

User idea (2026-12-04): 09:55-out and 05:35-out are roughly equivalent, so
what about starting a trailing stop at 05:35 -- keep riding if price keeps
rising toward the fixing, get stopped on a pullback?

Prior trailing verifications (2026-10-30) covered two different variants:
(a) profit-triggered trailing during the hold (arm at +60pip, distance 10),
(b) trailing armed at 09:54 instead of the 09:55 fixed exit. Both lost to
the fixed exit. Arming at 05:35 by time has NOT been tested before.

Definitions (executable prices, 1 pip = 0.01, price only, no swap):
- Population: JST entry dates Tue-Fri, 2015-01-01 .. 2026-11-27 (m1.db).
  Tue/Wed/Fri (TWF) are the main scope; Thursday reported separately
  (its live rule is the fixed 05:35 exit).
- Entry: 00:00 JST ask-open.
- A: fixed exit 09:55 bid-open.  B: fixed exit 05:35 bid-open.
- Trail_d: at the 05:35 bar, arm a trailing stop. Initial running max =
  bid-open of the 05:35 bar. From 05:35 on, running max tracks bid-high;
  stop = running max - d pip; if a bar's bid-low <= stop, exit at the stop
  price. If never stopped, exit at the 09:55 bid-open (= A).
  Distances d = 5 / 10 / 15 / 20 pip.
- Intrabar order bracketed as in the 2026-10-30 studies:
  P (pessimistic): check stop against max from prior bars, then update max.
  O (optimistic): update max with this bar's high, then check.
- Missing bars (feed break ~06:00-07:00 JST) are skipped: no max update,
  no stop check on missing minutes (M1 approximation, same as before).

Source: ~/workspace/oanda_json/m1.db (t = epoch sec UTC).
"""
import sqlite3, math, os
from datetime import datetime, timedelta, timezone

JST = timezone(timedelta(hours=9))
DB = os.environ.get("M1_DB_PATH", os.path.expanduser("~/workspace/oanda_json/m1.db"))
PAIRS = ["USD_JPY", "EUR_JPY", "GBP_JPY", "AUD_JPY", "CHF_JPY"]
PIP = 0.01
DISTS = [5, 10, 15, 20]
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
        return f"  {label:40s} n=0"
    return f"  {label:40s} n={s[0]:4d} mean={s[1]:+7.2f}pip PF={s[2]:.3f} t={s[3]:+.2f}"


def main():
    con = sqlite3.connect(DB)
    cur = con.cursor()
    start = datetime(2015, 1, 1, tzinfo=JST).date()
    end = datetime(2026, 11, 27, tzinfo=JST).date()
    days = []
    d = start
    while d <= end:
        if d.weekday() in (1, 2, 3, 4):
            days.append(d)
        d += timedelta(days=1)
    # minutes needed: 00:00 entry + every minute 05:35..09:55
    minutes = [(0, 0)] + [(h, m) for h in range(5, 10) for m in range(60)
                           if (h, m) >= (5, 35) and (h, m) <= (9, 55)]
    ts_needed = set()
    for d in days:
        for hh, mm in minutes:
            ts_needed.add(epoch_jst(d, hh, mm))
    ts_list = sorted(ts_needed)
    print(f"Entry days (Tue-Fri): {len(days)}  bars needed/day: {len(minutes)}")

    for pair in PAIRS:
        rows = {}
        for i in range(0, len(ts_list), 20000):
            chunk = ts_list[i:i + 20000]
            q = f"SELECT t, bo, bh, bl, ao FROM m1 WHERE inst=? AND t IN ({','.join('?' * len(chunk))})"
            for t, bo, bh, bl, ao in cur.execute(q, [pair] + chunk):
                rows[t] = (bo, bh, bl, ao)
        groups = {}

        def bucket(scope, era):
            key = (scope, era)
            if key not in groups:
                groups[key] = {"A": [], "B": [],
                               "T": {(dist, v): [] for dist in DISTS for v in ("P", "O")},
                               "stoprate": {(dist, v): 0 for dist in DISTS for v in ("P", "O")}}
            return groups[key]

        for d in days:
            t0, t1, t2 = epoch_jst(d, 0, 0), epoch_jst(d, 5, 35), epoch_jst(d, 9, 55)
            if t0 not in rows or t1 not in rows or t2 not in rows:
                continue
            entry = rows[t0][3]
            A = (rows[t2][0] - entry) / PIP
            B = (rows[t1][0] - entry) / PIP
            # build the minute path 05:35..09:55
            path = []
            tt = t1
            while tt <= t2:
                if tt in rows:
                    path.append(rows[tt])
                else:
                    path.append(None)
                tt += 60
            trails = {}
            stopped = {}
            for dist in DISTS:
                for v in ("P", "O"):
                    max_bid = rows[t1][0]
                    out = None
                    for bar in path:
                        if bar is None:
                            continue
                        bo, bh, bl, ao = bar
                        if v == "P":
                            stop = max_bid - dist * PIP
                            if bl <= stop:
                                out = (stop - entry) / PIP
                                break
                            max_bid = max(max_bid, bh)
                        else:
                            max_bid = max(max_bid, bh)
                            stop = max_bid - dist * PIP
                            if bl <= stop:
                                out = (stop - entry) / PIP
                                break
                    stopped[(dist, v)] = out is not None
                    trails[(dist, v)] = out if out is not None else A
            scopes = ["THU"] if d.weekday() == 3 else ["TWF"]
            if d.day % 5 == 0:
                scopes.append("GOTOBI_ALL")
            for scope in scopes:
                for era in (["FULL", "POST"] if d >= POST else ["FULL"]):
                    g = bucket(scope, era)
                    g["A"].append(A)
                    g["B"].append(B)
                    for k, val in trails.items():
                        g["T"][k].append(val)
                        if stopped[k]:
                            g["stoprate"][k] += 1
        print(f"\n===== {pair} =====")
        for scope in ["TWF", "THU", "GOTOBI_ALL"]:
            for era in ["FULL", "POST"]:
                key = (scope, era)
                if key not in groups or not groups[key]["A"]:
                    continue
                g = groups[key]
                print(f"-- {scope} {era} --")
                print(fmt("A fixed 09:55", g["A"]))
                print(fmt("B fixed 05:35", g["B"]))
                for dist in DISTS:
                    for v in ("P", "O"):
                        tv = g["T"][(dist, v)]
                        rate = 100.0 * g["stoprate"][(dist, v)] / len(tv)
                        print(fmt(f"Trail{dist} {v} (stopped {rate:.0f}%)", tv))
                        print(fmt(f"  Trail{dist} {v} - A", [a - b for a, b in zip(tv, g["A"])]))
                        print(fmt(f"  Trail{dist} {v} - B", [a - b for a, b in zip(tv, g["B"])]))
    con.close()


if __name__ == "__main__":
    main()
