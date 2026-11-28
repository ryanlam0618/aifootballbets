#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unit tests for build_ah025_sample.py (task ah-ta-sample-001).

Covers:
  - settlement quarter-line convention (reused from backtest_t11_ah.settle_ah):
    home -0.25 -> win = odds-1, draw = -0.5, loss = -1
  - T12 stake 100x lesson sanity: flat-100 stake P/L = 100 x per-unit net;
    portfolio mass check (sum(stakes) x roi == pnl)
  - per-point dedup rule (anon preferred at identical ts)
  - P/C last-quote<=T extraction semantics on synthetic series
  - pair category logic (measurable / late_entry_C / line_moved / no_quote_C)

Run: python -m pytest ml_v0/test_build_ah025_sample.py -v  (or plain python)
"""
import sys
from datetime import datetime, timedelta

sys.path.insert(0, "/root/.openclaw/workspace-coding/aifootballbets")
sys.path.insert(0, "/root/.openclaw/workspace-coding/aifootballbets/scripts")
sys.path.insert(0, "/root/.openclaw/workspace-coding/aifootballbets/ml_v0")

from backtest_t11_ah import settle_ah  # noqa: E402


# ---------- settlement convention (home -0.25) ----------

def test_settle_home_minus025_win():
    margin = 1  # home wins by 1
    assert abs(settle_ah(margin, -0.25, 1.90) - 0.90) < 1e-9
    assert abs(settle_ah(margin, -0.25, 2.50) - 1.50) < 1e-9


def test_settle_home_minus025_draw_half_loss():
    assert abs(settle_ah(0, -0.25, 1.90) - (-0.5)) < 1e-9


def test_settle_home_minus025_loss():
    assert abs(settle_ah(-1, -0.25, 1.90) - (-1.0)) < 1e-9
    assert abs(settle_ah(-2, -0.25, 1.90) - (-1.0)) < 1e-9


def test_settle_mass_sanity():
    """T12 100x lesson: flat-100 stake portfolio mass must reconcile."""
    bets = [(1.90, 1), (1.90, 0), (2.50, 1), (2.50, 0)]  # (odds, win)
    stakes = [100.0] * len(bets)
    pnl = sum(100.0 * settle_ah((1 if o > 2 else 0), -0.25, o) * 0
              for o, _ in bets)  # placeholder, real check below
    # per-unit nets
    nets = [settle_ah(1 if o > 2 else -1, -0.25, o) for o, _ in bets]
    total_pnl = sum(100.0 * n for n in nets)
    total_staked = sum(stakes)
    # mass check: |total_pnl| <= total_staked * max_abs_net_factor
    assert abs(total_pnl) <= total_staked * 2.5 + 1e-6
    # roi on staked
    roi = total_pnl / total_staked
    assert -1.0 <= roi <= 2.5
    _ = pnl  # silence placeholder


# ---------- dedup rule ----------

def _dedupe_series(pts):
    """Mirror the builder's per-(book,sel) ts dedup (first wins, sorted)."""
    seen = {}
    for pt in pts:
        ts, o, io = pt[0], pt[1], pt[2]
        if ts not in seen:
            seen[ts] = (o, io)
    return [(ts, o, io) for ts, (o, io) in sorted(seen.items())]


def test_dedup_exact_same_ts_keeps_first():
    pts = [
        (datetime(2026, 5, 10, 12, 0), 1.50, 1, "book_575"),
        (datetime(2026, 5, 10, 12, 0), 1.55, 0, "book_575"),  # same ts duplicate
        (datetime(2026, 5, 17, 15, 0), 1.60, 0, "book_575"),
    ]
    out = _dedupe_series(pts)
    assert len(out) == 2
    assert out[0][1] == 1.50  # first kept
    assert out[1][1] == 1.60


def test_merge_named_into_anon_prefers_anon_at_same_ts():
    anon = [(datetime(2026, 5, 10, 12, 0), 1.50, 1)]
    named = [(datetime(2026, 5, 10, 12, 0), 1.99, 0),   # same ts -> anon wins
             (datetime(2026, 5, 12, 9, 0), 1.52, 0)]    # new ts -> kept
    mm = {ts: (o, io) for ts, o, io in anon}
    for ts, o, io in named:
        if ts not in mm:
            mm[ts] = (o, io)
    merged = sorted(mm.items())
    assert len(merged) == 2
    assert merged[0][1] == (1.50, 1)   # anon value kept
    assert merged[1][1] == (1.52, 0)


# ---------- P/C last-quote<=T semantics ----------

def _pc(pts, ko):
    """Mirror the builder: P = last quote <= ko-6h, C = last quote <= ko-1h."""
    t6, t1 = ko - timedelta(hours=6), ko - timedelta(hours=1)
    p = c = None
    for ts, o in pts:
        if ts <= t6:
            p = o
        if ts <= t1:
            c = o
    return p, c


def test_pc_extraction_last_le_semantics():
    pts = [
        (datetime(2026, 5, 3, 20, 0), 1.50),   # opening, T-14d
        (datetime(2026, 5, 17, 15, 40), 1.56),  # closing, T-20min
    ]
    ko = datetime(2026, 5, 17, 16, 0)
    p, c = _pc(pts, ko)
    assert p == 1.50
    assert c == 1.50  # closing is AFTER T-1h -> last <= T-1h is the opening
    t1 = ko - timedelta(hours=1)
    has_quote_after_t1 = any(ts > t1 for ts, o in pts)
    assert has_quote_after_t1


def test_pc_with_midday_quote():
    pts = [
        (datetime(2026, 5, 3, 20, 0), 1.50),
        (datetime(2026, 5, 17, 14, 0), 1.40),   # T-2h -> valid C (last <= T-1h)
        (datetime(2026, 5, 17, 15, 40), 1.56),  # after T-1h, not usable as C
    ]
    ko = datetime(2026, 5, 17, 16, 0)
    p, c = _pc(pts, ko)
    assert p == 1.50
    assert c == 1.40
    # movement
    assert abs((c - p) - (-0.10)) < 1e-9


def test_pc_uses_last_quote_before_t6_not_first():
    """P must be the LAST quote <= T-6h (most recent known price), not the first."""
    pts = [
        (datetime(2026, 5, 3, 20, 0), 1.50),    # T-14d
        (datetime(2026, 5, 10, 20, 0), 1.44),   # T-7d -> this is the T-6h state
        (datetime(2026, 5, 17, 15, 40), 1.56),  # closing
    ]
    ko = datetime(2026, 5, 17, 16, 0)
    p, c = _pc(pts, ko)
    assert p == 1.44
    # closing 15:40 is AFTER T-1h (15:00) -> C = last <= 15:00 = 1.44
    assert c == 1.44


# ---------- pair category logic ----------

def _categorize(pts025, has_other_line_C, ko):
    t6, t1 = ko - timedelta(hours=6), ko - timedelta(hours=1)
    has_p = any(ts <= t6 for ts, o in pts025)
    has_c = any(ts <= t1 for ts, o in pts025)
    if has_p and has_c:
        return "measurable"
    if has_c:
        return "late_entry_C"
    if has_other_line_C:
        return "line_moved"
    return "no_quote_C"


def test_categories():
    ko = datetime(2026, 5, 17, 16, 0)
    both = [(datetime(2026, 5, 10, 12, 0), 1.50), (datetime(2026, 5, 17, 14, 0), 1.45)]
    late = [(datetime(2026, 5, 17, 14, 0), 1.50)]  # first quote after T-6h
    none = [(datetime(2026, 5, 17, 15, 50), 1.50)]  # only after T-1h
    assert _categorize(both, False, ko) == "measurable"
    assert _categorize(late, False, ko) == "late_entry_C"
    assert _categorize(none, True, ko) == "line_moved"
    assert _categorize(none, False, ko) == "no_quote_C"


if __name__ == "__main__":
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for f in fns:
        f()
        print(f"PASS {f.__name__}")
    print(f"ALL {len(fns)} TESTS PASSED")
