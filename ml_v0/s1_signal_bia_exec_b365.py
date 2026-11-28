#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Sharp signal, retail execution (task 20261119-signal-bia-exec-bet365).

Kris 10:40: test "BetInAsia signals, bet365 executes" — does the sharp-book
signal survive when filled at a retail book's price?

Pre-registered (locked, one pass, no post-hoc filters):
  - signal: identical to the locked S1' — BetInAsia-merged (book_575 + named
    BetInAsia as one account) price deviates from the other-books median
    consensus (de-vigged implied prob) by >= 1% (threshold locked, no sweep).
    Deviation convention: cons_prob_excl - 1/odds (same as S1').
    Every qualifying (match, sel) is a bet position (S1' convention).
  - execution: bet365's price — for each signal position, the nearest bet365
    quote AFTER the signal timestamp (strictly after; nearest in time).
    Flat 100/bet.
  - outputs: bet365-executed metrics + haircut grid {0,2,4,6,8}%; the same
    positions executed at BetInAsia's own price (original S1'); price-difference
    distribution (bet365 vs BIA); coverage (how many of the signal positions
    have a bet365 quote after the signal, excluded count listed).
  - period: test 2024-07-01..2026-06-30 (24-25 + 25-26 seasons); train <=2023/24
    is context only (threshold pre-registered, not fitted).
  - DB READ-ONLY; no production writes.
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
OUT_MAIN = "/root/.openclaw/workspace/subagent_results/20261119-bia-signal-b365.json"
OUT_LOCAL = "/root/.openclaw/workspace-coding/subagent_results/20261119-bia-signal-b365.json"
SELS = ("home", "draw", "away")
THR = 0.01
H_GRID = [0.0, 0.02, 0.04, 0.06, 0.08]
BIA_KEYS = ("book_575", "BetInAsia")
EXEC_BOOK = "bet365"
MIN_OTHER_BOOKS = 3
SPLIT = "2024-07-01"
TEST_END = "2026-07-01"


def log(m):
    print(time.strftime("[%H:%M:%S] ") + str(m), flush=True)


def is_clean_book(name):
    if "%" in name:
        return False
    if re.fullmatch(r"[-.\d]{7,}", name):
        return False
    return True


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
    df = pd.read_parquet(PARQUET)
    te = df[(df.split == "test")].copy()
    te["match"] = te["match"].astype(str)
    meta = {r["match"]: {"date": r["date"], "outcome": r["outcome"]}
            for _, r in te.iterrows()}
    test_ids = set(meta)
    log(f"test matches (parquet): {len(test_ids)}")

    conn = afb_mysql_connect(ensure_schema=False)
    cur = conn.cursor()

    # ---------- scan: full per-book series for test matches ----------
    series = {}  # mid -> book -> sel -> [(ts, odds)]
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
            if mid not in test_ids or not is_clean_book(book):
                continue
            if mid != cur_mid:
                if cur_mid is not None:
                    flush(cur_mid, buf, series)
                cur_mid, buf = mid, {}
            buf.setdefault(book, {}).setdefault(sel, []).append((ts, float(odds)))
    if cur_mid is not None:
        flush(cur_mid, buf, series)
    for mid, books in series.items():
        for b, sels in books.items():
            for s, pts in sels.items():
                pts.sort(key=lambda x: x[0])
    log(f"scan done: {n_rows} rows, {len(series)} test matches with data, {time.time()-t0:.0f}s")

    # ---------- merged BIA book + signal generation (locked S1') ----------
    # signals: list of (mid, sel, bia_odds, bia_ts, win)
    signals = []
    n_skip_consensus = 0
    for mid, books in series.items():
        m = meta.get(mid)
        if not m:
            continue
        outcome = m["outcome"]
        year = m["date"][:4]
        # merged BIA series per sel: union of both keys' points
        bia = {}
        for k in BIA_KEYS:
            for s, pts in books.get(k, {}).items():
                bia.setdefault(s, []).extend(pts)
        for s in bia:
            bia[s].sort(key=lambda x: x[0])
        if len(bia) != 3:
            continue
        # consensus excl both BIA keys: median of other books' FINAL odds per sel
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
            n_skip_consensus += 1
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
    log(f"signals (merged BIA, thr={THR}): {len(signals)} "
        f"(matches skipped for consensus floor: {n_skip_consensus})")

    # ---------- execution at bet365: nearest quote strictly AFTER signal ts ----------
    exec_bets = []       # (odds_b365, win, year, mid, sel, delay_min, bia_odds)
    excluded = []        # (mid, sel, reason)
    for mid, s, odds_bia, ts_bia, win, year in signals:
        pts = series.get(mid, {}).get(EXEC_BOOK, {}).get(s)
        if not pts:
            excluded.append((mid, s, "no_bet365_series"))
            continue
        # first bet365 quote strictly after the signal ts
        nxt = None
        for ts, o in pts:
            if ts > ts_bia:
                nxt = (ts, o)
                break
        if nxt is None:
            excluded.append((mid, s, "no_bet365_quote_after_signal"))
            continue
        ts_b365, o_b365 = nxt
        delay_min = (ts_b365 - ts_bia).total_seconds() / 60.0
        exec_bets.append((o_b365, win, year, mid, s, delay_min, odds_bia))
    log(f"bet365 execution: {len(exec_bets)} filled, {len(excluded)} excluded")

    # ---------- outputs ----------
    out = {"task": "20261119-signal-bia-exec-bet365",
           "spec": {"signal": "BetInAsia-merged (book_575+BetInAsia) dev from other-books "
                              "median consensus (de-vigged prob points) >= 1%, locked",
                    "execution": "bet365 nearest quote strictly AFTER signal ts",
                    "h_grid": H_GRID, "thr": THR, "flat": 100,
                    "period": "test 2024-07-01..2026-06-30"},
           "signal_stats": {"n_signals": len(signals),
                            "matches_skipped_consensus_floor": n_skip_consensus},
           "coverage": {"filled": len(exec_bets),
                        "excluded_total": len(excluded),
                        "excluded_no_series": sum(1 for e in excluded if e[2] == "no_bet365_series"),
                        "excluded_no_quote_after": sum(1 for e in excluded if e[2] == "no_bet365_quote_after_signal")},
           "phases": {}, "known_limitations": []}

    # main: bet365 execution + haircut + per-year
    main_cell = {}
    for h in H_GRID:
        main_cell[f"h{int(h*100)}"] = settle([(o, w) for o, w, *_ in exec_bets], h)
    years = sorted({y for _, _, y, *_ in exec_bets})
    main_cell["per_year_raw"] = {y: settle([(o, w) for o, w, yy, *_ in exec_bets if yy == y], 0.0)
                                 for y in years}
    out["phases"]["bet365_execution"] = main_cell

    # comparison: same positions at BIA own price
    bia_cell = {}
    for h in H_GRID:
        bia_cell[f"h{int(h*100)}"] = settle([(b[6], b[1]) for b in exec_bets], h)
    bia_cell["per_year_raw"] = {y: settle([(b[6], b[1]) for b in exec_bets if b[2] == y], 0.0)
                                for y in years}
    out["phases"]["bia_own_price_comparison"] = bia_cell

    # price-difference distribution: (b365 - bia)/bia
    diffs = [((o_b - o_bia) / o_bia) for o_b, w, y, mid, s, dm, o_bia in exec_bets]
    if diffs:
        diffs_sorted = sorted(diffs)
        out["price_diff_distribution"] = {
            "n": len(diffs),
            "mean_pct": round(100 * sum(diffs) / len(diffs), 4),
            "median_pct": round(100 * statistics.median(diffs), 4),
            "p10_pct": round(100 * diffs_sorted[int(0.1 * len(diffs))], 4),
            "p90_pct": round(100 * diffs_sorted[min(len(diffs) - 1, int(0.9 * len(diffs)))], 4),
            "b365_cheaper_share_pct": round(100 * sum(1 for d in diffs if d < 0) / len(diffs), 2),
        }
    delays = [b[5] for b in exec_bets]
    if delays:
        out["execution_delay_minutes"] = {
            "mean": round(sum(delays) / len(delays), 1),
            "median": round(statistics.median(delays), 1),
            "max": round(max(delays), 1),
        }

    out["known_limitations"] = [
        "bet365 execution uses the first captured quote strictly AFTER the BIA signal timestamp; "
        "the true fillable price at that instant may differ (capture-latency error both ways)",
        f"signal consensus uses other books' FINAL odds (locked S1' convention), which may "
        f"post-date the BIA signal timestamp by a small amount",
        "sample shrinks to matches where bet365 quotes the selection after the signal "
        "(coverage reported above); the filled subset may not be representative",
        "bet365 account limits/voids on sharp-follower accounts are not modelled; haircut grid is the only friction",
        "book_575 + BetInAsia merged by union of quote points; opening quotes not used in this signal",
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
