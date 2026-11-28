#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Read-only coverage audit for the AH -> AH two-stage plan (task ah-ah-plan-001).

Audits, for market='AH', selection='home', line='-0.25' (API-era
afb_odds_history_points):
  - per (match, canonical book): first/last quote ts, quote count
  - per match: kickoff = match_date + match_time (UTC as stored)
  - T-6h input exists: first quote <= kickoff - 6h
  - T-1h quote exists: first quote <= kickoff - 1h (same-or-later book)
  - movement measurable: both timepoints quoted by the same book
  - per-book / per-season / per-league coverage tables
  - label-loss accounting (matches without a measurable movement label)
Read-only: SELECT only. Writes a local JSON audit artifact (no DB writes).
"""
import json
import sys
import time
from collections import defaultdict
from datetime import datetime, timedelta

sys.path.insert(0, "/root/.openclaw/workspace-coding/aifootballbets")
from afbdb.connection import afb_mysql_connect  # noqa: E402

OUT = "/root/.openclaw/workspace-coding/aifootballbets/ml_v0/audit_ah025_coverage.json"


def log(m):
    print(time.strftime("[%H:%M:%S] ") + str(m), flush=True)


def main():
    t0 = time.time()
    conn = afb_mysql_connect(ensure_schema=False)
    cur = conn.cursor()

    # ---------- step 1: per (match, book) aggregates over the -0.25 home subset ----------
    agg = {}  # mid -> book -> [min_ts, max_ts, n]
    last_id = 0
    BATCH = 100_000
    n_rows = 0
    while True:
        cur.execute(
            "SELECT id, match_id, bookmaker, ts FROM afb_odds_history_points "
            "WHERE market='AH' AND selection='home' AND line='-0.25' AND id > %s "
            "ORDER BY id LIMIT %s", (last_id, BATCH))
        rows = cur.fetchall()
        if not rows:
            break
        for pid, mid, book, ts in rows:
            last_id = pid
            n_rows += 1
            mid = str(mid)
            b = agg.setdefault(mid, {})
            rec = b.setdefault(book, [ts, ts, 0])
            if ts < rec[0]:
                rec[0] = ts
            if ts > rec[1]:
                rec[1] = ts
            rec[2] += 1
    log(f"step1: {n_rows} rows -> {len(agg)} matches with home -0.25 quotes ({time.time()-t0:.0f}s)")

    # ---------- step 2: kickoff + results + league for those matches ----------
    mids = list(agg.keys())
    meta = {}
    B = 1000
    for i in range(0, len(mids), B):
        chunk = mids[i:i + B]
        fmt = ",".join(["%s"] * len(chunk))
        cur.execute(
            "SELECT m.match_id, m.match_date, m.match_time, m.home_score, m.away_score, "
            "COALESCE(c.name, '?') AS league, m.competition_id "
            "FROM matches m LEFT JOIN competitions c ON c.competition_id = m.competition_id "
            "WHERE m.match_id IN (" + fmt + ")", chunk)
        for mid, md, mt, hs, as_, lg, cid in cur.fetchall():
            meta[str(mid)] = {"date": str(md), "time": str(mt) if mt else None,
                              "hs": hs, "as": as_, "league": lg, "cid": cid}
    log(f"step2: meta for {len(meta)}/{len(mids)} matches")

    # kickoff datetime: date + time (fallback 12:00 if time missing)
    kickoff = {}
    n_no_time = 0
    for mid in agg:
        mm = meta.get(mid)
        if not mm:
            continue
        d = mm["date"]
        t = (mm["time"] or "")[:8]
        try:
            ko = datetime.strptime(d + " " + (t if len(t) == 8 else "12:00:00"),
                                   "%Y-%m-%d %H:%M:%S")
            if not mm["time"]:
                n_no_time += 1
        except Exception:
            ko = datetime.strptime(d, "%Y-%m-%d") + timedelta(hours=12)
            n_no_time += 1
        kickoff[mid] = ko
    log(f"kickoff built (no-time fallback used: {n_no_time})")

    # ---------- step 3: per-book 6h/1h coverage + movement measurability ----------
    W6 = timedelta(hours=6)
    W1 = timedelta(hours=1)
    per_book = defaultdict(lambda: {"n_matches": 0, "n_6h": 0, "n_1h": 0, "n_both": 0})
    match_level = {"n_matches": 0, "any_6h": 0, "any_1h": 0,
                   "measurable_any_book": 0, "measurable_median_ok": 0,
                   "has_scores": 0, "label_ok": 0}
    match_rows = []
    for mid, books in agg.items():
        ko = kickoff.get(mid)
        if not ko:
            continue
        mm = meta.get(mid, {})
        mm["match_id"] = mid
        mm["kickoff"] = ko.isoformat()
        mm["has_scores"] = mm.get("hs") is not None and mm.get("as") is not None
        t6, t1 = ko - W6, ko - W1
        any6 = any1 = meas = 0
        book_detail = {}
        for b, (mints, maxts, cnt) in books.items():
            has6 = mints <= t6
            has1 = mints <= t1
            both = has6 and has1
            pb = per_book[b]
            pb["n_matches"] += 1
            pb["n_6h"] += has6
            pb["n_1h"] += has1
            pb["n_both"] += both
            any6 += has6
            any1 += has1
            meas += both
            book_detail[b] = {"has6": bool(has6), "has1": bool(has1), "n": cnt}
        mm["n_books"] = len(books)
        mm["any_6h"] = bool(any6)
        mm["any_1h"] = bool(any1)
        mm["n_books_measurable"] = meas
        mm["measurable"] = meas >= 1
        mm["book_detail"] = book_detail
        match_level["n_matches"] += 1
        match_level["any_6h"] += bool(any6)
        match_level["any_1h"] += bool(any1)
        match_level["measurable_any_book"] += meas >= 1
        match_level["has_scores"] += mm["has_scores"]
        lab = mm["has_scores"] and meas >= 1
        match_level["label_ok"] += lab
        match_rows.append(mm)
    log(f"step3: coverage computed ({time.time()-t0:.0f}s)")

    # ---------- step 4: season / league groupings ----------
    by_season = defaultdict(lambda: {"n": 0, "measurable": 0, "label_ok": 0})
    by_league = defaultdict(lambda: {"n": 0, "measurable": 0, "label_ok": 0})
    for mm in match_rows:
        yr = mm.get("date", "")[:4]
        season = f"{yr}/{str(int(yr)+1)[-2:]}" if mm.get("date", "")[5:7] >= "07" else f"{int(yr)-1}/{yr[-2:]}"
        lg = mm.get("league", "?")
        by_season[season]["n"] += 1
        by_season[season]["measurable"] += mm["measurable"]
        by_season[season]["label_ok"] += (mm["has_scores"] and mm["measurable"])
        by_league[lg]["n"] += 1
        by_league[lg]["measurable"] += mm["measurable"]
        by_league[lg]["label_ok"] += (mm["has_scores"] and mm["measurable"])

    audit = {
        "task": "ah-ah-plan-001 coverage audit (read-only)",
        "generated_at": datetime.utcnow().isoformat() + "Z",
        "definitions": {
            "kickoff": "matches.match_date + match_time (UTC as stored); missing time -> 12:00 fallback",
            "T-6h input": "first quote of the book <= kickoff - 6h",
            "T-1h quote": "first quote of the book <= kickoff - 1h",
            "measurable": "same book quoted at/before both T-6h and T-1h (movement per-book computable)",
        },
        "row_level": {"n_rows_home_minus025": n_rows,
                      "n_matches_with_quotes": len(agg),
                      "n_matches_with_meta": len(meta)},
        "match_level": match_level,
        "per_book": {b: v for b, v in sorted(per_book.items(),
                                             key=lambda x: -x[1]["n_both"])},
        "by_season": dict(sorted(by_season.items())),
        "by_league_top": dict(sorted(by_league.items(),
                                     key=lambda x: -x[1]["n"])[:25]),
    }
    json.dump(audit, open(OUT, "w"), ensure_ascii=False, indent=1, default=str)
    log(f"saved {OUT} ({time.time()-t0:.0f}s)")
    conn.close()


def flush(mid, buf, series):
    pass


if __name__ == "__main__":
    main()
