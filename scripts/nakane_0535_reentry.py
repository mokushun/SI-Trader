#!/usr/bin/env python3
"""Nakane long: take profit at 05:35, re-enter on a big drop by 07:00?

User idea (2026-12-04): the average nakane path peaks around 05:35 JST
(see 2026-10-28_usdjpy-nakane-path). Instead of holding 00:00 -> 09:55,
exit once at 05:35, and if price drops sharply between 05:35 and 07:00,
re-enter long and hold to the usual 09:55 exit. Is that better?

Definitions (executable prices, 1 pip = 0.01):
- Population: JST entry dates Tue-Fri, 2015-01-01 .. 2026-11-27 (m1.db max).
  Tue/Wed/Fri are the live 09:55-exit days; Thursday (live exit 05:35) is
  reported separately.
- A (baseline hold):   buy 00:00 ask-open, sell 09:55 bid-open.
- B (05:35 exit only): buy 00:00 ask-open, sell 05:35 bid-open.
- C_X (exit + re-entry): B, plus if triggered a second leg
  buy trigger-bar ask-open, sell 09:55 bid-open. The second round trip's
  spread is therefore charged (ask in / bid out per leg).
- Trigger (primary, "from-exit"): first bar in 05:36..07:00 JST whose
  bid-open <= bid-open(05:35) - X pip.
- Trigger (variant, "from-peak"): first bar in 05:36..07:00 whose bid-open
  <= running max bid-open since 05:35 - X pip.
- Swap excluded (price only). Note: A and a triggered C both hold a
  position across the 07:00 JST rollover (1-day swap on Tue/Wed/Fri);
  an untriggered C does not, so price-only C-vs-A overstates C by
  roughly one day's swap on untriggered days (USD_JPY long ~ +0.88 pip).
- Known data caveat: the OANDA feed has a daily break around 06:00-07:00
  JST (see path findings); window bars are often missing. Trigger scans
  use only bars that exist; coverage is reported.

Source: ~/workspace/oanda_json/m1.db (t = epoch sec UTC).
"""
import sqlite3, math, os
from datetime import datetime, timedelta, timezone

JST = timezone(timedelta(hours=9))
DB = os.environ.get("M1_DB_PATH", os.path.expanduser("~/workspace/oanda_json/m1.db"))
PAIRS = ["USD_JPY", "EUR_JPY", "GBP_JPY", "AUD_JPY", "CHF_JPY"]
PIP = 0.01
THRESH_MAIN = [3, 5, 8, 10, 15, 20]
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
        return f"  {label:44s} n=0"
    return f"  {label:44s} n={s[0]:4d} mean={s[1]:+7.2f}pip PF={s[2]:.3f} t={s[3]:+.2f}"


def main():
    con = sqlite3.connect(DB)
    cur = con.cursor()
    start = datetime(2015, 1, 1, tzinfo=JST).date()
    end = datetime(2026, 11, 27, tzinfo=JST).date()
    days = []
    d = start
    while d <= end:
        if d.weekday() in (1, 2, 3, 4):  # Tue-Fri
            days.append(d)
        d += timedelta(days=1)
    # timestamps needed per day: 00:00, 05:35, 09:55 + window 05:36..07:00
    win_offsets = [(5, m) for m in range(36, 60)] + [(6, m) for m in range(0, 60)] + [(7, 0)]
    ts_needed = set()
    for d in days:
        ts_needed.add(epoch_jst(d, 0, 0))
        ts_needed.add(epoch_jst(d, 5, 35))
        ts_needed.add(epoch_jst(d, 9, 55))
        for hh, mm in win_offsets:
            ts_needed.add(epoch_jst(d, hh, mm))
    ts_list = sorted(ts_needed)
    print(f"Entry days (Tue-Fri): {len(days)}  bars needed/day: {3 + len(win_offsets)}")

    for pair in PAIRS:
        rows = {}
        # chunk the IN list to stay well under sqlite parameter limits
        for i in range(0, len(ts_list), 20000):
            chunk = ts_list[i:i + 20000]
            q = f"SELECT t, bo, ao FROM m1 WHERE inst=? AND t IN ({','.join('?' * len(chunk))})"
            for t, bo, ao in cur.execute(q, [pair] + chunk):
                rows[t] = (bo, ao)
        detailed = (pair == "USD_JPY")
        thresholds = THRESH_MAIN if detailed else [5, 10]
        # collectors: key -> list of daily values
        groups = {}   # (scope, era) -> dict with A, B, C lists, legs, triggers
        seg_long = {} # (scope, era) -> standalone 05:35 ask -> 09:55 bid
        drops = {}    # (scope, era) -> min window drop from 05:35 bid (pip, <=0 side)
        coverage = []

        def bucket(scope, era):
            key = (scope, era)
            if key not in groups:
                groups[key] = {"A": [], "B": [], "C": {x: [] for x in thresholds},
                               "Cv": {x: [] for x in ([5, 10] if detailed else [])},
                               "leg": {x: [] for x in thresholds},
                               "trig": {x: 0 for x in thresholds}}
                seg_long[key] = []
                drops[key] = []
            return groups[key]

        for d in days:
            t0, t1, t2 = epoch_jst(d, 0, 0), epoch_jst(d, 5, 35), epoch_jst(d, 9, 55)
            if t0 not in rows or t1 not in rows or t2 not in rows:
                continue
            ask_in = rows[t0][1]
            bid_0535, ask_0535 = rows[t1]
            bid_0955 = rows[t2][0]
            A = (bid_0955 - ask_in) / PIP
            B = (bid_0535 - ask_in) / PIP
            win = []
            for hh, mm in win_offsets:
                tt = epoch_jst(d, hh, mm)
                if tt in rows:
                    win.append((tt, rows[tt][0], rows[tt][1]))  # (t, bid, ask)
            coverage.append(len(win))
            # triggers
            trig_at = {}
            for x in thresholds:
                hit = None
                for tt, bo, ao in win:
                    if bo <= bid_0535 - x * PIP:
                        hit = ao
                        break
                trig_at[x] = hit
            trig_v = {}
            if detailed:
                for x in (5, 10):
                    hit = None
                    runmax = bid_0535
                    for tt, bo, ao in win:
                        runmax = max(runmax, bo)
                        if bo <= runmax - x * PIP:
                            hit = ao
                            break
                    trig_v[x] = hit
            min_drop = (min((bo for _, bo, _ in win), default=bid_0535) - bid_0535) / PIP
            scopes = ["THU"] if d.weekday() == 3 else ["TWF"]
            eras = ["FULL", "POST"] if d >= POST else ["FULL"]
            if d.day % 5 == 0:
                scopes.append("GOTOBI_ALL")
            for scope in scopes:
                for era in eras:
                    if era == "POST" and d < POST:
                        continue
                    g = bucket(scope, era)
                    g["A"].append(A)
                    g["B"].append(B)
                    seg_long[(scope, era)].append((bid_0955 - ask_0535) / PIP)
                    drops[(scope, era)].append(min_drop)
                    for x in thresholds:
                        if trig_at[x] is not None:
                            leg = (bid_0955 - trig_at[x]) / PIP
                            g["C"][x].append(B + leg)
                            g["leg"][x].append(leg)
                            g["trig"][x] += 1
                        else:
                            g["C"][x].append(B)
                    for x, hit_ask in trig_v.items():
                        if hit_ask is not None:
                            g["Cv"][x].append(B + (bid_0955 - hit_ask) / PIP)
                        else:
                            g["Cv"][x].append(B)
        print(f"\n===== {pair} =====")
        if coverage:
            full = sum(1 for c in coverage if c == len(win_offsets))
            print(f"  window coverage 05:36-07:00: mean bars {sum(coverage)/len(coverage):.1f}/{len(win_offsets)}, "
                  f"full-coverage days {full}/{len(coverage)}")
        for scope in ["TWF", "THU", "GOTOBI_ALL"]:
            for era in (["FULL", "POST"] if scope != "GOTOBI_ALL" else ["FULL", "POST"]):
                key = (scope, era)
                if key not in groups:
                    continue
                g = groups[key]
                if not g["A"]:
                    continue
                print(f"-- {scope} {era} --")
                print(fmt("A hold 00:00->09:55", g["A"]))
                print(fmt("B exit 05:35 only", g["B"]))
                print(fmt("standalone long 05:35ask->09:55bid", seg_long[key]))
                dl = sorted(drops[key])
                if dl:
                    med = dl[len(dl) // 2]
                    shares = {x: 100.0 * sum(1 for v in dl if v <= -x) / len(dl) for x in (5, 10, 15, 20)}
                    print(f"  max drop from 05:35 bid by 07:00: median {med:+.1f}pip, "
                          + " ".join(f"<=-{x}: {shares[x]:.1f}%" for x in (5, 10, 15, 20)))
                for x in thresholds:
                    diff = [c - a for c, a in zip(g["C"][x], g["A"])]
                    diffb = [c - b for c, b in zip(g["C"][x], g["B"])]
                    rate = 100.0 * g["trig"][x] / len(g["A"])
                    print(fmt(f"C{x} exit+re-enter (trig {rate:.1f}%)", g["C"][x]))
                    print(fmt(f"  C{x} - A", diff))
                    print(fmt(f"  C{x} - B (= re-entry leg effect)", diffb))
                    if g["leg"][x]:
                        print(fmt(f"  re-entry leg alone (triggered days)", g["leg"][x]))
                for x in ([5, 10] if detailed else []):
                    diff = [c - a for c, a in zip(g["Cv"][x], g["A"])]
                    print(fmt(f"Cv{x} from-peak variant", g["Cv"][x]))
                    print(fmt(f"  Cv{x} - A", diff))
    con.close()


if __name__ == "__main__":
    main()
