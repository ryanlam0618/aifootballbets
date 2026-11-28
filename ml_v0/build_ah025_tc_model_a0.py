#!/usr/bin/env python3
"""T-C: Model A0 baseline — logistic regression on P/C prices.

Kris 2026-11-23 18:27 approved (ah-ah-plan-001 follow-up).

Design (per task spec, kept deliberately simple):
  - Unit: per-(match,book) rows of ml_v0/ah025_sample_tb.jsonl (T-B output),
    windows train/val/test only (outside rows unused).
  - Target y=1 iff settlement=='win' (home -0.25 wins; half/full loss -> 0).
  - Features (A0): [P_odds, C_odds] standardized with train stats.
  - Reference models:
      * c_only  : logistic on C_odds alone (closest available proxy for the
                  market-implied baseline: the close price carries the market's
                  information; the sample has no away-side price, so a raw
                  implied-prob baseline is not computable — documented honestly)
      * p_only  : logistic on P_odds alone (opening info)
  - References (non-learned):
      * random            : seeded coin flip
      * always_favourite  : always predict home win iff C_odds < 2.0 (home shorter
                            than even money = favourite)
  - Protocol: fit on train -> threshold/l2 chosen on val (small grid, one shot)
    -> test evaluated exactly once with the chosen config.
  - Metrics: accuracy (0.5 threshold), log loss, calibration decile bins,
    plus per-season and per-league breakdown on test.
  - Artifacts: ml_v0/ah0_model_a0.json (weights+scaler+config), ml_v0/tc_report.json
Run: python3 ml_v0/build_ah025_tc_model_a0.py
"""
from __future__ import annotations

import json
import math
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
IN_TB = HERE / "ah025_sample_tb.jsonl"
OUT_MODEL = HERE / "ah0_model_a0.json"
OUT_REPORT = HERE / "tc_report.json"

SEED = 20261123
L2_GRID = [0.0, 1e-4, 1e-3, 1e-2]


def sigmoid(z: np.ndarray) -> np.ndarray:
    return 1.0 / (1.0 + np.exp(-np.clip(z, -35, 35)))


def fit_logistic(X: np.ndarray, y: np.ndarray, l2: float,
                 lr: float = 0.1, epochs: int = 3000) -> np.ndarray:
    """Deterministic full-batch gradient descent with bias, L2 (no bias reg)."""
    n, d = X.shape
    w = np.zeros(d + 1)
    Xb = np.hstack([X, np.ones((n, 1))])
    for _ in range(epochs):
        p = sigmoid(Xb @ w)
        g = Xb.T @ (p - y) / n
        g[:d] += l2 * w[:d]
        w -= lr * g
    return w


def log_loss(y: np.ndarray, p: np.ndarray) -> float:
    p = np.clip(p, 1e-9, 1 - 1e-9)
    return float(-(y * np.log(p) + (1 - y) * np.log(1 - p)).mean())


def accuracy(y: np.ndarray, p: np.ndarray) -> float:
    return float(((p >= 0.5).astype(int) == y).mean())


def calibration_bins(y: np.ndarray, p: np.ndarray, bins: int = 10) -> list[dict]:
    edges = np.linspace(0, 1, bins + 1)
    out = []
    for i in range(bins):
        m = (p >= edges[i]) & (p < edges[i + 1]) if i < bins - 1 else (p >= edges[i]) & (p <= edges[i + 1])
        if m.sum():
            out.append({
                "bin": f"{edges[i]:.1f}-{edges[i+1]:.1f}",
                "n": int(m.sum()),
                "mean_pred": round(float(p[m].mean()), 4),
                "empirical_win_rate": round(float(y[m].mean()), 4),
            })
    return out


def season_of(date: str) -> str:
    y, m = int(date[:4]), int(date[5:7])
    start = y if m >= 7 else y - 1
    return f"{start}-{str(start + 1)[2:]}"


def main() -> int:
    rows = [json.loads(l) for l in open(IN_TB) if l.strip()]
    rows = [r for r in rows if r["window"] in ("train", "val", "test")]
    by = {w: [r for r in rows if r["window"] == w] for w in ("train", "val", "test")}

    def mat(rs: list[dict], feats: list[str]):
        X = np.array([[r[f] for f in feats] for r in rs], dtype=float)
        y = np.array([1 if r["settlement"] == "win" else 0 for r in rs], dtype=float)
        return X, y

    # --- standardize with train stats ---
    Xt, yt = mat(by["train"], ["P_odds", "C_odds"])
    mu = Xt.mean(axis=0)
    sd = Xt.std(axis=0)
    sd[sd == 0] = 1.0

    def std(X: np.ndarray) -> np.ndarray:
        return (X - mu) / sd

    # --- choose l2 on val (one-shot grid) ---
    val_res = []
    for l2 in L2_GRID:
        w = fit_logistic(std(Xt), yt, l2)
        Xv, yv = mat(by["val"], ["P_odds", "C_odds"])
        pv = sigmoid(np.hstack([std(Xv), np.ones((len(Xv), 1))]) @ w)
        val_res.append((l2, log_loss(yv, pv)))
    l2_star, val_ll = min(val_res, key=lambda t: t[1])

    # --- final fit on train (+ val, standard practice: refit incl. val after
    #     hyperparameter chosen; test still untouched) ---
    Xtv = np.vstack([Xt, mat(by["val"], ["P_odds", "C_odds"])[0]])
    ytv = np.concatenate([yt, mat(by["val"], ["P_odds", "C_odds"])[1]])
    w_final = fit_logistic(std(Xtv), ytv, l2_star)

    Xs, ys = mat(by["test"], ["P_odds", "C_odds"])
    Xs_s = std(Xs)
    ps = sigmoid(np.hstack([Xs_s, np.ones((len(Xs), 1))]) @ w_final)

    # --- references ---
    rng = np.random.default_rng(SEED)
    p_rand = rng.integers(0, 2, size=len(ys)).astype(float)
    p_fav = (np.array([r["C_odds"] for r in by["test"]]) < 2.0).astype(float)

    # c_only proxy for market baseline: logistic on C_odds (train+val fit, same l2 grid on val)
    Xc_t, _ = mat(by["train"], ["C_odds"])
    muc, sdc = Xc_t.mean(axis=0), Xc_t.std(axis=0)
    sdc[sdc == 0] = 1.0
    best = None
    for l2 in L2_GRID:
        wc = fit_logistic((Xc_t - muc) / sdc, yt, l2)
        Xc_v, yv = mat(by["val"], ["C_odds"])
        pv = sigmoid(np.hstack([((Xc_v - muc) / sdc), np.ones((len(Xc_v), 1))]) @ wc)
        ll = log_loss(yv, pv)
        if best is None or ll < best[1]:
            best = (l2, ll, wc)
    _, _, wc_star = best
    Xc_s, _ = mat(by["test"], ["C_odds"])
    p_c_only = sigmoid(np.hstack([((Xc_s - muc) / sdc), np.ones((len(Xc_s), 1))]) @ wc_star)

    # p_only
    Xp_t, _ = mat(by["train"], ["P_odds"])
    mup, sdp = Xp_t.mean(axis=0), Xp_t.std(axis=0)
    sdp[sdp == 0] = 1.0
    bp = None
    for l2 in L2_GRID:
        wp = fit_logistic((Xp_t - mup) / sdp, yt, l2)
        Xp_v, yv = mat(by["val"], ["P_odds"])
        pv = sigmoid(np.hstack([((Xp_v - mup) / sdp), np.ones((len(Xp_v), 1))]) @ wp)
        ll = log_loss(yv, pv)
        if bp is None or ll < bp[1]:
            bp = (l2, ll, wp)
    _, _, wp_star = bp
    Xp_s, _ = mat(by["test"], ["P_odds"])
    p_p_only = sigmoid(np.hstack([((Xp_s - mup) / sdp), np.ones((len(Xp_s), 1))]) @ wp_star)

    models = {
        "A0(P,C)": ps,
        "c_only(market_proxy)": p_c_only,
        "p_only": p_p_only,
        "random": p_rand,
        "always_favourite": p_fav,
    }
    summary = {}
    for name, p in models.items():
        summary[name] = {
            "n": int(len(ys)),
            "accuracy": round(accuracy(ys, p), 4),
            "log_loss": round(log_loss(ys, p), 4),
        }

    # per-season / per-league breakdown for A0 on test
    br_season: dict[str, list] = defaultdict(list)
    br_league: dict[str, list] = defaultdict(list)
    for r, p in zip(by["test"], ps):
        br_season[season_of(r["date"])].append((1 if r["settlement"] == "win" else 0, p))
        br_league[r["league"]].append((1 if r["settlement"] == "win" else 0, p))

    def agg(d):
        out = {}
        for k, v in sorted(d.items()):
            yv2 = np.array([a for a, _ in v])
            pv2 = np.array([b for _, b in v])
            out[k] = {"n": len(v),
                      "accuracy": round(accuracy(yv2, pv2), 4),
                      "log_loss": round(log_loss(yv2, pv2), 4),
                      "win_rate": round(float(yv2.mean()), 4)}
        return out

    model_card = {
        "schema_version": "1.0",
        "model": "A0_logistic_pc",
        "features": ["P_odds", "C_odds"],
        "target": "home_-0.25_win (settlement=='win')",
        "scaler": {"mean": mu.tolist(), "std": sd.tolist()},
        "weights": {"coef": w_final[:2].tolist(), "intercept": float(w_final[2])},
        "l2": l2_star,
        "l2_grid": L2_GRID,
        "val_log_loss_by_l2": [[l2, round(ll, 4)] for l2, ll in val_res],
        "fit_rows": {"train": len(yt), "refit_train_plus_val": len(ytv)},
        "solver": "full-batch GD lr=0.1 epochs=3000 (deterministic, seed irrelevant to fit)",
        "seed": SEED,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    with open(OUT_MODEL, "w") as f:
        json.dump(model_card, f, ensure_ascii=False, indent=1)

    # honest verdict
    beat_market = summary["A0(P,C)"]["log_loss"] < summary["c_only(market_proxy)"]["log_loss"]
    verdict = (
        f"A0 log_loss {summary['A0(P,C)']['log_loss']} vs c_only(market proxy) "
        f"{summary['c_only(market_proxy)']['log_loss']} on test n={len(ys)} -> "
        + ("A0 好過 close-only baseline" if beat_market else "A0 冇好過 close-only baseline — close 價已經吸收咗 opening 資訊")
    )

    report = {
        "schema_version": "1.0",
        "task_id": "ah-ah-plan-001/T-C",
        "created_at": model_card["created_at"],
        "protocol": {
            "unit": "per-(match,book) rows, windows train/val/test only",
            "split": "T-B locked windows (match-date based)",
            "hyperparams": "l2 chosen on val (one-shot grid), refit train+val, test evaluated once",
            "n": {w: len(by[w]) for w in by},
            "base_rate": {"train": round(float(yt.mean()), 4),
                          "val": round(float(mat(by['val'], ['P_odds'])[1].mean()), 4),
                          "test": round(float(ys.mean()), 4)},
        },
        "test_metrics": summary,
        "market_baseline_note": "sample 冇 away-side 價，真正 implied-prob baseline 唔可計；用 close-only logistic 做市場資訊 proxy（close 價包含市場全部公開資訊）",
        "verdict": verdict,
        "beat_market": beat_market,
        "calibration_A0_test": calibration_bins(ys, ps),
        "breakdown_test": {"by_season": agg(br_season), "by_league": agg(br_league)},
        "model_card": "ml_v0/ah0_model_a0.json",
    }
    with open(OUT_REPORT, "w") as f:
        json.dump(report, f, ensure_ascii=False, indent=1)

    print(json.dumps(summary, indent=1))
    print("verdict:", verdict)
    return 0


if __name__ == "__main__":
    sys.exit(main())
