#!/usr/bin/env python3
"""Step 2 (ah-ab-combo-001): Model A — multiclass movement classifier.

Predicts movement_label in {follow_home, neutral, fade_home} from pre-match
features only: P_odds, C_odds, rolling xG (home/away for/against), has_xg
flags, book one-hot. class_weight='balanced' counteracts the ~95% neutral
dominance (as approved in the plan; note: this deliberately shifts probability
calibration — the combine step uses P_A(s) as a distribution, caveat recorded
in the report).

Protocol: T-B locked windows; l2 chosen on val (macro LL) once; refit
train+val; test evaluated exactly once. seed 20261125.

Outputs: ml_v0/ah_model_a.json (card), ml_v0/ah_model_a_test_probs.jsonl
(per test row: match_id, book, P_A(s) probabilities, true label)
Run: python3 ml_v0/build_model_a.py
"""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
IN = HERE / "ah_ab_dataset.jsonl"
OUT_CARD = HERE / "ah_model_a.json"
OUT_PROBS = HERE / "ah_model_a_test_probs.jsonl"

SEED = 20261125
L2_GRID = [1e-4, 1e-3, 1e-2, 1e-1, 1.0]
CLASSES = ["follow_home", "neutral", "fade_home"]
XG_COLS = ["home_xg_for", "home_xg_against", "away_xg_for", "away_xg_against"]


def load():
    rows = {"train": [], "val": [], "test": []}
    books = set()
    with open(IN) as f:
        for line in f:
            if not line.strip():
                continue
            r = json.loads(line)
            if r["window"] == "outside":
                continue
            rows[r["window"]].append(r)
            books.add(r["book"])
    return rows, sorted(books)


def featurise(rows, books, medians):
    """Feature matrix: [P, C, xG*4, flags*2, book one-hot (drop first book)]."""
    book_idx = {b: i for i, b in enumerate(books)}
    n_book = len(books) - 1
    X = np.zeros((len(rows), 8 + n_book), dtype=np.float64)
    y = np.empty(len(rows), dtype=object)
    for i, r in enumerate(rows):
        v = [float(r["P_odds"]), float(r["C_odds"])]
        for c in XG_COLS:
            x = r.get(c)
            v.append(float(x) if x is not None else float(medians[c]))
        v.append(float(r["has_xg_home"]))
        v.append(float(r["has_xg_away"]))
        bi = book_idx[r["book"]]
        if bi < n_book:  # drop-last encoding
            v.extend(1.0 if j == bi else 0.0 for j in range(n_book))
        else:
            v.extend(0.0 for _ in range(n_book))
        X[i] = v
        y[i] = r["movement_label"]
    return X, y


def medians_from(rows):
    med = {}
    for c in XG_COLS:
        vals = [float(r[c]) for r in rows if r.get(c) is not None]
        med[c] = float(np.median(vals)) if vals else 0.0
    return med


def main() -> int:
    rows, books = load()
    med = medians_from(rows["train"])

    def build(part, medians):
        return featurise(part, books, medians)

    Xtr, ytr = build(rows["train"], med)
    Xva, yva = build(rows["val"], med)
    Xte, yte = build(rows["test"], med)

    from sklearn.linear_model import LogisticRegression

    def fit(X, y, l2):
        clf = LogisticRegression(C=1.0 / max(l2 * len(y), 1e-12), solver="lbfgs",
                                 max_iter=5000, tol=1e-8,
                                 class_weight="balanced", random_state=SEED)
        clf.fit(X, y)
        return clf

    def macro_ll(clf, X, y):
        P = clf.predict_proba(X)
        cls = list(clf.classes_)
        ll = 0.0
        for i, yy in enumerate(y):
            ll += -np.log(max(P[i, cls.index(yy)], 1e-12))
        return float(ll / len(y))

    # l2 on val (macro LL), once
    grid = []
    for l2 in L2_GRID:
        clf = fit(Xtr, ytr, l2)
        grid.append((macro_ll(clf, Xva, yva), l2))
    grid.sort()
    _, l2_star = grid[0]

    # refit train+val
    Xtv = np.vstack([Xtr, Xva])
    ytv = np.concatenate([ytr, yva])
    clf_star = fit(Xtv, ytv, l2_star)

    # test once
    P_te = clf_star.predict_proba(Xte)
    cls = list(clf_star.classes_)
    idx = [cls.index(c) for c in CLASSES]
    P_te = P_te[:, idx]  # reorder to CLASSES
    macro = macro_ll(clf_star, Xte, yte)

    # per-class recall + precision on test
    yhat = [CLASSES[i] for i in P_te.argmax(axis=1)]
    stats = {}
    for c in CLASSES:
        tp = sum(1 for a, b in zip(yte, yhat) if a == c and b == c)
        fp = sum(1 for a, b in zip(yte, yhat) if a != c and b == c)
        fn = sum(1 for a, b in zip(yte, yhat) if a == c and b != c)
        n_true = tp + fn
        stats[c] = {"n_true": n_true, "recall": round(tp / n_true, 4) if n_true else None,
                     "precision": round(tp / (tp + fp), 4) if tp + fp else None}
    conf = defaultdict(int)
    for a, b in zip(yte, yhat):
        conf[f"{a}->{b}"] += 1

    # save test probabilities for combine/backtest
    test_rows = rows["test"]
    assert len(test_rows) == len(P_te)
    with open(OUT_PROBS, "w") as f:
        for r, p in zip(test_rows, P_te):
            f.write(json.dumps({
                "match_id": r["match_id"], "book": r["book"],
                "P_follow": float(p[0]), "P_neutral": float(p[1]), "P_fade": float(p[2]),
                "true_label": r["movement_label"], "P_odds": r["P_odds"], "C_odds": r["C_odds"],
                "settlement": r["settlement"],
            }, ensure_ascii=False) + "\n")

    card = {
        "schema_version": "1.0",
        "model": "A_multiclass_movement",
        "classes": CLASSES,
        "features": ["P_odds", "C_odds"] + XG_COLS + ["has_xg_home", "has_xg_away"]
                     + [f"book_oh_{b}" for b in books[:-1]],
        "class_weight": "balanced",
        "scaler_note": "raw features (no standardisation — lbfgs multinomial handles scale; monotone prices)",
        "l2": l2_star,
        "val_grid_macroLL": [[round(ll, 4), l2] for ll, l2 in grid],
        "fit_rows": {"train": len(ytr), "refit_train_plus_val": len(ytv)},
        "medians_train_xgonly_impute": med,
        "seed": SEED,
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    with open(OUT_CARD, "w") as f:
        json.dump(card, f, ensure_ascii=False, indent=1)

    result = {
        "test_macro_ll": round(macro, 4),
        "test_per_class": stats,
        "test_confusion": dict(conf),
        "val_grid": [[round(ll, 4), l2] for ll, l2 in grid],
        "l2_chosen": l2_star,
        "n": {"train": len(ytr), "val": len(yva), "test": len(yte)},
    }
    json.dump(result, open(HERE / "ah_model_a_metrics.json", "w"), ensure_ascii=False, indent=1)
    print(json.dumps(result, indent=1, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
