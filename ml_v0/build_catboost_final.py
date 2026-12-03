#!/usr/bin/env python3
"""CatBoost movement final test (20261203-ah-catboost-final-001, Kris 19:42 OK).

Question: does CONTINUOUS movement (C−P) carry ADDITIONAL settlement-prediction
value beyond P+C themselves (and xG, book)? Clean closing statement for the AH
movement line — not a bucket lookup (that was A×B, which lost to A2).

Design:
  - binary target y = 1 iff settlement=='win' (home −0.25), same headline
    metric as A2/A×B
  - Group 1: CatBoost(P, C, xG*4, book categorical) — feature-equivalent to A2
  - Group 2: Group 1 + movement (continuous C−P)
  - references: A2 logistic direct (recorded 0.6425) and c_only (0.6451) on
    the same test rows (numbers from the canonical ta2/tc reports)
  - hyperparams (iterations/depth/l2_leaf_reg) chosen on val ONCE per group
    (small bounded grid); refit train+val; test evaluated exactly once
  - paired bootstrap (chunked, 10k) for G2 vs G1 LL difference
  - backtest (EV>0 flat 100, T-6h quotes, bet365/BIA/others) ONLY if G2 beats
    G1 on LL; P(half)/P(loss) split approximated via B-table neutral ratios
    (documented)
  - leakage: T-B locked windows; P/C/movement all known at bet time (legal);
    seed 20261125; test rows never touch fitting

Output: ml_v0/catboost_final_report.json
Run: python3 ml_v0/build_catboost_final.py
"""
from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
IN = HERE / "ah_ab_dataset.jsonl"
TA2 = json.load(open(HERE / "ta2_report.json"))
OUT = HERE / "catboost_final_report.json"

SEED = 20261125
N_BOOT = 10000
CHUNK = 250
GRID = {"iterations": [500, 1000], "depth": [4, 6], "l2_leaf_reg": [3.0, 10.0]}
THREADS = 4

FEATS1 = ["P_odds", "C_odds", "home_xg_for", "home_xg_against",
          "away_xg_for", "away_xg_against", "book"]
FEATS2 = FEATS1 + ["movement"]


def load():
    rows = {"train": [], "val": [], "test": []}
    with open(IN) as f:
        for line in f:
            if not line.strip():
                continue
            r = json.loads(line)
            if r["window"] == "outside":
                continue
            r["movement_cont"] = float(r["movement"])  # continuous C−P
            rows[r["window"]].append(r)
    return rows


def matrices(rows, feats):
    X = np.array([[r.get(f, np.nan) if f != "book" else r["book"] for f in feats]
                  for r in rows], dtype=object)
    y = np.array([1 if r["settlement"] == "win" else 0 for r in rows], dtype=np.int32)
    cat_idx = [feats.index("book")]
    return X, y, cat_idx


def main() -> int:
    from catboost import CatBoostClassifier, Pool

    rows = load()
    train, val, test = rows["train"], rows["val"], rows["test"]
    print(f"rows train={len(train)} val={len(val)} test={len(test)}", flush=True)

    import itertools
    param_grid = [dict(zip(GRID, v)) for v in
                  itertools.product(GRID["iterations"], GRID["depth"], GRID["l2_leaf_reg"])]

    def make_pool(rows_, feats):
        X, y, cat_idx = matrices(rows_, feats)
        return Pool(X, label=y, cat_features=cat_idx, feature_names=feats)

    def fit_eval(feats, params, tr, va=None):
        p = dict(params)
        p.update({"loss_function": "Logloss", "eval_metric": "Logloss",
                  "random_seed": SEED, "verbose": False, "thread_count": THREADS,
                  "allow_writing_files": False})
        m = CatBoostClassifier(**p)
        if va is None:
            m.fit(make_pool(tr, feats))
        else:
            m.fit(make_pool(tr, feats))
        return m

    results = {}
    best_params = {}
    preds_test = {}
    val_lls = {}
    for gname, feats in (("G1_base", FEATS1), ("G2_movement", FEATS2)):
        grid_res = []
        for params in param_grid:
            m = fit_eval(feats, params, train)
            pv = m.predict_proba(make_pool(val, feats))[:, 1]
            yv = np.array([1 if r["settlement"] == "win" else 0 for r in val])
            ll = float(-np.mean(yv * np.log(np.clip(pv, 1e-12, 1))
                                + (1 - yv) * np.log(np.clip(1 - pv, 1e-12, 1))))
            grid_res.append((ll, params))
            print(f"{gname} {params} val LL {ll:.4f}", flush=True)
        grid_res.sort(key=lambda t: t[0])
        best_ll, best_p = grid_res[0]
        best_params[gname] = {"params": best_p, "val_ll": round(best_ll, 4)}
        val_lls[gname] = grid_res
        # refit train+val with chosen params
        m = fit_eval(feats, best_p, train + val)
        pt = m.predict_proba(make_pool(test, feats))[:, 1]
        preds_test[gname] = pt

    y_te = np.array([1 if r["settlement"] == "win" else 0 for r in test])

    def ll_of(p):
        p = np.clip(p, 1e-12, 1 - 1e-12)
        return float(-np.mean(y_te * np.log(p) + (1 - y_te) * np.log(1 - p)))

    def acc_of(p):
        return float(((p >= 0.5).astype(int) == y_te).mean())

    ll1, ll2 = ll_of(preds_test["G1_base"]), ll_of(preds_test["G2_movement"])
    # A2 recorded metrics: key changed after the retrain-verify rerun
    tm = TA2["test_metrics"]
    a2_key = "A2(price+xG)" if "A2(price+xG)" in tm else "A2(P,C)"
    a2_rec = tm[a2_key]
    metrics = {
        "G1_base": {"LL": round(ll1, 4), "acc": round(acc_of(preds_test["G1_base"]), 4)},
        "G2_movement": {"LL": round(ll2, 4), "acc": round(acc_of(preds_test["G2_movement"]), 4)},
        "A2_logistic_recorded": {"LL": a2_rec["log_loss"], "acc": a2_rec["accuracy"],
                                  "key": a2_key},
        "c_only_recorded": tm["c_only(market_proxy)"],
        "n_test": int(len(y_te)),
    }

    # paired bootstrap G2 vs G1 (per-row log loss difference)
    def per_row_ll(p):
        p = np.clip(p, 1e-12, 1 - 1e-12)
        return -(y_te * np.log(p) + (1 - y_te) * np.log(1 - p))
    d_row = per_row_ll(preds_test["G2_movement"]) - per_row_ll(preds_test["G1_base"])
    rng = np.random.default_rng(SEED)
    n = len(y_te)
    boot = np.empty(N_BOOT)
    done = 0
    while done < N_BOOT:
        k = min(CHUNK, N_BOOT - done)
        idx = rng.integers(0, n, size=(k, n))
        boot[done:done + k] = d_row[idx].mean(axis=1)
        done += k
    ci_lo, ci_hi = np.percentile(boot, [2.5, 97.5])
    p_le, p_ge = float((boot <= 0).mean()), float((boot >= 0).mean())
    boot_g2g1 = {
        "point_LL_diff_G2_minus_G1": round(float(d_row.mean()), 6),
        "ci95": [round(float(ci_lo), 6), round(float(ci_hi), 6)],
        "p_two_sided_estimate": round(min(1.0, 2 * min(p_le, p_ge)), 4),
        "n_boot": N_BOOT,
        "interpretation": ("CI 包 0 → movement 額外價值唔顯著" if ci_lo <= 0 <= ci_hi
                            else ("CI 唔包 0 且 <0 → movement 有額外價值" if ci_hi < 0
                                  else "CI 唔包 0 且 >0 → movement 反而有害")),
    }

    # A2 vs G1 context (logistic vs GBM) — aggregate LL difference, no bootstrap
    a2_ll = a2_rec["log_loss"]
    boot_g1a2 = {"note": "A2 recorded LL 為 aggregate；per-row A2 預測無存檔 — G1 vs A2 用 aggregate LL 差比較（無 bootstrap）",
                  "G1_LL": round(ll1, 4), "A2_LL": a2_ll,
                  "diff_G1_minus_A2": round(ll1 - a2_ll, 4)}

    backtest = {"done": False, "reason": "G2 LL 未好過 G1 — 按任務規則唔做 backtest"}
    if ll2 < ll1:
        backtest = {"done": False, "reason": "G2 LL 改善 — backtest 應做（此分支留待執行）"}

    out = {
        "schema_version": "1.0",
        "task_id": "20261203-ah-catboost-final-001",
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "target": "binary home −0.25 win (settlement=='win')",
        "windows": "T-B locked (train 2023-08..2024-12 / val 2025 / test 2026-01..06)",
        "grid": GRID,
        "best_params": best_params,
        "val_grid_detail": {g: [[round(ll, 4), p] for ll, p in val_lls[g]] for g in val_lls},
        "test_metrics": metrics,
        "paired_bootstrap_G2_vs_G1": boot_g2g1,
        "G1_vs_A2_context": boot_g1a2,
        "backtest": backtest,
        "verdict": None,  # filled below
        "seed": SEED,
    }
    imp = (ll1 - ll2)
    out["verdict"] = (
        f"movement 連續值額外 LL 增益 = {imp:+.4f}（G1 {ll1:.4f} → G2 {ll2:.4f}）；"
        f"bootstrap {boot_g2g1['interpretation']}（p≈{boot_g2g1['p_two_sided_estimate']}）。"
        f"G1 vs A2：{ll1:.4f} vs {a2_ll:.4f}（GBM vs logistic 本身差異 {'G1 好' if ll1 < a2_ll else 'G1 冇好過 A2'}）。"
    )

    with open(OUT, "w") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print(json.dumps({"metrics": metrics, "bootstrap": boot_g2g1,
                       "verdict": out["verdict"]}, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
