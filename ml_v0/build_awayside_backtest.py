#!/usr/bin/env python3
"""Away-side backtest (20261204-ah-awayside-backtest-001, Kris 05:11 OK).

Blind spot fix: AH has two sides per match — home −0.25 AND away +0.25 (perfect
mirror). All prior backtests computed home-side EV only.

Away +0.25 mirror rules (verified):
  away +0.25 full win  <=> home loses            (payout O_away - 1)
  away +0.25 half win  <=> draw                  (payout (O_away-1)/2)
  away +0.25 full loss <=> home wins             (payout -1)

Probability split: retrained CatBoost G2 is binary P(home win). 3-way split via
B-table neutral ratio (documented): P_half = (1-P_home_win)*ratio_half,
P_loss = (1-P_home_win)*(1-ratio_half). Away mirror: P_away_full = P_loss,
P_away_half = P_half, P_away_loss = P_home_win.

Data: away +0.25 (RECEIVING) quotes = afb_odds_history_points selection='away'
line='-0.25' — the line label is per-selection perspective, so the away side
of the home −0.25 line is stored as away/'−0.25' (verified: implied probs of
home '−0.25' + away '−0.25' sum to ~1.01; using away/'0.25' — the away-GIVES
side — produced an absurd +35% fake ROI, now fixed). T-6h quote = last ts <=
kickoff-6h, per (match, book) matching home-side rows.

Flow: same two-season OOS as the home side — OOS1 (24/25) sweep EV thresholds x
books x min_odds (n>=30), OOS2 (25/26) chosen combo unchanged. Three cases:
home-only (existing baseline combo), away-only, both-sides (bet both when both
EV>thr; and max-EV-side-only variant).

Model frozen <=2024-06 (same refit as oos_retrain); seed 20261125.

Output: ml_v0/awayside_backtest_report.json
Run: python3 ml_v0/build_awayside_backtest.py
"""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
IN = HERE / "ah_ab_dataset.jsonl"
PARAMS = {"iterations": 500, "depth": 4, "l2_leaf_reg": 10.0}
SEED = 20261125
STAKE = 100.0
THREADS = 4
EV_THRESHOLDS = [0.0, 0.02, 0.04, 0.06, 0.08]
MIN_BETS = 30

FEATS = ["P_odds", "C_odds", "home_xg_for", "home_xg_against",
         "away_xg_for", "away_xg_against", "book", "movement"]
CAT_IDX = [FEATS.index("book")]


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

    # ---- model (frozen refit <=2024-06) ----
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

    # B neutral ratio from fit rows
    nn_rows = [r for r in fit if r["movement_label"] == "neutral"]
    hw = sum(1 for r in nn_rows if r["settlement"] == "half_loss")
    fl = sum(1 for r in nn_rows if r["settlement"] == "full_loss")
    ratio_half = hw / (hw + fl) if (hw + fl) else 0.5
    print(f"fit-neutral half/loss ratio: {ratio_half:.4f}", flush=True)

    # ---- away +0.25 T-6h quotes per (match, book) for OOS matches ----
    sys.path.insert(0, "/root/.openclaw/workspace/oddsharvester/scripts")
    sys.path.insert(0, "/root/.openclaw/workspace-coding/aifootballbets")
    from afbdb.connection import afb_mysql_connect
    conn = afb_mysql_connect(ensure_schema=False)
    cur = conn.cursor()

    away_quote = {}  # (match_id, book) -> (ts, odds) last <= ko-6h
    # NOTE: dataset match_id is a STRING; normalize keys to int (type-mismatch
    # bug previously zeroed the away coverage)
    ko_of = {int(r["match_id"]): datetime.fromisoformat(r["kickoff"])
              for r in oos1 + oos2}
    ids = sorted(ko_of)
    B = 400
    for i in range(0, len(ids), B):
        batch = ids[i:i + B]
        q = ",".join(map(str, batch))
        cur.execute(f"""
            SELECT p.match_id, p.bookmaker, p.ts, p.odds
            FROM afb_odds_history_points p
            WHERE p.match_id IN ({q})
              AND p.market='AH' AND p.selection='away' AND p.line='-0.25'
            ORDER BY p.match_id, p.bookmaker, p.ts""")
        for mid, book, ts, odds in cur.fetchall():
            mid = int(mid)
            ko = ko_of.get(mid)
            if ko is None:
                continue
            ts_dt = ts if isinstance(ts, datetime) else datetime.fromisoformat(str(ts))
            if ts_dt > ko - __import__("datetime").timedelta(hours=6):
                continue  # post T-6h: not the P-side quote
            key = (mid, book)
            prev = away_quote.get(key)
            if prev is None or ts_dt > prev[0]:
                away_quote[key] = (ts_dt, float(odds))
        print(f"away quotes batch {i // B + 1}/{(len(ids) + B - 1) // B}", flush=True)
    print(f"away T-6h quotes: {len(away_quote)}", flush=True)

    # ---- join away quotes onto home-side OOS rows ----
    def build_side(rs, pw, side):
        recs = []
        n_no_away = 0
        for r, pwin in zip(rs, pw):
            key = (int(r["match_id"]), r["book"])
            aq = away_quote.get(key)
            ko = datetime.fromisoformat(r["kickoff"])
            ph = (1 - pwin) * ratio_half
            pl = (1 - pwin) * (1 - ratio_half)
            rec = {"match_id": r["match_id"], "book": r["book"], "kickoff": r["kickoff"],
                    "settlement": r["settlement"],
                    "p_home_win": float(pwin), "p_half": float(ph), "p_loss": float(pl),
                    "O_home": r["P_odds"]}
            if aq is None:
                n_no_away += 1
                rec["O_away"] = None
            else:
                rec["O_away"] = aq[1]
            # away mirror probabilities
            rec["p_away_full"] = pl      # home loses -> away +0.25 full win
            rec["p_away_half"] = ph      # draw -> away +0.25 half win
            rec["p_away_loss"] = float(pwin)  # home wins -> away full loss
            recs.append(rec)
        return recs, n_no_away

    oos1_recs, miss1 = build_side(oos1, p1, "away")
    oos2_recs, miss2 = build_side(oos2, p2, "away")
    cov1 = len(oos1_recs) - miss1
    cov2 = len(oos2_recs) - miss2
    print(f"away quote coverage: OOS1 {cov1}/{len(oos1_recs)}  OOS2 {cov2}/{len(oos2_recs)}", flush=True)

    def group_of(book):
        if book == "book_16":
            return "bet365"
        if book == "book_575":
            return "BIA(sharp)"
        return "others"

    def ev_away(rec):
        O = rec["O_away"]
        if O is None:
            return None
        return rec["p_away_full"] * (O - 1) + rec["p_away_half"] * ((O - 1) / 2) - rec["p_away_loss"]

    def ev_home(rec):
        O = rec["O_home"]
        return rec["p_home_win"] * (O - 1) + rec["p_half"] * (-0.5) - rec["p_loss"]

    def outcome_away(rec):
        # actual away +0.25 result from margin (margin = home goals - away goals)
        return rec["settlement"]  # settlement is HOME -0.25 result; mirror below

    def pl_away(rec, stake=STAKE):
        # away +0.25: home full loss (settlement=='full_loss') -> away full win
        # home half loss (draw, 'half_loss') -> away half win: +stake*(O-1)/2
        # home win ('win') -> away full loss: -stake
        O = rec["O_away"]
        if rec["settlement"] == "full_loss":
            return stake * (O - 1)
        if rec["settlement"] == "half_loss":
            return stake * (O - 1) / 2
        return -stake

    def run_away(recs_, ev_thr, book_f, min_odds, label=""):
        bank = 10000.0
        staked = pnl = 0.0
        nb = 0
        for r in sorted(recs_, key=lambda x: x["kickoff"]):
            if book_f and group_of(r["book"]) != book_f:
                continue
            if min_odds and (r["O_away"] or 0) < min_odds:
                continue
            ev = ev_away(r)
            if ev is None or ev <= ev_thr:
                continue
            pl = pl_away(r)
            pnl += pl
            staked += STAKE
            nb += 1
            bank += pl
        return {"label": label, "n_bets": nb, "staked": round(staked, 2),
                 "pnl": round(pnl, 2), "roi": round(pnl / staked, 4) if staked else None}

    # ---- OOS1 sweep (away side) ----
    sweep1 = []
    for ev_thr in EV_THRESHOLDS:
        for book_f in (None, "bet365", "BIA(sharp)", "others"):
            for min_odds in (None, 1.5):
                res = run_away(oos1_recs, ev_thr, book_f, min_odds,
                                label=f"away EV>={ev_thr:.0%} {book_f or 'all'} min_odds={min_odds}")
                sweep1.append({"ev_threshold": ev_thr, "book_filter": book_f or "all",
                                "min_odds": min_odds, **res})
    eligible = [c for c in sweep1 if c["n_bets"] >= MIN_BETS and c["roi"] is not None]
    top5_away = sorted(eligible, key=lambda c: -c["roi"])[:5]
    chosen_away = top5_away[0] if top5_away else None

    # ---- OOS2 verify (chosen away combo unchanged) ----
    oos2_away = None
    if chosen_away:
        oos2_away = run_away(oos2_recs, chosen_away["ev_threshold"],
                              chosen_away["book_filter"] if chosen_away["book_filter"] != "all" else None,
                              chosen_away["min_odds"], label="away OOS2")

    # ---- home-only baseline (existing combo from oos_retrain) ----
    home_combo = {"ev_threshold": 0.08, "book_filter": "bet365", "min_odds": 1.5}
    def run_home(recs_, label=""):
        bank = 10000.0
        staked = pnl = 0.0
        nb = 0
        for r in sorted(recs_, key=lambda x: x["kickoff"]):
            if r["book"] != "book_16":
                continue
            if r["O_home"] < 1.5:
                continue
            if r["p_half"] > 0.25:  # exclude_high_half (matches oos_retrain chosen combo)
                continue
            ev = ev_home(r)
            if ev <= 0.08:
                continue
            O = r["O_home"]
            pl = STAKE * (O - 1) if r["settlement"] == "win" else (
                -STAKE * 0.5 if r["settlement"] == "half_loss" else -STAKE)
            pnl += pl
            staked += STAKE
            nb += 1
            bank += pl
        return {"label": label, "n_bets": nb, "staked": round(staked, 2),
                 "pnl": round(pnl, 2), "roi": round(pnl / staked, 4) if staked else None}
    home1 = run_home(oos1_recs, "home OOS1")
    home2 = run_home(oos2_recs, "home OOS2")

    # ---- both-sides combined ----
    def run_both(recs_, ev_thr, mode, label=""):
        bank = 10000.0
        staked = pnl = 0.0
        nb = 0
        for r in sorted(recs_, key=lambda x: x["kickoff"]):
            bets = []
            ev_h = ev_home(r)
            if ev_h > ev_thr and r["O_home"] >= 1.5 and r["book"] == "book_16":
                bets.append(("home", ev_h))
            ev_a = ev_away(r)
            if ev_a is not None and ev_a > ev_thr and (r["O_away"] or 0) >= 1.5:
                bets.append(("away", ev_a))
            if not bets:
                continue
            if mode == "both":
                chosen_bets = bets
            else:  # max-EV side only
                chosen_bets = [max(bets, key=lambda t: t[1])]
            for side, _ev in chosen_bets:
                if side == "home":
                    O = r["O_home"]
                    pl = STAKE * (O - 1) if r["settlement"] == "win" else (
                        -STAKE * 0.5 if r["settlement"] == "half_loss" else -STAKE)
                else:
                    pl = pl_away(r, STAKE)
                pnl += pl
                staked += STAKE
                nb += 1
                bank += pl
        return {"label": label, "n_bets": nb, "staked": round(staked, 2),
                 "pnl": round(pnl, 2), "roi": round(pnl / staked, 4) if staked else None}

    both1 = run_both(oos1_recs, 0.08, "both", "both-sides OOS1")
    both2 = run_both(oos2_recs, 0.08, "both", "both-sides OOS2")
    maxev1 = run_both(oos1_recs, 0.08, "max", "max-EV OOS1")
    maxev2 = run_both(oos2_recs, 0.08, "max", "max-EV OOS2")

    out = {
        "schema_version": "1.0",
        "task_id": "20261204-ah-awayside-backtest-001",
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "mirror_rules_declared": {
            "away+0.25_full_win": "home full loss (settlement=='full_loss')",
            "away+0.25_half_win": "draw (settlement=='half_loss')",
            "away+0.25_full_loss": "home win (settlement=='win')",
            "probability_split": "CatBoost G2 binary P(home win); 3-way via B-table neutral ratio "
                                  f"({ratio_half:.4f}, estimated on fit rows <=2024-06) — documented approximation",
            "away_line_format": "selection='away' line='0.25' (no '+' prefix in DB)",
        },
        "coverage": {"oos1_rows": len(oos1_recs), "oos1_with_away_quote": cov1,
                      "oos2_rows": len(oos2_recs), "oos2_with_away_quote": cov2},
        "away_oos1_sweep_top5": top5_away,
        "away_oos2_chosen_unchanged": oos2_away,
        "home_baseline_combo": {"oos1": home1, "oos2": home2},
        "both_sides_EV8": {"both_bets": {"oos1": both1, "oos2": both2},
                            "max_ev_side": {"oos1": maxev1, "oos2": maxev2}},
        "verdict": None,
    }
    if oos2_away:
        roi_a = oos2_away["roi"]
        away_pos = roi_a is not None and roi_a > 0
        out["verdict"] = (
            f"away-only（OOS1 揀 {chosen_away['ev_threshold']:.0%}/{chosen_away['book_filter']}，"
            f"OOS2 一注不改）：{oos2_away['n_bets']} 注 ROI {roi_a:+.2%} → "
            + ("away side 有正 ROI" if away_pos else "away side 冇正 ROI（edge 唔鏡像）"))
    with open(HERE / "awayside_backtest_report.json", "w") as f:
        json.dump(out, f, ensure_ascii=False, indent=1, default=str)
    print(json.dumps({"top5_away": top5_away, "oos2_away": oos2_away,
                       "home": {"oos1": home1, "oos2": home2},
                       "both": {"oos1": both1, "oos2": both2},
                       "maxev": {"oos1": maxev1, "oos2": maxev2},
                       "coverage": out["coverage"]}, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
