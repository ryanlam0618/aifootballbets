#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build ML dataset for auto-bets research.
Rows: one per (match, selection) for market 1X2, odds-derived features + Elo + meta + label.
Train: matches < 2024-07-01. Test: >= 2024-07-01 (24-25 + 25-26 seasons).
Output: /root/.openclaw/workspace-coding/aifootballbets/ml_v0/dataset_1x2.parquet
"""
import json, os, statistics, sys, time
from collections import defaultdict

sys.path.insert(0, "/root/.openclaw/workspace-coding/aifootballbets")
from afbdb.connection import afb_mysql_connect

LOG = "/root/.openclaw/workspace-coding/aifootballbets/ml_v0/build_dataset.log"
OUT = "/root/.openclaw/workspace-coding/aifootballbets/ml_v0/dataset_1x2.parquet"
BATCH = 200_000
SPLIT_DATE = "2024-07-01"

def log(m):
    print(time.strftime("[%H:%M:%S] ") + str(m), flush=True)
    with open(LOG, "a") as f:
        f.write(time.strftime("[%H:%M:%S] ") + str(m) + "\n")

def main():
    conn = afb_mysql_connect(ensure_schema=False)
    cur = conn.cursor()

    # 1. matches (finished) — results + date + competition
    matches = {}
    cur.execute("SELECT match_id, home_team_id, away_team_id, home_score, away_score, match_date, competition_id "
                "FROM matches WHERE status='finished' AND home_score IS NOT NULL AND away_score IS NOT NULL "
                "AND match_date >= '2015-01-01' ORDER BY match_date, match_id")
    for mid, ht, at, hs, as_, md, comp in cur.fetchall():
        matches[str(mid)] = {"ht": ht, "at": at, "hs": int(hs), "as": int(as_), "date": str(md), "comp": comp}
    log(f"matches: {len(matches)}")

    # 2. Elo (rolling, computed in date order; elo recorded BEFORE each match)
    elo = defaultdict(lambda: 1500.0)
    K, HOME_ADV = 32.0, 60.0
    ordered = sorted(matches.items(), key=lambda x: (x[1]["date"], x[0]))
    for mid, m in ordered:
        m["elo_h"], m["elo_a"] = elo[m["ht"]], elo[m["at"]]
        exp_h = 1 / (1 + 10 ** ((elo[m["at"]] - elo[m["ht"]] - HOME_ADV) / 400))
        act = 1.0 if m["hs"] > m["as"] else (0.5 if m["hs"] == m["as"] else 0.0)
        delta = K * (act - exp_h)
        elo[m["ht"]] += delta
        elo[m["at"]] -= delta
    log("elo computed")

    # 3. competitions map
    comp = {r[0]: r[1] for r in iter_rows(cur, "SELECT competition_id, name FROM competitions")}

    # 4. streaming scan of 1x2 points -> per (match, sel) book-level stats
    # per (match, book, sel): opening(first is_opening), latest, min, max, count
    # then per (match, sel): aggregate features
    match_stats = defaultdict(dict)  # match -> book -> sel -> dict
    cur_match, buf, seen_max = None, {}, 0
    match_max = {}
    for r in iter_rows(cur, "SELECT match_id, MAX(id) FROM afb_odds_history_points WHERE market='1X2' GROUP BY match_id"):
        match_max[str(r[0])] = r[1]
    log(f"match_max: {len(match_max)}")

    rows_out = []

    def finalize(mid, buf):
        if not buf:
            return
        m = matches.get(str(mid))
        if not m:
            return
        by_sel = defaultdict(dict)
        for (book, sel), rec in buf.items():
            op, la, mn, mx, cnt = rec
            if op is None:
                continue
            by_sel[sel][book] = (op, la, mn, mx, cnt)
        if set(by_sel.keys()) != {"home", "draw", "away"}:
            return
        # per-sel features
        feat = {"match": str(mid), "date": m["date"], "league": comp.get(m["comp"], "?"),
                "season": m["date"][:4], "elo_h": round(m["elo_h"], 1), "elo_a": round(m["elo_a"], 1),
                "elo_diff": round(m["elo_h"] - m["elo_a"], 1)}
        hs, as_ = m["hs"], m["as"]
        outcome = "home" if hs > as_ else ("draw" if hs == as_ else "away")
        imp_sums = []
        for sel in ("home", "draw", "away"):
            rows_ = list(by_sel[sel].values())
            ops = [r[0] for r in rows_]
            las = [r[1] for r in rows_]
            mins = [r[2] for r in rows_]
            maxs = [r[3] for r in rows_]
            cnts = [r[4] for r in rows_]
            op_med = statistics.median(ops)
            la_med = statistics.median(las)
            feat[f"n_books_{sel}"] = len(rows_)
            feat[f"open_med_{sel}"] = round(op_med, 3)
            feat[f"latest_med_{sel}"] = round(la_med, 3)
            feat[f"latest_min_{sel}"] = round(min(las), 3)
            feat[f"latest_max_{sel}"] = round(max(las), 3)
            feat[f"drop_pct_{sel}"] = round(1 - la_med / op_med, 4) if op_med else 0
            feat[f"books_drop_{sel}"] = sum(1 for b, (op, la, *_ ) in by_sel[sel].items() if la < op)
            feat[f"books_rose_{sel}"] = sum(1 for b, (op, la, *_ ) in by_sel[sel].items() if la > op)
            feat[f"path_min_{sel}"] = round(min(mins), 3)
            feat[f"path_max_{sel}"] = round(max(maxs), 3)
            feat[f"path_cnt_med_{sel}"] = statistics.median(cnts)
            # dispersion of latest implied probs across books
            imps = [1 / la for la in las]
            feat[f"disp_{sel}"] = round(statistics.pstdev(imps), 5) if len(imps) > 1 else 0
            feat[f"best_latest_{sel}"] = round(max(las), 3)
            feat[f"imp_sum_{sel}"] = round(sum(imps), 4)
            imp_sums.append(sum(imps) / len(imps))
        # 3-way de-vig consensus from median odds
        raw = {sel: 1 / feat[f"latest_med_{sel}"] for sel in ("home", "draw", "away")}
        s = sum(raw.values())
        for sel in ("home", "draw", "away"):
            feat[f"cons_prob_{sel}"] = round(raw[sel] / s, 5)
        # best-price deviation vs consensus (Kaunitz signal)
        for sel in ("home", "draw", "away"):
            feat[f"dev_best_{sel}"] = round(feat[f"cons_prob_{sel}"] - 1 / feat[f"best_latest_{sel}"], 5)
        feat["overround"] = round(s, 4)
        feat["outcome"] = outcome
        rows_out.append(feat)

    # streaming scan
    last_id, cur_match, buf, seen_max, total_n = 0, None, {}, 0, 0
    t0 = time.time()
    while True:
        cur.execute(
            "SELECT id, match_id, bookmaker, selection, odds, is_opening "
            "FROM afb_odds_history_points WHERE market='1X2' "
            "AND selection IN ('home','draw','away') AND id > %s "
            "ORDER BY id LIMIT %s", (last_id, BATCH))
        rows = cur.fetchall()
        if not rows:
            break
        for pid, mid, book, sel, odds, is_op in rows:
            mid = str(mid)
            if mid != cur_match:
                if cur_match is not None:
                    if seen_max >= match_max.get(cur_match, 0):
                        finalize(cur_match, buf)
                    buf = {}
                cur_match, seen_max = mid, 0
            k = (book, sel)
            la = float(odds)
            rec = buf.get(k)
            if rec is None:
                buf[k] = [la if is_op else None, la, la, la, 1]
            else:
                if rec[0] is None and is_op:
                    rec[0] = la
                rec[1] = la
                rec[2] = min(rec[2], la)
                rec[3] = max(rec[3], la)
                rec[4] += 1
            seen_max = max(seen_max, pid)
            last_id = pid
            total_n += 1
        if total_n % 1000000 < len(rows):
            log(f"scan {total_n} rows, {time.time()-t0:.0f}s, matches done {len(rows_out)}")
    if cur_match is not None and seen_max >= match_max.get(cur_match, 0):
        finalize(cur_match, buf)
    log(f"scan done: {len(rows_out)} match-rows, {time.time()-t0:.0f}s")

    # 5. save
    import pandas as pd
    df = pd.DataFrame(rows_out)
    df["split"] = df["date"].apply(lambda d: "test" if d >= SPLIT_DATE else "train")
    df.to_parquet(OUT, index=False)
    log(f"saved {OUT}: {len(df)} rows; train={sum(df.split=='train')} test={sum(df.split=='test')}")

def iter_rows(cur, sql):
    cur.execute(sql)
    while True:
        rows = cur.fetchmany(50000)
        if not rows:
            break
        for r in rows:
            yield r

if __name__ == "__main__":
    main()
