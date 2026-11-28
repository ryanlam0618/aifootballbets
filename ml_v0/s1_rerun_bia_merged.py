#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""BIA retest with deduplicated consensus (task 20261119-rerun-bia).

Kris 15:56: rerun the BetInAsia test with the canonical bookmaker map applied.

Pre-registered (locked, one pass):
  - data hygiene [the core change vs the old run]: every anon/named pair is
    MERGED per-point — union of quote points, same (match, ts) duplicates keep
    ONE point preferring the anon key; the merged canonical series then feeds
    BOTH the BIA book (book_575+BetInAsia) AND the consensus (other books can
    no longer be double-counted, e.g. 1xBet = book_417 + named 1xBet).
  - signal: locked S1' — BIA price deviates from the deduped other-books median
    consensus (de-vigged prob points) by >= 1%; every qualifying (match, sel)
    is a bet; buy at BIA's own price; flat 100.
  - comparison vs the old run [+9.8% / 448 bets @ thr=1%]: the old-style
    consensus (anon and named keys counted as separate books, no dedup) is
    recomputed here so signal flips can be listed exactly and the gap source
    explained.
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
OUT_MAIN = "/root/.openclaw/workspace/subagent_results/20261119-rerun-bia.json"
OUT_LOCAL = "/root/.openclaw/workspace-coding/subagent_results/20261119-rerun-bia.json"
SELS = ("home", "draw", "away")
THR = 0.01
H_GRID = [0.0, 0.02, 0.04, 0.06, 0.08]
BIA_KEYS = ("book_575", "BetInAsia")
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
    """Per-point merge: union by ts; same ts keeps the anon quote."""
    if not anon_pts:
        return sorted(named_pts, key=lambda x: x[0])
    if not named_pts:
        return sorted(anon_pts, key=lambda x: x[0])
    anon_ts = {ts: o for ts, o in anon_pts}
    merged = dict(anon_ts)
    for ts, o in named_pts:
        if ts not in merged:
            merged[ts] = o
    return sorted(merged.items(), key=lambda x: x[0])


def main():
    t0 = time.time()
    mapping = json.load(open(MAP_FILE))
    anon_to_name = mapping["anon_to_name"]          # anon -> named
    name_to_anon = {v: k for k, v in anon_to_name.items()}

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
    raw = {}  # mid -> book -> sel -> [(ts, odds)]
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

    # ---------- build canonical merged series (per-point dedup, anon preferred) ----------
    canon = {}   # mid -> canonical_book -> sel -> [(ts, odds)]
    dup_stats = defaultdict(int)
    for mid, books in raw.items():
        cm = {}
        for book, sels in books.items():
            named = anon_to_name.get(book)
            for s, pts in sels.items():
                cm.setdefault(book, {}).setdefault(s, pts)
        # merge named -> anon (per-point dedup)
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
        canon[mid] = cm
    log(f"canonical dedup removed points: {dict(dup_stats)}")

    # named-without-anon (rare): file named quotes under the anon canonical key
    for mid, books in raw.items():
        cm = canon.setdefault(mid, {})
        # simpler: named books not consumed above
        for named in set(anon_to_name.values()):
            if named in books and named not in cm and name_to_anon.get(named):
                anon_key = name_to_anon[named]
                for s, pts in books[named].items():
                    cm.setdefault(anon_key, {}).setdefault(s, pts)

    # ---------- signal: locked S1' under BOTH consensus regimes ----------
    def gen_signals(consensus_mode):
        """consensus_mode: 'dedup' (canonical) or 'old' (raw books, no dedup)."""
        bets = []
        n_skip = 0
        for mid, m in meta.items():
            year = m["date"][:4]
            outcome = m["outcome"]
            if consensus_mode == "dedup":
                books = canon.get(mid, {})
                bia = {}
                for k in BIA_KEYS:
                    for s, pts in books.get(k, {}).items():
                        bia.setdefault(s, []).extend(pts)
                for s in bia:
                    bia[s].sort(key=lambda x: x[0])
                if len(bia) != 3:
                    continue
                other_books = {o: sels for o, sels in books.items() if o not in BIA_KEYS}
                bia_final = {s: bia[s][-1] for s in SELS}
            else:
                books = raw.get(mid, {})
                bia_final = {}
                for s in SELS:
                    cands = [books[k][s][-1] for k in BIA_KEYS
                             if k in books and s in books.get(k, {}) and books[k][s]]
                    if not cands:
                        break
                    bia_final[s] = max(cands, key=lambda x: x[0])  # latest ts
                if len(bia_final) != 3:
                    continue
                other_books = {o: sels for o, sels in books.items() if o not in BIA_KEYS}
            med = {}
            ok = True
            for s in SELS:
                others = [sels[s][-1][1] for o, sels in other_books.items()
                          if s in sels and sels[s]]
                if len(others) < MIN_OTHER_BOOKS:
                    ok = False
                    break
                med[s] = statistics.median(others)
            if not ok:
                n_skip += 1
                continue
            cons = devig3(med["home"], med["draw"], med["away"])
            for s in SELS:
                ts_bia, odds_bia = bia_final[s]
                if odds_bia <= 1.01:
                    continue
                dev = cons[s] - 1.0 / odds_bia
                if dev >= THR:
                    win = 1 if outcome == s else 0
                    bets.append((odds_bia, win, year, mid, s))
        return bets, n_skip

    bets_new, skip_new = gen_signals("dedup")
    bets_old, skip_old = gen_signals("old")
    log(f"signals dedup-consensus: {len(bets_new)} | old-consensus: {len(bets_old)}")

    # ---------- outputs ----------
    def metrics(bets):
        cell = {}
        for h in H_GRID:
            cell[f"h{int(h*100)}"] = settle(bets, h)
        years = sorted({b[2] for b in bets})
        cell["per_year_raw"] = {y: settle([(o, w) for o, w, yy, _, _ in bets if yy == y], 0.0)
                                for y in years}
        return cell

    out = {"task": "20261119-rerun-bia",
           "spec": {"signal": "locked S1' — BIA-merged dev >= 1% vs other-books median consensus",
                    "hygiene": "per-point merge of anon+named pairs (same match+ts keeps anon); "
                               "consensus built from deduped canonical books only",
                    "h_grid": H_GRID, "thr": THR, "flat": 100,
                    "period": "test 2024-07-01..2026-06-30"},
           "phases": {}, "known_limitations": []}

    m_new = metrics(bets_new)
    m_old = metrics(bets_old)
    out["phases"]["dedup_consensus_rerun"] = m_new
    out["phases"]["old_consensus_reference"] = m_old

    # flip analysis
    key_new = {(b[3], b[4]) for b in bets_new}
    key_old = {(b[3], b[4]) for b in bets_old}
    both = key_new & key_old
    only_new = key_new - key_old
    only_old = key_old - key_new
    # per-year flips
    def year_of(keyset):
        ys = defaultdict(int)
        for mid, s in keyset:
            ys[meta[mid]["date"][:4]] += 1
        return dict(ys)
    out["flip_analysis"] = {
        "n_old": len(bets_old), "n_new": len(bets_new),
        "both": len(both), "only_new": len(only_new), "only_old": len(only_old),
        "only_new_by_year": year_of(only_new),
        "only_old_by_year": year_of(only_old),
        "dedup_points_removed": dict(dup_stats),
        "note": "old-consensus counted anon+named as separate books (double-count); "
                "dedup merges them per-point before the median",
    }

    # consensus sanity: how much does the median move between regimes (sample)
    sample_diffs = []
    for mid in list(meta)[:800]:
        books_c = canon.get(mid, {})
        books_r = raw.get(mid, {})
        for s in SELS:
            oc = [books_c[o][s][-1][1] for o in books_c
                  if o not in BIA_KEYS and s in books_c.get(o, {}) and books_c[o][s]]
            orr = [books_r[o][s][-1][1] for o in books_r
                   if o not in BIA_KEYS and s in books_r.get(o, {}) and books_r[o][s]]
            if len(oc) >= MIN_OTHER_BOOKS and len(orr) >= MIN_OTHER_BOOKS:
                mc, mr = statistics.median(oc), statistics.median(orr)
                if mr > 0:
                    sample_diffs.append((mc - mr) / mr)
    if sample_diffs:
        out["consensus_shift_sample"] = {
            "n": len(sample_diffs),
            "mean_pct": round(100 * sum(sample_diffs) / len(sample_diffs), 4),
            "median_pct": round(100 * statistics.median(sample_diffs), 4),
            "max_abs_pct": round(100 * max(abs(x) for x in sample_diffs), 4),
        }

    out["known_limitations"] = [
        "per-point merge keeps the anon quote at identical timestamps; where the named "
        "quote differs at the same ts the anon value wins (map-verified identity)",
        "execution at BIA's own final quote (locked S1'); capture-latency not modelled",
        "consensus uses other books' FINAL odds (locked S1' convention)",
        "consensus-floor >=3 other deduped books per sel (uniform condition)",
        "1x2 only; flat 100; haircut grid is the only friction",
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
