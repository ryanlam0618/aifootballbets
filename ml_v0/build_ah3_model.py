#!/usr/bin/env python3
"""A3: train on xG-covered rows only (ah-tc-model-a3-xgonly-001).

Kris 01:08 instruction: "用有 xg 嘅 data train model 睇下有冇分別" —
hypothesis: A2's train-segment impute (63.9% coverage) dilutes the xG signal;
training only on rows where BOTH teams have rolling xG may do better.

Design:
  - train/val rows filtered to has_xg (both teams present in
    afb_team_rolling_xg); medians (for price features if needed and for the
    full-test evaluation) computed from the FILTERED train rows only
  - model: [P_odds, C_odds] + home/away rolling_xg_for/against + has_xg flags
    -> logistic (lbfgs, memory-frugal)
  - val grid over l2 on the FILTERED val rows; refit train+val (filtered);
    test evaluated exactly once, two ways:
      (a) xG-covered test subset (primary; both teams have xG)
      (b) full test set with train-xG-only medians impute (secondary, caveat)
  - comparisons on subset: A3 vs A2 (refit reproducing build_ah2_model
    pipeline, cross-checked against ta2_report) vs A0 (price-only refit) vs
    c_only market proxy (refit on C_odds)
  - diagnostics: per-window sample sizes before/after filter; season/league
    distribution of covered train rows vs all train rows

A3b (shotmap self-computed rolling xG) SKIPPED with recorded reason: shotmap
matches WITH xG data cover train only 64.3% (vs table 63.9%, +0.4pp) — the
2015–2022 seasons have no xG in shotmap either, so self-computing cannot
expand the train signal; val gains only +6pp (76.7%->82.7%).

Outputs: ml_v0/ah3_model.json, ml_v0/ta3_report.json
Run: python3 ml_v0/build_ah3_model.py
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
IN_TA2 = HERE / "ta2_report.json"
OUT_MODEL = HERE / "ah3_model.json"
OUT_REPORT = HERE / "ta3_report.json"
CKPT = HERE / "ah3_val_grid.jsonl"

SEED = 20261125
L2_GRID = [1e-4, 1e-3, 1e-2, 1e-1]
XG_COLS = ["home_xg_for", "home_xg_against", "away_xg_for", "away_xg_against"]
NAMES = ["P_odds", "C_odds"] + XG_COLS + ["has_xg_home", "has_xg_away"]


def load_data():
    """Sample rows + per-match rolling xG (read-only, batched, memory-frugal)."""
    sys.path.insert(0, "/root/.openclaw/workspace/oddsharvester/scripts")
    sys.path.insert(0, "/root/.openclaw/workspace-coding/aifootballbets")
    from afbdb.connection import afb_mysql_connect

    conn = afb_mysql_connect(ensure_schema=False)
    cur = conn.cursor()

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
    return rows_by, xg, team_of


def has_xg(mid, xg) -> bool:
    d = xg.get(mid, {})
    return d.get("home_xg_for") is not None and d.get("away_xg_for") is not None


def sigmoid(z):
    return 1.0 / (1.0 + np.exp(-np.clip(z, -35, 35)))


def fit(X, y, l2):
    from sklearn.linear_model import LogisticRegression
    clf = LogisticRegression(C=1.0 / max(l2 * len(y), 1e-12), solver="lbfgs",
                             max_iter=5000, tol=1e-8)
    clf.fit(X, y)
    return np.concatenate([clf.coef_.ravel(), clf.intercept_])


def ll_of(y, p):
    p = np.clip(p, 1e-9, 1 - 1e-9)
    return float(-(y * np.log(p) + (1 - y) * np.log(1 - p)).mean())


def acc_of(y, p):
    return float(((p >= 0.5).astype(int) == y).mean())


def main() -> int:
    rows_by, xg, team_of = load_data()

    def vec(mid, P, C, medians, with_flags=True):
        d = xg.get(mid, {})
        v = [float(P), float(C)]
        for c in XG_COLS:
            x = d.get(c)
            v.append(float(x) if x is not None else float(medians[c]))
        if with_flags:
            v.append(1.0 if d.get("home_xg_for") is not None else 0.0)
            v.append(1.0 if d.get("away_xg_for") is not None else 0.0)
        return v

    # ---- A3: filter train/val to xG-covered rows ----
    filt = {w: [r for r in rows_by[w] if has_xg(r[0], xg)] for w in ("train", "val")}
    test_all = rows_by["test"]
    test_cov = [r for r in test_all if has_xg(r[0], xg)]

    # medians from FILTERED train rows only (all rows here have xG by construction;
    # price medians also from filtered rows)
    medians = {
        "P_odds": float(np.median([r[2] for r in filt["train"]])),
        "C_odds": float(np.median([r[3] for r in filt["train"]])),
    }
    for c in XG_COLS:
        vals = [xg[r[0]][c] for r in filt["train"]]
        medians[c] = float(np.median(vals))
    medians["has_xg_home"] = medians["has_xg_away"] = 0.0

    def build(partition, names, med):
        X, y = [], []
        for mid, yy, P, C in partition:
            v = vec(mid, P, C, med)
            X.append([v[NAMES.index(nm)] for nm in names])
            y.append(yy)
        return np.array(X, dtype=np.float32), np.array(y, dtype=np.float32)

    # val grid (l2) on filtered val
    done = {}
    if CKPT.exists():
        for line in open(CKPT):
            if line.strip():
                d = json.loads(line)
                done[d["l2"]] = d["val_log_loss"]
    grid = []
    Xt, yt = build(filt["train"], NAMES, medians)
    mu, sd = Xt.mean(axis=0), Xt.std(axis=0)
    sd[sd == 0] = 1.0
    for l2 in L2_GRID:
        if l2 in done:
            grid.append((done[l2], l2))
            continue
        w = fit((Xt - mu) / sd, yt, l2)
        Xv, yv = build(filt["val"], NAMES, medians)
        pv = sigmoid(((Xv - mu) / sd) @ w[:len(NAMES)] + w[-1])
        ll = ll_of(yv, pv)
        with open(CKPT, "a") as fc:
            fc.write(json.dumps({"l2": l2, "val_log_loss": round(ll, 6)}) + "\n")
        grid.append((ll, l2))
    grid.sort(key=lambda t: t[0])
    _, l2_star = grid[0]

    # refit filtered train+val
    Xtv = np.vstack([Xt, build(filt["val"], NAMES, medians)[0]])
    ytv = np.concatenate([yt, build(filt["val"], NAMES, medians)[1]])
    w3 = fit((Xtv - mu) / sd, ytv, l2_star)

    # test (a): covered subset primary
    Xs_c, ys_c = build(test_cov, NAMES, medians)
    ps_c = sigmoid(((Xs_c - mu) / sd) @ w3[:len(NAMES)] + w3[-1])
    # test (b): full set with train-xG-only medians (caveat)
    Xs_f, ys_f = build(test_all, NAMES, medians)
    ps_f = sigmoid(((Xs_f - mu) / sd) @ w3[:len(NAMES)] + w3[-1])

    # ---- reference models for the covered subset ----
    # A2 reproduction (full-data pipeline identical to build_ah2_model): verify
    # it reproduces ta2_report test LL before using subset predictions.
    med2 = {"P_odds": float(np.median([r[2] for r in rows_by["train"]])),
            "C_odds": float(np.median([r[3] for r in rows_by["train"]]))}
    for c in XG_COLS:
        vals = [xg[r[0]][c] for r in rows_by["train"] if xg.get(r[0], {}).get(c) is not None]
        med2[c] = float(np.median(vals)) if vals else 0.0
    med2["has_xg_home"] = med2["has_xg_away"] = 0.0
    X2t, y2t = build(rows_by["train"], NAMES, med2)
    mu2, sd2 = X2t.mean(axis=0), X2t.std(axis=0)
    sd2[sd2 == 0] = 1.0
    w2v = fit((X2t - mu2) / sd2, y2t, 0.01)  # A2's val-chosen l2
    X2tv = np.vstack([X2t, build(rows_by["val"], NAMES, med2)[0]])
    y2tv = np.concatenate([y2t, build(rows_by["val"], NAMES, med2)[1]])
    w2 = fit((X2tv - mu2) / sd2, y2tv, 0.01)
    X2s, _ = build(test_all, NAMES, med2)
    ps2_full = sigmoid(((X2s - mu2) / sd2) @ w2[:len(NAMES)] + w2[-1])
    ta2_ll = json.load(open(IN_TA2))["test_metrics"]["A2(price+xG)"]["log_loss"]
    a2_repro_ok = abs(ll_of(ys_f, ps2_full) - ta2_ll) < 5e-4

    # A0 (price-only) refit, same protocol
    X0t, y0t = build(rows_by["train"], ["P_odds", "C_odds"], med2)
    mu0, sd0 = X0t.mean(axis=0), X0t.std(axis=0)
    sd0[sd0 == 0] = 1.0
    X0tv = np.vstack([X0t, build(rows_by["val"], ["P_odds", "C_odds"], med2)[0]])
    y0tv = np.concatenate([y0t, build(rows_by["val"], ["P_odds", "C_odds"], med2)[1]])
    w0 = fit((X0tv - mu0) / sd0, y0tv, 0.01)
    X0s, _ = build(test_all, ["P_odds", "C_odds"], med2)
    ps0_full = sigmoid(((X0s - mu0) / sd0) @ w0[:2] + w0[-1])

    # c_only market proxy (logistic on C_odds; val-chosen l2)
    Xc_t = np.array([[r[3]] for r in rows_by["train"]], dtype=np.float32)
    muc, sdc = Xc_t.mean(axis=0), Xc_t.std(axis=0)
    sdc[sdc == 0] = 1.0
    best = None
    for l2 in L2_GRID:
        wc = fit((Xc_t - muc) / sdc, y2t, l2)
        Xc_v = np.array([[r[3]] for r in rows_by["val"]], dtype=np.float32)
        yv = np.array([r[1] for r in rows_by["val"]], dtype=np.float32)
        pv = sigmoid(((Xc_v - muc) / sdc) @ wc[:1] + wc[-1])
        ll = ll_of(yv, pv)
        if best is None or ll < best[0]:
            best = (ll, wc)
    wc_star = best[1]
    Xc_s = np.array([[r[3]] for r in test_all], dtype=np.float32)
    pc_full = sigmoid(((Xc_s - muc) / sdc) @ wc_star[:1] + wc_star[-1])

    cov_idx = np.array([i for i, r in enumerate(test_all) if has_xg(r[0], xg)], dtype=int)
    subset = {
        "n": int(len(cov_idx)),
        "A3_xgonly": {"accuracy": round(acc_of(ys_c, ps_c), 4), "log_loss": round(ll_of(ys_c, ps_c), 4)},
        "A2(price+xG)": {"accuracy": round(acc_of(ys_c, ps2_full[cov_idx]), 4),
                          "log_loss": round(ll_of(ys_c, ps2_full[cov_idx]), 4)},
        "A0(P,C)": {"accuracy": round(acc_of(ys_c, ps0_full[cov_idx]), 4),
                     "log_loss": round(ll_of(ys_c, ps0_full[cov_idx]), 4)},
        "c_only(market_proxy)": {"accuracy": round(acc_of(ys_c, pc_full[cov_idx]), 4),
                                  "log_loss": round(ll_of(ys_c, pc_full[cov_idx]), 4)},
    }

    full = {
        "A3_xgonly_medians_impute": {"accuracy": round(acc_of(ys_f, ps_f), 4),
                                      "log_loss": round(ll_of(ys_f, ps_f), 4)},
        "A0(P,C)": {"accuracy": round(acc_of(ys_f, ps0_full), 4), "log_loss": round(ll_of(ys_f, ps0_full), 4)},
        "c_only(market_proxy)": {"accuracy": round(acc_of(ys_f, pc_full), 4),
                                  "log_loss": round(ll_of(ys_f, pc_full), 4)},
    }

    a3_beats = subset["A3_xgonly"]["log_loss"] < subset["A2(price+xG)"]["log_loss"]
    verdict = (f"xG 覆蓋子集 n={subset['n']}: A3 {subset['A3_xgonly']['log_loss']} vs "
               f"A2 {subset['A2(price+xG)']['log_loss']} vs A0 {subset['A0(P,C)']['log_loss']} -> "
               + ("A3 好過 A2" if a3_beats else "A3 冇好過 A2 — 過濾訓練無進一步增益（如實）"))

    # diagnostics: sample sizes + season/league bias of filtered train
    def season_of(date):
        y, m = int(date[:4]), int(date[5:7])
        s = y if m >= 7 else y - 1
        return f"{s}-{str(s + 1)[2:]}"

    diag = {"rows_by_window": {w: {"all": len(rows_by[w]),
                                    "xg_covered": len(filt.get(w, test_cov if w == "test" else []))}
                                for w in ("train", "val")}}
    diag["rows_by_window"]["test"] = {"all": len(test_all), "xg_covered": len(test_cov)}
    # season/league distribution shift (train)
    season_all, season_cov = defaultdict(int), defaultdict(int)
    league_all, league_cov = defaultdict(int), defaultdict(int)
    meta = {}
    ids = sorted({r[0] for r in rows_by["train"]})
    from afbdb.connection import afb_mysql_connect
    conn = afb_mysql_connect(ensure_schema=False)
    cur = conn.cursor()
    for i in range(0, len(ids), 1000):
        q = ",".join(map(str, ids[i:i + 1000]))
        cur.execute(f"""SELECT m.match_id, c.name, s.year_start, s.year_end
                        FROM matches m LEFT JOIN competitions c ON c.competition_id=m.competition_id
                        LEFT JOIN seasons s ON s.season_id=m.season_id
                        WHERE m.match_id IN ({q})""")
        for mid, cname, ys_, ye_ in cur.fetchall():
            meta[mid] = (cname, season_of_key(ys_, ye_))
    for r in rows_by["train"]:
        lg, sn = meta.get(r[0], ("unknown", "unknown"))
        season_all[sn] += 1
        league_all[lg] += 1
    for r in filt["train"]:
        lg, sn = meta.get(r[0], ("unknown", "unknown"))
        season_cov[sn] += 1
        league_cov[lg] += 1

    def shift(all_d, cov_d):
        out = {}
        for k in sorted(set(all_d) | set(cov_d), reverse=True):
            a, c_ = all_d.get(k, 0), cov_d.get(k, 0)
            out[k] = {"all": a, "xg_covered": c_,
                       "all_prop": round(a / max(sum(all_d.values()), 1), 4),
                       "covered_prop": round(c_ / max(sum(cov_d.values()), 1), 4)}
        return out

    diag["train_season_shift"] = shift(season_all, season_cov)
    diag["train_league_shift_top"] = dict(list(shift(league_all, league_cov).items())[:12])

    model_card = {
        "schema_version": "1.0",
        "model": "A3_logistic_price_plus_xg_xgonly_train",
        "features": NAMES,
        "target": "home_-0.25_win",
        "train_filter": "keep train/val rows where BOTH teams have rolling xG",
        "scaler": {"mean": mu.tolist(), "std": sd.tolist()},
        "medians_train_xgonly_impute": medians,
        "weights": {"coef": w3[:len(NAMES)].tolist(), "intercept": float(w3[-1])},
        "l2": l2_star,
        "val_selection": [[round(ll, 4), l2] for ll, l2 in grid],
        "solver": "sklearn lbfgs (memory-frugal)",
        "xg_source": "afb_team_rolling_xg (point-in-time verified in A2 task)",
        "seed": SEED,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    with open(OUT_MODEL, "w") as f:
        json.dump(model_card, f, ensure_ascii=False, indent=1)

    report = {
        "schema_version": "1.0",
        "task_id": "ah-tc-model-a3-xgonly-001",
        "created_at": model_card["created_at"],
        "protocol": {"windows": "T-B locked; train/val FILTERED to xG-covered rows",
                      "test_evaluated_once": ["covered subset (primary)", "full set (secondary, caveat)"],
                      "n": {"train_all": len(rows_by["train"]), "train_xgonly": len(filt["train"]),
                             "val_all": len(rows_by["val"]), "val_xgonly": len(filt["val"]),
                             "test_all": len(test_all), "test_covered": len(test_cov)}},
        "a3b_decision": {
            "skipped": True,
            "reason": "shotmap 自算 rolling xG 唔能擴 train 覆蓋：shotmap 有 xG 數據嘅場次 train 覆蓋 64.3%（vs rolling 表 63.9%，只 +0.4pp）— 2015–2022 舊賽季 shotmap 根本冇 xG 值（60% null 集中舊季）；val 只 +6pp（76.7%→82.7%），未達『明顯多 rows』門檻",
            "shotmap_xg_data_coverage_by_window": {"train": "2712/4217 (64.3%)",
                                                    "val": "2237/2705 (82.7%)",
                                                    "test": "1242/1243 (99.9%)"},
        },
        "covered_subset_analysis": subset,
        "full_test_analysis_caveat": "A3 對冇 xG 場用 train-xG-only medians impute — 呢個係標注 caveat 嘅 secondary 數字，唔係 A3 嘅公平評估",
        "full_test_metrics": full,
        "a2_reproduction_check": {"reproduced_ta2_full_test_LL": ta2_ll,
                                   "ok": bool(a2_repro_ok)},
        "verdict": verdict,
        "a3_beats_a2_on_subset": bool(a3_beats),
        "diagnostics": diag,
        "model_card": "ml_v0/ah3_model.json",
    }
    with open(OUT_REPORT, "w") as f:
        json.dump(report, f, ensure_ascii=False, indent=1)

    print(json.dumps(subset, indent=1))
    print("full test (caveat):", json.dumps(full))
    print("verdict:", verdict)
    print("a2 repro ok:", a2_repro_ok)
    return 0


def season_of_key(ys, ye):
    if ys is None:
        return "unknown"
    return f"{ys}-{str(ye)[2:]}"


if __name__ == "__main__":
    sys.exit(main())
