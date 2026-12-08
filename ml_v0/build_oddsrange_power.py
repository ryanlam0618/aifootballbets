#!/usr/bin/env python3
"""Odds-range x EV-threshold joint optimization with power-based selection
(20261206-ah-oddsrange-power-001, Kris 05:12 spec).

Pre-registered spec (locked before running):
  1. Model/probabilities: identical to oos_retrain — CatBoost G2 refit on
     rows with match_date <= 2024-06-30 (iterations 500 / depth 4 /
     l2_leaf_reg 10, seed 20261125), no feature changes, no param sweeps.
  2. Grid (swept on OOS1 = 24/25 ONLY):
     - odds buckets (execution price): 1.5-1.7 / 1.7-1.9 / 1.9-2.1 / 2.1-2.4 /
       2.4-3.0 / >=3.0 — bet365 version (exec = P_odds of book_16 rows) and
       anybook version (exec = best available price across books) each run
     - EV thresholds: 0.02 / 0.03 / 0.04 / 0.05 / 0.06 / 0.08 / 0.10 / 0.12
       (EV computed on the EXECUTION price — self-consistent per version)
     - per cell: n, ROI, power proxy EV(tau)*sqrt(N)/sigma(tau), CI
  3. Selection rule (LOCKED): among single buckets and up-to-2 ADJACENT
     buckets merged (11 bucket-sets, pre-written), max power proxy with
     n >= 80 = OOS1 choice; OOS2 one-bet-unchanged = primary verdict.
     exclude_high_half + slip 0 + comm 0 + flat 100 throughout.
  4. Control: current EV>=8% + min_odds 1.5 full-range combo rerun; OOS2 ROI
     and n compared directly with the new choice.
  5. Analysis: edge-by-odds-bucket curve; power curve vs EV threshold.
  6. Discipline: OOS2 untouched by any selection; bucket merge rule
     pre-written; all sweeps labeled OOS1-validation.

Output: ml_v0/oddsrange_power_report.json
Run: python3 ml_v0/build_oddsrange_power.py
"""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from itertools import product
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
IN = HERE / "ah_ab_dataset.jsonl"
PARAMS = {"iterations": 500, "depth": 4, "l2_leaf_reg": 10.0}
SEED = 20261125
THREADS = 4
STAKE = 100.0
BUCKETS = [(1.5, 1.7), (1.7, 1.9), (1.9, 2.1), (2.1, 2.4), (2.4, 3.0), (3.0, 99.0)]
BUCKET_SETS = ([(i, i) for i in range(6)]
                + [(i, i + 1) for i in range(5)])  # 6 singles + 5 adjacent pairs
EVS = [0.02, 0.03, 0.04, 0.05, 0.06, 0.08, 0.10, 0.12]
MIN_N = 80

FEATS = ["P_odds", "C_odds", "home_xg_for", "home_xg_against",
         "away_xg_for", "away_xg_against", "book", "movement"]
CAT_IDX = [FEATS.index("book")]


def main() -> int:
    from catboost import CatBoostClassifier, Pool

    rows = []
    with open(IN) as f:
        for line in f:
            if line.strip():
                r = json.loads(line)
                r["movement_cont"] = float(r["movement"])
                rows.append(r)
    fit = [r for r in rows if r["date"] <= "2024-06-30"]
    oos1 = [r for r in rows if "2024-07-01" <= r["date"] <= "2025-06-30"]
    oos2 = [r for r in rows if "2025-07-01" <= r["date"] <= "2026-06-30"]
    print(f"fit={len(fit)} oos1={len(oos1)} oos2={len(oos2)}", flush=True)

    def pool(rs):
        X = np.array([[r.get(f, np.nan) if f != "book" else r["book"] for f in FEATS]
                      for r in rs], dtype=object)
        y = np.array([1 if r["settlement"] == "win" else 0 for r in rs], dtype=np.int32)
        return Pool(X, label=y, cat_features=CAT_IDX, feature_names=FEATS)

    p = dict(PARAMS)
    p.update({"loss_function": "Logloss", "random_seed": SEED, "verbose": False,
              "thread_count": THREADS, "allow_writing_files": False})
    m = CatBoostClassifier(**p)
    m.fit(pool(fit))
    p1 = m.predict_proba(pool(oos1))[:, 1]
    p2 = m.predict_proba(pool(oos2))[:, 1]

    # B neutral ratio from fit rows (same split approximation throughout)
    nn_rows = [r for r in fit if r["movement_label"] == "neutral"]
    hw = sum(1 for r in nn_rows if r["settlement"] == "half_loss")
    fl = sum(1 for r in nn_rows if r["settlement"] == "full_loss")
    ratio_half = hw / (hw + fl) if (hw + fl) else 0.5

    # ---- anybook best price per sample row (fetch all books, canon dedupe) ----
    sys.path.insert(0, "/root/.openclaw/workspace/oddsharvester/scripts")
    sys.path.insert(0, "/root/.openclaw/workspace-coding/aifootballbets")
    from afbdb.connection import afb_mysql_connect
    MAP = json.load(open(HERE / "bookmaker_map.json"))
    import re as _re
    JUNK = _re.compile(MAP.get("junk_key_patterns", ["^[-.0-9%]+$"])[0])
    ANON2NAME = MAP.get("anon_to_name", {})
    AVG = MAP.get("average_key", "average")

    def canon_book(b):
        if b == AVG or JUNK.match(b or ""):
            return None
        if b in ANON2NAME:
            return b
        for a, nm in ANON2NAME.items():
            if nm == b:
                return a
        return b

    conn = afb_mysql_connect(ensure_schema=False)
    cur = conn.cursor()
    ko_of = {int(r["match_id"]): datetime.fromisoformat(r["kickoff"]) for r in oos1 + oos2}
    ids = sorted(ko_of)
    book_q = defaultdict(dict)  # mid -> canon_book -> (ts, odds), last <= T-6h
    B = 400
    for i in range(0, len(ids), B):
        q = ",".join(map(str, ids[i:i + B]))
        cur.execute(f"""SELECT match_id, bookmaker, ts, odds
                        FROM afb_odds_history_points
                        WHERE match_id IN ({q})
                          AND market='AH' AND selection='home' AND line='-0.25'""")
        for mid_s, book, ts, odds in cur.fetchall():
            mid = int(str(mid_s))
            if mid not in ko_of:
                continue
            cb = canon_book(str(book))
            if cb is None:
                continue
            ts_dt = ts if isinstance(ts, datetime) else datetime.fromisoformat(str(ts))
            if ts_dt > ko_of[mid] - timedelta(hours=6):
                continue
            d = book_q[mid]
            prev = d.get(cb)
            if prev is None or ts_dt > prev[0]:
                d[cb] = (ts_dt, float(odds))
        print(f"anybook quotes batch {i // B + 1}/{(len(ids) + B - 1) // B}", flush=True)
    best_price_of = {mid: max(d.values(), key=lambda t: t[1])[1]
                      for mid, d in book_q.items() if d}

    # ---- build per-version row sets with executable odds ----
    # bet365 version: sample rows with book == book_16; exec price = P_odds
    # anybook version: sample rows whose match has >=1 book quote; exec price = best
    def version_rows(rs, pw, version):
        out = []
        for r, pwin in zip(rs, pw):
            mid = int(r["match_id"])
            if version == "bet365":
                if r["book"] != "book_16":
                    continue
                O = r["P_odds"]
            else:
                O = best_price_of.get(mid)
                if O is None:
                    continue
            ph = (1 - pwin) * ratio_half
            pl = (1 - pwin) * (1 - ratio_half)
            if ph > 0.25:
                continue  # exclude_high_half (locked combo rule)
            if r["settlement"] == "win":
                rpl = float(O) - 1
            elif r["settlement"] == "half_loss":
                rpl = -0.5
            else:
                rpl = -1.0
            out.append({"match_id": mid, "O": float(O), "p_win": float(pwin),
                         "p_half": float(ph), "p_loss": float(pl),
                         "rpl": rpl,  # REALIZED per-unit profit (actual settlement)
                         "settlement": r["settlement"], "league": r["league"]})
        out.sort(key=lambda x: x["O"])  # bucket boundaries need sorted odds
        return out

    v1_oos1 = version_rows(oos1, p1, "bet365")
    v1_oos2 = version_rows(oos2, p2, "bet365")
    v2_oos1 = version_rows(oos1, p1, "anybook")
    v2_oos2 = version_rows(oos2, p2, "anybook")
    print(f"bet365 rows oos1={len(v1_oos1)} oos2={len(v1_oos2)} | "
          f"anybook rows oos1={len(v2_oos1)} oos2={len(v2_oos2)}", flush=True)

    def cell_stats(rows_, lo, hi, ev_thr):
        sel = [r for r in rows_
               if lo <= r["O"] < hi and (r["p_win"] * (r["O"] - 1)
                                          + r["p_half"] * (-0.5) - r["p_loss"]) > ev_thr]
        n = len(sel)
        if n == 0:
            return {"n": 0, "roi": None, "power": None, "ci": None}
        pls = np.array([r["rpl"] for r in sel])  # REALIZED per-unit profit
        ev_mean = float(pls.mean())
        sd = float(pls.std(ddof=1)) if n > 1 else 0.0
        power = ev_mean * np.sqrt(n) / sd if sd > 0 else 0.0
        rng = np.random.default_rng(SEED)
        boots = np.empty(5000)
        done = 0
        while done < 5000:
            k = min(250, 5000 - done)
            idx = rng.integers(0, n, size=(k, n))
            boots[done:done + k] = pls[idx].mean(axis=1)
            done += k
        lo_ci, hi_ci = np.percentile(boots, [2.5, 97.5])
        return {"n": n, "roi": round(float(ev_mean), 4),
                 "power": round(float(power), 3),
                 "ci": [round(float(lo_ci), 4), round(float(hi_ci), 4)]}

    def bucket_set_rows(rows_, lo_i, hi_i):
        lo = BUCKETS[lo_i][0]
        hi = BUCKETS[hi_i][1]
        return [r for r in rows_ if lo <= r["O"] < hi]

    # ---- OOS1 sweep: (bucket-set, ev) grid per version ----
    sweep = {"bet365": [], "anybook": []}
    for version, rs in (("bet365", v1_oos1), ("anybook", v2_oos1)):
        for (bi, bj), ev in product(BUCKET_SETS, EVS):
            sel_rows = bucket_set_rows(rs, bi, bj)
            st = cell_stats(sel_rows, BUCKETS[bi][0], BUCKETS[bj][1], ev)
            sweep[version].append({
                "bucket_set": f"{BUCKETS[bi][0]:.1f}-{BUCKETS[bj][1]:.1f}",
                "ev_threshold": ev, **st})
        sweep[version].sort(key=lambda c: -(c["power"] or -9))
    # selection: max power with n >= 80 (locked rule)
    chosen = {}
    for version in ("bet365", "anybook"):
        elig = [c for c in sweep[version] if c["n"] >= MIN_N]
        chosen[version] = elig[0] if elig else None

    # ---- OOS2 primary verdict (chosen combo one-bet-unchanged) ----
    oos2_primary = {}
    for version in ("bet365", "anybook"):
        c = chosen[version]
        if c is None:
            oos2_primary[version] = None
            continue
        bi, bj = None, None
        parts = c["bucket_set"].split("-")
        lo_v, hi_v = float(parts[0]), float(parts[-1])
        bi = next(i for i, (lo, _) in enumerate(BUCKETS) if lo == lo_v)
        bj = next(i for i, (_, hi) in enumerate(BUCKETS) if hi == hi_v)
        sel_rows = bucket_set_rows(
            (v1_oos2 if False else v2_oos2) if version == "anybook" else v1_oos2,
            bi, bj)
        ev_thr = c["ev_threshold"]
        sel = [r for r in sel_rows
               if (r["p_win"] * (r["O"] - 1) + r["p_half"] * (-0.5) - r["p_loss"]) > ev_thr]
        n = len(sel)
        pls = np.array([r["rpl"] for r in sel]) if sel else np.array([])
        rng = np.random.default_rng(SEED)
        boots = np.empty(5000)
        done = 0
        while done < 5000 and n:
            k = min(250, 5000 - done)
            idx = rng.integers(0, n, size=(k, n))
            boots[done:done + k] = pls[idx].mean(axis=1)
            done += k
        lo_ci, hi_ci = np.percentile(boots, [2.5, 97.5]) if n else (None, None)
        oos2_primary[version] = {
            "bucket_set": c["bucket_set"], "ev_threshold": ev_thr,
            "n": n, "roi": round(float(pls.mean()), 4) if n else None,
            "realized_win_rate": round(float(np.mean([1 if r["settlement"] == "win" else 0
                                                       for r in sel])), 4) if n else None,
            "ci": [round(float(lo_ci), 4), round(float(hi_ci), 4)] if n else None,
        }

    # ---- control: current EV>=8% + min_odds 1.5 full range ----
    control = {}
    for version, rs in (("bet365", v1_oos2), ("anybook", v2_oos2)):
        sel = [r for r in rs if r["O"] >= 1.5
               and (r["p_win"] * (r["O"] - 1) + r["p_half"] * (-0.5) - r["p_loss"]) > 0.08]
        pls = np.array([r["rpl"] for r in sel]) if sel else np.array([])
        control[version] = {"n": len(sel),
                             "roi": round(float(pls.mean()), 4) if len(sel) else None,
                             "realized_win_rate": round(float(np.mean([1 if r["settlement"] == "win" else 0
                                                                        for r in sel])), 4) if len(sel) else None}

    # ---- edge-by-odds-bucket curve (OOS1, EV>=8% per bucket) ----
    edge_curve = {}
    for version, rs in (("bet365", v1_oos1), ("anybook", v2_oos1)):
        edge_curve[version] = {}
        for i, (lo, hi) in enumerate(BUCKETS):
            st = cell_stats(bucket_set_rows(rs, i, i), lo, hi, 0.08)
            edge_curve[version][f"{lo:.1f}-{hi:.1f}"] = st

    # ---- power curve vs EV threshold (full range, OOS1) ----
    power_curve = {}
    for version, rs in (("bet365", v1_oos1), ("anybook", v2_oos1)):
        power_curve[version] = {}
        for ev in EVS:
            st = cell_stats(rs, BUCKETS[0][0], BUCKETS[-1][1], ev)
            power_curve[version][f"ev_{ev}"] = {"n": st["n"], "power": st["power"],
                                                 "roi": st["roi"]}

    out = {
        "schema_version": "1.0",
        "task_id": "20261206-ah-oddsrange-power-001",
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "spec": "pre-registered: odds-bucket x EV-threshold grid swept on OOS1 only; "
                 "selection = max power proxy EV(tau)*sqrt(N)/sigma with n>=80 among "
                 "6 single + 5 adjacent-pair bucket-sets (merge rule pre-written); "
                 "OOS2 one-bet-unchanged = primary verdict; all sweeps labeled OOS1-validation",
        "row_counts": {"bet365": {"oos1": len(v1_oos1), "oos2": len(v1_oos2)},
                        "anybook": {"oos1": len(v2_oos1), "oos2": len(v2_oos2)}},
        "chosen_oos1": chosen,
        "oos2_primary": oos2_primary,
        "control_current_strategy": control,
        "edge_by_odds_bucket_oos1": edge_curve,
        "power_curve_vs_ev_oos1": power_curve,
        "sweep_detail_oos1": sweep,
        "discipline_notes": [
            "OOS2 rows untouched by any selection until the final evaluation",
            "bucket merge rule (adjacent pairs only, max 2) pre-written before the sweep",
            "EV computed on the execution price (self-consistent per version)",
            "all sweeps labeled OOS1-validation; OOS2 numbers are the verdict"
        ],
    }
    with open(HERE / "oddsrange_power_report.json", "w") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print(json.dumps({"chosen": chosen, "oos2_primary": oos2_primary,
                       "control": control}, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
