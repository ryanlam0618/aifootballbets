#!/usr/bin/env python3
"""Step 5 (ah-ab-combo-001): A×B backtest — EV>0 flat-100 bets, test window only.

Betting rule: for each test (match,book) row, use the T-6h actual -0.25 home
quote (P_odds) and the combined A×B outcome distribution P(k) =
[P(win), P(half_loss), P(full_loss)]:

  EV per unit = P(win)*(O-1) + P(half)*(-0.5) + P(loss)*(-1)

Bet flat 100 whenever EV > 0. Actual P/L per bet: +100*(O-1) win / -50 half
/ -100 full loss (home -0.25 rules). Splits: bet365 (book_16) / BIA sharp
(book_575) / others. Also runs an A2-direct EV variant for context: A2 gives
P(win) only; P(half)/P(loss) split via B's neutral-conditioned ratios applied
to (1 - P(win)) — documented as an approximation.

Limitations (per plan): test nonzero-movement rows are sparse (128 follow +
374 fade); quotes are last-quote<=T snapshots with no execution layer; no
claim of positive ROI.

Output: ml_v0/ab_backtest.json
Run: python3 ml_v0/backtest_ab.py
"""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
IN_PROBS = HERE / "ah_model_a_test_probs.jsonl"
IN_COMBINE = HERE / "ab_combine.json"
OUT = HERE / "ab_backtest.json"

STAKE = 100.0
BOOK_GROUPS = {"bet365": {"book_16"}, "BIA(sharp)": {"book_575"}}
# everything else -> "others"


def main() -> int:
    comb = json.load(open(IN_COMBINE))
    # combined P(k) per row is recomputable from saved A probs + B table
    B = json.load(open(HERE / "ah_model_b.json"))
    table = B["P_B_k_given_s"]
    CLASSES_S = ["follow_home", "neutral", "fade_home"]

    rows = [json.loads(l) for l in open(IN_PROBS) if l.strip()]
    # attach combined P(k): recompute from saved P_A(s)? ab_combine didn't save
    # per-row P(k); recompute here from the probs file + B table (deterministic)
    for r in rows:
        P_A = [r["P_follow"], r["P_neutral"], r["P_fade"]]
        pk = [sum(P_A[i] * table[s][k] for i, s in enumerate(CLASSES_S))
              for k in ("win", "half_loss", "full_loss")]
        r["P_win"], r["P_half"], r["P_loss"] = pk

    def ev_of(r):
        O = r["P_odds"]
        return r["P_win"] * (O - 1) + r["P_half"] * (-0.5) + r["P_loss"] * (-1.0)

    def group_of(book):
        for g, keys in BOOK_GROUPS.items():
            if book in keys:
                return g
        return "others"

    def run(filt=None, label=""):
        bets = []
        for r in rows:
            if filt and not filt(r):
                continue
            ev = ev_of(r)
            if ev > 0:
                O = r["P_odds"]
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
        pnl = sum(b["pl"] for b in bets)
        return {"label": label, "n_bets": len(bets), "staked": round(staked, 2),
                 "pnl": round(pnl, 2),
                 "roi": round(pnl / staked, 4) if staked else None,
                 "wins": sum(1 for b in bets if b["settlement"] == "win"),
                 "by_book": dict(defaultdict(int, {b: sum(1 for x in bets if x["book"] == b)
                                                    for b in {x["book"] for x in bets}}))}

    overall = run(label="A×B combined, all books")
    by_group = {}
    for g in ("bet365", "BIA(sharp)", "others"):
        by_group[g] = run(filt=lambda r, g=g: group_of(r["book"]) == g, label=f"A×B {g}")

    # A2-direct EV variant (approximate split via B neutral ratios)
    nn = table["neutral"]
    ratio_half = nn["half_loss"] / (nn["half_loss"] + nn["full_loss"])
    a2_rows = []
    for r in rows:
        pw = 1 - r["P_neutral"] if False else None  # placeholder replaced below
    # A2 direct P(win): refit quickly via the same approach as combine (card)
    M2 = json.load(open(HERE / "ah2_model.json"))
    import numpy as np
    ds = {}
    for l in open(HERE / "ah_ab_dataset.jsonl"):
        if l.strip():
            r = json.loads(l)
            if r["window"] == "test":
                ds[(r["match_id"], r["book"])] = r
    mu = np.array(M2["scaler"]["mean"]); sd = np.array(M2["scaler"]["std"]); sd[sd == 0] = 1
    w = np.array(M2["weights"]["coef"]); b = float(M2["weights"]["intercept"])
    med = M2["medians_train_impute"]
    feats = M2["features"]

    def p_win_a2(r):
        d = ds[(r["match_id"], r["book"])]
        v = {"P_odds": r["P_odds"], "C_odds": r["C_odds"]}
        for c in ("home_xg_for", "home_xg_against", "away_xg_for", "away_xg_against"):
            x = d.get(c)
            v[c] = float(x) if x is not None else float(med[c])
        v["has_xg_home"] = float(d["has_xg_home"]); v["has_xg_away"] = float(d["has_xg_away"])
        z = (np.array([v[f] for f in feats]) - mu) / sd @ w + b
        return float(1.0 / (1.0 + np.exp(-min(max(z, -35), 35))))

    def run_a2(filt=None, label=""):
        bets = []
        for r in rows:
            if filt and not filt(r):
                continue
            O = r["P_odds"]
            pw = p_win_a2(r)
            ph = (1 - pw) * ratio_half
            pl_ = (1 - pw) * (1 - ratio_half)
            ev = pw * (O - 1) + ph * (-0.5) + pl_ * (-1.0)
            if ev > 0:
                if r["settlement"] == "win":
                    pl = STAKE * (O - 1)
                elif r["settlement"] == "half_loss":
                    pl = -STAKE * 0.5
                else:
                    pl = -STAKE
                bets.append({"match_id": r["match_id"], "book": r["book"], "pl": pl,
                              "odds": O, "ev": round(ev, 4)})
        staked = STAKE * len(bets)
        pnl = sum(x["pl"] for x in bets)
        return {"label": label, "n_bets": len(bets), "staked": round(staked, 2),
                 "pnl": round(pnl, 2),
                 "roi": round(pnl / staked, 4) if staked else None}

    a2_overall = run_a2(label="A2-direct EV (approx split), all books")
    a2_by_group = {g: run_a2(filt=lambda r, g=g: group_of(r["book"]) == g, label=f"A2 {g}")
                   for g in ("bet365", "BIA(sharp)", "others")}

    out = {
        "schema_version": "1.0",
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "rule": "EV>0 flat 100, home -0.25 at T-6h quote (P_odds), test window only",
        "n_test_rows": len(rows),
        "combined_AxB": {"overall": overall, "by_group": by_group},
        "A2_direct_approx": {"overall": a2_overall, "by_group": a2_by_group},
        "limitations": [
            "test 非零變動得 128(follow)+374(fade) 場 — EV>0 訊號極稀疏",
            "快照語義 last-quote<=T（T-6h 報價），無執行層、無滑價/手續費",
            "A2-direct 嘅 P(half)/P(loss) 係用 B neutral 比例近似拆分 — 非精確",
            "唔承諾正 ROI；樣本內結果唔代表未來"
        ],
    }
    with open(OUT, "w") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print(json.dumps({"combined_overall": overall,
                       "combined_by_group": {g: v for g, v in by_group.items()},
                       "a2_overall": a2_overall}, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
