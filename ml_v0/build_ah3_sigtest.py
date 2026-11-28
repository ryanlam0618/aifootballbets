#!/usr/bin/env python3
"""Significance test A3 vs A2 (ah-tc-model-a3-sigtest-001) — ZERO-FIT version.

Memory strategy (cgroup 4GB, ~50MB headroom incident 2026-11-25): this version
imports NOTHING heavy — no sklearn, no scipy:
  - A3/A2 predictions come from the SAVED model cards (ah3_model.json /
    ah2_model.json: weights, scaler, medians — recorded when those tasks ran);
    no fitting at all
  - McNemar exact binomial via math.comb
  - paired bootstrap via chunked numpy resampling
Peak RSS target < 150MB.

Outputs: ml_v0/ah3_sigtest.json
Run: python3 ml_v0/build_ah3_sigtest.py
"""
from __future__ import annotations

import json
import math
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
IN_SAMPLE = HERE / "ah025_sample_tb.jsonl"
M3 = json.load(open(HERE / "ah3_model.json"))
M2 = json.load(open(HERE / "ah2_model.json"))
OUT = HERE / "ah3_sigtest.json"

SEED = 20261125
N_BOOT = 10000
CHUNK = 250


def sigmoid(z):
    return 1.0 / (1.0 + np.exp(-np.clip(z, -35, 35)))


def ll_of(y, p):
    p = np.clip(p, 1e-9, 1 - 1e-9)
    return -(y * np.log(p) + (1 - y) * np.log(1 - p))


def acc_of(y, p):
    return float(((p >= 0.5).astype(int) == y).mean())


def predict(card, rows, xg):
    """rows: (match_id, y, P, C); card: saved model card. Returns p vector."""
    names = card["features"]
    mu = np.array(card["scaler"]["mean"], dtype=np.float64)
    sd = np.array(card["scaler"]["std"], dtype=np.float64)
    sd[sd == 0] = 1.0
    w = np.array(card["weights"]["coef"], dtype=np.float64)
    b = float(card["weights"]["intercept"])
    med = card["medians_train_impute"] if "medians_train_impute" in card else card["medians_train_xgonly_impute"]
    X = np.empty((len(rows), len(names)), dtype=np.float64)
    for i, (mid, _y, P, C) in enumerate(rows):
        d = xg.get(mid, {})
        v = {"P_odds": float(P), "C_odds": float(C)}
        for c in ("home_xg_for", "home_xg_against", "away_xg_for", "away_xg_against"):
            x = d.get(c)
            v[c] = float(x) if x is not None else float(med[c])
        v["has_xg_home"] = 1.0 if d.get("home_xg_for") is not None else 0.0
        v["has_xg_away"] = 1.0 if d.get("away_xg_for") is not None else 0.0
        X[i] = [v[nm] for nm in names]
    return sigmoid(((X - mu) / sd) @ w + b)


def main() -> int:
    sys.path.insert(0, "/root/.openclaw/workspace/oddsharvester/scripts")
    sys.path.insert(0, "/root/.openclaw/workspace-coding/aifootballbets")
    from afbdb.connection import afb_mysql_connect

    conn = afb_mysql_connect(ensure_schema=False)
    cur = conn.cursor()

    rows_by = {"train": [], "val": [], "test": []}
    all_ids = set()
    with open(IN_SAMPLE) as f:
        for line in f:
            if not line.strip():
                continue
            r = json.loads(line)
            if r["window"] == "outside":
                continue
            mid = int(r["match_id"])
            rows_by[r["window"]].append(
                (mid, 1 if r["settlement"] == "win" else 0, r["P_odds"], r["C_odds"]))
            all_ids.add(mid)

    ids = sorted(all_ids)
    team_of = {}
    for i in range(0, len(ids), 1000):
        q = ",".join(map(str, ids[i:i + 1000]))
        cur.execute(f"SELECT match_id, home_team_id, away_team_id FROM matches WHERE match_id IN ({q})")
        for mid, h, a in cur.fetchall():
            team_of[mid] = (int(h), int(a))
    xg = {}
    for i in range(0, len(ids), 1000):
        q = ",".join(map(str, ids[i:i + 1000]))
        cur.execute(f"""SELECT match_id, team_id, rolling_xg_for, rolling_xg_against
                        FROM afb_team_rolling_xg WHERE match_id IN ({q})""")
        for mid, tid, xf, xa in cur.fetchall():
            if mid not in team_of:
                continue
            h, a = team_of[mid]
            d = xg.setdefault(mid, {})
            if tid == h:
                d["home_xg_for"], d["home_xg_against"] = float(xf), float(xa)
            elif tid == a:
                d["away_xg_for"], d["away_xg_against"] = float(xf), float(xa)

    test_cov = [r for r in rows_by["test"]
                if xg.get(r[0], {}).get("home_xg_for") is not None
                and xg.get(r[0], {}).get("away_xg_for") is not None]
    y = np.array([r[1] for r in test_cov], dtype=np.float64)

    p3 = predict(M3, test_cov, xg)
    p2 = predict(M2, test_cov, xg)

    ll3 = ll_of(y, p3)
    ll2 = ll_of(y, p2)

    # reproduction checks vs recorded metrics
    ta3 = json.load(open(HERE / "ta3_report.json"))
    repro = {
        "A3_subset_LL": {"recomputed": round(float(ll3.mean()), 4),
                          "recorded": ta3["covered_subset_analysis"]["A3_xgonly"]["log_loss"]},
        "A2_subset_LL": {"recomputed": round(float(ll2.mean()), 4),
                          "recorded": ta3["covered_subset_analysis"]["A2(price+xG)"]["log_loss"]},
    }
    repro["all_ok"] = all(abs(v["recomputed"] - v["recorded"]) < 5e-4
                           for v in repro.values() if isinstance(v, dict))

    # ---- paired bootstrap (chunked) ----
    rng = np.random.default_rng(SEED)
    n = len(y)
    diffs = ll3 - ll2
    boot = np.empty(N_BOOT, dtype=np.float64)
    done = 0
    while done < N_BOOT:
        k = min(CHUNK, N_BOOT - done)
        idx = rng.integers(0, n, size=(k, n))
        boot[done:done + k] = diffs[idx].mean(axis=1)
        done += k
    ci_lo, ci_hi = np.percentile(boot, [2.5, 97.5])
    p_le = float((boot <= 0).mean())
    p_ge = float((boot >= 0).mean())

    boot_summary = {
        "point_estimate_LL_diff_A3_minus_A2": round(float(diffs.mean()), 6),
        "ci95": [round(float(ci_lo), 6), round(float(ci_hi), 6)],
        "p_two_sided_estimate": round(min(1.0, 2 * min(p_le, p_ge)), 4),
        "p_le0": round(p_le, 4), "p_ge0": round(p_ge, 4),
        "n_boot": N_BOOT,
        "interpretation": ("CI 包 0 → 唔顯著" if ci_lo <= 0 <= ci_hi else "CI 唔包 0 → 顯著"),
    }

    # ---- McNemar exact binomial (math.comb, no scipy) ----
    # correctness indicators (pred == y), NOT raw prediction signs — the first
    # version compared prediction signs and produced b=0/c=675, inconsistent
    # with the 0.4pp accuracy gap (paired identity acc diff = (b-c)/n)
    ok3 = ((p3 >= 0.5).astype(int) == y).astype(int)
    ok2 = ((p2 >= 0.5).astype(int) == y).astype(int)
    b = int(((ok3 == 1) & (ok2 == 0)).sum())  # A3 right, A2 wrong
    c_ = int(((ok3 == 0) & (ok2 == 1)).sum())  # A3 wrong, A2 right
    ndisc = b + c_
    if ndisc > 0:
        # two-sided exact binomial p: sum of P(X<=min) + P(X>=max) style
        k_min, k_max = min(b, c_), max(b, c_)
        tail = 0.0
        for kk in range(0, k_min + 1):
            tail += math.comb(ndisc, kk) * (0.5 ** ndisc)
        tail *= 2
        p_exact = min(1.0, tail)
    else:
        p_exact = 1.0
    mcnemar = {"b_A3_right_A2_wrong": b, "c_A3_wrong_A2_right": c_,
                "n_discordant": ndisc, "p_exact_two_sided": round(p_exact, 4),
                "significant_0.05": bool(p_exact < 0.05)}

    out = {
        "schema_version": "1.0",
        "task_id": "ah-tc-model-a3-sigtest-001",
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "purpose": "post-hoc significance interpretation of A3 vs A2 (0.0011 LL) — NOT model selection; recorded as-is",
        "subset": {"n": int(n), "windows": "T-B locked; xG-covered test rows"},
        "reproduction_checks": repro,
        "paired_bootstrap_A3_vs_A2": boot_summary,
        "mcnemar_A3_vs_A2_accuracy": mcnemar,
        "accuracy_values": {"A3": round(acc_of(y, p3), 4), "A2": round(acc_of(y, p2), 4)},
        "model_sources": {"A3": "ah3_model.json (saved weights/scaler/medians — zero refit)",
                           "A2": "ah2_model.json (saved weights/scaler/medians — zero refit)"},
        "seed": SEED,
    }
    with open(OUT, "w") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print(json.dumps(out, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
