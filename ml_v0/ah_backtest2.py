#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AH backtest v3 — streaming match-by-match, id-range splittable, checkpointed.
Env: AH_ID_MIN / AH_ID_MAX (scan bounds), run parts sequentially.
Convention verified: (home,L) & (away,L) same string = complementary market; line from home perspective.
Quarter lines skipped; whole-line pushes refunded & excluded. Bets -> ah_bets.jsonl; finalized -> ah_finalized.json
"""
import json, os, statistics, sys, time
from collections import defaultdict

sys.path.insert(0, "/root/.openclaw/workspace-coding/aifootballbets")
from afbdb.connection import afb_mysql_connect

LOG = "/root/.openclaw/workspace-coding/aifootballbets/ml_v0/ah_backtest2.log"
BASE = "/root/.openclaw/workspace-coding/aifootballbets/ml_v0"
CKPT = BASE + "/ah_bets.jsonl"
DONEF = BASE + "/ah_finalized.json"
BATCH = 200_000
OTHER = {"home": "away", "away": "home"}

def log(m):
    print(time.strftime("[%H:%M:%S] ") + str(m), flush=True)
    with open(LOG, "a") as f:
        f.write(time.strftime("[%H:%M:%S] ") + str(m) + "\n")

def main():
    conn = afb_mysql_connect(ensure_schema=False)
    cur = conn.cursor()
    ID_MIN = int(os.environ.get("AH_ID_MIN", "0"))
    ID_MAX = int(os.environ.get("AH_ID_MAX", "99999999999"))
    SUF = os.environ.get("AH_SUF", "")
    CKPT = BASE + "/ah_bets" + SUF + ".jsonl"
    DONEF = BASE + "/ah_finalized" + SUF + ".json"
    M1 = BASE + "/model1_signals" + SUF + ".jsonl"
    m1f = open(M1, "a") if SUF == "_m1" else None
    finalized = set()
    if os.path.exists(DONEF):
        finalized = set(json.load(open(DONEF)))
    ckpt = open(CKPT, "a")
    log(f"range id {ID_MIN} -> {ID_MAX}; finalized loaded: {len(finalized)}")

    # Pass 0: non-quarter match -> max(id); results; leagues
    match_max = {}
    cur.execute("SELECT match_id, MAX(id) FROM afb_odds_history_points WHERE market='AH' "
                "AND line NOT LIKE '%.25' AND line NOT LIKE '%.75' GROUP BY match_id")
    for mid, mx in cur.fetchall():
        match_max[str(mid)] = mx
    results, comp_of = {}, {}
    cur.execute("SELECT match_id, home_score, away_score, match_date, competition_id FROM matches WHERE status='finished'")
    for r in cur.fetchall():
        if r[1] is None or r[2] is None:
            continue
        results[str(r[0])] = (int(r[1]), int(r[2]), str(r[3]), r[4])
    cur.execute("SELECT competition_id, name FROM competitions")
    for r in cur.fetchall():
        comp_of[r[0]] = r[1]
    log(f"match_max: {len(match_max)}, results: {len(results)}, comps: {len(comp_of)}")

    def settle(sel, L, hs, as_):
        v = (hs - as_) + float(L)
        if sel == "home":
            return "win" if v > 0 else ("push" if v == 0 else "loss")
        return "loss" if v > 0 else ("push" if v == 0 else "win")

    finalized_now = [0]
    push_ct = {"h1": 0, "h2": 0}
    bet_ct = {"h1": 0, "h2": 0}

    def finalize(mid, buf):
        if not buf or str(mid) in finalized:
            return
        finalized.add(str(mid))
        finalized_now[0] += 1
        res = results.get(str(mid))
        if not res:
            return
        hs, as_, mdate, compid = res
        lg = comp_of.get(compid, "?")
        by_ls = defaultdict(dict)
        for (line, book, sel), (op, la) in buf.items():
            if op is None:
                continue
            by_ls[(line, sel)][book] = (op, la)
        for (line, sel), books in by_ls.items():
            if len(books) < 3:
                continue
            dropped = [(b, op, la) for b, (op, la) in books.items() if la < op]
            if len(dropped) < 3:
                continue
            entry = statistics.median([la for (_, _, la) in dropped])
            st = settle(sel, line, hs, as_)
            if st == "push":
                push_ct["h1"] += 1
            else:
                bet_ct["h1"] += 1
                ckpt.write(json.dumps({"kind": "h1", "match": str(mid), "line": line, "sel": sel,
                                       "date": mdate, "league": lg, "entry": round(entry, 3),
                                       "ndrop": len(dropped), "win": st == "win",
                                       "profit": round(100 * (entry - 1) if st == "win" else -100, 2)}) + "\n")
            other = OTHER[sel]
            ob = by_ls.get((line, other))
            if not ob:
                continue
            o_entry = statistics.median([la for (op, la) in ob.values()])
            if o_entry <= 1.01:
                continue
            st2 = settle(other, line, hs, as_)
            # Model 1 feature record (pre-bet known features + outcome label)
            if m1f is not None:
                d_ops = [op for (_, op, la) in dropped]
                d_las = [la for (_, op, la) in dropped]
                o_ops = [op for (b, (op, la)) in ob.items()]
                open_med_d = statistics.median(d_ops)
                la_med_d = statistics.median(d_las)
                o_open_med = statistics.median(o_ops)
                try:
                    fv = float(line)
                except Exception:
                    fv = 0.0
                m1f.write(json.dumps({
                    "match": str(mid), "date": mdate, "league": lg, "line": line,
                    "line_abs": abs(fv), "line_sign": 1 if fv < 0 else (-1 if fv > 0 else 0),
                    "line_frac": round(abs(fv) - int(abs(fv)), 2),
                    "side": sel, "ndrop": len(dropped),
                    "books_dropped_side": len(books), "books_opp_side": len(ob),
                    "open_med_d": round(open_med_d, 3), "la_med_d": round(la_med_d, 3),
                    "drop_odds": round(open_med_d - la_med_d, 3),
                    "drop_pct": round((open_med_d - la_med_d) / open_med_d, 4) if open_med_d else 0,
                    "entry": round(o_entry, 3),
                    "o_open_med": round(o_open_med, 3),
                    "o_move_pct": round((o_entry - o_open_med) / o_open_med, 4) if o_open_med else 0,
                    "win": st2 == "win"}) + "\n")
            if st2 == "push":
                push_ct["h2"] += 1
            else:
                bet_ct["h2"] += 1
                ckpt.write(json.dumps({"kind": "h2", "match": str(mid), "line": line, "dropped": sel,
                                       "date": mdate, "league": lg, "entry": round(o_entry, 3),
                                       "ndrop": len(dropped), "win": st2 == "win",
                                       "profit": round(100 * (o_entry - 1) if st2 == "win" else -100, 2)}) + "\n")

    # streaming scan
    last_id, cur_match, buf, seen_max = ID_MIN, None, {}, 0
    total, t0 = 0, time.time()
    deferred = [0]
    while True:
        cur.execute(
            "SELECT id, match_id, line, bookmaker, selection, odds, is_opening "
            "FROM afb_odds_history_points WHERE market='AH' "
            "AND line NOT LIKE '%%.25' AND line NOT LIKE '%%.75' AND id > %s AND id < %s "
            "ORDER BY id LIMIT %s", (last_id, ID_MAX, BATCH))
        rows = cur.fetchall()
        if not rows:
            break
        for pid, mid, line, book, sel, odds, is_op in rows:
            mid = str(mid)
            if mid != cur_match:
                if cur_match is not None:
                    if seen_max >= match_max.get(cur_match, 0):
                        finalize(cur_match, buf)
                    elif match_max.get(cur_match, 0) >= ID_MAX:
                        deferred[0] += 1  # extends beyond this range -> next run
                    else:
                        log(f"partial skipped: {cur_match} (seen {seen_max} < max {match_max.get(cur_match)})")
                cur_match, buf, seen_max = mid, {}, 0
            k = (line, book, sel)
            la = float(odds)
            rec = buf.get(k)
            if rec is None:
                buf[k] = [la if is_op else None, la]
            else:
                if rec[0] is None and is_op:
                    rec[0] = la
                rec[1] = la
            seen_max = max(seen_max, pid)
            last_id = pid
            total += 1
        if total % 1000000 < len(rows):
            log(f"scan {total} rows, {time.time()-t0:.0f}s")
    if cur_match is not None and seen_max >= match_max.get(cur_match, 0):
        finalize(cur_match, buf)
    ckpt.close()
    if m1f is not None:
        m1f.close()
    json.dump(sorted(finalized), open(DONEF, "w"))
    log(f"scan done: {total} rows, finalized now {finalized_now[0]} (total {len(finalized)}), "
        f"deferred {deferred[0]}, bets h1={bet_ct['h1']} h2={bet_ct['h2']} — checkpoint saved")

if __name__ == "__main__":
    main()
