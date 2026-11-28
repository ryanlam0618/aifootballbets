#!/usr/bin/env python3
"""A1 non-price features — point-in-time builder (ah-td-nonprice-001).

Kris 2026-11-23 20:00 approved ("做②對比一下").

LEAKAGE POLICY (task lifeline):
  Every feature for a match M is computed from matches with
  match_date < M.match_date ONLY (strictly earlier calendar date; same-day
  matches are excluded entirely — no partial-day ordering assumptions).
  Post-match data (final scores of M itself, incidents of M, etc.) is never a
  feature; historical scores enter only via past matches of the two teams.

Features (per match; home/away mirror):
  form_{5,10}_gf, form_{5,10}_ga      : rolling goals for/against (last N team matches)
  form_{5,10}_winrate                 : rolling win rate
  ppg_10                              : rolling points per game (3/1/0)
  rest_days                           : days since team's previous match
  venue_{5}_gf/ga/winrate             : last N at this venue for that team (home->home, away->away)
  h2h_{5}_winrate, h2h_{5}_avg_goals  : last N meetings between the two teams
Missing history (new/promoted teams):
  -> median impute (medians computed on TRAIN window only, stored in the
     model file) + has_history flag per team side; proportions reported.

DB boundary: read-only SELECT on matches (odds untouched; T-B/T-C base files
provide prices/labels).

Output: ml_v0/ah1_features.jsonl  (one row per sample match:
        match_id, date, league, plus all features + missing flags)
Run (container): python3 ml_v0/build_ah1_features.py
"""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, "/root/.openclaw/workspace/oddsharvester/scripts")
sys.path.insert(0, "/root/.openclaw/workspace-coding/aifootballbets")

from afbdb.connection import afb_mysql_connect  # noqa: E402

OUT = HERE / "ah1_features.jsonl"
FORM_WINDOWS = (5, 10)
H2H_WINDOW = 5
VENUE_WINDOW = 5


def points_for(gf: int, ga: int) -> int:
    return 3 if gf > ga else (1 if gf == ga else 0)


def load_matches() -> dict[int, dict]:
    """All finished matches with scores, keyed by match_id (read-only)."""
    conn = afb_mysql_connect(ensure_schema=False)
    cur = conn.cursor()
    cur.execute(
        "SELECT match_id, match_date, home_team_id, away_team_id, home_score, away_score "
        "FROM matches WHERE status='finished' AND home_score IS NOT NULL AND away_score IS NOT NULL"
    )
    out = {}
    for mid, d, h, a, hs, as_ in cur.fetchall():
        out[int(mid)] = {
            "match_id": int(mid),
            "date": d if isinstance(d, date) else date.fromisoformat(str(d)[:10]),
            "home": int(h),
            "away": int(a),
            "hs": int(hs),
            "as": int(as_),
        }
    return out


def build_team_history(matches: dict[int, dict]) -> dict[int, list[dict]]:
    hist: dict[int, list[dict]] = defaultdict(list)
    for m in matches.values():
        hist[m["home"]].append(m)
        hist[m["away"]].append(m)
    for tid in hist:
        hist[tid].sort(key=lambda m: (m["date"], m["match_id"]))
    return hist


def team_perspective(m: dict, tid: int) -> dict:
    home = m["home"] == tid
    return {
        "date": m["date"],
        "gf": m["hs"] if home else m["as"],
        "ga": m["as"] if home else m["hs"],
        "venue": "home" if home else "away",
        "opp": m["away"] if home else m["home"],
    }


def rolling(persp: list[dict], n: int) -> dict | None:
    """Stats over the last n team matches STRICTLY BEFORE as-of date is
    enforced by the caller slicing persp."""
    w = persp[-n:]
    if not w:
        return None
    return {
        "gf": sum(x["gf"] for x in w) / len(w),
        "ga": sum(x["ga"] for x in w) / len(w),
        "winrate": sum(1 for x in w if x["gf"] > x["ga"]) / len(w),
        "ppg": sum(points_for(x["gf"], x["ga"]) for x in w) / len(w),
        "n": len(w),
    }


def venue_rolling(persp: list[dict], n: int, venue: str) -> dict | None:
    w = [x for x in persp if x["venue"] == venue][-n:]
    if not w:
        return None
    return {
        "gf": sum(x["gf"] for x in w) / len(w),
        "ga": sum(x["ga"] for x in w) / len(w),
        "winrate": sum(1 for x in w if x["gf"] > x["ga"]) / len(w),
        "n": len(w),
    }


def h2h_rolling(persp_self: list[dict], opp_id: int, n: int) -> dict | None:
    """Meetings vs this opponent from the team's own perspective.

    NOTE: uses team-perspective rows only (date, gf, ga) — correct because the
    caller slices strictly-before rows.
    """
    w = [x for x in persp_self if x["opp"] == opp_id][-n:]
    if not w:
        return None
    return {
        "winrate": sum(1 for x in w if x["gf"] > x["ga"]) / len(w),
        "avg_goals": (sum(x["gf"] + x["ga"] for x in w)) / len(w),
        "n": len(w),
    }


def features_for_match(m: dict, hist: dict[int, list[dict]]) -> dict:
    """All features point-in-time as-of m['date'] (exclusive)."""
    def before(tid: int) -> tuple[list[dict], dict | None]:
        rows = [team_perspective(x, tid) for x in hist.get(tid, []) if x["date"] < m["date"]]
        last = rows[-1] if rows else None
        return rows, last

    f: dict = {"match_id": m["match_id"], "date": m["date"].isoformat()}
    n_missing = 0
    for side, tid in (("home", m["home"]), ("away", m["away"])):
        rows, last = before(tid)
        has_hist = 1 if rows else 0
        n_missing += 0 if has_hist else 1
        f[f"{side}_has_history"] = has_hist
        if last is not None:
            f[f"{side}_rest_days"] = (m["date"] - last["date"]).days
        else:
            f[f"{side}_rest_days"] = None
        for n in FORM_WINDOWS:
            r = rolling(rows, n)
            pre = f"{side}_form{n}"
            if r:
                f[f"{pre}_gf"] = r["gf"]
                f[f"{pre}_ga"] = r["ga"]
                f[f"{pre}_winrate"] = r["winrate"]
            else:
                f[f"{pre}_gf"] = f[f"{pre}_ga"] = f[f"{pre}_winrate"] = None
        r10 = rolling(rows, 10)
        f[f"{side}_ppg_10"] = r10["ppg"] if r10 else None
        rv = venue_rolling(rows, VENUE_WINDOW, "home" if side == "home" else "away")
        pre = f"{side}_venue{VENUE_WINDOW}"
        if rv:
            f[f"{pre}_gf"] = rv["gf"]
            f[f"{pre}_ga"] = rv["ga"]
            f[f"{pre}_winrate"] = rv["winrate"]
        else:
            f[f"{pre}_gf"] = f[f"{pre}_ga"] = f[f"{pre}_winrate"] = None
        h2 = h2h_rolling(rows, m["away"] if side == "home" else m["home"], H2H_WINDOW)
        pre = f"{side}_h2h{H2H_WINDOW}"
        if h2:
            f[f"{pre}_winrate"] = h2["winrate"]
            f[f"{pre}_avg_goals"] = h2["avg_goals"]
        else:
            f[f"{pre}_winrate"] = f[f"{pre}_avg_goals"] = None
    f["n_missing_team_history"] = n_missing
    return f


def main() -> int:
    sample_match_ids: set[int] = set()
    for line in open(HERE / "ah025_sample_matches.jsonl"):
        if line.strip():
            sample_match_ids.add(int(json.loads(line)["match_id"]))

    matches = load_matches()
    hist = build_team_history(matches)

    out = 0
    with open(OUT, "w") as fo:
        for mid in sorted(sample_match_ids):
            m = matches.get(mid)
            if m is None:
                # sample match not finished / null score in matches table
                fo.write(json.dumps({"match_id": mid, "date": None, "unavailable": True}) + "\n")
                continue
            fo.write(json.dumps(features_for_match(m, hist), ensure_ascii=False) + "\n")
            out += 1
    print(f"ah1_features: {out} rows written ({len(sample_match_ids) - out} unavailable)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
