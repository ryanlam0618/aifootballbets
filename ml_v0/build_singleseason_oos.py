#!/usr/bin/env python3
"""Single-season OOS diagnostic (20261208-ah-singleseason-oos-001, Kris 10:11).

Question: after adding season 24/25 to training (fit cutoff <=2025-06-30),
does the bet365 combo improve on 25/26 vs the existing control (cutoff
<=2024-06-30)? Diagnostic for designing the 26/27 pipeline — NOT new edge
evidence (25/26 has been observed many times; never a virgin OOS).

Design (pre-registered):
  - Variant A: CatBoost G2, 8 feats, frozen 500/4/10, seed 20261125,
    fit <= 2025-06-30; B-table half ratio re-estimated on its own fit set
  - control: same harness refit <= 2024-06-30 (verify vs published
    +6.41%/133 (OOS1) and +8.51%/153 (OOS2))
  - test: 25/26 single season; frozen combo EV>=8% / bet365 / excl_half /
    min_odds 1.5 / flat100 / slip0 / comm0; NO sweeps
  - metrics: 25/26 LL both models + paired bootstrap CI; combo n/ROI both;
    two-sample bootstrap of per-bet ROI difference; train sizes
  - verdict framework: A significantly better -> supports cutoff refresh;
    similar/worse -> keep current practice (26/27 uses latest cutoff either way)

Output: ml_v0/singleseason_oos_report.json
Run: python3 ml_v0/build_singleseason_oos.py
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
IN = HERE / "ah_ab_dataset.jsonl"
OUT = HERE / "singleseason_oos_report.json"

SEED = 20261125
N_BOOT = 10000
CHUNK = 250
THREADS = 4
PARAMS = {"iterations": 500, "depth": 4, "l2_leaf_reg": 10.0, "loss_function": "Logloss",
          "random_seed": SEED, "verbose": False, "thread_count": THREADS}
FEATS = ["P_odds", "C_odds", "home_xg_for", "home_xg_against",
         "away_xg_for", "away_xg_against", "book", "movement"]
COMBO = {"slip": 0.0, "comm": 0.0, "ev_thr": 0.08, "stake_mode": "flat100",
         "book_f": "bet365", "excl_half": True, "min_odds": 1.5}
BANKROLL0 = 10000.0
PUBLISHED = {"control_oos1": {"roi": 0.0641, "n": 133},
             "control_oos2": {"roi": 0.0851, "n": 153}}


def load_rows():
    rows = []
    with open(IN) as f:
        for line in f:
            if line.strip():
                rows.append(json.loads(line))
    return rows


def pool_of(rows):
    from catboost import Pool
    X = np.array([[r.get(f, np.nan) if f != "book" else r["book"] for f in FEATS]
                  for r in rows], dtype=object)
    y = np.array([1 if r["settlement"] == "win" else 0 for r in rows], dtype=np.int32)
    return Pool(X, label=y, cat_features=[FEATS.index("book")], feature_names=FEATS)


def ll_of(rows, pw):
    y = np.array([1 if r["settlement"] == "win" else 0 for r in rows], dtype=np.float64)
    pw = np.clip(pw, 1e-12, 1 - 1e-12)
    return float(-np.mean(y * np.log(pw) + (1 - y) * np.log(1 - pw)))


def paired_boot_ll(rows, pa, pb, seed):
    """paired bootstrap of LL(A) - LL(B) (negative = A better)"""
    y = np.array([1 if r["settlement"] == "win" else 0 for r in rows], dtype=np.float64)
    la = -(y * np.log(np.clip(pa, 1e-12, 1 - 1e-12)) + (1 - y) * np.log(np.clip(1 - pa, 1e-12, 1 - 1e-12)))
    lb = -(y * np.log(np.clip(pb, 1e-12, 1 - 1e-12)) + (1 - y) * np.log(np.clip(1 - pb, 1e-12, 1 - 1e-12)))
    n = len(y)
    rng = np.random.default_rng(seed)
    diffs = np.empty(N_BOOT)
    done = 0
    while done < N_BOOT:
        k = min(CHUNK, N_BOOT - done)
        idx = rng.integers(0, n, size=(k, n))
        diffs[done:done + k] = la[idx].mean(axis=1) - lb[idx].mean(axis=1)
        done += k
    return {"mean_diff": float(la.mean() - lb.mean()),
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
        sel.append(ret)
    return {"n_bets": nb, "staked": round(staked, 2), "pnl": round(pnl, 2),
            "roi": round(pnl / staked, 4) if staked else None,
            "final_bankroll": round(bankroll, 2), "returns": sel}


def two_sample_boot_roi(ret_a, ret_b, seed):
    """unpaired two-sample bootstrap of mean per-bet return diff (A - control)"""
    ra = np.array(ret_a, dtype=float)
    rb = np.array(ret_b, dtype=float)
    rng = np.random.default_rng(seed)
    diffs = np.empty(N_BOOT)
    done = 0
    while done < N_BOOT:
        k = min(CHUNK, N_BOOT - done)
        ia = rng.integers(0, len(ra), size=(k, len(ra)))
        ib = rng.integers(0, len(rb), size=(k, len(rb)))
        diffs[done:done + k] = ra[ia].mean(axis=1) - rb[ib].mean(axis=1)
        done += k
    return {"mean_diff": float(ra.mean() - rb.mean()),
            "ci_low": float(np.percentile(diffs, 2.5)),
            "ci_high": float(np.percentile(diffs, 97.5))}


def main() -> int:
    from catboost import CatBoostClassifier

    rows = load_rows()
    oos1 = [r for r in rows if "2024-07-01" <= r["date"] <= "2025-06-30"]
    oos2 = [r for r in rows if "2025-07-01" <= r["date"] <= "2026-06-30"]
    fit_ctrl = [r for r in rows if r["date"] <= "2024-06-30"]
    fit_a = [r for r in rows if r["date"] <= "2025-06-30"]
    print(f"fit_control={len(fit_ctrl)} fit_variantA={len(fit_a)} "
          f"oos1={len(oos1)} oos2={len(oos2)}", flush=True)

    res = {"train_sizes": {"control_fit_le_20240630": len(fit_ctrl),
                           "variantA_fit_le_20250630": len(fit_a)},
           "ratio_half": {}}
    preds = {}
    for name, fit in (("control", fit_ctrl), ("variantA", fit_a)):
        rh = ratio_half_of(fit)
        res["ratio_half"][name] = round(rh, 6)
        m = CatBoostClassifier(**PARAMS)
        m.fit(pool_of(fit))
        preds[name] = {"oos1": m.predict_proba(pool_of(oos1))[:, 1],
                       "oos2": m.predict_proba(pool_of(oos2))[:, 1]}
        print(f"{name}: ratio_half={rh:.4f} fitted", flush=True)

    res["ll"] = {}
    for name in ("control", "variantA"):
        res["ll"][name] = {"ll_oos1": ll_of(oos1, preds[name]["oos1"]),
                           "ll_oos2": ll_of(oos2, preds[name]["oos2"])}
        print(f"{name}: LL oos1={res['ll'][name]['ll_oos1']:.4f} "
              f"oos2={res['ll'][name]['ll_oos2']:.4f}", flush=True)
    res["ll"]["oos2_paired_boot_variantA_minus_control"] = paired_boot_ll(
        oos2, preds["variantA"]["oos2"], preds["control"]["oos2"], SEED + 1)

    # harness verification vs published control numbers (OOS1 + OOS2)
    recs1_c = attach(oos1, preds["control"]["oos1"], res["ratio_half"]["control"])
    recs2_c = attach(oos2, preds["control"]["oos2"], res["ratio_half"]["control"])
    sim1_c = simulate(recs1_c, **{k: COMBO[k] for k in
                                  ("slip", "comm", "ev_thr", "stake_mode", "book_f",
                                   "excl_half", "min_odds")})
    sim2_c = simulate(recs2_c, **{k: COMBO[k] for k in
                                  ("slip", "comm", "ev_thr", "stake_mode", "book_f",
                                   "excl_half", "min_odds")})
    res["harness_verification"] = {
        "control_oos1": {"sim": {k: sim1_c[k] for k in ("n_bets", "roi")},
                         "published": PUBLISHED["control_oos1"],
                         "match": bool(sim1_c["n_bets"] == PUBLISHED["control_oos1"]["n"]
                                       and abs(sim1_c["roi"] - PUBLISHED["control_oos1"]["roi"]) < 5e-4)},
        "control_oos2": {"sim": {k: sim2_c[k] for k in ("n_bets", "roi")},
                         "published": PUBLISHED["control_oos2"],
                         "match": bool(sim2_c["n_bets"] == PUBLISHED["control_oos2"]["n"]
                                       and abs(sim2_c["roi"] - PUBLISHED["control_oos2"]["roi"]) < 5e-4)},
    }
    print(f"verify oos1: {res['harness_verification']['control_oos1']}", flush=True)
    print(f"verify oos2: {res['harness_verification']['control_oos2']}", flush=True)

    # variant A on 25/26 with frozen combo, single shot
    recs2_a = attach(oos2, preds["variantA"]["oos2"], res["ratio_half"]["variantA"])
    sim2_a = simulate(recs2_a, **{k: COMBO[k] for k in
                                  ("slip", "comm", "ev_thr", "stake_mode", "book_f",
                                   "excl_half", "min_odds")})
    res["oos2_combo"] = {
        "control": {k: sim2_c[k] for k in ("n_bets", "staked", "pnl", "roi", "final_bankroll")},
        "variantA": {k: sim2_a[k] for k in ("n_bets", "staked", "pnl", "roi", "final_bankroll")},
    }
    print(f"oos2 combo control:  {res['oos2_combo']['control']}", flush=True)
    print(f"oos2 combo variantA: {res['oos2_combo']['variantA']}", flush=True)

    res["roi_two_sample_boot_variantA_minus_control"] = two_sample_boot_roi(
        sim2_a["returns"], sim2_c["returns"], SEED + 2)

    # pre-registered verdict
    rp = res["roi_two_sample_boot_variantA_minus_control"]
    sig_better = rp["ci_low"] > 0
    res["verdict"] = {
        "rule": "variantA 25/26 ROI significantly better than control (two-sample bootstrap CI low > 0) "
                "-> supports training-refresh; else keep current practice",
        "variantA_roi_significantly_better": bool(sig_better),
        "pipeline_2627_cutoff": "le_2026-06-30 (unchanged either way; this result affects expectation management only)",
        "honesty_note": "25/26 已被觀察多次，非處女 OOS — 本結果唔可以當新 edge 證據，"
                        "只係「訓練集加 24/25 會唔會改善模型」嘅 diagnostic，用嚟設計 26/27 管道。",
    }
    res["oos2_combo"]["control"].pop("returns", None) if False else None
    sim2_c.pop("returns", None)
    sim2_a.pop("returns", None)
    json.dump(res, open(OUT, "w"), indent=2, default=str)
    print(f"verdict: {json.dumps(res['verdict'], ensure_ascii=False)}", flush=True)
    print(f"saved {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
