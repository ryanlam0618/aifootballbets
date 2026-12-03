#!/usr/bin/env python3
"""Execution-layer simulation for CatBoost G2 (20261204-ah-execution-sim-001,
Kris 03:05 approved "再挖").

Question: with realistic execution frictions, does the CatBoost G2 signal
(LL 0.6306, flat-EV backtest -1.47%) have any positive-ROI space?

Layers (combinatorial, all reported honestly — no cherry-picking):
  1. bet rules:  EV threshold {0,2,4,6,8}% on executable terms
                 + optional filter: exclude bets with P(half_loss) > 0.25
                 + optional min odds >= 1.5
  2. slippage:   bet price = T-6h quote * (1 - slip), slip {0,1,2}%
  3. commission: winnings taxed {0,2.5,5}% (losses untaxed)
  4. staking:    flat 100 vs fractional Kelly 1/8, 1/4 (bankroll 10,000,
                 sequential by kickoff)
  5. books:      all / bet365 / BIA(sharp) / others

EV per unit on executable terms:
  P(win)*((O_slip-1)*(1-comm)) + P(half)*(-0.5) + P(loss)*(-1)
P(half)/P(loss) split via B-table neutral ratios (documented approximation,
same as prior backtests). Kelly f* per bet:
  b = (O_slip-1)*(1-comm); f* = (p*b - (1-p))/b, capped 5% bankroll,
  scaled by 1/8 or 1/4.

Honesty: best-of-N gets a Bonferroni-style caveat; breakeven (EV threshold,
slippage) recorded; if ALL combos negative -> "執行層現實下無利可圖".

Output: ml_v0/execution_sim_report.json
Run: python3 ml_v0/build_execution_sim.py
"""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timezone
from itertools import product
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
IN = HERE / "ah_ab_dataset.jsonl"
M2 = json.load(open(HERE / "ah2_model.json"))
CB_PARAMS = {"iterations": 500, "depth": 4, "l2_leaf_reg": 10.0}
SEED = 20261125
THREADS = 4
BANKROLL0 = 10000.0

EV_THRESHOLDS = [0.0, 0.02, 0.04, 0.06, 0.08]
SLIPS = [0.0, 0.01, 0.02]
COMMS = [0.0, 0.025, 0.05]
STAKES = ["flat100", "kelly_1_8", "kelly_1_4"]

FEATS = ["P_odds", "C_odds", "home_xg_for", "home_xg_against",
         "away_xg_for", "away_xg_against", "book", "movement"]
CAT_IDX = [FEATS.index("book")]


def main() -> int:
    from catboost import CatBoostClassifier, Pool

    rows = {"train": [], "val": [], "test": []}
    with open(IN) as f:
        for line in f:
            if not line.strip():
                continue
            r = json.loads(line)
            if r["window"] == "outside":
                continue
            r["movement_cont"] = float(r["movement"])
            rows[r["window"]].append(r)

    def pool(rs):
        X = np.array([[rr.get(f, np.nan) if f != "book" else rr["book"] for f in FEATS]
                      for rr in rs], dtype=object)
        y = np.array([1 if rr["settlement"] == "win" else 0 for rr in rs], dtype=np.int32)
        return Pool(X, label=y, cat_features=CAT_IDX, feature_names=FEATS)

    p = dict(CB_PARAMS)
    p.update({"loss_function": "Logloss", "random_seed": SEED, "verbose": False,
              "thread_count": THREADS, "allow_writing_files": False})
    m = CatBoostClassifier(**p)
    m.fit(pool(rows["train"] + rows["val"]))
    test = rows["test"]
    pw = m.predict_proba(pool(test))[:, 1]

    B = json.load(open(HERE / "ah_model_b.json"))
    nn = B["P_B_k_given_s"]["neutral"]
    ratio_half = nn["half_loss"] / (nn["half_loss"] + nn["full_loss"])

    # per-row executable data
    recs = []
    for r, pwin in zip(test, pw):
        ph = (1 - pwin) * ratio_half
        pll = 1 - pwin - ph
        recs.append({"match_id": r["match_id"], "book": r["book"], "O": r["P_odds"],
                      "kickoff": r["kickoff"], "settlement": r["settlement"],
                      "p_win": float(pwin), "p_half": float(ph), "p_loss": float(pll)})
    recs.sort(key=lambda x: x["kickoff"])  # sequential bankroll evolution

    def group_of(book):
        if book == "book_16":
            return "bet365"
        if book == "book_575":
            return "BIA(sharp)"
        return "others"

    def simulate(slip, comm, ev_thr, stake_mode, book_filter,
                 excl_high_half=False, min_odds=None):
        bankroll = BANKROLL0
        staked_tot = 0.0
        pnl_tot = 0.0
        n_bets = 0
        for r in recs:
            if book_filter and group_of(r["book"]) != book_filter:
                continue
            if min_odds is not None and r["O"] < min_odds:
                continue
            if excl_high_half and r["p_half"] > 0.25:
                continue
            O_slip = r["O"] * (1 - slip)
            if O_slip <= 1.01:
                continue  # unbettable after slippage
            b_net = (O_slip - 1) * (1 - comm)
            ev = r["p_win"] * b_net - r["p_half"] * 0.5 - r["p_loss"]
            if ev <= ev_thr:
                continue
            # settle with actual executable terms
            if r["settlement"] == "win":
                ret_unit = b_net            # net return per unit staked
            elif r["settlement"] == "half_loss":
                ret_unit = -0.5
            else:
                ret_unit = -1.0
            if stake_mode == "flat100":
                stake = min(100.0, bankroll)
            else:
                frac = {"kelly_1_8": 1 / 8, "kelly_1_4": 1 / 4}[stake_mode]
                f = (r["p_win"] * b_net - (1 - r["p_win"])) / b_net
                f = max(0.0, f) * frac
                stake = min(bankroll * f, bankroll * 0.05, bankroll)
                if stake < 1:
                    continue
            if bankroll <= 0:
                break
            pnl = stake * ret_unit
            bankroll += pnl
            staked_tot += stake
            pnl_tot += pnl
            n_bets += 1
        return {"n_bets": n_bets, "staked": round(staked_tot, 2),
                 "pnl": round(pnl_tot, 2),
                 "roi": round(pnl_tot / staked_tot, 4) if staked_tot else None,
                 "final_bankroll": round(bankroll, 2)}

    combos = []
    for slip, comm, ev_thr, stake_mode, book_f, excl_half, min_odds in product(
            SLIPS, COMMS, EV_THRESHOLDS, STAKES,
            [None, "bet365", "BIA(sharp)", "others"],
            [False, True], [None, 1.5]):
        res = simulate(slip, comm, ev_thr, stake_mode, book_f, excl_half, min_odds)
        combos.append({
            "slippage": slip, "commission": comm, "ev_threshold": ev_thr,
            "staking": stake_mode,
            "book_filter": book_f or "all",
            "exclude_high_half": excl_half, "min_odds": min_odds,
            **res,
        })

    # summary layers (aggregate by one dimension at a time, baseline others)
    def layer_summary(dim):
        out = defaultdict(list)
        base = {"slippage": 0.0, "commission": 0.0, "ev_threshold": 0.0,
                 "staking": "flat100", "book_filter": "all",
                 "exclude_high_half": False, "min_odds": None}
        for c in combos:
            key = c[dim]
            if all(c[k] == base[k] for k in base if k != dim):
                out[str(key)].append(c)
        return {k: {"n_combos": len(v),
                     "roi_range": [min((x["roi"] or 0) for x in v),
                                   max((x["roi"] or 0) for x in v)],
                     "best": max(v, key=lambda x: x["roi"] or -9)}
                 for k, v in sorted(out.items())}

    positives = [c for c in combos if (c["roi"] or -9) > 0]
    best = max(combos, key=lambda c: c["roi"] or -9)

    report = {
        "schema_version": "1.0",
        "task_id": "20261204-ah-execution-sim-001",
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "model": f"CatBoost G2 refit (params {CB_PARAMS}, seed {SEED})",
        "n_test_rows": len(recs),
        "grid_size": len(combos),
        "layer_summaries": {
            "slippage": layer_summary("slippage"),
            "commission": layer_summary("commission"),
            "ev_threshold": layer_summary("ev_threshold"),
            "staking": layer_summary("staking"),
        },
        "n_positive_combos": len(positives),
        "best_combo": best,
        "bonferroni_note": f"best-of-{len(combos)} 組合掃描 — 最靚組合要乘 Bonferroni 心態解讀，唔可以當獨立顯著",
        "all_combos": combos,
    }

    # breakeven: for flat/all-books/no-excl/no-min-odds, find min EV threshold
    # that reaches ROI >= 0 at each slippage (commission 0)
    breakeven = {}
    for slip in SLIPS:
        rows_be = sorted([c for c in combos if c["slippage"] == slip
                           and c["commission"] == 0.0 and c["staking"] == "flat100"
                           and c["book_filter"] == "all" and not c["exclude_high_half"]
                           and c["min_odds"] is None],
                          key=lambda c: c["ev_threshold"])
        be = next((c["ev_threshold"] for c in rows_be if (c["roi"] or -9) >= 0), None)
        breakeven[f"slip_{slip}"] = {"breakeven_ev_threshold": be,
                                      "roi_at_8pct_thr": rows_be[-1]["roi"] if rows_be else None}
    report["breakeven_analysis"] = breakeven

    if not positives:
        report["verdict"] = ("執行層現實下無利可圖 — 全部 "
                              f"{len(combos)} 個組合 ROI 負值（best {best['roi']:.2%} @ "
                              f"EV>={best['ev_threshold']:.0%}, slip {best['slippage']:.0%}, "
                              f"comm {best['commission']:.1%}）— 乾淨結論")
    else:
        report["verdict"] = (f"{len(positives)}/{len(combos)} 組合正 ROI；best "
                              f"{best['roi']:.2%}（EV>={best['ev_threshold']:.0%}, slip "
                              f"{best['slippage']:.0%}, comm {best['commission']:.1%}, "
                              f"{best['staking']}, {best['book_filter']}）— best-of-N Bonferroni 心態解讀")

    with open(HERE / "execution_sim_report.json", "w") as f:
        json.dump(report, f, ensure_ascii=False, indent=1)
    print(json.dumps({"grid_size": len(combos), "n_positive": len(positives),
                       "best": {k: best[k] for k in ("roi", "ev_threshold", "slippage",
                                                      "commission", "staking", "book_filter",
                                                      "n_bets")},
                       "verdict": report["verdict"],
                       "breakeven": breakeven}, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
