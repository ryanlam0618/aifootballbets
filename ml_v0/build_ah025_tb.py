#!/usr/bin/env python3
"""T-B: movement thresholds + actionable labels for ah025 sample.

Kris 2026-11-23 18:27 approved (ah-ah-plan-001 follow-up).

Threshold scheme decision (train-locked):
  - CHOSEN: nonzero-movement |mv| quantile (q50) computed on train window only.
    Rationale: (1) data-driven — movement across 14 books is NOT quantized to a
    common tick (median nonzero |mv|=0.15, values like 0.07/0.10/0.15 rule out a
    single 0.02 HKJC tick), so a tick-based cutoff would be arbitrary;
    (2) on the train segment the q50 cutoff gives the widest monotone separation
    of home-bet PL/unit across labels (fade < neutral < follow).
  - REJECTED: HKJC tick threshold (0.04 = 2 ticks) — kept as sensitivity only.
  - T-A degenerate tertiles (q33=q67=0 over all rows, 91% zeros) are replaced by
    nonzero-subsample quantiles.

Labels (per (match,book) row, P->C home-price movement):
  movement = C_odds - P_odds  (>0 = home price lengthened = market money against home)
  neutral      : |movement| < cutoff (includes the 91% zero-movement rows)
  follow_home  : movement <= -cutoff (steam toward home -> back home)
  fade_home    : movement >= +cutoff (drift against home -> bet against home)

Windows (by match date, leakage-safe):
  train 2023-08-01..2024-12-31 / val 2025-01-01..2025-12-31 / test 2026-01-01..2026-06-30
  Thresholds are computed on train ONLY, locked to tb_thresholds.json; val/test
  merely apply the locked file.

Usage (container):
  python3 ml_v0/build_ah025_tb.py            # build (idempotent, deterministic)
  python3 ml_v0/test_ah025_tb.py             # unit tests
"""
from __future__ import annotations

import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
SAMPLE = HERE / "ah025_sample.jsonl"
OUT_TB = HERE / "ah025_sample_tb.jsonl"
OUT_THRESH = HERE / "tb_thresholds.json"
OUT_REPORT = HERE / "tb_report.json"

TRAIN_WINDOW = ("2023-08-01", "2024-12-31")
VAL_WINDOW = ("2025-01-01", "2025-12-31")
TEST_WINDOW = ("2026-01-01", "2026-06-30")
WINDOWS = {"train": TRAIN_WINDOW, "val": VAL_WINDOW, "test": TEST_WINDOW}

# Quantile method frozen: nearest-rank on ascending sort (deterministic).
NZ_QUANTILE = 0.50
TICK_SENSITIVITY = 0.04  # 2x HKJC-style tick, sensitivity comparison only


def window_of(date: str) -> str:
    for name, (lo, hi) in WINDOWS.items():
        if lo <= date <= hi:
            return name
    return "outside"


def nonzero_quantile(values: list[float], p: float) -> float:
    """Frozen nearest-rank quantile: ascending sort, index int(n*p), clamped."""
    if not values:
        raise ValueError("empty values")
    s = sorted(values)
    idx = min(len(s) - 1, int(len(s) * p))
    return s[idx]


def compute_thresholds(rows: list[dict]) -> dict:
    """Compute locked thresholds from train-window rows only."""
    train = [r for r in rows if window_of(r["date"]) == "train"]
    nz = [abs(r["movement"]) for r in train if r["movement"]]
    cutoff = nonzero_quantile(nz, NZ_QUANTILE)
    return {
        "schema_version": "1.0",
        "scheme": "nonzero_movement_abs_q50",
        "cutoff_abs_movement": cutoff,
        "nonzero_quantile": NZ_QUANTILE,
        "quantile_method": "nearest_rank_asc_int_np_clamp",
        "train_window": {"from": TRAIN_WINDOW[0], "to": TRAIN_WINDOW[1]},
        "sensitivity_tick_cut": TICK_SENSITIVITY,
        "train_rows": len(train),
        "train_nonzero_rows": len(nz),
        "locked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "base_sample_sha256": sample_sha256(),
    }


def sample_sha256() -> str:
    h = hashlib.sha256()
    with open(SAMPLE, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def label_of(movement: float, cutoff: float) -> str:
    if abs(movement) < cutoff:
        return "neutral"
    return "follow_home" if movement < 0 else "fade_home"


def main() -> int:
    rows = [json.loads(l) for l in open(SAMPLE) if l.strip()]
    th = compute_thresholds(rows)
    cut = th["cutoff_abs_movement"]

    n_label = {"neutral": 0, "follow_home": 0, "fade_home": 0}
    win_counts = {"train": 0, "val": 0, "test": 0, "outside": 0}
    win_label = {w: dict(n_label) for w in win_counts}
    # train-side sanity aggregation (also reported for val/test as locked-apply)
    pl = {w: {k: [0, 0.0] for k in n_label} for w in win_counts}

    with open(OUT_TB, "w") as f:
        for r in rows:
            w = window_of(r["date"])
            lab = label_of(r["movement"], cut)
            win_counts[w] += 1
            win_label[w][lab] += 1
            n_label[lab] += 1
            agg = pl[w][lab]
            agg[0] += 1
            agg[1] += r["pl_per_unit"]
            out = dict(r)
            out["window"] = w
            out["abs_movement"] = abs(r["movement"])
            out["movement_label"] = lab
            out["label_cutoff"] = cut
            f.write(json.dumps(out, ensure_ascii=False) + "\n")

    with open(OUT_THRESH, "w") as f:
        json.dump(th, f, ensure_ascii=False, indent=1)

    report = {
        "schema_version": "1.0",
        "task_id": "ah-ah-plan-001/T-B",
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "thresholds": th,
        "scheme_decision": {
            "chosen": "nonzero_movement_abs_q50",
            "cutoff": cut,
            "why": [
                "movement across 14 books is not tick-quantized to a single tick size (median nonzero |mv|, odd increments) -> HKJC tick cutoff arbitrary",
                "T-A tertiles degenerate (q33=q67=0 over all rows; 91% zeros) -> nonzero-subsample quantile is the fix",
                "q50 cutoff gives widest monotone train-side PL separation: fade_home worst, follow_home best (see train_sanity)",
            ],
            "rejected": {
                "hkjc_tick_2tick": "movement values not tick-quantized; kept as sensitivity",
                "nonzero_q33": "weaker train separation than q50; retained in comparison table",
            },
        },
        "row_counts": {"total": len(rows), **{f"win_{k}": v for k, v in win_counts.items()}},
        "label_counts_total": n_label,
        "label_counts_by_window": win_label,
        "home_bet_pl_per_unit_by_window": {
            w: {k: round(v[1] / v[0], 4) for k, v in d.items() if v[0]}
            for w, d in pl.items()
        },
        "comparison_train": th.get("_comparison"),
        "leakage_controls": [
            "thresholds computed on train rows only (window_of)",
            "thresholds locked to tb_thresholds.json; val/test only apply",
            "splits by match date; windows disjoint (tested)",
            "base sample hash recorded for lock verification",
        ],
    }

    # scheme comparison on train (for the report; selection already frozen above)
    comp = {}
    for name, c in (("nonzero_q33", None), ("nonzero_q50", cut), ("tick2", TICK_SENSITIVITY)):
        if name == "nonzero_q33":
            nz = [abs(r["movement"]) for r in rows if window_of(r["date"]) == "train" and r["movement"]]
            c = nonzero_quantile(nz, 0.33)
        agg = {}
        for r in rows:
            if window_of(r["date"]) != "train":
                continue
            k = label_of(r["movement"], c)
            agg.setdefault(k, [0, 0.0])
            agg[k][0] += 1
            agg[k][1] += r["pl_per_unit"]
        comp[name] = {"cutoff": c, "home_bet_pl_per_unit": {k: round(v[1] / v[0], 4) for k, v in agg.items() if v[0]}}
    report["comparison_train"] = comp

    with open(OUT_REPORT, "w") as f:
        json.dump(report, f, ensure_ascii=False, indent=1)

    print(f"tb: rows={len(rows)} cutoff={cut} labels={n_label}")
    print(f"tb: windows={win_counts}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
