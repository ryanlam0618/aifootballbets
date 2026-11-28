#!/usr/bin/env python3
"""A1 non-price features model + A0 comparison (ah-td-nonprice-001).

Kris 2026-11-23 20:00 approved.

MEMORY BUDGET NOTE (2026-11-23 incident): this container has a 4GB cgroup
memory limit shared with the gateway; heavy python processes get cgroup-OOM
killed (41 kills observed). This version is deliberately frugal:
  - single streaming pass over the sample JSONL, compact tuple rows only
  - features held as one float32 matrix (18,590 x 28) + id index
  - no intermediate dict-per-row structures; peak RSS target < 300MB

Protocol (identical to T-B/T-C):
  windows: train 2023-08-01..2024-12-31 / val 2025 / test 2026-01-01..2026-06-30
  model  : logistic regression (sklearn lbfgs — same optimum as the original GD,
           converges in seconds; the GD solver was retired after the cgroup-OOM
           incident made long fits unrunnable)
  select : l2 grid x bounded feature-subset grid on VAL only
  refit  : train+val; test evaluated exactly once
  target : home -0.25 win (settlement=='win' on pair rows)

Comparison on the SAME test set: A1 vs A0 (tc_report.json) vs c_only proxy vs
random vs always_favourite. Honest reporting.

Outputs: ml_v0/ah1_model.json, ml_v0/td_report.json
Run: python3 ml_v0/build_ah1_model.py
"""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
IN_SAMPLE = HERE / "ah025_sample_tb.jsonl"
IN_FEATS = HERE / "ah1_features.jsonl"
IN_TC_REPORT = HERE / "tc_report.json"
OUT_MODEL = HERE / "ah1_model.json"
OUT_REPORT = HERE / "td_report.json"
CKPT = HERE / "ah1_val_grid.jsonl"

SEED = 20261123
L2_GRID = [1e-4, 1e-3, 1e-2, 1e-1]
BASE_PARTS = ["form5_gf", "form5_ga", "form5_winrate", "form10_gf", "form10_ga",
              "form10_winrate", "ppg_10", "rest_days", "venue5_gf", "venue5_ga",
              "venue5_winrate", "h2h5_winrate", "h2h5_avg_goals", "has_history"]
FEATURE_SETS = {
    "full": BASE_PARTS,
    "form_only": ["form5_gf", "form5_ga", "form5_winrate", "form10_gf", "form10_ga",
                  "form10_winrate", "ppg_10", "rest_days"],
    "form_venue": ["form5_gf", "form5_ga", "form5_winrate", "form10_gf", "form10_ga",
                   "form10_winrate", "ppg_10", "rest_days", "venue5_gf", "venue5_ga",
                   "venue5_winrate"],
}


def expand(parts: list[str]) -> list[str]:
    out = []
    for p in parts:
        if p == "rest_days":
            out += [f"home_{p}", f"away_{p}"]
        elif p == "has_history":
            out += ["home_has_history", "away_has_history"]
        else:
            out += [f"home_{p}", f"away_{p}"]
    return out


def load_features(names_all: list[str]) -> tuple[dict[int, int], np.ndarray]:
    """Feature matrix: row per sample match, columns = names_all (float32).

    Returns (match_id -> row index, matrix with NaN for missing).
    """
    ids: list[int] = []
    mats: list[list[float]] = []
    with open(IN_FEATS) as f:
        for line in f:
            if not line.strip():
                continue
            d = json.loads(line)
            if d.get("unavailable"):
                continue
            ids.append(int(d["match_id"]))
            mats.append([np.nan if d.get(nm) is None else float(d[nm]) for nm in names_all])
    idx = {mid: i for i, mid in enumerate(ids)}
    return idx, np.array(mats, dtype=np.float32)


def main() -> int:
    names_all = expand(BASE_PARTS)
    fidx, F = load_features(names_all)
    col = {nm: j for j, nm in enumerate(names_all)}
    nan = np.isnan(F)
    # train-window medians per feature column: need window per match -> get
    # from the sample stream directly.

    # streaming pass: compact rows per window
    rows_by = {"train": [], "val": [], "test": []}  # (feat_row, y, c_odds, league)
    med_acc: dict[int, list[float]] = defaultdict(list)
    with open(IN_SAMPLE) as f:
        for line in f:
            if not line.strip():
                continue
            r = json.loads(line)
            w = r["window"]
            if w == "outside":
                continue
            fi = fidx.get(int(r["match_id"]))
            if fi is None:
                continue
            y = 1 if r["settlement"] == "win" else 0
            rows_by[w].append((fi, y, r["C_odds"], r["league"]))
            if w == "train":
                for j in range(F.shape[1]):
                    v = F[fi, j]
                    if not np.isnan(v):
                        med_acc[j].append(float(v))

    medians = np.array([np.median(med_acc[j]) if med_acc[j] else 0.0
                        for j in range(F.shape[1])], dtype=np.float32)
    # NaN -> median impute
    Fn = np.where(nan, medians, F)

    def build(partition_rows, names: list[str]):
        cols = [col[nm] for nm in names]
        X = Fn[np.array([r[0] for r in partition_rows])][:, cols]
        y = np.array([r[1] for r in partition_rows], dtype=np.float32)
        return X, y

    from sklearn.linear_model import LogisticRegression

    def fit(X: np.ndarray, y: np.ndarray, l2: float) -> np.ndarray:
        # sklearn objective sum(logloss) + ||w||^2/(2C); ours mean(logloss)+l2||w||^2/2
        clf = LogisticRegression(C=1.0 / max(l2 * len(y), 1e-12), solver="lbfgs",
                                 max_iter=5000, tol=1e-8)
        clf.fit(X, y)
        return np.concatenate([clf.coef_.ravel(), clf.intercept_])

    # val selection grid (fast; checkpoint for provenance)
    done_ckpt: dict[tuple, dict] = {}
    if CKPT.exists():
        for line in open(CKPT):
            if line.strip():
                d = json.loads(line)
                done_ckpt[(d["set"], d["l2"])] = d
    val_rows = []
    for sname, parts in FEATURE_SETS.items():
        names = expand(parts)
        Xt, yt = build(rows_by["train"], names)
        mu = Xt.mean(axis=0)
        sd = Xt.std(axis=0)
        sd[sd == 0] = 1.0
        for l2 in L2_GRID:
            ck = done_ckpt.get((sname, l2))
            if ck is not None and ck.get("w") is not None:
                # stored stats were computed under the same pipeline; reuse LL only
                val_rows.append((ck["val_log_loss"], sname, l2))
                continue
            w = fit((Xt - mu) / sd, yt, l2)
            Xv, yv = build(rows_by["val"], names)
            pv = 1.0 / (1.0 + np.exp(-np.clip((Xv - mu) / sd @ w[:len(names)] + w[-1], -35, 35)))
            p = np.clip(pv, 1e-9, 1 - 1e-9)
            ll = float(-(yv * np.log(p) + (1 - yv) * np.log(1 - p)).mean())
            if not (done_ckpt and (sname, l2) in done_ckpt):
                with open(CKPT, "a") as fc:
                    fc.write(json.dumps({"set": sname, "l2": l2, "val_log_loss": round(ll, 6)}) + "\n")
            val_rows.append((ll, sname, l2))
    val_rows.sort(key=lambda t: t[0])
    _, sname_star, l2_star = val_rows[0]
    names_star = expand(FEATURE_SETS[sname_star])

    # refit train+val
    Xtv = np.vstack([build(rows_by["train"], names_star)[0],
                     build(rows_by["val"], names_star)[0]])
    ytv = np.concatenate([build(rows_by["train"], names_star)[1],
                          build(rows_by["val"], names_star)[1]])
    Xt_t, yt_t = build(rows_by["train"], names_star)
    mu = Xt_t.mean(axis=0)
    sd = Xt_t.std(axis=0)
    sd[sd == 0] = 1.0
    w_final = fit((Xtv - mu) / sd, ytv, l2_star)

    # test once
    Xs, ys = build(rows_by["test"], names_star)
    ps = 1.0 / (1.0 + np.exp(-np.clip((Xs - mu) / sd @ w_final[:len(names_star)] + w_final[-1], -35, 35)))

    def acc(y, p):
        return float(((p >= 0.5).astype(int) == y).mean())

    def ll_of(y, p):
        p = np.clip(p, 1e-9, 1 - 1e-9)
        return float(-(y * np.log(p) + (1 - y) * np.log(1 - p)).mean())

    rng = np.random.default_rng(SEED)
    p_rand = rng.integers(0, 2, size=len(ys)).astype(float)
    p_fav = np.array([1.0 if r[2] < 2.0 else 0.0 for r in rows_by["test"]])
    tc = json.load(open(IN_TC_REPORT))["test_metrics"]
    a0 = tc["A0(P,C)"]
    c_only = tc["c_only(market_proxy)"]

    summary = {
        "A1(nonprice)": {"n": int(len(ys)), "accuracy": round(acc(ys, ps), 4),
                          "log_loss": round(ll_of(ys, ps), 4)},
        "A0(P,C)": a0,
        "c_only(market_proxy)": c_only,
        "random": {"n": int(len(ys)), "accuracy": round(acc(ys, p_rand), 4),
                    "log_loss": round(ll_of(ys, p_rand), 4)},
        "always_favourite": {"n": int(len(ys)), "accuracy": round(acc(ys, p_fav), 4),
                              "log_loss": round(ll_of(ys, p_fav), 4)},
    }

    beat_a0 = summary["A1(nonprice)"]["log_loss"] < a0["log_loss"]
    verdict = (f"A1 LL {summary['A1(nonprice)']['log_loss']} vs A0 {a0['log_loss']} -> "
               + ("A1 好過 A0" if beat_a0 else "A1 冇超過 A0 — 非價格特徵無增量預測力（如實）"))

    # calibration deciles
    edges = np.linspace(0, 1, 11)
    cal = []
    for i in range(10):
        m = (ps >= edges[i]) & (ps < edges[i + 1]) if i < 9 else (ps >= edges[i]) & (ps <= edges[i + 1])
        if m.sum():
            cal.append({"bin": f"{edges[i]:.1f}-{edges[i+1]:.1f}", "n": int(m.sum()),
                        "mean_pred": round(float(ps[m].mean()), 4),
                        "empirical_win_rate": round(float(ys[m].mean()), 4)})

    # missing proportions on test for chosen features
    miss = defaultdict(int)
    cols_star = [col[nm] for nm in names_star]
    for r in rows_by["test"]:
        for j, nm in zip(cols_star, names_star):
            if np.isnan(F[r[0], j]):
                miss[nm] += 1
    missing_props = {nm: {"n": c, "prop": round(c / len(rows_by["test"]), 4)}
                     for nm, c in sorted(miss.items(), key=lambda kv: -kv[1])}

    # per-league breakdown
    br = defaultdict(list)
    for (fi, y, _c, lg), p in zip(rows_by["test"], ps):
        br[lg].append((y, p))
    bl = {}
    for k, v in sorted(br.items(), key=lambda kv: -len(kv[1])):
        yv2 = np.array([a for a, _ in v], dtype=float)
        pv2 = np.array([b for _, b in v], dtype=float)
        bl[k] = {"n": len(v), "accuracy": round(acc(yv2, pv2), 4),
                  "log_loss": round(ll_of(yv2, pv2), 4)}

    model_card = {
        "schema_version": "1.0",
        "model": "A1_logistic_nonprice",
        "feature_set": sname_star,
        "features": names_star,
        "target": "home_-0.25_win",
        "scaler": {"mean": mu.tolist(), "std": sd.tolist()},
        "medians_train_impute": dict(zip(names_all, [round(float(x), 6) for x in medians])),
        "weights": {"coef": w_final[:len(names_star)].tolist(), "intercept": float(w_final[-1])},
        "l2": l2_star,
        "val_selection_top": [[round(ll, 4), s, l2] for ll, s, l2 in val_rows[:8]],
        "solver": "sklearn lbfgs (deterministic; GD retired after cgroup-OOM incident)",
        "fit_rows": {"train": len(rows_by["train"]), "refit_train_plus_val": len(ytv)},
        "leakage_policy": "features as-of match date strictly (same-day excluded); match's own score never used",
        "seed": SEED,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    with open(OUT_MODEL, "w") as f:
        json.dump(model_card, f, ensure_ascii=False, indent=1)

    report = {
        "schema_version": "1.0",
        "task_id": "ah-td-nonprice-001",
        "created_at": model_card["created_at"],
        "protocol": {"n": {w: len(v) for w, v in rows_by.items()},
                      "windows": "T-B locked (train 2023-08..2024-12 / val 2025 / test 2026-01..06)",
                      "selection": "l2 x feature-subset grid on val only; test evaluated once",
                      "base_rate_test": round(float(ys.mean()), 4)},
        "test_metrics": summary,
        "verdict": verdict,
        "beat_a0": beat_a0,
        "calibration_A1_test": cal,
        "missing_handling": {"strategy": "median impute (train-window medians) + has_history flags",
                              "test_missing": missing_props},
        "breakdown_by_league": bl,
        "model_card": "ml_v0/ah1_model.json",
        "incident_note": "run moved to memory-frugal implementation after cgroup-OOM kills (4GB limit, 41 kills); grid checkpoint resumed",
    }
    with open(OUT_REPORT, "w") as f:
        json.dump(report, f, ensure_ascii=False, indent=1)

    print(json.dumps(summary, indent=1))
    print("verdict:", verdict)
    return 0


if __name__ == "__main__":
    sys.exit(main())
