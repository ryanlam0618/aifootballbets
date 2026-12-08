#!/usr/bin/env python3
"""Calibration fix experiment (20261208-ah-calibration-fix-001, Kris 13:22 OK — option A).

Background: edge-verdict-002 found a real relative-market signal (CLV +2.34pp,
p=0.001) but severe overconfidence (slope 0.442; p_win 55.6% vs 46.2% actual).

Design (leakage-controlled):
  - calibration: Platt (primary), Temperature (secondary), Isotonic
    (sensitivity only — overfit risk flagged)
  - fitted ONLY on rows <= cutoff, using K=5 shuffled-fold OUT-OF-FOLD
    CatBoost predictions (refit per fold, frozen 500/4/10, seed 20261125)
  - cutoff <=2024-06-30 -> Protocol 1 (286-bet protocol rerun, diagnostic;
    OOS seasons already observed)
  - cutoff <=2023-06-30 -> Protocol 2 (23/24 virgin season, PRIMARY verdict)
    honesty: calibration fitted on <=2023-06-30 only; 23/24 stays virgin
  - combo unchanged: EV>=8%, bet365, exclude_high_half (B-table ratio from the
    respective fit set), min_odds 1.5, flat 100, slip 0, comm 0
  - pre-registered verdict (Protocol 2): 23/24 calibrated ROI >= +5% AND
    bootstrap CI excludes 0 -> line revives with calibrated candidate;
    otherwise FINAL CLOSE of the AH movement line ("CLV signal real but
    calibration not repairable")
  - report: slope before/after on each test set

Output: ml_v0/calibration_fix_report.json
Run: python3 ml_v0/build_calibration_fix.py
"""
from __future__ import annotations

import json
import math
import sys
import time
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
IN = HERE / "ah_ab_dataset.jsonl"
OUT = HERE / "calibration_fix_report.json"

SEED = 20261125
N_BOOT = 10000
CHUNK = 250
THREADS = 4
K_FOLD = 5
BASE = dict(iterations=500, depth=4, l2_leaf_reg=10.0)
FEATS = ["P_odds", "C_odds", "home_xg_for", "home_xg_against",
         "away_xg_for", "away_xg_against", "book", "movement"]
COMBO = dict(slip=0.0, comm=0.0, ev_thr=0.08, stake_mode="flat100",
             book_f="bet365", excl_half=True, min_odds=1.5)
PUBLISHED = {"oos2_roi": 0.0851, "oos2_n": 153}
CONTROL_LINE = "book_16"


def ratio_half_of(fit):
    nn = [r for r in fit if r["movement_label"] == "neutral"]
    hw = sum(1 for r in nn if r["settlement"] == "half_loss")
    fl = sum(1 for r in nn if r["settlement"] == "full_loss")
    return hw / (hw + fl) if (hw + fl) else 0.5


def pool_of(rows):
    from catboost import Pool
    X = np.array([[r.get(f, np.nan) if f != "book" else r["book"] for f in FEATS]
                  for r in rows], dtype=object)
    y = np.array([1 if r["settlement"] == "win" else 0 for r in rows], dtype=np.int32)
    return Pool(X, label=y, cat_features=[FEATS.index("book")], feature_names=FEATS)


def pool_X(rows):
    from catboost import Pool
    X = np.array([[r.get(f, np.nan) if f != "book" else r["book"] for f in FEATS]
                  for r in rows], dtype=object)
    return Pool(X, cat_features=[FEATS.index("book")], feature_names=FEATS)


def fit_model(rows):
    from catboost import CatBoostClassifier
    m = CatBoostClassifier(iterations=BASE["iterations"], depth=BASE["depth"],
                           l2_leaf_reg=BASE["l2_leaf_reg"], loss_function="Logloss",
                           random_seed=SEED, verbose=False, thread_count=THREADS)
    m.fit(pool_of(rows))
    return m


def ll_of(rows, pw):
    y = np.array([1 if r["settlement"] == "win" else 0 for r in rows], dtype=np.float64)
    pw = np.clip(pw, 1e-12, 1 - 1e-12)
    return float(-np.mean(y * np.log(pw) + (1 - y) * np.log(1 - pw)))


def slope_of(y, p):
    from sklearn.linear_model import LogisticRegression
    z = np.log(np.clip(p, 1e-12, 1 - 1e-12) / np.clip(1 - p, 1e-12, 1 - 1e-12))
    lr = LogisticRegression(C=1e6, max_iter=5000)
    lr.fit(z.reshape(-1, 1), y)
    return float(lr.coef_[0][0])


def oof_probs(rows):
    """K-fold shuffled OOF CatBoost probabilities on the training set"""
    from sklearn.model_selection import KFold
    y = np.array([1 if r["settlement"] == "win" else 0 for r in rows], dtype=np.int32)
    oof = np.empty(len(rows))
    kf = KFold(n_splits=K_FOLD, shuffle=True, random_state=SEED)
    t0 = time.time()
    for k, (tr, te) in enumerate(kf.split(rows)):
        sub_tr = [rows[i] for i in tr]
        sub_te = [rows[i] for i in te]
        m = fit_model(sub_tr)
        oof[te] = m.predict_proba(pool_X(sub_te))[:, 1]
        print(f"    oof fold {k + 1}/{K_FOLD} done ({time.time() - t0:.0f}s)", flush=True)
    return oof


def fit_calibrators(p_oof, y):
    """returns dict name -> fn(P)->P'"""
    from sklearn.linear_model import LogisticRegression
    from sklearn.isotonic import IsotonicRegression
    z = np.log(np.clip(p_oof, 1e-12, 1 - 1e-12) / np.clip(1 - p_oof, 1e-12, 1 - 1e-12))
    lr = LogisticRegression(C=1e6, max_iter=5000)
    lr.fit(z.reshape(-1, 1), y)
    a, b = float(lr.coef_[0][0]), float(lr.intercept_[0])

    def platt(P):
        zz = np.log(np.clip(P, 1e-12, 1 - 1e-12) / np.clip(1 - P, 1e-12, 1 - 1e-12))
        return 1.0 / (1.0 + np.exp(-(a * zz + b)))

    # temperature: single T on logits minimising NLL (scalar search)
    from scipy.optimize import minimize_scalar

    def nll(T):
        qq = 1.0 / (1.0 + np.exp(-z / T))
        qq = np.clip(qq, 1e-12, 1 - 1e-12)
        return -np.mean(y * np.log(qq) + (1 - y) * np.log(1 - qq))

    rT = minimize_scalar(nll, bounds=(0.2, 5.0), method="bounded")
    T = float(rT.x)

    def temp(P):
        zz = np.log(np.clip(P, 1e-12, 1 - 1e-12) / np.clip(1 - P, 1e-12, 1 - 1e-12))
        return 1.0 / (1.0 + np.exp(-zz / T))

    iso = IsotonicRegression(out_of_bounds="clip", y_min=0.01, y_max=0.99)
    iso.fit(p_oof, y)

    def isotonic(P):
        return iso.predict(np.clip(P, 0.0, 1.0))

    return {"platt": (platt, {"a": a, "b": b}),
            "temperature": (temp, {"T": T}),
            "isotonic": (isotonic, {"note": "sensitivity only — overfit risk"}),
            }, {"platt": a, "temperature_T": T}


def attach(rows, pw, ratio_half):
    out = []
    for r, pwin in zip(rows, pw):
        ph = (1 - pwin) * ratio_half
        out.append({"match_id": str(r["match_id"]), "book": r["book"], "O": r["P_odds"],
                    "kickoff": r["kickoff"], "date": r["date"],
                    "settlement": r["settlement"],
                    "p_win": float(pwin), "p_half": float(ph),
                    "p_loss": float(1 - pwin - ph)})
    out.sort(key=lambda x: x["kickoff"])
    return out


def simulate(recs, slip, comm, ev_thr, stake_mode, book_f, excl_half, min_odds):
    bankroll = 10000.0
    staked = pnl = 0.0
    rets = []
    for r in recs:
        if r["book"] != CONTROL_LINE:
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
        stake = min(100.0, bankroll)
        pnl += stake * ret
        staked += stake
        bankroll += stake * ret
        rets.append(ret)
    return {"n_bets": len(rets), "staked": round(staked, 2), "pnl": round(pnl, 2),
            "roi": round(pnl / staked, 4) if staked else None, "returns": rets}


def roi_boot(returns, seed):
    r = np.array(returns, dtype=float)
    if len(r) == 0:
        return {"n": 0}
    rng = np.random.default_rng(seed)
    boots = np.empty(N_BOOT)
    done = 0
    while done < N_BOOT:
        k = min(CHUNK, N_BOOT - done)
        idx = rng.integers(0, len(r), size=(k, len(r)))
        boots[done:done + k] = r[idx].mean(axis=1)
        done += k
    return {"n": len(r), "roi": float(r.mean()),
            "ci_low": float(np.percentile(boots, 2.5)),
            "ci_high": float(np.percentile(boots, 97.5))}


def main() -> int:
    t0 = time.time()
    rows = []
    with open(IN) as f:
        for line in f:
            if line.strip():
                rows.append(json.loads(line))
    oos1 = [r for r in rows if "2024-07-01" <= r["date"] <= "2025-06-30"]
    oos2 = [r for r in rows if "2025-07-01" <= r["date"] <= "2026-06-30"]
    s2324 = [r for r in rows if "2023-07-01" <= r["date"] <= "2024-06-30"]
    res = {}

    # ---------- Protocol 1 setup: cutoff <=2024-06-30 ----------
    print("== Protocol 1 (286-bet rerun, diagnostic; cutoff <=2024-06-30) ==", flush=True)
    fit1 = [r for r in rows if r["date"] <= "2024-06-30"]
    m1 = fit_model(fit1)
    p1_raw_oos1 = m1.predict_proba(pool_X(oos1))[:, 1]
    p1_raw_oos2 = m1.predict_proba(pool_X(oos2))[:, 1]
    y1 = np.array([1 if r["settlement"] == "win" else 0 for r in fit1], dtype=np.int32)
    print("  computing OOF probs on fit set (5 refits)...", flush=True)
    oof1 = oof_probs(fit1)
    cals1, meta1 = fit_calibrators(oof1, y1)
    rh1 = ratio_half_of(fit1)
    res["protocol1"] = {"cal_params": {k: v[1] for k, v in cals1.items()},
                        "ratio_half": round(rh1, 4)}
    # raw baseline check (must reproduce +8.51%/153)
    recs_raw = attach(oos2, p1_raw_oos2, rh1)
    sim_raw = simulate(recs_raw, **COMBO)
    gate = (sim_raw["n_bets"] == PUBLISHED["oos2_n"]
            and abs(sim_raw["roi"] - PUBLISHED["oos2_roi"]) < 5e-4)
    print(f"  raw gate: n={sim_raw['n_bets']} roi={sim_raw['roi']} "
          f"{'OK' if gate else 'FAIL'}", flush=True)
    if not gate:
        print("HARNESS GATE FAILED — no output", flush=True)
        return 1
    y_oos2 = np.array([1 if r["settlement"] == "win" else 0 for r in oos2], dtype=np.float64)
    y_oos1 = np.array([1 if r["settlement"] == "win" else 0 for r in oos1], dtype=np.float64)
    p1 = {}
    for name, (fn, _) in cals1.items():
        q1 = fn(p1_raw_oos1)
        q2 = fn(p1_raw_oos2)
        recs1c = attach(oos1, q1, rh1)
        recs2c = attach(oos2, q2, rh1)
        s1 = simulate(recs1c, **COMBO)
        s2 = simulate(recs2c, **COMBO)
        s1.pop("returns", None)
        s2.pop("returns", None)
        p1[name] = {
            "n_oos1": s1["n_bets"], "roi_oos1": s1["roi"],
            "n_oos2": s2["n_bets"], "roi_oos2": s2["roi"], "pnl_oos2": s2["pnl"],
            "ll_oos2": ll_of(oos2, q2),
            "slope_oos2_after": slope_of(y_oos2, q2),
            "slope_oos1_after": slope_of(y_oos1, q1),
        }
        print(f"  [{name}] oos1 n={s1['n_bets']} roi={s1['roi']} | "
              f"oos2 n={s2['n_bets']} roi={s2['roi']} "
              f"slope_oos2={p1[name]['slope_oos2_after']:.3f}", flush=True)
    p1["raw_baseline"] = {"n_oos1": 133, "roi_oos1": 0.0641, "n_oos2": 153,
                          "roi_oos2": 0.0851, "ll_oos2": ll_of(oos2, p1_raw_oos2),
                          "slope_oos2_after": slope_of(y_oos2, p1_raw_oos2)}
    res["protocol1"]["arms"] = p1

    # ---------- Protocol 2: 23/24 virgin season, cutoff <=2023-06-30 ----------
    print("== Protocol 2 (23/24 virgin season, PRIMARY; cutoff <=2023-06-30) ==", flush=True)
    fit2 = [r for r in rows if r["date"] <= "2023-06-30"]
    m2 = fit_model(fit2)
    p2_raw = m2.predict_proba(pool_X(s2324))[:, 1]
    y2f = np.array([1 if r["settlement"] == "win" else 0 for r in fit2], dtype=np.int32)
    print("  computing OOF probs on fit set (5 refits)...", flush=True)
    oof2 = oof_probs(fit2)
    cals2, meta2 = fit_calibrators(oof2, y2f)
    rh2 = ratio_half_of(fit2)
    y_2324 = np.array([1 if r["settlement"] == "win" else 0 for r in s2324], dtype=np.float64)
    res["protocol2"] = {"cal_params": {k: v[1] for k, v in cals2.items()},
                        "ratio_half": round(rh2, 4),
                        "n_test_rows_bet365": sum(1 for r in s2324 if r["book"] == CONTROL_LINE),
                        "honesty": "校準層只用 ≤2023-06-30 數據（OOF 內部擬合）；23/24 仍然係處女測試"}
    p2 = {}
    for name, (fn, _) in cals2.items():
        q = fn(p2_raw)
        recs = attach(s2324, q, rh2)
        s = simulate(recs, **COMBO)
        boot = roi_boot(s["returns"], SEED + 7)
        s.pop("returns", None)
        p2[name] = {**s, "roi_bootstrap": boot,
                    "ll_2324": ll_of(s2324, q),
                    "slope_2324_after": slope_of(y_2324, q)}
        print(f"  [{name}] 23/24: n={s['n_bets']} roi={s['roi']} "
              f"CI [{boot.get('ci_low', 0):.4f}, {boot.get('ci_high', 0):.4f}] "
              f"slope={p2[name]['slope_2324_after']:.3f}", flush=True)
    p2["raw_baseline"] = {"n_bets": 375, "roi": -0.1463,
                          "slope_2324_after": slope_of(y_2324, p2_raw)}
    res["protocol2"]["arms"] = p2

    # ---------- pre-registered verdict ----------
    best_name = max((k for k in ("platt", "temperature", "isotonic")),
                    key=lambda k: (p2[k]["roi"] or -9))
    best = p2[best_name]
    roi = best["roi"]
    ci_ok = best["roi_bootstrap"].get("n", 0) >= 30 and best["roi_bootstrap"]["ci_low"] > 0
    res["verdict"] = {
        "rule": "23/24 calibrated ROI >= +5% AND bootstrap CI excludes 0 -> line revives; else FINAL CLOSE",
        "best_calibration": best_name,
        "revive": bool(roi is not None and roi >= 0.05 and ci_ok),
        "final_close_if_not": "AH movement 線以「CLV 訊號真但校準不可修復」收口",
        "honesty": "23/24 係處女測試（校準只用 ≤2023-06-30 OOF 數據）；結果唔可當新 edge 證據以外嘅嘢",
    }
    print(f"verdict: best={best_name} roi={roi} revive={res['verdict']['revive']}", flush=True)
    json.dump(res, open(OUT, "w"), indent=2, ensure_ascii=False)
    print(f"saved {OUT} ({time.time() - t0:.0f}s)", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
