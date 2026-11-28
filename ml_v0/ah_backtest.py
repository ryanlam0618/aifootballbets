#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AH backtest (H1 follow + H2 fade), keyset-paginated scan, quarter lines skipped.
Convention (verified): (home,L) & (away,L) same string = complementary market; line from home perspective.
Settlement: home covers if (hs-as)+L > 0; away covers if (hs-as)+L < 0; ==0 push (whole lines only here).
"""
import json, os, statistics, sys, time
from collections import defaultdict

sys.path.insert(0, "/root/.openclaw/workspace-coding/aifootballbets")
from afbdb.connection import afb_mysql_connect

LOG = "/root/.openclaw/workspace-coding/aifootballbets/ml_v0/ah_backtest.log"
OUT = "/root/.openclaw/workspace/subagent_results/20261116-afb-ah-backtest.json"
BATCH = 200_000

def log(m):
    print(time.strftime("[%H:%M:%S] ") + str(m), flush=True)
    with open(LOG, "a") as f:
        f.write(time.strftime("[%H:%M:%S] ") + str(m) + "\n")

def line_type(L):
    v = float(L)
    frac = abs(v) - int(abs(v))
    if frac in (0.25, 0.75):
        return "quarter"
    if frac == 0.0:
        return "whole"
    return "half"

def main():
    conn = afb_mysql_connect(ensure_schema=False)
    cur = conn.cursor()

    opening, latest = {}, {}
    last_id, total, skipped_q = 0, 0, 0
    t0 = time.time()
    while True:
        cur.execute(
            "SELECT id, match_id, line, bookmaker, selection, odds, is_opening "
            "FROM afb_odds_history_points WHERE market='AH' "
            "AND line NOT LIKE '%%.25' AND line NOT LIKE '%%.75' AND id > %s "
            "ORDER BY id LIMIT %s", (last_id, BATCH))
        rows = cur.fetchall()
        if not rows:
            break
        for pid, mid, line, book, sel, odds, is_op in rows:
            k = (mid, line, book, sel)
            latest[k] = float(odds)
            if is_op and k not in opening:
                opening[k] = float(odds)
        last_id = rows[-1][0]
        total += len(rows)
        log(f"batch: cum {total}, id<={last_id}, {time.time()-t0:.0f}s")
    # quarter-line count (for the record)
    cur.execute("SELECT COUNT(*) FROM afb_odds_history_points WHERE market='AH' AND (line LIKE '%.25' OR line LIKE '%.75')")
    skipped_q = cur.fetchone()[0]
    keys = set(opening) & set(latest)
    log(f"scan done: {total} non-quarter rows, {skipped_q} quarter rows skipped, {len(keys)} series, {time.time()-t0:.0f}s")

    # results + league
    results = {}
    for r in iter_rows(cur, "SELECT match_id, home_score, away_score, match_date, competition_id FROM matches WHERE status='finished'"):
        if r[1] is None or r[2] is None:
            continue
        results[str(r[0])] = (int(r[1]), int(r[2]), str(r[3]), r[4])
    comp = {r[0]: r[1] for r in iter_rows(cur, "SELECT competition_id, name FROM competitions")}
    log(f"results: {len(results)}, competitions: {len(comp)}")

    # index series by (match, line, sel) -> list (book, opening, latest)
    by_mls = defaultdict(list)
    for (mid, line, book, sel) in keys:
        by_mls[(mid, line, sel)].append((book, opening[(mid, line, book, sel)], latest[(mid, line, book, sel)]))

    def settle(sel, L, hs, as_):
        margin = hs - as_
        v = margin + float(L)
        if sel == "home":
            return ("win" if v > 0 else "push" if v == 0 else "loss")
        return ("loss" if v > 0 else "push" if v == 0 else "win")

    h1_bets, h2_bets, pushes = [], [], {"h1": 0, "h2": 0}
    for (mid, line, sel), rows_ in by_mls.items():
        res = results.get(str(mid))
        if not res:
            continue
        hs, as_, mdate, compid = res
        dropped = [(b, op, la) for (b, op, la) in rows_ if la < op]
        if len(dropped) < 3:
            continue
        entry = statistics.median([la for (_, _, la) in dropped])
        lt = line_type(line)
        # H1: bet the dropping selection
        st = settle(sel, line, hs, as_)
        if st == "push":
            pushes["h1"] += 1
        else:
            h1_bets.append({"match": mid, "line": line, "sel": sel, "date": mdate,
                            "comp": comp.get(compid, "?"), "entry": round(entry, 3),
                            "ndrop": len(dropped), "win": st == "win",
                            "profit": round(100 * (entry - 1) if st == "win" else -100, 2)})
        # H2: bet the opposite side (same line string, other selection), median latest across all its books
        other = "away" if sel == "home" else "home"
        o_rows = by_mls.get((mid, line, other), [])
        if not o_rows:
            continue
        o_entry = statistics.median([la for (_, _, la) in o_rows])
        if o_entry <= 1.01:
            continue
        st2 = settle(other, line, hs, as_)
        if st2 == "push":
            pushes["h2"] += 1
        else:
            h2_bets.append({"match": mid, "line": line, "dropped": sel, "date": mdate,
                            "comp": comp.get(compid, "?"), "entry": round(o_entry, 3),
                            "ndrop": len(dropped), "win": st2 == "win",
                            "profit": round(100 * (o_entry - 1) if st2 == "win" else -100, 2)})
    del by_mls
    import gc
    gc.collect()
    log(f"h1_bets={len(h1_bets)} (push {pushes['h1']}) h2_bets={len(h2_bets)} (push {pushes['h2']})")

    def analyze(bets, label, push_n):
        if not bets:
            return {"label": label, "bets": 0}
        n = len(bets)
        wins = sum(1 for b in bets if b["win"])
        pnl = sum(b["profit"] for b in bets)
        by_league = defaultdict(lambda: [0, 0, 0.0])
        for b in bets:
            by_league[b["comp"]][0] += 1
            by_league[b["comp"]][1] += 1 if b["win"] else 0
            by_league[b["comp"]][2] += b["profit"]
        leagues = sorted(({k: {"bets": v[0], "wins": v[1], "pnl": round(v[2], 0),
                               "roi": round(v[2] / (v[0] * 100), 4)} for k, v in by_league.items()}).items(),
                         key=lambda x: x[1]["pnl"])
        by_line = defaultdict(lambda: [0, 0, 0.0])
        for b in bets:
            by_line[b["line"]][0] += 1
            by_line[b["line"]][1] += 1 if b["win"] else 0
            by_line[b["line"]][2] += b["profit"]
        by_year = defaultdict(float)
        for b in bets:
            by_year[b["date"][:4]] += b["profit"]
        streak = cur_s = 0
        for b in sorted(bets, key=lambda x: x["date"]):
            cur_s = cur_s + 1 if not b["win"] else 0
            streak = max(streak, cur_s)
        return {"label": label, "bets": n, "wins": wins,
                "win_rate": round(wins / n, 4), "roi": round(pnl / (n * 100), 4),
                "final_flat_1w": round(10000 + pnl, 0), "pushes_excluded": push_n,
                "max_single_win": max(b["profit"] for b in bets),
                "max_single_loss": min(b["profit"] for b in bets),
                "max_losing_streak": streak,
                "worst6_leagues": [(k, v["bets"], v["pnl"], v["roi"]) for k, v in leagues[:6]],
                "best6_leagues": [(k, v["bets"], v["pnl"], v["roi"]) for k, v in leagues[-6:]],
                "by_line": {k: {"bets": v[0], "win_rate": round(v[1] / v[0], 4), "pnl": round(v[2], 0)}
                            for k, v in sorted(by_line.items(), key=lambda x: float(x[0]))},
                "pnl_by_year": {k: round(v, 0) for k, v in sorted(by_year.items())}}

    summary = {"task": "20261116-afb-ah-backtest", "status": "completed",
               "generated_at": time.strftime("%F %T"),
               "note": "AH: quarter lines skipped (half-win complexity); whole-line pushes refunded & excluded from ROI",
               "spec": {"signal": ">=3 books latest<opening on same (match,line,selection)",
                        "h1": "bet dropping selection @ median latest",
                        "h2": "bet opposite side (same line string) @ median latest across its books",
                        "stake": "flat 100 (1% of 10k)"},
               "scan": {"non_quarter_rows": total, "quarter_rows_skipped": skipped_q,
                        "series": len(keys), "finished_matches": len(results)},
               "h1": analyze(h1_bets, "AH H1 follow drops (>=3)", pushes["h1"]),
               "h2": analyze(h2_bets, "AH H2 fade drops (>=3)", pushes["h2"])}
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w") as f:
        json.dump(summary, f, ensure_ascii=False, indent=1)
    log("ARTIFACT: " + OUT)
    for side in ("h1", "h2"):
        a = summary[side]
        log(f"{side}: bets={a['bets']} winrate={a['win_rate']} roi={a['roi']} final={a['final_flat_1w']} maxwin={a['max_single_win']} streak={a['max_losing_streak']}")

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
