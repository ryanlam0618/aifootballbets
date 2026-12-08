#!/usr/bin/env python3
"""Consensus-price retest of the validated +EV strategy
(20261205-ah-consensus-retest-001, Kris-specified pre-registered spec).

Strategy under test (UNCHANGED from 20261204-ah-oos-retrain-001): retrained
CatBoost G2 (fit <=2024-06-30, iterations 500 / depth 4 / l2_leaf_reg 10, seed
20261125, no sweeps) + locked bet combo EV>=0.08 / min odds 1.5 / exclude
p_half>0.25 / flat 100 / slip 0 / comm 0. ONLY the execution price changes:
bet365 quote -> cross-book CONSENSUS (median) price.

Consensus price rule (pre-registered):
  per (match, AH home -0.25): all books' last quote <= kickoff-6h; book
  identity deduped via bookmaker_map.json (anon book_N canonical, named keys
  are subsets mapped to anon); junk keys (odds-like strings) and 'average'
  excluded; consensus = median across books; >=2 books required per bet;
  n_books recorded per bet.

Windows: fit <=2024-06-30; OOS1 24/25 combo confirmation only (no re-sweep);
OOS2 25/26 one-bet-unchanged = primary verdict (n>=30 required).

Settlement: recomputed from (hs-as)+line per quarter-line rules (win / half
loss / full loss; push kept for completeness), cross-checked against the
sample settlement field.

Sensitivity (transparent, POST-HOC — not part of the pre-registered verdict):
EV {0.06,0.10,0.12}; mean vs median consensus; coverage ladder n_books>=3/5/8;
execution cross-check: same consensus bets priced at bet365 where available
(fill rate + price-difference distribution; consensus price is not a real
book — limitation stated).

Data discipline: line semantics home/'-0.25' (per afb-db skill); match_id
str() joins normalized to int; match-level bootstrap CI (10k).

Output: ml_v0/consensus_retest_report.json
Run: python3 ml_v0/build_consensus_retest.py
"""
from __future__ import annotations

import json
import re
import statistics
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
IN = HERE / "ah_ab_dataset.jsonl"
MAP = json.load(open(HERE / "bookmaker_map.json"))
TA3 = json.load(open(HERE / "ta3_report.json"))
OUT = HERE / "consensus_retest_report.json"

PARAMS = {"iterations": 500, "depth": 4, "l2_leaf_reg": 10.0}
SEED = 20261125
THREADS = 4
STAKE = 100.0
EV_LOCKED = 0.08
MIN_ODDS = 1.5
MIN_BOOKS = 2
N_BOOT = 10000

FEATS = ["P_odds", "C_odds", "home_xg_for", "home_xg_against",
         "away_xg_for", "away_xg_against", "book", "movement"]
CAT_IDX = [FEATS.index("book")]
XG_COLS = ["home_xg_for", "home_xg_against", "away_xg_for", "away_xg_against"]
JUNK = re.compile(MAP.get("junk_key_patterns", ["^[-.0-9%]+$"])[0])
ANON2NAME = MAP.get("anon_to_name", {})
AVG = MAP.get("average_key", "average")


def canon_book(b):
    """Canonical anon book key: named -> anon via reverse map; junk/average -> None."""
    if b == AVG or JUNK.match(b or ""):
        return None
    if b in ANON2NAME:  # already anon
        return b
    # named key: find its anon canonical
    for a, nm in ANON2NAME.items():
        if nm == b:
            return a
    return b  # unknown key: keep as-is (still a distinct book)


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

    # per-match model P(win): mean across the match's sample rows (documented
    # aggregation; book feature makes per-row P vary slightly)
    def match_p(rs, pw):
        acc = defaultdict(list)
        for r, pwin in zip(rs, pw):
            acc[int(r["match_id"])].append(float(pwin))  # int keys (dataset ids are str)
        return {k: float(np.mean(v)) for k, v in acc.items()}

    mp1 = match_p(oos1, p1)
    mp2 = match_p(oos2, p2)

    # settlement from (hs-as)+line, cross-checked vs sample field
    def settle_from_margin(margin, line=-0.25):
        adj = margin + line
        if adj > 0.25:      # > +0.25 → clear win on both halves
            return "win"
        if adj > 0:          # between 0 and +0.25... for -0.25: margin>=1 → adj>=0.75 win; margin 0 → adj -0.25
            return "win"
        return "half_loss" if adj > -0.5 else ("push" if adj == -0.5 else "full_loss")

    # ---- fetch ALL books' home -0.25 quotes for OOS matches ----
    sys.path.insert(0, "/root/.openclaw/workspace/oddsharvester/scripts")
    sys.path.insert(0, "/root/.openclaw/workspace-coding/aifootballbets")
    from afbdb.connection import afb_mysql_connect

    conn = afb_mysql_connect(ensure_schema=False)
    cur = conn.cursor()

    ko_of = {}
    margin_of = {}
    for r in oos1 + oos2:
        ko_of[int(r["match_id"])] = datetime.fromisoformat(r["kickoff"])
        margin_of[int(r["match_id"])] = int(r["margin"])
    ids = sorted(ko_of)

    # consensus quotes per match (median across books, anon-deduped)
    consensus = {}  # mid -> (median_odds, n_books, per-book)
    cutoff = timedelta(hours=6)
    B = 400
    for i in range(0, len(ids), B):
        batch = ids[i:i + B]
        q = ",".join(map(str, batch))
        cur.execute(f"""SELECT match_id, bookmaker, ts, odds
                        FROM afb_odds_history_points
                        WHERE match_id IN ({q})
                          AND market='AH' AND selection='home' AND line='-0.25'
                        ORDER BY match_id, bookmaker, ts""")
        per = defaultdict(dict)  # mid -> canon_book -> last (ts, odds)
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
            prev = per[mid].get(cb)
            if prev is None or ts_dt > prev[0]:
                per[mid][cb] = (ts_dt, float(odds))
        for mid, books in per.items():
            vals = [o for (t, o) in books.values()]
            if len(vals) >= MIN_BOOKS:
                consensus[mid] = (float(np.median(vals)), len(vals), vals)
        print(f"consensus batch {i // B + 1}/{(len(ids) + B - 1) // B}: "
              f"{len(consensus)} matches with >=2 books", flush=True)

    # ---- settlement cross-check (margin-based vs sample field) ----
    mism = 0
    for r in oos1 + oos2:
        s_calc = settle_from_margin(int(r["margin"]))
        if s_calc != r["settlement"]:
            mism += 1
    settle_mismatch = mism

    # ---- bet construction ----
    def make_bets(rs, mp, ev_thr, cons_key="median", min_books=MIN_BOOKS):
        bets = []
        seen = set()
        for r in rs:
            mid = int(r["match_id"])
            if mid in seen or mid not in mp or mid not in consensus:
                continue
            med, n_books, vals = consensus[mid]
            if cons_key == "mean":
                O = float(np.mean(vals))
            else:
                O = med
            if n_books < min_books or O < MIN_ODDS:
                continue
            pw = mp[mid]
            ph = (1 - pw) * ratio_half_fit
            pl = (1 - pw) * (1 - ratio_half_fit)
            if ph > 0.25:
                continue
            ev = pw * (O - 1) + ph * (-0.5) - pl
            if ev <= ev_thr:
                continue
            seen.add(mid)
            if r["settlement"] == "win":
                pl_amt = STAKE * (O - 1)
            elif r["settlement"] == "half_loss":
                pl_amt = -STAKE * 0.5
            else:
                pl_amt = -STAKE
            bets.append({"match_id": r["match_id"], "O": O, "n_books": n_books,
                          "ev": round(ev, 4), "pl": pl_amt})
        bets.sort(key=lambda b: b["match_id"])
        return bets

    # fit-neutral ratio (<=2024-06) for the split
    nn_rows = [r for r in fit if r["movement_label"] == "neutral"]
    hw = sum(1 for r in nn_rows if r["settlement"] == "half_loss")
    fl = sum(1 for r in nn_rows if r["settlement"] == "full_loss")
    ratio_half_fit = hw / (hw + fl) if (hw + fl) else 0.5

    def summarize(bets, label):
        staked = STAKE * len(bets)
        pnl = sum(b["pl"] for b in bets)
        # match-level bootstrap CI (bets are per-match already; bootstrap rows)
        rois = []
        if bets:
            pls = np.array([b["pl"] for b in bets])
            rng = np.random.default_rng(SEED)
            done = 0
            boots = np.empty(N_BOOT)
            while done < N_BOOT:
                k = min(250, N_BOOT - done)
                idx = rng.integers(0, len(pls), size=(k, len(pls)))
                boots[done:done + k] = pls[idx].sum(axis=1) / (STAKE * len(pls))
                done += k
            lo, hi = np.percentile(boots, [2.5, 97.5])
            rois = [round(float(lo), 4), round(float(hi), 4)]
        return {"label": label, "n_bets": len(bets), "staked": round(staked, 2),
                 "pnl": round(pnl, 2),
                 "roi": round(pnl / staked, 4) if staked else None,
                 "roi_ci95_match_bootstrap": rois if bets else None,
                 "mean_n_books": round(statistics.mean(b["n_books"] for b in bets), 2) if bets else None,
                 "mean_odds": round(statistics.mean(b["O"] for b in bets), 3) if bets else None}

    # locked combo on OOS1 (confirmation) and OOS2 (primary verdict)
    bets1 = make_bets(oos1, mp1, EV_LOCKED)
    bets2 = make_bets(oos2, mp2, EV_LOCKED)
    conf1 = summarize(bets1, f"OOS1 confirmation (EV>={EV_LOCKED:.0%}, locked combo)")
    prim2 = summarize(bets2, f"OOS2 primary verdict (EV>={EV_LOCKED:.0%}, one-bet-unchanged)")
    n_ok = prim2["n_bets"] >= 30

    # sensitivity (POST-HOC, transparent)
    sens = {"marked": "POST-HOC sensitivity — 唔係 pre-registered verdict 一部分"}
    for ev in (0.06, 0.10, 0.12):
        sens[f"ev_{ev}"] = {"oos1": summarize(make_bets(oos1, mp1, ev), f"OOS1 EV>={ev}"),
                             "oos2": summarize(make_bets(oos2, mp2, ev), f"OOS2 EV>={ev}")}
    for cons_key in ("mean",):
        sens[f"consensus_{cons_key}"] = {
            "oos1": summarize(make_bets(oos1, mp1, EV_LOCKED, cons_key), f"OOS1 {cons_key}"),
            "oos2": summarize(make_bets(oos2, mp2, EV_LOCKED, cons_key), f"OOS2 {cons_key}")}
    for mb in (3, 5, 8):
        sens[f"min_books_{mb}"] = {
            "oos2": summarize(make_bets(oos2, mp2, EV_LOCKED, min_books=mb),
                               f"OOS2 n_books>={mb}")}

    # execution cross-check: consensus bets priced at bet365 (fill rate + diff)
    bet365_q = {}
    for r in oos1 + oos2:
        if r["book"] == "book_16":
            bet365_q[int(r["match_id"])] = r["P_odds"]
    fills = []
    for b in bets2:
        mid = int(b["match_id"])
        if mid in bet365_q:
            fills.append({"match_id": b["match_id"], "consensus": b["O"],
                           "bet365": bet365_q[mid],
                           "diff": round(b["O"] - bet365_q[mid], 4),
                           "bet365_fillable": bet365_q[mid] >= MIN_ODDS})
    fill_rate = round(len(fills) / len(bets2), 4) if bets2 else None
    diffs = [f["diff"] for f in fills]
    exec_check = {
        "n_consensus_bets": len(bets2), "n_with_bet365_quote": len(fills),
        "fill_rate": fill_rate,
        "price_diff_consensus_minus_bet365": {
            "mean": round(float(np.mean(diffs)), 4) if diffs else None,
            "median": round(float(np.median(diffs)), 4) if diffs else None,
            "p10": round(float(np.percentile(diffs, 10)), 4) if diffs else None,
            "p90": round(float(np.percentile(diffs, 90)), 4) if diffs else None,
        },
        "limitation": "共識價唔係真 book — 無法直接落注；cross-check 只反映 bet365 可見價與共識價嘅關係",
    }

    verdict = (
        f"OOS2 primary verdict（one-bet-unchanged）：{prim2['n_bets']} 注 ROI "
        f"{prim2['roi']:+.2%}（CI95 {prim2['roi_ci95_match_bootstrap']}）— "
        + ("n>=30 達標；共識價下策略維持正 ROI" if (prim2["roi"] or 0) > 0 and n_ok
            else "n>=30 達標；共識價下策略轉負" if n_ok else "n<30 — verdict blocked")
        + f"；OOS1 確認 {conf1['n_bets']} 注 {conf1['roi']:+.2%}")
    out = {
        "schema_version": "1.0",
        "task_id": "20261205-ah-consensus-retest-001",
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "spec": "pre-registered locked combo EV>=0.08/min odds 1.5/excl p_half>0.25/flat 100/slip 0/comm 0；共識價 = median across books（anon-deduped，n>=2）",
        "settlement_cross_check": {"mismatches": settle_mismatch,
                                    "rows_checked": len(oos1) + len(oos2)},
        "coverage": {"oos1_matches": len(oos1), "oos2_matches": len(oos2),
                      "matches_with_consensus_ge2books": len(consensus)},
        "oos1_confirmation": conf1,
        "oos2_primary_verdict": prim2,
        "n_ok": n_ok,
        "sensitivity_posthoc": sens,
        "execution_crosscheck_bet365": exec_check,
        "model": f"CatBoost G2 refit <=2024-06-30, params {PARAMS}, seed {SEED} (identical to oos_retrain)",
        "ratio_half_fit": round(ratio_half_fit, 4),
        "verdict": verdict,
    }
    with open(OUT, "w") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print(json.dumps({"conf1": conf1, "prim2": prim2, "n_ok": n_ok,
                       "verdict": verdict, "settle_mismatch": settle_mismatch,
                       "exec_check": exec_check}, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
