#!/usr/bin/env python3
"""Step 1 (ah-ab-combo-001): assemble the A×B dataset.

Base: ml_v0/ah025_sample_tb.jsonl (99,565 pair rows, canonical post-rebuild
version; movement_label + settlement + P/C odds + window already present).
Adds: rolling xG features per match (home/away, from afb_team_rolling_xg —
point-in-time verified in A2) + has_xg flags. Book kept as string (one-hot in
model A). Settlement 3 classes: win (home -0.25 full win) / half_loss (draw) /
full_loss (home loses).

No thresholds recomputed; windows come from the T-B output as-is.

Output: ml_v0/ah_ab_dataset.jsonl
Run: python3 ml_v0/build_ab_dataset.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
IN_SAMPLE = HERE / "ah025_sample_tb.jsonl"
OUT = HERE / "ah_ab_dataset.jsonl"

XG_COLS = ["home_xg_for", "home_xg_against", "away_xg_for", "away_xg_against"]


def main() -> int:
    sys.path.insert(0, "/root/.openclaw/workspace/oddsharvester/scripts")
    sys.path.insert(0, "/root/.openclaw/workspace-coding/aifootballbets")
    from afbdb.connection import afb_mysql_connect

    conn = afb_mysql_connect(ensure_schema=False)
    cur = conn.cursor()

    rows = []
    all_ids = set()
    with open(IN_SAMPLE) as f:
        for line in f:
            if line.strip():
                r = json.loads(line)
                rows.append(r)
                all_ids.add(int(r["match_id"]))
    print(f"base rows: {len(rows)}", flush=True)

    ids = sorted(all_ids)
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
            if mid not in team_of:
                continue
            h, a = team_of[mid]
            d = xg.setdefault(mid, {})
            if tid == h:
                d["home_xg_for"], d["home_xg_against"] = float(xf), float(xa)
            elif tid == a:
                d["away_xg_for"], d["away_xg_against"] = float(xf), float(xa)

    n_cov = 0
    with open(OUT, "w") as fo:
        for r in rows:
            mid = int(r["match_id"])
            d = xg.get(mid, {})
            for c in XG_COLS:
                r[c] = d.get(c)
            r["has_xg_home"] = 1 if d.get("home_xg_for") is not None else 0
            r["has_xg_away"] = 1 if d.get("away_xg_for") is not None else 0
            if r["has_xg_home"] and r["has_xg_away"]:
                n_cov += 1
            fo.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(f"dataset written: {len(rows)} rows, both-team xG covered {n_cov} "
          f"({n_cov / len(rows):.1%})", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
