#!/usr/bin/env python3
"""A2: rolling xG features + A0 price base, logistic (ah-tc-model-a2-001).

Kris 01:44 approved ("open A2"), scope per inventory recommendation: rolling
xG for/against (home & away) from the ready-made afb_team_rolling_xg table.

POINT-IN-TIME VERIFICATION (2026-11-23, team 3 spot check): for every row
(team, match M), table value == mean of the team's shotmap xG over the last
n_history matches STRICTLY BEFORE M (8/8 exact to 4dp). The table is
pre-match-safe by construction; a unit test re-checks this on fresh samples.

Features: [P_odds, C_odds] (A0 base) + home/away rolling_xg_for/against +
has_xg flags. Missing xG (table coverage ~36% of sample): median impute from
TRAIN rows only + flags. Protocol identical to A0/A1: windows locked by T-B,
l2 grid on val, refit train+val, test evaluated exactly once.

Sub-analysis: on the xG-covered test subset (both teams present), A2 vs A0
without impute dilution.

Outputs: ml_v0/ah2_model.json, ml_v0/ta2_report.json
Run: python3 ml_v0/build_ah2_model.py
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
IN_TC = HERE / "tc_report.json"
OUT_MODEL = HERE / "ah2_model.json"
OUT_REPORT = HERE / "ta2_report.json"
CKPT = HERE / "ah2_val_grid.jsonl"

SEED = 20261123
L2_GRID = [1e-4, 1e-3, 1e-2, 1e-1]
XG_COLS = ["home_xg_for", "home_xg_against", "away_xg_for", "away_xg_against"]
FEATURE_SETS = {
    "price_plus_xg": ["P_odds", "C_odds"] + XG_COLS + ["has_xg_home", "has_xg_away"],
    "price_only": ["P_odds", "C_odds"],
}


def load_rows_and_xg():
    """Stream sample rows; fetch team ids + rolling xG per sample match."""
    sys.path.insert(0, "/root/.openclaw/workspace/oddsharvester/scripts")
    sys.path.insert(0, "/root/.openclaw/workspace-coding/aifootballbets")
    from afbdb.connection import afb_mysql_connect

    conn = afb_mysql_connect(ensure_schema=False)
    cur = conn.cursor()

    # sample rows (non-outside), keep match ids per window
    rows_by = {"train": [], "val": [], "test": []}  # (match_id, y, P, C)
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

    # team ids per sample match (read-only)
    ids = sorted(all_ids)
    team_of = {}  # match_id -> (home_team, away_team)
    for i in range(0, len(ids), 1000):
        q = ",".join(map(str, ids[i:i + 1000]))
        cur.execute(f"SELECT match_id, home_team_id, away_team_id FROM matches WHERE match_id IN ({q})")
        for mid, h, a in cur.fetchall():
            team_of[mid] = (int(h), int(a))

    # rolling xG rows for sample matches (read-only)
    xg = {}  # match_id -> {home_xg_for, home_xg_against, away_xg_for, away_xg_against}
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
    return rows_by, xg


def main() -> int:
    rows_by, xg = load_rows_and_xg()

    def feat_vector(mid, P, C, medians, names):
        d = xg.get(mid, {})
        v = {"P_odds": P, "C_odds": C}
        for c in XG_COLS:
            v[c] = d.get(c)
        v["has_xg_home"] = 1.0 if d.get("home_xg_for") is not None else 0.0
        v["has_xg_away"] = 1.0 if d.get("away_xg_for") is not None else 0.0
        out = []
        for nm in names:
            val = v[nm]
            if val is None:
                val = medians[nm]
            out.append(float(val))
        return out, v

    # train medians
    names_all = FEATURE_SETS["price_plus_xg"]
    acc = defaultdict(list)
    for mid, y, P, C in rows_by["train"]:
        d = xg.get(mid, {})
        for c in XG_COLS:
            if d.get(c) is not None:
                acc[c].append(float(d[c]))
    med_price = {"P_odds": float(np.median([r[2] for r in rows_by["train"]])),
                 "C_odds": float(np.median([r[3] for r in rows_by["train"]]))}
    medians = dict(med_price)
    for c in XG_COLS:
        medians[c] = float(np.median(acc[c])) if acc[c] else 0.0
    medians["has_xg_home"] = medians["has_xg_away"] = 0.0

    from sklearn.linear_model import LogisticRegression

    def fit(X, y, l2):
        clf = LogisticRegression(C=1.0 / max(l2 * len(y), 1e-12), solver="lbfgs",
                                 max_iter=5000, tol=1e-8)
        clf.fit(X, y)
        return np.concatenate([clf.coef_.ravel(), clf.intercept_])

    def build(partition, names, med):
        X, y = [], []
        for mid, yy, P, C in partition:
            v, _ = feat_vector(mid, P, C, med, names)
            X.append(v)
            y.append(yy)
        return np.array(X, dtype=np.float32), np.array(y, dtype=np.float32)

    # val selection over feature set x l2
    done = {}
    if CKPT.exists():
        for line in open(CKPT):
            if line.strip():
                d = json.loads(line)
                done[(d["set"], d["l2"])] = d
    grid = []
    for sname, names in FEATURE_SETS.items():
        Xt, yt = build(rows_by["train"], names, medians)
        mu, sd = Xt.mean(axis=0), Xt.std(axis=0)
        sd[sd == 0] = 1.0
        for l2 in L2_GRID:
            ck = done.get((sname, l2))
            if ck is not None:
                grid.append((ck["val_log_loss"], sname, l2, mu, sd))
                continue
            w = fit((Xt - mu) / sd, yt, l2)
            Xv, yv = build(rows_by["val"], names, medians)
            pv = 1.0 / (1.0 + np.exp(-np.clip((Xv - mu) / sd @ w[:len(names)] + w[-1], -35, 35)))
            p = np.clip(pv, 1e-9, 1 - 1e-9)
            ll = float(-(yv * np.log(p) + (1 - yv) * np.log(1 - p)).mean())
            if not done:
                pass
            with open(CKPT, "a") as fc:
                fc.write(json.dumps({"set": sname, "l2": l2, "val_log_loss": round(ll, 6)}) + "\n")
            grid.append((ll, sname, l2, mu, sd))
    grid.sort(key=lambda t: t[0])
    _, sname_star, l2_star, mu, sd = grid[0]
    names_star = FEATURE_SETS[sname_star]

    # refit train+val
    Xtv = np.vstack([build(rows_by["train"], names_star, medians)[0],
                     build(rows_by["val"], names_star, medians)[0]])
    ytv = np.concatenate([build(rows_by["train"], names_star, medians)[1],
                          build(rows_by["val"], names_star, medians)[1]])
    w_final = fit((Xtv - mu) / sd, ytv, l2_star)

    # test once
    Xs, ys = build(rows_by["test"], names_star, medians)
    ps = 1.0 / (1.0 + np.exp(-np.clip((Xs - mu) / sd @ w_final[:len(names_star)] + w_final[-1], -35, 35)))

    def acc(y, p):
        return float(((p >= 0.5).astype(int) == y).mean())

    def ll_of(y, p):
        p = np.clip(p, 1e-9, 1 - 1e-9)
        return float(-(y * np.log(p) + (1 - y) * np.log(1 - p)).mean())

    tc = json.load(open(IN_TC))["test_metrics"]
    summary = {
        "A2(price+xG)": {"n": int(len(ys)), "accuracy": round(acc(ys, ps), 4),
                          "log_loss": round(ll_of(ys, ps), 4)},
        "A0(P,C)": tc["A0(P,C)"],
        "c_only(market_proxy)": tc["c_only(market_proxy)"],
    }

    # xG-covered test subset (both teams present)
    cov_idx = [i for i, (mid, *_rest) in enumerate(rows_by["test"])
               if xg.get(mid, {}).get("home_xg_for") is not None
               and xg.get(mid, {}).get("away_xg_for") is not None]
    cov_idx = np.array(cov_idx, dtype=int)
    sub = {}
    if len(cov_idx):
        ysub, psub = ys[cov_idx], ps[cov_idx]
        # A0 predictions on the same subset: refit A0 config quickly (price-only, l2=0.01 as in tc run)
        X0t, y0t = build(rows_by["train"], ["P_odds", "C_odds"], medians)
        mu0 = X0t.mean(axis=0); sd0 = X0t.std(axis=0); sd0[sd0 == 0] = 1.0
        w0 = fit((X0t - mu0) / sd0, y0t, 0.01)
        X0tv = np.vstack([X0t, build(rows_by["val"], ["P_odds", "C_odds"], medians)[0]])
        y0tv = np.concatenate([y0t, build(rows_by["val"], ["P_odds", "C_odds"], medians)[1]])
        w0 = fit((X0tv - mu0) / sd0, y0tv, 0.01)
        X0s, _ = build(rows_by["test"], ["P_odds", "C_odds"], medians)
        p0 = 1.0 / (1.0 + np.exp(-np.clip((X0s - mu0) / sd0 @ w0[:2] + w0[-1], -35, 35)))
        sub = {
            "n": int(len(cov_idx)),
            "A2_log_loss": round(ll_of(ysub, psub), 4),
            "A0_log_loss_same_subset": round(ll_of(ysub, p0[cov_idx]), 4),
            "A2_accuracy": round(acc(ysub, psub), 4),
            "A0_accuracy_same_subset": round(acc(ysub, p0[cov_idx]), 4),
        }

    beat = summary["A2(price+xG)"]["log_loss"] < summary["A0(P,C)"]["log_loss"]
    verdict = (f"A2 LL {summary['A2(price+xG)']['log_loss']} vs A0 {summary['A0(P,C)']['log_loss']} -> "
               + ("A2 好過 A0" if beat else "A2 冇超過 A0 — rolling xG 無增量（如實）"))
    if sub:
        verdict += f" | xG 覆蓋子集 n={sub['n']}: A2 {sub['A2_log_loss']} vs A0 {sub['A0_log_loss_same_subset']}"

    model_card = {
        "schema_version": "1.0",
        "model": "A2_logistic_price_plus_xg",
        "feature_set": sname_star,
        "features": names_star,
        "target": "home_-0.25_win",
        "scaler": {"mean": mu.tolist(), "std": sd.tolist()},
        "medians_train_impute": medians,
        "weights": {"coef": w_final[:len(names_star)].tolist(), "intercept": float(w_final[-1])},
        "l2": l2_star,
        "val_selection_top": [[round(ll, 4), s, l2] for ll, s, l2, *_ in grid[:8]],
        "solver": "sklearn lbfgs (memory-frugal, cgroup 4GB lesson)",
        "xg_source": "afb_team_rolling_xg (point-in-time verified vs shotmap, 8/8 exact)",
        "seed": SEED,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    with open(OUT_MODEL, "w") as f:
        json.dump(model_card, f, ensure_ascii=False, indent=1)

    # coverage + calibration
    n_cov = int(sum(1 for mid, *_ in rows_by["test"] if xg.get(mid, {}).get("home_xg_for") is not None
                    and xg.get(mid, {}).get("away_xg_for") is not None))
    edges = np.linspace(0, 1, 11)
    cal = []
    for i in range(10):
        m = (ps >= edges[i]) & (ps < edges[i + 1]) if i < 9 else (ps >= edges[i]) & (ps <= edges[i + 1])
        if m.sum():
            cal.append({"bin": f"{edges[i]:.1f}-{edges[i+1]:.1f}", "n": int(m.sum()),
                        "mean_pred": round(float(ps[m].mean()), 4),
                        "empirical_win_rate": round(float(ys[m].mean()), 4)})

    report = {
        "schema_version": "1.0",
        "task_id": "ah-tc-model-a2-001",
        "created_at": model_card["created_at"],
        "protocol": {"n": {w: len(v) for w, v in rows_by.items()},
                      "windows": "T-B locked",
                      "selection": "feature-set x l2 grid on val; test once",
                      "base_rate_test": round(float(ys.mean()), 4)},
        "xg_coverage": {"test_rows": int(len(ys)), "both_teams_have_xg": n_cov,
                         "rate": round(n_cov / len(ys), 4),
                         "note": "table coverage ~36% of sample overall"},
        "test_metrics": summary,
        "covered_subset_analysis": sub,
        "verdict": verdict,
        "beat_a0": beat,
        "calibration_A2_test": cal,
        "model_card": "ml_v0/ah2_model.json",
    }
    with open(OUT_REPORT, "w") as f:
        json.dump(report, f, ensure_ascii=False, indent=1)

    print(json.dumps(summary, indent=1))
    if sub:
        print("covered subset:", json.dumps(sub))
    print("verdict:", verdict)
    return 0


if __name__ == "__main__":
    sys.exit(main())
