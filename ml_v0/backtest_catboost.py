#!/usr/bin/env python3
"""CatBoost G2 backtest (20261203-ah-catboost-final-001) — conditional step.

Task rule: backtest ONLY if CatBoost LL improved (it did: G2 0.6306 < G1 0.6328
< A2 0.6425). Rule: EV>0 flat 100, T-6h actual -0.25 quote (P_odds), test
window, splits bet365 / BIA(sharp) / others.

P(win) from the CatBoost G2 model (refit deterministically with the val-chosen
params — iterations 500, depth 4, l2_leaf_reg 10). P(half)/P(loss) split
approximated via B-table neutral ratios (same documented approximation as the
A×B backtest). Actual P/L: +100*(O-1) win / -50 half / -100 full loss.

Output: ml_v0/catboost_backtest.json
Run: python3 ml_v0/backtest_catboost.py
"""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
IN = HERE / "ah_ab_dataset.jsonl"
PARAMS = {"iterations": 500, "depth": 4, "l2_leaf_reg": 10.0}
SEED = 20261125
STAKE = 100.0
THREADS = 4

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
        X = np.array([[r.get(f, np.nan) if f != "book" else r["book"] for f in FEATS]
                      for r in rs], dtype=object)
        y = np.array([1 if r["settlement"] == "win" else 0 for r in rs], dtype=np.int32)
        return Pool(X, label=y, cat_features=CAT_IDX, feature_names=FEATS)

    p = dict(PARAMS)
    p.update({"loss_function": "Logloss", "random_seed": SEED, "verbose": False,
              "thread_count": THREADS, "allow_writing_files": False})
    m = CatBoostClassifier(**p)
    m.fit(pool(rows["train"] + rows["val"]))
    pt = m.predict_proba(pool(rows["test"]))[:, 1]

    test = rows["test"]
    # B-table neutral ratios for the half/loss split (documented approximation)
    B = json.load(open(HERE / "ah_model_b.json"))
    nn = B["P_B_k_given_s"]["neutral"]
    ratio_half = nn["half_loss"] / (nn["half_loss"] + nn["full_loss"])

    def group_of(book):
        if book == "book_16":
            return "bet365"
        if book == "book_575":
            return "BIA(sharp)"
        return "others"

    def run(filt=None, label=""):
        bets = []
        for r, pw in zip(test, pt):
            if filt and not filt(r):
                continue
            O = r["P_odds"]
            ph = (1 - pw) * ratio_half
            pll = (1 - pw) * (1 - ratio_half)
            ev = pw * (O - 1) + ph * (-0.5) + pll * (-1.0)
            if ev > 0:
                if r["settlement"] == "win":
                    pl = STAKE * (O - 1)
                elif r["settlement"] == "half_loss":
                    pl = -STAKE * 0.5
                else:
                    pl = -STAKE
                bets.append({"match_id": r["match_id"], "book": r["book"],
                              "odds": O, "ev": round(ev, 4), "pl": pl,
                              "settlement": r["settlement"]})
        staked = STAKE * len(bets)
        pnl = sum(x["pl"] for x in bets)
        return {"label": label, "n_bets": len(bets), "staked": round(staked, 2),
                 "pnl": round(pnl, 2),
                 "roi": round(pnl / staked, 4) if staked else None,
                 "wins": sum(1 for x in bets if x["settlement"] == "win")}

    overall = run(label="CatBoost G2, all books")
    by_group = {g: run(filt=lambda r, g=g: group_of(r["book"]) == g, label=f"CatBoost G2 {g}")
                for g in ("bet365", "BIA(sharp)", "others")}

    out = {
        "schema_version": "1.0",
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "model": "CatBoost G2 (price+xG+book+movement), refit with val-chosen params",
        "rule": "EV>0 flat 100, T-6h quote, test window only",
        "split_approximation": "P(half)/P(loss) via B-table neutral ratios (documented approximation)",
        "overall": overall,
        "by_group": by_group,
        "limitations": [
            "無執行層/滑價/手續費/限注；快照語義 last-quote<=T-6h",
            "P(half)/P(loss) 拆分係近似",
            "唔承諾正 ROI；樣本內結果唔代表未來"
        ],
    }
    with open(HERE / "catboost_backtest.json", "w") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print(json.dumps({"overall": overall, "by_group": by_group}, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
