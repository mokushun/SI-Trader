#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
記者予想に沿った売買を m1.db の SPX500_USD (OANDA CFD 1分足) で検証。

FRED終値版 (spx_reporter_paper_pnl.py) との違い:
- 実際に近い入り方で測る。予想は対象日ETの前日夕方 (JST朝07:30) に出る。
  入口A: JST 08:00 (判断確定後) / 入口B: ET 09:30 (米国寄り付き)
  出口: 対象日 ET 16:00 (米国引け)
- bid/ask を使うのでスプレッドは損益に含まれる (買い: ask入り->bid出、
  売り: bid入り->ask出)。手数料・スワップ・税は引かない。
- 価格は指定時刻以降30分以内の最初の1分足の open。無ければその日は除外。
- m1.db の収録は 2026-12-11 ET 引けまで (2026-12-16 時点)。
"""
import json
import sqlite3
import statistics
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

JUDGMENTS = Path.home() / "workspace/ai-repo/projects/spx-judgment/judgments"
M1 = Path.home() / "workspace/oanda_json/m1.db"
JST = ZoneInfo("Asia/Tokyo")
ET = ZoneInfo("America/New_York")


def reporter(model):
    m = model.lower()
    for prefix, name in (("claude-sonnet", "Sonnet"), ("gemini", "Gemini"),
                         ("gpt-oss", "GPT"), ("codex", "Codex"), ("muse", "Muse")):
        if m.startswith(prefix):
            return name
    return model


def load_judgments():
    chosen = {}
    for f in sorted(JUDGMENTS.glob("*_close_*.json")):
        model = f.stem.split("_close_", 1)[1]
        key = (f.name[:10], reporter(model))
        prev = chosen.get(key)
        if prev is None or (prev.stem.endswith("_2") and not f.stem.endswith("_2")):
            chosen[key] = f
    items = []
    for f in sorted(chosen.values()):
        j = json.loads(f.read_text()).get("judgment", {})
        if j.get("target_date") and j.get("bias"):
            items.append((reporter(f.stem.split("_close_", 1)[1]),
                          j["target_date"], j["bias"], j.get("p_up")))
    return items


def main():
    items = load_judgments()
    con = sqlite3.connect(f"file:{M1}?mode=ro", uri=True)
    print("m1 SPX500_USD max t:", con.execute(
        "SELECT datetime(MAX(t),'unixepoch') FROM m1 WHERE inst='SPX500_USD'"
    ).fetchone()[0], "UTC")

    def bar(ts):
        # 指定epoch以降30分以内の最初の足 (bo, ao)
        row = con.execute(
            "SELECT t, bo, ao FROM m1 WHERE inst='SPX500_USD' AND t>=? AND t<? "
            "ORDER BY t LIMIT 1", (ts, ts + 1800)).fetchone()
        return row

    def trade_ret(target, sign, entry_kind):
        d = datetime.strptime(target, "%Y-%m-%d").date()
        if entry_kind == "jst0800":
            # 対象日ETのJST朝 = ET前日夕方。JST日付は対象日と同日
            entry_dt = datetime(d.year, d.month, d.day, 8, 0, tzinfo=JST)
        else:  # et0930
            entry_dt = datetime(d.year, d.month, d.day, 9, 30, tzinfo=ET)
        exit_dt = datetime(d.year, d.month, d.day, 16, 0, tzinfo=ET)
        e = bar(int(entry_dt.timestamp()))
        x = bar(int(exit_dt.timestamp()))
        if not e or not x:
            return None
        if sign > 0:   # 買い: ask入り -> bid出
            return x[1] / e[2] - 1
        else:          # 売り: bid入り -> ask出
            return 1 - x[2] / e[1]

    for entry_kind, label in (("jst0800", "入口A JST08:00 -> 出口 ET16:00"),
                              ("et0930", "入口B ET09:30 -> 出口 ET16:00")):
        print(f"\n== {label} (bias版, bid/ask使用)")
        by = defaultdict(list)
        missing = set()
        for name, t, bias, p in items:
            s = {"bullish": 1, "bearish": -1, "neutral": 0}[bias]
            if s == 0:
                by[name].append((t, 0.0))
                continue
            r = trade_ret(t, s, entry_kind)
            if r is None:
                missing.add(t)
                continue
            by[name].append((t, r))
        print("価格が無く除外した対象日:", sorted(missing))
        for name in ("Muse", "Gemini", "Codex", "Sonnet", "GPT"):
            if name not in by:
                continue
            rows = sorted(by[name])
            rets = [r for _, r in rows if r != 0.0]
            eq = peak = 1.0
            mdd = 0.0
            for _, r in rows:
                eq *= 1 + r
                peak = max(peak, eq)
                mdd = min(mdd, eq / peak - 1)
            wins = sum(1 for r in rets if r > 0)
            print(f"{name:8s} trades={len(rets):3d} win={wins}/{len(rets)} "
                  f"({wins/len(rets)*100 if rets else 0:.0f}%) "
                  f"sum={sum(rets)*100:+7.2f}% compound={(eq-1)*100:+7.2f}% "
                  f"maxDD={mdd*100:.2f}% worst={min(rets)*100 if rets else 0:+.2f}% "
                  f"best={max(rets)*100 if rets else 0:+.2f}%")
        # 合議 (平均p_up)
        dayp = defaultdict(list)
        for name, t, bias, p in items:
            if p is not None:
                dayp[t].append(p)
        rows = []
        for t, ps in sorted(dayp.items()):
            avg = statistics.mean(ps)
            s = 1 if avg > 0.5 else (-1 if avg < 0.5 else 0)
            if s == 0:
                rows.append((t, 0.0))
                continue
            r = trade_ret(t, s, entry_kind)
            if r is not None:
                rows.append((t, r))
        rets = [r for _, r in rows if r != 0.0]
        eq = 1.0
        for _, r in rows:
            eq *= 1 + r
        wins = sum(1 for r in rets if r > 0)
        print(f"{'合議(平均p)':8s} trades={len(rets):3d} win={wins}/{len(rets)} "
              f"({wins/len(rets)*100 if rets else 0:.0f}%) "
              f"sum={sum(rets)*100:+7.2f}% compound={(eq-1)*100:+7.2f}%")


if __name__ == "__main__":
    main()
