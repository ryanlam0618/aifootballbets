#!/usr/bin/env python3
"""League breakdown of the validated 286-bet bet365 EV>=8% combo
(20261208-ah-league-winrate-001, Kris 11:25).

Pure re-run of the validated control pipeline (fit <=2024-06-30, frozen
500/4/10 seed 20261125) + bet-level dump + league aggregation.
NO model/rule changes. Harness gate: control OOS2 must reproduce +8.51%/153
exactly before any output is written.

Outputs:
  ml_v0/oos_bets_league.jsonl   — one line per selected bet (OOS1+OOS2)
  ml_v0/league_winrate_report.json
Run: python3 ml_v0/build_league_winrate.py
"""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
IN = HERE / "ah_ab_dataset.jsonl"
BETS_OUT = HERE / "oos_bets_league.jsonl"
OUT = HERE / "league_winrate_report.json"

SEED = 20261125
THREADS = 4
PARAMS = {"iterations": 500, "depth": 4, "l2_leaf_reg": 10.0, "loss_function": "Logloss",
          "random_seed": SEED, "verbose": False, "thread_count": THREADS}
FEATS = ["P_odds", "C_odds", "home_xg_for", "home_xg_against",
         "away_xg_for", "away_xg_against", "book", "movement"]
COMBO = dict(slip=0.0, comm=0.0, ev_thr=0.08, stake_mode="flat100",
             book_f="bet365", excl_half=True, min_odds=1.5)
PUBLISHED = {"oos2_roi": 0.0851, "oos2_n": 153}
UNRELIABLE_N = 15


def ratio_half_of(fit):
    nn = [r for r in fit if r["movement_label"] == "neutral"]
    hw = sum(1 for r in nn if r["settlement"] == "half_loss")
    fl = sum(1 for r in nn if r["settlement"] == "full_loss")
    return hw / (hw + fl) if (hw + fl) else 0.5


def group_of(book):
    if book == "book_16":
        return "bet365"
    return "other"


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
    bankroll = 10000.0
    staked = pnl = 0.0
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
        stake = min(100.0, bankroll)
        pnl += stake * ret
        staked += stake
        bankroll += stake * ret
        sel.append({"match_id": r["match_id"], "odds": r["O"], "settlement": r["settlement"],
                    "pnl_flat100": round(stake * ret, 2), "p_win": r["p_win"],
                    "p_half": r["p_half"], "kickoff": r["kickoff"]})
    return {"n_bets": len(sel), "staked": round(staked, 2), "pnl": round(pnl, 2),
            "roi": round(pnl / staked, 4) if staked else None, "selected": sel}


def league_map(match_ids):
    sys.path.insert(0, "/root/.openclaw/workspace-coding/aifootballbets")
    from afbdb.connection import afb_mysql_connect
    conn = afb_mysql_connect(ensure_schema=False)
    cur = conn.cursor()
    out = {}
    ids = sorted(match_ids)
    for i in range(0, len(ids), 1000):
        q = ",".join(map(str, ids[i:i + 1000]))
        cur.execute(f"""SELECT m.match_id, c.name FROM matches m
                        JOIN competitions c ON m.competition_id = c.competition_id
                        WHERE m.match_id IN ({q})""")
        for mid, name in cur.fetchall():
            out[str(mid)] = name
    return out


def agg(bets, lm):
    g = defaultdict(lambda: {"n": 0, "win": 0, "half": 0, "loss": 0, "pnl": 0.0})
    for b in bets:
        k = lm.get(b["match_id"], "UNKNOWN")
        d = g[k]
        d["n"] += 1
        d["pnl"] += b["pnl_flat100"]
        if b["settlement"] == "win":
            d["win"] += 1
        elif b["settlement"] == "half_loss":
            d["half"] += 1
        else:
            d["loss"] += 1
    rows = []
    for k, d in g.items():
        rows.append({"league": k, "n": d["n"],
                     "win_rate": round(d["win"] / d["n"], 4),
                     "half_rate": round(d["half"] / d["n"], 4),
                     "loss_rate": round(d["loss"] / d["n"], 4),
                     "roi": round(d["pnl"] / (d["n"] * 100.0), 4),
                     "total_pnl_flat100": round(d["pnl"], 2),
                     "reliable": d["n"] >= UNRELIABLE_N})
    rows.sort(key=lambda x: -x["n"])
    return rows


def baseline_by_league(rows_season, lm):
    """all bet365 rows in season (no EV filter): cover-rate baseline per league"""
    g = defaultdict(lambda: {"n": 0, "win": 0, "half": 0, "loss": 0})
    for r in rows_season:
        if group_of(r["book"]) != "bet365":
            continue
        k = lm.get(r["match_id"], "UNKNOWN")
        d = g[k]
        d["n"] += 1
        if r["settlement"] == "win":
            d["win"] += 1
        elif r["settlement"] == "half_loss":
            d["half"] += 1
        else:
            d["loss"] += 1
    out = {}
    for k, d in g.items():
        out[k] = {"n": d["n"], "win_rate": round(d["win"] / d["n"], 4),
                  "half_rate": round(d["half"] / d["n"], 4),
                  "loss_rate": round(d["loss"] / d["n"], 4),
                  "reliable": d["n"] >= UNRELIABLE_N}
    return out


def main() -> int:
    from catboost import CatBoostClassifier

    rows = []
    with open(IN) as f:
        for line in f:
            if line.strip():
                rows.append(json.loads(line))
    oos1 = [r for r in rows if "2024-07-01" <= r["date"] <= "2025-06-30"]
    oos2 = [r for r in rows if "2025-07-01" <= r["date"] <= "2026-06-30"]
    fit = [r for r in rows if r["date"] <= "2024-06-30"]
    print(f"fit={len(fit)} oos1={len(oos1)} oos2={len(oos2)}", flush=True)

    rh = ratio_half_of(fit)
    m = CatBoostClassifier(**PARAMS)
    X = np.array([[r.get(f, np.nan) if f != "book" else r["book"] for f in FEATS]
                  for r in fit], dtype=object)
    y = np.array([1 if r["settlement"] == "win" else 0 for r in fit], dtype=np.int32)
    from catboost import Pool
    m.fit(Pool(X, label=y, cat_features=[FEATS.index("book")], feature_names=FEATS))

    def pool_of(rs):
        Xs = np.array([[r.get(f, np.nan) if f != "book" else r["book"] for f in FEATS]
                       for r in rs], dtype=object)
        return Pool(Xs, cat_features=[FEATS.index("book")], feature_names=FEATS)

    recs1 = attach(oos1, m.predict_proba(pool_of(oos1))[:, 1], rh)
    recs2 = attach(oos2, m.predict_proba(pool_of(oos2))[:, 1], rh)
    sim1 = simulate(recs1, **COMBO)
    sim2 = simulate(recs2, **COMBO)
    print(f"oos1: n={sim1['n_bets']} roi={sim1['roi']}", flush=True)
    print(f"oos2: n={sim2['n_bets']} roi={sim2['roi']}", flush=True)

    # harness gate
    gate = (sim2["n_bets"] == PUBLISHED["oos2_n"]
            and abs(sim2["roi"] - PUBLISHED["oos2_roi"]) < 5e-4)
    if not gate:
        print(f"HARNESS GATE FAILED: oos2 {sim2['n_bets']}/{sim2['roi']} != "
              f"{PUBLISHED['oos2_n']}/{PUBLISHED['oos2_roi']} — no output written", flush=True)
        return 1
    print("harness gate passed (+8.51%/153 exact)", flush=True)

    # league map covers ALL bet365 rows in OOS seasons (for baseline) + selected bets
    all_ids = ({r["match_id"] for r in oos1 + oos2 if group_of(r["book"]) == "bet365"}
               | {b["match_id"] for b in sim1["selected"] + sim2["selected"]})
    lm = league_map(all_ids)
    with open(BETS_OUT, "w") as fo:
        for season, bets in (("oos1_2425", sim1["selected"]), ("oos2_2526", sim2["selected"])):
            for b in bets:
                b2 = dict(b)
                b2["season"] = season
                b2["league"] = lm.get(b["match_id"], "UNKNOWN")
                fo.write(json.dumps(b2, ensure_ascii=False) + "\n")
    print(f"bet dump: {len(sim1['selected']) + len(sim2['selected'])} bets -> {BETS_OUT}", flush=True)

    all_bets = sim1["selected"] + sim2["selected"]
    res = {
        "harness": {"oos2_n": sim2["n_bets"], "oos2_roi": sim2["roi"], "gate_passed": True},
        "overall": {"oos1": {"n": sim1["n_bets"], "roi": sim1["roi"], "pnl": sim1["pnl"]},
                    "oos2": {"n": sim2["n_bets"], "roi": sim2["roi"], "pnl": sim2["pnl"]},
                    "combined": {"n": len(all_bets),
                                 "roi": round((sim1["pnl"] + sim2["pnl"]) / (sim1["staked"] + sim2["staked"]), 4),
                                 "pnl": round(sim1["pnl"] + sim2["pnl"], 2)}},
        "by_league": {"oos1_2425": agg(sim1["selected"], lm),
                      "oos2_2526": agg(sim2["selected"], lm),
                      "combined": agg(all_bets, lm)},
        "baseline_all_bet365_no_ev_filter": {
            "oos1_2425": baseline_by_league(oos1, lm),
            "oos2_2526": baseline_by_league(oos2, lm)},
        "note": f"leagues with n<{UNRELIABLE_N} flagged unreliable; baseline = all bet365 -0.25 priced bets, no EV filter",
    }
    json.dump(res, open(OUT, "w"), indent=2, ensure_ascii=False)
    print(f"saved {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
