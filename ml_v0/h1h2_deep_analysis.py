#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Deep analysis: H1 (follow drops) + H2 (dutch fade), min_drop=3.
Adds: per-league pnl, max win/loss, top bets, per-selection, losing streaks."""
import json, os, statistics, sys, time
from collections import defaultdict

sys.path.insert(0, "/root/.openclaw/workspace-coding/aifootballbets")
from afbdb.connection import afb_mysql_connect

LOG = "/root/.openclaw/workspace-coding/aifootballbets/ml_v0/deep_analysis.log"
OUT = "/root/.openclaw/workspace/subagent_results/20261116-afb-h1h2-deep.json"
BATCH = 200_000
OTHER = {"home": ["draw", "away"], "draw": ["home", "away"], "away": ["home", "draw"]}

def log(m):
    print(time.strftime("[%H:%M:%S] ") + str(m), flush=True)
    with open(LOG, "a") as f:
        f.write(time.strftime("[%H:%M:%S] ") + str(m) + "\n")

def outcome(hs, as_, sel):
    return {"home": hs > as_, "draw": hs == as_, "away": hs < as_}[sel]

def main():
    conn = afb_mysql_connect(ensure_schema=False)
    cur = conn.cursor()

    # 1. scan points (keyset pagination)
    opening, latest = {}, {}
    last_id, total = 0, 0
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
    log(f"scan: {total} rows, {len(set(opening) & set(latest))} series, {time.time()-t0:.0f}s")

    # 2. results
    results = {}
    cur.execute("SELECT match_id, home_score, away_score, match_date FROM matches WHERE status='finished'")
    for r in cur.fetchall():
        if r[1] is None or r[2] is None:
            continue
        results[str(r[0])] = (int(r[1]), int(r[2]), str(r[3]))
    log(f"results: {len(results)}")

    # 3. league map (matches.competition_id -> competitions.name)
    league = {}
    cur.execute("SELECT competition_id, name FROM competitions")
    comp = {r[0]: r[1] for r in cur.fetchall()}
    cur.execute("SELECT match_id, competition_id FROM matches")
    for r in cur.fetchall():
        nm = comp.get(r[1])
        if nm:
            league[str(r[0])] = nm
    log(f"league map: {len(league)}")

    # 4. build per-match series
    per_ms = defaultdict(lambda: defaultdict(list))
    for (mid, book, sel), la in latest.items():
        op = opening.get((mid, book, sel))
        if op is not None:
            per_ms[mid][sel].append((book, op, la))

    # 5. H1 + H2 bet lists (min_drop=3)
    h1_bets, h2_bets = [], []
    for mid, sels in per_ms.items():
        res = results.get(str(mid))
        if not res:
            continue
        hs, as_, mdate = res
        lg = league.get(str(mid), "?")
        for sel, rows_ in sels.items():
            dropped = [(b, op, la) for (b, op, la) in rows_ if la < op]
            if len(dropped) < 3:
                continue
            entry = statistics.median([la for (_, _, la) in dropped])
            if entry <= 1.01:
                continue
            win = outcome(hs, as_, sel)
            h1_bets.append({"match": mid, "sel": sel, "league": lg, "date": mdate,
                            "entry": round(entry, 3), "ndrop": len(dropped),
                            "win": bool(win), "profit": round(100 * (entry - 1) if win else -100, 2)})
            # H2: dutch other two at median latest
            others = OTHER[sel]
            entries, ok = {}, True
            for o in others:
                o_las = [la for (_, _, la) in sels.get(o, [])]
                if not o_las:
                    ok = False
                    break
                m = statistics.median(o_las)
                if m <= 1.01:
                    ok = False
                    break
                entries[o] = round(m, 3)
            if not ok:
                continue
            s1 = 100 * (1 / entries[others[0]]) / (1 / entries[others[0]] + 1 / entries[others[1]])
            s2 = 100 - s1
            w1, w2 = outcome(hs, as_, others[0]), outcome(hs, as_, others[1])
            ret = s1 * entries[others[0]] if w1 else (s2 * entries[others[1]] if w2 else 0.0)
            h2_bets.append({"match": mid, "dropped": sel, "league": lg, "date": mdate,
                            "o1": entries[others[0]], "o2": entries[others[1]],
                            "win": bool(w1 or w2), "profit": round(ret - 100, 2)})
    log(f"h1_bets={len(h1_bets)} h2_bets={len(h2_bets)}")
    del opening, latest, per_ms
    import gc
    gc.collect()
    log("memory cleaned")

    # 6. analysis helpers
    def analyze(bets, label):
        if not bets:
            return {"label": label, "bets": 0}
        n = len(bets)
        wins = sum(1 for b in bets if b["win"])
        pnl = sum(b["profit"] for b in bets)
        by_league = defaultdict(lambda: [0, 0, 0.0])
        for b in bets:
            by_league[b["league"]][0] += 1
            by_league[b["league"]][1] += 1 if b["win"] else 0
            by_league[b["league"]][2] += b["profit"]
        leagues = sorted(({k: {"bets": v[0], "wins": v[1], "pnl": round(v[2], 0),
                               "roi": round(v[2] / (v[0] * 100), 4)} for k, v in by_league.items()}).items(),
                         key=lambda x: x[1]["pnl"])
        by_sel = defaultdict(lambda: [0, 0, 0.0])
        for b in bets:
            s = b.get("sel") or b.get("dropped")
            by_sel[s][0] += 1
            by_sel[s][1] += 1 if b["win"] else 0
            by_sel[s][2] += b["profit"]
        srt = sorted(bets, key=lambda x: x["profit"])
        streak, cur_s, best_s = 0, 0, 0
        prev_streak, max_lo, max_wo = 0, 0, 0
        for b in sorted(bets, key=lambda x: (x["date"],)):
            if not b["win"]:
                cur_s += 1
                max_lo = max(max_lo, cur_s)
            else:
                prev_streak = max(prev_streak, cur_s)
                cur_s = 0
        by_year = defaultdict(float)
        for b in bets:
            by_year[b["date"][:4]] += b["profit"]
        return {"label": label, "bets": n, "wins": wins, "win_rate": round(wins / n, 4),
                "roi": round(pnl / (n * 100), 4), "final_flat_1w": round(10000 + pnl, 0),
                "max_single_win": max(b["profit"] for b in bets),
                "max_single_loss": min(b["profit"] for b in bets),
                "top5_wins": sorted(bets, key=lambda x: -x["profit"])[:5],
                "top5_losses": sorted(bets, key=lambda x: x["profit"])[:5],
                "worst8_leagues": leagues[:8],
                "best8_leagues": leagues[-8:],
                "per_selection": {k: {"bets": v[0], "win_rate": round(v[1] / v[0], 4), "pnl": round(v[2], 0)}
                                  for k, v in sorted(by_sel.items())},
                "pnl_by_year": {k: round(v, 0) for k, v in sorted(by_year.items())},
                "max_losing_streak": max_lo}

    deep = {"task": "20261116-afb-h1h2-deep", "generated_at": time.strftime("%F %T"),
            "h1": analyze(h1_bets, "H1 follow drops (>=3, min_drop=3)"),
            "h2": analyze(h2_bets, "H2 dutch fade (>=3)")}
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w") as f:
        json.dump(deep, f, ensure_ascii=False, indent=1)
    log("ARTIFACT: " + OUT)
    for side in ("h1", "h2"):
        d = deep[side]
        log(f"{side}: bets={d['bets']} roi={d['roi']} maxwin={d['max_single_win']} maxloss={d['max_single_loss']} streak={d['max_losing_streak']}")
        log(f"{side} worst3: {[(k, v['pnl']) for k, v in d['worst8_leagues'][:3]]}")

if __name__ == "__main__":
    main()
