#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import sys
sys.path.insert(0, "/root/.openclaw/workspace-coding/aifootballbets")
from afbdb.connection import afb_mysql_connect

conn = afb_mysql_connect(ensure_schema=False)
cur = conn.cursor()
# 揀一場有晒 home/away 唔同線嘅場
cur.execute("""SELECT match_id FROM afb_odds_history_points WHERE market='AH'
GROUP BY match_id HAVING COUNT(DISTINCT line) >= 4 LIMIT 3""")
mids = [r[0] for r in cur.fetchall()]
out = []
for mid in mids:
    cur.execute("""SELECT selection, line, COUNT(*) FROM afb_odds_history_points
        WHERE market='AH' AND match_id=%s GROUP BY selection, line""", (mid,))
    out.append((mid, cur.fetchall()))
# 統計成個表：home 行嘅 line 符號 vs away 行嘅 line 符號
cur.execute("""SELECT selection,
  SUM(CASE WHEN line LIKE '-%' THEN 1 ELSE 0 END) AS neg,
  SUM(CASE WHEN line LIKE '+%' THEN 1 ELSE 0 END) AS pos,
  SUM(CASE WHEN line NOT LIKE '-%' AND line NOT LIKE '+%' THEN 1 ELSE 0 END) AS other
  FROM afb_odds_history_points WHERE market='AH' GROUP BY selection""")
out.append(("sign_stats", cur.fetchall()))
with open("/tmp/ahconv.txt", "w") as f:
    f.write("\n".join(map(str, out)))
print("WROTE /tmp/ahconv.txt")
