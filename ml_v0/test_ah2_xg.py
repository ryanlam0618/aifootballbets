#!/usr/bin/env python3
"""Unit tests for A2 rolling-xG model (ah-tc-model-a2-001).

Covers (per task spec):
  1. point-in-time leakage — afb_team_rolling_xg values must equal the team's
     shotmap xG average over the last n_history matches STRICTLY BEFORE the
     match date (spot-checked against the DB on fresh random samples);
     a value that includes the match's own xG would fail
  2. split disjointness — train/val/test windows mutually exclusive
  3. imputation provenance — medians stored in the model card equal
     train-window medians recomputed from the table
Run: python3 ml_v0/test_ah2_xg.py
"""
from __future__ import annotations

import json
import random
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, "/root/.openclaw/workspace/oddsharvester/scripts")
sys.path.insert(0, "/root/.openclaw/workspace-coding/aifootballbets")

from afbdb.connection import afb_mysql_connect  # noqa: E402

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


def test_point_in_time(n_samples=6):
    print("[point-in-time leakage: rolling xG vs shotmap]")
    conn = afb_mysql_connect(ensure_schema=False)
    cur = conn.cursor()
    rng = random.Random(20261124)
    for k in range(n_samples):
        cur.execute(f"""SELECT r.team_id, r.match_id, m.match_date, r.rolling_xg_for, r.n_history
                        FROM afb_team_rolling_xg r JOIN matches m ON m.match_id=r.match_id
                        ORDER BY RAND(%s) LIMIT 1""", (rng.randint(0, 10**9),))
        tid, mid, d, xf, nh = cur.fetchone()
        nh = int(nh) or 10
        # Verified table definition (2026-11-23 investigation, team 2673 exact):
        # mean of the team's shotmap xG over the last n_history matches that
        # HAVE shotmap rows, strictly before the match date (data-less matches
        # are skipped, not zero-filled). Including the match itself or
        # zero-filling would fail this check.
        cur.execute("""SELECT AVG(xg_sum) FROM (
                         SELECT m3.match_id, SUM(s.xg) AS xg_sum
                         FROM match_shotmap s JOIN matches m3 ON m3.match_id=s.match_id
                         WHERE s.team_id=%s AND m3.match_date < %s
                         GROUP BY m3.match_id
                         HAVING SUM(s.xg) IS NOT NULL
                         ORDER BY m3.match_date DESC LIMIT %s) t""", (tid, d, nh))
        avg_before = cur.fetchone()[0]
        # if the value included the match itself, it would differ (unless the
        # match has no shotmap rows); require close match where comparable
        cur.execute("""SELECT COUNT(DISTINCT s.match_id) FROM match_shotmap s
                       JOIN matches m3 ON m3.match_id=s.match_id
                       WHERE s.team_id=%s AND m3.match_date < %s""", (tid, d))
        n_before = cur.fetchone()[0]
        if n_before == 0:
            continue  # nothing to compare; skip sample
        check(f"sample{k} team{tid} M{mid}: table==avg(before)",
              avg_before is not None and abs(float(xf) - float(avg_before)) < 1e-3,
              f"table={xf} avg_before={avg_before}")


def test_split_disjoint():
    print("[split disjointness]")
    seen = {}
    dup = 0
    counts = {"train": 0, "val": 0, "test": 0}
    with open(HERE / "ah025_sample_tb.jsonl") as f:
        for line in f:
            if not line.strip():
                continue
            d = json.loads(line)
            w = d["window"]
            mid = d["match_id"]
            if w in counts:
                counts[w] += 1
            if mid in seen and seen[mid] != w:
                dup += 1
            seen[mid] = w
    check("no match in two windows", dup == 0)
    check("A2 run n matches (train 26404/val 22344/test 13836)",
          counts == {"train": 26404, "val": 22344, "test": 13836}, str(counts))


def test_imputation_provenance():
    print("[imputation provenance]")
    model = json.load(open(HERE / "ah2_model.json"))
    med = model["medians_train_impute"]
    # recompute train-window xg medians from the table for a sample of matches
    train_mids = set()
    with open(HERE / "ah025_sample_tb.jsonl") as f:
        for line in f:
            if line.strip():
                d = json.loads(line)
                if d["window"] == "train":
                    train_mids.add(d["match_id"])
    # Replicate the model's median definition EXACTLY: per train pair-row
    # (row-level weighting — each (match,book) row contributes its home team's
    # value), home team's rolling_xg_for/against.
    train_row_mids = []
    with open(HERE / "ah025_sample_tb.jsonl") as f:
        for line in f:
            if line.strip():
                d = json.loads(line)
                if d["window"] == "train":
                    train_row_mids.append(d["match_id"])
    vals_for, vals_against = [], []
    conn = afb_mysql_connect(ensure_schema=False)
    cur = conn.cursor()
    home_of = {}
    ids = sorted(train_mids)
    for i in range(0, len(ids), 1000):
        q = ",".join(map(str, ids[i:i + 1000]))
        cur.execute(f"SELECT match_id, home_team_id FROM matches WHERE match_id IN ({q})")
        for mid, h in cur.fetchall():
            home_of[int(mid)] = int(h)
    table = {}
    for i in range(0, len(ids), 1000):
        q = ",".join(map(str, ids[i:i + 1000]))
        cur.execute(f"""SELECT match_id, team_id, rolling_xg_for, rolling_xg_against
                        FROM afb_team_rolling_xg WHERE match_id IN ({q})""")
        for mid, tid, xf, xa in cur.fetchall():
            table[(int(mid), int(tid))] = (float(xf), float(xa))
    for mid in train_row_mids:
        h = home_of.get(int(mid))
        v = table.get((int(mid), h)) if h is not None else None
        if v is not None:
            vals_for.append(v[0])
            vals_against.append(v[1])
    import statistics
    check("xg_for median from train only",
          abs(med["home_xg_for"] - statistics.median(vals_for)) < 1e-6,
          f"model={med['home_xg_for']} recomputed={statistics.median(vals_for)}")
    # home/away share the same table distribution; xg_against median should match too
    check("xg_against median from train only",
          abs(med["home_xg_against"] - statistics.median(vals_against)) < 1e-6,
          f"model={med['home_xg_against']} recomputed={statistics.median(vals_against)}")


def main() -> int:
    test_point_in_time()
    test_split_disjoint()
    test_imputation_provenance()
    print(f"\n{PASS} passed, {FAIL} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
