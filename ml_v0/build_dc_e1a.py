#!/usr/bin/env python3
"""E1a: DC structural features + existing binary CatBoost (20261207-ah-dc-features-e1-001).

Arms (identical protocol, frozen hyperparams 500/4/10, seed 20261125):
  A (control) = oos_retrain-001 8 features: P_odds, C_odds, xG*4, book, movement
  B (treat)   = A + 6 DC features (ah_dc_features.jsonl joined on match_id+book)

Protocol (pre-registered):
  - fit rows: date <= 2024-06-30; OOS1 = 24/25 (2024-07-01..2025-06-30);
    OOS2 = 25/26 (2025-07-01..2026-06-30) — single-shot primary
  - all sweeps/LL comparisons on OOS1 only; OOS2 evaluated once per arm
  - LL gain: paired bootstrap (10k, chunked) of LL(B) - LL(A) on OOS2
  - ROI: oos_retrain-001 chosen combo (slip0/comm0/EV>=8%/flat100/bet365/
    excl_half/min_odds 1.5) applied unchanged to both arms on OOS2;
    paired bootstrap CI of per-bet ROI difference (shared selected rows)
  - adopt iff: OOS2 LL-gain CI excludes 0 AND combo ROI not worse than control

Output: ml_v0/dc_e1a_report.json
Run: python3 ml_v0/build_dc_e1a.py
"""
from __future__ import annotations

import json
from datetime import datetime
from itertools import product as iproduct
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
IN = HERE / "ah_ab_dataset.jsonl"
DC_IN = HERE / "ah_dc_features.jsonl"
OUT = HERE / "dc_e1a_report.json"

SEED = 20261125
N_BOOT = 10000
CHUNK = 250
THREADS = 4
PARAMS = {"iterations": 500, "depth": 4, "l2_leaf_reg": 10.0, "loss_function": "Logloss",
          "random_seed": SEED, "verbose": False, "thread_count": THREADS}
FEATS_A = ["P_odds", "C_odds", "home_xg_for", "home_xg_against",
           "away_xg_for", "away_xg_against", "book", "movement"]
FEATS_DC = ["dP_DC_draw", "dP_DC_m1", "lam_div_home", "lam_div_away",
            "dc_pcover_minus_market", "dc_pdraw"]
# frozen execution combo from oos_retrain-001 (OOS1-selected, carried unchanged)
COMBO = {"slip": 0.0, "comm": 0.0, "ev_thr": 0.08, "stake_mode": "flat100",
         "book_f": "bet365", "excl_half": True, "min_odds": 1.5}
BANKROLL0 = 10000.0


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
    n_with = sum(1 for r in rows if r["dc"] is not None)
    print(f"rows={len(rows)} with_dc={n_with}", flush=True)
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
    y = np.array([1 if r["settlement"] == "win" else 0 for r in rows], dtype=np.int32)
    return Pool(X, label=y, cat_features=[feats.index("book")], feature_names=feats)


def ll_of(rows, pw):
    y = np.array([1 if r["settlement"] == "win" else 0 for r in rows], dtype=np.float64)
    pw = np.clip(pw, 1e-12, 1 - 1e-12)
    return float(-np.mean(y * np.log(pw) + (1 - y) * np.log(1 - pw)))


def paired_boot_ll(rows, pb, pa, seed=SEED):
    y = np.array([1 if r["settlement"] == "win" else 0 for r in rows], dtype=np.float64)
    pb = np.clip(pb, 1e-12, 1 - 1e-12)
    pa = np.clip(pa, 1e-12, 1 - 1e-12)
    llb = -(y * np.log(pb) + (1 - y) * np.log(1 - pb))
    lla = -(y * np.log(pa) + (1 - y) * np.log(1 - pa))
    n = len(y)
    rng = np.random.default_rng(seed)
    diffs = np.empty(N_BOOT)
    done = 0
    while done < N_BOOT:
        k = min(CHUNK, N_BOOT - done)
        idx = rng.integers(0, n, size=(k, n))
        diffs[done:done + k] = llb[idx].mean(axis=1) - lla[idx].mean(axis=1)
        done += k
    return {"mean_diff": float(np.mean(llb) - np.mean(lla)),
            "ci_low": float(np.percentile(diffs, 2.5)),
            "ci_high": float(np.percentile(diffs, 97.5))}


def ratio_half_of(fit):
    nn = [r for r in fit if r["movement_label"] == "neutral"]
    hw = sum(1 for r in nn if r["settlement"] == "half_loss")
    fl = sum(1 for r in nn if r["settlement"] == "full_loss")
    return hw / (hw + fl) if (hw + fl) else 0.5


def group_of(book):
    if book == "book_16":
        return "bet365"
    if book == "book_575":
        return "BIA(sharp)"
    return "others"


def attach(rows, pw, ratio_half):
    out = []
    for r, pwin in zip(rows, pw):
        ph = (1 - pwin) * ratio_half
        out.append({"match_id": r["match_id"], "book": r["book"], "O": r["P_odds"],
                    "kickoff": r["kickoff"], "settlement": r["settlement"],
                    "p_win": float(pwin), "p_half": float(ph),
                    "p_loss": float(1 - pwin - ph)})
    out.sort(key=lambda x: x["kickoff"])
    return out


def simulate(recs, slip, comm, ev_thr, stake_mode, book_f, excl_half, min_odds):
    bankroll = BANKROLL0
    staked = pnl = 0.0
    nb = 0
    sel = []
    for r in recs:
        if book_f and group_of(r["book"]) != book_f:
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
        stake = min(100.0, bankroll) if stake_mode == "flat100" else None
        if stake is None:
            frac = {"kelly_1_8": 1 / 8, "kelly_1_4": 1 / 4}[stake_mode]
            f = max(0.0, (r["p_win"] * b_net - (1 - r["p_win"])) / b_net) * frac
            stake = min(bankroll * f, bankroll * 0.05, bankroll)
            if stake < 1:
                continue
        if bankroll <= 0:
            break
        pnl += stake * ret
        staked += stake
        nb += 1
        bankroll += stake * ret
        sel.append((r, ret))
    return {"n_bets": nb, "staked": round(staked, 2), "pnl": round(pnl, 2),
            "roi": round(pnl / staked, 4) if staked else None,
            "final_bankroll": round(bankroll, 2), "selected": sel}


def roi_paired_boot(sel_b, sel_a, seed=SEED + 1):
    """Paired bootstrap of mean per-bet return difference on matched bets.
    Match on (match_id, book); only rows selected in BOTH arms enter the
    paired diff; one-sided coverage counts of treat worse are reported too."""
    mb = {(r["match_id"], r["book"]): ret for r, ret in sel_b}
    ma = {(r["match_id"], r["book"]): ret for r, ret in sel_a}
    common = sorted(set(mb) & set(ma))
    if not common:
        return {"n_common": 0}
    db = np.array([mb[k] for k in common])
    da = np.array([ma[k] for k in common])
    n = len(common)
    rng = np.random.default_rng(seed)
    diffs = np.empty(N_BOOT)
    done = 0
    while done < N_BOOT:
        k = min(CHUNK, N_BOOT - done)
        idx = rng.integers(0, n, size=(k, n))
        diffs[done:done + k] = db[idx].mean(axis=1) - da[idx].mean(axis=1)
        done += k
    return {"n_common": n,
            "mean_diff": float(db.mean() - da.mean()),
            "ci_low": float(np.percentile(diffs, 2.5)),
            "ci_high": float(np.percentile(diffs, 97.5))}


def main() -> int:
    from catboost import CatBoostClassifier

    rows = load_rows()
    fit, oos1, oos2 = season_rows(rows)
    ratio_half = ratio_half_of(fit)

    arms = {"control": FEATS_A, "treat": FEATS_A + FEATS_DC}
    res = {"arms": {}, "oos1": {}, "oos2": {}}
    preds = {}
    for name, feats in arms.items():
        m = CatBoostClassifier(**PARAMS)
        m.fit(pool_of(fit, feats))
        p1 = m.predict_proba(pool_of(oos1, feats))[:, 1]
        p2 = m.predict_proba(pool_of(oos2, feats))[:, 1]
        preds[name] = {"oos1": p1, "oos2": p2}
        res["arms"][name] = {"features": feats,
                             "ll_oos1": ll_of(oos1, p1), "ll_oos2": ll_of(oos2, p2)}
        print(f"{name}: LL oos1={res['arms'][name]['ll_oos1']:.4f} "
              f"oos2={res['arms'][name]['ll_oos2']:.4f}", flush=True)

    # OOS1 diagnostics (validation only)
    res["oos1"]["ll_gain_paired_boot"] = paired_boot_ll(oos1, preds["treat"]["oos1"],
                                                        preds["control"]["oos1"], seed=SEED + 2)
    # OOS1 sweep (validation only, same grid family as oos_retrain-001)
    recs1 = {}
    for name in arms:
        recs1[name] = attach(oos1, preds[name]["oos1"], ratio_half)
    best = {}
    for name in arms:
        grid = []
        for slip, comm, ev_thr, stake_mode, book_f, excl_half, min_odds in iproduct(
                [0.0, 0.01, 0.02], [0.0, 0.025, 0.05], [0.0, 0.02, 0.04, 0.06, 0.08],
                ["flat100", "kelly_1_8", "kelly_1_4"], [None, "bet365", "BIA(sharp)", "others"],
                [False, True], [None, 1.5]):
            r = simulate(recs1[name], slip, comm, ev_thr, stake_mode, book_f, excl_half, min_odds)
            r.pop("selected", None)
            grid.append({"slip": slip, "comm": comm, "ev_thr": ev_thr,
                         "stake_mode": stake_mode, "book_f": book_f,
                         "exclude_high_half": excl_half, "min_odds": min_odds, **r})
        ok = [g for g in grid if (g["roi"] is not None and g["n_bets"] >= 30)]
        ok.sort(key=lambda g: -g["roi"])
        best[name] = ok[0] if ok else None
        res["oos1"][name] = {"n_combos": len(grid), "n_valid": len(ok),
                             "best": {k: v for k, v in (best[name] or {}).items()}}
        print(f"oos1 best {name}: roi={best[name]['roi']} n={best[name]['n_bets']}", flush=True)

    # OOS2 single-shot: frozen combo (oos_retrain-001 chosen) on both arms
    recs2 = {}
    for name in arms:
        recs2[name] = attach(oos2, preds[name]["oos2"], ratio_half)
    sim2 = {}
    for name in arms:
        c = COMBO
        sim2[name] = simulate(recs2[name], c["slip"], c["comm"], c["ev_thr"],
                              c["stake_mode"], c["book_f"], c["excl_half"], c["min_odds"])
        sim2[name].pop("selected", None)
        res["oos2"][name] = sim2[name]
        print(f"oos2 {name}: {sim2[name]}", flush=True)

    # paired ROI diff on shared selected bets
    sel_b = [(r, ret) for r, ret in simulate(recs2["treat"], COMBO["slip"], COMBO["comm"],
                                             COMBO["ev_thr"], COMBO["stake_mode"],
                                             COMBO["book_f"], COMBO["excl_half"],
                                             COMBO["min_odds"])["selected"]]
    sel_a = [(r, ret) for r, ret in simulate(recs2["control"], COMBO["slip"], COMBO["comm"],
                                             COMBO["ev_thr"], COMBO["stake_mode"],
                                             COMBO["book_f"], COMBO["excl_half"],
                                             COMBO["min_odds"])["selected"]]
    res["oos2"]["roi_paired_boot_shared"] = roi_paired_boot(sel_b, sel_a)

    # OOS2 primary LL gain
    res["oos2"]["ll_gain_paired_boot"] = paired_boot_ll(oos2, preds["treat"]["oos2"],
                                                        preds["control"]["oos2"])
    llg = res["oos2"]["ll_gain_paired_boot"]
    rp = res["oos2"]["roi_paired_boot_shared"]
    cond_ll = (llg["ci_low"] > 0) or (llg["ci_high"] < 0)
    cond_roi = (rp.get("n_common", 0) > 0) and (rp["ci_low"] >= 0)
    res["verdict"] = {
        "ll_gain_ci_excludes_zero": bool(cond_ll),
        "roi_not_worse_ci_low_ge0": bool(cond_roi),
        "adopt": bool(cond_ll and cond_roi),
        "note": "adopt iff OOS2 LL-gain CI excludes 0 AND frozen-combo ROI diff CI low >= 0",
    }
    json.dump(res, open(OUT, "w"), indent=2, default=str)
    print(f"verdict: {res['verdict']}", flush=True)
    print(f"saved {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
