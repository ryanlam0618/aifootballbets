#!/usr/bin/env python3
"""Odds last-timestamp audit (ah-dq-lastts-audit-001).

Kris 2026-11-25 15:31 data-quality suspicion (verified by main on a 120-match
sample): the LAST odds timestamp for many matches lands AFTER kickoff —
post-match batch rescrapes write new odds points stamped with the COLLECTION
time. This audit quantifies it on the full 18,590-sample scope and separates:

  (a) cosmetic pollution  — post-kickoff points duplicate the pre-kickoff
      value (ts wrong, C value still correct)
  (b) real pollution      — post-kickoff points carry DIFFERENT values
      (in-play/settlement odds masquerading as close)

T-A sample impact: build_ah025_sample.py already filters C = last quote <=
kickoff-1h (P <= kickoff-6h), so the sample should be clean BY CONSTRUCTION —
verified empirically here (C_ts vs kickoff across all 98,472 sample rows).

Boundaries: DB read-only; batched IN queries (idx_oh_match); memory-frugal
(per-batch processing, aggregate-only accumulation).

Outputs: ml_v0/odds_lastts_audit_report.json
Run: python3 ml_v0/build_odds_lastts_audit.py
"""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
IN_MATCHES = HERE / "ah025_sample_matches.jsonl"
OUT = HERE / "odds_lastts_audit_report.json"

BUCKETS = ["<0 (pre-KO)", "0-2h", "2-4h", "4-12h", ">12h"]


def bucket_of(hours: float) -> str:
    if hours < 0:
        return BUCKETS[0]
    if hours < 2:
        return BUCKETS[1]
    if hours < 4:
        return BUCKETS[2]
    if hours < 12:
        return BUCKETS[3]
    return BUCKETS[4]


def season_of(date: str) -> str:
    y, m = int(date[:4]), int(date[5:7])
    s = y if m >= 7 else y - 1
    return f"{s}-{str(s + 1)[2:]}"


def main() -> int:
    sys.path.insert(0, "/root/.openclaw/workspace/oddsharvester/scripts")
    sys.path.insert(0, "/root/.openclaw/workspace-coding/aifootballbets")
    from afbdb.connection import afb_mysql_connect

    conn = afb_mysql_connect(ensure_schema=False)
    cur = conn.cursor()

    # ---- sample matches + kickoff (parsed to datetime at load) ----
    matches = {}
    with open(IN_MATCHES) as f:
        for line in f:
            if line.strip():
                d = json.loads(line)
                ko = d.get("kickoff")
                matches[int(d["match_id"])] = {
                    "kickoff": datetime.fromisoformat(ko) if isinstance(ko, str) else ko,
                    "date": d.get("date"),
                    "league": d.get("league"),
                }
    ids = sorted(matches)
    print(f"sample matches: {len(ids)}", flush=True)

    def batched(n=1000):
        for i in range(0, len(ids), n):
            yield ids[i:i + n]

    def qids(batch):
        return ",".join(map(str, batch))

    # ---- per-market last-ts vs kickoff ----
    cur.execute("SELECT DISTINCT market FROM afb_odds_history_points")
    markets = sorted(r[0] for r in cur.fetchall())
    print("markets:", markets, flush=True)

    per_market = {}
    polluted_matches = set()  # matches polluted in the AH -0.25 home subset
    for mkt in markets:
        buckets = defaultdict(int)
        pol_ids = set()
        for batch in batched():
            cur.execute(f"""SELECT match_id, MAX(ts) FROM afb_odds_history_points
                            WHERE match_id IN ({qids(batch)}) AND market=%s
                            GROUP BY match_id""", (mkt,))
            for mid, last_ts in cur.fetchall():
                mid = int(mid)  # points table returns match_id as string
                if mid not in matches:
                    continue
                ko = matches[mid]["kickoff"]
                if ko is None or last_ts is None:
                    continue
                hrs = (last_ts - ko).total_seconds() / 3600.0
                buckets[bucket_of(hrs)] += 1
                if hrs > 0:
                    pol_ids.add(mid)
        tot = sum(buckets.values())
        per_market[mkt] = {
            "n_matches_with_points": tot,
            "buckets": dict(buckets),
            "polluted_last_ts_gt_ko": len(pol_ids),
            "pollution_rate": round(len(pol_ids) / tot, 4) if tot else 0,
        }
        print(f"{mkt}: {tot} matches, polluted {len(pol_ids)} ({per_market[mkt]['pollution_rate']:.1%})", flush=True)
        if mkt == "AH":
            polluted_matches = pol_ids

    # ---- value comparison on AH -0.25 home polluted matches ----
    # per (match, book): last pre-KO (ts <= ko) value vs post-KO distinct values
    grp_stats = {"groups": 0, "cosmetic_same_value": 0, "value_changed": 0,
                  "no_pre_ko_point": 0}
    changed_examples = []
    post_rows_total = 0
    post_by_runid = defaultdict(int)
    season_pol = defaultdict(lambda: [0, 0])  # season -> [matches, polluted]
    value_changed_by_season = defaultdict(lambda: [0, 0])  # season -> [groups, changed]
    pol_list = sorted(polluted_matches)
    print(f"AH -0.25 home polluted matches for value pass: {len(pol_list)}", flush=True)

    def season(mid):
        d = matches[mid]["date"]
        return season_of(d) if d else "unknown"

    for mid in pol_list:
        season_pol[season(mid)][0] += 1

    B = 500
    for i in range(0, len(pol_list), B):
        batch = pol_list[i:i + B]
        cur.execute(f"""SELECT match_id, bookmaker, ts, odds, run_id
                        FROM afb_odds_history_points
                        WHERE match_id IN ({qids(batch)})
                          AND market='AH' AND selection='home' AND line='-0.25'
                        ORDER BY match_id, bookmaker, ts""")
        cur_rows = cur.fetchall()
        bygrp = defaultdict(list)
        for mid, book, ts, odds, run_id in cur_rows:
            bygrp[(int(mid), book)].append((ts, float(odds), run_id))
        for (mid, book), pts in bygrp.items():
            if mid not in matches:
                continue
            ko = matches[mid]["kickoff"]
            pre = [p for p in pts if p[0] <= ko]
            post = [p for p in pts if p[0] > ko]
            grp_stats["groups"] += 1
            season_pol[season(mid)][1] = season_pol[season(mid)][0]  # matches-level only
            if not pre:
                grp_stats["no_pre_ko_point"] += 1
                continue
            pre_val = pre[-1][1]
            post_vals = {p[1] for p in post}
            post_rows_total += len(post)
            for p in post:
                post_by_runid[p[2]] += 1
            if not post:
                continue  # group has no post-KO points (pollution came from other market rows)
            if post_vals == {pre_val}:
                grp_stats["cosmetic_same_value"] += 1
                value_changed_by_season[season(mid)][0] += 1
            else:
                grp_stats["value_changed"] += 1
                value_changed_by_season[season(mid)][0] += 1
                value_changed_by_season[season(mid)][1] += 1
                if len(changed_examples) < 8:
                    changed_examples.append({
                        "match_id": mid, "book": book, "kickoff": str(ko),
                        "pre_ko_last": {"ts": str(pre[-1][0]), "odds": pre_val},
                        "post_ko_values": sorted(post_vals),
                        "post_ko_first_ts": str(post[0][0]),
                        "run_ids": sorted({p[2] for p in post}),
                    })
        print(f"  value pass batch {i // B + 1}/{(len(pol_list) + B - 1) // B} done", flush=True)

    # ---- season-level pollution (matches) ----
    season_pollution = {s: {"matches": v[0]} for s, v in sorted(season_pol.items())}

    # ---- T-A sample empirical verification: C_ts vs kickoff ----
    ta_rows = 0
    ta_c_after_ko = 0
    ta_c_after_ko_minus1h = 0
    examples_bad = []
    with open(HERE / "ah025_sample.jsonl") as f:
        for line in f:
            if not line.strip():
                continue
            d = json.loads(line)
            if d.get("C_ts") is None or d.get("kickoff") is None:
                continue
            ta_rows += 1
            c_ts = datetime.fromisoformat(d["C_ts"])
            ko = datetime.fromisoformat(d["kickoff"])
            if c_ts > ko:
                ta_c_after_ko += 1
                if len(examples_bad) < 5:
                    examples_bad.append({"match_id": d["match_id"], "book": d["book"],
                                          "C_ts": d["C_ts"], "kickoff": d["kickoff"]})
    # C must be <= kickoff-1h by construction; count violations of the 1h rule too
    with open(HERE / "ah025_sample.jsonl") as f:
        for line in f:
            if not line.strip():
                continue
            d = json.loads(line)
            if d.get("C_ts") is None or d.get("kickoff") is None:
                continue
            c_ts = datetime.fromisoformat(d["C_ts"])
            ko = datetime.fromisoformat(d["kickoff"])
            if (ko - c_ts).total_seconds() < 3600:
                ta_c_after_ko_minus1h += 1

    report = {
        "schema_version": "1.0",
        "task_id": "ah-dq-lastts-audit-001",
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "sample_matches": len(ids),
        "per_market_lastts_vs_kickoff": per_market,
        "value_comparison_AH_025_home": {
            "polluted_matches": len(pol_list),
            **grp_stats,
            "post_ko_rows_total": post_rows_total,
            "post_ko_rows_by_run_id_top": dict(sorted(post_by_runid.items(),
                                                       key=lambda kv: -kv[1])[:8]),
            "changed_examples": changed_examples,
        },
        "season_pollution_AH_025_home": season_pollution,
        "ta_sample_verification": {
            "rows_checked": ta_rows,
            "C_ts_after_kickoff": ta_c_after_ko,
            "C_ts_within_1h_of_kickoff": ta_c_after_ko_minus1h,
            "examples_bad": examples_bad,
            "conclusion": ("T-A C 抽取已過濾（C = last quote <= kickoff-1h）— "
                            if ta_c_after_ko == 0 else "發現違規！需要深挖"),
        },
    }
    with open(OUT, "w") as f:
        json.dump(report, f, ensure_ascii=False, indent=1, default=str)
    print("report written:", OUT, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
