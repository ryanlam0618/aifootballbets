#!/usr/bin/env python3
"""E1: Dixon-Coles structural features — v3 rewrite (2026-12-07).

Fixes vs v2:
 1. DC fit target = ACTUAL GOALS (matches.home_score/away_score). shotmap xG is
    ~60% NULL/0 -> rounded-xG targets degenerate (MLE lambda->0, NLL->0).
    Goals are complete and are the DC-standard target. xG feeds only lam_div.
 2. Pace gate excludes one-time DB fetch overhead from the 130-refit projection.
 3. Proper integer-goals likelihood with lgamma; tau on integer low scores.
 4. Rolling lam_goals / lam_xg precomputed once per 30-day checkpoint (cached);
    no per-sample np.add.at scans.
 5. Single bet365 AH fetch (dead first loop removed); feature loop uses
    mid->teams dict, no per-sample linear scans.
 6. Vectorized NLL + analytic jac (bincount), log-space params, warm start,
    per-refit progress prints with res.nit diagnostics.
"""
import json
import math
import sys
import time
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
OUT = HERE / "ah_dc_features.jsonl"

XI_PER_DAY = 0.0065
REFIT_EVERY_DAYS = 30
RHO_MAX = 0.15
MAX_GOALS = 8
WALL_BUDGET_S = 7200.0
PACE_CHECK_AFTER = 10
N_PROJ = 130

FEATS_DC = ["dP_DC_draw", "dP_DC_m1", "lam_div_home", "lam_div_away",
            "dc_pcover_minus_market", "dc_pdraw"]


def main() -> int:
    t0 = time.time()
    sys.path.insert(0, "/root/.openclaw/workspace/oddsharvester/scripts")
    sys.path.insert(0, "/root/.openclaw/workspace-coding/aifootballbets")
    from afbdb.connection import afb_mysql_connect
    from scipy.optimize import minimize

    conn = afb_mysql_connect(ensure_schema=False)
    cur = conn.cursor()

    # ---- sample matches ----
    sample = []
    for l in open(HERE / "ah_ab_dataset.jsonl"):
        if l.strip():
            sample.append(json.loads(l))
    sample_mids = sorted({int(r["match_id"]) for r in sample})
    ko_of = {int(r["match_id"]): datetime.fromisoformat(r["kickoff"]) for r in sample}
    print(f"sample matches: {len(sample_mids)}", flush=True)

    # ---- historical matches (goals + teams + dates) ----
    cur.execute("""SELECT match_id, home_team_id, away_team_id, home_score, away_score,
                          match_date FROM matches WHERE status='finished'
                          AND home_score IS NOT NULL""")
    hist = []
    for mid, h, a, hs, as_, d in cur.fetchall():
        dd = d if isinstance(d, datetime) else datetime.fromisoformat(str(d))
        hist.append((int(mid), int(h), int(a), int(hs), int(as_), dd))
    hist.sort(key=lambda x: x[5])
    print(f"finished matches: {len(hist)}", flush=True)
    mid2teams = {r[0]: (r[1], r[2]) for r in hist}

    # ---- per (match, team) xG from shotmap (for lam_div only) ----
    cur.execute("""SELECT match_id, team_id, SUM(COALESCE(xg,0)) FROM match_shotmap
                   GROUP BY match_id, team_id""")
    xg_pair = defaultdict(dict)
    for mid, tid, xg in cur.fetchall():
        xg_pair[int(mid)][int(tid)] = float(xg)
    print(f"shotmap team-xG matches: {len(xg_pair)}", flush=True)

    # ---- bet365 AH pair quotes (single fetch) ----
    b365 = {}
    for i in range(0, len(sample_mids), 400):
        q = ",".join(map(str, sample_mids[i:i + 400]))
        cur.execute(f"""SELECT match_id, selection, line, ts, odds FROM afb_odds_history_points
                        WHERE match_id IN ({q}) AND market='AH' AND bookmaker='book_16'
                          AND line IN ('-0.25','0.25')""")
        for mid_s, sel, line, ts, odds in cur.fetchall():
            mid = int(str(mid_s))
            ko = ko_of.get(mid)
            if ko is None:
                continue
            ts_dt = ts if isinstance(ts, datetime) else datetime.fromisoformat(str(ts))
            if ts_dt > ko - timedelta(hours=6):
                continue
            d = b365.setdefault(mid, {})
            k = (sel, line)
            prev = d.get(k)
            if prev is None or ts_dt > prev[0]:
                d[k] = (ts_dt, float(odds))
    n_pair = sum(1 for d in b365.values()
                 if ("home", "-0.25") in d and ("away", "0.25") in d)
    print(f"bet365 AH pairs (home -0.25 + away 0.25): {n_pair}", flush=True)
    t_fetch = time.time() - t0
    print(f"fetch done in {t_fetch:.0f}s", flush=True)

    # ---- DC fit rows: ALL finished matches with integer goals ----
    teams = sorted({t for r in hist for t in (r[1], r[2])})
    t_idx = {t: i for i, t in enumerate(teams)}
    nT = len(teams)
    Hx = np.array([t_idx[r[1]] for r in hist])
    Ax = np.array([t_idx[r[2]] for r in hist])
    GH = np.array([r[3] for r in hist], dtype=float)
    GA = np.array([r[4] for r in hist], dtype=float)
    D0 = hist[0][5]
    DX = np.array([(r[5] - D0).days for r in hist], dtype=float)
    m00 = (GH == 0) & (GA == 0)
    m01 = (GH == 0) & (GA == 1)
    m10 = (GH == 1) & (GA == 0)
    m11 = (GH == 1) & (GA == 1)
    gmax = int(max(GH.max(), GA.max())) + 1
    lgam_all = np.array([math.lgamma(g + 1) for g in range(gmax)])
    lgam_h = lgam_all[GH.astype(int)]
    lgam_a = lgam_all[GA.astype(int)]

    def unpack(theta):
        g = theta[0]
        rho = RHO_MAX * math.tanh(theta[1])
        A = np.concatenate([[0.0], theta[2:2 + nT - 1]])
        D = np.concatenate([[0.0], theta[2 + nT - 1:]])
        return g, rho, A, D

    def nll_grad(theta, mask_rows):
        n = len(theta)
        g, rho, A, D = unpack(theta)
        Hm, Am = Hx[mask_rows], Ax[mask_rows]
        gh, ga = GH[mask_rows], GA[mask_rows]
        W = np.exp(-XI_PER_DAY * DX[mask_rows])
        lh = np.exp(g + A[Hm] + D[Am])
        la = np.exp(A[Am] + D[Hm])
        s00, s01, s10, s11 = m00[mask_rows], m01[mask_rows], m10[mask_rows], m11[mask_rows]
        base = gh * np.log(lh) - lh - lgam_h[mask_rows] \
             + ga * np.log(la) - la - lgam_a[mask_rows]
        tau = np.ones_like(lh)
        tau[s00] = 1.0 - lh[s00] * la[s00] * rho
        tau[s01] = 1.0 + lh[s01] * rho
        tau[s10] = 1.0 + la[s10] * rho
        tau[s11] = 1.0 - rho
        tau = np.clip(tau, 1e-10, 1e10)
        ll = base + np.log(tau)
        nll = -float(np.sum(W * ll))
        # gradient — only rows with valid (unclipped) tau contribute
        valid = tau > 1e-10
        d_base_lh = gh / lh - 1.0
        d_base_la = ga / la - 1.0
        dlt_lh = np.zeros_like(lh)
        dlt_la = np.zeros_like(la)
        dlt_rho = np.zeros_like(lh)
        dlt_lh[s00] = -la[s00] * rho / tau[s00]
        dlt_la[s00] = -lh[s00] * rho / tau[s00]
        dlt_rho[s00] = -lh[s00] * la[s00] / tau[s00]
        dlt_lh[s01] = rho / tau[s01]
        dlt_la[s10] = rho / tau[s10]
        dlt_rho[s11] = -1.0 / tau[s11]
        dlt_lh *= valid
        dlt_la *= valid
        dlt_rho *= valid
        dll_lh = d_base_lh + dlt_lh
        dll_la = d_base_la + dlt_la
        gout = np.zeros(n)
        gout[0] = -float(np.sum(W * dll_lh * lh))
        gout[1] = -float(np.sum(W * dlt_rho)) * (RHO_MAX * (1 - math.tanh(theta[1]) ** 2))
        att_g = np.bincount(Hm, weights=W * dll_lh * lh, minlength=nT) \
              + np.bincount(Am, weights=W * dll_la * la, minlength=nT)
        dfn_g = np.bincount(Am, weights=W * dll_lh * lh, minlength=nT) \
              + np.bincount(Hm, weights=W * dll_la * la, minlength=nT)
        gout[2:2 + nT - 1] = -att_g[1:]
        gout[2 + nT - 1:] = -dfn_g[1:]
        return nll, gout

    # ---- walk-forward refits (30-day cadence, warm start, progress prints) ----
    first_date = hist[0][5]
    last_date = hist[-1][5]
    refits = {}
    theta = np.zeros(2 + 2 * (nT - 1))
    theta[0] = math.log(1.35)
    # bounds prevent exp overflow / tau blow-up from runaway attack/defense
    lo = np.concatenate([[-1.6, -3.0], np.full(2 * (nT - 1), -2.0)])
    hi = np.concatenate([[1.4, 3.0], np.full(2 * (nT - 1), 2.0)])
    cur_date = first_date + timedelta(days=REFIT_EVERY_DAYS)
    fit_no = 0
    pace_ok = True
    t_fit0 = None
    CACHE = HERE / "dc_e1_refits_cache.npz"
    if CACHE.exists():
        z = np.load(CACHE, allow_pickle=True)
        if z["thetas"].shape[1] == 2 + 2 * (nT - 1):
            for ds, th in zip(z["dates"], z["thetas"]):
                refits[datetime.fromisoformat(str(ds))] = th
            refit_dates = sorted(refits)
            pace_ok = True
            print(f"loaded {len(refit_dates)} cached refits", flush=True)
            cur_date = last_date + timedelta(days=1)  # skip walk-forward loop
    while cur_date <= last_date:
        mask_rows = DX < (cur_date - D0).days
        if mask_rows.sum() >= 200:
            if t_fit0 is None:
                t_fit0 = time.time()
            tf = time.time()
            res = minimize(nll_grad, theta, jac=True, method="L-BFGS-B",
                           args=(mask_rows,), options={"maxiter": 300}, bounds=list(zip(lo, hi)))
            if res.nit == 0 and fit_no > 0:
                print(f"  warn: refit bailed (nit=0, status {res.status}) — keeping prev theta", flush=True)
            else:
                theta = res.x
            refits[cur_date] = theta.copy()
            fit_no += 1
            print(f"refit #{fit_no} asof {cur_date.date()} rows {int(mask_rows.sum())} "
                  f"NLL {res.fun:.1f} nit {res.nit} {time.time() - tf:.2f}s", flush=True)
            if fit_no == PACE_CHECK_AFTER:
                fit_elapsed = time.time() - t_fit0
                projected = fit_elapsed / fit_no * N_PROJ + t_fetch
                print(f"PACE CHECK: {fit_no} refits in {fit_elapsed:.0f}s (excl fetch "
                      f"{t_fetch:.0f}s); projected 130-refit total {projected / 60:.0f}min "
                      f"(budget {WALL_BUDGET_S / 60:.0f}min)", flush=True)
                if projected > WALL_BUDGET_S:
                    pace_ok = False
                    print("PACE GATE TRIGGERED — stopping walk-forward", flush=True)
                    break
        cur_date += timedelta(days=REFIT_EVERY_DAYS)
    refit_dates = sorted(refits)
    print(f"walk-forward done: {len(refits)} refits, pace_ok={pace_ok}, "
          f"elapsed {time.time() - t0:.0f}s", flush=True)
    if refits and pace_ok and not CACHE.exists():
        np.savez(CACHE,
                 dates=np.array([d.isoformat() for d in refit_dates]),
                 thetas=np.array([refits[d] for d in refit_dates]))

    if not pace_ok:
        print("PACE GATE: aborting feature generation per hard gate", flush=True)
        return 1

    def params_asof(ko):
        cand = [d for d in refit_dates if d < ko]
        return refits[cand[-1]] if cand else None

    def dc_margins(params, home, away):
        g, rho, A, D = unpack(params)
        lh = max(0.02, math.exp(A[home] + D[away] + g))
        la = max(0.02, math.exp(A[away] + D[home]))
        dc = defaultdict(float)
        pois = defaultdict(float)
        pxs = []
        for x in range(MAX_GOALS + 1):
            pxs.append(math.exp(-lh + x * math.log(lh) - math.lgamma(x + 1)))
        pys = []
        for y in range(MAX_GOALS + 1):
            pys.append(math.exp(-la + y * math.log(la) - math.lgamma(y + 1)))
        for x in range(MAX_GOALS + 1):
            px = pxs[x]
            for y in range(MAX_GOALS + 1):
                py = pys[y]
                m = x - y
                t = 1.0
                if x == 0 and y == 0:
                    t = 1.0 - lh * la * rho
                elif x == 0 and y == 1:
                    t = 1.0 + lh * rho
                elif x == 1 and y == 0:
                    t = 1.0 + la * rho
                elif x == 1 and y == 1:
                    t = 1.0 - rho
                dc[m] += px * py * max(t, 0.0)
                pois[m] += px * py
        return lh, la, dc, pois

    # ---- rolling lam_goals / lam_xg per 30-day checkpoint (precomputed once) ----
    all_dates = np.array([np.datetime64(r[5]) for r in hist])
    hs_arr = np.array([r[3] for r in hist], dtype=float)
    as_arr = np.array([r[4] for r in hist], dtype=float)
    hm_arr = np.array([r[1] for r in hist])
    aw_arr = np.array([r[2] for r in hist])
    has_xg_h = np.array([r[2] in xg_pair.get(r[0], {}) for r in hist])
    has_xg_a = np.array([r[1] in xg_pair.get(r[0], {}) for r in hist])
    xg_h = np.array([xg_pair.get(r[0], {}).get(r[1], 0.0) for r in hist])
    xg_a = np.array([xg_pair.get(r[0], {}).get(r[2], 0.0) for r in hist])
    d_arr = (all_dates - all_dates[0]) / np.timedelta64(1, "D")

    lam_ck = {}

    def build_checkpoint(ck):
        w = np.exp(-XI_PER_DAY * (np.datetime64(ck) - all_dates) / np.timedelta64(1, "D"))
        w = np.where(all_dates < np.datetime64(ck), w, 0.0)
        wpos = w > 0
        # vectorized accumulations (bincount over t_idx-mapped Hx/Ax)
        gF = np.bincount(Hx[wpos], weights=hs_arr[wpos] * w[wpos], minlength=nT) \
           + np.bincount(Ax[wpos], weights=as_arr[wpos] * w[wpos], minlength=nT)
        wsum = np.bincount(Hx[wpos], weights=w[wpos], minlength=nT) \
             + np.bincount(Ax[wpos], weights=w[wpos], minlength=nT)
        xgF = np.bincount(Hx[wpos & has_xg_h], weights=xg_h[wpos & has_xg_h] * w[wpos & has_xg_h], minlength=nT) \
            + np.bincount(Ax[wpos & has_xg_a], weights=xg_a[wpos & has_xg_a] * w[wpos & has_xg_a], minlength=nT)
        xwsum = np.bincount(Hx[wpos & has_xg_h], weights=w[wpos & has_xg_h], minlength=nT) \
              + np.bincount(Ax[wpos & has_xg_a], weights=w[wpos & has_xg_a], minlength=nT)
        res = {}
        for t in range(nT):
            lg = gF[t] / wsum[t] if wsum[t] > 0 else None
            lx = xgF[t] / xwsum[t] if xwsum[t] > 0 else None
            if lg is not None:
                res[teams[t]] = (lg, lx)
        return res

    ck = first_date + timedelta(days=REFIT_EVERY_DAYS)
    while ck <= last_date:
        lam_ck[ck] = build_checkpoint(ck)
        ck += timedelta(days=REFIT_EVERY_DAYS)
    lam_cks = sorted(lam_ck)

    def lam_asof(ko):
        cand = [d for d in lam_cks if d < ko]
        return lam_ck[cand[-1]] if cand else None

    # ---- features per sample match ----
    n_full = n_part = n_none = 0
    with open(OUT, "w") as fo:
        for r in sample:
            mid = int(r["match_id"])
            ko = ko_of[mid]
            rec = {"match_id": r["match_id"], "book": r["book"], "kickoff": r["kickoff"]}
            for f in FEATS_DC:
                rec[f] = None
            pm = params_asof(ko)
            ha = mid2teams.get(mid)
            if pm is not None and ha is not None:
                h, a = ha
                if h in t_idx and a in t_idx:
                    lh, la, dc, pois = dc_margins(pm, t_idx[h], t_idx[a])
                else:
                    h = a = None
            if pm is not None and ha is not None and h is not None:
                rec["dP_DC_draw"] = dc.get(0, 0.0) - pois.get(0, 0.0)
                rec["dP_DC_m1"] = dc.get(1, 0.0) - pois.get(1, 0.0)
                rec["dc_pdraw"] = dc.get(0, 0.0)
                p_cover = sum(v for m, v in dc.items() if m >= 1) + 0.5 * dc.get(0, 0.0)
                b = b365.get(mid, {})
                if ("home", "-0.25") in b and ("away", "0.25") in b:
                    oh = b[("home", "-0.25")][1]
                    oa = b[("away", "0.25")][1]
                    implied = (1 / oh) / (1 / oh + 1 / oa)
                    rec["dc_pcover_minus_market"] = p_cover - implied
                lg = lam_asof(ko)
                if lg is not None and h in lg and a in lg:
                    lg_h, lx_h = lg[h]
                    lg_a, lx_a = lg[a]
                    if lx_h is not None:
                        rec["lam_div_home"] = lg_h - lx_h
                    if lx_a is not None:
                        rec["lam_div_away"] = lg_a - lx_a
            nf = sum(1 for f in FEATS_DC if rec[f] is not None)
            if nf == len(FEATS_DC):
                n_full += 1
            elif nf > 0:
                n_part += 1
            else:
                n_none += 1
            fo.write(json.dumps(rec, ensure_ascii=False) + "\n")
    print(f"DC features written: {len(sample)} rows "
          f"({n_full} full 6-feat, {n_part} partial, {n_none} none)", flush=True)
    print(f"total elapsed: {time.time() - t0:.0f}s", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
