#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
記者予想の紙上損益に「基準」を足した再検証 (2026-12-16, Claude指示書
handoff/2026-12-16_muse_spx-reporter-baseline-task.md による)。

定義は spx_reporter_paper_pnl_m1.py と同じ:
bias版のみ、入口A=JST08:00 / 入口B=ET09:30、出口=対象日ET16:00、bid/ask、
価格は指定時刻以降30分以内の最初の1分足open、価格が無い日は除外。

追加する基準 (記者ごとに、その記者が実際にポジションを持った日だけで計算):
- 常に買い / 常に売り / 前日と同じ方向 (前の取引日の入口->出口の騰落の向き)
- 並べ替え検定: 買い・売り・ノーポジの数を保って方向をランダムに割り当て直し
  10,000回 (種固定)。実際の複利成績が分布の上から何%か。
- 売り・買いの内訳、実際の成績 - 常に売りの成績
- 勝率の Wilson 区間 (95%)。基準勝率は常に売りの勝率 (=下落日の割合)
- スプレッド影響: bid/ask版と中値(mid)版の複利、1ポジション平均の負担

事後計算であり前方記録ではない。m1.db は読み取り専用。
"""
import json
import math
import random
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
SEED = 20261216
N_PERM = 10000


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


def wilson(wins, n, z=1.96):
    if n == 0:
        return (0.0, 0.0)
    p = wins / n
    den = 1 + z * z / n
    center = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return (max(0.0, center - half), min(1.0, center + half))


def compound(rets):
    eq = 1.0
    for r in rets:
        eq *= 1 + r
    return eq - 1


def main():
    items = load_judgments()
    con = sqlite3.connect(f"file:{M1}?mode=ro", uri=True)

    def bar(ts):
        return con.execute(
            "SELECT t, bo, ao FROM m1 WHERE inst='SPX500_USD' AND t>=? AND t<? "
            "ORDER BY t LIMIT 1", (ts, ts + 1800)).fetchone()

    def prices(target, entry_kind):
        d = datetime.strptime(target, "%Y-%m-%d").date()
        if entry_kind == "jst0800":
            entry_dt = datetime(d.year, d.month, d.day, 8, 0, tzinfo=JST)
        else:
            entry_dt = datetime(d.year, d.month, d.day, 9, 30, tzinfo=ET)
        exit_dt = datetime(d.year, d.month, d.day, 16, 0, tzinfo=ET)
        e = bar(int(entry_dt.timestamp()))
        x = bar(int(exit_dt.timestamp()))
        if not e or not x:
            return None
        return e, x  # (t, bid_open, ask_open)

    def ret_of(pr, sign, mid=False):
        e, x = pr
        if mid:
            em, xm = (e[1] + e[2]) / 2, (x[1] + x[2]) / 2
            return sign * (xm / em - 1)
        if sign > 0:
            return x[1] / e[2] - 1
        if sign < 0:
            return 1 - x[2] / e[1]
        return 0.0

    def prev_day_sign(target, entry_kind):
        # 前の取引日 (最大4日遡る) の入口->出口の中値騰落の向き
        d = datetime.strptime(target, "%Y-%m-%d").date()
        for k in range(1, 5):
            pd = (d - timedelta(days=k)).isoformat()
            pr = prices(pd, entry_kind)
            if pr:
                r = ret_of(pr, 1, mid=True)
                return 1 if r > 0 else (-1 if r < 0 else 0)
        return 0

    # 記者ごとの (対象日, 符号) 。合議は平均p_up
    signs_by = defaultdict(list)
    for name, t, bias, p in items:
        signs_by[name].append((t, {"bullish": 1, "bearish": -1, "neutral": 0}[bias]))
    dayp = defaultdict(list)
    for name, t, bias, p in items:
        if p is not None:
            dayp[t].append(p)
    for t, ps in sorted(dayp.items()):
        avg = statistics.mean(ps)
        signs_by["合議"].append((t, 1 if avg > 0.5 else (-1 if avg < 0.5 else 0)))

    rng = random.Random(SEED)
    for entry_kind, label in (("jst0800", "入口A JST08:00"), ("et0930", "入口B ET09:30")):
        print(f"\n===== {label} -> 出口 ET16:00 =====")
        for name in ("Muse", "Gemini", "Codex", "Sonnet", "GPT", "合議"):
            rows = []  # (target, sign, prices)
            missing = []
            for t, s in sorted(signs_by[name]):
                pr = prices(t, entry_kind)
                if pr is None:
                    missing.append(t)
                    continue
                rows.append((t, s, pr))
            traded = [(t, s, pr) for t, s, pr in rows if s != 0]
            actual = compound([ret_of(pr, s) for _, s, pr in rows])
            always_long = compound([ret_of(pr, 1) for _, _, pr in traded])
            always_short = compound([ret_of(pr, -1) for _, _, pr in traded])
            prev_rows = [(t, prev_day_sign(t, entry_kind), pr) for t, _, pr in traded]
            prev_rows = [(t, s, pr) for t, s, pr in prev_rows if s != 0]
            prev_same = compound([ret_of(pr, s) for _, s, pr in prev_rows])
            # 並べ替え検定 (ノーポジ含む全日で符号をシャッフル)
            signs = [s for _, s, _ in rows]
            prs = [pr for _, _, pr in rows]
            ge = 0
            for _ in range(N_PERM):
                rng.shuffle(signs)
                if compound([ret_of(pr, s) for pr, s in zip(prs, signs)]) >= actual:
                    ge += 1
            pct = ge / N_PERM * 100
            # 内訳
            longs = [ret_of(pr, 1) for _, s, pr in traded if s > 0]
            shorts = [ret_of(pr, -1) for _, s, pr in traded if s < 0]
            rets = [ret_of(pr, s) for _, s, pr in traded]
            wins = sum(1 for r in rets if r > 0)
            lo, hi = wilson(wins, len(rets))
            short_wins = sum(1 for _, _, pr in traded if ret_of(pr, -1) > 0)
            slo, shi = wilson(short_wins, len(traded))
            mid_actual = compound([ret_of(pr, s, mid=True) for _, s, pr in rows])
            spread_cost = statistics.mean(
                [ret_of(pr, s, mid=True) - ret_of(pr, s) for _, s, pr in traded])
            print(f"\n{name}: 対象{len(rows)}日 取引{len(traded)}回 "
                  f"(買{len(longs)}/売{len(shorts)}/ノーポジ{len(rows)-len(traded)}) "
                  f"除外{sorted(set(missing))}")
            print(f"  記者 {actual*100:+.2f}% | 常に買い {always_long*100:+.2f}% | "
                  f"常に売り {always_short*100:+.2f}% | 前日同方向 {prev_same*100:+.2f}% "
                  f"({len(prev_rows)}回)")
            print(f"  記者-常に売り {(actual-always_short)*100:+.2f}pt | "
                  f"並べ替え: 上位 {pct:.1f}% ({ge}/{N_PERM}回が実際以上)")
            print(f"  内訳 買い: {len(longs)}回 平均{statistics.mean(longs)*100 if longs else 0:+.3f}% "
                  f"勝率{sum(1 for r in longs if r>0)}/{len(longs)} | "
                  f"売り: {len(shorts)}回 平均{statistics.mean(shorts)*100 if shorts else 0:+.3f}% "
                  f"勝率{sum(1 for r in shorts if r>0)}/{len(shorts)}")
            print(f"  勝率 {wins}/{len(rets)}={wins/len(rets)*100:.0f}% "
                  f"Wilson95% [{lo*100:.0f}%, {hi*100:.0f}%] | "
                  f"基準(常に売り)勝率 {short_wins}/{len(traded)}={short_wins/len(traded)*100:.0f}% "
                  f"[{slo*100:.0f}%, {shi*100:.0f}%]")
            print(f"  スプレッド: mid版 {mid_actual*100:+.2f}% vs bid/ask版 {actual*100:+.2f}% "
                  f"(1ポジション平均負担 {spread_cost*100:.3f}%)")


if __name__ == "__main__":
    main()
