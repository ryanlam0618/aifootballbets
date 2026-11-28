#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Merge AH checkpoint bets -> analyze -> artifact."""
import json, time
from collections import defaultdict

LOG = "/root/.openclaw/workspace-coding/aifootballbets/ml_v0/ah_merge.log"
OUT = "/root/.openclaw/workspace/subagent_results/20261116-afb-ah-backtest.json"
CKPT = "/root/.openclaw/workspace-coding/aifootballbets/ml_v0/ah_bets.jsonl"

def log(m):
    print(time.strftime("[%H:%M:%S] ") + str(m), flush=True)
    with open(LOG, "a") as f:
        f.write(time.strftime("[%H:%M:%S] ") + str(m) + "\n")

def analyze(bets, label):
    if not bets:
        return {"label": label, "bets": 0}
    n = len(bets)
    wins = sum(1 for b in bets if b["win"])
    pnl = sum(b["profit"] for b in bets)
    by_league = defaultdict(lambda: [0, 0, 0.0])
    by_line = defaultdict(lambda: [0, 0, 0.0])
    by_year = defaultdict(float)
    by_side = defaultdict(lambda: [0, 0, 0.0])
    for b in bets:
        by_league[b["league"]][0] += 1
        by_league[b["league"]][1] += 1 if b["win"] else 0
        by_league[b["league"]][2] += b["profit"]
        by_line[b["line"]][0] += 1
        by_line[b["line"]][1] += 1 if b["win"] else 0
        by_line[b["line"]][2] += b["profit"]
        by_year[b["date"][:4]] += b["profit"]
        side = b.get("sel") or b.get("dropped")
        by_side[side][0] += 1
        by_side[side][1] += 1 if b["win"] else 0
        by_side[side][2] += b["profit"]
    leagues = sorted(({k: {"bets": v[0], "wins": v[1], "pnl": round(v[2], 0),
                           "roi": round(v[2] / (v[0] * 100), 4)} for k, v in by_league.items()}).items(),
                     key=lambda x: x[1]["pnl"])
    streak = cur_s = 0
    for b in sorted(bets, key=lambda x: x["date"]):
        cur_s = cur_s + 1 if not b["win"] else 0
        streak = max(streak, cur_s)
    return {"label": label, "bets": n, "wins": wins, "win_rate": round(wins / n, 4),
            "roi": round(pnl / (n * 100), 4), "final_flat_1w": round(10000 + pnl, 0),
            "max_single_win": max(b["profit"] for b in bets),
            "max_single_loss": min(b["profit"] for b in bets),
            "max_losing_streak": streak,
            "worst8_leagues": [(k, v["bets"], v["pnl"], v["roi"]) for k, v in leagues[:8]],
            "best8_leagues": [(k, v["bets"], v["pnl"], v["roi"]) for k, v in leagues[-8:]],
            "by_side": {k: {"bets": v[0], "win_rate": round(v[1] / v[0], 4), "pnl": round(v[2], 0)}
                        for k, v in sorted(by_side.items())},
            "top_lines": sorted(((k, v[0], round(v[1] / v[0], 4), round(v[2], 0))
                                 for k, v in by_line.items()), key=lambda x: -x[1])[:12],
            "pnl_by_year": {k: round(v, 0) for k, v in sorted(by_year.items())}}

def main():
    h1, h2 = [], []
    with open(CKPT) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            b = json.loads(line)
            (h1 if b["kind"] == "h1" else h2).append(b)
    log(f"loaded h1={len(h1)} h2={len(h2)}")
    seen = set()
    dedup = []
    for lst in (h1, h2):
        for b in lst:
            k = (b["kind"], b["match"], b["line"], b.get("sel") or b.get("dropped"), b["entry"], b["profit"])
            kk = str(k)
            if kk in seen:
                continue
            seen.add(kk)
            dedup.append(b)
    h1 = [b for b in dedup if b["kind"] == "h1"]
    h2 = [b for b in dedup if b["kind"] == "h2"]
    log(f"dedup h1={len(h1)} h2={len(h2)}")

    summary = {"task": "20261116-afb-ah-backtest", "status": "completed",
               "generated_at": time.strftime("%F %T"),
               "note": "AH market: (home,L)&(away,L) same string = complementary (verified); quarter lines skipped; pushes refunded & excluded",
               "spec": {"signal": ">=3 books latest<opening same (match,line,selection)",
                        "h1": "bet dropping selection @ median latest among droppers",
                        "h2": "bet opposite side (same line string) @ median latest across its books",
                        "stake": "flat 100 (1% of 10k)"},
               "h1": analyze(h1, "AH H1 follow drops (>=3)"),
               "h2": analyze(h2, "AH H2 fade drops (>=3)")}
    with open(OUT, "w") as f:
        json.dump(summary, f, ensure_ascii=False, indent=1)
    log("ARTIFACT: " + OUT)
    for side in ("h1", "h2"):
        a = summary[side]
        log(f"{side}: bets={a['bets']} winrate={a['win_rate']} roi={a['roi']} final={a['final_flat_1w']} "
            f"maxwin={a['max_single_win']} maxloss={a['max_single_loss']} streak={a['max_losing_streak']}")
        log(f"{side} by_side: {a['by_side']}")
        log(f"{side} worst3: {a['worst8_leagues'][:3]} best3: {a['best8_leagues'][-3:]}")

if __name__ == "__main__":
    main()
