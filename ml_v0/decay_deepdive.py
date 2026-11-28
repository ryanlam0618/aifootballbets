#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""2023 decay deep-dive + edge-survival map.
Questions: 1) 幾月斷崖 2) 邊啲聯賽/線型/side 嘅 edge 存活得最耐 3) 24-26 邊度仲有殘餘 edge。
Data: ah_bets.jsonl (H2 fade bets, 186k) + dataset_1x2.parquet (S1 consensus deviation rows)."""
import json, time
from collections import defaultdict
import pandas as pd

LOG = "/root/.openclaw/workspace-coding/aifootballbets/ml_v0/decay_deepdive.log"
OUT = "/root/.openclaw/workspace/subagent_results/20261117-edge-survival-map.json"
CKPT = "/root/.openclaw/workspace-coding/aifootballbets/ml_v0/ah_bets.jsonl"

def log(m):
    print(time.strftime("[%H:%M:%S] ") + str(m), flush=True)
    with open(LOG, "a") as f:
        f.write(time.strftime("[%H:%M:%S] ") + str(m) + "\n")

def half_year(d):
    y, m = d[:4], int(d[5:7])
    return f"{y}H{1 if m <= 6 else 2}"

def pnl_stats(rows):
    if not rows:
        return {"bets": 0, "pnl": 0.0}
    n = len(rows)
    pnl = sum(r["profit"] for r in rows)
    return {"bets": n, "pnl": round(pnl, 0), "roi": round(pnl / (n * 100), 4)}

def main():
    # 1. load AH H2 fade bets
    h2 = []
    with open(CKPT) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            b = json.loads(line)
            if b["kind"] == "h2":
                h2.append(b)
    log(f"AH H2 bets loaded: {len(h2)}")

    # 2. monthly pnl curve (pinpoint the cliff month)
    by_month = defaultdict(float)
    for b in h2:
        by_month[b["date"][:7]] += b["profit"]
    months = sorted(by_month)
    monthly = {m: round(v, 0) for m, v in by_month.items()}
    # rolling 3-month to smooth
    log(f"monthly pnl 2022-06..2024-06: " + json.dumps({m: monthly[m] for m in months if "2022-06" <= m <= "2024-06"}, ensure_ascii=False))

    # 3. per-league per-half-year: which leagues kept edge longest (fade edge)
    lg_hy = defaultdict(lambda: defaultdict(float))
    lg_ct = defaultdict(lambda: defaultdict(int))
    for b in h2:
        hy = half_year(b["date"])
        lg_hy[b["league"]][hy] += b["profit"]
        lg_ct[b["league"]][hy] += 1
    # edge survival = last half-year with cumulative positive pnl
    survival = {}
    for lg, hys in lg_hy.items():
        cum = 0.0
        last_pos_hy = None
        for hy in sorted(hys):
            cum += hys[hy]
            if cum > 0:
                last_pos_hy = hy
        total = sum(hys.values())
        survival[lg] = {"total_pnl": round(total, 0), "last_positive_hy": last_pos_hy,
                        "bets": sum(lg_ct[lg].values())}
    top_survivors = sorted(survival.items(), key=lambda x: (x[1]["last_positive_hy"] or "", x[1]["total_pnl"]), reverse=True)
    log("edge survival top10 (league, last cumulative-positive half-year):")
    for lg, s in top_survivors[:10]:
        log(f"  {lg}: last_pos={s['last_positive_hy']} total={s['total_pnl']} bets={s['bets']}")

    # 4. by line survival
    line_hy = defaultdict(lambda: defaultdict(float))
    for b in h2:
        line_hy[b["line"]][half_year(b["date"])] += b["profit"]
    line_survival = {}
    for L, hys in line_hy.items():
        cum = 0.0
        last_pos = None
        for hy in sorted(hys):
            cum += hys[hy]
            if cum > 0:
                last_pos = hy
        line_survival[L] = {"total": round(sum(hys.values()), 0), "last_pos": last_pos}
    log("line survival: " + json.dumps(line_survival))

    # 5. by dropped side
    side_hy = defaultdict(lambda: defaultdict(float))
    for b in h2:
        side_hy[b["dropped"]][half_year(b["date"])] += b["profit"]
    side_survival = {s: {hy: round(v, 0) for hy, v in sorted(hys.items())} for s, hys in side_hy.items()}
    log("side survival: " + json.dumps(side_survival))

    # 6. 1x2 S1 (consensus deviation) survival on same axis — from dataset parquet
    import numpy as np
    df = pd.read_parquet("/root/.openclaw/workspace-coding/aifootballbets/ml_v0/dataset_1x2.parquet")
    s1_rows = []
    for sel in ("home", "draw", "away"):
        f = df.rename(columns={f"cons_prob_{sel}": "cons_prob", f"dev_best_{sel}": "dev_best",
                               f"best_latest_{sel}": "best_latest"})[["match", "date", "league", "outcome", "cons_prob", "dev_best", "best_latest"]].copy()
        f["sel"] = sel
        f["label"] = (f["outcome"] == sel).astype(int)
        f["profit"] = np.where(f["label"] == 1, 100 * (f["best_latest"] - 1), -100)
        f["profit"] = f["profit"].round(2)
        s1_rows.append(f[f["dev_best"] >= 0.02])  # pre-registered-ish threshold
    s1 = pd.concat(s1_rows, ignore_index=True)
    s1_hy = s1.groupby(s1["date"].apply(half_year))["profit"].sum().round(0)
    s1_monthly = s1.groupby(s1["date"].str[:7])["profit"].sum().round(0)
    log(f"S1 (dev>=2%) half-year pnl: {s1_hy.to_dict()}")
    # S1 survival by league
    s1_lg = s1.groupby(["league", s1["date"].apply(half_year)])["profit"].sum().reset_index()
    s1_surv = {}
    for lg, g in s1_lg.groupby("league"):
        cum, last_pos = 0.0, None
        for _, r in g.sort_values("date").iterrows():
            cum += r["profit"]
            if cum > 0:
                last_pos = r["date"]
        s1_surv[lg] = {"last_pos": last_pos, "total": round(cum, 0), "bets": int(len(g[g.profit.notna()]))}
    top_s1 = sorted(s1_surv.items(), key=lambda x: x[1]["total"], reverse=True)
    log("S1 top8 leagues (total pnl): " + json.dumps([(k, v["total"], v["last_pos"]) for k, v in top_s1[:8]]))
    log(f"S1 24-26 survival: " + json.dumps({lg: v for lg, v in top_s1 if v["last_pos"] and v["last_pos"] >= "2024H2"}))

    out = {"task": "20261117-edge-survival-map", "generated_at": time.strftime("%F %T"),
           "ah_h2_monthly": monthly,
           "ah_h2_league_survival_top10": [(lg, s) for lg, s in top_survivors[:10]],
           "ah_h2_line_survival": line_survival,
           "ah_h2_side_survival": side_survival,
           "s1x2_halfyear_pnl": s1_hy.to_dict(),
           "s1x2_monthly": s1_monthly.to_dict(),
           "s1x2_league_top8": [(k, v) for k, v in top_s1[:8]],
           "s1x2_survivors_24H2plus": {lg: v for lg, v in top_s1 if v["last_pos"] and v["last_pos"] >= "2024H2"}}
    with open(OUT, "w") as f:
        json.dump(out, f, ensure_ascii=False, indent=1, default=str)
    log("ARTIFACT: " + OUT)

if __name__ == "__main__":
    main()
