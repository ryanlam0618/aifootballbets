#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""H2-probe (exploratory, clearly labeled): >=3 books DROP selection S -> dutch-bet the OTHER
two selections at their median latest prices (equal-return stakes, total 100)."""
import json, os, statistics, sys, time
from collections import defaultdict

sys.path.insert(0, "/root/.openclaw/workspace-coding/aifootballbets")
from afbdb.connection import afb_mysql_connect

LOG = "/root/.openclaw/workspace-coding/aifootballbets/ml_v0/h2_probe.log"
OUT = "/root/.openclaw/workspace/subagent_results/20261116-afb-h2-probe.json"
BATCH = 200_000
OTHER = {"home": ["draw", "away"], "draw": ["home", "away"], "away": ["home", "draw"]}

def log(m):
    print(time.strftime("[%H:%M:%S] ") + str(m), flush=True)

def outcome(hs, as_, sel):
    return {"home": hs > as_, "draw": hs == as_, "away": hs < as_}[sel]

def main():
    conn = afb_mysql_connect(ensure_schema=False)
    cur = conn.cursor()
    opening, latest = {}, {}
    last_id, total = 0, 0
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
    log(f"scan: {total} rows")

    per_ms = defaultdict(lambda: defaultdict(list))
    for (mid, book, sel), la in latest.items():
        op = opening.get((mid, book, sel))
        if op is not None:
            per_ms[mid][sel].append((book, op, la))

    results = {}
    cur.execute("SELECT match_id, home_score, away_score, match_date FROM matches WHERE status='finished'")
    for r in cur.fetchall():
        if r[1] is None or r[2] is None:
            continue
        results[str(r[0])] = (int(r[1]), int(r[2]), str(r[3]))
    log(f"results: {len(results)}")

    def dutch(o1, o2, total_stake=100.0):
        s1 = total_stake * (1 / o1) / (1 / o1 + 1 / o2)
        return s1, total_stake - s1

    bets = []
    for md, sels in per_ms.items():
        res = results.get(str(md))
        if not res:
            continue
        hs, as_, mdate = res
        for sel, rows_ in sels.items():
            dropped = [(b, op, la) for (b, op, la) in rows_ if la < op]
            if len(dropped) < 3:
                continue
            others = OTHER[sel]
            entries = {}
            ok = True
            for o in others:
                o_las = [la for (b, op, la) in sels.get(o, []) ]
                if not o_las:
                    ok = False
                    break
                m = statistics.median(o_las)
                if m <= 1.01:
                    ok = False
                    break
                entries[o] = m
            if not ok:
                continue
            s1, s2 = dutch(entries[others[0]], entries[others[1]])
            win1 = outcome(hs, as_, others[0])
            win2 = outcome(hs, as_, others[1])
            ret = (s1 * entries[others[0]]) if win1 else ((s2 * entries[others[1]]) if win2 else 0.0)
            profit = ret - 100.0
            bets.append({"match": md, "dropped": sel, "date": mdate,
                         "o1": entries[others[0]], "o2": entries[others[1]],
                         "win": bool(win1 or win2), "profit": round(profit, 2)})

    n = len(bets)
    wins = sum(1 for b in bets if b["win"])
    pnl = sum(b["profit"] for b in bets)
    by_year = defaultdict(float)
    for b in bets:
        by_year[b["date"][:4]] += b["profit"]
    summary = {"task": "20261116-afb-h2-probe", "status": "completed",
               "note": "EXPLORATORY PROBE (not pre-registered): invert H1 — dutch other two selections",
               "bets": n, "wins": wins, "win_rate": round(wins / n, 4) if n else None,
               "roi": round(pnl / (n * 100), 4) if n else None,
               "final_flat_1w": round(10000 + pnl, 0) if n else None,
               "pnl_by_year": {k: round(v, 0) for k, v in sorted(by_year.items())}}
    with open(OUT, "w") as f:
        json.dump(summary, f, ensure_ascii=False, indent=1)
    log("H2-probe: " + json.dumps({k: summary[k] for k in ("bets", "win_rate", "roi", "final_flat_1w")}))
    log("ARTIFACT: " + OUT)

if __name__ == "__main__":
    main()
