#!/usr/bin/env python3
"""OOS retrain + two-season validation (20261204-ah-oos-retrain-001, Kris 04:15).

Purpose: resolve the data-snooping question from the execution-layer sim by
true out-of-sample validation.

Design (Kris-specified):
  1. Retrain CatBoost G2 on rows with match_date <= 2024-06-30 ONLY
     (23/24 season or earlier, incl. 2015-23 rows). Hyperparams FROZEN at the
     previously chosen {iterations 500, depth 4, l2_leaf_reg 10}, seed
     20261125 — no re-tuning (anti-snooping).
  2. OOS season 1 (24/25: 2024-07-01..2025-06-30): sweep the full 2,160-combo
     execution grid; pick best-of among combos with n_bets >= 30 (stability
     filter); record top 5.
  3. OOS season 2 (25/26: 2025-07-01..2026-06-30): run the chosen combo
     UNCHANGED — this is the true OOS verdict.
  4. Report per-season ROI + combined; LL for retrained model vs A2 direct
     (caveat: A2 train+val overlaps both OOS seasons) vs c_only refit on the
     same <=2024-06 info cutoff.

B-table neutral half/loss ratio re-estimated from <=2024-06 rows (info cutoff
consistent with the retrained model).

Output: ml_v0/oos_retrain_report.json
Run: python3 ml_v0/build_oos_retrain.py
"""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timezone
from itertools import product
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
IN = HERE / "ah_ab_dataset.jsonl"
PARAMS = {"iterations": 500, "depth": 4, "l2_leaf_reg": 10.0}
SEED = 20261125
THREADS = 4
BANKROLL0 = 10000.0

EV_THRESHOLDS = [0.0, 0.02, 0.04, 0.06, 0.08]
SLIPS = [0.0, 0.01, 0.02]
COMMS = [0.0, 0.025, 0.05]
STAKES = ["flat100", "kelly_1_8", "kelly_1_4"]
BOOKS_F = [None, "bet365", "BIA(sharp)", "others"]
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

    def ll_of(rs, pw):
        y = np.array([1 if r["settlement"] == "win" else 0 for r in rs], dtype=np.float64)
        pw = np.clip(pw, 1e-12, 1 - 1e-12)
        return float(-np.mean(y * np.log(pw) + (1 - y) * np.log(1 - pw)))

    # B neutral ratio from fit rows only (info cutoff consistent)
    nn_rows = [r for r in fit if r["movement_label"] == "neutral"]
    hw = sum(1 for r in nn_rows if r["settlement"] == "half_loss")
    fl = sum(1 for r in nn_rows if r["settlement"] == "full_loss")
    ratio_half = hw / (hw + fl) if (hw + fl) else 0.5

    # c_only refit on <=2024-06 (same info cutoff)
    from sklearn.linear_model import LogisticRegression
    Xc = np.array([[r["C_odds"]] for r in fit])
    yc = np.array([1 if r["settlement"] == "win" else 0 for r in fit])
    muc, sdc = Xc.mean(axis=0), Xc.std(axis=0); sdc[sdc == 0] = 1
    clf_c = LogisticRegression(C=1.0 / max(0.01 * len(yc), 1e-12), max_iter=5000)
    clf_c.fit((Xc - muc) / sdc, yc)

    # A2 direct from saved card (train+val overlaps OOS seasons — caveat)
    M2 = json.load(open(HERE / "ah2_model.json"))
    mu2 = np.array(M2["scaler"]["mean"]); sd2 = np.array(M2["scaler"]["std"]); sd2[sd2 == 0] = 1
    w2 = np.array(M2["weights"]["coef"]); b2 = float(M2["weights"]["intercept"])
    med2 = M2["medians_train_impute"]
    feats2 = M2["features"]

    def a2_pwin(rs):
        X = np.empty((len(rs), len(feats2)))
        for i, r in enumerate(rs):
            v = {"P_odds": r["P_odds"], "C_odds": r["C_odds"]}
            for c in ("home_xg_for", "home_xg_against", "away_xg_for", "away_xg_against"):
                x = r.get(c)
                v[c] = float(x) if x is not None else float(med2[c])
            v["has_xg_home"] = r["has_xg_home"]; v["has_xg_away"] = r["has_xg_away"]
            X[i] = [v[f] for f in feats2]
        return 1.0 / (1.0 + np.exp(-np.clip(((X - mu2) / sd2) @ w2 + b2, -35, 35)))

    def season_ll(rs, pw):
        return round(ll_of(rs, pw), 4)

    ll = {
        "retrained_catboost": {"oos1_2425": season_ll(oos1, p1), "oos2_2526": season_ll(oos2, p2)},
        "c_only_refit_le202406": {"oos1_2425": season_ll(oos1, clf_c.predict_proba(
            np.array([[r["C_odds"]] for r in oos1]) )[:, list(clf_c.classes_).index(1)]),
            "oos2_2526": season_ll(oos2, clf_c.predict_proba(
            np.array([[r["C_odds"]] for r in oos2]))[:, list(clf_c.classes_).index(1)])},
        "A2_direct_caveat_overlap": {"oos1_2425": season_ll(oos1, a2_pwin(oos1)),
                                      "oos2_2526": season_ll(oos2, a2_pwin(oos2)),
                                      "note": "A2 train+val 覆蓋 2023-08..2025-12，同兩個 OOS 季重疊 — 唔係乾淨對照，只供參考"},
    }

    # ---- execution grid ----
    def attach(rs, pw):
        out = []
        for r, pwin in zip(rs, pw):
            ph = (1 - pwin) * ratio_half
            out.append({"match_id": r["match_id"], "book": r["book"], "O": r["P_odds"],
                         "kickoff": r["kickoff"], "settlement": r["settlement"],
                         "p_win": float(pwin), "p_half": float(ph),
                         "p_loss": float(1 - pwin - ph)})
        out.sort(key=lambda x: x["kickoff"])
        return out

    def group_of(book):
        if book == "book_16":
            return "bet365"
        if book == "book_575":
            return "BIA(sharp)"
        return "others"

    def simulate(recs_, slip, comm, ev_thr, stake_mode, book_f, excl_half, min_odds):
        bankroll = BANKROLL0
        staked = pnl = 0.0
        nb = 0
        for r in recs_:
            if book_f and group_of(r["book"]) != book_f:
                continue
            if min_odds is not None and r["O"] < min_odds:
                continue
            if excl_half and r["p_half"] > 0.25:
                continue
            O_slip = r["O"] * (1 - slip)
            if O_slip <= 1.01:
                continue
            b_net = (O_slip - 1) * (1 - comm)
            ev = r["p_win"] * b_net - r["p_half"] * 0.5 - r["p_loss"]
            if ev <= ev_thr:
                continue
            if r["settlement"] == "win":
                ret = b_net
            elif r["settlement"] == "half_loss":
                ret = -0.5
            else:
                ret = -1.0
            if stake_mode == "flat100":
                stake = min(100.0, bankroll)
            else:
                frac = {"kelly_1_8": 1 / 8, "kelly_1_4": 1 / 4}[stake_mode]
                f = max(0.0, (r["p_win"] * b_net - (1 - r["p_win"])) / b_net) * frac
                stake = min(bankroll * f, bankroll * 0.05, bankroll)
                if stake < 1:
                    continue
            if bankroll <= 0:
                break
            pnl += stake * ret
            staked += stake
            nb += 1
            bankroll += stake * ret
        return {"n_bets": nb, "staked": round(staked, 2), "pnl": round(pnl, 2),
                 "roi": round(pnl / staked, 4) if staked else None,
                 "final_bankroll": round(bankroll, 2)}

    def sweep(recs_):
        out = []
        for slip, comm, ev_thr, stake_mode, book_f, excl_half, min_odds in product(
                SLIPS, COMMS, EV_THRESHOLDS, STAKES, BOOKS_F, [False, True], [None, 1.5]):
            res = simulate(recs_, slip, comm, ev_thr, stake_mode, book_f, excl_half, min_odds)
            out.append({"slippage": slip, "commission": comm, "ev_threshold": ev_thr,
                         "staking": stake_mode, "book_filter": book_f or "all",
                         "exclude_high_half": excl_half, "min_odds": min_odds, **res})
        return out

    print("sweep OOS1 (24/25)...", flush=True)
    s1 = sweep(attach(oos1, p1))
    eligible = [c for c in s1 if c["n_bets"] >= MIN_BETS and c["roi"] is not None]
    top5 = sorted(eligible, key=lambda c: -c["roi"])[:5]
    # stability pick: best ROI among eligible (n>=30); tie-break lower variance proxy = higher n
    chosen = top5[0] if top5 else None

    print("run OOS2 (25/26) with chosen combo unchanged...", flush=True)
    oos2_result = None
    if chosen:
        oos2_result = simulate(attach(oos2, p2), chosen["slippage"], chosen["commission"],
                                chosen["ev_threshold"], chosen["staking"],
                                chosen["book_filter"] if chosen["book_filter"] != "all" else None,
                                chosen["exclude_high_half"], chosen["min_odds"])

    # combined seasons for the chosen combo
    combined = None
    if chosen:
        recs_both = attach(oos1, p1) + attach(oos2, p2)
        combined = simulate(recs_both, chosen["slippage"], chosen["commission"],
                             chosen["ev_threshold"], chosen["staking"],
                             chosen["book_filter"] if chosen["book_filter"] != "all" else None,
                             chosen["exclude_high_half"], chosen["min_odds"])

    # baseline anchor: flat100/all-books/EV0 per season
    anchor = {"oos1_2425": simulate(attach(oos1, p1), 0, 0, 0, "flat100", None, False, None),
               "oos2_2526": simulate(attach(oos2, p2), 0, 0, 0, "flat100", None, False, None)}

    if chosen and oos2_result:
        roi2 = oos2_result["roi"]
        verdict = (f"真 OOS（25/26，一注不改）：ROI {roi2:+.2%}（{oos2_result['n_bets']} 注）→ "
                    + ("通過獨立驗證" if roi2 and roi2 > 0 else "24/25 揀出嘅組合唔能 generalize，data snooping 確認"))
    else:
        verdict = "OOS1 冇 n>=30 嘅合格組合 — verdict blocked"

    out = {
        "schema_version": "1.0",
        "task_id": "20261204-ah-oos-retrain-001",
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "design": {"fit_cutoff": "2024-06-30", "fit_rows": len(fit),
                    "hyperparams_frozen": PARAMS, "seed": SEED,
                    "oos1": "2024-07-01..2025-06-30", "oos2": "2025-07-01..2026-06-30",
                    "min_bets_stability_filter": MIN_BETS},
        "row_counts": {"fit": len(fit), "oos1": len(oos1), "oos2": len(oos2)},
        "LL_comparison": ll,
        "oos1_sweep_top5": top5,
        "chosen_combo": chosen,
        "oos2_true_verdict": oos2_result,
        "combined_two_seasons": combined,
        "baseline_anchor_flat_ev0": anchor,
        "verdict": verdict,
    }
    with open(HERE / "oos_retrain_report.json", "w") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print(json.dumps({"top5": top5, "chosen": chosen, "oos2": oos2_result,
                       "combined": combined, "LL": ll, "verdict": verdict},
                      indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
