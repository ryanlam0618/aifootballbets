#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import sys
sys.path.insert(0, "/root/.openclaw/workspace-coding/aifootballbets")
from afbdb.connection import afb_mysql_connect

conn = afb_mysql_connect(ensure_schema=False)
cur = conn.cursor()
out = []
cur.execute("SELECT selection, COUNT(*) FROM afb_odds_history_points WHERE market='AH' GROUP BY selection")
out.append("selections: " + str(cur.fetchall()))
cur.execute("SELECT line, COUNT(*) FROM afb_odds_history_points WHERE market='AH' GROUP BY line ORDER BY COUNT(*) DESC LIMIT 12")
out.append("top_lines: " + str(cur.fetchall()))
cur.execute("SELECT match_id, bookmaker, selection, line, odds, is_opening FROM afb_odds_history_points WHERE market='AH' LIMIT 4")
out.append("samples: " + str(cur.fetchall()))
cur.execute("SELECT run_id, COUNT(*) FROM afb_odds_history_points WHERE market='AH' GROUP BY run_id")
out.append("runs: " + str(cur.fetchall()))
cur.execute("SELECT COUNT(DISTINCT match_id) FROM afb_odds_history_points WHERE market='AH'")
out.append("distinct_matches: " + str(cur.fetchone()))
with open("/tmp/ahdiag.txt", "w") as f:
    f.write("\n".join(out))
print("WROTE /tmp/ahdiag.txt")
