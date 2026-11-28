#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""BIA signal, consensus execution (task 20261119-signal-bia-exec-consensus).

Kris 12:05: exclude BetInAsia and execute at the REST-of-market median price —
hypothesis: BIA [sharp] leads, other books lag; when BIA deviates >=1% from
consensus, the consensus price has not moved yet and still holds value; the
market will later chase BIA's move.

Pre-registered (locked, one pass, no post-hoc filters):
  - signal: identical to locked S1' — BetInAsia-merged (book_575 + named
    BetInAsia as one account) price deviates from the other-books median
    consensus (de-vigged implied prob) by >= 1% (threshold locked). Every
    qualifying (match, sel) is a bet position (S1' convention).
  - execution [core change]: the consensus price EXCLUDING BIA — median of the
    other clean books' last quote <= the signal timestamp T — flat 100.
  - outputs:
    1. consensus-executed metrics + haircut grid {0,2,4,6,8}% + per-year
    2. comparison: same positions at BIA own price (original S1' baseline);
       consensus-vs-BIA price-difference distribution
    3. mechanism check: at T+24h and T+48h, how much of the gap between the
       consensus odds and BIA's odds has closed (quantifies "market chases
       sharp", the fundamental premise)
    4. coverage stats (books quoted at T / T+24h / T+48h)
  - period: test 2024-07-01..2026-06-30; DB READ-ONLY; no production writes.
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
OUT_MAIN = "/root/.openclaw/workspace/subagent_results/20261119-bia-signal-consensus.json"
OUT_LOCAL = "/root/.openclaw/workspace-coding/subagent_results/20261119-bia-signal-consensus.json"
SELS = ("home", "draw", "away")
THR = 0.01
H_GRID = [0.0, 0.02, 0.04, 0.06, 0.08]
BIA_KEYS = ("book_575", "BetInAsia")
MIN_OTHER_BOOKS = 3
SPLIT = "2024-07-01"
TEST_END = "2026-07-01"
MECH_HOURS = (24, 48)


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
    signals = []   # (mid, sel, bia_odds, bia_ts, win, year)
    n_skip = 0
    for mid, books in series.items():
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
    log(f"signals (merged BIA, thr={THR}): {len(signals)} "
        f"(matches skipped for consensus floor: {n_skip})")

    # ---------- execution at consensus (excl BIA) AT the signal timestamp ----------
    from datetime import timedelta
    exec_bets = []       # (cons_odds_T, win, year, mid, sel, bia_odds, bia_ts)
    mech = {"gap_closed_24h": [], "gap_closed_48h": [],
            "n_books_T": [], "n_books_24h": [], "n_books_48h": []}
    n_no_T24 = n_no_T48 = 0
    for mid, s, odds_bia, ts_bia, win, year in signals:
        books = series.get(mid, {})
        # consensus odds at T: each other book's last quote <= ts_bia
        vals_T, series_T = [], {}
        for o, sels in books.items():
            if o in BIA_KEYS or s not in sels:
                continue
            pts = sels[s]
            last_le = None
            for ts, o_ in pts:
                if ts <= ts_bia:
                    last_le = o_
                else:
                    break
            if last_le is not None:
                vals_T.append(last_le)
                series_T[o] = last_le
        if len(vals_T) < MIN_OTHER_BOOKS:
            continue
        cons_odds_T = statistics.median(vals_T)
        if cons_odds_T <= 1.01:
            continue
        exec_bets.append((cons_odds_T, win, year, mid, s, odds_bia, ts_bia))
        mech["n_books_T"].append(len(vals_T))

        # mechanism: consensus movement toward BIA at T+24h / T+48h
        gap = odds_bia - cons_odds_T  # >0 when BIA longer odds (the value direction)
        for hh, key_gap, key_n in ((24, "gap_closed_24h", "n_books_24h"),
                                   (48, "gap_closed_48h", "n_books_48h")):
            t_fut = ts_bia + timedelta(hours=hh)
            vals_f = []
            for o, last_le in series_T.items():
                pts = books[o][s]
                last_f = None
                for ts, o_ in pts:
                    if ts <= t_fut:
                        last_f = o_
                    else:
                        break
                if last_f is not None:
                    vals_f.append(last_f)
            if len(vals_f) < MIN_OTHER_BOOKS or gap <= 0:
                if hh == 24:
                    n_no_T24 += 1
                else:
                    n_no_T48 += 1
                continue
            cons_odds_f = statistics.median(vals_f)
            closed = (cons_odds_f - cons_odds_T) / gap
            mech[key_gap].append(round(closed, 4))
            mech[key_n].append(len(vals_f))
    log(f"consensus execution: {len(exec_bets)} filled")

    # ---------- outputs ----------
    out = {"task": "20261119-signal-bia-exec-consensus",
           "spec": {"signal": "BetInAsia-merged dev from other-books median consensus "
                              "(de-vigged prob points) >= 1%, locked",
                    "execution": "consensus price (excl BIA) at the signal timestamp T: "
                                 "median of other clean books' last quote <= T",
                    "h_grid": H_GRID, "thr": THR, "flat": 100,
                    "mechanism": "fraction of the BIA-vs-consensus odds gap closed by "
                                 "the consensus at T+24h / T+48h",
                    "period": "test 2024-07-01..2026-06-30"},
           "signal_stats": {"n_signals": len(signals),
                            "matches_skipped_consensus_floor": n_skip},
           "coverage": {"filled": len(exec_bets),
                        "mech_24h_missing": n_no_T24,
                        "mech_48h_missing": n_no_T48},
           "phases": {}, "known_limitations": []}

    # main: consensus execution + haircut + per-year
    cell = {}
    for h in H_GRID:
        cell[f"h{int(h*100)}"] = settle([(o, w) for o, w, *_ in exec_bets], h)
    years = sorted({y for _, _, y, *_ in exec_bets})
    cell["per_year_raw"] = {y: settle([(o, w) for o, w, yy, *_ in exec_bets if yy == y], 0.0)
                            for y in years}
    out["phases"]["consensus_execution"] = cell

    # comparison: same positions at BIA own price
    bia_cell = {}
    for h in H_GRID:
        bia_cell[f"h{int(h*100)}"] = settle([(b[5], b[1]) for b in exec_bets], h)
    bia_cell["per_year_raw"] = {y: settle([(b[5], b[1]) for b in exec_bets if b[2] == y], 0.0)
                                for y in years}
    out["phases"]["bia_own_price_comparison"] = bia_cell

    # price difference: consensus vs BIA at T
    diffs = [((b[0] - b[5]) / b[5]) for b in exec_bets]
    if diffs:
        ds = sorted(diffs)
        out["price_diff_distribution"] = {
            "n": len(diffs),
            "mean_pct": round(100 * sum(diffs) / len(diffs), 4),
            "median_pct": round(100 * statistics.median(diffs), 4),
            "p10_pct": round(100 * ds[int(0.1 * len(ds))], 4),
            "p90_pct": round(100 * ds[min(len(ds) - 1, int(0.9 * len(ds)))], 4),
            "consensus_cheaper_share_pct": round(100 * sum(1 for d in diffs if d < 0) / len(diffs), 2),
        }

    # mechanism stats
    ms = {}
    for key in ("gap_closed_24h", "gap_closed_48h"):
        v = mech[key]
        if v:
            vs = sorted(v)
            ms[key] = {"n": len(v),
                       "mean": round(sum(v) / len(v), 4),
                       "median": round(statistics.median(v), 4),
                       "p10": vs[int(0.1 * len(v))],
                       "p90": vs[min(len(v) - 1, int(0.9 * len(v)))],
                       "share_moved_toward_bia_pct": round(100 * sum(1 for x in v if x > 0) / len(v), 2)}
        else:
            ms[key] = {"n": 0}
    for key in ("n_books_T", "n_books_24h", "n_books_48h"):
        v = mech[key]
        if v:
            ms[key + "_median"] = statistics.median(v)
    out["mechanism_market_chases_sharp"] = ms

    out["known_limitations"] = [
        "consensus execution is a proxy: the median is not one fillable price at one book; "
        "an account would need prices at several books simultaneously (vs the single-account premise)",
        "consensus at T uses each other book's last quote <= T; books quoting rarely may contribute stale prices",
        "mechanism gap-closure assumes the BIA quote stays fixed as the target; BIA itself may move further",
        "consensus-floor >=3 other books per sel (uniform condition)",
        "1x2 only; no in-play; flat 100; haircut grid is the only friction",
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
