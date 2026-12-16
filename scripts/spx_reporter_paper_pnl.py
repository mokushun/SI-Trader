#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
クロージングベル新聞の記者予想に沿って売買した場合の紙上損益。

ルール:
- bias版: bullish=買い / bearish=売り / neutral=ノーポジ
- p_up版: p_up>0.5 買い / p_up<0.5 売り / =0.5 ノーポジ
- 合議: その日に判断がある全記者の平均 p_up で方向決定
- 損益は前日終値->当日終値(close-to-close)。予想は前日引け後に出るため
  前日終値では実際には入れない近似。コスト・スプレッド・税は引かない。
- 終値: FRED SP500 を正とし、未公表分はオプションDB当日最終スナップショットで補完
  (build_weekly.py と同じ定義)。
- 同一記者・同一日に複数ファイルがある場合は _2 でない方を優先。
"""
import csv
import io
import json
import sqlite3
import statistics
import urllib.request
from collections import defaultdict
from pathlib import Path

JUDGMENTS = Path.home() / "workspace/ai-repo/projects/spx-judgment/judgments"
OPTIONS_DB = Path.home() / "spx_data/spx_options.sqlite3"


def reporter(model: str) -> str:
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
        d = json.loads(f.read_text())
        j = d.get("judgment", {})
        if j.get("target_date") and j.get("bias"):
            items.append((reporter(f.stem.split("_close_", 1)[1]),
                          j["target_date"], j["bias"], j.get("p_up")))
    return items


def load_closes():
    closes = {}
    url = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=SP500"
    text = urllib.request.urlopen(url, timeout=30).read().decode()
    for row in csv.reader(io.StringIO(text)):
        if len(row) == 2 and row[1] not in (".", ""):
            try:
                closes[row[0]] = float(row[1])
            except ValueError:
                pass
    con = sqlite3.connect(str(OPTIONS_DB))
    for d, p in con.execute(
            "SELECT substr(data_asof_et,1,10), current_price FROM snapshots "
            "WHERE data_asof_et IN (SELECT MAX(data_asof_et) FROM snapshots "
            "GROUP BY substr(data_asof_et,1,10))"):
        closes.setdefault(d, float(p))
    return closes


def main():
    items = load_judgments()
    closes = load_closes()
    dates = sorted(closes)
    prev = {dates[i]: dates[i - 1] for i in range(1, len(dates))}

    def ret(t):
        if t in closes and t in prev:
            return closes[t] / closes[prev[t]] - 1
        return None

    targets = sorted({t for _, t, _, _ in items if ret(t) is not None})
    unscored = sorted({t for _, t, _, _ in items if ret(t) is None})
    print(f"judgment items {len(items)} scored target days {len(targets)} "
          f"{targets[0]} .. {targets[-1]}")
    print("unscored targets", unscored)
    bh = 1.0
    for t in targets:
        bh *= 1 + ret(t)
    print(f"buy&hold over scored days: {(bh - 1) * 100:+.2f}% "
          f"(SPX {closes[prev[targets[0]]]:.1f} -> {closes[targets[-1]]:.1f})")

    def stats(name, rows):
        rets = [s * ret(t) for t, s in rows if s != 0]
        eq = peak = 1.0
        mdd = 0.0
        for t, s in rows:
            eq *= 1 + s * ret(t)
            peak = max(peak, eq)
            mdd = min(mdd, eq / peak - 1)
        wins = sum(1 for r in rets if r > 0)
        print(f"{name:8s} trades={len(rets):3d} win={wins}/{len(rets)} "
              f"({wins / len(rets) * 100 if rets else 0:.0f}%) "
              f"sum={sum(rets) * 100:+7.2f}% compound={(eq - 1) * 100:+7.2f}% "
              f"maxDD={mdd * 100:.2f}% "
              f"avg/day={statistics.mean(rets) * 100 if rets else 0:+.3f}% "
              f"worst={min(rets) * 100 if rets else 0:+.2f}% "
              f"best={max(rets) * 100 if rets else 0:+.2f}%")

    for rule in ("bias", "p_up"):
        print("\n== rule:", rule)
        by = defaultdict(list)
        for name, t, bias, p in items:
            if ret(t) is None:
                continue
            if rule == "bias":
                s = {"bullish": 1, "bearish": -1, "neutral": 0}[bias]
            else:
                s = 1 if p > 0.5 else (-1 if p < 0.5 else 0)
            by[name].append((t, s))
        for name in ("Muse", "Gemini", "Codex", "Sonnet", "GPT"):
            if name in by:
                stats(name, sorted(by[name]))
        dayp = defaultdict(list)
        for name, t, bias, p in items:
            if ret(t) is not None and p is not None:
                dayp[t].append(p)
        cons = [(t, 1 if statistics.mean(ps) > 0.5
                 else (-1 if statistics.mean(ps) < 0.5 else 0))
                for t, ps in sorted(dayp.items())]
        stats("合議(平均p)", cons)
        if rule == "bias":
            rows = sorted((s * ret(t), t, s) for t, s in by["Muse"] if s != 0)
            print("Muse worst:", [(t, f"{r * 100:+.2f}%", "L" if s > 0 else "S")
                                   for r, t, s in rows[:3]])
            print("Muse best:", [(t, f"{r * 100:+.2f}%", "L" if s > 0 else "S")
                                  for r, t, s in rows[-3:]])


if __name__ == "__main__":
    main()
