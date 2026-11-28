#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Bookmaker-merge retest (task 20261119-bookmerge-retest).

Kris 15:38: with the bookmaker identity map applied (17 anon->name pairs,
canonical key = book_N, named rows only fill matches the anon key lacks,
junk keys and 'average' excluded from consensus), rerun the execution tests:
  Task A: signal = locked S1' (BIA-merged dev >= 1% vs other-books median
          consensus); execution = MERGED bet365 (book_16 + named bet365 fill),
          nearest quote strictly AFTER the signal ts.
  Task B: same signal; execution = book_44 (Betfair Exchange), same rule.
          Exchange back/lay structure check included (report findings).
Common: train <=2023/24 context only; backtest 24-25 + 25-26; flat 100;
haircut {0,2,4,6,8}%; per-year; DB READ-ONLY; no production writes.
"""
import json
import re
import statistics
import sys
import time
from collections import defaultdict

import pandas as pd

sys.path.insert(0, "/root/.openclaw/workspace-coding/aifootballbets")
from afbdb.connection import afb_mysql_connect  # noqa: E402

PARQUET = "/root/.openclaw/workspace-coding/aifootballbets/ml_v0/dataset_1x2.parquet"
MAP_FILE = "/root/.openclaw/workspace-coding/aifootballbets/ml_v0/bookmaker_map.json"
OUT_MAIN = "/root/.openclaw/workspace/subagent_results/20261119-bookmerge-retest.json"
OUT_LOCAL = "/root/.openclaw/workspace-coding/subagent_results/20261119-bookmerge-retest.json"
SELS = ("home", "draw", "away")
THR = 0.01
H_GRID = [0.0, 0.02, 0.04, 0.06, 0.08]
BIA_KEYS = ("book_575", "BetInAsia")   # merged as one account (canonical book_575)
EXEC_A = "book_16"                     # merged bet365 (canonical + named fill)
EXEC_A_NAMED = "bet365"
EXEC_B = "book_44"                     # Betfair Exchange
MIN_OTHER_BOOKS = 3
SPLIT = "2024-07-01"
TEST_END = "2026-07-01"


def log(m):
    print(time.strftime("[%H:%M:%S] ") + str(m), flush=True)


def is_clean_book(name, junk_pat):
    if name == "average":
        return False
    return not junk_pat.match(name)


def devig3(o_h, o_d, o_a):
    raw = {"home": 1.0 / o_h, "draw": 1.0 / o_d, "away": 1.0 / o_a}
    s = sum(raw.values())
    return {sel: raw[sel] / s for sel in SELS}


def settle(bets, h):
    n = len(bets)
    if not n:
        return {"bets": 0, "wins": 0, "win_rate": 0.0, "pnl": 0.0, "roi": 0.0}
    pnl, wins = 0.0, 0
    for bet in bets:
        o, w = bet[0], bet[1]
        oe = o * (1 - h)
        pnl += 100.0 * (oe - 1.0) if w else -100.0
        wins += w
    return {"bets": n, "wins": int(wins), "win_rate": round(wins / n, 4),
            "pnl": round(pnl, 2), "roi": round(pnl / (n * 100.0), 4)}


def main():
    t0 = time.time()
    mapping = json.load(open(MAP_FILE))
    anon_to_name = mapping["anon_to_name"]
    junk_pat = re.compile(mapping["junk_key_patterns"][0])

    df = pd.read_parquet(PARQUET)
    te = df[df.split == "test"].copy()
    te["match"] = te["match"].astype(str)
    meta = {r["match"]: {"date": r["date"], "outcome": r["outcome"]}
            for _, r in te.iterrows()}
    test_ids = set(meta)
    log(f"test matches (parquet): {len(test_ids)}")

    conn = afb_mysql_connect(ensure_schema=False)
    cur = conn.cursor()

    # ---------- scan: raw per-book series (all clean books incl named) ----------
    raw_series = {}  # mid -> book -> sel -> [(ts, odds)]
    last_id, cur_mid, buf = 0, None, {}
    BATCH = 200_000
    n_rows = 0
    while True:
        cur.execute(
            "SELECT id, match_id, bookmaker, selection, odds, ts "
            "FROM afb_odds_history_points WHERE market='1X2' "
            "AND selection IN ('home','draw','away') AND id > %s "
            "ORDER BY id LIMIT %s", (last_id, BATCH))
        rows = cur.fetchall()
        if not rows:
            break
        for pid, mid, book, sel, odds, ts in rows:
            last_id = pid
            n_rows += 1
            mid = str(mid)
            if mid not in test_ids or not is_clean_book(book, junk_pat):
                continue
            if mid != cur_mid:
                if cur_mid is not None:
                    flush(cur_mid, buf, raw_series)
                cur_mid, buf = mid, {}
            buf.setdefault(book, {}).setdefault(sel, []).append((ts, float(odds)))
    if cur_mid is not None:
        flush(cur_mid, buf, raw_series)
    for mid, books in raw_series.items():
        for b, sels in books.items():
            for s, pts in sels.items():
                pts.sort(key=lambda x: x[0])
    log(f"scan done: {n_rows} rows, {len(raw_series)} test matches, {time.time()-t0:.0f}s")

    # ---------- canonicalize: named key fills matches the anon key lacks ----------
    # canonical book key = book_N when the pair exists; named data only fills gaps.
    canon = {}  # mid -> canonical_book -> sel -> [(ts, odds)]
    fill_stats = defaultdict(int)
    for mid, books in raw_series.items():
        cm = {}
        for book, sels in books.items():
            target = book
            named = anon_to_name.get(book)
            if named:
                target = book  # anon is canonical; named handled as filler only
            for s, pts in sels.items():
                cm.setdefault(target, {}).setdefault(s, pts)
        # named fill: for each named key whose anon exists, fill (match,sel) gaps
        for book, sels in books.items():
            named = anon_to_name.get(book)
            if not named or named not in books:
                continue
            for s, pts in books[named].items():
                if s not in cm.get(book, {}):
                    cm.setdefault(book, {}).setdefault(s, pts)
                    fill_stats[book] += 1
        canon[mid] = cm
    log(f"canonicalized: {len(canon)} matches; named-fill gaps: {dict(fill_stats)}")

    # ---------- signal: locked S1' with BIA-merged ----------
    signals = []
    n_skip = 0
    for mid, books in canon.items():
        m = meta.get(mid)
        if not m:
            continue
        outcome = m["outcome"]
        year = m["date"][:4]
        bia = {}
        for k in BIA_KEYS:
            for s, pts in books.get(k, {}).items():
                bia.setdefault(s, []).extend(pts)
        for s in bia:
            bia[s].sort(key=lambda x: x[0])
        if len(bia) != 3:
            continue
        med = {}
        ok = True
        for s in SELS:
            others = [books[o][s][-1][1] for o in books
                      if o not in BIA_KEYS and s in books.get(o, {}) and books[o][s]]
            if len(others) < MIN_OTHER_BOOKS:
                ok = False
                break
            med[s] = statistics.median(others)
        if not ok:
            n_skip += 1
            continue
        cons = devig3(med["home"], med["draw"], med["away"])
        for s in SELS:
            ts_bia, odds_bia = bia[s][-1]
            if odds_bia <= 1.01:
                continue
            dev = cons[s] - 1.0 / odds_bia
            if dev >= THR:
                win = 1 if outcome == s else 0
                signals.append((mid, s, odds_bia, ts_bia, win, year))
    log(f"signals (BIA-merged, thr={THR}): {len(signals)} "
        f"(matches skipped for consensus floor: {n_skip})")

    # ---------- execution helper: nearest quote strictly AFTER signal ts ----------
    def execute_at(book_key):
        filled, excluded = [], []
        delays = []
        diffs = []
        for mid, s, odds_bia, ts_bia, win, year in signals:
            pts = canon.get(mid, {}).get(book_key, {}).get(s)
            if not pts:
                excluded.append((mid, s, "no_series"))
                continue
            nxt = None
            for ts, o in pts:
                if ts > ts_bia:
                    nxt = (ts, o)
                    break
            if nxt is None:
                excluded.append((mid, s, "no_quote_after_signal"))
                continue
            ts_e, o_e = nxt
            filled.append((o_e, win, year, mid, s, odds_bia, ts_bia, ts_e))
            delays.append((ts_e - ts_bia).total_seconds() / 60.0)
            diffs.append((o_e - odds_bia) / odds_bia)
        return filled, excluded, delays, diffs

    def build_result(filled):
        cell = {}
        for h in H_GRID:
            cell[f"h{int(h*100)}"] = settle([(b[0], b[1]) for b in filled], h)
        years = sorted({b[2] for b in filled})
        cell["per_year_raw"] = {y: settle([(b[0], b[1]) for b in filled if b[2] == y], 0.0)
                                for y in years}
        return cell

    # ---------- Task A: merged bet365 ----------
    fa, ea, da, dfa = execute_at(EXEC_A)
    out_a = {"execution_book": "bet365-merged (book_16 canonical + named bet365 fill)",
             "coverage": {"signals": len(signals), "filled": len(fa),
                          "excluded_total": len(ea),
                          "excluded_no_series": sum(1 for e in ea if e[2] == "no_series"),
                          "excluded_no_quote_after": sum(1 for e in ea if e[2] == "no_quote_after_signal"),
                          "fill_rate_pct": round(100 * len(fa) / len(signals), 2) if signals else 0,
                          "vs_old_unmerged_fill_pct": 32.7},
             "delay_minutes": {"mean": round(sum(da) / len(da), 1) if da else 0,
                               "median": round(statistics.median(da), 1) if da else 0,
                               "max": round(max(da), 1) if da else 0},
             "price_diff_vs_bia": {"n": len(dfa),
                                   "mean_pct": round(100 * sum(dfa) / len(dfa), 4) if dfa else 0,
                                   "median_pct": round(100 * statistics.median(dfa), 4) if dfa else 0,
                                   "cheaper_share_pct": round(100 * sum(1 for d in dfa if d < 0) / len(dfa), 2) if dfa else 0},
             "result": build_result(fa)}
    # BIA own price on the same filled positions (comparison)
    out_a["bia_own_price_same_positions"] = build_result([(b[5], b[1], b[2]) for b in fa])

    # ---------- Task B: Betfair Exchange (book_44) ----------
    fb, eb, db, dfb = execute_at(EXEC_B)
    # back/lay structure check: book_44 odds distribution vs other books
    b44_stats = {}
    vals = []
    for mid, books in canon.items():
        for s, pts in books.get(EXEC_B, {}).items():
            vals.append(pts[-1][1])
    if vals:
        b44_stats = {"n_quotes": len(vals),
                     "median_final_odds": round(statistics.median(vals), 3),
                     "min": round(min(vals), 3), "max": round(max(vals), 3),
                     "share_below_1p5_pct": round(100 * sum(1 for v in vals if v < 1.5) / len(vals), 2)}
    out_b = {"execution_book": "Betfair Exchange (book_44)",
             "back_lay_check": b44_stats,
             "coverage": {"signals": len(signals), "filled": len(fb),
                          "excluded_total": len(eb),
                          "excluded_no_series": sum(1 for e in eb if e[2] == "no_series"),
                          "excluded_no_quote_after": sum(1 for e in eb if e[2] == "no_quote_after_signal"),
                          "fill_rate_pct": round(100 * len(fb) / len(signals), 2) if signals else 0},
             "delay_minutes": {"mean": round(sum(db) / len(db), 1) if db else 0,
                               "median": round(statistics.median(db), 1) if db else 0,
                               "max": round(max(db), 1) if db else 0},
             "price_diff_vs_bia": {"n": len(dfb),
                                   "mean_pct": round(100 * sum(dfb) / len(dfb), 4) if dfb else 0,
                                   "median_pct": round(100 * statistics.median(dfb), 4) if dfb else 0,
                                   "cheaper_share_pct": round(100 * sum(1 for d in dfb if d < 0) / len(dfb), 2) if dfb else 0},
             "result": build_result(fb)}
    out_b["bia_own_price_same_positions"] = build_result([(b[5], b[1], b[2]) for b in fb])

    out = {"task": "20261119-bookmerge-retest",
           "spec": {"signal": "locked S1' — BIA-merged dev >= 1% vs other-books median consensus",
                    "merge": "canonical book_N; named fills anon gaps; junk+average excluded",
                    "execution": "nearest quote strictly AFTER signal ts; flat 100",
                    "h_grid": H_GRID, "thr": THR,
                    "period": "test 2024-07-01..2026-06-30"},
           "signal_stats": {"n_signals": len(signals),
                            "matches_skipped_consensus_floor": n_skip},
           "phases": {"taskA_bet365_merged": out_a, "taskB_betfair_exchange": out_b},
           "known_limitations": [], "conclusion": {}}

    # ---------- conclusion ----------
    a_roi = out_a["result"]["h0"]["roi"]
    b_roi = out_b["result"]["h0"]["roi"]
    out["conclusion"] = {
        "one_line": f"合併後重跑：bet365 合併執行 ROI {a_roi:+.4f}（fill {out_a['coverage']['fill_rate_pct']}%）、"
                    f"Betfair Exchange 執行 ROI {b_roi:+.4f}（fill {out_b['coverage']['fill_rate_pct']}%）— "
                    f"對照 BIA 自己價 +9.54%。",
        "fill_rate_vs_old": f"舊版未合併 bet365 fill 33%；合併後 {out_a['coverage']['fill_rate_pct']}%",
    }

    out["known_limitations"] = [
        "execution uses the first captured quote strictly AFTER the BIA signal timestamp; "
        "capture-latency error applies both ways",
        "signal consensus uses other books' FINAL odds (locked S1' convention)",
        "Betfair Exchange stored odds assumed pre-match fixed back-side prices; "
        "the back/lay check in taskB documents the empirical distribution — "
        "if the stored side turns out to be lay-oriented the absolute odds level shifts but "
        "the relative execution test keeps its direction",
        "named-key fill only covers (match,sel) pairs the anon key lacks (per merge rule)",
        "DB read-only; no production table writes",
    ]

    for path in (OUT_MAIN, OUT_LOCAL):
        with open(path, "w") as fh:
            json.dump(out, fh, ensure_ascii=False, indent=1, default=str)
    log(f"artifact -> {OUT_MAIN}")
    log(f"artifact -> {OUT_LOCAL}")
    log(f"TOTAL {time.time()-t0:.0f}s")
    conn.close()


def flush(mid, buf, series):
    sm = series.setdefault(mid, {})
    for b, sels in buf.items():
        bm = sm.setdefault(b, {})
        for s, pts in sels.items():
            bm[s] = pts


if __name__ == "__main__":
    main()
