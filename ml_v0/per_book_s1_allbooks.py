#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Per-book S1' variant: require ALL 17 canonical books to quote the match.

Kris 2026-11-21 16:14: 如果要全部莊家都有盤口先落注，個結果會變成點？

Pre-registered (locked, one pass):
  - identical to per_book_s1.py (signal dev>=1% vs other-books median consensus
    de-vigged; execute at book X own last quote; flat 100; haircut grid;
    test 2024-07-01..2026-06-30; DB READ-ONLY)
  - SINGLE CHANGE: a match only enters the betting universe if ALL 17 canonical
    books have a full 1x2 quote set (3 selections, >=1 point) for that match.
  - output: full-coverage match count, per-book table, comparison to baseline.
"""
import json
import os
import re
import statistics
import sys
import time
from collections import defaultdict

import pandas as pd

# coverage tier: match needs >= MIN_FULL_BOOKS books with full 1x2 quote set
MIN_FULL_BOOKS = int(os.environ.get("MIN_FULL_BOOKS", "17"))

sys.path.insert(0, "/root/.openclaw/workspace-coding/aifootballbets")
from afbdb.connection import afb_mysql_connect  # noqa: E402

PARQUET = "/root/.openclaw/workspace-coding/aifootballbets/ml_v0/dataset_1x2.parquet"
MAP_FILE = "/root/.openclaw/workspace-coding/aifootballbets/ml_v0/bookmaker_map.json"
_TAG = f"min{MIN_FULL_BOOKS}" if MIN_FULL_BOOKS != 17 else "allbooks"
OUT_MAIN = "/root/.openclaw/workspace/subagent_results/20261121-per-book-s1-" + _TAG + ".json"
OUT_LOCAL = "/root/.openclaw/workspace-coding/subagent_results/20261121-per-book-s1-" + _TAG + ".json"
SELS = ("home", "draw", "away")
THR = 0.01
H_GRID = [0.0, 0.02, 0.04, 0.06, 0.08]
MIN_OTHER_BOOKS = 3
SPLIT = "2024-07-01"
TEST_END = "2026-07-01"


def log(m):
    print(time.strftime("[%H:%M:%S] ") + str(m), flush=True)


def is_clean_book(name):
    if name == "average":
        return False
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


def merge_series(anon_pts, named_pts):
    if not anon_pts:
        return sorted(named_pts, key=lambda x: x[0])
    if not named_pts:
        return sorted(anon_pts, key=lambda x: x[0])
    merged = {ts: o for ts, o in anon_pts}
    for ts, o in named_pts:
        if ts not in merged:
            merged[ts] = o
    return sorted(merged.items(), key=lambda x: x[0])


def flush(mid, buf, series):
    sm = series.setdefault(mid, {})
    for b, sels in buf.items():
        bm = sm.setdefault(b, {})
        for s, pts in sels.items():
            bm[s] = pts


def main():
    t0 = time.time()
    mapping = json.load(open(MAP_FILE))
    anon_to_name = mapping["anon_to_name"]
    name_to_anon = {v: k for k, v in anon_to_name.items()}
    all_books = list(anon_to_name.keys())
    N_BOOKS = len(all_books)

    df = pd.read_parquet(PARQUET)
    te = df[df.split == "test"].copy()
    te["match"] = te["match"].astype(str)
    meta = {r["match"]: {"date": r["date"], "outcome": r["outcome"]}
            for _, r in te.iterrows()}
    test_ids = set(meta)
    log(f"test matches (parquet): {len(test_ids)}")

    conn = afb_mysql_connect(ensure_schema=False)
    cur = conn.cursor()

    raw = {}
    last_id, cur_mid, buf = 0, None, {}
    n_rows = 0
    while True:
        cur.execute(
            "SELECT id, match_id, bookmaker, selection, odds, ts "
            "FROM afb_odds_history_points WHERE market='1X2' "
            "AND selection IN ('home','draw','away') AND id > %s "
            "ORDER BY id LIMIT %s", (last_id, 200_000))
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
                    flush(cur_mid, buf, raw)
                cur_mid, buf = mid, {}
            buf.setdefault(book, {}).setdefault(sel, []).append((ts, float(odds)))
    if cur_mid is not None:
        flush(cur_mid, buf, raw)
    for mid, books in raw.items():
        for b, sels in books.items():
            for s, pts in sels.items():
                pts.sort(key=lambda x: x[0])
    log(f"scan done: {n_rows} rows, {len(raw)} test matches, {time.time()-t0:.0f}s")

    canon = {}
    for mid, books in raw.items():
        cm = {}
        for book, sels in books.items():
            for s, pts in sels.items():
                cm.setdefault(book, {}).setdefault(s, pts)
        for book, sels in books.items():
            named = anon_to_name.get(book)
            if not named or named not in books:
                continue
            for s, npts in books[named].items():
                apts = cm.get(book, {}).get(s)
                merged = merge_series(apts, npts)
                cm.setdefault(book, {})[s] = merged
        for named in set(anon_to_name.values()):
            if named in books and named not in cm and name_to_anon.get(named):
                anon_key = name_to_anon[named]
                for s, pts in books[named].items():
                    cm.setdefault(anon_key, {}).setdefault(s, pts)
        canon[mid] = cm
    log(f"canonical series built ({time.time()-t0:.0f}s)")

    # ---------- coverage universe: >= MIN_FULL_BOOKS books with full 1x2 ----------
    full_cov = set()
    n_full_quotes = 0
    n_books_per_match = {}
    for mid, books in canon.items():
        nq = sum(1 for b in all_books
                 if len(books.get(b, {})) == 3 and
                 all(books[b][s] for s in SELS))
        n_books_per_match[mid] = nq
        if nq >= MIN_FULL_BOOKS:
            full_cov.add(mid)
            n_full_quotes += nq * 3
    log(f"full-coverage matches (>= {MIN_FULL_BOOKS} books): {len(full_cov)} / "
        f"{len(canon)} ({100*len(full_cov)/max(1,len(canon)):.1f}%)")

    table = []
    for xbook in all_books:
        nm = anon_to_name.get(xbook, xbook)
        bets = []
        for mid in full_cov:
            books = canon[mid]
            m = meta.get(mid)
            if not m:
                continue
            xf = books.get(xbook)
            if not xf or len(xf) != 3:
                continue
            outcome = m["outcome"]
            year = m["date"][:4]
            med = {}
            for s in SELS:
                others = [books[o][s][-1][1] for o in books
                          if o != xbook and s in books.get(o, {}) and books[o][s]]
                med[s] = statistics.median(others)
            cons = devig3(med["home"], med["draw"], med["away"])
            for s in SELS:
                ts_x, odds_x = xf[s][-1]
                if odds_x <= 1.01:
                    continue
                dev = cons[s] - 1.0 / odds_x
                if dev >= THR:
                    win = 1 if outcome == s else 0
                    bets.append((odds_x, win, year, mid, s))
        cell = {}
        for h in H_GRID:
            cell[f"h{int(h*100)}"] = settle(bets, h)
        years = sorted({b[2] for b in bets})
        cell["per_year_raw"] = {y: settle([(o, w) for o, w, yy, _, _ in bets if yy == y], 0.0)
                                for y in years}
        row = {"book": xbook, "name": nm}
        row.update(cell)
        avg_odds = sum(b[0] for b in bets) / len(bets) if bets else 0.0
        row["avg_odds"] = round(avg_odds, 3)
        table.append(row)
        log(f"{xbook} ({nm}): bets={cell['h0']['bets']} "
            f"roi={cell['h0']['roi']:+.4f} avg_odds={avg_odds:.2f}")
    log(f"per-book table done ({time.time()-t0:.0f}s)")

    table_sorted = sorted(table, key=lambda r: -r["h0"]["roi"])

    # coverage ladder: how many matches have >=k books (context for the drop)
    ladder = {}
    for k in (5, 8, 10, 12, 15, 17):
        cnt = sum(1 for nq in n_books_per_match.values() if nq >= k)
        ladder[f">={k}books"] = cnt

    out = {"task": "20261121-per-book-s1-allbooks",
           "spec": {"universe": "17 canonical merged books",
                    "filter": f">= {MIN_FULL_BOOKS} of 17 books must have full 1x2 quote set for the match",
                    "signal": "book X dev from other-books median consensus (de-vigged) >= 1%; "
                              "execute at X own price",
                    "h_grid": H_GRID, "thr": THR, "flat": 100,
                    "baseline_bia": "+9.31% (465 bets, no full-cover filter)",
                    "period": "test 2024-07-01..2026-06-30"},
           "test_matches": len(canon),
           "full_coverage_matches": len(full_cov),
           "full_coverage_pct": round(100 * len(full_cov) / max(1, len(canon)), 2),
           "coverage_ladder": ladder,
           "table_sorted_by_roi": table_sorted,
           "known_limitations": [
               "requiring all-17 coverage is a strong liquidity filter; consensus "
               "becomes near-universal so the 'other books' pool is large",
               "single locked threshold 1%; 17 books still a multiple-testing family",
               "execution at the book's own last captured quote; capture-latency not modelled",
               "1x2 only; flat 100; haircut grid only friction; DB read-only",
           ]}
    for path in (OUT_MAIN, OUT_LOCAL):
        with open(path, "w") as fh:
            json.dump(out, fh, ensure_ascii=False, indent=1, default=str)
    log(f"artifact -> {OUT_MAIN}")
    log(f"TOTAL {time.time()-t0:.0f}s")
    conn.close()


if __name__ == "__main__":
    main()
