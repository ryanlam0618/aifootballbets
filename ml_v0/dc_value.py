#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""DC-model value / book-support backtest (task 20261118-dc-value).

Kris 22:39 picked option C: a count-based statistical model (Dixon-Coles)
computes probabilities; bet a side only when the book supports it / prices
value. Single-account execution, pre-registered, one pass, no post-hoc filters.

Pre-registered (fixed before running):
  - model: dc_model.DixonColes, time-decay half-life 9 months (274 days),
    monthly walk-forward refits on finished matches BEFORE each test month
  - primary execution book: BetInAsia-merged (book_575 + BetInAsia as one
    account); secondary comparison line: 'average' = median final odds across
    clean books (no 'average' book exists in the data — documented limitation)
  - V1 value: model_prob(sel) - book_implied_prob_T(sel) >= X,
    X in {2,3,5,8}% ; implied prob = proportional normalization of the
    execution line's three final odds
  - V2 book support (Kris main): single-book implied prob drifted UP from
    opening to T by >= Y% relative, Y in {2,3,5}% (odds shortened = support),
    AND the DC model supports the same side, defined EXACTLY as
    model_prob(sel) > implied_prob_T(sel)  (chosen up front; not tuned)
  - one bet per (match, line, signal): the largest-deviation / largest-drift
    qualifying side; exact ties skipped (conservative)
  - flat 100/bet; haircut grid {0,2,4,6,8}%; per-year 2024/2025/2026;
    bets<100 flagged unreliable; S2-S5 baseline -2.6% as reference
  - team alignment: DC trains on matches.team_id, odds join on match_id —
    zero name-resolution by construction
  - DB READ-ONLY; no production writes
"""
import json
import statistics
import sys
import time
from collections import defaultdict
from datetime import date, datetime

sys.path.insert(0, "/root/.openclaw/workspace-coding/aifootballbets")
sys.path.insert(0, "/root/.openclaw/workspace-coding/aifootballbets/ml_v0")
from afbdb.connection import afb_mysql_connect  # noqa: E402
from dc_model import DixonColes, datetime_date_from_str  # noqa: E402

OUT_MAIN = "/root/.openclaw/workspace/subagent_results/20261118-dc-value.json"
OUT_LOCAL = "/root/.openclaw/workspace-coding/subagent_results/20261118-dc-value.json"
SELS = ("home", "draw", "away")
X_GRID = [0.02, 0.03, 0.05, 0.08]
Y_GRID = [0.02, 0.03, 0.05]
H_GRID = [0.0, 0.02, 0.04, 0.06, 0.08]
SPLIT = "2024-07-01"
TEST_END = "2026-07-01"  # backtest window per spec: 24-25 + 25-26 seasons only
BASELINE_S2_S5 = -0.026
PRIMARY_KEYS = ("BetInAsia", "book_575")  # merged as one account
MIN_OTHER_AVG = 3


def log(m):
    print(time.strftime("[%H:%M:%S] ") + str(m), flush=True)


def is_clean_book(name):
    if "%" in name:
        return False
    import re
    if re.fullmatch(r"[-.\d]{7,}", name):
        return False
    return True


def devig3(o_h, o_d, o_a):
    raw = {"home": 1.0 / o_h, "draw": 1.0 / o_d, "away": 1.0 / o_a}
    s = sum(raw.values())
    return {sel: raw[sel] / s for sel in SELS}


def settle(bets, h):
    """bets: tuples (odds_exec, win[, year]). push not applicable to 1x2. flat 100."""
    n = len(bets)
    if not n:
        return {"bets": 0, "wins": 0, "win_rate": 0.0, "pnl": 0.0, "roi": 0.0,
                "reliable": n >= 100}
    pnl = 0.0
    wins = 0
    for bet in bets:
        o, w = bet[0], bet[1]
        oe = o * (1 - h)
        pnl += 100.0 * (oe - 1.0) if w else -100.0
        wins += w
    return {"bets": n, "wins": int(wins), "win_rate": round(wins / n, 4),
            "pnl": round(pnl, 2), "roi": round(pnl / (n * 100.0), 4),
            "reliable": n >= 100}


def main():
    t0 = time.time()
    conn = afb_mysql_connect(ensure_schema=False)
    cur = conn.cursor()

    # ---------- all finished matches (DC training + test outcomes) ----------
    matches = []
    cur.execute("SELECT match_id, home_team_id, away_team_id, home_score, away_score, match_date "
                "FROM matches WHERE status='finished' AND home_score IS NOT NULL "
                "AND away_score IS NOT NULL AND match_date >= '2015-01-01' "
                "ORDER BY match_date, match_id")
    for mid, h, a, hs, as_, md in cur.fetchall():
        matches.append({"mid": str(mid), "h": int(h), "a": int(a),
                        "hs": int(hs), "as": int(as_), "date": str(md)})
    test_meta = {m["mid"]: m for m in matches if SPLIT <= m["date"] < TEST_END}
    log(f"matches: {len(matches)} finished, test={len(test_meta)}")

    # ---------- scan odds: clean books, test matches, 1x2 ----------
    # per (match, book, sel): [opening_odds, opening_ts, final_odds, final_ts]
    odds = {}  # mid -> book -> sel -> dict
    test_ids = set(test_meta)
    last_id, cur_mid, buf = 0, None, {}
    BATCH = 200_000
    n_rows = 0
    while True:
        cur.execute(
            "SELECT id, match_id, bookmaker, selection, odds, is_opening, ts "
            "FROM afb_odds_history_points WHERE market='1X2' "
            "AND selection IN ('home','draw','away') AND id > %s "
            "ORDER BY id LIMIT %s", (last_id, BATCH))
        rows = cur.fetchall()
        if not rows:
            break
        for pid, mid, book, sel, odds_v, is_op, ts in rows:
            last_id = pid
            n_rows += 1
            mid = str(mid)
            if mid not in test_ids or not is_clean_book(book):
                continue
            if mid != cur_mid:
                if cur_mid is not None:
                    flush(cur_mid, buf, odds)
                cur_mid, buf = mid, {}
            o = float(odds_v)
            rec = buf.setdefault(book, {}).setdefault(sel, {})
            if rec.get("open") is None:
                rec["open"] = o
                rec["open_ts"] = ts
            if is_op:
                # earliest is_opening quote wins
                if rec.get("open_is") is None or ts < rec["open_ts"]:
                    rec["open"], rec["open_ts"], rec["open_is"] = o, ts, True
            if rec.get("fin") is None or ts >= rec["fin_ts"]:
                rec["fin"], rec["fin_ts"] = o, ts
    if cur_mid is not None:
        flush(cur_mid, buf, odds)
    log(f"scan done: {n_rows} rows, {len(odds)} test matches with odds, {time.time()-t0:.0f}s")

    # merged primary book per (match, sel)
    merged = {}
    for mid, books in odds.items():
        mm = {}
        for sel in SELS:
            cands = []
            for k in PRIMARY_KEYS:
                r = books.get(k, {}).get(sel)
                if r and r.get("fin") is not None:
                    cands.append((r, k))
            if not cands:
                continue
            # opening: earliest (prefer is_opening flag, then ts, then BetInAsia)
            op = min(cands, key=lambda x: (0 if x[0].get("open_is") else 1,
                                           x[0]["open_ts"], 0 if x[1] == "BetInAsia" else 1))
            # final: latest ts (prefer BetInAsia on tie)
            fin = max(cands, key=lambda x: (x[0]["fin_ts"], 1 if x[1] == "BetInAsia" else 0))
            mm[sel] = {"open": op[0]["open"], "fin": fin[0]["fin"]}
        if len(mm) == 3:
            merged[mid] = mm
    log(f"merged primary book: {len(merged)} matches with all 3 sels")

    # average line: median odds across clean books per (match, sel), open + final
    avg = {}
    for mid, books in odds.items():
        mm = {}
        for sel in SELS:
            vfin, vopen = [], []
            for b in books.values():
                r = b.get(sel)
                if r and r.get("fin") is not None:
                    vfin.append(r["fin"])
                    if r.get("open") is not None:
                        vopen.append(r["open"])
            if len(vfin) >= MIN_OTHER_AVG and len(vopen) >= MIN_OTHER_AVG:
                mm[sel] = {"open": statistics.median(vopen), "fin": statistics.median(vfin)}
        if len(mm) == 3:
            avg[mid] = mm
    log(f"average line: {len(avg)} matches")

    # ---------- monthly walk-forward DC refits (with pickle cache) ----------
    import os, pickle
    cache_dir = "/root/.openclaw/workspace-coding/aifootballbets/ml_v0/dc_model_cache"
    os.makedirs(cache_dir, exist_ok=True)
    months = sorted({m["date"][:7] for m in test_meta.values()})
    models = {}
    for mi, month in enumerate(months):
        mstart = month + "-01"
        cpath = os.path.join(cache_dir, f"dc_{month}.pkl")
        if os.path.exists(cpath):
            with open(cpath, "rb") as fh:
                models[month] = pickle.load(fh)
            log(f"model {month}: loaded from cache")
            continue
        train = [(m["h"], m["a"], m["hs"], m["as"], m["date"])
                 for m in matches if m["date"] < mstart]
        today = datetime_date_from_str(mstart)
        dc = DixonColes()
        dc.fit(train, today)
        models[month] = dc
        with open(cpath, "wb") as fh:
            pickle.dump(dc, fh)
        log(f"model {month}: teams={len(dc.att)} gamma={dc.gamma:.3f} rho={dc.rho:.4f} "
            f"({time.time()-t0:.0f}s)")
    # neutral-param stats
    train_teams = set()
    for m in matches:
        if m["date"] < SPLIT:
            train_teams.add(m["h"])
            train_teams.add(m["a"])
    n_unseen = 0
    for mid, m in test_meta.items():
        if m["h"] not in train_teams or m["a"] not in train_teams:
            n_unseen += 1

    # ---------- signals ----------
    # configs: (line_name, odds_source) — merged primary + average comparison
    lines = {"primary_merged": merged, "average": avg}
    v1_bets = {ln: {x: [] for x in X_GRID} for ln in lines}   # (odds, win, year)
    v2_bets = {ln: {y: [] for y in Y_GRID} for ln in lines}
    n_v1_nomodel = 0

    for mid, mm in merged.items():
        m = test_meta[mid]
        year = m["date"][:4]
        outcome = ("home" if m["hs"] > m["as"] else
                   "draw" if m["hs"] == m["as"] else "away")
        month = m["date"][:7]
        dc = models.get(month)
        avgm = avg.get(mid)
        for ln, src in lines.items():
            px = src.get(mid)
            if not px or len(px) != 3:
                continue
            # execution price = the line's final (T) quote
            fin = {s: px[s]["fin"] for s in SELS}
            if any(v <= 1.01 for v in fin.values()):
                continue
            imp = devig3(fin["home"], fin["draw"], fin["away"])
            if dc is None:
                n_v1_nomodel += 1
                continue
            pr = dc.probs(m["h"], m["a"])
            # V1 value: model_prob - implied_prob_T >= X
            for x in X_GRID:
                cand = [(pr[s] - imp[s], s) for s in SELS
                        if fin[s] > 1.01 and (pr[s] - imp[s]) >= x]
                if cand:
                    mx = max(v for v, _ in cand)
                    sides = [s for v, s in cand if v == mx]
                    if len(sides) == 1:
                        s = sides[0]
                        v1_bets[ln][x].append((fin[s], 1 if outcome == s else 0, year))
            # V2 book support: implied prob rose (open->T) >= Y AND model agrees
            op = {s: px[s].get("open") for s in SELS}
            if any(v is None or v <= 1.01 for v in op.values()):
                continue
            imp_o = devig3(op["home"], op["draw"], op["away"])
            for y in Y_GRID:
                c2 = []
                for s in SELS:
                    if imp_o[s] <= 0:
                        continue
                    rise = (imp[s] - imp_o[s]) / imp_o[s]
                    if rise >= y and pr[s] > imp[s] and fin[s] > 1.01:
                        c2.append((rise, s))
                if c2:
                    mx = max(v for v, _ in c2)
                    sides = [s for v, s in c2 if v == mx]
                    if len(sides) == 1:
                        s = sides[0]
                        v2_bets[ln][y].append((fin[s], 1 if outcome == s else 0, year))

    # ---------- outputs ----------
    out = {"task": "20261118-dc-value",
           "spec": {"model": "Dixon-Coles, half-life 274d (9 months), monthly walk-forward refits",
                    "v1_x_grid": X_GRID, "v2_y_grid": Y_GRID, "h_grid": H_GRID,
                    "v2_support_definition": "model_prob(sel) > implied_prob_T(sel) (fixed up front)",
                    "drift": "proportionally-normalized implied prob rise (open->T) >= Y%",
                    "primary_book": "BetInAsia-merged (book_575 + BetInAsia)",
                    "average_line": "median final odds across clean books (no 'average' book exists)",
                    "baseline_s2_s5": BASELINE_S2_S5, "flat": 100,
                    "period": "test 2024-07-01..2026-06-30 (24-25 + 25-26 seasons per spec)"},
           "coverage": {"test_matches": len(test_meta),
                        "merged_book_matches": len(merged),
                        "average_line_matches": len(avg),
                        "teams_unseen_in_train_matches": n_unseen},
           "phases": {}, "known_limitations": []}

    for ln in lines:
        v1o = {}
        for x in X_GRID:
            bets = v1_bets[ln][x]
            cell = {"raw": settle(bets, 0.0)}
            for h in H_GRID:
                cell[f"h{int(h*100)}"] = settle(bets, h)
            cell["per_year_raw"] = {}
            for y in sorted({yy for _, _, yy in bets}):
                cell["per_year_raw"][y] = settle([(o, w) for o, w, yy in bets if yy == y], 0.0)
            v1o[str(x)] = cell
        v2o = {}
        for y in Y_GRID:
            bets = v2_bets[ln][y]
            cell = {"raw": settle(bets, 0.0)}
            for h in H_GRID:
                cell[f"h{int(h*100)}"] = settle(bets, h)
            cell["per_year_raw"] = {}
            for yy in sorted({yyy for _, _, yyy in bets}):
                cell["per_year_raw"][yy] = settle([(o, w) for o, w, yyy in bets if yy == yyy], 0.0)
            v2o[str(y)] = cell
        out["phases"][ln] = {"v1_value": v1o, "v2_book_support": v2o}

    out["known_limitations"] = [
        "execution at the last captured quote (T); drift between capture and placement not modelled",
        "opening fallback: when a line has no is_opening quote, its earliest captured quote is the opening",
        "'average' line is a median proxy across clean books (the data has no 'average' bookmaker row)",
        f"teams unseen in the train window keep neutral attack/defense=1.0 ({n_unseen} test matches affected, by construction)",
        "DC params clipped to [0.3,3.0]; no shrinkage beyond the clip for low-data teams",
        "monthly refits only; within-month form changes are not captured",
        "rho fitted by golden search on the weighted low-score likelihood; rho window [-0.15,0.15]",
        "half-life 274 days (9 months) chosen up front from the sanctioned 6-12 range; not swept",
        "single-account stakes at one book; no cross-book best-price execution",
        "S2-S5 baseline -2.6% cited from the prior registered run for reference only",
    ]

    for path in (OUT_MAIN, OUT_LOCAL):
        with open(path, "w") as fh:
            json.dump(out, fh, ensure_ascii=False, indent=1, default=str)
    log(f"artifact -> {OUT_MAIN}")
    log(f"artifact -> {OUT_LOCAL}")

    # quick console summary
    for ln in lines:
        for x in X_GRID:
            c = out["phases"][ln]["v1_value"][str(x)]["raw"]
            log(f"V1 {ln} X={x}: {c}")
        for y in Y_GRID:
            c = out["phases"][ln]["v2_book_support"][str(y)]["raw"]
            log(f"V2 {ln} Y={y}: {c}")
    log(f"TOTAL {time.time()-t0:.0f}s")
    conn.close()


def flush(mid, buf, odds):
    om = odds.setdefault(mid, {})
    for b, sels in buf.items():
        bm = om.setdefault(b, {})
        for s, rec in sels.items():
            bm[s] = rec


if __name__ == "__main__":
    main()
