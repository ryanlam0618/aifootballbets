#!/usr/bin/env python3
"""Unit tests for A1 non-price features + model protocol (ah-td-nonprice-001).

Covers (per task spec):
  1. point-in-time no leakage — features for match M use ONLY matches with
     date < M.date; injecting future extreme-score matches must NOT change
     features; same-day matches excluded
  2. split disjointness — train/val/test windows mutually exclusive
  3. imputation provenance — medians stored in model card equal train-window
     medians recomputed from the feature file
Run: python3 ml_v0/test_ah1_nonprice.py
"""
from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from build_ah1_features import (  # noqa: E402
    build_team_history,
    features_for_match,
    rolling,
    team_perspective,
)

PASS = 0
FAIL = 0


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ok  {name}")
    else:
        FAIL += 1
        print(f" FAIL {name} {detail}")


def mk(mid, d, h, a, hs, as_):
    return {"match_id": mid, "date": date.fromisoformat(d), "home": h, "away": a,
            "hs": hs, "as": as_}


def test_point_in_time():
    print("[point-in-time leakage]")
    # Team 1 plays: 5 prior wins scoring 5-0 each, the target match on 2024-06-10,
    # and a FUTURE match (2024-06-20) with extreme score 99-0.
    hist_rows = [
        mk(i, f"2024-0{1 + i // 28}-01", 1, 100 + i, 5, 0) if False else
        mk(i, f"2024-01-{i + 1:02d}", 1, 100 + i, 5, 0)
        for i in range(5)
    ]
    target = mk(999, "2024-06-10", 1, 200, 2, 1)
    future = mk(998, "2024-06-20", 1, 300, 99, 0)  # after target: must be ignored
    sameday = mk(997, "2024-06-10", 1, 301, 77, 0)  # same day as target: excluded

    all_m = {m["match_id"]: m for m in hist_rows + [target, future, sameday]}
    hist = build_team_history(all_m)

    f_clean = features_for_match(target, build_team_history(
        {m["match_id"]: m for m in hist_rows + [target]}))
    f_full = features_for_match(target, hist)
    check("future match ignored", f_clean["home_form5_gf"] == f_full["home_form5_gf"],
          f"{f_clean['home_form5_gf']} vs {f_full['home_form5_gf']}")
    check("future extreme score does not leak (form10)",
          f_clean["home_form10_gf"] == f_full["home_form10_gf"])
    check("same-day match excluded", f_clean["home_rest_days"] == f_full["home_rest_days"])
    check("target's own score never in features",
          all(f_full[k] is not None and f_full[k] != 2 for k in ("home_form5_gf",)))
    # form5 uses exactly the 5 prior matches: gf mean = 5.0
    check("rolling uses prior matches only", abs(f_full["home_form5_gf"] - 5.0) < 1e-9)
    # rest days: last prior match 2024-01-05 -> target 2024-06-10
    check("rest days from last prior match",
          f_full["home_rest_days"] == (date(2024, 6, 10) - date(2024, 1, 5)).days)
    # h2h: opponent 200 never met before -> None (imputed downstream)
    check("no fake h2h when never met", f_full["home_h2h5_winrate"] is None)


def test_rolling_perspective():
    print("[rolling/team perspective]")
    rows = [team_perspective(mk(1, "2024-01-01", 7, 8, 3, 1), 7),
            team_perspective(mk(2, "2024-01-08", 8, 7, 0, 2), 7)]
    r = rolling(rows, 5)
    check("gf correct for home perspective", abs(r["gf"] - 2.5) < 1e-9)  # 3 + 2(away gf)
    check("ga correct", abs(r["ga"] - 0.5) < 1e-9)  # match1 ga=1 (home), match2 ga=0 (away) -> (1+0)/2
    # away perspective of the second match
    row_away = team_perspective(mk(2, "2024-01-08", 8, 7, 0, 2), 7)
    check("away perspective gf = away score", row_away["gf"] == 2 and row_away["ga"] == 0)
    check("venue tracked", rows[0]["venue"] == "home" and row_away["venue"] == "away")


def test_split_disjoint():
    print("[split disjointness]")
    # windows come from the sample file; verify every (match_id) maps to exactly
    # one window and counts match the model run
    counts = {"train": 0, "val": 0, "test": 0, "outside": 0}
    seen = {}
    dup = 0
    with open(HERE / "ah025_sample_tb.jsonl") as f:
        for line in f:
            if not line.strip():
                continue
            d = json.loads(line)
            w = d["window"]
            counts[w] += 1
            mid = d["match_id"]
            if mid in seen and seen[mid] != w:
                dup += 1
            seen[mid] = w
    check("windows mutually exclusive (no match in two windows)", dup == 0)
    check("model run used train 26404", counts["train"] == 26404, str(counts["train"]))
    check("model run used val 22344", counts["val"] == 22344)
    check("model run used test 13836", counts["test"] == 13836)


def test_imputation_provenance():
    print("[imputation provenance]")
    model = json.load(open(HERE / "ah1_model.json"))
    med = model["medians_train_impute"]
    # recompute train-window medians from feature file for a few columns
    import statistics
    names = ["home_ppg_10", "away_form5_ga", "home_h2h5_winrate"]
    train_ids = set()
    with open(HERE / "ah025_sample_tb.jsonl") as f:
        for line in f:
            if line.strip():
                d = json.loads(line)
                if d["window"] == "train":
                    train_ids.add(d["match_id"])
    for nm in names:
        vals = []
        with open(HERE / "ah1_features.jsonl") as f:
            for line in f:
                if not line.strip():
                    continue
                d = json.loads(line)
                if d.get("unavailable") or d["match_id"] not in train_ids:
                    continue
                if d.get(nm) is not None:
                    vals.append(float(d[nm]))
        if vals:
            recomputed = statistics.median(vals)
            check(f"median {nm} from train only", abs(med[nm] - recomputed) < 1e-6,
                  f"model={med[nm]} recomputed={recomputed}")


def main() -> int:
    test_point_in_time()
    test_rolling_perspective()
    test_split_disjoint()
    test_imputation_provenance()
    print(f"\n{PASS} passed, {FAIL} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
