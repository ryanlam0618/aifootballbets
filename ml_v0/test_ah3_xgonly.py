#!/usr/bin/env python3
"""Unit tests for A3 xG-only training (ah-tc-model-a3-xgonly-001).

Covers (per task spec):
  1. point-in-time leakage — afb_team_rolling_xg semantics re-verified against
     shotmap (same method as A2; a value including the match's own xG fails)
  2. filter integrity — A3 train/val rows must ALL be xG-covered (both teams)
  3. split disjointness — train/val/test windows mutually exclusive
  4. imputation provenance — medians stored in the model card equal medians
     recomputed from the FILTERED (xG-only) train rows
Run: python3 ml_v0/test_ah3_xgonly.py
"""
from __future__ import annotations

import json
import random
import statistics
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


def test_point_in_time(n_samples=5):
    print("[point-in-time leakage: rolling xG table vs shotmap]")
    conn = afb_mysql_connect(ensure_schema=False)
    cur = conn.cursor()
    rng = random.Random(20261125)
    for k in range(n_samples):
        cur.execute(f"""SELECT r.team_id, r.match_id, m.match_date, r.rolling_xg_for, r.n_history
                        FROM afb_team_rolling_xg r JOIN matches m ON m.match_id=r.match_id
                        ORDER BY RAND(%s) LIMIT 1""", (rng.randint(0, 10**9),))
        tid, mid, d, xf, nh = cur.fetchone()
        nh = int(nh) or 10
        # verified table definition: mean shotmap xG over last n_history matches
        # WITH shotmap data, strictly before the match date
        cur.execute("""SELECT AVG(xg_sum) FROM (
                         SELECT m3.match_id, SUM(s.xg) AS xg_sum
                         FROM match_shotmap s JOIN matches m3 ON m3.match_id=s.match_id
                         WHERE s.team_id=%s AND m3.match_date < %s
                         GROUP BY m3.match_id
                         HAVING SUM(s.xg) IS NOT NULL
                         ORDER BY m3.match_date DESC LIMIT %s) t""", (tid, d, nh))
        avg_before = cur.fetchone()[0]
        cur.execute("""SELECT COUNT(DISTINCT s.match_id) FROM match_shotmap s
                       JOIN matches m3 ON m3.match_id=s.match_id
                       WHERE s.team_id=%s AND m3.match_date < %s""", (tid, d))
        if cur.fetchone()[0] == 0:
            continue
        check(f"sample{k} team{tid} M{mid}: table==avg(before, with-data)",
              avg_before is not None and abs(float(xf) - float(avg_before)) < 1e-3,
              f"table={xf} avg_before={avg_before}")


def test_filter_integrity():
    print("[xG-only filter integrity]")
    # reproduce the A3 filter: every train/val row used by A3 must be covered
    # (both teams' rolling xG present in the table)
    conn = afb_mysql_connect(ensure_schema=False)
    cur = conn.cursor()
    # collect A3's effective train/val match ids: all non-outside sample rows
    # that are xG-covered — recompute coverage from the table
    win = {}
    with open(HERE / "ah025_sample_tb.jsonl") as f:
        for line in f:
            if line.strip():
                d = json.loads(line)
                if d["window"] != "outside":
                    win[int(d["match_id"])] = d["window"]
    ids = sorted(win)
    team_of = {}
    for i in range(0, len(ids), 1000):
        q = ",".join(map(str, ids[i:i + 1000]))
        cur.execute(f"SELECT match_id, home_team_id, away_team_id FROM matches WHERE match_id IN ({q})")
        for mid, h, a in cur.fetchall():
            team_of[mid] = (int(h), int(a))
    xg = {}
    for i in range(0, len(ids), 1000):
        q = ",".join(map(str, ids[i:i + 1000]))
        cur.execute(f"""SELECT match_id, team_id, rolling_xg_for FROM afb_team_rolling_xg
                        WHERE match_id IN ({q})""")
        for mid, tid, xf in cur.fetchall():
            if mid in team_of:
                h, a = team_of[mid]
                if tid == h:
                    xg[mid] = xg.get(mid, {}) | {"h": True}
                elif tid == a:
                    xg[mid] = xg.get(mid, {}) | {"a": True}
    covered = {mid for mid, d in xg.items() if d.get("h") and d.get("a")}
    # A3 filter counts are PAIR ROWS (per (match,book)), not matches — count
    # sample rows whose match is covered, per window
    row_counts = {"train": [0, 0], "val": [0, 0]}
    with open(HERE / "ah025_sample_tb.jsonl") as f:
        for line in f:
            if not line.strip():
                continue
            d = json.loads(line)
            w = d["window"]
            if w in row_counts:
                row_counts[w][1] += 1
                if int(d["match_id"]) in covered:
                    row_counts[w][0] += 1
    # integrity: ta3_report must report filter counts matching this recomputation
    ta3 = json.load(open(HERE / "ta3_report.json"))
    n = ta3["protocol"]["n"]
    check("train filter count matches recomputation (pair rows)",
          n["train_xgonly"] == row_counts["train"][0],
          f"report={n['train_xgonly']} recomputed={row_counts['train'][0]}")
    check("val filter count matches recomputation (pair rows)",
          n["val_xgonly"] == row_counts["val"][0],
          f"report={n['val_xgonly']} recomputed={row_counts['val'][0]}")
    check("filtered train < all train (filter actually applied)",
          n["train_xgonly"] < n["train_all"])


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
            if w in counts:
                counts[w] += 1
            mid = d["match_id"]
            if mid in seen and seen[mid] != w:
                dup += 1
            seen[mid] = w
    check("no match in two windows", dup == 0)
    check("window sizes unchanged (26404/22344/13836)",
          counts == {"train": 26404, "val": 22344, "test": 13836}, str(counts))


def test_imputation_provenance():
    print("[imputation provenance: medians from FILTERED train rows]")
    model = json.load(open(HERE / "ah3_model.json"))
    med = model["medians_train_xgonly_impute"]
    # recompute: train rows that are xG-covered, home team's xg_for/against
    conn = afb_mysql_connect(ensure_schema=False)
    cur = conn.cursor()
    train_mids, train_row_mids = set(), []
    with open(HERE / "ah025_sample_tb.jsonl") as f:
        for line in f:
            if line.strip():
                d = json.loads(line)
                if d["window"] == "train":
                    train_mids.add(int(d["match_id"]))
                    train_row_mids.append(int(d["match_id"]))
    ids = sorted(train_mids)
    team_of = {}
    for i in range(0, len(ids), 1000):
        q = ",".join(map(str, ids[i:i + 1000]))
        cur.execute(f"SELECT match_id, home_team_id, away_team_id FROM matches WHERE match_id IN ({q})")
        for mid, h, a in cur.fetchall():
            team_of[mid] = (int(h), int(a))
    xg = {}
    for i in range(0, len(ids), 1000):
        q = ",".join(map(str, ids[i:i + 1000]))
        cur.execute(f"""SELECT match_id, team_id, rolling_xg_for, rolling_xg_against
                        FROM afb_team_rolling_xg WHERE match_id IN ({q})""")
        for mid, tid, xf, xa in cur.fetchall():
            if mid in team_of:
                h, a = team_of[mid]
                if tid == h:
                    xg.setdefault(mid, {})["h"] = (float(xf), float(xa))
                elif tid == a:
                    xg.setdefault(mid, {})["a"] = (float(xf), float(xa))
    # model medians weight by pair rows AND require BOTH teams' xG (the A3
    # filter) — replicate exactly: one home-team value per filtered train row
    vals_for, vals_against = [], []
    for mid in train_row_mids:
        d = xg.get(int(mid), {})
        if "h" in d and "a" in d:
            vals_for.append(d["h"][0])
            vals_against.append(d["h"][1])
    check("xg_for median from filtered train",
          abs(med["home_xg_for"] - statistics.median(vals_for)) < 1e-6,
          f"model={med['home_xg_for']} recomputed={statistics.median(vals_for)}")
    check("xg_against median from filtered train",
          abs(med["home_xg_against"] - statistics.median(vals_against)) < 1e-6,
          f"model={med['home_xg_against']} recomputed={statistics.median(vals_against)}")


def main() -> int:
    test_point_in_time()
    test_filter_integrity()
    test_split_disjoint()
    test_imputation_provenance()
    print(f"\n{PASS} passed, {FAIL} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
