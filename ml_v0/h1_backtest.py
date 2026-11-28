"""T13 H1 backtest (pre-registered spec, Kris 03:04 approved; zero ML training).

H1 = "多莊同步落價 → 跟注": when >=3 bookmakers simultaneously DROP their odds
on the same 1x2 column, follow the move (back that column).

Pre-registered spec (main's memory log 2026-11-16, NOT tunable):
- signal: the column (home/draw/away) where >=3 books have current < opening
- entry: the MEDIAN current odds of the dropping books on that column
- stake: flat 100/bet (primary) + 1% compounding (reference)
- settlement: the 1x2 result from the matches table
- segments: per year + per entry-odds band (<1.5 .. >6, the longshot band)
- threshold sensitivity grid: >=2/3/4/5 (the main KPI = >=3, the others transparent)
- max drawdown
- data: the API-era rows only (the hover-era excluded per Task A)
- AH secondary variant: the same drop-count rule on the AH line-0.0 home column
  (the line-migration proxy; the AH home at 0.0 = the draw-no-bet settlement)
- H1b (secondary): the CLV proxy = the entry odds vs the final (current) odds of
  the same column's consensus

Outputs: /root/.openclaw/workspace/subagent_results/20261116-afb-h1-backtest.json + the bankroll CSVs.
"""
import json
import os
import sys
from collections import defaultdict

import numpy as np
import pandas as pd

sys.path.insert(0, "/root/.openclaw/workspace-coding/aifootballbets")
import pymysql  # noqa: E402
from afbdb.connection import afb_mysql_connect  # noqa: E402

OUT = "/root/.openclaw/workspace/subagent_results/20261116-afb-h1-backtest.json"
FLAT = 100.0
COMPOUND_FRAC = 0.01
THRESHOLDS = [2, 3, 4, 5]  # the main KPI = 3
CUTOFF_TZ = None
SMOKE = os.environ.get("H1_SMOKE") == "1"


def set_timeouts(conn):
    """main's fix #1: lift the server-side write/read timeout on every connection —
    the 7-failure autopsy: SSCursor slow consumption -> server write buffer full ->
    net_write_timeout (default 60s) -> server kills the connection -> client 2013."""
    c = conn.cursor()
    c.execute("SET SESSION net_write_timeout=3600, net_read_timeout=3600")
    c.close()


def q_df(cur):
    cols = [d[0] for d in cur.description]
    return pd.DataFrame(cur.fetchall(), columns=cols)


def load_series(cur, match_list):
    """The H1 data via PER-MATCH-FRESH-CONNECTION batched queries (the campaign's
    proven stable pattern): each batch = an independent connection + a short query;
    the results accumulated to a JSONL incrementally. No single long-lived
    connection for the SSL/network layer to kill."""
    import pymysql
    out_f = open("/root/.openclaw/workspace-coding/aifootballbets/ml_v0/h1_series.jsonl", "w")
    n_series = 0
    # ROW-COUNT-BASED batching (the numeric-range split was fatally skewed:
    # batch 0 held 99% of rows because match_ids cluster at the low end).
    # The DISTINCT match_id list is small (~18k) and the MUL index on match_id
    # makes each IN-list batch an index-driven lookup, not a full scan.
    cur.execute("""
        SELECT DISTINCT match_id FROM afb_odds_history_points
        WHERE run_id IN ('api_t13_tier1','api_t13_retry','phaseB') AND market='1X2'
    """)
    ids = sorted({r[0] for r in cur.fetchall()}, key=lambda x: int(x))
    # NOTE: do NOT close the passed cursor — main() reuses it after this returns
    n_batches = 40 if SMOKE else 12
    chunk_size = (len(ids) + n_batches - 1) // n_batches
    chunks = [ids[i:i + chunk_size] for i in range(0, len(ids), chunk_size)]
    print(f"matches: {len(ids)} -> {len(chunks)} batches x ~{chunk_size}", flush=True)
    batch_sql = """
        SELECT match_id, bookmaker AS bk, selection AS sel,
               SUBSTRING_INDEX(GROUP_CONCAT(odds ORDER BY ts ASC SEPARATOR '|'), '|', 1) + 0 AS open_o,
               MIN(CASE WHEN is_opening=1 THEN ts END) AS open_t,
               SUBSTRING_INDEX(GROUP_CONCAT(odds ORDER BY ts DESC SEPARATOR '|'), '|', 1) + 0 AS cur_o,
               MAX(ts) AS cur_t,
               COUNT(*) AS n_points,
               MIN(odds) AS path_min, MAX(odds) AS path_max,
               STDDEV_SAMP(odds) AS path_std
        FROM afb_odds_history_points
        WHERE run_id IN ('api_t13_tier1','api_t13_retry','phaseB') AND market='1X2'
          AND match_id IN (%s)
        GROUP BY match_id, bk, sel
    """ % ",".join(["%s"] * chunk_size)
    for bi, chunk in (enumerate(chunks[:1]) if SMOKE else enumerate(chunks)):
        # the fresh connection per batch (the SSL/network layer resets per connection)
        conn = afb_mysql_connect(ensure_schema=False)
        set_timeouts(conn)
        c = conn.cursor()
        c.execute("SET SESSION group_concat_max_len=100000")
        c.close()
        cur = conn.cursor(pymysql.cursors.SSCursor)  # stream rows, no fetchall blow-up
        try:
            cur.execute(batch_sql, tuple(chunk))
            nb = 0
            for r in cur:
                rec = {"match_id": str(r[0]), "book": r[1], "sel": r[2],
                       "open_o": float(r[3]) if r[3] is not None else None,
                       "cur_o": float(r[5]) if r[5] is not None else None,
                       "opening_ts": str(r[4]), "current_ts": str(r[6]),
                       "n_points": int(r[7]),
                       "path_min": float(r[8]) if r[8] is not None else None,
                       "path_max": float(r[9]) if r[9] is not None else None,
                       "path_std": float(r[10]) if r[10] is not None else None}
                out_f.write(json.dumps(rec) + "\n")
                nb += 1
                n_series += 1
            print(f"batch {bi}: {nb} series", flush=True)
        except Exception as exc:
            print(f"batch {bi} FAIL: {str(exc)[:100]}", flush=True)
        finally:
            conn.close()
    out_f.close()
    print(f"series written to JSONL: {n_series}", flush=True)
    return n_series


def h1_signals(piv_cur, piv_open, threshold):
    drops = (piv_cur < piv_open)
    signals = []
    for match_id in piv_cur.index.get_level_values(0).unique():
        try:
            sub_d = drops.xs(match_id, level=0)
            sub_c = piv_cur.xs(match_id, level=0)
        except KeyError:
            continue
        cnt = sub_d.sum(axis=0)
        eligible = cnt[cnt >= threshold]
        if not len(eligible):
            continue
        mx = eligible.max()
        sides = eligible[eligible == mx]
        if len(sides) > 1:
            continue  # the tie: ambiguous signal, skip (conservative, pre-registered)
        side = sides.index[0]
        dropping_books = sub_d.index[sub_d[side]]
        entry = sub_c.loc[dropping_books, side].median()
        signals.append({"match_id": match_id, "side": side, "drop_count": int(mx),
                        "entry": float(entry), "open_t": str(piv_open.xs(match_id, level=0).get(side, ""))})
    return pd.DataFrame(signals)


def settle_1x2(signals, results):
    df = signals.merge(results, on="match_id", how="left")
    df = df.dropna(subset=["hscore", "ascore"])  # unmatched matches cannot settle
    df["result"] = df.apply(lambda r: "home" if r.hscore > r.ascore else
                            ("away" if r.ascore > r.hscore else "draw"), axis=1)
    df["win"] = (df.side == df.result).astype(int)
    df["payout_unit"] = np.where(df.win == 1, df.entry, 0.0)
    df["push"] = 0
    return df


def bankroll_sim(df, flat=100.0, compound_frac=0.01, bank0=10000.0):
    # chronological order by true match date (the old open_t field held odds, not time)
    df = df.sort_values(["match_date", "match_id"]).reset_index(drop=True)
    bank_f, bank_c = bank0, bank0
    peak, maxdd_f = bank0, 0.0
    for _, r in df.iterrows():
        stake_f = flat
        stake_c = bank_c * compound_frac
        ret_f = (r.payout_unit - 1.0) * stake_f if not r.push else 0.0
        ret_c = (r.payout_unit - 1.0) * stake_c if not r.push else 0.0
        bank_f += ret_f
        bank_c += ret_c
        curve_f = bank_f
        peak = max(peak, bank_f)
        maxdd_f = max(maxdd_f, (peak - bank_f) / peak)
    wins = int(df.win.sum())
    n = len(df)
    roi_f = (bank_f - bank0) / (flat * n) if n else 0
    roi_c = (bank_c - bank0) / bank0 if n else 0
    return {"n_bets": n, "wins": wins, "win_rate": round(wins / n, 4) if n else 0,
            "final_flat": round(bank_f, 2), "roi_flat": round(roi_f, 4),
            "final_compound": round(bank_c, 2), "roi_compound": round(roi_c, 4),
            "max_drawdown_flat": round(maxdd_f, 4)}


def main():
    conn = afb_mysql_connect(ensure_schema=False)
    set_timeouts(conn)
    cur = conn.cursor(pymysql.cursors.SSCursor)
    jsonl = "/root/.openclaw/workspace-coding/aifootballbets/ml_v0/h1_series.jsonl"
    load_series(cur, jsonl)
    wide = pd.read_json(jsonl, lines=True)
    wide["match_id"] = wide.match_id.astype(str)

    cur.execute("""SELECT match_id, match_date,
                          home_score AS hscore, away_score AS ascore FROM matches
                   WHERE home_score IS NOT NULL AND away_score IS NOT NULL""")
    results = q_df(cur)
    results["match_id"] = results.match_id.astype(str)

    out = {"spec": {"signal": ">=N books with current < opening on the same 1x2 column",
                    "entry": "median current odds of the dropping books",
                    "stake": "flat 100 + 1% compounding reference",
                    "segments": ["per year", "per entry-odds band"],
                    "thresholds": THRESHOLDS, "main_kpi": 3,
                    "tie_rule": "skip when 2+ columns tie on the max drop count",
                    "data": "API-era rows only; hover-era excluded (Task A)"},
           "thresholds": {}}
    all_bets = {}
    for th in THRESHOLDS:
        sig = h1_signals(wide.pivot_table(index=["match_id", "bk"], columns="sel",
                                          values="cur_o", aggfunc="first"),
                         wide.pivot_table(index=["match_id", "bk"], columns="sel",
                                          values="open_o", aggfunc="first"), th)
        if not len(sig):
            out["thresholds"][str(th)] = {"n_signals": 0}
            all_bets[th] = pd.DataFrame()
            continue
        bets = settle_1x2(sig, results)
        bets["year"] = bets.match_date.astype(str).str[:4]  # true match year
        sim = bankroll_sim(bets)
        per_year = {y: {"n_bets": bankroll_sim(grp)["n_bets"], "win_rate": bankroll_sim(grp)["win_rate"],
                        "roi_flat": bankroll_sim(grp)["roi_flat"]}
                    for y, grp in bets.groupby("year")}
        bins = [0, 1.5, 2, 2.5, 3, 4, 6, 100]
        labels = ["<1.5", "1.5-2", "2-2.5", "2.5-3", "3-4", "4-6", ">6"]
        bets["odds_band"] = pd.cut(bets.entry, bins=bins, labels=labels)
        per_band = {str(b): {"n_bets": bankroll_sim(grp)["n_bets"], "win_rate": bankroll_sim(grp)["win_rate"],
                             "roi_flat": bankroll_sim(grp)["roi_flat"]}
                    for b, grp in bets.groupby("odds_band", observed=True)}
        out["thresholds"][str(th)] = {"n_signals": len(sig), **sim, "per_year": per_year, "per_odds_band": per_band}
        all_bets[th] = bets
        print(f"threshold {th}: signals={len(sig)} bets={sim['n_bets']} win={sim['win_rate']} "
              f"roi_flat={sim['roi_flat']} final={sim['final_flat']}")

    # the AH secondary: the line-0.0 home column drop rule (the draw = push)
    cur.execute("""
        WITH pts AS (
          SELECT match_id, bookmaker AS bk, line, ts, odds, is_opening
          FROM afb_odds_history_points
          WHERE run_id IN ('api_t13_tier1','api_t13_retry','phaseB') AND market='AH'
            AND ABS(CAST(line AS DECIMAL(6,2))) < 0.001
        ),
        ranked AS (
          SELECT p.*, ROW_NUMBER() OVER (PARTITION BY match_id, bk ORDER BY ts DESC, is_opening DESC) AS rn,
                 MAX(CASE WHEN is_opening=1 THEN odds END) OVER (PARTITION BY match_id, bk) AS open_o
          FROM pts p
        )
        SELECT match_id, bk, open_o, odds AS cur_o
        FROM ranked WHERE rn=1
    """)
    ah = q_df(cur)
    print(f"AH line-0 series: {len(ah)}")
    ah["match_id"] = ah.match_id.astype(str)
    ah["drop"] = ah.cur_o < ah.open_o
    cnt = ah.groupby("match_id").agg(drop_count=("drop", "sum"), n_books=("bk", "nunique"),
                                     entry=("cur_o", "median")).reset_index()
    ah_sig = cnt[cnt.drop_count >= 3]
    bets = ah_sig.merge(results, on="match_id", how="left")
    bets["result"] = bets.apply(lambda r: "home" if r.hscore > r.ascore else
                                ("away" if r.ascore > r.hscore else "draw"), axis=1)
    bets["outcome"] = bets.result.map({"home": "win", "draw": "push", "away": "lose"})
    bets["win"] = (bets.outcome == "win").astype(int)
    bets["push"] = (bets.outcome == "push").astype(int)
    bets["payout_unit"] = np.where(bets.outcome == "win", bets.entry, 0.0)  # push pays 0 stake return
    sim_ah = bankroll_sim(bets)
    out["ah_secondary"] = {"n_signals": len(ah_sig), **sim_ah,
                           "note": "the line-0.0 home odds drop rule; the draw = push (the line-migration proxy)"}
    print(f"AH secondary: signals={len(ah_sig)} win={sim_ah['win_rate']} roi={sim_ah['roi_flat']}")

    # H1b: the CLV proxy — the entry odds vs the closing consensus
    clv = []
    piv_cur_all = wide.pivot_table(index=["match_id", "bk"], columns="sel", values="cur_o", aggfunc="first")
    med = piv_cur_all.groupby(level=0).median()
    for th in THRESHOLDS:
        bets = all_bets.get(th)
        if bets is None or not len(bets):
            continue
        bets2 = bets.merge(med.rename(columns={"home": "cl_home", "draw": "cl_draw", "away": "cl_away"}),
                           on="match_id", how="left")
        bets2["cl"] = bets2.apply(lambda r: r.get(f"cl_{r.side}"), axis=1)
        bets2["clv_pct"] = (bets2.entry - bets2.cl) / bets2.cl
        clv.append({"threshold": th, "n": int(bets2.clv_pct.notna().sum()),
                    "mean_clv_pct": round(float(bets2.clv_pct.mean()), 4),
                    "median_clv_pct": round(float(bets2.clv_pct.median()), 4)})
    out["h1b_clv_proxy"] = clv

    json.dump(out, open(OUT, "w"), ensure_ascii=False, indent=1)
    print(f"\nartifact -> {OUT}")
    for th in THRESHOLDS:
        bets = all_bets.get(th)
        if bets is not None and len(bets):
            bets.to_csv(f"/root/.openclaw/workspace/subagent_results/20261116-afb-h1-backtest_th{th}.csv", index=False)
    print("CSVs written")


if __name__ == "__main__":
    main()
