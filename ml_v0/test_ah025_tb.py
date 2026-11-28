#!/usr/bin/env python3
"""Unit tests for T-B thresholds + labels (ah-ah-plan-001/T-B).

Covers (per task spec):
  1. threshold lock — recomputing thresholds from the base sample is
     deterministic and matches the locked tb_thresholds.json
  2. time splits — windows disjoint, every row assigned exactly one window
  3. label semantics — sign mapping and boundary behaviour
Run: python3 ml_v0/test_ah025_tb.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from build_ah025_tb import (  # noqa: E402
    OUT_THRESH,
    SAMPLE,
    TRAIN_WINDOW,
    VAL_WINDOW,
    TEST_WINDOW,
    WINDOWS,
    compute_thresholds,
    label_of,
    nonzero_quantile,
    window_of,
)

PASS = 0
FAIL = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ok  {name}")
    else:
        FAIL += 1
        print(f" FAIL {name} {detail}")


def load_rows() -> list[dict]:
    return [json.loads(l) for l in open(SAMPLE) if l.strip()]


def test_threshold_lock() -> None:
    print("[threshold lock]")
    rows = load_rows()
    locked = json.load(open(OUT_THRESH))
    fresh = compute_thresholds(rows)
    check("cutoff matches locked file", fresh["cutoff_abs_movement"] == locked["cutoff_abs_movement"],
          f"fresh={fresh['cutoff_abs_movement']} locked={locked['cutoff_abs_movement']}")
    check("scheme matches", fresh["scheme"] == locked["scheme"])
    check("base sample sha matches lock", fresh["base_sample_sha256"] == locked["base_sample_sha256"])
    # idempotence: recompute twice -> identical
    again = compute_thresholds(rows)
    check("recompute idempotent", again == fresh)
    # deterministic quantile function
    check("quantile nearest-rank", nonzero_quantile([3.0, 1.0, 2.0], 0.5) == 2.0)
    check("quantile clamps top", nonzero_quantile([1.0], 0.99) == 1.0)
    # locked cutoff only from train rows: perturbing val/test rows must not move it
    pert = [dict(r) for r in rows]
    for r in pert:
        if window_of(r["date"]) != "train":
            r["movement"] = (r["movement"] or 0) + 999.0
    check("val/test perturbation does not change cutoff",
          compute_thresholds(pert)["cutoff_abs_movement"] == locked["cutoff_abs_movement"])


def test_splits() -> None:
    print("[time splits]")
    check("windows mutually disjoint",
          TRAIN_WINDOW[1] < VAL_WINDOW[0] and VAL_WINDOW[1] < TEST_WINDOW[0])
    # every date maps to exactly one window (or outside)
    for lo, hi in WINDOWS.values():
        check(f"window {lo}..{hi} valid order", lo <= hi)
    rows = load_rows()
    seen = set()
    for r in rows:
        w = window_of(r["date"])
        check_once = w in WINDOWS or w == "outside"
        if not check_once:
            check("window name valid", False, w)
            return
        seen.add(w)
    check("all rows map to known windows", True)
    # boundary sanity
    check("2023-07-31 is outside", window_of("2023-07-31") == "outside")
    check("2023-08-01 is train", window_of("2023-08-01") == "train")
    check("2024-12-31 is train", window_of("2024-12-31") == "train")
    check("2025-01-01 is val", window_of("2025-01-01") == "val")
    check("2025-12-31 is val", window_of("2025-12-31") == "val")
    check("2026-01-01 is test", window_of("2026-01-01") == "test")
    check("2026-06-30 is test", window_of("2026-06-30") == "test")
    check("2026-07-01 is outside", window_of("2026-07-01") == "outside")


def test_label_semantics() -> None:
    print("[label semantics]")
    cut = json.load(open(OUT_THRESH))["cutoff_abs_movement"]
    # movement = C - P; >0 = home price lengthened = money against home = fade_home
    check("zero movement -> neutral", label_of(0.0, cut) == "neutral")
    check("tiny move -> neutral", label_of(0.01, cut) == "neutral")
    check("boundary just below -> neutral", label_of(cut - 0.001, cut) == "neutral")
    check("exactly at cutoff positive -> fade_home", label_of(cut, cut) == "fade_home")
    check("exactly at cutoff negative -> follow_home", label_of(-cut, cut) == "follow_home")
    check("big positive -> fade_home", label_of(0.5, cut) == "fade_home")
    check("big negative -> follow_home", label_of(-0.5, cut) == "follow_home")
    # symmetry: labels partition by sign for |mv| >= cut
    check("labels antisymmetric", label_of(0.2, cut) == "fade_home" and label_of(-0.2, cut) == "follow_home")
    # sanity vs real economic meaning using train data: fade_home rows should have
    # worse mean home-bet PL than follow_home rows (monotone ordering on train)
    rows = [json.loads(l) for l in open(HERE / "ah025_sample_tb.jsonl") if l.strip()]
    agg: dict[str, list[float]] = {}
    for r in rows:
        if r["window"] != "train":
            continue
        k = r["movement_label"]
        agg.setdefault(k, [0, 0.0])
        agg[k][0] += 1
        agg[k][1] += r["pl_per_unit"]
    mean = {k: v[1] / v[0] for k, v in agg.items() if v[0]}
    check("train monotone: fade < neutral < follow",
          mean["fade_home"] < mean["neutral"] < mean["follow_home"], str(mean))
    # every output row carries label + window + cutoff
    ok = all(("movement_label" in r and "window" in r and "abs_movement" in r) for r in rows)
    check("output rows enriched", ok)
    check("row count preserved", len(rows) == len(load_rows()))


def main() -> int:
    test_threshold_lock()
    test_splits()
    test_label_semantics()
    print(f"\n{PASS} passed, {FAIL} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
