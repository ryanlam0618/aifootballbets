#!/usr/bin/env python3
"""Step 4 (ah-ab-combo-001): combine A×B and compare on the same test rows.

P(k) = sum_s P_A(s) * P_B(k|s)  (A's predicted movement distribution x B's
empirical outcome table). Comparisons on the SAME test rows:

  1. 3-class LL (win/half_loss/full_loss): combined vs marginal-P(k) baseline
  2. binary win-LL (headline, apples-to-apples): combined P(win) vs A2 direct
     (from saved ah2_model.json card — zero refit) vs c_only market proxy
     (logistic on C_odds, refit here: train+val, l2 grid on val)

Test rows only; test evaluated once (this is the one evaluation).
Output: ml_v0/ab_combine.json
Run: python3 ml_v0/combine_ab.py
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
IN_PROBS = HERE / "ah_model_a_test_probs.jsonl"
IN_DS = HERE / "ah_ab_dataset.jsonl"
M2 = json.load(open(HERE / "ah2_model.json"))
OUT = HERE / "ab_combine.json"

CLASSES_S = ["follow_home", "neutral", "fade_home"]
CLASSES_K = ["win", "half_loss", "full_loss"]


def sigmoid(z):
    return 1.0 / (1.0 + np.exp(-np.clip(z, -35, 35)))


def ll_of(y_idx, P, n_class=3):
    P = np.clip(P, 1e-12, 1 - 1e-12)
    return float(-np.mean(np.log(P[np.arange(len(y_idx)), y_idx])))


def main() -> int:
    B = json.load(open(HERE / "ah_model_b.json"))
    table = B["P_B_k_given_s"]
    marg = B["marginal_P_k"]

    # test rows: probs from model A + dataset fields (xG for A2 card)
    probs = []
    xg_by_key = {}
    with open(IN_PROBS) as f:
        for line in f:
            if line.strip():
                probs.append(json.loads(line))
    with open(IN_DS) as f:
        for line in f:
            if not line.strip():
                continue
            r = json.loads(line)
            if r["window"] != "test":
                continue
            xg_by_key[(r["match_id"], r["book"])] = r

    n = len(probs)
    k_idx = {k: i for i, k in enumerate(CLASSES_K)}
    s_idx = {s: i for i, s in enumerate(CLASSES_S)}

    P_A = np.array([[p["P_follow"], p["P_neutral"], p["P_fade"]] for p in probs])
    P_B = np.array([[table[s][k] for k in CLASSES_K] for s in CLASSES_S])
    P_comb = P_A @ P_B  # (n, 3)

    y = np.array([k_idx[p["settlement"]] for p in probs])

    # 3-class LLs
    ll_comb = ll_of(y, P_comb)
    P_marg = np.tile(np.array([marg[k] for k in CLASSES_K]), (n, 1))
    ll_marg = ll_of(y, P_marg)

    # binary win-LL: proper cross-entropy with TRUE y (win=1 / not=0).
    # BUG FIX 2026-12-02: the first version passed y_idx=zeros (treating every
    # row as a win), which computes -mean(ln p_win) instead of the true
    # cross-entropy and inflated all numbers.
    y_bin = np.array([1 if p["settlement"] == "win" else 0 for p in probs], dtype=int)

    def ll_binary(p_win, ybin):
        p = np.clip(p_win, 1e-12, 1 - 1e-12)
        return float(-np.mean(ybin * np.log(p) + (1 - ybin) * np.log(1 - p)))

    p_win_comb = P_comb[:, k_idx["win"]]
    ll_win_comb = ll_binary(p_win_comb, y_bin)

    # A2 direct from saved card
    mu2 = np.array(M2["scaler"]["mean"]); sd2 = np.array(M2["scaler"]["std"]); sd2[sd2 == 0] = 1
    w2 = np.array(M2["weights"]["coef"]); b2 = float(M2["weights"]["intercept"])
    med2 = M2["medians_train_impute"]
    X2 = np.empty((n, len(M2["features"])), dtype=np.float64)
    feats = M2["features"]
    for i, p in enumerate(probs):
        r = xg_by_key[(p["match_id"], p["book"])]
        v = {"P_odds": float(p["P_odds"]), "C_odds": float(p["C_odds"])}
        for c in ("home_xg_for", "home_xg_against", "away_xg_for", "away_xg_against"):
            x = r.get(c)
            v[c] = float(x) if x is not None else float(med2[c])
        v["has_xg_home"] = float(r["has_xg_home"])
        v["has_xg_away"] = float(r["has_xg_away"])
        X2[i] = [v[f] for f in feats]
    p_win_a2 = sigmoid(((X2 - mu2) / sd2) @ w2 + b2)
    ll_win_a2 = ll_binary(p_win_a2, y_bin)

    # c_only proxy: logistic on C_odds (train+val refit, l2 grid on val)
    from sklearn.linear_model import LogisticRegression
    ds_train = [json.loads(l) for l in open(IN_DS) if l.strip() and json.loads(l)["window"] == "train"]
    ds_val = [json.loads(l) for l in open(IN_DS) if l.strip() and json.loads(l)["window"] == "val"]
    Xc_t = np.array([[r["C_odds"]] for r in ds_train]); yc_t = np.array([1 if r["settlement"] == "win" else 0 for r in ds_train])
    muc, sdc = Xc_t.mean(axis=0), Xc_t.std(axis=0); sdc[sdc == 0] = 1
    best = None
    for l2 in (1e-4, 1e-3, 1e-2, 1e-1):
        clf = LogisticRegression(C=1.0 / max(l2 * len(yc_t), 1e-12), max_iter=5000)
        clf.fit((Xc_t - muc) / sdc, yc_t)
        Xc_v = np.array([[r["C_odds"]] for r in ds_val]); yv = np.array([1 if r["settlement"] == "win" else 0 for r in ds_val])
        pv = clf.predict_proba((Xc_v - muc) / sdc)[:, list(clf.classes_).index(1)]
        ll = float(-np.mean(yv * np.log(np.clip(pv, 1e-12, 1)) + (1 - yv) * np.log(np.clip(1 - pv, 1e-12, 1))))
        if best is None or ll < best[0]:
            best = (ll, clf)
    clf_c = best[1]
    Xc_s = np.array([[p["C_odds"]] for p in probs])
    p_win_c = clf_c.predict_proba((Xc_s - muc) / sdc)[:, list(clf_c.classes_).index(1)]
    ll_win_c = ll_binary(p_win_c, y_bin)

    out = {
        "schema_version": "1.0",
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "n_test_rows": n,
        "three_class_LL": {
            "combined_AxB": round(ll_comb, 4),
            "marginal_P_k_baseline": round(ll_marg, 4),
            "note": "3-class = win/half_loss/full_loss; A2 direct 係 binary 冇 3-class 拆分，headline 比較用下面 binary win-LL",
        },
        "binary_win_LL_headline": {
            "combined_AxB": round(ll_win_comb, 4),
            "A2_direct": round(ll_win_a2, 4),
            "c_only(market_proxy)": round(ll_win_c, 4),
        },
        "P_B_table_used": table,
        "mean_P_win": {"combined": round(float(p_win_comb.mean()), 4),
                        "A2": round(float(p_win_a2.mean()), 4),
                        "c_only": round(float(p_win_c.mean()), 4)},
    }
    with open(OUT, "w") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print(json.dumps(out, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
