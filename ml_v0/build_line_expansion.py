#!/usr/bin/env python3
"""Line expansion research (20261208-ah-line-expansion-001, Kris 12:07).

Per-line independent validation for home AH -0.5 / -0.75 / -1.0 (away side
already ruled out). Historical only.

Per line (pre-registered, independent trials — DSR=3 recorded):
  - universe: same 18,350 sample matches as the -0.25 line
  - bet365 (book_16) quotes: P = last <= ko-6h, C = last <= ko-1h
    (identical semantics to build_ah025_sample.py)
  - labels from true margin (matches.home_score - away_score, carried in the
    ab dataset 'margin' field):
      -0.5 : win margin>=1, loss margin<=0 (no half)
      -0.75: win margin>=2, half_win margin=1 (ret = b_net/2), loss margin<=0
      -1.0 : win margin>=2, push margin=1 (refund, excluded from counting), loss margin<=0
  - features: 8 base (this line's P/C, movement = C-P, xG*4, book, plus book cat)
  - CatBoost binary frozen 500/4/10 seed 20261125, fit <=2024-06-30
  - per-line B-table: ratio of margin==1 among non-full-win neutral-movement
    fit rows (drives p_half_win / p_push in EV, mirroring -0.25 ratio_half)
  - OOS1 (24/25): 2160-combo sweep, n>=30 stability filter, pick best
  - OOS2 (25/26): chosen combo single-shot; verdict ROI>=+5% AND bootstrap
    CI of ROI excludes 0
  - coverage audit first; <500 matches flagged but still run

Output: ml_v0/line_expansion_report.json
Run: python3 ml_v0/build_line_expansion.py
"""
from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timedelta
from itertools import product as iproduct
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
IN = HERE / "ah_ab_dataset.jsonl"
CACHE = HERE / "line_quotes_cache.json"
OUT = HERE / "line_expansion_report.json"

SEED = 20261125
N_BOOT = 10000
CHUNK = 250
THREADS = 4
PARAMS = {"iterations": 500, "depth": 4, "l2_leaf_reg": 10.0, "loss_function": "Logloss",
          "random_seed": SEED, "verbose": False, "thread_count": THREADS}
FEATS = ["P_odds", "C_odds", "home_xg_for", "home_xg_against",
         "away_xg_for", "away_xg_against", "book", "movement"]
BANKROLL0 = 10000.0
UNRELIABLE_COVERAGE = 500
CONTROL = {"oos1": {"roi": 0.0641, "n": 133}, "oos2": {"roi": 0.0851, "n": 153}}

LINES = ["-0.5", "-0.75", "-1.0"]


def settlement_of(line, margin):
    if line == "-0.5":
        return "win" if margin >= 1 else "loss"
    if line == "-0.75":
        if margin >= 2:
            return "win"
        if margin == 1:
            return "half_win"
        return "loss"
    if line == "-1.0":
        if margin >= 2:
            return "win"
        if margin == 1:
            return "push"
        return "loss"
    raise ValueError(line)


def b_table_ratio(fit_rows, line):
    """among fit rows with neutral movement and margin<=win_margin-?:
    fraction of non-full-win rows that are the 'half' outcome"""
    nn = [r for r in fit_rows if abs(r["movement"]) <= 0.05]
    non = [r for r in nn if r["settlement"] != "win"]
    if line == "-0.75":
        half = sum(1 for r in non if r["settlement"] == "half_win")
    else:  # -1.0 push
        half = sum(1 for r in non if r["settlement"] == "push")
    return half / len(non) if non else 0.5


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


def ll_of(rows, pw):
    y = np.array([1 if r["settlement"] == "win" else 0 for r in rows], dtype=np.float64)
    pw = np.clip(pw, 1e-12, 1 - 1e-12)
    return float(-np.mean(y * np.log(pw) + (1 - y) * np.log(1 - pw)))


def ev_of(line, r):
    O = r["O"]
    b_net = O - 1.0
    p_w = r["p_win"]
    if line == "-0.5":
        return p_w * b_net - (1 - p_w)
    if line == "-0.75":
        p_hw = (1 - p_w) * r["ratio"]
        p_loss = (1 - p_w) - p_hw
        return p_w * b_net + p_hw * b_net / 2.0 - p_loss
    # -1.0
    p_push = (1 - p_w) * r["ratio"]
    p_loss = (1 - p_w) - p_push
    return p_w * b_net - p_loss


def attach(rows, pw, ratio, line):
    out = []
    for r, pwin in zip(rows, pw):
        out.append({"match_id": r["match_id"], "book": r["book"], "O": r["P_odds"],
                    "kickoff": r["kickoff"], "settlement": r["settlement"],
                    "p_win": float(pwin), "ratio": ratio})
    out.sort(key=lambda x: x["kickoff"])
    return out


def simulate(recs, slip, comm, ev_thr, stake_mode, book_f, excl_half, min_odds, line):
    bankroll = BANKROLL0
    staked = pnl = 0.0
    sel = []
    for r in recs:
        if book_f and r["book"] != book_f and book_f != "bet365":
            continue
        if book_f == "bet365" and r["book"] != "book_16":
            continue
        if min_odds is not None and r["O"] < min_odds:
            continue
        p_half = (1 - r["p_win"]) * r["ratio"]
        if excl_half and p_half > 0.25:
            continue
        O_slip = r["O"] * (1 - slip)
        if O_slip <= 1.01:
            continue
        b_net = (O_slip - 1) * (1 - comm)
        ev = ev_of(line, {**r, "O": O_slip, "ratio": r["ratio"]})
        if ev <= ev_thr:
            continue
        st = r["settlement"]
        if st == "push":
            continue  # refund, excluded from counting per spec
        if st == "win":
            ret = b_net
        elif st == "half_win":
            ret = b_net / 2.0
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
        sel.append(ret)
    return {"n_bets": len(sel), "staked": round(staked, 2), "pnl": round(pnl, 2),
            "roi": round(pnl / staked, 4) if staked else None,
            "final_bankroll": round(bankroll, 2), "returns": sel}


def roi_boot(returns, seed):
    r = np.array(returns, dtype=float)
    if len(r) == 0:
        return {"n": 0}
    rng = np.random.default_rng(seed)
    boots = np.empty(N_BOOT)
    done = 0
    while done < N_BOOT:
        k = min(CHUNK, N_BOOT - done)
        idx = rng.integers(0, len(r), size=(k, len(r)))
        boots[done:done + k] = r[idx].mean(axis=1)
        done += k
    return {"n": len(r), "roi": float(r.mean()),
            "ci_low": float(np.percentile(boots, 2.5)),
            "ci_high": float(np.percentile(boots, 97.5))}


def fetch_quotes(sample_mids, ko_of):
    """bet365 AH home quotes for the three lines; cached to disk"""
    if CACHE.exists():
        print(f"loading quote cache {CACHE}", flush=True)
        return json.load(open(CACHE))
    sys.path.insert(0, "/root/.openclaw/workspace-coding/aifootballbets")
    from afbdb.connection import afb_mysql_connect
    conn = afb_mysql_connect(ensure_schema=False)
    cur = conn.cursor()
    raw = {}
    t0 = time.time()
    for i in range(0, len(sample_mids), 400):
        q = ",".join(map(str, sample_mids[i:i + 400]))
        cur.execute(f"""SELECT match_id, line, ts, odds FROM afb_odds_history_points
                        WHERE match_id IN ({q}) AND market='AH' AND selection='home'
                          AND bookmaker='book_16' AND line IN ('-0.5','-0.75','-1.0')""")
        for mid_s, line, ts, odds in cur.fetchall():
            mid = str(mid_s)
            ko = ko_of[mid]
            ts_dt = ts if isinstance(ts, datetime) else datetime.fromisoformat(str(ts))
            raw.setdefault(mid, {}).setdefault(line, []).append(
                [ts_dt.isoformat(), float(odds)])
        if (i // 400) % 10 == 0:
            print(f"  quote fetch {i + 400}/{len(sample_mids)} ({time.time() - t0:.0f}s)",
                  flush=True)
    json.dump(raw, open(CACHE, "w"))
    print(f"quote cache written ({time.time() - t0:.0f}s)", flush=True)
    return raw


def build_rows_for_line(line, raw, sample_meta):
    W6, W1 = timedelta(hours=6), timedelta(hours=1)
    rows = []
    for r in sample_meta:
        mid = r["match_id"]
        ko = datetime.fromisoformat(r["kickoff"])
        pts = raw.get(mid, {}).get(line, [])
        p_odds = c_odds = None
        for ts_s, o in pts:
            ts = datetime.fromisoformat(ts_s)
            if ts <= ko - W6:
                p_odds = o
        for ts_s, o in pts:
            ts = datetime.fromisoformat(ts_s)
            if ts <= ko - W1:
                c_odds = o
        if p_odds is None or c_odds is None:
            continue
        margin = r["margin"]
        rows.append({
            "match_id": mid, "book": "book_16", "kickoff": r["kickoff"],
            "date": r["date"], "margin": margin,
            "P_odds": p_odds, "C_odds": c_odds, "movement": round(c_odds - p_odds, 4),
            "home_xg_for": r["home_xg_for"], "home_xg_against": r["home_xg_against"],
            "away_xg_for": r["away_xg_for"], "away_xg_against": r["away_xg_against"],
            "settlement": settlement_of(line, margin),
        })
    return rows


def main() -> int:
    sample_meta = []
    for l in open(IN):
        if not l.strip():
            continue
        r = json.loads(l)
        sample_meta.append({
            "match_id": str(r["match_id"]), "kickoff": r["kickoff"], "date": r["date"],
            "margin": r["margin"],
            "home_xg_for": r["home_xg_for"], "home_xg_against": r["home_xg_against"],
            "away_xg_for": r["away_xg_for"], "away_xg_against": r["away_xg_against"],
        })
    # dedupe by match (ab rows are per (match, book); xG feats identical per match)
    seen = {}
    for r in sample_meta:
        seen.setdefault(r["match_id"], r)
    sample_meta = sorted(seen.values(), key=lambda r: r["kickoff"])
    sample_mids = [r["match_id"] for r in sample_meta]
    ko_of = {r["match_id"]: r["kickoff"] for r in sample_meta}
    print(f"sample matches: {len(sample_meta)}", flush=True)

    raw = fetch_quotes(sample_mids, ko_of)

    from catboost import CatBoostClassifier
    res = {"lines": {}, "dsr_note": "3 independent line trials; DSR=3 recorded as caveat"}
    t0 = time.time()
    for li, line in enumerate(LINES):
        rows = build_rows_for_line(line, raw, sample_meta)
        cov = len(rows)
        fit = [r for r in rows if r["date"] <= "2024-06-30"]
        oos1 = [r for r in rows if "2024-07-01" <= r["date"] <= "2025-06-30"]
        oos2 = [r for r in rows if "2025-07-01" <= r["date"] <= "2026-06-30"]
        print(f"[{line}] coverage={cov} fit={len(fit)} oos1={len(oos1)} oos2={len(oos2)} "
              f"({time.time() - t0:.0f}s)", flush=True)
        line_res = {"coverage": cov, "coverage_flag": cov < UNRELIABLE_COVERAGE,
                    "fit": len(fit), "oos1_rows": len(oos1), "oos2_rows": len(oos2)}
        if cov < UNRELIABLE_COVERAGE:
            print(f"[{line}] WARNING: coverage < {UNRELIABLE_COVERAGE} — sample-limited", flush=True)
        if len(fit) < 200 or not oos1 or not oos2:
            line_res["verdict"] = "insufficient_data"
            res["lines"][line] = line_res
            continue

        ratio = b_table_ratio(fit, line)
        line_res["b_table_ratio"] = round(ratio, 4)
        m = CatBoostClassifier(**PARAMS)
        m.fit(pool_of(fit))
        p1 = m.predict_proba(pool_X(oos1))[:, 1]
        p2 = m.predict_proba(pool_X(oos2))[:, 1]
        line_res["ll_oos1"] = ll_of(oos1, p1)
        line_res["ll_oos2"] = ll_of(oos2, p2)
        print(f"[{line}] LL oos1={line_res['ll_oos1']:.4f} oos2={line_res['ll_oos2']:.4f}",
              flush=True)

        recs1 = attach(oos1, p1, ratio, line)
        recs2 = attach(oos2, p2, ratio, line)
        # OOS1 sweep (validation only)
        best = None
        for slip, comm, ev_thr, stake_mode, book_f, excl_half, min_odds in iproduct(
                [0.0, 0.01, 0.02], [0.0, 0.025, 0.05], [0.0, 0.02, 0.04, 0.06, 0.08],
                ["flat100", "kelly_1_8", "kelly_1_4"], [None, "bet365"],
                [False, True], [None, 1.5]):
            r = simulate(recs1, slip, comm, ev_thr, stake_mode, book_f,
                         excl_half, min_odds, line)
            r.pop("returns", None)
            r.update({"slip": slip, "comm": comm, "ev_thr": ev_thr,
                      "stake_mode": stake_mode, "book_f": book_f,
                      "exclude_high_half": excl_half, "min_odds": min_odds})
            if r["roi"] is not None and r["n_bets"] >= 30:
                if best is None or r["roi"] > best["roi"]:
                    best = r
        if best is None:
            line_res["verdict"] = "no_oos1_combo_with_n>=30"
            res["lines"][line] = line_res
            continue
        chosen = {k: best[k] for k in ("slip", "comm", "ev_thr", "stake_mode",
                                       "book_f", "exclude_high_half", "min_odds")}
        line_res["oos1_best"] = {"n_bets": best["n_bets"], "roi": best["roi"],
                                 "combo": chosen}
        print(f"[{line}] oos1 best roi={best['roi']} n={best['n_bets']}", flush=True)

        # OOS2 single shot with chosen combo
        sim2 = simulate(recs2, chosen["slip"], chosen["comm"], chosen["ev_thr"],
                        chosen["stake_mode"], chosen["book_f"],
                        chosen["exclude_high_half"], chosen["min_odds"], line)
        boot = roi_boot(sim2.pop("returns"), SEED + li)
        line_res["oos2"] = {**sim2, "roi_bootstrap": boot}
        print(f"[{line}] oos2: n={sim2['n_bets']} roi={sim2['roi']} "
              f"CI [{boot.get('ci_low', 0):.4f}, {boot.get('ci_high', 0):.4f}]", flush=True)

        roi = sim2["roi"]
        ci_ok = boot.get("n", 0) >= 30 and (boot["ci_low"] > 0)
        line_res["verdict"] = ("edge_candidate" if (roi is not None and roi >= 0.05 and ci_ok)
                               else "dead")
        print(f"[{line}] verdict: {line_res['verdict']}", flush=True)
        res["lines"][line] = line_res

    res["control_minus025"] = CONTROL
    json.dump(res, open(OUT, "w"), indent=2, ensure_ascii=False)
    print(f"saved {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
