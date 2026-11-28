#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Ticket T-A: AH home -0.25 coverage sample table builder (task ah-ta-sample-001).

Per the approved plan (docs/reports/planning/AH_to_AH_research_plan_v0.md):

  - per (match, canonical book): P = last quote <= kickoff-6h, C = last quote
    <= kickoff-1h (last-quote<=T semantics; audited reality = sparse two-point
    snapshots, plan section 2.5)
  - movement = C_odds - P_odds; per-match median movement
  - descriptive 4-class movement label (tertile starting point — OFFICIAL
    thresholds are locked in T-B on the training segment only)
  - settlement: home -0.25 real result via the T11 quarter-line convention
    (imported from scripts/backtest_t11_ah.py — single-sourced)
  - pair categories (exhaustive, nothing silently dropped):
      measurable   : P and C both exist on -0.25
      late_entry_C : C exists, P missing (first quote landed after T-6h)
      line_moved   : no -0.25 quote <= T-1h, but the book quotes another
                     AH home line at/before T-1h
      no_quote_C   : no AH home quote <= T-1h at all
  - dedup: exact (match, book, ts) duplicates keep one row; anon/named pairs
    merged per-point (anon preferred at identical ts) per bookmaker_map.json

Boundaries: DB READ-ONLY (keyset pagination); writes limited to repo files.
Ignore HKJC/external platforms (14 canonical books only).
"""
import json
import re
import statistics
import sys
import time
from collections import defaultdict
from datetime import datetime, timedelta

sys.path.insert(0, "/root/.openclaw/workspace-coding/aifootballbets")
sys.path.insert(0, "/root/.openclaw/workspace-coding/aifootballbets/scripts")
from afbdb.connection import afb_mysql_connect  # noqa: E402
from backtest_t11_ah import settle_ah  # noqa: E402  (T11 convention, single-sourced)

PARQUET = "/root/.openclaw/workspace-coding/aifootballbets/ml_v0/dataset_1x2.parquet"
MAP_FILE = "/root/.openclaw/workspace-coding/aifootballbets/ml_v0/bookmaker_map.json"
OUT_PQ = "/root/.openclaw/workspace-coding/aifootballbets/ml_v0/ah025_sample.jsonl"
OUT_MQ = "/root/.openclaw/workspace-coding/aifootballbets/ml_v0/ah025_sample_matches.jsonl"
OUT_RECON = "/root/.openclaw/workspace-coding/aifootballbets/ml_v0/ah025_recon_report.json"
AUDIT = "/root/.openclaw/workspace-coding/aifootballbets/ml_v0/audit_ah025_coverage.json"


def log(m):
    print(time.strftime("[%H:%M:%S] ") + str(m), flush=True)


def is_clean_book(name):
    if name == "average":
        return False
    if "%" in name:
        return False
    if re.fullmatch(r"[-.\d]{7,}", name):
        return False
    return True


def devig3(o_h, o_d, o_a):
    raw = {"home": 1.0 / o_h, "draw": 1.0 / o_d, "away": 1.0 / o_a}
    s = sum(raw.values())
    return {sel: raw[sel] / s for sel in ("home", "draw", "away")}


def parse_kickoff(d, t):
    try:
        ts = str(t or "")[:8]
        if len(ts) == 8:
            return datetime.strptime(str(d) + " " + ts, "%Y-%m-%d %H:%M:%S")
    except Exception:
        pass
    return datetime.strptime(str(d), "%Y-%m-%d") + timedelta(hours=12)


def write_jsonl(path, rows):
    with open(path, "w") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False, default=str) + "\n")


def main():
    t0 = time.time()
    mapping = json.load(open(MAP_FILE))
    anon_to_name = mapping["anon_to_name"]
    name_to_anon = {v: k for k, v in anon_to_name.items()}

    conn = afb_mysql_connect(ensure_schema=False)
    cur = conn.cursor()

    # ---------- matches meta (kickoff / scores / league), full audited scope ----------
    cur.execute("SELECT m.match_id, m.match_date, m.match_time, m.home_score, m.away_score, "
                "COALESCE(c.name, '?') "
                "FROM matches m LEFT JOIN competitions c ON c.competition_id = m.competition_id "
                "WHERE m.status='finished' AND m.home_score IS NOT NULL AND m.away_score IS NOT NULL")
    meta = {}
    for mid, md, mt, hs, as_, lg in cur.fetchall():
        meta[str(mid)] = {"kickoff": parse_kickoff(md, mt), "hs": hs, "as": as_,
                          "league": lg, "date": str(md)}
    log(f"matches meta (phaseB window): {len(meta)}")

    # ---------- pass 1: -0.25 home rows, canonical per-point merge ----------
    raw = {}   # mid -> book -> [(ts, odds, is_opening)]  (explicit setdefault, no nested factories)
    last_id, n_rows = 0, 0
    BATCH = 100_000
    while True:
        cur.execute(
            "SELECT id, match_id, bookmaker, ts, odds, is_opening "
            "FROM afb_odds_history_points WHERE market='AH' AND selection='home' "
            "AND line='-0.25' AND id > %s ORDER BY id LIMIT %s", (last_id, BATCH))
        rows = cur.fetchall()
        if not rows:
            break
        for pid, mid, book, ts, odds, is_op in rows:
            last_id = pid
            n_rows += 1
            mid = str(mid)
            if mid not in meta or not is_clean_book(book):
                continue
            raw.setdefault(mid, {}).setdefault(book, []).append((ts, float(odds), int(is_op)))
    log(f"pass1: {n_rows} -0.25 home rows scanned ({time.time()-t0:.0f}s)")

    # canonical merge (flat structure: mid -> book -> [(ts, odds, is_opening)])
    # named -> anon per-point (anon wins identical ts)
    canon = {}
    dup_removed = defaultdict(int)
    dedup_stats = defaultdict(int)
    for mid, books in raw.items():
        cm = {}
        for book, pts in books.items():
            cm[book] = sorted(pts, key=lambda x: x[0])
        for book, pts in books.items():
            named = anon_to_name.get(book)
            if not named or named not in books:
                continue
            apts = cm.get(book, [])
            mm = {ts: (o, io) for ts, o, io in apts}
            for ts, o, io in books[named]:
                if ts in mm:
                    dup_removed[book] += 1
                else:
                    mm[ts] = (o, io)
            cm[book] = sorted(mm.items(), key=lambda x: x[0])
        # named-without-anon -> file under anon canonical key
        for named in set(anon_to_name.values()):
            if named in books and name_to_anon.get(named):
                anon_key = name_to_anon[named]
                if anon_key not in books:
                    cm.setdefault(anon_key, []).extend(books[named])
                    cm[anon_key] = sorted(cm[anon_key], key=lambda x: x[0])
        # final per-book ts dedup (T-A dedup rule: keep one point per ts)
        for book, pts in cm.items():
            seen = {}
            for ts, o, io in pts:
                if ts not in seen:
                    seen[ts] = (o, io)
                else:
                    dedup_stats[book] += 1
            cm[book] = [(ts, o, io) for ts, (o, io) in sorted(seen.items())]
        canon[mid] = cm
    log(f"canonical merge done; duplicate points removed: {dict(dup_removed)} "
        f"({time.time()-t0:.0f}s)")

    # ---------- per (match, book): P / C + settlement ----------
    W6 = timedelta(hours=6)
    W1 = timedelta(hours=1)
    rows = []
    match_rows = []
    for mid, books in canon.items():
        m = meta.get(mid)
        if not m:
            continue
        ko = m["kickoff"]
        t6, t1 = ko - W6, ko - W1
        hs, as_ = m["hs"], m["as"]
        if hs is None or as_ is None:
            continue
        margin = int(hs) - int(as_)
        outcome = ("win" if margin > 0 else "half_loss" if margin == 0 else "full_loss")
        n_meas = 0
        moves = []
        for book, pts025 in books.items():
            p_odds = p_ts = c_odds = c_ts = None
            for ts, o, io in pts025:
                if ts <= t6:
                    p_odds, p_ts = o, ts   # last quote <= T-6h (no break)
            for ts, o, io in pts025:
                if ts <= t1:
                    c_odds, c_ts = o, ts   # last quote <= T-1h
            has_p = p_odds is not None
            has_c = c_odds is not None
            if has_p and has_c:
                movement = c_odds - p_odds
                pl = settle_ah(margin, -0.25, c_odds)
                n_meas += 1
                moves.append(movement)
                rows.append({
                    "match_id": mid, "book": book, "kickoff": ko.isoformat(),
                    "league": m["league"], "date": m["date"],
                    "P_odds": p_odds, "P_ts": p_ts.isoformat(),
                    "C_odds": c_odds, "C_ts": c_ts.isoformat(),
                    "P_age_h": round((ko - p_ts).total_seconds() / 3600.0, 2),
                    "movement": round(movement, 4),
                    "settlement": outcome, "pl_per_unit": round(pl, 4),
                    "margin": margin,
                })
        match_rows.append({
            "match_id": mid, "kickoff": ko.isoformat(), "league": m["league"],
            "date": m["date"], "margin": margin, "outcome": outcome,
            "n_books": len(books), "n_measurable": n_meas,
            "median_movement": round(statistics.median(moves), 4) if moves else None,
            "measurable": n_meas >= 1,
        })
    log(f"P/C extraction: {len(rows)} measurable per-(match,book) rows "
        f"({time.time()-t0:.0f}s)")

    # ---------- pass 2: other-line scan for line_moved / no_quote_C ----------
    need_check = set()
    late_entry = set()
    for mid, books in canon.items():
        if mid not in meta:
            continue
        t1 = meta[mid]["kickoff"] - W1
        for book, pts025 in books.items():
            has_p = any(ts <= meta[mid]["kickoff"] - W6 for ts, o, io in pts025)
            has_c = any(ts <= t1 for ts, o, io in pts025)
            if has_p and has_c:
                continue            # measurable (already in rows)
            if has_c:
                late_entry.add((mid, book))   # C exists, P missing
                continue
            need_check.add((mid, book))       # no -0.25 quote <= T-1h
    log(f"pair categories before pass2: late_entry_C={len(late_entry)} "
        f"need_other_line_check={len(need_check)}")

    other_C = set()
    last_id, n2 = 0, 0
    while True:
        cur.execute(
            "SELECT id, match_id, bookmaker, line, ts "
            "FROM afb_odds_history_points WHERE market='AH' AND selection='home' "
            "AND id > %s ORDER BY id LIMIT %s", (last_id, BATCH))
        rws = cur.fetchall()
        if not rws:
            break
        for pid, mid, book, line, ts in rws:
            last_id = pid
            n2 += 1
            mid = str(mid)
            if (mid, book) not in need_check:
                continue
            try:
                lv = float(line)
            except Exception:
                continue
            if abs(lv + 0.25) < 0.001:
                continue
            if ts <= meta[mid]["kickoff"] - W1:
                other_C.add((mid, book))
    log(f"pass2 done: {n2} AH home rows scanned; other-line C found for "
        f"{len(other_C)} pairs ({time.time()-t0:.0f}s)")

    # ---------- pair categories (exhaustive over pairs with -0.25 data) ----------
    cat_counts = {"measurable": 0, "late_entry_C": 0,
                  "line_moved": 0, "no_quote_C": 0}
    meas_pairs = {(r["match_id"], r["book"]) for r in rows}
    pair_cat = {}
    for (mid, book) in meas_pairs:
        pair_cat[f"{mid}|{book}"] = "measurable"
        cat_counts["measurable"] += 1
    for (mid, book) in late_entry:
        pair_cat[f"{mid}|{book}"] = "late_entry_C"
        cat_counts["late_entry_C"] += 1
    for (mid, book) in need_check:
        c = "line_moved" if (mid, book) in other_C else "no_quote_C"
        pair_cat[f"{mid}|{book}"] = c
        cat_counts[c] += 1

    # ---------- match-level rollup + descriptive label ----------
    for mr in match_rows:
        mid = mr["match_id"]
        cats = defaultdict(int)
        for book in canon.get(mid, {}):
            k = f"{mid}|{book}"
            cats[pair_cat.get(k, "no_data")] += 1
        mr["cat_measurable"] = cats["measurable"]
        mr["cat_late_entry_C"] = cats["late_entry_C"]
        mr["cat_line_moved"] = cats["line_moved"]
        mr["cat_no_quote_C"] = cats["no_quote_C"]
        if mr["measurable"]:
            mr["match_category"] = "measurable"
        elif cats["late_entry_C"] > 0:
            mr["match_category"] = "late_entry_C"
        elif cats["line_moved"] > 0:
            mr["match_category"] = "line_moved"
        elif cats["no_quote_C"] > 0:
            mr["match_category"] = "no_quote_C"
        else:
            mr["match_category"] = "no_data"

    mv_all = sorted(r["median_movement"] for r in match_rows
                    if r["median_movement"] is not None)
    q33 = q67 = None
    if mv_all:
        q33 = mv_all[int(0.33 * len(mv_all))]
        q67 = mv_all[int(0.67 * len(mv_all))]
    for r in match_rows:
        mv = r["median_movement"]
        if mv is None:
            r["movement_desc_class"] = None
        elif mv <= q33:
            r["movement_desc_class"] = "drop_big"
        elif mv <= 0:
            r["movement_desc_class"] = "drop_small"
        elif mv <= q67:
            r["movement_desc_class"] = "flat"
        else:
            r["movement_desc_class"] = "rise"

    # ---------- reconciliation vs audit ----------
    audit = json.load(open(AUDIT))
    audit_label_ok = audit["match_level"]["label_ok"]
    new_label_ok = sum(1 for r in match_rows if r["measurable"])
    match_cat_accounting = defaultdict(int)
    for r in match_rows:
        match_cat_accounting[r["match_category"]] += 1
    recon = {
        "audit_label_ok": audit_label_ok,
        "builder_label_ok": new_label_ok,
        "diff": new_label_ok - audit_label_ok,
        "n_match_rows": len(match_rows),
        "n_pair_rows": len(rows),
        "pair_category_accounting": cat_counts,
        "match_category_accounting": dict(match_cat_accounting),
        "movement_tertiles_descriptive": {"q33": q33, "q67": q67,
                                          "note": "descriptive starting point only; "
                                                  "official thresholds locked in T-B"},
    }
    log(f"recon: audit_label_ok={audit_label_ok} builder_label_ok={new_label_ok}")

    write_jsonl(OUT_PQ, rows)
    write_jsonl(OUT_MQ, match_rows)
    json.dump(recon, open(OUT_RECON, "w"), ensure_ascii=False, indent=1)
    log(f"saved {OUT_PQ} / {OUT_MQ} / {OUT_RECON}")
    log(f"TOTAL {time.time()-t0:.0f}s")
    conn.close()


if __name__ == "__main__":
    main()
