#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""H1 backtest (main-agent takeover version).
SQL: keyset-paginated PK-order scan (no window functions, no materialization).
H1 signal (pre-registered): >=3 bookmakers with latest < opening on same (match, selection)
  -> bet at MEDIAN latest among droppers, flat 100 stake (+ compounded variant).
Settlement: matches table (finished only). API-era data only (points table).
"""
import json, os, statistics, sys, time
from collections import defaultdict

sys.path.insert(0, "/root/.openclaw/workspace-coding/aifootballbets")
from afbdb.connection import afb_mysql_connect

LOG = "/root/.openclaw/workspace-coding/aifootballbets/ml_v0/h1_main.log"
BATCH = 200_000
OUT = "/root/.openclaw/workspace/subagent_results/20261116-afb-h1-backtest.json"

def log(msg):
    line = time.strftime("[%H:%M:%S] ") + str(msg)
    print(line, flush=True)
    with open(LOG, "a") as f:
        f.write(line + "\n")

def main():
    conn = afb_mysql_connect(ensure_schema=False)
    conn.ping(reconnect=True)
    cur = conn.cursor()

    # ---- Pass 1: keyset scan of 1x2 points ----
    opening = {}   # (match,book,sel) -> opening odds (earliest is_opening)
    latest = {}    # (match,book,sel) -> latest odds
    last_id, total, n_batch = 0, 0, 0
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
            k = (mid, book, sel)
            latest[k] = float(odds)
            if is_op and k not in opening:
                opening[k] = float(odds)
        last_id = rows[-1][0]
        total += len(rows)
        n_batch += 1
        log(f"batch {n_batch}: +{len(rows)} (cum {total}, id<={last_id}, {time.time()-t0:.0f}s)")
    keys = set(opening) & set(latest)
    log(f"scan done: {total} rows, {len(keys)} series with opening+latest, {time.time()-t0:.0f}s")

    # ---- Pass 2: results ----
    cur.execute("SELECT match_id, home_score, away_score, match_date FROM matches WHERE status='finished'")
    results = {}
    skipped_null = 0
    for r in cur.fetchall():
        if r[1] is None or r[2] is None:
            skipped_null += 1
            continue
        results[str(r[0])] = (int(r[1]), int(r[2]), str(r[3]))
    log(f"results loaded: {len(results)} finished matches ({skipped_null} skipped NULL-score)")

    # ---- Pass 3: build signals ----
    per_ms = defaultdict(dict)  # match -> sel -> list of (book, opening, latest)
    for (mid, book, sel) in keys:
        k = (mid, book, sel)
        per_ms[mid][sel] = per_ms[mid].get(sel, []) + [(book, opening[k], latest[k])]

    def outcome(hs, as_, sel):
        if hs > as_: return {"home": True, "draw": False, "away": False}
        if hs == as_: return {"home": False, "draw": True, "away": False}
        return {"home": False, "draw": False, "away": True}

    def run_grid(min_drop):
        bets = []
        for mid, sels in per_ms.items():
            res = results.get(str(mid))
            if not res:
                continue
            hs, as_, mdate = res
            out = outcome(hs, as_, "home")  # framework
            for sel, bookrows in sels.items():
                dropped = [(b, op, la) for (b, op, la) in bookrows if la < op]
                if len(dropped) < min_drop:
                    continue
                entries = sorted(la for (_, _, la) in dropped)
                entry = statistics.median(entries)
                if entry <= 1.01:
                    continue
                win = outcome(hs, as_, sel)[sel]
                bets.append({"match": mid, "sel": sel, "entry": entry, "ndrop": len(dropped),
                             "win": bool(win), "date": mdate,
                             "profit_flat": round(100 * (entry - 1) if win else -100, 2)})
        return bets

    def summarize(bets, label):
        if not bets:
            return {"label": label, "bets": 0}
        n = len(bets)
        wins = sum(1 for b in bets if b["win"])
        pnl_flat = sum(b["profit_flat"] for b in bets)
        # compounded 1% of current bankroll
        bank, bankc = 10000.0, 10000.0
        for b in sorted(bets, key=lambda x: x["date"]):
            stake_c = bankc * 0.01
            bankc += (stake_c * (b["entry"] - 1)) if b["win"] else -stake_c
            bank += b["profit_flat"] * 0  # flat handled separately below
        pnl_by_year = defaultdict(float)
        for b in bets:
            pnl_by_year[b["date"][:4]] += b["profit_flat"]
        buckets = defaultdict(lambda: [0, 0, 0.0])
        for b in bets:
            e = b["entry"]
            bk = "<1.5" if e < 1.5 else "1.5-2" if e < 2 else "2-3" if e < 3 else "3-6" if e < 6 else ">=6"
            buckets[bk][0] += 1
            buckets[bk][1] += 1 if b["win"] else 0
            buckets[bk][2] += b["profit_flat"]
        return {"label": label, "bets": n, "wins": wins, "win_rate": round(wins / n, 4),
                "roi_flat": round(pnl_flat / (n * 100), 4),
                "final_flat_1w": round(10000 + pnl_flat, 0),
                "final_compound_1pct": round(bankc, 0),
                "pnl_by_year": {k: round(v, 0) for k, v in sorted(pnl_by_year.items())},
                "buckets": {k: {"bets": v[0], "wins": v[1], "pnl": round(v[2], 0)} for k, v in sorted(buckets.items())}}

    results_out = {}
    for md in (3, 2, 4, 5):
        bets = run_grid(md)
        results_out[f"min_drop_{md}"] = summarize(bets, f">={md} books drop")
        log(f"grid >={md}: {len(bets)} bets")

    summary = {"task": "20261116-afb-h1-backtest", "status": "completed",
               "generated_at": time.strftime("%F %T"),
               "spec": {"signal": ">=N bookmakers latest<opening on same (match,selection)",
                        "entry": "median latest among droppers", "stake": "flat 100 (1% of 10k)",
                        "primary": "min_drop_3", "data": "afb_odds_history_points (API-era) + matches"},
               "results": results_out,
               "scan": {"rows": total, "series": len(keys), "finished_matches": len(results)}}
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w") as f:
        json.dump(summary, f, ensure_ascii=False, indent=1)
    log("ARTIFACT WRITTEN: " + OUT)
    p = summary["results"]["min_drop_3"]
    log(f"H1(>=3): bets={p['bets']} winrate={p.get('win_rate')} roi={p.get('roi_flat')} final_flat={p.get('final_flat_1w')} compound={p.get('final_compound_1pct')}")

if __name__ == "__main__":
    main()
