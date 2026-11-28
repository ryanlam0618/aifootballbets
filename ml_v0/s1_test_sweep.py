#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""S1 test-side threshold sweep (post-hoc, clearly labeled): dev_best thresholds on 24-26."""
import json, sys, time
import numpy as np
import pandas as pd

PARQUET = "/root/.openclaw/workspace-coding/aifootballbets/ml_v0/dataset_1x2.parquet"
OUT = "/root/.openclaw/workspace/subagent_results/20261116-s1-test-sweep.json"
SELS = ("home", "draw", "away")

df = pd.read_parquet(PARQUET)
frames = []
for sel in SELS:
    f = df.rename(columns={f"cons_prob_{sel}": "cons_prob", f"dev_best_{sel}": "dev_best",
                           f"best_latest_{sel}": "best_latest"})[["match", "date", "split", "league", "outcome", "cons_prob", "dev_best", "best_latest"]].copy()
    f["sel"] = sel
    f["label"] = (f["outcome"] == sel).astype(int)
    frames.append(f)
d = pd.concat(frames, ignore_index=True)
d = d.sort_values("date").reset_index(drop=True)
te = d[d.split == "test"].reset_index(drop=True)

res = []
for thr in (0.005, 0.01, 0.015, 0.02, 0.025, 0.03, 0.04, 0.05, 0.08, 0.12):
    m = (te["dev_best"] >= thr) & (te["best_latest"] > 1.01)
    f = te[m]
    if len(f) == 0:
        continue
    pnl = float(np.where(f["label"] == 1, 100 * (f["best_latest"] - 1), -100).sum())
    roi = pnl / (len(f) * 100)
    wins = int(f["label"].sum())
    res.append({"thr": thr, "bets": len(f), "wins": wins,
                "win_rate": round(wins / len(f), 4), "roi": round(roi, 4),
                "final_flat_1w": round(10000 + pnl, 0)})
    print(f"thr={thr}: bets={len(f)} winrate={wins/len(f):.3f} roi={roi:+.4f} final={10000+pnl:.0f}")

# train 對照（同一 sweep）
tr = d[d.split == "train"].reset_index(drop=True)
res_tr = []
for thr in (0.005, 0.01, 0.02, 0.03, 0.05, 0.08):
    m = (tr["dev_best"] >= thr) & (tr["best_latest"] > 1.01)
    f = tr[m]
    if len(f) == 0:
        continue
    pnl = float(np.where(f["label"] == 1, 100 * (f["best_latest"] - 1), -100).sum())
    res_tr.append({"thr": thr, "bets": len(f), "roi": round(pnl / (len(f) * 100), 4)})

# 分年（thr=0.02 試金石）
m = (te["dev_best"] >= 0.02) & (te["best_latest"] > 1.01)
f = te[m].copy()
f["profit"] = np.where(f["label"] == 1, 100 * (f["best_latest"] - 1), -100)
by_year = f.groupby(f["date"].str[:4])["profit"].agg(["count", "sum"]).round(0).to_dict()

out = {"task": "20261116-s1-test-sweep", "test_sweep": res, "train_sweep": res_tr,
       "thr002_by_year": by_year}
with open(OUT, "w") as fh:
    json.dump(out, fh, ensure_ascii=False, indent=1)
print("ARTIFACT: " + OUT)
