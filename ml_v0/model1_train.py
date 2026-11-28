#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Model 1: CatBoost classifier on AH fade signals.
Train: signals < 2024-07-01 (val = last 20%). Backtest: 24-25 + 25-26 signals.
Rule: bet fade when P(win) - breakeven(1/entry) > thr. Flat 100. Pushes excluded via anti-join."""
import json, time
from collections import defaultdict
import numpy as np
import pandas as pd

BASE = "/root/.openclaw/workspace-coding/aifootballbets/ml_v0"
LOG = BASE + "/model1_train.log"
OUT = "/root/.openclaw/workspace/subagent_results/20261117-model1-backtest.json"
SPLIT = "2024-07-01"

def log(m):
    print(time.strftime("[%H:%M:%S] ") + str(m), flush=True)
    with open(LOG, "a") as f:
        f.write(time.strftime("[%H:%M:%S] ") + str(m) + "\n")

def main():
    rows = [json.loads(l) for l in open(BASE + "/model1_signals_m1.jsonl") if l.strip()]
    # anti-join: exclude pushes (they exist in model1 records but not in settled bets ckpt)
    settled = set()
    for l in open(BASE + "/ah_bets.jsonl"):
        if not l.strip():
            continue
        b = json.loads(l)
        if b["kind"] == "h2":
            settled.add((b["match"], b["line"], b["dropped"], b["date"], b["entry"]))
    d = pd.DataFrame(rows)
    d["key"] = d.apply(lambda r: (r["match"], r["line"], r["side"], r["date"], round(r["entry"], 3)), axis=1)
    d["settled"] = d["key"].isin(settled)
    d = d[d.settled].drop(columns=["key", "settled"]).reset_index(drop=True)
    log(f"after push-exclude: {len(d)} signals (from {len(rows)})")
    d = d.sort_values("date").reset_index(drop=True)

    tr = d[d.date < SPLIT].reset_index(drop=True)
    te = d[d.date >= SPLIT].reset_index(drop=True)
    tr_end = tr["date"].sort_values().iloc[int(len(tr) * 0.8)]
    val = tr[tr.date > tr_end].reset_index(drop=True)
    trn = tr[tr.date <= tr_end].reset_index(drop=True)
    log(f"train {len(trn)} / val {len(val)} / test {len(te)}")

    CATS = ["league", "line", "side"]
    FEATS = ["line_abs", "line_frac", "side", "ndrop", "books_dropped_side", "books_opp_side",
             "open_med_d", "la_med_d", "drop_odds", "drop_pct", "entry", "o_open_med",
             "o_move_pct", "league", "line"]
    y_trn, y_val, y_te = trn["win"].astype(int), val["win"].astype(int), te["win"].astype(int)

    import gc
    gc.collect()
    from catboost import CatBoostClassifier
    m = CatBoostClassifier(iterations=300, depth=5, learning_rate=0.08, loss_function="Logloss",
                           verbose=0, random_seed=42, cat_features=CATS, thread_count=2,
                           model_size_reg=0.5)
    m.fit(trn[FEATS], y_trn)
    gc.collect()
    pv = m.predict_proba(val[FEATS])[:, 1]
    pt = m.predict_proba(te[FEATS])[:, 1]
    from sklearn.metrics import log_loss
    log(f"val logloss={log_loss(y_val, pv):.4f} | test logloss={log_loss(y_te, pt):.4f}")
    log(f"test base fade winrate={y_te.mean():.4f} (breakeven varies by entry)")

    val = val.copy(); val["p"] = pv
    te = te.copy(); te["p"] = pt

    def bet_mask(f, thr):
        edge = f["p"] - 1 / f["entry"]
        return (edge > thr) & (f["entry"] > 1.01)

    def run(f, thr):
        f2 = f[bet_mask(f, thr)].copy()
        f2["profit"] = np.where(f2["win"] == 1, 100 * (f2["entry"] - 1), -100)
        return f2

    def summarize(f2, label):
        if len(f2) == 0:
            return {"strategy": label, "bets": 0}
        n = len(f2)
        wins = int(f2["win"].sum())
        pnl = float(f2["profit"].sum())
        by = f2.groupby(f2["date"].str[:4])["profit"].sum().round(0).to_dict()
        return {"strategy": label, "bets": n, "wins": wins, "win_rate": round(wins / n, 4),
                "roi": round(pnl / (n * 100), 4), "final_flat_1w": round(10000 + pnl, 0),
                "pnl_by_year": by}

    # tune on val
    best_thr, best_roi = 0.02, -999
    for thr in (0.0, 0.01, 0.02, 0.03, 0.05, 0.08):
        f2 = run(val, thr)
        if len(f2) < 200:
            continue
        roi = float(f2["profit"].sum()) / (len(f2) * 100)
        log(f"val thr={thr}: bets={len(f2)} roi={roi:.4f}")
        if roi > best_roi:
            best_roi, best_thr = roi, thr
    log(f"locked thr={best_thr} (val roi {best_roi:.4f})")

    # test backtest
    f_te = run(te, best_thr)
    res_model1 = summarize(f_te, f"Model1 thr={best_thr}")
    # baseline: unconditional fade on same test signals
    f_base = te.copy()
    f_base["profit"] = np.where(f_base["win"] == 1, 100 * (f_base["entry"] - 1), -100)
    res_base = summarize(f_base, "baseline: unconditional fade")
    # baseline by season
    log("Model1 TEST: " + json.dumps(res_model1))
    log("Baseline TEST: " + json.dumps(res_base))

    # per-side breakdown for model1
    for s in ("home", "away"):
        fs = f_te[f_te["side"] == s] if len(f_te) else f_te
        log(f"Model1 test side={s}: {summarize(fs, s)}")

    out = {"task": "20261117-model1-backtest", "generated_at": time.strftime("%F %T"),
           "train_signals": len(trn), "val_signals": len(val), "test_signals": len(te),
           "locked_thr": best_thr, "val_roi": round(best_roi, 4),
           "model1_test": res_model1, "baseline_test": res_base}
    with open(OUT, "w") as f:
        json.dump(out, f, ensure_ascii=False, indent=1, default=str)
    log("ARTIFACT: " + OUT)

if __name__ == "__main__":
    main()
