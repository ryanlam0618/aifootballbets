#!/usr/bin/env python3
"""Step 1 (20261207-ah-dc-features-e1-001): Dixon-Coles structural feature engine.

Walk-forward as-of DC model on xG pairs with exponential time decay:
  - per (match, team): xG_for (sum of shot xG), xG_against (opponent's), from
    match_shotmap; actual goals from matches (for lambda divergence)
  - DC likelihood on xG pairs (fractional Poisson via gamma), exp decay
    xi = 0.0065/day, tau(rho) low-score correction fitted jointly
  - walk-forward: refit every 7 days (warm-start); a sample match uses the
    latest refit STRICTLY BEFORE its kickoff (as-of semantics)
  - features per sample match (max 6, NO raw lambda):
      1. dP_DC_draw  = P_DC(margin 0) - P_Pois(margin 0)
      2. dP_DC_m1    = P_DC(margin 1) - P_Pois(margin 1)   [home wins by 1]
      3. lam_div_home = lambda_goals_home(rolling) - lambda_xg_home
      4. lam_div_away = lambda_goals_away(rolling) - lambda_xg_away
      5. dc_pwin_minus_market = DC P(home win) - bet365 T-6h implied (devig)
      6. dc_pdraw

Output: ml_v0/ah_dc_features.jsonl
Run: python3 ml_v0/build_dc_features.py
"""
from __future__ import annotations

import json
import math
import sys
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
OUT = HERE / "ah_dc_features.jsonl"

XI_PER_DAY = 0.0065
REFIT_EVERY_DAYS = 7
MAX_GOALS = 8  # grid 0..8 per side for margin probabilities


def tau_corr(x, y, lh, la, rho):
    """Dixon-Coles low-score tau correction for counts x (home), y (away)."""
    if x == 0 and y == 0:
        return 1.0 - lh * la * rho
    if x == 0 and y == 1:
        return 1.0 + lh * rho
    if x == 1 and y == 0:
        return 1.0 + la * rho
    if x == 1 and y == 1:
        return 1.0 - rho
    return 1.0


def pois_pmf(lam, k):
    if lam <= 0:
        return 1.0 if k == 0 else 0.0
    return math.exp(-lam) * lam ** k / math.factorial(k)


def margin_probs(lh, la, rho, max_goals=MAX_GOALS):
    """Return (P_DC margin sums, P_Pois margin sums) for margins -3..+3."""
    dc = defaultdict(float)
    pois = defaultdict(float)
    for x in range(max_goals + 1):
        px = pois_pmf(lh, x)
        for y in range(max_goals + 1):
            py = pois_pmf(la, y)
            m = x - y
            t = tau_corr(x, y, lh, la, rho)
            dc[m] += px * py * t
            pois[m] += px * py
    return dc, pois


def main() -> int:
    sys.path.insert(0, "/root/.openclaw/workspace/oddsharvester/scripts")
    sys.path.insert(0, "/root/.openclaw/workspace-coding/aifootballbets")
    from afbdb.connection import afb_mysql_connect
    from scipy.optimize import minimize

    conn = afb_mysql_connect(ensure_schema=False)
    cur = conn.cursor()

    # ---- sample matches (need features) ----
    sample = []
    for l in open(HERE / "ah_ab_dataset.jsonl"):
        if l.strip():
            r = json.loads(l)
            sample.append(r)
    sample_mids = sorted({int(r["match_id"]) for r in sample})
    ko_of = {}
    for r in sample:
        ko_of[int(r["match_id"])] = datetime.fromisoformat(r["kickoff"])
    print(f"sample matches: {len(sample_mids)}", flush=True)

    # ---- historical team-match xG pairs (shotmap aggregate) + goals ----
    cur.execute("""SELECT match_id, team_id, SUM(COALESCE(xg,0)) AS xg_sum, COUNT(*) n
                   FROM match_shotmap GROUP BY match_id, team_id""")
    xg_pair = defaultdict(dict)  # mid -> {team_id: xg_for}
    for mid, tid, xg, n in cur.fetchall():
        xg_pair[int(mid)][int(tid)] = (float(xg), int(n))
    print(f"shotmap team-xG matches: {len(xg_pair)}", flush=True)

    cur.execute("""SELECT match_id, home_team_id, away_team_id, home_score, away_score,
                          match_date FROM matches WHERE status='finished'
                          AND home_score IS NOT NULL""")
    hist = []
    for mid, h, a, hs, as_, d in cur.fetchall():
        d = d if isinstance(d, datetime) else datetime.fromisoformat(str(d))
        hist.append({"mid": int(mid), "home": int(h), "away": int(a),
                      "hs": int(hs), "as": int(as_), "date": d})
    hist.sort(key=lambda x: x["date"])
    print(f"finished matches: {len(hist)}", flush=True)

    # ---- sample matches also need: bet365 T-6h implied prob + margin data ----
    sample_ko = {int(r["match_id"]): r for r in sample}
    bet365_q = {}
    B = 400
    for i in range(0, len(sample_mids), B):
        q = ",".join(map(str, sample_mids[i:i + B]))
        cur.execute(f"""SELECT p.match_id, p.bookmaker, p.ts, p.odds
                        FROM afb_odds_history_points p
                        WHERE p.match_id IN ({q})
                          AND p.market='AH' AND p.selection='home' AND p.line='-0.25'
                          AND p.bookmaker='book_16'""")
        for mid_s, book, ts, odds in cur.fetchall():
            mid = int(str(mid_s))
            ko = ko_of.get(mid)
            if ko is None:
                continue
            ts_dt = ts if isinstance(ts, datetime) else datetime.fromisoformat(str(ts))
            if ts_dt > ko - timedelta(hours=6):
                continue
            prev = bet365_q.get(mid)
            if prev is None or ts_dt > prev[0]:
                bet365_q[mid] = (ts_dt, float(odds))
    print(f"bet365 T-6h quotes: {len(bet365_q)}", flush=True)

    # ---- rolling lambda_goals (actual, exponential decay) per team ----
    HALF_LIFE_D = math.log(2) / XI_PER_DAY

    def team_lams(hist_rows, asof):
        """exp-decay weighted rolling mean of goals for/against per team, as-of date."""
        acc = defaultdict(lambda: [0.0, 0.0, 0.0])  # weight, gf, ga
        for r in hist_rows:
            if r["date"] >= asof:
                continue
            w = math.exp(-XI_PER_DAY * (asof - r["date"]).days)
            for tid, gf, ga in ((r["home"], r["hs"], r["as"]),
                                 (r["away"], r["as"], r["hs"])):
                a = acc[tid]
                a[0] += w; a[1] += gf * w; a[2] += ga * w
        out = {}
        for tid, (w, gf, ga) in acc.items():
            if w > 0:
                out[tid] = (gf / w, ga / w)
        return out

    # ---- DC fit on xG pairs with exp-decay weights (walk-forward) ----
    teams = set()
    for r in hist:
        teams.add(r["home"]); teams.add(r["away"])
    team_list = sorted(teams)
    t_idx = {t: i for i, t in enumerate(team_list)}
    n_teams = len(team_list)

    # historical xG pairs (only matches with both teams' shotmap xG)
    xg_hist = []
    for r in hist:
        d = xg_pair.get(r["mid"], {})
        hx = d.get(r["home"], (None, 0))[0]
        ax = d.get(r["away"], (None, 0))[0]
        if hx is None or ax is None:
            continue
        xg_hist.append({"home": r["home"], "away": r["away"],
                         "xh": hx, "xa": ax, "date": r["date"],
                         "hs": r["hs"], "as": r["as"]})
    xg_hist.sort(key=lambda x: x["date"])
    print(f"xG pairs for DC fit: {len(xg_hist)}", flush=True)

    def nll(params, rows, asof):
        # params: [gamma, rho, attack_1..n-1, defense_1..n-1] (team 0 = reference)
        gamma, rho = params[0], params[1]
        att = {team_list[0]: 1.0}
        dfn = {team_list[0]: 1.0}
        for i, t in enumerate(team_list[1:]):
            att[t] = math.exp(params[2 + i])
            dfn[t] = math.exp(params[2 + n_teams - 1 + i])
        nll_total = 0.0
        for r in rows:
            if r["date"] >= asof:
                continue
            w = math.exp(-XI_PER_DAY * (asof - r["date"]).days)
            lh = max(0.02, att[r["home"]] * dfn[r["away"]] * gamma)
            la = max(0.02, att[r["away"]] * dfn[r["home"]])
            # fractional Poisson NLL on xG (gamma for non-integer)
            def frac_pois(x, lam):
                if x <= 0:
                    return math.exp(-lam)
                return math.exp(-lam + x * math.log(lam) - math.lgamma(x + 1))
            llh = frac_pois(r["xh"], lh)
            lla = frac_pois(r["xa"], la)
            # tau on rounded actual score
            t = tau_corr(min(r["hs"], 8), min(r["as"], 8), lh, la, rho)
            nll_total -= w * (math.log(max(llh * lla * t, 1e-12)))
        return nll_total

    # walk-forward: refit every 7 days, warm start
    refits = {}  # date -> params
    x0 = np.zeros(2 + 2 * (n_teams - 1))
    x0[0] = 0.25   # gamma log-ish init (home adv ~1.3)
    cur_date = min(r["date"] for r in xg_hist)
    end_date = max(r["date"] for r in xg_hist)
    n_fits = 0
    while cur_date <= end_date:
        rows_upto = [r for r in xg_hist if r["date"] < cur_date]
        if len(rows_upto) >= 200:
            res = minimize(nll, x0, args=(rows_upto, cur_date), method="L-BFGS-B",
                            options={"maxiter": 200})
            x0 = res.x  # warm start
            refits[cur_date] = res.x.copy()
            n_fits += 1
        cur_date += timedelta(days=REFIT_EVERY_DAYS)
    print(f"DC walk-forward refits: {n_fits}", flush=True)
    refit_dates = sorted(refits)

    def params_asof(ko):
        cand = [d for d in refit_dates if d < ko]
        return refits[cand[-1]] if cand else None

    def dc_probs(params, home, away):
        gamma, rho = params[0], params[1]
        att = {team_list[0]: 1.0}
        dfn = {team_list[0]: 1.0}
        for i, t in enumerate(team_list[1:]):
            att[t] = math.exp(params[2 + i])
            dfn[t] = math.exp(params[2 + n_teams - 1 + i])
        lh = max(0.02, att[home] * dfn[away] * gamma)
        la = max(0.02, att[away] * dfn[home])
        return margin_probs(lh, la, rho)

    # ---- rolling lambda_goals per team (exp decay), refit weekly too ----
    lam_goals_refits = {}
    cur_date = min(r["date"] for r in hist)
    while cur_date <= end_date:
        lam_goals_refits[cur_date] = team_lams(hist, cur_date)
        cur_date += timedelta(days=REFIT_EVERY_DAYS)
    lam_dates = sorted(lam_goals_refits)

    def lams_asof(ko):
        cand = [d for d in lam_dates if d < ko]
        return lam_goals_refits[cand[-1]] if cand else {}

    # ---- features per sample match ----
    n_feat = 0
    n_no_dc = 0
    with open(OUT, "w") as fo:
        for r in sample:
            mid = int(r["match_id"])
            ko = ko_of[mid]
            rec = {"match_id": r["match_id"], "book": r["book"], "kickoff": r["kickoff"]}
            pm = params_asof(ko)
            hm_team = None
            # home/away team ids for this match
            hrow = next((h for h in hist if h["mid"] == mid), None)
            if pm is not None and hrow is not None:
                dc, pois = dc_probs(pm, hrow["home"], hrow["away"])
                p_dc_win = sum(v for m, v in dc.items() if m >= 1)
                p_dc_draw = dc.get(0, 0.0)
                p_pois_win = sum(v for m, v in pois.items() if m >= 1)
                p_pois_draw = pois.get(0, 0.0)
                rec["dP_DC_draw"] = p_dc_draw - p_pois_draw
                rec["dP_DC_m1"] = (dc.get(1, 0.0) - pois.get(1, 0.0))
                rec["dc_pwin_minus_market"] = None
                if mid in bet365_q:
                    o365 = bet365_q[mid][1]
                    imp = 1.0 / o365
                    rec["dc_pwin_minus_market"] = p_dc_win - imp
                rec["dc_pdraw"] = p_dc_draw
                n_feat += 1
            else:
                n_no_dc += 1
            lams = lams_asof(ko)
            if hrow is not None and hrow["home"] in lams and hrow["away"] in lams:
                lg_h, lg_a = lams[hrow["home"]]
                # xG lambdas from the DC params at the same as-of
                if pm is not None:
                    gamma, rho = pm[0], pm[1]
                    att = {team_list[0]: 1.0}
                    dfn = {team_list[0]: 1.0}
                    for i, t in enumerate(team_list[1:]):
                        att[t] = math.exp(pm[2 + i])
                        dfn[t] = math.exp(pm[2 + n_teams - 1 + i])
                    lx_h = att[hrow["home"]] * dfn[hrow["away"]] * gamma
                    lx_a = att[hrow["away"]] * dfn[hrow["home"]]
                    rec["lam_div_home"] = lg_h - lx_h
                    rec["lam_div_away"] = lg_a - lx_a
            fo.write(json.dumps(rec, ensure_ascii=False) + "\n")
    print(f"DC features written: {len(sample)} rows ({n_feat} with full DC, {n_no_dc} without)", flush=True)
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
