#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""S1 single-venue execution reality check (task 20261118-s1-single-venue).

Kris directive (#32745 reply #32568): the original S1 executed at the best price
across 15 bookmaker accounts — not executable with one account. Re-find a
single-account executable profitable method under the same conditions:
existing data only / train <=2023-24 / backtest 2024-25+2025-26 / flat 100 /
backtest only / zero post-hoc filtering.

Pre-registered spec (4 phases, one pass, NO post-hoc filters):
  P1  S1 profit concentration (diagnostic): original S1 test bets grouped by
      the argmax (best-price) book -> per-book PnL / bets.
  P2  single-book execution S1': for each book b independently, signal =
      b's price deviates from the other-books median consensus by >= thr;
      execution at b's OWN price. thr grid {0.5,1,1.5,2,2.5,3,4,5,8,12}%.
      Output: full books x thresholds matrix (bets/win_rate/ROI/PnL/per-year).
  P3  haircut sensitivity: every P2 cell x (1-h), h in {0,2,4,6,8}%.
  P4  consensus momentum S6 (pure math, zero cross-book): consensus implied
      prob at T vs T-24h moves >= X% (X in {2,3,5,8}%), follow the steam;
      execution at consensus odds at T x (1-h). Strict no lookahead.
      1x2 primary, AH line-0.0 home secondary (draw = push).

Deviations/definitions fixed up front (also in known_limitations):
  - deviation measured in de-vigged implied-probability points, same convention
    as the original S1 (cons_prob - 1/odds).
  - P2 consensus = median latest odds over the OTHER books that cover the sel,
    requiring >=3 other books per sel (uniform data-sufficiency condition,
    applied identically to every book/threshold — not a post-hoc filter).
  - P4 T = the match's latest snapshot time; T-24h point = each book's last
    quote <= T-24h; >=3 books required at BOTH timepoints; multi-side signals
    resolved by largest move, exact ties skipped (conservative, same as H1).
  - book universe = top-15 books by test-period 1x2 coverage (deterministic).
Outputs: JSON artifact + per-phase CSVs under the subagent_results dirs.
DB access is READ-ONLY; no production table writes.
"""
import json
import re
import statistics
import sys
import time
from bisect import bisect_right
from collections import defaultdict
from datetime import datetime, timedelta

import pandas as pd

sys.path.insert(0, "/root/.openclaw/workspace-coding/aifootballbets")
from afbdb.connection import afb_mysql_connect  # noqa: E402

PARQUET = "/root/.openclaw/workspace-coding/aifootballbets/ml_v0/dataset_1x2.parquet"
OUT_MAIN = "/root/.openclaw/workspace/subagent_results/20261118-s1-single-venue.json"
OUT_LOCAL = "/root/.openclaw/workspace-coding/subagent_results/20261118-s1-single-venue.json"
SELS = ("home", "draw", "away")
THR_GRID = [0.005, 0.01, 0.015, 0.02, 0.025, 0.03, 0.04, 0.05, 0.08, 0.12]
X_GRID = [0.02, 0.03, 0.05, 0.08]
H_GRID = [0.0, 0.02, 0.04, 0.06, 0.08]
TOP_N_BOOKS = 15
MIN_OTHER_BOOKS = 3


def is_clean_book(name):
    """main supplement 20261118: the bookmaker column holds parse garbage
    (odds strings like '.023.453.7094.8%' captured as book names, <=54 rows
    each). Real names never contain '%' and are not long digit/dot strings."""
    if "%" in name:
        return False
    if re.fullmatch(r"[-.\d]{7,}", name):
        return False
    return True
MIN_BOOKS_T24 = 3
LOOKBACK = timedelta(hours=24)
SPLIT_DATE = "2024-07-01"


def log(m):
    print(time.strftime("[%H:%M:%S] ") + str(m), flush=True)


def devig(odds_by_sel):
    raw = {s: 1.0 / odds_by_sel[s] for s in SELS}
    s = sum(raw.values())
    return {sel: raw[sel] / s for sel in SELS}


def median_odds(vals):
    return statistics.median(vals)


def settle_metrics(bets):
    """bets: list of (odds_exec, label 1/0 win, push 0/1). flat 100."""
    n = len(bets)
    if not n:
        return {"bets": 0, "wins": 0, "win_rate": 0.0, "pnl": 0.0, "roi": 0.0}
    pnl = 0.0
    wins = 0
    for bet in bets:
        if len(bet) == 3:
            odds, win, push = bet
        else:
            odds, win = bet
            push = 0
        if push:
            continue
        pnl += 100.0 * (odds - 1.0) if win else -100.0
        wins += win
    return {"bets": n, "wins": int(wins), "win_rate": round(wins / n, 4),
            "pnl": round(pnl, 2), "roi": round(pnl / (n * 100.0), 4)}


def load_test_frame():
    df = pd.read_parquet(PARQUET)
    te = df[df.split == "test"].copy()
    te["match"] = te["match"].astype(str)
    return te


def main():
    t0 = time.time()
    te = load_test_frame()
    test_ids = set(te["match"])
    meta = {r["match"]: {"date": r["date"], "outcome": r["outcome"]}
            for _, r in te.iterrows()}
    log(f"test matches: {len(test_ids)}")

    conn = afb_mysql_connect(ensure_schema=False)
    cur = conn.cursor()

    # ---------- streaming scan: 1x2, test matches only ----------
    # per (match, book, sel): series of (ts, odds)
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
            mid = str(mid)
            last_id = pid
            n_rows += 1
            if mid not in test_ids or not is_clean_book(book):
                continue
            if mid != cur_mid:
                if cur_mid is not None:
                    flush_match_1x2(cur_mid, buf, series)
                cur_mid, buf = mid, {}
            buf.setdefault(book, {}).setdefault(sel, []).append((ts, float(odds)))
    if cur_mid is not None:
        flush_match_1x2(cur_mid, buf, series)
    log(f"1x2 scan done: {n_rows} rows scanned, {len(series)} test matches with data, {time.time()-t0:.0f}s")

    # book universe: top-15 by test coverage (distinct matches)
    cov = defaultdict(set)
    for mid, books in series.items():
        for b, sels in books.items():
            cov[b].add(mid)
    top15 = sorted(cov.items(), key=lambda x: (-len(x[1]), x[0]))[:TOP_N_BOOKS]
    book_universe = [b for b, _ in top15]
    log(f"book universe (top{TOP_N_BOOKS}): {[(b, len(cov[b])) for b in book_universe]}")

    # per-match consolidated structures
    # finals[mid][book][sel] = (ts, odds); T[mid] = max ts
    finals, Tmap = {}, {}
    for mid, books in series.items():
        fm = {}
        tmax = None
        for b, sels in books.items():
            for s, pts in sels.items():
                pts.sort(key=lambda x: x[0])
                fm.setdefault(b, {})[s] = pts[-1]
                if tmax is None or pts[-1][0] > tmax:
                    tmax = pts[-1][0]
        finals[mid] = fm
        Tmap[mid] = tmax
    log(f"finals built for {len(finals)} matches")

    out = {"task": "20261118-s1-single-venue",
           "spec": {"thr_grid": THR_GRID, "x_grid": X_GRID, "h_grid": H_GRID,
                    "top_n_books": TOP_N_BOOKS, "min_other_books": MIN_OTHER_BOOKS,
                    "min_books_t24": MIN_BOOKS_T24, "lookback_h": 24,
                    "deviation": "cons_prob - 1/odds (de-vigged implied prob points)",
                    "period": "test 2024-07-01..2026-05-27, flat 100, backtest only"},
           "book_universe": {b: len(cov[b]) for b in book_universe},
           "known_limitations": [], "phases": {}}

    # ---------- Phase 1: original S1 test bets grouped by argmax book ----------
    p1 = {}
    for _, r in te.iterrows():
        mid = r["match"]
        fm = finals.get(mid)
        if fm is None:
            continue
        for sel in SELS:
            dev = r[f"dev_best_{sel}"]
            best = r[f"best_latest_{sel}"]
            if pd.isna(dev) or pd.isna(best) or best <= 1.01:
                continue
            # argmax book = the book whose final odds equal best_latest
            cands = [b for b, sels in fm.items() if sel in sels and abs(sels[sel][1] - best) < 1e-9]
            if not cands:
                continue
            b = sorted(cands)[0]  # deterministic tie-break (lowest name)
            for thr in THR_GRID:
                if dev >= thr:
                    win = 1 if r["outcome"] == sel else 0
                    p1.setdefault(thr, {}).setdefault(b, []).append((best, win))
    p1_out = {}
    for thr in THR_GRID:
        p1_out[str(thr)] = {}
        for b, bets in sorted(p1.get(thr, {}).items()):
            m = settle_metrics(bets)
            if m["bets"]:
                p1_out[str(thr)][b] = m
    tot = {str(thr): settle_metrics([x for bets in p1.get(thr, {}).values() for x in bets])
           for thr in THR_GRID}
    out["phases"]["p1_concentration"] = {"by_book": p1_out, "total": tot}
    log(f"P1 done ({time.time()-t0:.0f}s)")

    # ---------- Phase 2: single-book execution S1' ----------
    # consensus excl. b per (match, sel): median final odds over books-with-sel minus b
    p2_bets = {}  # book -> thr -> list of (odds_exec, win, year)
    for mid, fm in finals.items():
        year = meta[mid]["date"][:4]
        outcome = meta[mid]["outcome"]
        # per-sel book lists
        sel_books = {s: [b for b, sels in fm.items() if s in sels] for s in SELS}
        for b in book_universe:
            if b not in fm:
                continue
            # consensus excl b (needs >=MIN_OTHER_BOOKS others per sel)
            med = {}
            ok = True
            for s in SELS:
                others = [o for o in sel_books[s] if o != b]
                if len(others) < MIN_OTHER_BOOKS:
                    ok = False
                    break
                med[s] = median_odds([fm[o][s][1] for o in others])
            if not ok:
                continue
            cons = devig(med)
            for s in SELS:
                odds_b = fm[b].get(s)
                if odds_b is None or odds_b[1] <= 1.01:
                    continue
                dev = cons[s] - 1.0 / odds_b[1]
                for thr in THR_GRID:
                    if dev >= thr:
                        win = 1 if outcome == s else 0
                        p2_bets.setdefault(b, {}).setdefault(thr, []).append(
                            (odds_b[1], win, year))
    p2_out = {}
    for b in book_universe:
        p2_out[b] = {}
        for thr in THR_GRID:
            bets = p2_bets.get(b, {}).get(thr, [])
            m = settle_metrics([(o, w, 0) for o, w, _ in bets])
            m["per_year"] = {}
            for y in sorted({yy for _, _, yy in bets}):
                yb = [(o, w, 0) for o, w, yy in bets if yy == y]
                m["per_year"][y] = settle_metrics(yb)
            p2_out[b][str(thr)] = m
    out["phases"]["p2_single_book"] = p2_out
    log(f"P2 done ({time.time()-t0:.0f}s)")

    # ---------- Phase 3: haircut on every P2 cell ----------
    p3_out = {}
    for b in book_universe:
        p3_out[b] = {}
        for thr in THR_GRID:
            bets = p2_bets.get(b, {}).get(thr, [])
            cell = {}
            for h in H_GRID:
                m = settle_metrics([(o * (1 - h), w, 0) for o, w, _ in bets])
                cell[f"h{int(h*100)}"] = {"roi": m["roi"], "pnl": m["pnl"], "bets": m["bets"]}
            p3_out[b][str(thr)] = cell
    out["phases"]["p3_haircut"] = p3_out
    # highlight: best cells by ROI and by PnL (h=0) with their survival haircut
    def survive_h(b, thr):
        for h in H_GRID:
            if p3_out[b][str(thr)][f"h{int(h*100)}"]["roi"] <= 0:
                return int(h * 100) - int(h * 100 and 2)  # last h before negative
        return 8
    best_roi = max(((b, thr, p2_out[b][str(thr)]) for b in book_universe for thr in THR_GRID
                    if p2_out[b][str(thr)]["bets"] >= 30), key=lambda x: x[2]["roi"], default=None)
    best_pnl = max(((b, thr, p2_out[b][str(thr)]) for b in book_universe for thr in THR_GRID
                    if p2_out[b][str(thr)]["bets"] >= 30), key=lambda x: x[2]["pnl"], default=None)
    hl = {}
    if best_roi:
        hl["best_roi"] = {"book": best_roi[0], "thr": best_roi[1], **best_roi[2],
                          "survives_haircut_pct": survive_h(best_roi[0], best_roi[1])}
    if best_pnl:
        hl["best_pnl"] = {"book": best_pnl[0], "thr": best_pnl[1], **best_pnl[2],
                          "survives_haircut_pct": survive_h(best_pnl[0], best_pnl[1])}
    out["phases"]["p3_highlights_min30bets"] = hl
    log(f"P3 done ({time.time()-t0:.0f}s)")

    # ---------- Phase 4: consensus momentum S6 ----------
    p4_bets = {}  # (x) -> list of (cons_odds, win, year) ; haircut applied later
    n_skip_no24 = 0
    for mid, fm in finals.items():
        year = meta[mid]["date"][:4]
        outcome = meta[mid]["outcome"]
        T = Tmap[mid]
        T24 = T - LOOKBACK
        # per sel: cons prob at T and T24
        odds_T, odds_T24 = {}, {}
        books_T, books_T24 = {}, {}
        for s in SELS:
            vals_T, vals_24 = [], []
            for b, sels in fm.items():
                if s not in sels:
                    continue
                pts = series[mid][b][s]
                ts_list = [p[0] for p in pts]
                # at T: book's last point <= T (always its final)
                vals_T.append(sels[s][1])
                books_T.setdefault(s, []).append(b)
                # at T24: last point <= T24
                i = bisect_right(ts_list, T24)
                if i > 0:
                    vals_24.append(pts[i - 1][1])
            if len(vals_T) < MIN_BOOKS_T24 or len(vals_24) < MIN_BOOKS_T24:
                continue
            odds_T[s] = median_odds(vals_T)
            odds_T24[s] = median_odds(vals_24)
        if len(odds_T) < 3 or len(odds_T24) < 3:
            n_skip_no24 += 1
            continue
        cons_T = devig(odds_T)
        cons_24 = devig(odds_T24)
        moves = {}
        for s in SELS:
            if cons_24[s] > 0:
                moves[s] = cons_T[s] / cons_24[s] - 1.0
        for x in X_GRID:
            elig = {s: mv for s, mv in moves.items() if mv >= x and odds_T[s] > 1.01}
            if not elig:
                continue
            mx = max(elig.values())
            sides = [s for s, mv in elig.items() if mv == mx]
            if len(sides) != 1:
                continue  # exact tie -> skip (conservative)
            s = sides[0]
            win = 1 if outcome == s else 0
            p4_bets.setdefault(x, []).append((odds_T[s], win, year, mid, s))
    p4_out = {}
    for x in X_GRID:
        bets = p4_bets.get(x, [])
        cell = {"n_signals": len(bets)}
        for h in H_GRID:
            m = settle_metrics([(o * (1 - h), w, 0) for o, w, _, _, _ in bets])
            cell[f"h{int(h*100)}"] = {"bets": m["bets"], "win_rate": m["win_rate"],
                                      "roi": m["roi"], "pnl": m["pnl"]}
        by_year = {}
        for y in sorted({yy for _, _, yy, _, _ in bets}):
            yb = [(o, w, 0) for o, w, yy, _, _ in bets if yy == y]
            by_year[y] = settle_metrics(yb)
        cell["per_year_raw"] = by_year
        p4_out[str(x)] = cell
    out["phases"]["p4_s6_momentum_1x2"] = p4_out
    out["phases"]["p4_s6_skipped_no_t24_matches"] = n_skip_no24
    log(f"P4 1x2 done ({time.time()-t0:.0f}s)")

    # ---------- Phase 4b: AH line-0 home secondary ----------
    try:
        ah_series = scan_ah_line0(cur, test_ids)
        p4b_bets = {}
        for mid, books in ah_series.items():
            year = meta[mid]["date"][:4]
            hs, as_ = None, None
            # outcome from meta: need scores for push detection -> fetch from parquet? use matches table via meta? recompute: outcome != enough for AH (need draw). Fetch scores from DB later; simpler: query scores now
            T = max(max(p[0] for p in pts) for pts in books.values())
            T24 = T - LOOKBACK
            vals_T, vals_24 = [], []
            for b, pts in books.items():
                pts.sort()
                ts_list = [p[0] for p in pts]
                vals_T.append(pts[-1][1])
                i = bisect_right(ts_list, T24)
                if i > 0:
                    vals_24.append(pts[i - 1][1])
            if len(vals_T) < MIN_BOOKS_T24 or len(vals_24) < MIN_BOOKS_T24:
                continue
            cons_T = median_odds(vals_T)
            cons_24 = median_odds(vals_24)
            imp_T, imp_24 = 1.0 / cons_T, 1.0 / cons_24
            mv = imp_T / imp_24 - 1.0 if imp_24 > 0 else 0.0
            for x in X_GRID:
                if mv >= x and cons_T > 1.01:
                    p4b_bets.setdefault(x, []).append((cons_T, mid, year))
        # settle with scores
        scores = fetch_scores(cur, test_ids)
        p4b_out = {}
        for x in X_GRID:
            bets = p4b_bets.get(x, [])
            cell = {"n_signals": len(bets)}
            for h in H_GRID:
                pnl, n, wins, pushes = 0.0, 0, 0, 0
                for o, mid, yy in bets:
                    sc = scores.get(mid)
                    if sc is None:
                        continue
                    hs, as_ = sc
                    n += 1
                    if hs > as_:
                        pnl += 100.0 * (o * (1 - h) - 1.0)
                        wins += 1
                    elif hs == as_:
                        pushes += 1
                    else:
                        pnl -= 100.0
                cell[f"h{int(h*100)}"] = {"bets": n, "wins": wins, "pushes": pushes,
                                          "pnl": round(pnl, 2),
                                          "roi": round(pnl / (n * 100.0), 4) if n else 0.0}
            p4b_out[str(x)] = cell
        out["phases"]["p4b_s6_ah_line0_home"] = p4b_out
        log(f"P4b AH done ({time.time()-t0:.0f}s)")
    except Exception as exc:
        out["phases"]["p4b_s6_ah_line0_home"] = {"error": str(exc)[:200]}
        log(f"P4b AH FAILED: {exc}")

    conn.close()

    out["known_limitations"] = [
        "final-snapshot execution: S1/S1' entries assume the bet is placed at the book's last captured quote (closing-time execution); in-play drift between capture and placement is not modelled",
        "P2/P4 consensus medians come from the books present per match (coverage varies 3..15); >=3-book sufficiency floor applied uniformly",
        "train-era (<=2023-24) ROI anomalies in the original sweep (+66..101%) indicate historical odds-feed quality issues; all conclusions here are test-period only",
        "P4 relative-probability momentum uses each book's last quote <= T-24h; books without a quote that old are excluded at the T24 consensus only",
        "AH line-0 home is a draw-no-bet proxy (push on draw); line migration between T24 and T is not modelled",
        "no commission/haircut beyond the explicit h grid; HKJC-style haircut grid is synthetic",
        "single-account assumption: stakes at one book cannot simultaneously capture the cross-book best price; that is exactly the effect under test",
    ]

    for path in (OUT_MAIN, OUT_LOCAL):
        with open(path, "w") as fh:
            json.dump(out, fh, ensure_ascii=False, indent=1, default=str)
    log(f"artifact -> {OUT_MAIN}")
    log(f"artifact -> {OUT_LOCAL}")
    log(f"TOTAL {time.time()-t0:.0f}s")


def flush_match_1x2(mid, buf, series):
    sm = series.setdefault(mid, {})
    for b, sels in buf.items():
        bm = sm.setdefault(b, {})
        for s, pts in sels.items():
            bm[s] = pts


def scan_ah_line0(cur, test_ids):
    """AH line~0 home points for test matches: mid -> book -> [(ts, odds)]."""
    out = defaultdict(dict)
    last_id, cur_mid, buf = 0, None, {}
    BATCH = 200_000
    while True:
        cur.execute(
            "SELECT id, match_id, bookmaker, odds, ts FROM afb_odds_history_points "
            "WHERE market='AH' AND ABS(CAST(line AS DECIMAL(6,2))) < 0.001 "
            "AND selection='home' AND id > %s ORDER BY id LIMIT %s", (last_id, BATCH))
        rows = cur.fetchall()
        if not rows:
            break
        for pid, mid, book, odds, ts in rows:
            last_id = pid
            mid = str(mid)
            if mid not in test_ids:
                continue
            if mid != cur_mid:
                if cur_mid is not None:
                    for b, pts in buf.items():
                        out[cur_mid][b] = pts
                cur_mid, buf = mid, {}
            buf.setdefault(book, []).append((ts, float(odds)))
    if cur_mid is not None:
        for b, pts in buf.items():
            out[cur_mid][b] = pts
    return out


def fetch_scores(cur, test_ids):
    out = {}
    BATCH = 1000
    ids = list(test_ids)
    for i in range(0, len(ids), BATCH):
        chunk = ids[i:i + BATCH]
        fmt = ",".join(["%s"] * len(chunk))
        cur.execute(f"SELECT match_id, home_score, away_score FROM matches "
                    f"WHERE match_id IN ({fmt})", chunk)
        for mid, hs, as_ in cur.fetchall():
            if hs is not None and as_ is not None:
                out[str(mid)] = (int(hs), int(as_))
    return out


if __name__ == "__main__":
    main()
