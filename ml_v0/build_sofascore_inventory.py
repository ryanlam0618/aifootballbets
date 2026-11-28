#!/usr/bin/env python3
"""SofaScore DB inventory + sample coverage alignment (ah-se-sofascore-inventory-001).

Kris 01:00 instruction via main: inventory the SofaScore data in the DB and
answer "what is usable for the ML system?" — inventory + feasibility ONLY,
no modelling.

Outputs:
  ml_v0/sofascore_inventory_report.json
Run: python3 ml_v0/build_sofascore_inventory.py
"""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, "/root/.openclaw/workspace/oddsharvester/scripts")
sys.path.insert(0, "/root/.openclaw/workspace-coding/aifootballbets")

from afbdb.connection import afb_mysql_connect  # noqa: E402

HERE = Path(__file__).resolve().parent
OUT = HERE / "sofascore_inventory_report.json"

PER_MATCH_TABLES = {
    "match_incidents": "incident_id",
    "match_statistics": "stat_id",
    "match_shotmap": "shot_id",
    "match_player_stats": "player_stat_id",
    "match_lineups": "lineup_id",
    "match_momentum": "momentum_id",
    "match_average_positions": "avg_pos_id",
    "match_best_players": "best_player_id",
    "match_h2h": "h2h_id",
    "match_votes": "vote_id",
    "afb_team_rolling_xg": "team_id",
}


def season_label(year_start: int, year_end: int) -> str:
    return f"{year_start}-{str(year_end)[2:]}"


def main() -> int:
    conn = afb_mysql_connect(ensure_schema=False)
    cur = conn.cursor()

    report: dict = {"schema_version": "1.0",
                    "created_at": None,
                    "tables": {}, "sample_coverage": {}, "quality": {},
                    "sample_season_league": {}, "classification": {}, "candidates": []}

    # ---- sample match ids ----
    sample_ids: list[int] = []
    sample_meta: dict[int, dict] = {}
    with open(HERE / "ah025_sample_matches.jsonl") as f:
        for line in f:
            if line.strip():
                d = json.loads(line)
                sample_ids.append(int(d["match_id"]))
                sample_meta[int(d["match_id"])] = d
    n_sample = len(sample_ids)

    # sample matches season/league breakdown (from matches + seasons)
    id_list = ",".join(map(str, sample_ids))
    cur.execute(
        f"""SELECT m.match_id, m.competition_id, c.name, s.year_start, s.year_end
            FROM matches m
            LEFT JOIN competitions c ON c.competition_id=m.competition_id
            LEFT JOIN seasons s ON s.season_id=m.season_id
            WHERE m.match_id IN ({id_list})"""
    )
    sl = defaultdict(int)
    meta = {}
    for mid, comp_id, comp_name, ys, ye in cur.fetchall():
        key = (comp_name or f"comp_{comp_id}", season_label(ys, ye) if ys else "unknown")
        sl[key] += 1
        meta[mid] = key
    report["sample_total"] = n_sample
    report["sample_season_league"] = {f"{k[0]}|{k[1]}": v for k, v in sorted(sl.items())}

    # ---- per-table global stats + sample coverage ----
    def batched(ids, n=1000):
        for i in range(0, len(ids), n):
            yield ids[i:i + n]

    for t, pk in PER_MATCH_TABLES.items():
        cur.execute(f"SELECT COUNT(*), COUNT(DISTINCT match_id) FROM {t}")
        nrows, nmatches = cur.fetchone()
        entry = {"rows": int(nrows), "distinct_match_id": int(nmatches)}
        # sample coverage
        cov = 0
        cov_by_sl = defaultdict(int)
        for batch in batched(sample_ids):
            q = ",".join(map(str, batch))
            cur.execute(f"SELECT DISTINCT match_id FROM {t} WHERE match_id IN ({q})")
            hit = {r[0] for r in cur.fetchall()}
            cov += len(hit)
            for mid in hit:
                if mid in meta:
                    cov_by_sl[meta[mid]] += 1
        entry["sample_covered"] = int(cov)
        entry["sample_coverage_rate"] = round(cov / n_sample, 4)
        entry["sample_covered_by_season_league"] = {
            f"{k[0]}|{k[1]}": v for k, v in sorted(cov_by_sl.items())}
        report["tables"][t] = entry
        print(f"{t}: rows={nrows} matches={nmatches} sample_cov={cov}/{n_sample}")

    # ---- season range of per-match tables (via matches join) ----
    for label, tbl, alias in (("incidents", "match_incidents", "i"),
                              ("lineups", "match_lineups", "l"),
                              ("shotmap", "match_shotmap", "s"),
                              ("statistics", "match_statistics", "st")):
        cur.execute(f"""SELECT MIN(m.match_date), MAX(m.match_date)
                       FROM {tbl} {alias} JOIN matches m ON m.match_id={alias}.match_id""")
        lo, hi = cur.fetchone()
        report[f"{label}_date_range"] = [str(lo), str(hi)] if lo else None

    # ---- quality: null completeness for candidate fields ----
    quality = {}
    cur.execute("""SELECT COUNT(*), SUM(xg IS NULL), SUM(xgot IS NULL), SUM(player_x IS NULL)
                   FROM match_shotmap""")
    n, xg_null, xgot_null, px_null = cur.fetchone()
    quality["match_shotmap"] = {"rows": int(n), "xg_null": int(xg_null or 0),
                                 "xgot_null": int(xgot_null or 0), "player_x_null": int(px_null or 0)}
    cur.execute("""SELECT COUNT(*), SUM(stat_name IS NULL), SUM(home_value_num IS NULL), SUM(away_value_num IS NULL)
                   FROM match_statistics""")
    n, sn, hv, av = cur.fetchone()
    cur.execute("SELECT stat_name, COUNT(*) FROM match_statistics GROUP BY stat_name ORDER BY 2 DESC LIMIT 20")
    stats_names = {r[0]: int(r[1]) for r in cur.fetchall()}
    quality["match_statistics"] = {"rows": int(n), "stat_name_null": int(sn or 0),
                                    "home_value_num_null": int(hv or 0),
                                    "away_value_num_null": int(av or 0),
                                    "top_stat_names": stats_names}
    cur.execute("""SELECT incident_type, COUNT(*) FROM match_incidents GROUP BY incident_type ORDER BY 2 DESC LIMIT 12""")
    quality["match_incidents_types"] = {r[0]: int(r[1]) for r in cur.fetchall()}
    cur.execute("""SELECT COUNT(*), SUM(rating IS NULL), SUM(minutes_played IS NULL), SUM(is_starter IS NULL)
                   FROM match_lineups""")
    n, rn, mp, st = cur.fetchone()
    quality["match_lineups"] = {"rows": int(n), "rating_null": int(rn or 0),
                                 "minutes_played_null": int(mp or 0), "is_starter_null": int(st or 0)}
    cur.execute("""SELECT COUNT(*), SUM(rolling_xg_for IS NULL), SUM(n_history IS NULL) FROM afb_team_rolling_xg""")
    n, rx, nh = cur.fetchone()
    quality["afb_team_rolling_xg"] = {"rows": int(n), "rolling_xg_for_null": int(rx or 0),
                                       "n_history_null": int(nh or 0)}
    cur.execute("""SELECT COUNT(*), SUM(fetched_at IS NULL), SUM(home_percentage IS NULL) FROM match_votes""")
    n, fa, hp = cur.fetchone()
    quality["match_votes"] = {"rows": int(n), "fetched_at_null": int(fa or 0),
                               "home_percentage_null": int(hp or 0)}
    # votes fetch timing vs kickoff (pre-match usability)
    cur.execute("""SELECT COUNT(*), SUM(v.fetched_at >= m.match_date) 
                   FROM match_votes v JOIN matches m ON m.match_id=v.match_id""")
    n2, after_ko = cur.fetchone()
    quality["match_votes_timing"] = {"rows": int(n2), "fetched_at_on_or_after_matchdate": int(after_ko or 0)}
    # incidents date range retry (rowcount misuse above)
    cur.execute("""SELECT MIN(m.match_date), MAX(m.match_date)
                   FROM match_incidents i JOIN matches m ON m.match_id=i.match_id""")
    lo, hi = cur.fetchone()
    report["incidents_date_range"] = [str(lo), str(hi)]
    report["quality"] = quality

    # team-id join check: sample matches' teams in teams table
    cur.execute(f"""SELECT COUNT(DISTINCT m.home_team_id), COUNT(DISTINCT m.away_team_id)
                    FROM matches m WHERE m.match_id IN ({id_list})""")
    ht, at = cur.fetchone()
    cur.execute(f"""SELECT COUNT(DISTINCT t.team_id) FROM teams t
                    WHERE t.team_id IN (
                      SELECT m.home_team_id FROM matches m WHERE m.match_id IN ({id_list})
                      UNION
                      SELECT m.away_team_id FROM matches m WHERE m.match_id IN ({id_list}))""")
    joined = cur.fetchone()[0]
    report["team_join"] = {"distinct_home_teams": int(ht), "distinct_away_teams": int(at),
                            "joined_to_teams_table": int(joined)}

    # empty pre-match tables
    report["empty_tables"] = {"standings": 0, "team_rankings": 0, "player_season_stats": 0}

    # ---- classification + candidate list ----
    report["classification"] = {
        "post_match_only": {
            "match_statistics": "shots/possession/corners etc per team — rolling past-N features only",
            "match_incidents": "goals/cards timeline — rolling past-N cards/goals features",
            "match_shotmap": "xG/xGOT per shot — rolling xG for/against (NOTE afb_team_rolling_xg already exists)",
            "match_player_stats": "per-player per-match stats — sparse (20k rows), team-aggregate rolling only",
            "match_momentum": "in-match momentum curve — rolling aggregate only",
            "match_average_positions": "tactical avg positions — post-match, weak pre-match signal, low priority",
            "match_best_players": "post-match ratings — rolling player-quality proxy possible",
        },
        "pre_match_usable": {
            "match_lineups": "CAUTION: row contains post-match stats (goals/rating) — only lineup STRUCTURE (starter count, formation via position_category, captain) is pre-match; publication timing not recorded, so assume 'announced ~1h before KO' but fetched-at unknown",
            "match_votes": "fan votes — fetched_at recorded; usable only if fetched before kickoff (timing check in quality)",
            "match_h2h": "SofaScore's own h2h snapshot — content is pre-match by nature (aggregate of PAST meetings), but snapshot fetched post-hoc; equivalent features already in A1 (own h2h5)",
        },
        "empty_unusable": {"standings": "0 rows — position/points features unavailable",
                            "team_rankings": "0 rows",
                            "player_season_stats": "0 rows"},
    }

    report["candidates"] = [
        {"feature": "rolling_xg_for/against (team, last N)",
         "source": "match_shotmap.xg (or ready-made afb_team_rolling_xg 21,194 rows)",
         "pit": "POST-MATCH rolling (as-of previous matches)",
         "coverage": f"check sample_coverage.match_shotmap",
         "signal": "HIGH — xG is the strongest non-price football signal; A1 didn't use it"},
        {"feature": "rolling shots/shots-on-target/corners/possession (team last 5/10)",
         "source": "match_statistics (376,876 rows, home_value_num/away_value_num)",
         "pit": "POST-MATCH rolling",
         "coverage": "see sample_coverage",
         "signal": "MEDIUM — correlated with xG"},
        {"feature": "rolling cards (yellows/reds) + fouls (team last 5/10)",
         "source": "match_incidents (incident_type/card_type)",
         "pit": "POST-MATCH rolling",
         "coverage": "see sample_coverage",
         "signal": "LOW-MEDIUM — discipline proxies"},
        {"feature": "rolling goals scored/conceded timeline precision (minute-level)",
         "source": "match_incidents minute+period",
         "pit": "POST-MATCH rolling",
         "coverage": "see sample_coverage",
         "signal": "LOW — A1 already has goals via matches table"},
        {"feature": "lineup structure: starters, formation, captain presence",
         "source": "match_lineups (1.83M rows; is_starter, position_category, is_captain)",
         "pit": "PRE-MATCH usable (structure only; must strip post-match stat columns)",
         "coverage": "see sample_coverage.match_lineups",
         "signal": "MEDIUM-LOW — late lineup news is largely priced in by close"},
        {"feature": "fan sentiment (vote shares)",
         "source": "match_votes (22,949 rows)",
         "pit": "PRE-MATCH only where fetched_at < kickoff",
         "coverage": "see sample_coverage.match_votes + timing check",
         "signal": "LOW — crowd sentiment usually follows price"},
        {"feature": "player-quality proxy (rolling avg top-player rating)",
         "source": "match_best_players / match_lineups.rating",
         "pit": "POST-MATCH rolling",
         "coverage": "match_best_players only 15,170 rows — sparse",
         "signal": "MEDIUM-LOW"},
    ]

    from datetime import datetime, timezone
    report["created_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with open(OUT, "w") as f:
        json.dump(report, f, ensure_ascii=False, indent=1)
    print("report written:", OUT)
    return 0


if __name__ == "__main__":
    sys.exit(main())
