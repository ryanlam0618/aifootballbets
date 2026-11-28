#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AH line 語義驗證 v2：固定單一 bookmaker，睇 home/away ladder 互補性"""
import sys
sys.path.insert(0, "/root/.openclaw/workspace-coding/aifootballbets")
from afbdb.connection import afb_mysql_connect

conn = afb_mysql_connect(ensure_schema=False)
cur = conn.cursor()
mid = "10002537"
# 揀呢場最多 row 嘅 bookmaker
cur.execute("""SELECT bookmaker, COUNT(*) FROM afb_odds_history_points
WHERE market='AH' AND match_id=%s GROUP BY bookmaker ORDER BY 2 DESC LIMIT 1""", (mid,))
book = cur.fetchone()[0]
out = [("match/book", (mid, book))]

# 呢個 book 嘅全部 series：opening + latest
cur.execute("""SELECT selection, line,
  SUBSTRING_INDEX(GROUP_CONCAT(odds ORDER BY ts ASC SEPARATOR '|'), '|', 1) AS first_odds,
  SUBSTRING_INDEX(GROUP_CONCAT(odds ORDER BY ts DESC SEPARATOR '|'), '|', 1) AS last_odds,
  COUNT(*)
  FROM afb_odds_history_points WHERE market='AH' AND match_id=%s AND bookmaker=%s
  GROUP BY selection, line""", (mid, book))
ladder = {}
for sel, line, fo, lo, cnt in cur.fetchall():
    ladder[(sel, line)] = (float(fo), float(lo), cnt)
out.append(("ladder_entries", len(ladder)))

# 補充測試：同 book 下三種配對嘅互補性（用 latest）
tests = []
for L in ("-1.5", "-1.0", "-0.5", "0.0", "0.5", "1.0", "1.5"):
    h_same = ladder.get(("home", L))
    a_same = ladder.get(("away", L))
    if h_same and a_same:
        inv = 1 / h_same[1] + 1 / a_same[1]
        tests.append(("same", L, h_same[1], a_same[1], round(inv, 3)))
    Lm = L[1:] + "-" if L.startswith("-") else ("+" + L if not L.startswith("-") else L)
    Lm = Lm if L != "0.0" else "0.0"
    a_mir = ladder.get(("away", Lm))
    if h_same and a_mir:
        inv = 1 / h_same[1] + 1 / a_mir[1]
        tests.append(("mirror", L, h_same[1], a_mir[1], round(inv, 3)))
out.append(("complement_tests (mode, L, home_latest, away_latest, 1/h+1/a)", tests))
out.append(("result_10002537", "home 3 - 0 away（home 大勝）"))
# 開盤價版本再驗一次（避免 latest 時間錯位）
tests2 = []
for L in ("-1.5", "0.0", "1.5"):
    h_same = ladder.get(("home", L))
    a_same = ladder.get(("away", L))
    if h_same and a_same:
        inv = 1 / h_same[0] + 1 / a_same[0]
        tests2.append((L, h_same[0], a_same[0], round(inv, 3)))
out.append(("opening_complement (L, home_open, away_open, inv)", tests2))
with open("/tmp/ahpair2.txt", "w") as f:
    f.write("\n".join(map(str, out)))
print("WROTE /tmp/ahpair2.txt")
