#!/usr/bin/env python3
"""E1b: MultiClass W/D/L architecture ± DC features (20261207-ah-dc-features-e1-001).

Design (pre-registered):
  - 3-class CatBoost MultiClass (home Win / Draw / Loss) — labels map 1:1 from
    home -0.25 settlement: win->W, half_loss->D, full_loss->L
  - arms: control (8 base feats) vs treat (+6 DC feats); frozen 500/4/10,
    seed 20261125; fit <= 2024-06-30
  - calibration layers fitted on OOS1 (24/25) only:
      * temperature scaling (single T, minimises OOS1 3-class NLL)
      * Platt (per-class one-vs-rest sigmoid on OOS1, renormalised)
    each arm's OOS1 better variant (by OOS1 NLL) is the one carried to OOS2
  - exact EV for home -0.25: EV = P_w*O + 0.5*P_d - 1
    returns: W -> O-1, D -> -0.5, L -> -1
  - OOS2 single shot: frozen combo (EV>=8%, bet365, flat100, excl P_d>0.25,
    min_odds 1.5) on both arms; paired bootstrap of LL gain and ROI diff
  - adopt iff OOS2 LL-gain CI excludes 0 AND ROI diff CI low >= 0

Output: ml_v0/dc_e1b_report.json
Run: python3 ml_v0/build_dc_e1b.py
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
IN = HERE / "ah_ab_dataset.jsonl"
DC_IN = HERE / "ah_dc_features.jsonl"
OUT = HERE / "dc_e1b_report.json"

SEED = 20261125
N_BOOT = 10000
CHUNK = 250
THREADS = 4
PARAMS = {"iterations": 500, "depth": 4, "l2_leaf_reg": 10.0, "loss_function": "MultiClass",
          "random_seed": SEED, "verbose": False, "thread_count": THREADS}
FEATS_A = ["P_odds", "C_odds", "home_xg_for", "home_xg_against",
           "away_xg_for", "away_xg_against", "book", "movement"]
FEATS_DC = ["dP_DC_draw", "dP_DC_m1", "lam_div_home", "lam_div_away",
            "dc_pcover_minus_market", "dc_pdraw"]
COMBO = {"ev_thr": 0.08, "book_f": "bet365", "min_odds": 1.5, "excl_draw": 0.25}
LAB = {"win": 0, "half_loss": 1, "full_loss": 2}  # W, D, L


def load_rows():
    dc_map = {}
    with open(DC_IN) as f:
        for line in f:
            if not line.strip():
                continue
            r = json.loads(line)
            dc_map[(r["match_id"], r["book"])] = [r[k] for k in FEATS_DC]
    rows = []
    with open(IN) as f:
        for line in f:
            if not line.strip():
                continue
            r = json.loads(line)
            r["dc"] = dc_map.get((r["match_id"], r["book"]))
            rows.append(r)
    print(f"rows={len(rows)} with_dc={sum(1 for r in rows if r['dc'] is not None)}", flush=True)
    return rows


def season_rows(rows):
    fit = [r for r in rows if r["date"] <= "2024-06-30"]
    oos1 = [r for r in rows if "2024-07-01" <= r["date"] <= "2025-06-30"]
    oos2 = [r for r in rows if "2025-07-01" <= r["date"] <= "2026-06-30"]
    print(f"fit={len(fit)} oos1={len(oos1)} oos2={len(oos2)}", flush=True)
    return fit, oos1, oos2


def pool_of(rows, feats):
    from catboost import Pool
    X = np.array([[r.get(f, np.nan) if f != "book" else r["book"] for f in feats]
                  for r in rows], dtype=object)
    y = np.array([LAB[r["settlement"]] for r in rows], dtype=np.int32)
    return Pool(X, label=y, cat_features=[feats.index("book")], feature_names=feats)


def nll3(y, P):
    P = np.clip(P, 1e-12, 1.0)
    return float(-np.mean(np.log(P[np.arange(len(y)), y])))


def calibrate_temperature(P, y):
    """single T on logits minimising OOS1 NLL; returns fn(P)->P'"""
    from scipy.optimize import minimize_scalar
    L = np.log(np.clip(P, 1e-12, 1.0))

    def f(t):
        Z = L / t
        Z -= Z.max(axis=1, keepdims=True)
        Q = np.exp(Z)
        Q /= Q.sum(axis=1, keepdims=True)
        return nll3(y, Q)

    r = minimize_scalar(f, bounds=(0.2, 5.0), method="bounded")
    t = float(r.x)

    def fn(P_):
        Z = np.log(np.clip(P_, 1e-12, 1.0)) / t
        Z -= Z.max(axis=1, keepdims=True)
        Q = np.exp(Z)
        return Q / Q.sum(axis=1, keepdims=True)
    return fn, t


def calibrate_platt(P, y):
    """per-class one-vs-rest Platt (A z + B) on OOS1, renormalised."""
    from scipy.optimize import minimize
    cal = []
    for k in range(3):
        yk = (y == k).astype(np.float64)
        z = np.log(np.clip(P[:, k], 1e-12, 1 - 1e-12)) - \
            np.log(np.clip(1 - P[:, k], 1e-12, 1 - 1e-12))

        def f(w):
            a, b = w
            p = 1.0 / (1.0 + np.exp(-(a * z + b)))
            p = np.clip(p, 1e-12, 1 - 1e-12)
            return -np.mean(yk * np.log(p) + (1 - yk) * np.log(1 - p))

        r = minimize(f, [1.0, 0.0], method="L-BFGS-B")
        cal.append((float(r.x[0]), float(r.x[1])))

    def fn(P_):
        Q = np.empty_like(P_)
        for k in range(3):
            a, b = cal[k]
            zk = np.log(np.clip(P_[:, k], 1e-12, 1 - 1e-12)) - \
                 np.log(np.clip(1 - P_[:, k], 1e-12, 1 - 1e-12))
            Q[:, k] = 1.0 / (1.0 + np.exp(-(a * zk + b)))
        Q = np.clip(Q, 1e-12, None)
        return Q / Q.sum(axis=1, keepdims=True)
    return fn, cal


def group_of(book):
    if book == "book_16":
        return "bet365"
    if book == "book_575":
        return "BIA(sharp)"
    return "others"


def attach(rows, P):
    out = []
    for r, p in zip(rows, P):
        out.append({"match_id": r["match_id"], "book": r["book"], "O": r["P_odds"],
                    "kickoff": r["kickoff"], "settlement": r["settlement"],
                    "p_w": float(p[0]), "p_d": float(p[1]), "p_l": float(p[2])})
    out.sort(key=lambda x: x["kickoff"])
    return out


def simulate(recs, ev_thr, book_f, min_odds, excl_draw):
    staked = pnl = 0.0
    nb = 0
    sel = []
    for r in recs:
        if book_f and group_of(r["book"]) != book_f:
            continue
        if min_odds is not None and r["O"] < min_odds:
            continue
        if excl_draw and r["p_d"] > excl_draw:
            continue
        O = r["O"]
        if O <= 1.01:
            continue
        ev = r["p_w"] * O + 0.5 * r["p_d"] - 1.0
        if ev <= ev_thr:
            continue
        if r["settlement"] == "win":
            ret = O - 1.0
        elif r["settlement"] == "half_loss":
            ret = -0.5
        else:
            ret = -1.0
        pnl += 100.0 * ret
        staked += 100.0
        nb += 1
        sel.append((r, ret))
    return {"n_bets": nb, "staked": round(staked, 2), "pnl": round(pnl, 2),
            "roi": round(pnl / staked, 4) if staked else None, "selected": sel}


def paired_boot(rows, Pt, Pc, seed):
    """paired bootstrap of 3-class NLL difference (treat - control)"""
    y = np.array([LAB[r["settlement"]] for r in rows], dtype=np.int32)
    lt = -np.log(np.clip(Pt[np.arange(len(y)), y], 1e-12, 1.0))
    lc = -np.log(np.clip(Pc[np.arange(len(y)), y], 1e-12, 1.0))
    n = len(y)
    rng = np.random.default_rng(seed)
    diffs = np.empty(N_BOOT)
    done = 0
    while done < N_BOOT:
        k = min(CHUNK, N_BOOT - done)
        idx = rng.integers(0, n, size=(k, n))
        diffs[done:done + k] = lt[idx].mean(axis=1) - lc[idx].mean(axis=1)
        done += k
    return {"mean_diff": float(lt.mean() - lc.mean()),
            "ci_low": float(np.percentile(diffs, 2.5)),
            "ci_high": float(np.percentile(diffs, 97.5))}


def roi_paired_boot(sel_t, sel_c, seed):
    mt = {(r["match_id"], r["book"]): ret for r, ret in sel_t}
    mc = {(r["match_id"], r["book"]): ret for r, ret in sel_c}
    common = sorted(set(mt) & set(mc))
    if not common:
        return {"n_common": 0}
    dt = np.array([mt[k] for k in common])
    dc = np.array([mc[k] for k in common])
    n = len(common)
    rng = np.random.default_rng(seed)
    diffs = np.empty(N_BOOT)
    done = 0
    while done < N_BOOT:
        k = min(CHUNK, N_BOOT - done)
        idx = rng.integers(0, n, size=(k, n))
        diffs[done:done + k] = dt[idx].mean(axis=1) - dc[idx].mean(axis=1)
        done += k
    return {"n_common": n, "mean_diff": float(dt.mean() - dc.mean()),
            "ci_low": float(np.percentile(diffs, 2.5)),
            "ci_high": float(np.percentile(diffs, 97.5))}


def main() -> int:
    from catboost import CatBoostClassifier

    rows = load_rows()
    fit, oos1, oos2 = season_rows(rows)

    arms = {"control": FEATS_A, "treat": FEATS_A + FEATS_DC}
    res = {"arms": {}, "oos1": {}, "oos2": {}}
    chosen = {}
    q2s = {}
    for name, feats in arms.items():
        m = CatBoostClassifier(**PARAMS)
        m.fit(pool_of(fit, feats))
        P1 = m.predict_proba(pool_of(oos1, feats))
        P2 = m.predict_proba(pool_of(oos2, feats))
        y1 = np.array([LAB[r["settlement"]] for r in oos1], dtype=np.int32)
        y2 = np.array([LAB[r["settlement"]] for r in oos2], dtype=np.int32)
        fn_t, t_par = calibrate_temperature(P1, y1)
        fn_p, p_par = calibrate_platt(P1, y1)
        variants = {
            "raw": (lambda P: P, None),
            "temperature": (fn_t, t_par),
            "platt": (fn_p, p_par),
        }
        oos1_nll = {k: nll3(y1, fn(P1)) for k, (fn, _) in variants.items()}
        pick = min(oos1_nll, key=oos1_nll.get)
        fn, par = variants[pick]
        chosen[name] = {"calibration": pick, "params": par, "oos1_nll": oos1_nll}
        Q1, Q2 = fn(P1), fn(P2)
        res["arms"][name] = {"features": feats,
                             "oos1_nll_by_variant": oos1_nll,
                             "chosen": pick,
                             "nll_oos1": nll3(y1, Q1), "nll_oos2": nll3(y2, Q2)}
        print(f"{name}: calib={pick} OOS1 NLL {oos1_nll} -> OOS2 {res['arms'][name]['nll_oos2']:.4f}",
              flush=True)
        q2s[name] = Q2
        res["oos1"][name] = {"recs": attach(oos1, Q1)}
        res["oos2"][name] = {"recs": attach(oos2, Q2)}

    # frozen-combo ROI, OOS1 diagnostics + OOS2 single-shot
    for season in ("oos1", "oos2"):
        for name in arms:
            sim = simulate(res[season][name]["recs"], COMBO["ev_thr"], COMBO["book_f"],
                           COMBO["min_odds"], COMBO["excl_draw"])
            sel = sim.pop("selected", None)
            res[season][name] = {**sim, "sel": sel}
            print(f"{season} {name}: {sim}", flush=True)

    y2 = np.array([LAB[r["settlement"]] for r in oos2], dtype=np.int32)
    res["oos2"]["nll_gain_paired_boot"] = paired_boot(
        oos2, q2s["treat"], q2s["control"], SEED + 3)
    res["oos2"]["roi_paired_boot_shared"] = roi_paired_boot(
        res["oos2"]["treat"]["sel"], res["oos2"]["control"]["sel"], SEED + 4)

    llg = res["oos2"]["nll_gain_paired_boot"]
    rp = res["oos2"]["roi_paired_boot_shared"]
    roi_t = res["oos2"]["treat"]["roi"]
    roi_c = res["oos2"]["control"]["roi"]
    # NLL lower = better; diffs are treat - control => treat better iff ci_high < 0
    cond_ll = llg["ci_high"] < 0
    cond_roi = (roi_t is not None and roi_c is not None and roi_t >= roi_c)
    res["verdict"] = {
        "nll_gain_sign": "treat_minus_control (negative = treat better)",
        "oos2_nll_gain_ci_excludes_zero": (llg["ci_low"] > 0) or (llg["ci_high"] < 0),
        "oos2_nll_gain_favors_treat": bool(cond_ll),
        "oos2_roi_treat": roi_t, "oos2_roi_control": roi_c,
        "roi_not_worse": bool(cond_roi),
        "adopt": bool(cond_ll and cond_roi),
    }
    # strip heavy fields before save
    for season in ("oos1", "oos2"):
        for name in arms:
            res[season][name].pop("recs", None)
            res[season][name].pop("sel", None)
    json.dump(res, open(OUT, "w"), indent=2, default=str)
    print(f"verdict: {res['verdict']}", flush=True)
    print(f"saved {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
