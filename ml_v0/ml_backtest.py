#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ML auto-bets v2 (fully vectorized, no iterrows): train <=23/24, backtest 24-25 + 25-26.
S1 kaunitz / S2 catboost / S3 xgboost / S4 logreg / S5 ensemble. Flat 100/bet at best price."""
import json, time
from collections import defaultdict
import numpy as np
import pandas as pd

LOG = "/root/.openclaw/workspace-coding/aifootballbets/ml_v0/ml_backtest.log"
OUT = "/root/.openclaw/workspace/subagent_results/20261116-ml-autobets.json"
PARQUET = "/root/.openclaw/workspace-coding/aifootballbets/ml_v0/dataset_1x2.parquet"
SELS = ("home", "draw", "away")

def log(m):
    print(time.strftime("[%H:%M:%S] ") + str(m), flush=True)
    with open(LOG, "a") as f:
        f.write(time.strftime("[%H:%M:%S] ") + str(m) + "\n")

def main():
    df = pd.read_parquet(PARQUET)
    log(f"loaded {len(df)} match rows")

    # vectorized expansion: one frame per selection
    frames = []
    for sel in SELS:
        ren = {f"cons_prob_{sel}": "cons_prob", f"dev_best_{sel}": "dev_best",
               f"latest_med_{sel}": "latest_med", f"best_latest_{sel}": "best_latest",
               f"latest_min_{sel}": "latest_min", f"open_med_{sel}": "open_med",
               f"drop_pct_{sel}": "drop_pct", f"books_drop_{sel}": "books_drop",
               f"books_rose_{sel}": "books_rose", f"disp_{sel}": "disp",
               f"n_books_{sel}": "n_books", f"path_cnt_med_{sel}": "path_cnt",
               f"path_min_{sel}": "path_min", f"path_max_{sel}": "path_max"}
        f = df.rename(columns=ren)[["match", "date", "split", "league", "outcome"] + list(ren.values())].copy()
        f["sel"] = sel
        f["label"] = (f["outcome"] == sel).astype(int)
        oth = [f"cons_prob_{o}" for o in SELS if o != sel]
        f["cons_prob_oth_sum"] = df[oth].sum(axis=1)
        f["cons_prob_oth_max"] = df[oth].max(axis=1)
        frames.append(f)
    d = pd.concat(frames, ignore_index=True)
    log(f"expanded to {len(d)} selection-rows")

    FEATS = [c for c in d.columns if c not in ("match", "date", "split", "league", "sel", "outcome", "label", "best_latest")]
    d = d.sort_values("date").reset_index(drop=True)
    tr = d[d.split == "train"].reset_index(drop=True)
    te = d[d.split == "test"].reset_index(drop=True)
    tr_end = tr["date"].sort_values().iloc[int(len(tr) * 0.8)]
    val = tr[tr.date > tr_end].reset_index(drop=True)
    trn = tr[tr.date <= tr_end].reset_index(drop=True)
    log(f"train {len(trn)} / val {len(val)} / test {len(te)}")

    X_trn, y_trn = trn[FEATS].astype(float), trn["label"].astype(int)
    X_val = val[FEATS].astype(float)
    X_te = te[FEATS].astype(float)

    def summarize(f, label):
        if len(f) == 0:
            return {"strategy": label, "bets": 0}
        n = len(f)
        wins = int(f["win"].sum())
        pnl = float(f["profit"].sum())
        by = f.groupby(f["date"].str[:4])["profit"].sum().round(0).to_dict()
        return {"strategy": label, "bets": n, "wins": wins,
                "win_rate": round(wins / n, 4), "roi": round(pnl / (n * 100), 4),
                "final_flat_1w": round(10000 + pnl, 0), "pnl_by_year": by}

    def bets_from_mask(f, label):
        f2 = f[f["win_mask"]].copy()
        f2["strategy"] = label
        return f2

    all_test_bets = {}

    # ---- S1 kaunitz ----
    best_thr, best_roi = 0.03, -999
    for thr in (0.01, 0.02, 0.03, 0.05, 0.08):
        m = (trn["dev_best"] >= thr) & (trn["best_latest"] > 1.01)
        f = trn[m]
        if len(f) < 300:
            continue
        roi = float(f["profit_pre"].sum() / (len(f) * 100)) if "profit_pre" in f else None
        pnl = float((np.where(f["label"] == 1, 100 * (f["best_latest"] - 1), -100)).sum())
        roi = pnl / (len(f) * 100)
        log(f"S1 train thr={thr}: bets={len(f)} roi={roi:.4f}")
        if roi > best_roi:
            best_roi, best_thr = roi, thr
    m_te = (te["dev_best"] >= best_thr) & (te["best_latest"] > 1.01)
    f_te = te[m_te].copy()
    f_te["win"] = f_te["label"] == 1
    f_te["profit"] = np.where(f_te["win"], 100 * (f_te["best_latest"] - 1), -100)
    all_test_bets["S1_kaunitz"] = f_te
    s1_train_roi = round(best_roi, 4)
    log(f"S1 locked thr={best_thr}")

    # ---- ML models ----
    model_probs = {}
    for name in ("catboost", "xgboost", "logreg"):
        t0 = time.time()
        if name == "catboost":
            from catboost import CatBoostClassifier
            m = CatBoostClassifier(iterations=600, depth=6, learning_rate=0.06, loss_function="Logloss",
                                   verbose=0, random_seed=42)
            m.fit(X_trn, y_trn)
            pv = m.predict_proba(X_val)[:, 1]
            pt = m.predict_proba(X_te)[:, 1]
        elif name == "xgboost":
            from xgboost import XGBClassifier
            m = XGBClassifier(n_estimators=500, max_depth=6, learning_rate=0.06,
                              objective="binary:logistic", eval_metric="logloss",
                              random_state=42, n_jobs=4, verbosity=0)
            m.fit(X_trn, y_trn)
            pv = m.predict_proba(X_val)[:, 1]
            pt = m.predict_proba(X_te)[:, 1]
        else:
            from sklearn.linear_model import LogisticRegression
            from sklearn.preprocessing import StandardScaler
            from sklearn.impute import SimpleImputer
            from sklearn.pipeline import make_pipeline
            m = make_pipeline(SimpleImputer(strategy="constant", fill_value=0.0),
                              StandardScaler(), LogisticRegression(max_iter=2000, C=0.5))
            m.fit(X_trn, y_trn)
            pv = m.predict_proba(X_val)[:, 1]
            pt = m.predict_proba(X_te)[:, 1]
        model_probs[name] = {"val": pv, "test": pt}
        log(f"{name} trained in {time.time()-t0:.0f}s")
        val[name + "_p"] = pv
        te[name + "_p"] = pt

    ens_val = (val["catboost_p"] + val["xgboost_p"] + val["logreg_p"]) / 3
    ens_te = (te["catboost_p"] + te["xgboost_p"] + te["logreg_p"]) / 3

    strategies = [("S2_catboost", "catboost_p"), ("S3_xgboost", "xgboost_p"),
                  ("S4_logreg", "logreg_p"), ("S5_ensemble", None)]

    for name, col in strategies:
        if col is None:
            val_col, te_col = ens_val, ens_te
        else:
            val_col, te_col = val[col], te[col]
        best_thr, best_roi = 0.02, -999
        for thr in (0.0, 0.01, 0.02, 0.03, 0.05, 0.08):
            m = (val_col > val["cons_prob"] + thr) & (val["best_latest"] > 1.01)
            f = val[m]
            if len(f) < 200:
                continue
            pnl = float(np.where(f["label"] == 1, 100 * (f["best_latest"] - 1), -100).sum())
            roi = pnl / (len(f) * 100)
            log(f"{name} val thr={thr}: bets={len(f)} roi={roi:.4f}")
            if roi > best_roi:
                best_roi, best_thr = roi, thr
        m_te = (te_col > te["cons_prob"] + best_thr) & (te["best_latest"] > 1.01)
        f_te = te[m_te].copy()
        f_te["win"] = f_te["label"] == 1
        f_te["profit"] = np.where(f_te["win"], 100 * (f_te["best_latest"] - 1), -100)
        all_test_bets[name] = f_te
        log(f"{name} locked thr={best_thr} (val roi {best_roi:.4f})")

    # ---- summarize ----
    results = {}
    for name, f in all_test_bets.items():
        results[name] = summarize(f, name)
        if name == "S1_kaunitz":
            results[name]["train_thr"] = best_thr
            results[name]["train_roi"] = s1_train_roi
        log(f"{name} TEST: {json.dumps({k: results[name][k] for k in ('bets','win_rate','roi','final_flat_1w')})}")

    # market baseline
    f_all = te.copy()
    f_all["win"] = f_all["label"] == 1
    f_all["profit"] = np.where(f_all["win"], 100 * (f_all["best_latest"] - 1), -100)
    results["baseline_all_bets"] = summarize(f_all, "baseline: bet every selection at best price")

    with open(OUT, "w") as fh:
        json.dump(results, fh, ensure_ascii=False, indent=1, default=str)
    log("ARTIFACT: " + OUT)

if __name__ == "__main__":
    main()
