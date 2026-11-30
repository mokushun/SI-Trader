"""
London Fix (WM/Reuters 16:00 London) 条件付き3パターン分類

問い（ユーザー発案 2026-11-30）: T を境に値動きのパターンが変わると仮定すると、
事前ウィンドウが下落（または上昇）した日の事後は
  ・継続（同じ方向へさらに動く）
  ・反転（逆方向へ動く）
  ・横（ほとんど動かない）
の3パターンのどれかになるはず。その頻度と大きさはウィンドウ長で変わるか。

既存検証との関係:
- 第1パスは fade/follow の「平均」で継続 vs 反転を見たが、頻度の3分類はしていない。
- 無条件ドリフトは ±120分まで測定済みでほぼ0（本スクリプトの対象外）。
- 本スクリプトは条件付き分類を pre/post とも 30/60/120 分に広げて新規に測る。

定義（実行前に固定。2026-11-30 ユーザー承認）:
- データ: m1.db 読み取り専用。主要7ペア。
- 期間: ロンドン日付 2020-10-01..2026-10-28（月〜金）。EUR_USD のみ 2020-01-01 開始。
  （漫画監査 london_fix_manga_audit.py と同じ公称ウィンドウ）
- T = 16:00 Europe/London。価格は指定時刻の足の始値 mid=(bo+ao)/2。pip は従来どおり。
- 必要足: T-120,-60,-30,0,+30,+60,+120 の7点すべてが揃う日だけを使う
  （全コンボで同一の日集合にするため）。
- preW = mid(T)-mid(T-W)、postW = mid(T+W)-mid(T)（pip）。
- 分類: pre の符号で「下落日 (pre<0)」「上昇日 (pre>0)」に分ける（pre==0 は除外し件数を報告）。
  post は |post| < 1.0pip を「横」、同符号を「継続」、逆符号を「反転」とする。
  横の境界 1pip は主要ペアのスプレッド中央値（約1.5pip）未満＝経済的にほぼ無動という置き方。
- 注意: post を長くするとランダムウォークの分散で |post| が機械的に育ち、
  「横」の割合は下がるのが算術的な当然。ウィンドウ間の比較は割合だけでなく
  aligned mean（sign(pre)×post。正＝継続方向の平均）でも見る。
- 価格のみ。スワップ・手数料なし。exec ではなく mid の分類（コストの話は既存結果が担当）。
"""

import os
import sqlite3
from datetime import date, timedelta
from zoneinfo import ZoneInfo

DB = os.environ.get("M1_DB_PATH", os.path.expanduser("~/workspace/oanda_json/m1.db"))
LON = ZoneInfo("Europe/London")
PAIRS = {
    "GBP_USD": 10000.0,
    "EUR_USD": 10000.0,
    "USD_JPY": 100.0,
    "EUR_GBP": 10000.0,
    "GBP_JPY": 100.0,
    "AUD_USD": 10000.0,
    "USD_CHF": 10000.0,
}
START, END = date(2020, 10, 1), date(2026, 10, 28)
START_EUR = date(2020, 1, 1)
OFFSETS = [-120, -60, -30, 0, 30, 60, 120]
PRE_WS = [30, 60, 120]
POST_WS = [30, 60, 120]
FLAT = 1.0  # pip


def fix_epoch(d):
    import datetime
    return int(datetime.datetime(d.year, d.month, d.day, 16, 0, tzinfo=LON).timestamp())


def classify(pre, post):
    if abs(post) < FLAT:
        return "flat"
    return "cont" if (post > 0) == (pre > 0) else "rev"


def group_stats(rows):
    """rows: list of (pre, post). returns dict of counts/shares/means."""
    n = len(rows)
    if n == 0:
        return None
    cats = {"cont": [], "rev": [], "flat": []}
    for pre, post in rows:
        cats[classify(pre, post)].append(post)
    aligned = [post if pre > 0 else -post for pre, post in rows]
    return {
        "n": n,
        "cont": len(cats["cont"]), "rev": len(cats["rev"]), "flat": len(cats["flat"]),
        "mean_post": sum(p for _, p in rows) / n,
        "mean_aligned": sum(aligned) / n,
        "mean_abs": sum(abs(p) for _, p in rows) / n,
    }


def fmt_group(label, st):
    if st is None:
        print(f"    {label}: n=0")
        return
    n = st["n"]
    print(f"    {label}: n={n:>5}  継続 {st['cont']:>5} ({st['cont']/n*100:4.1f}%)  "
          f"反転 {st['rev']:>5} ({st['rev']/n*100:4.1f}%)  横 {st['flat']:>5} ({st['flat']/n*100:4.1f}%)  "
          f"post平均 {st['mean_post']:+6.2f}pip  aligned平均 {st['mean_aligned']:+6.2f}pip  |post|平均 {st['mean_abs']:5.2f}pip")


def main():
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    pooled = {}  # (preW, postW, group) -> list of (pre, post) across pairs (pair-days)
    for inst, pip in PAIRS.items():
        start = START_EUR if inst == "EUR_USD" else START
        t0 = fix_epoch(start) - 3 * 3600
        t1 = fix_epoch(END) + 3 * 3600
        rows = con.execute(
            "SELECT t,bo,ao FROM m1 WHERE inst=? AND t>=? AND t<=? ORDER BY t",
            (inst, t0, t1)).fetchall()
        price = {int(t): (bo + ao) / 2 for t, bo, ao in rows}
        dates = []
        d = start
        while d <= END:
            if d.weekday() <= 4:
                dates.append(d)
            d += timedelta(days=1)
        recs = []  # (pre30, pre60, pre120, post30, post60, post120)
        zero_pre = {30: 0, 60: 0, 120: 0}
        for d in dates:
            T = fix_epoch(d)
            mids = {}
            ok = True
            for off in OFFSETS:
                p = price.get(T + off * 60)
                if p is None:
                    ok = False
                    break
                mids[off] = p
            if not ok:
                continue
            rec = tuple((mids[0] - mids[-w]) * pip for w in PRE_WS) + \
                  tuple((mids[w] - mids[0]) * pip for w in POST_WS)
            recs.append(rec)
            for i, w in enumerate(PRE_WS):
                if rec[i] == 0:
                    zero_pre[w] += 1
        print(f"\n================ {inst} (n={len(recs)} days, {start} .. {END}, "
              f"pre==0 excluded: " + "/".join(f"{w}m:{zero_pre[w]}" for w in PRE_WS) + ") ================")
        pre_idx = {w: i for i, w in enumerate(PRE_WS)}
        post_idx = {w: 3 + i for i, w in enumerate(POST_WS)}
        for pw in PRE_WS:
            for qw in POST_WS:
                print(f"  -- pre{pw} -> post{qw} --")
                for gname, cond in [("pre下落", lambda v: v < 0), ("pre上昇", lambda v: v > 0)]:
                    grows = [(r[pre_idx[pw]], r[post_idx[qw]]) for r in recs if cond(r[pre_idx[pw]])]
                    fmt_group(gname, group_stats(grows))
                    pooled.setdefault((pw, qw, gname), []).extend(grows)
    print("\n================ 全ペア pooled（pair-day 単位。同一カレンダー日が7ペア分重なる） ================")
    for pw in PRE_WS:
        for qw in POST_WS:
            print(f"  -- pre{pw} -> post{qw} --")
            for gname in ["pre下落", "pre上昇"]:
                fmt_group(gname, group_stats(pooled.get((pw, qw, gname), [])))
    con.close()
    print("\nDONE (mid only; swap/fees NOT included)")


if __name__ == "__main__":
    main()
