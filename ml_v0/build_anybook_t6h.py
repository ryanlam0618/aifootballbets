#!/usr/bin/env python3
"""Any-book T-6h execution test (20261205-ah-anybook-t6h-001, Kris 22:30 spec).

Pre-registered spec (locked before running):
  1. Model/probabilities identical to oos_retrain/consensus_retest: CatBoost G2
     refit on rows with match_date <= 2024-06-30 (iterations 500 / depth 4 /
     l2_leaf_reg 10, seed 20261125), features unchanged, no sweeps.
  2. Universe: per match (AH home −0.25), ANY book with a quote <= kickoff−6h
     (that book's latest quote) enters; n_books recorded per match.
  3. Signal price (EV): cross-book MEDIAN consensus (bookmaker_map dedupe,
     junk/average excluded) — same as consensus retest.
  4. Execution price (ROI): BEST available price = max home price among books
     with T-6h quotes; the executing book identity recorded per bet.
  5. Locked combo: EV>=0.08 (consensus signal price), min odds 1.5 (execution
     price), exclude p_half>0.25 (oos_retrain best combo rule), flat 100,
     slip 0, comm 0. OOS1 confirmation only; OOS2 one-bet-unchanged = primary
     verdict (n>=30).
  6. Sensitivity (transparent, POST-HOC): EV 0.06/0.10/0.12; execution at best
     vs median vs consensus; per-book execution breakdown; bet-count comparison
     vs the previous two runs (bet365-only 133/153, consensus>=2 126/141,
     anybook >=1 = this run).
  7. Discipline: match-level bootstrap CI; home/'-0.25' line semantics;
     quarter-line half settlements counted.

Output: ml_v0/anybook_t6h_report.json
Run: python3 ml_v0/build_anybook_t6h.py
"""
from __future__ import annotations

import json
import re
import statistics
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from itertools import product
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
IN = HERE / "ah_ab_dataset.jsonl"
MAP = json.load(open(HERE / "bookmaker_map.json"))
OUT = HERE / "anybook_t6h_report.json"

PARAMS = {"iterations": 500, "depth": 4, "l2_leaf_reg": 10.0}
SEED = 20261125
THREADS = 4
STAKE = 100.0
EV_LOCKED = 0.08
MIN_ODDS = 1.5
N_BOOT = 10000

FEATS = ["P_odds", "C_odds", "home_xg_for", "home_xg_against",
         "away_xg_for", "away_xg_against", "book", "movement"]
CAT_IDX = [FEATS.index("book")]
XG_COLS = ["home_xg_for", "home_xg_against", "away_xg_for", "away_xg_against"]
JUNK = re.compile(MAP.get("junk_key_patterns", ["^[-.0-9%]+$"])[0])
ANON2NAME = MAP.get("anon_to_name", {})
AVG = MAP.get("average_key", "average")


def canon_book(b):
    if b == AVG or JUNK.match(b or ""):
        return None
    if b in ANON2NAME:
        return b
    for a, nm in ANON2NAME.items():
        if nm == b:
            return a
    return b


def main() -> int:
    from catboost import CatBoostClassifier, Pool

    rows = []
    with open(IN) as f:
        for line in f:
            if line.strip():
                r = json.loads(line)
                r["movement_cont"] = float(r["movement"])
                rows.append(r)

    fit = [r for r in rows if r["date"] <= "2024-06-30"]
    oos1 = [r for r in rows if "2024-07-01" <= r["date"] <= "2025-06-30"]
    oos2 = [r for r in rows if "2025-07-01" <= r["date"] <= "2026-06-30"]
    print(f"fit={len(fit)} oos1={len(oos1)} oos2={len(oos2)}", flush=True)

    def pool(rs):
        X = np.array([[r.get(f, np.nan) if f != "book" else r["book"] for f in FEATS]
                      for r in rs], dtype=object)
        y = np.array([1 if r["settlement"] == "win" else 0 for r in rs], dtype=np.int32)
        return Pool(X, label=y, cat_features=CAT_IDX, feature_names=FEATS)

    p = dict(PARAMS)
    p.update({"loss_function": "Logloss", "random_seed": SEED, "verbose": False,
              "thread_count": THREADS, "allow_writing_files": False})
    m = CatBoostClassifier(**p)
    m.fit(pool(fit))
    p1 = m.predict_proba(pool(oos1))[:, 1]
    p2 = m.predict_proba(pool(oos2))[:, 1]

    def match_p(rs, pw):
        acc = defaultdict(list)
        for r, pwin in zip(rs, pw):
            acc[int(r["match_id"])].append(float(pwin))
        return {k: float(np.mean(v)) for k, v in acc.items()}

    mp1 = match_p(oos1, p1)
    mp2 = match_p(oos2, p2)

    # B neutral ratio from fit rows
    nn_rows = [r for r in fit if r["movement_label"] == "neutral"]
    hw = sum(1 for r in nn_rows if r["settlement"] == "half_loss")
    fl = sum(1 for r in nn_rows if r["settlement"] == "full_loss")
    ratio_half = hw / (hw + fl) if (hw + fl) else 0.5

    # ---- fetch ALL books' home -0.25 last quotes <= T-6h ----
    sys.path.insert(0, "/root/.openclaw/workspace/oddsharvester/scripts")
    sys.path.insert(0, "/root/.openclaw/workspace-coding/aifootballbets")
    from afbdb.connection import afb_mysql_connect

    conn = afb_mysql_connect(ensure_schema=False)
    cur = conn.cursor()

    ko_of = {int(r["match_id"]): datetime.fromisoformat(r["kickoff"]) for r in oos1 + oos2}
    ids = sorted(ko_of)
    cutoff = timedelta(hours=6)
    book_q = {}  # mid -> {canon_book: (ts, odds)}
    B = 400
    for i in range(0, len(ids), B):
        q = ",".join(map(str, ids[i:i + B]))
        cur.execute(f"""SELECT match_id, bookmaker, ts, odds
                        FROM afb_odds_history_points
                        WHERE match_id IN ({q})
                          AND market='AH' AND selection='home' AND line='-0.25'
                        ORDER BY match_id, bookmaker, ts""")
        for mid_s, book, ts, odds in cur.fetchall():
            mid = int(str(mid_s))
            if mid not in ko_of:
                continue
            cb = canon_book(str(book))
            if cb is None:
                continue
            ts_dt = ts if isinstance(ts, datetime) else datetime.fromisoformat(str(ts))
            if ts_dt > ko_of[mid] - cutoff:
                continue
            d = book_q.setdefault(mid, {})
            prev = d.get(cb)
            if prev is None or ts_dt > prev[0]:
                d[cb] = (ts_dt, float(odds))
        print(f"quotes batch {i // B + 1}/{(len(ids) + B - 1) // B}", flush=True)
    print(f"matches with >=1 book quote: {len(book_q)}", flush=True)

    # ---- settlement cross-check ----
    mism = sum(1 for r in oos1 + oos2
               if r["settlement"] != ("win" if int(r["margin"]) > 0 else
                                       ("half_loss" if int(r["margin"]) == 0 else "full_loss")))

    # ---- per-match consensus (signal) + best (execution) ----
    def build_rec(rs, mp):
        recs = []
        for r in rs:
            mid = int(r["match_id"])
            d = book_q.get(mid)
            if not d:
                continue
            vals = [o for (t, o) in d.values()]
            pw = mp.get(mid)
            if pw is None:
                continue
            ph = (1 - pw) * ratio_half
            pl = (1 - pw) * (1 - ratio_half)
            if ph > 0.25:
                continue  # locked combo rule: exclude high half risk
            best_book = max(d, key=lambda cb: d[cb][1])
            recs.append({"match_id": mid, "kickoff": r["kickoff"],
                          "settlement": r["settlement"],
                          "n_books": len(vals),
                          "consensus": float(np.median(vals)),
                          "best": max(vals), "best_book": best_book,
                          "p_win": pw, "p_half": ph, "p_loss": pl})
        recs.sort(key=lambda x: x["kickoff"])
        return recs

    recs1 = build_rec(oos1, mp1)
    recs2 = build_rec(oos2, mp2)

    def execute(recs, ev_thr, exec_price, min_books=1, label=""):
        """EV on consensus signal price; bet executed at exec_price ('best'/'median'/'consensus')."""
        bank = BANKROLL0 = 10000.0
        staked = pnl = 0.0
        nb = 0
        per_book = defaultdict(lambda: [0, 0.0])
        for r in recs:
            if r["n_books"] < min_books:
                continue
            O_sig = r["consensus"]
            O_exec = {"best": r["best"], "median": r["consensus"], "consensus": r["consensus"]}[exec_price]
            if O_exec < 1.5:
                continue
            ev = r["p_win"] * (O_sig - 1) + r["p_half"] * (-0.5) - r["p_loss"]
            if ev <= ev_thr:
                continue
            if r["settlement"] == "win":
                pl = STAKE * (O_exec - 1)
            elif r["settlement"] == "half_loss":
                pl = -STAKE * 0.5
            else:
                pl = -STAKE
            pnl += pl
            staked += STAKE
            nb += 1
            bank += pl
            per_book[r["best_book"] if exec_price == "best" else "consensus"][0] += 1
            per_book[r["best_book"] if exec_price == "best" else "consensus"][1] += pl
        return {"label": label, "n_bets": nb, "staked": round(staked, 2),
                 "pnl": round(pnl, 2), "roi": round(pnl / staked, 4) if staked else None,
                 "final_bankroll": round(bank, 2),
                 "per_book": {k: {"n": v[0], "pnl": round(v[1], 2)} for k, v in
                               sorted(per_book.items(), key=lambda kv: -kv[1][0])}}

    def bootstrap_ci(bets):
        if not bets:
            return None
        pls = np.array([b["pl"] for b in bets])
        rng = np.random.default_rng(SEED)
        boots = np.empty(N_BOOT)
        done = 0
        while done < N_BOOT:
            k = min(250, N_BOOT - done)
            idx = rng.integers(0, len(pls), size=(k, len(pls)))
            boots[done:done + k] = pls[idx].sum(axis=1) / (STAKE * len(pls))
            done += k
        lo, hi = np.percentile(boots, [2.5, 97.5])
        return [round(float(lo), 4), round(float(hi), 4)]

    # locked combo: OOS1 confirmation, OOS2 primary
    def ev_of(r):
        return r["p_win"] * (r["consensus"] - 1) + r["p_half"] * (-0.5) - r["p_loss"]

    def with_pl(rs):
        bets = []
        for r in rs:
            if r["consensus"] < 1.5 or ev_of(r) <= EV_LOCKED:
                continue
            b = dict(r)
            O_exec = r["best"]  # locked combo executes at best available price
            b["pl"] = (STAKE * (O_exec - 1) if r["settlement"] == "win"
                        else (-STAKE * 0.5 if r["settlement"] == "half_loss" else -STAKE))
            bets.append(b)
        return bets

    bets1 = with_pl(recs1)
    bets2 = with_pl(recs2)
    e1 = execute(bets1, EV_LOCKED, "best", label="OOS1 confirmation (anybook, best exec)")
    e2 = execute(bets2, EV_LOCKED, "best", label="OOS2 primary (anybook, best exec)")
    ci2 = bootstrap_ci(bets2)

    n_ok = e2["n_bets"] >= 30
    verdict = (f"OOS2 primary（anybook ≥1 book，one-bet-unchanged）：{e2['n_bets']} 注 ROI "
                f"{e2['roi']:+.2%}（CI95 {ci2}，exec @ best price）— "
                + ("n>=30 達標" if n_ok else "n<30 blocked"))

    # sensitivity (POST-HOC)
    sens = {"marked": "POST-HOC — 唔係 pre-registered verdict 一部分"}
    for ev in (0.06, 0.10, 0.12):
        b1 = [r for r in recs1 if r["consensus"] >= 1.5 and
              (r["p_win"] * (r["consensus"] - 1) + r["p_half"] * (-0.5) - r["p_loss"]) > ev]
        b2 = [r for r in recs2 if r["consensus"] >= 1.5 and
              (r["p_win"] * (r["consensus"] - 1) + r["p_half"] * (-0.5) - r["p_loss"]) > ev]
        sens[f"ev_{ev}"] = {"oos1": execute(b1, ev, "best", label=f"OOS1 EV>={ev}"),
                             "oos2": execute(b2, ev, "best", label=f"OOS2 EV>={ev}")}
    for ep in ("median", "consensus"):
        sens[f"exec_{ep}"] = {"oos2": execute(bets2, EV_LOCKED, ep, label=f"OOS2 exec @{ep}")}
    sens["min_books_2"] = {"oos2": execute([r for r in recs2 if r["n_books"] >= 2
                                             and r["consensus"] >= 1.5 and ev_of(r) > EV_LOCKED],
                                            EV_LOCKED, "best", label="OOS2 n_books>=2")}

    # comparison vs previous runs
    comparison = {
        "bet365_only_20261204_oos_retrain": {"oos1": 133, "oos2": 153},
        "consensus_ge2books_20261205": {"oos1": 126, "oos2": 141},
        "anybook_ge1_this_run": {"oos1": e1["n_bets"], "oos2": e2["n_bets"]},
    }

    out = {
        "schema_version": "1.0",
        "task_id": "20261205-ah-anybook-t6h-001",
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "spec": "pre-registered: universe >=1 book; signal=median consensus (EV); execution=best available price; locked combo EV>=0.08/min odds 1.5/excl p_half>0.25/flat 100/slip 0/comm 0",
        "coverage": {"oos1_matches": len(oos1), "oos2_matches": len(oos2),
                      "matches_with_ge1_book": len(book_q)},
        "settlement_cross_check_mismatches": mism,
        "oos1_confirmation_best_exec": e1,
        "oos2_primary_best_exec": e2,
        "oos2_primary_ci95": ci2,
        "n_ok": n_ok,
        "sensitivity_posthoc": sens,
        "bet_count_comparison_runs": comparison,
        "model": f"CatBoost G2 refit <=2024-06-30, params {PARAMS}, seed {SEED}",
        "ratio_half_fit": round(ratio_half, 4),
        "verdict": verdict,
    }
    with open(OUT, "w") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print(json.dumps({"e1": e1, "e2": e2, "ci2": ci2, "n_ok": n_ok,
                       "verdict": verdict, "settle_mism": mism,
                       "comparison": comparison}, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
