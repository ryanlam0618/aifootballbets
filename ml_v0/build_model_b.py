#!/usr/bin/env python3
"""Step 3 (ah-ab-combo-001): Model B — empirical P_B(k | s) lookup table.

Estimated on TRAIN+VAL rows using the TRUE movement label s (follow_home /
neutral / fade_home) and the true settlement k (win / half_loss / full_loss),
Laplace-smoothed (alpha=1). Also the marginal P(k) baseline.

B uses train+val only; test rows never touch the table estimation.
Pure lookup — no ML.

Output: ml_v0/ah_model_b.json
Run: python3 ml_v0/build_model_b.py
"""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
IN = HERE / "ah_ab_dataset.jsonl"
OUT = HERE / "ah_model_b.json"

CLASSES_S = ["follow_home", "neutral", "fade_home"]
CLASSES_K = ["win", "half_loss", "full_loss"]
ALPHA = 1.0  # Laplace


def main() -> int:
    counts = defaultdict(lambda: defaultdict(int))  # s -> k -> count
    s_tot = defaultdict(int)
    k_marg = defaultdict(int)
    n = 0
    with open(IN) as f:
        for line in f:
            if not line.strip():
                continue
            r = json.loads(line)
            if r["window"] not in ("train", "val"):
                continue
            s = r["movement_label"]
            k = r["settlement"]
            counts[s][k] += 1
            s_tot[s] += 1
            k_marg[k] += 1
            n += 1

    table = {}
    for s in CLASSES_S:
        tot = s_tot[s] + 3 * ALPHA
        table[s] = {k: round((counts[s][k] + ALPHA) / tot, 6) for k in CLASSES_K}
    marg = {k: round(k_marg[k] / n, 6) for k in CLASSES_K}

    out = {
        "schema_version": "1.0",
        "model": "B_empirical_P_k_given_s",
        "estimation_rows": n,
        "rows_by_s": {s: s_tot[s] for s in CLASSES_S},
        "alpha": ALPHA,
        "P_B_k_given_s": table,
        "marginal_P_k": marg,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    with open(OUT, "w") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print(json.dumps(out, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
