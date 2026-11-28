#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""驗證 AH line 語義：同一 line 字串下 (home,away) 係咪互補市場（1/o1 + 1/o2 ≈ 1.05-1.1）"""
import sys
sys.path.insert(0, "/root/.openclaw/workspace-coding/aifootballbets")
from afbdb.connection import afb_mysql_connect

conn = afb_mysql_connect(ensure_schema=False)
cur = conn.cursor()
# 揀一場：攞 (home,'-1.5') (away,'-1.5') (home,'1.5') (away,'1.5') (home,'0.0') (away,'0.0') 嘅最新價
cur.execute("""SELECT match_id FROM afb_odds_history_points WHERE market='AH'
GROUP BY match_id HAVING COUNT(DISTINCT line) >= 6 LIMIT 1""")
mid = cur.fetchone()[0]
out = [("match", mid)]
cur.execute("""SELECT p.selection, p.line, p.odds FROM afb_odds_history_points p
JOIN (SELECT match_id, selection, line, MAX(ts) mts FROM afb_odds_history_points
      WHERE market='AH' AND match_id=%s GROUP BY selection, line) x
ON p.match_id=x.match_id AND p.selection=x.selection AND p.line=x.line AND p.ts=x.mts
WHERE p.market='AH' AND p.match_id=%s AND p.line IN ('-2.0','-1.5','-1.0','-0.5','0.0','0.5','1.0','1.5','2.0')""",
            (mid, mid))
pairs = {}
for r in cur.fetchall():
    pairs[(r[0], r[1])] = float(r[2])
out.append(("latest_odds", pairs))
# 互補測試：interpretation (a) 同 (b)
tests = []
for L in ("-1.5", "1.5", "0.0", "1.0"):
    hk, ak = ("home", L), ("away", L)
    if hk in pairs and ak in pairs:
        inv = 1 / pairs[hk] + 1 / pairs[ak]
        tests.append((L, pairs[hk], pairs[ak], round(inv, 3)))
out.append(("complement_tests_same_string (L, home_odds, away_odds, 1/h+1/a):", tests))
# interpretation (b): (home,'-1.5') vs (away,'1.5') 互補
for L, Lm in (("-1.5", "1.5"), ("1.5", "-1.5"), ("-2.0", "2.0")):
    hk, ak = ("home", L), ("away", Lm)
    if hk in pairs and ak in pairs:
        inv = 1 / pairs[hk] + 1 / pairs[ak]
        out.append((f"mirror_test (home,{L}) vs (away,{Lm}): {pairs[hk]} / {pairs[ak]} inv={round(inv,3)}"))
# 加返賽果對照（邊個解釋先令勝負合理）
cur.execute("SELECT home_score, away_score FROM matches WHERE match_id=%s", (mid,))
out.append(("result", cur.fetchone()))
with open("/tmp/ahpair.txt", "w") as f:
    f.write("\n".join(map(str, out)))
print("WROTE /tmp/ahpair.txt")
