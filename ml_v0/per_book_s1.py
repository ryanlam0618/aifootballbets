#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Per-book S1' test (task 20261119-per-book-s1).

Kris 16:51: run the S1'-style test independently for EACH of the 17 real
bookmakers using the merged canonical map.

Pre-registered (locked, one pass, no sweep — multiple-testing discipline):
  - universe: all 17 real books from bookmaker_map.json; canonical merged
    series = book_N + named per-point dedup (anon preferred); books with
    <300-match coverage still run but flagged unreliable
  - signal [per book independent]: book X's price deviates from the other
    merged-books median consensus (de-vigged prob points, excluding X itself)
    by >= 1% (locked threshold); buy the outcome where X's price is better;
    execute at X's OWN price; flat 100
  - output: 17-row table sorted by ROI + haircut {0,2,4,6,8}% + per-year
    (2024/25/26); <100 bets flagged unreliable; BIA@1% [+9.3%] as baseline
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
MAP_FILE = "/root/.openclaw/workspace-coding/aifootballbets/ml_v0/bookmaker_map.json"
OUT_MAIN = "/root/.openclaw/workspace/subagent_results/20261119-per-book-s1.json"
OUT_LOCAL = "/root/.openclaw/workspace-coding/subagent_results/20261119-per-book-s1.json"
SELS = ("home", "draw", "away")
THR = 0.01
H_GRID = [0.0, 0.02, 0.04, 0.06, 0.08]
BIA_KEYS = ("book_575", "BetInAsia")
MIN_OTHER_BOOKS = 3
SPLIT = "2024-07-01"
TEST_END = "2026-07-01"
COVERAGE_FLOOR = 300
BETS_FLOOR = 100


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


def main():
    t0 = time.time()
    mapping = json.load(open(MAP_FILE))
    anon_to_name = mapping["anon_to_name"]
    name_to_anon = {v: k for k, v in anon_to_name.items()}
    all_books = list(anon_to_name.keys())  # 17 canonical books

    df = pd.read_parquet(PARQUET)
    te = df[df.split == "test"].copy()
    te["match"] = te["match"].astype(str)
    meta = {r["match"]: {"date": r["date"], "outcome": r["outcome"]}
            for _, r in te.iterrows()}
    test_ids = set(meta)
    log(f"test matches (parquet): {len(test_ids)}")

    conn = afb_mysql_connect(ensure_schema=False)
    cur = conn.cursor()

    # ---------- scan raw series (anon + named keys separate) ----------
    raw = {}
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

    # ---------- canonical merged series (per-point dedup, anon preferred) ----------
    canon = {}
    dup_stats = defaultdict(int)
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
                before = len(apts) if apts else 0
                merged = merge_series(apts, npts)
                cm.setdefault(book, {})[s] = merged
                dup_stats[book] += (before + len(npts)) - len(merged)
        # named-without-anon: file named quotes under the anon canonical key
        for named in set(anon_to_name.values()):
            if named in books and named not in cm and name_to_anon.get(named):
                anon_key = name_to_anon[named]
                for s, pts in books[named].items():
                    cm.setdefault(anon_key, {}).setdefault(s, pts)
        canon[mid] = cm
    log(f"canonical dedup removed points: {dict(dup_stats)}")

    # per-book test coverage
    cover = defaultdict(set)
    for mid, books in canon.items():
        for b, sels in books.items():
            if sels:
                cover[b].add(mid)

    # ---------- per-book S1' signals (each book independent) ----------
    # precompute per (match, sel): consensus from ALL canonical books except X
    # -> done per book inside the loop (17 x matches x sels, cheap)
    table = []
    for xbook in all_books:
        nm = anon_to_name.get(xbook, xbook)
        bets = []
        for mid, books in canon.items():
            m = meta.get(mid)
            if not m:
                continue
            xf = books.get(xbook)
            if not xf or len(xf) != 3:
                continue
            outcome = m["outcome"]
            year = m["date"][:4]
            med = {}
            ok = True
            for s in SELS:
                others = [books[o][s][-1][1] for o in books
                          if o != xbook and s in books.get(o, {}) and books[o][s]]
                if len(others) < MIN_OTHER_BOOKS:
                    ok = False
                    break
                med[s] = statistics.median(others)
            if not ok:
                continue
            cons = devig3(med["home"], med["draw"], med["away"])
            for s in SELS:
                ts_x, odds_x = xf[s][-1]
                if odds_x <= 1.01:
                    continue
                dev = cons[s] - 1.0 / odds_x
                if dev >= THR:
                    win = 1 if outcome == s else 0
                    bets.append((odds_x, win, year, mid, s))
        row = {"book": xbook, "name": nm,
               "test_coverage_matches": len(cover.get(xbook, ())),
               "reliable_coverage": len(cover.get(xbook, ())) >= COVERAGE_FLOOR}
        cell = {}
        for h in H_GRID:
            cell[f"h{int(h*100)}"] = settle(bets, h)
        years = sorted({b[2] for b in bets})
        cell["per_year_raw"] = {y: settle([(o, w) for o, w, yy, _, _ in bets if yy == y], 0.0)
                                for y in years}
        row.update(cell)
        row["reliable_bets"] = cell["h0"]["bets"] >= BETS_FLOOR
        table.append(row)
        log(f"{xbook} ({nm}): bets={cell['h0']['bets']} roi={cell['h0']['roi']:+.4f} "
            f"cov={row['test_coverage_matches']}")
    log(f"per-book table done ({time.time()-t0:.0f}s)")

    table_sorted = sorted(table, key=lambda r: -r["h0"]["roi"])
    bia_row = next((r for r in table if r["book"] == "book_575"), None)

    out = {"task": "20261119-per-book-s1",
           "spec": {"universe": "17 canonical merged books",
                    "signal": "book X dev from other-books median consensus (de-vigged) "
                              ">= 1% (locked, no sweep); execute at X own price",
                    "h_grid": H_GRID, "thr": THR, "flat": 100,
                    "coverage_floor": COVERAGE_FLOOR, "bets_floor": BETS_FLOOR,
                    "baseline_bia": "+9.31% (465 bets, dedup rerun)",
                    "period": "test 2024-07-01..2026-06-30"},
           "dup_points_removed": dict(dup_stats),
           "table_sorted_by_roi": table_sorted,
           "known_limitations": [
               "single locked threshold (1%) per book — no sweep, but 17 books x 1 threshold "
               "still implies a multiple-testing family; <100-bet rows flagged unreliable",
               "consensus = median of other canonical books' FINAL odds (locked S1' convention)",
               "consensus-floor >=3 other books per sel (uniform condition)",
               "books with <300-match test coverage flagged unreliable_coverage",
               "execution at the book's own last captured quote; capture-latency not modelled",
               "1x2 only; flat 100; haircut grid is the only friction; DB read-only",
           ]}

    bia_ref = {"book": "book_575", "name": "BetInAsia", "roi_h0": bia_row["h0"]["roi"],
               "bets": bia_row["h0"]["bets"]} if bia_row else None
    out["baseline_bia_reference"] = bia_ref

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
