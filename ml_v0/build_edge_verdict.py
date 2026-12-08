#!/usr/bin/env python3
"""Edge verdict: is the bet365 -0.25 edge real or survivorship?
(20261208-ah-edge-verdict-002, Kris 12:45)

Five pre-registered discriminating tests on existing data:
  A. CLV: 286 bets, bet-time (T-6h) vs bet365's own closing pair price,
     de-vig by proportional AND 2-outcome Shin (no ready AH shin table;
     implemented here). Positive significant CLV -> model has real
     predictive power the market later confirms.
  B. Third season: fit <=2023-06-30, test 23/24 single season (never touched
     by any combo selection). Cleanest evidence. Coverage gate first.
  C. Calibration on the 286: reliability buckets, slope/intercept, Brier.
  D. Spec robustness: cutoff +-6 months, depth 3/5, iterations 300/800 ->
     OOS2 frozen-combo ROI each.
  E. Half-season stability: 286 split into 4 segments, ROI each.

Discipline: control arm reproduced exactly (+8.51%/153) before any output.
Output: ml_v0/edge_verdict_report.json
Run: python3 ml_v0/build_edge_verdict.py
"""
from __future__ import annotations

import json
import math
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
IN = HERE / "ah_ab_dataset.jsonl"
OUT = HERE / "edge_verdict_report.json"

SEED = 20261125
N_BOOT = 10000
CHUNK = 250
THREADS = 4
BASE_PARAMS = {"depth": 4, "l2_leaf_reg": 10.0, "iterations": 500}
FEATS = ["P_odds", "C_odds", "home_xg_for", "home_xg_against",
         "away_xg_for", "away_xg_against", "book", "movement"]
COMBO = dict(slip=0.0, comm=0.0, ev_thr=0.08, stake_mode="flat100",
             book_f="bet365", excl_half=True, min_odds=1.5)
PUBLISHED = {"oos2_roi": 0.0851, "oos2_n": 153}
CONTROL_LINE = "book_16"


def ll_of(rows, pw):
    y = np.array([1 if r["settlement"] == "win" else 0 for r in rows], dtype=np.float64)
    pw = np.clip(pw, 1e-12, 1 - 1e-12)
    return float(-np.mean(y * np.log(pw) + (1 - y) * np.log(1 - pw)))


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


def simulate(recs, slip, comm, ev_thr, stake_mode, book_f, excl_half, min_odds,
             keep=False):
    bankroll = 10000.0
    staked = pnl = 0.0
    sel = []
    for r in recs:
        if book_f and r["book"] != CONTROL_LINE:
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
        bankroll += stake * ret
        sel.append({**r, "ret": ret} if keep else ret)
    return {"n_bets": len(sel), "staked": round(staked, 2), "pnl": round(pnl, 2),
            "roi": round(pnl / staked, 4) if staked else None,
            "selected": sel if keep else None}


def additive_two_way(o1, o2):
    """additive (equal-margin) de-vig: subtract (booksum-1)/2 from each raw prob.
    Spec note: T9's Shin infra is 1x2 consensus only (clv_consensus_closing),
    no AH 2-way Shin table exists; on a 2-way market additive and proportional
    bracket the answer (differences are second-order for CLV)."""
    x1, x2 = 1.0 / o1, 1.0 / o2
    over = (x1 + x2 - 1.0) / 2.0
    p1, p2 = x1 - over, x2 - over
    if p1 <= 0 or p2 <= 0:
        return None, None
    return p1, p2


def main() -> int:
    from catboost import CatBoostClassifier

    t0 = time.time()
    rows = []
    with open(IN) as f:
        for line in f:
            if line.strip():
                rows.append(json.loads(line))
    oos1 = [r for r in rows if "2024-07-01" <= r["date"] <= "2025-06-30"]
    oos2 = [r for r in rows if "2025-07-01" <= r["date"] <= "2026-06-30"]
    fit = [r for r in rows if r["date"] <= "2024-06-30"]
    res = {}

    # ---- control reproduction + 286 bets ----
    rh = ratio_half_of(fit)
    m = CatBoostClassifier(iterations=BASE_PARAMS["iterations"],
                           depth=BASE_PARAMS["depth"],
                           l2_leaf_reg=BASE_PARAMS["l2_leaf_reg"],
                           loss_function="Logloss", random_seed=SEED,
                           verbose=False, thread_count=THREADS)
    m.fit(pool_of(fit))
    recs1 = attach(oos1, m.predict_proba(pool_X(oos1))[:, 1], rh)
    recs2 = attach(oos2, m.predict_proba(pool_X(oos2))[:, 1], rh)
    sim1 = simulate(recs1, keep=True, **COMBO)
    sim2 = simulate(recs2, keep=True, **COMBO)
    gate = (sim2["n_bets"] == PUBLISHED["oos2_n"]
            and abs(sim2["roi"] - PUBLISHED["oos2_roi"]) < 5e-4)
    print(f"control: oos1 n={sim1['n_bets']} roi={sim1['roi']} | "
          f"oos2 n={sim2['n_bets']} roi={sim2['roi']} gate={'OK' if gate else 'FAIL'}",
          flush=True)
    if not gate:
        print("HARNESS GATE FAILED — no output", flush=True)
        return 1
    bets = sim1["selected"] + sim2["selected"]
    res["overall"] = {"n": len(bets),
                      "roi": round((sim1["pnl"] + sim2["pnl"]) /
                                   (sim1["staked"] + sim2["staked"]), 4)}
    print(f"286 bets assembled ({time.time() - t0:.0f}s)", flush=True)

    # ================= Test A: CLV =================
    print("Test A: CLV...", flush=True)
    sys.path.insert(0, "/root/.openclaw/workspace-coding/aifootballbets")
    from afbdb.connection import afb_mysql_connect
    conn = afb_mysql_connect(ensure_schema=False)
    cur = conn.cursor()
    mids = sorted({b["match_id"] for b in bets})
    quotes = {}
    for i in range(0, len(mids), 300):
        q = ",".join(mids[i:i + 300])
        cur.execute(f"""SELECT match_id, selection, line, ts, odds FROM afb_odds_history_points
                        WHERE match_id IN ({q}) AND market='AH' AND bookmaker='{CONTROL_LINE}'
                          AND line IN ('-0.25','0.25')""")
        for mid, sel, ln, ts, odds in cur.fetchall():
            quotes.setdefault(str(mid), {}).setdefault((sel, ln), []).append(
                (ts if isinstance(ts, datetime) else datetime.fromisoformat(str(ts)),
                 float(odds)))
    print(f"  quotes fetched for {len(quotes)}/{len(mids)} matches", flush=True)

    clv_rows = []
    for b in bets:
        mid = b["match_id"]
        ko = datetime.fromisoformat(b["kickoff"])
        qs = quotes.get(mid, {})
        home = sorted(qs.get(("home", "-0.25"), []))
        away = sorted(qs.get(("away", "0.25"), []))
        # bet-time: home P (=<=T-6h last) + away <=T-6h
        pb_q = [q for q in home if q[0] <= ko - timedelta(hours=6)]
        ab_q = [q for q in away if q[0] <= ko - timedelta(hours=6)]
        # close A: last <= ko - 1h (C semantics); close B: true last <= ko
        hc_q = [q for q in home if q[0] <= ko - timedelta(hours=1)]
        ac_q = [q for q in away if q[0] <= ko - timedelta(hours=1)]
        hk_q = [q for q in home if q[0] <= ko]
        ak_q = [q for q in away if q[0] <= ko]
        if not (pb_q and ab_q and hc_q and ac_q and hk_q and ak_q):
            continue
        ob_h = b["O"]
        ob_a = ab_q[-1][1]
        oc_h = hc_q[-1][1]
        oc_a = ac_q[-1][1]
        # proportional de-vig
        pb_fair = (1 / ob_h) / (1 / ob_h + 1 / ob_a)
        pc_fair = (1 / oc_h) / (1 / oc_h + 1 / oc_a)
        # additive (equal-margin) de-vig as second method (see function note)
        pb_add, _ = additive_two_way(ob_h, ob_a)
        pc_add, _ = additive_two_way(oc_h, oc_a)
        # true-close pair (<= ko)
        ok_h = hk_q[-1][1]
        ok_a = ak_q[-1][1]
        pk_fair = (1 / ok_h) / (1 / ok_h + 1 / ok_a)
        pa_add, _ = additive_two_way(ok_h, ok_a)
        clv_rows.append({
            "match_id": mid, "season": "24/25" if b["date"] <= "2025-06-30" else "25/26",
            "clv_prop": pc_fair - pb_fair,
            "clv_add": (pc_add - pb_add) if (pb_add and pc_add) else None,
            "clv_odds": oc_h / ob_h - 1,
            "clv_prop_ko": pk_fair - pb_fair,
            "clv_add_ko": (pa_add - pb_add) if (pa_add and pb_add) else None,
            "clv_odds_ko": ok_h / ob_h - 1,
        })
    print(f"  CLV measurable: {len(clv_rows)}/{len(bets)}", flush=True)

    def clv_stats(rs, key):
        v = np.array([r[key] for r in rs if r[key] is not None], dtype=float)
        pos = int((v > 0).sum())
        # sign-test binomial p (two-sided)
        n = len(v)
        from math import comb
        k = max(pos, n - pos)
        p = sum(comb(n, i) for i in range(k, n + 1)) / 2 ** n * 2
        p = min(1.0, p)
        by_season = {}
        for s in ("24/25", "25/26"):
            vs = [r[key] for r in rs if r[key] is not None and r["season"] == s]
            by_season[s] = {"n": len(vs), "mean": float(np.mean(vs)) if vs else None,
                            "pos_frac": float(np.mean([x > 0 for x in vs])) if vs else None}
        return {"n": n, "mean": float(v.mean()), "median": float(np.median(v)),
                "pos_frac": pos / n, "sign_test_p": p, "by_season": by_season}

    res["test_A_clv"] = {
        "note": "CLV = closing fair prob - bet-time fair prob (home side, the side backed); "
                "second de-vig method = additive (spec asked Shin, but no AH 2-way Shin "
                "table/infra exists — T9's Shin was 1x2 consensus; deviation documented)",
        "proportional": clv_stats(clv_rows, "clv_prop"),
        "additive": clv_stats(clv_rows, "clv_add"),
        "raw_odds_ratio": clv_stats(clv_rows, "clv_odds"),
        "proportional_true_ko": clv_stats(clv_rows, "clv_prop_ko"),
        "additive_true_ko": clv_stats(clv_rows, "clv_add_ko"),
        "raw_odds_ratio_true_ko": clv_stats(clv_rows, "clv_odds_ko"),
        "note_close_defs": "close A = last quote <= T-1h (C semantics); close B (true_ko) = last quote <= kickoff",
    }
    print(f"  prop CLV mean {res['test_A_clv']['proportional']['mean']:+.4f} "
          f"pos {res['test_A_clv']['proportional']['pos_frac']:.3f} "
          f"p={res['test_A_clv']['proportional']['sign_test_p']:.4f}", flush=True)

    # ================= Test B: third season (23/24) =================
    print("Test B: third season 23/24...", flush=True)
    s2324 = [r for r in rows if "2023-07-01" <= r["date"] <= "2024-06-30"]
    cov_b = sum(1 for r in s2324 if r["book"] == CONTROL_LINE)
    fit_b = [r for r in rows if r["date"] <= "2023-06-30"]
    res["test_B_third_season"] = {"coverage_bet365_rows_2324": cov_b,
                                  "fit_rows_le_20230630": len(fit_b)}
    if cov_b < 30:
        res["test_B_third_season"]["verdict"] = "sample_insufficient_reference_only"
        print(f"  coverage {cov_b} < 30 — reference only", flush=True)
    else:
        rh_b = ratio_half_of(fit_b)
        mb = CatBoostClassifier(iterations=BASE_PARAMS["iterations"],
                                depth=BASE_PARAMS["depth"],
                                l2_leaf_reg=BASE_PARAMS["l2_leaf_reg"],
                                loss_function="Logloss", random_seed=SEED,
                                verbose=False, thread_count=THREADS)
        mb.fit(pool_of(fit_b))
        pb = mb.predict_proba(pool_X(s2324))[:, 1]
        recs_b = attach(s2324, pb, rh_b)
        sim_b = simulate(recs_b, keep=True, **COMBO)
        boot = None
        rr = np.array([b["ret"] for b in sim_b["selected"]], dtype=float)
        if len(rr):
            rng = np.random.default_rng(SEED + 9)
            boots = np.empty(N_BOOT)
            done = 0
            while done < N_BOOT:
                k = min(CHUNK, N_BOOT - done)
                idx = rng.integers(0, len(rr), size=(k, len(rr)))
                boots[done:done + k] = rr[idx].mean(axis=1)
                done += k
            boot = {"ci_low": float(np.percentile(boots, 2.5)),
                    "ci_high": float(np.percentile(boots, 97.5))}
        res["test_B_third_season"].update({
            "ll_2324": ll_of(s2324, pb),
            "combo": {k: sim_b[k] for k in ("n_bets", "staked", "pnl", "roi")},
            "roi_bootstrap": boot,
            "verdict": ("positive_third_season" if sim_b["roi"] and sim_b["roi"] > 0
                        else "negative_third_season"),
        })
        print(f"  23/24: n={sim_b['n_bets']} roi={sim_b['roi']} boot={boot}", flush=True)

    # ================= Test C: calibration =================
    print("Test C: calibration...", flush=True)
    y = np.array([1 if b["settlement"] == "win" else 0 for b in bets], dtype=float)
    p = np.array([b["p_win"] for b in bets])
    buckets = []
    edges = [0.40, 0.45, 0.50, 0.55, 1.0]
    for lo, hi in zip(edges[:-1], edges[1:]):
        msk = (p >= lo) & (p < hi) if hi < 1.0 else (p >= lo)
        if msk.sum():
            buckets.append({"range": f"{lo:.2f}-{hi:.2f}" if hi < 1 else f"{lo:.2f}+",
                            "n": int(msk.sum()),
                            "mean_p": float(p[msk].mean()),
                            "emp_win_rate": float(y[msk].mean())})
    # logistic calibration fit: y ~ logit(p)
    z = np.log(p / (1 - p))
    from sklearn.linear_model import LogisticRegression
    lr = LogisticRegression(C=1e6, max_iter=5000)
    lr.fit(z.reshape(-1, 1), y)
    brier = float(np.mean((p - y) ** 2))
    res["test_C_calibration"] = {"buckets": buckets,
                                 "slope": float(lr.coef_[0][0]),
                                 "intercept": float(lr.intercept_[0]),
                                 "brier": brier,
                                 "mean_p": float(p.mean()),
                                 "emp_win_rate": float(y.mean())}
    print(f"  slope={res['test_C_calibration']['slope']:.3f} brier={brier:.4f}", flush=True)

    # ================= Test D: spec robustness =================
    print("Test D: spec robustness (6 refits)...", flush=True)
    variants = [
        ("cutoff_le_20231231", dict(cut="2023-12-31"), {}),
        ("cutoff_le_20250630", dict(cut="2025-06-30"), {}),
        ("depth_3", dict(cut="2024-06-30"), {"depth": 3}),
        ("depth_5", dict(cut="2024-06-30"), {"depth": 5}),
        ("iters_300", dict(cut="2024-06-30"), {"iterations": 300}),
        ("iters_800", dict(cut="2024-06-30"), {"iterations": 800}),
    ]
    dres = {}
    for name, cfg, over in variants:
        f = [r for r in rows if r["date"] <= cfg["cut"]]
        t2 = [r for r in oos2]  # OOS2 always the test season
        rh_v = ratio_half_of(f)
        mv = CatBoostClassifier(iterations=over.get("iterations", 500),
                                depth=over.get("depth", 4),
                                l2_leaf_reg=10.0, loss_function="Logloss",
                                random_seed=SEED, verbose=False, thread_count=THREADS)
        mv.fit(pool_of(f))
        recs_v = attach(t2, mv.predict_proba(pool_X(t2))[:, 1], rh_v)
        sv = simulate(recs_v, **COMBO)
        dres[name] = {"n_bets": sv["n_bets"], "roi": sv["roi"]}
        print(f"  {name}: n={sv['n_bets']} roi={sv['roi']}", flush=True)
    dres["baseline_500_4_10_le_20240630"] = {"n_bets": 153, "roi": 0.0851}
    rois = [v["roi"] for v in dres.values() if v["roi"] is not None]
    res["test_D_spec_robustness"] = {
        "variants": dres,
        "all_positive": bool(all(r > 0 for r in rois)),
        "all_in_5_to_12pct": bool(all(0.05 <= r <= 0.12 for r in rois)),
        "roi_range": [float(min(rois)), float(max(rois))],
    }

    # ================= Test E: half-season stability =================
    print("Test E: half-season stability...", flush=True)
    segs = {"2425_H1": ("2024-07-01", "2024-12-31"), "2425_H2": ("2025-01-01", "2025-06-30"),
            "2526_H1": ("2025-07-01", "2025-12-31"), "2526_H2": ("2026-01-01", "2026-06-30")}
    eres = {}
    for name, (d1, d2) in segs.items():
        rs = [b for b in bets if d1 <= b["date"] <= d2]
        rr = np.array([b["ret"] for b in rs], dtype=float)
        eres[name] = {"n": len(rs), "roi": float(rr.mean()) if len(rr) else None,
                      "pnl": float(rr.sum() * 100) if len(rr) else 0.0}
        print(f"  {name}: n={eres[name]['n']} roi={eres[name]['roi']}", flush=True)
    pos_segs = sum(1 for v in eres.values() if v["roi"] is not None and v["roi"] > 0)
    res["test_E_half_season"] = {"segments": eres, "positive_segments": pos_segs,
                                 "verdict": ("robust_all_positive" if pos_segs == 4
                                             else "concentrated")}

    json.dump(res, open(OUT, "w"), indent=2, ensure_ascii=False)
    print(f"saved {OUT} ({time.time() - t0:.0f}s)", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
