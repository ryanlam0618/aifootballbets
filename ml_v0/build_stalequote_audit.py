#!/usr/bin/env python3
"""Stale-quote + execution-reality audit (20261206-ah-stalequote-audit-001,
Kris 04:16 approved).

Audits the EXISTING anybook-t6h-001 bets (OOS1+OOS2, EV>=8% consensus combo,
executed at best price) — pure audit, no re-selection. Uses OUR OWN
timestamped odds data (no simulation).

Pre-registered audit items:
  1. Quote-age stratification: chosen best-price quote age = T_chosen −
     T_prev_update (the chosen book's own previous jump in the same
     (match, line, selection) series). Buckets <5m / 5-15m / 15-30m / >30m
     (+ "first_quote" when no previous exists). Bets + ROI per bucket.
  2. Sharp-benchmark deviation: O_best / O_Betfair(book_44, same key, last
     quote <= T_chosen) − 1. Buckets <1% / 1-3% / 3-8% / >8%; missing counted
     into coverage.
  3. Execution-delay backtest (core): re-settle each bet at the chosen book's
     next quote >= T_chosen + Δt for Δt = 5/15/30/60 min; ROI-vs-Δt decay
     curve (signal half-life). No next quote -> expired: use the best price
     among OTHER books with a quote >= T_chosen+Δt, flagged.
  4. Stale-adjusted ROI ladder: (1) naive, (2) drop age>30m, (3) drop
     age>30m OR deviation>8%, (4) stale bets (age>30m) 75% repriced at the
     key's second-highest simultaneous price x 0.99. Each level: bets + ROI +
     match-level bootstrap CI.
  5. CLV: bet price vs Betfair last pre-close quote (exchange odds carry no
     bookmaker vig — stated); positive-CLV proportion.

Pre-registered verdict rules (locked BEFORE running):
  • age<=30m subset ROI >= +5% AND n >= 200 → anybook qualifies as a formal
    execution-route candidate
  • decayed ROI (at Δt=60m, the most decayed point) <= +3% → bet365 remains
    the only route; anybook = "phantom gain"
  • otherwise → report as-is, Kris decides

Discipline: settler reused from anybook-t6h-001 (0 mismatches); all
quote-age/delay computations read only afb_odds_history_points timestamps;
sensitivity all transparent POST-HOC; match-level cluster bootstrap CI.

Output: ml_v0/stalequote_audit_report.json
Run: python3 ml_v0/build_stalequote_audit.py
"""
from __future__ import annotations

import json
import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
IN = HERE / "ah_ab_dataset.jsonl"
PARAMS = {"iterations": 500, "depth": 4, "l2_leaf_reg": 10.0}
SEED = 20261125
STAKE = 100.0
THREADS = 4
N_BOOT = 10000
BETFAIR = "book_44"

FEATS = ["P_odds", "C_odds", "home_xg_for", "home_xg_against",
         "away_xg_for", "away_xg_against", "book", "movement"]
CAT_IDX = [FEATS.index("book")]

_BMAP = json.load(open(HERE / "bookmaker_map.json"))
JUNK = re.compile(_BMAP.get("junk_key_patterns", ["^[-.0-9%]+"])[0])
ANON2NAME = _BMAP.get("anon_to_name", {})
AVG = _BMAP.get("average_key", "average")


def canon_book(b):
    """Canonical anon book key — identical to build_anybook_t6h.py."""
    if b == AVG or JUNK.match(b or ""):
        return None
    if b in ANON2NAME:
        return b
    for a, nm in ANON2NAME.items():
        if nm == b:
            return a
    return b


def main() -> int:
    from catboost import CatBoostClassifier, Pool

    rows = []
    with open(IN) as f:
        for line in f:
            if line.strip():
                r = json.loads(line)
                r["movement_cont"] = float(r["movement"])
                rows.append(r)
    fit = [r for r in rows if r["date"] <= "2024-06-30"]
    oos1 = [r for r in rows if "2024-07-01" <= r["date"] <= "2025-06-30"]
    oos2 = [r for r in rows if "2025-07-01" <= r["date"] <= "2026-06-30"]

    def pool(rs):
        X = np.array([[r.get(f, np.nan) if f != "book" else r["book"] for f in FEATS]
                      for r in rs], dtype=object)
        y = np.array([1 if r["settlement"] == "win" else 0 for r in rs], dtype=np.int32)
        return Pool(X, label=y, cat_features=CAT_IDX, feature_names=FEATS)

    p = dict(PARAMS)
    p.update({"loss_function": "Logloss", "random_seed": SEED, "verbose": False,
              "thread_count": THREADS, "allow_writing_files": False})
    m = CatBoostClassifier(**p)
    m.fit(pool(fit))
    p1 = m.predict_proba(pool(oos1))[:, 1]
    p2 = m.predict_proba(pool(oos2))[:, 1]

    ratio_half = 0.4279  # fit-neutral ratio (same as anybook-t6h-001)

    # ---- rebuild the anybook bets (same code path, OOS1+OOS2 combined) ----
    oos = oos1 + oos2
    pw_all = np.concatenate([p1, p2])
    ko_of = {int(r["match_id"]): datetime.fromisoformat(r["kickoff"]) for r in oos}

    sys.path.insert(0, "/root/.openclaw/workspace/oddsharvester/scripts")
    sys.path.insert(0, "/root/.openclaw/workspace-coding/aifootballbets")
    from afbdb.connection import afb_mysql_connect
    conn = afb_mysql_connect(ensure_schema=False)
    cur = conn.cursor()

    # ---- fetch ALL home -0.25 rows (every book) for OOS matches ----
    # CRITICAL: canonize bookmaker keys EXACTLY like build_anybook_t6h.py
    # (anon dedupe) — the first audit draft used raw keys and reconstructed a
    # DIFFERENT bet set (3,562 vs 2,538 bets, divergent ROI); the verdict was
    # voided and this run redoes the audit on the EXACT original bets.
    series = defaultdict(dict)  # (mid, canon_book) -> {ts_dt: odds}
    ids = sorted(ko_of)
    B = 400
    for i in range(0, len(ids), B):
        q = ",".join(map(str, ids[i:i + B]))
        cur.execute(f"""SELECT match_id, bookmaker, ts, odds
                        FROM afb_odds_history_points
                        WHERE match_id IN ({q})
                          AND market='AH' AND selection='home' AND line='-0.25'""")
        for mid_s, book, ts, odds in cur.fetchall():
            mid = int(str(mid_s))
            if mid not in ko_of:
                continue
            cb = canon_book(str(book))
            if cb is None:
                continue
            ts_dt = ts if isinstance(ts, datetime) else datetime.fromisoformat(str(ts))
            d = series[(mid, cb)]
            # duplicate-ts rule: LAST row wins in fetch order (matches the
            # original build_anybook_t6h.py sequential rule exactly)
            d[ts_dt] = float(odds)
        print(f"series fetch batch {i // B + 1}/{(len(ids) + B - 1) // B}", flush=True)
    print(f"(match,canon_book) series: {len(series)}", flush=True)

    # ---- rebuild bets (identical selection to anybook-t6h-001: canon-deduped
    # books, best = max PRICE, t_chosen = the chosen book's own last-quote ts,
    # and MATCH-MEAN model P — the original used mp[mid] (mean across the
    # match's sample rows), NOT per-row P; per-row P was the source of the
    # 3,522-vs-2,538 bet-count divergence) ----
    mp_match = defaultdict(list)
    for r, pwin in zip(oos, pw_all):
        mp_match[int(r["match_id"])].append(float(pwin))
    mp_mean = {k: float(np.mean(v)) for k, v in mp_match.items()}

    bets = []
    for r, pwin in zip(oos, pw_all):
        mid = int(r["match_id"])
        ko = ko_of[mid]
        cand = {}
        for cb, d in series.items():
            if cb[0] != mid:
                continue
            pre = {t: o for t, o in d.items() if t <= ko - timedelta(hours=6)}
            if not pre:
                continue
            t_last = max(pre)
            cand[cb[1]] = (t_last, pre[t_last])
        if not cand:
            continue
        vals = [o for (t, o) in cand.values()]
        consensus = float(np.median(vals))
        best_book = max(cand, key=lambda cb: cand[cb][1])
        t_chosen, O_best = cand[best_book]
        pw = mp_mean.get(mid)
        if pw is None:
            continue
        ph = (1 - pw) * ratio_half
        pl_ = (1 - pw) * (1 - ratio_half)
        if ph > 0.25:
            continue  # locked combo rule: exclude high half risk (as original)
        ev = pw * (consensus - 1) + ph * (-0.5) - pl_
        # locked combo rules (as original): min odds applies to the CONSENSUS
        # signal price (execution skip handled separately), EV > 0.08, and the
        # execution price must also be >= 1.5
        if consensus < 1.5 or ev <= 0.08 or O_best < 1.5:
            continue
        bets.append({"match_id": mid, "book": best_book, "ko": ko,
                      "season": "oos1_2425" if r["date"] <= "2025-06-30" else "oos2_2526",
                      "t_chosen": t_chosen, "O_best": O_best,
                      "consensus": consensus, "n_books": len(cand),
                      "p_win": pw, "p_half": ph, "p_loss": pl_,
                      "settlement": r["settlement"]})
    print(f"bets rebuilt: {len(bets)} (OOS1+OOS2, canon-dedup, max-price)", flush=True)

    # ---- audit item 1: quote age ----
    for b in bets:
        d = series[(b["match_id"], b["book"])]
        prev = [t for t in d if t < b["t_chosen"]]
        b["t_prev"] = max(prev) if prev else None
        b["quote_age_min"] = ((b["t_chosen"] - b["t_prev"]).total_seconds() / 60
                               if prev else None)

    def age_bucket(a):
        if a is None:
            return "first_quote"
        if a < 5:
            return "<5m"
        if a < 15:
            return "5-15m"
        if a < 30:
            return "15-30m"
        return ">30m"

    def pl_at(b, O_exec):
        if b["settlement"] == "win":
            return STAKE * (O_exec - 1)
        if b["settlement"] == "half_loss":
            return -STAKE * 0.5
        return -STAKE

    def agg(bs):
        staked = STAKE * len(bs)
        pnl = sum(pl_at(b, b["O_best"]) for b in bs)
        return {"n_bets": len(bs), "staked": round(staked, 2), "pnl": round(pnl, 2),
                 "roi": round(pnl / staked, 4) if staked else None}

    def cluster_ci(bs, n_boot=N_BOOT):
        by_m = defaultdict(list)
        for b in bs:
            by_m[b["match_id"]].append(b)
        matches = list(by_m)
        if not matches:
            return None
        pls = [sum(pl_at(b, b["O_best"]) for b in by_m[m]) for m in matches]
        sts = [STAKE * len(by_m[m]) for m in matches]
        rng = np.random.default_rng(SEED)
        boots = np.empty(n_boot)
        done = 0
        while done < n_boot:
            k = min(250, n_boot - done)
            idx = rng.integers(0, len(matches), size=(k, len(matches)))
            pnls = np.array(pls)[idx].sum(axis=1)
            stks = np.array(sts)[idx].sum(axis=1)
            boots[done:done + k] = pnls / stks
            done += k
        lo, hi = np.percentile(boots, [2.5, 97.5])
        return [round(float(lo), 4), round(float(hi), 4)]

    age_dist = defaultdict(lambda: {"n": 0, "pnl": 0.0, "staked": 0.0})
    for b in bets:
        bk = age_bucket(b["quote_age_min"])
        age_dist[bk]["n"] += 1
        age_dist[bk]["pnl"] += pl_at(b, b["O_best"])
        age_dist[bk]["staked"] += STAKE
    age_strat = {k: {"n_bets": v["n"], "pnl": round(v["pnl"], 2),
                      "roi": round(v["pnl"] / v["staked"], 4) if v["staked"] else None}
                  for k, v in sorted(age_dist.items())}

    # ---- audit item 2: Betfair deviation ----
    dev_missing = 0
    for b in bets:
        d44 = series.get((b["match_id"], BETFAIR), {})
        pre44 = [t for t in d44 if t <= b["t_chosen"]]
        if pre44:
            t44 = max(pre44)
            b["O_betfair"] = d44[t44]
            b["dev_vs_betfair"] = b["O_best"] / b["O_betfair"] - 1
        else:
            b["O_betfair"] = None
            b["dev_vs_betfair"] = None
            dev_missing += 1

    def dev_bucket(v):
        if v is None:
            return "missing"
        if v < 0.01:
            return "<1%"
        if v < 0.03:
            return "1-3%"
        if v < 0.08:
            return "3-8%"
        return ">8%"

    dev_dist = defaultdict(lambda: {"n": 0, "pnl": 0.0, "staked": 0.0})
    for b in bets:
        bk = dev_bucket(b["dev_vs_betfair"])
        dev_dist[bk]["n"] += 1
        dev_dist[bk]["pnl"] += pl_at(b, b["O_best"])
        dev_dist[bk]["staked"] += STAKE
    dev_strat = {k: {"n_bets": v["n"], "pnl": round(v["pnl"], 2),
                      "roi": round(v["pnl"] / v["staked"], 4) if v["staked"] else None}
                  for k, v in sorted(dev_dist.items())}

    # ---- audit item 3: execution delay (core) ----
    DELAYS = [5, 15, 30, 60]
    delay_curve = {}
    expired_total = 0
    for dt in DELAYS:
        res = []
        expired = 0
        for b in bets:
            d = series[(b["match_id"], b["book"])]
            tgt = b["t_chosen"] + timedelta(minutes=dt)
            nxt = [t for t in d if t >= tgt]
            if nxt:
                O_exec = d[min(nxt)]
                expired_flag = False
            else:
                # next book with a price at/after tgt
                alts = []
                for (mm, bb), dd in series.items():
                    if mm != b["match_id"] or bb == b["book"]:
                        continue
                    lat = [t for t in dd if t >= tgt]
                    if lat:
                        alts.append(dd[max(lat)])
                if alts:
                    O_exec = max(alts)
                    expired_flag = True
                else:
                    O_exec = b["O_best"]  # nothing available; keep naive
                    expired_flag = True
            expired += 1 if expired_flag else 0
            res.append(pl_at(b, O_exec))
        staked = STAKE * len(res)
        delay_curve[f"dt_{dt}m"] = {"n_bets": len(res),
                                     "pnl": round(sum(res), 2),
                                     "roi": round(sum(res) / staked, 4) if staked else None,
                                     "expired_no_own_quote": expired}
        expired_total += expired
    print(f"delay curve: {delay_curve}", flush=True)

    # ---- audit item 4: stale-adjusted ladder ----
    ladder = {}
    ladder["L1_naive"] = {**agg(bets), "ci95": cluster_ci(bets)}
    clean2 = [b for b in bets if age_bucket(b["quote_age_min"]) != ">30m"]
    ladder["L2_drop_age_gt30m"] = {**agg(clean2), "ci95": cluster_ci(clean2)}
    clean3 = [b for b in clean2 if dev_bucket(b["dev_vs_betfair"]) not in (">8%", "missing")]
    ladder["L3_drop_age30_or_dev8"] = {**agg(clean3), "ci95": cluster_ci(clean3)}
    # L4: stale bets 75% repriced at second-highest simultaneous price x 0.99
    l4_pnl = 0.0
    for b in bets:
        O_exec = b["O_best"]
        if age_bucket(b["quote_age_min"]) == ">30m":
            d = series[(b["match_id"], b["book"])]
            pre = sorted({o for t, o in d.items() if t <= b["t_chosen"]}, reverse=True)
            others = [series[(mm, bb)][max(t for t in dd if t <= b["t_chosen"])]
                      for (mm, bb), dd in series.items()
                      if mm == b["match_id"] and bb != b["book"]
                      and any(t <= b["t_chosen"] for t in dd)]
            second = sorted(pre + others, reverse=True)
            O_reprice = (second[1] if len(second) > 1 else second[0]) * 0.99 if second else b["O_best"]
            # 75% of stake repriced, 25% original
            O_exec = 0.75 * O_reprice + 0.25 * O_exec
        l4_pnl += pl_at(b, O_exec)
    ladder["L4_stale_75pct_reprice_x0.99"] = {
        "n_bets": len(bets), "pnl": round(l4_pnl, 2),
        "staked": round(STAKE * len(bets), 2),
        "roi": round(l4_pnl / (STAKE * len(bets)), 4),
        "ci95": cluster_ci(bets)}

    # ---- audit item 5: CLV ----
    clv_vals = []
    for b in bets:
        d44 = series.get((b["match_id"], BETFAIR), {})
        pre44 = [t for t in d44 if t <= b["ko"]]
        if pre44:
            O_close = d44[max(pre44)]
            clv = b["O_best"] / O_close - 1
            clv_vals.append(clv)
    clv_stats = {
        "n_with_betfair_close": len(clv_vals),
        "coverage": round(len(clv_vals) / len(bets), 4) if bets else None,
        "mean_CLV": round(float(np.mean(clv_vals)), 4) if clv_vals else None,
        "median_CLV": round(float(np.median(clv_vals)), 4) if clv_vals else None,
        "positive_CLV_share": round(float(np.mean([1 if c > 0 else 0 for c in clv_vals])), 4) if clv_vals else None,
        "note": "Betfair Exchange 報價無 bookmaker vig（佣金另計）— CLV 以 exchange close 價為基準，de-vig 不適用",
    }

    # ---- verdict per locked rules ----
    age_le30 = [b for b in bets if age_bucket(b["quote_age_min"]) in ("<5m", "5-15m", "15-30m", "first_quote")]
    age_le30_stats = agg(age_le30)
    roi_60m = delay_curve["dt_60m"]["roi"]
    if age_le30_stats["roi"] is not None and age_le30_stats["roi"] >= 0.05 and age_le30_stats["n_bets"] >= 200:
        verdict = ("any-book 版有資格升級做正式執行路線候選"
                    f"（age<=30m subset ROI {age_le30_stats['roi']:+.2%}, n={age_le30_stats['n_bets']}）")
    elif roi_60m is not None and roi_60m <= 0.03:
        verdict = (f"decay 後 ROI（Δt=60m）{roi_60m:+.2%} ≤ +3% → bet365 版維持唯一執行路線，"
                    "anybook 判『幻影增益』")
    else:
        verdict = (f"中間值：age<=30m ROI {age_le30_stats['roi']:+.2%}（n={age_le30_stats['n_bets']}）、"
                    f"decay@60m {roi_60m:+.2%} — 交 Kris 拍板")

    out = {
        "schema_version": "1.0",
        "task_id": "20261206-ah-stalequote-audit-001",
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "scope": "audit of existing anybook-t6h-001 bets (OOS1+OOS2, EV>=8% consensus combo, best-price exec) — no re-selection",
        "bets_total": len(bets),
        "quote_age_stratification": age_strat,
        "betfair_deviation_stratification": dev_strat,
        "betfair_missing_coverage": dev_missing,
        "execution_delay_curve": delay_curve,
        "stale_adjusted_ladder": ladder,
        "CLV": clv_stats,
        "age_le30_subset": age_le30_stats,
        "verdict_rules_locked": {
            "upgrade": "age<=30m ROI >= +5% AND n >= 200",
            "phantom": "decayed ROI (dt=60m) <= +3% → bet365 唯一路線",
            "middle": "報告如實，交 Kris 拍板",
        },
        "verdict": verdict,
        "limitations": [
            "quote_age 以該 book 上一跳距離計 — feed 採樣間隔唔等於真實報價壽命",
            "Betfair 覆蓋有限時分桶歸 missing",
            "L4 次高價重定價係近似（75%/25% 混合）",
            "CLV 以 exchange close 為基準（無 vig）"
        ],
    }
    with open(HERE / "stalequote_audit_report.json", "w") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print(json.dumps({"bets": len(bets), "age_strat": age_strat, "dev_strat": dev_strat,
                       "delay_curve": delay_curve, "ladder": ladder, "CLV": clv_stats,
                       "verdict": verdict}, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
