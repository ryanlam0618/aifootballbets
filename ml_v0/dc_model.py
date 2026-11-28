#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Dixon-Coles (1997) bivariate Poisson model — weighted, time-decayed.

Pre-registered for task 20261118-dc-value:
  - exponential time decay, HALF_LIFE_DAYS = 274 (9 months; mid of the
    sanctioned 6-12 month range, fixed, no sweep)
  - per-team attack/defense + home advantage gamma, estimated by weighted
    iterative MLE (closed-form Poisson updates), 40 iterations or convergence
  - low-score correlation rho via golden-section search on the weighted
    DC log-likelihood, rho in [-0.15, 0.15]
  - params clipped to [0.3, 3.0] every iteration; teams unseen in the fitting
    window keep neutral attack=defense=1.0
  - monthly refits use ONLY matches finished before the month start
    (strict walk-forward, zero lookahead)
Read-only w.r.t. the database; pure in-memory estimation.
"""
import math
from bisect import insort

HALF_LIFE_DAYS = 274.0
GAMMA_INIT = 1.3
ATT_LO, ATT_HI = 0.3, 3.0
DEF_LO, DEF_HI = 0.3, 3.0
RHO_LO, RHO_HI = -0.15, 0.15
MAX_ITER = 40
TOL = 1e-7
MAX_GOALS = 9


def decay_weight(days_ago):
    return 0.5 ** (days_ago / HALF_LIFE_DAYS)


class DixonColes:
    def __init__(self):
        self.att = {}
        self.dfn = {}
        self.gamma = GAMMA_INIT
        self.rho = 0.0

    # ---------- fitting ----------
    def fit(self, matches, today):
        """matches: iterable of (home_id, away_id, home_goals, away_goals, match_date_str).
        Weights from days_ago relative to `today` (datetime.date)."""
        rows = []
        teams = set()
        for h, a, hg, ag, dstr in matches:
            try:
                d = datetime_date_from_str(dstr)
            except Exception:
                continue
            w = decay_weight((today - d).days)
            if w <= 1e-6:
                w = 1e-6
            rows.append((h, a, float(hg), float(ag), w))
            teams.add(h)
            teams.add(a)
        if not rows:
            return False
        self.att = {t: 1.0 for t in teams}
        self.dfn = {t: 1.0 for t in teams}
        self.gamma = GAMMA_INIT

        # index rows per team once
        by_team = {}
        for idx, (h, a, hg, ag, w) in enumerate(rows):
            by_team.setdefault(h, []).append((idx, "H"))
            by_team.setdefault(a, []).append((idx, "A"))

        prev = None
        for it in range(MAX_ITER):
            gamma = self.gamma
            att, dfn = self.att, self.dfn
            # attack update
            for t in teams:
                num = 0.0
                den = 0.0
                for idx, side in by_team.get(t, ()):
                    h, a, hg, ag, w = rows[idx]
                    if side == "H":
                        # t at home: scores hg, expected = gamma*att[t]*dfn[a]
                        num += w * hg
                        den += w * gamma * dfn[a]
                    else:
                        # t away: scores ag, expected = att[t]*dfn[h]
                        num += w * ag
                        den += w * dfn[h]
                att[t] = min(max(num / den, ATT_LO), ATT_HI) if den > 0 else 1.0
            # defense update
            for t in teams:
                num = 0.0
                den = 0.0
                for idx, side in by_team.get(t, ()):
                    h, a, hg, ag, w = rows[idx]
                    if side == "H":
                        # t at home: concedes ag, expected = att[a]*dfn[t]
                        num += w * ag
                        den += w * att[a]
                    else:
                        # t away: concedes hg, expected = gamma*att[h]*dfn[t]
                        num += w * hg
                        den += w * att[h] * gamma
                dfn[t] = min(max(num / den, DEF_LO), DEF_HI) if den > 0 else 1.0
            # home advantage update
            num = den = 0.0
            for h, a, hg, ag, w in rows:
                num += w * hg
                den += w * att[h] * dfn[a]
            gamma = min(max(num / den, 0.8), 2.5) if den > 0 else GAMMA_INIT
            self.att, self.dfn, self.gamma = att, dfn, gamma
            # convergence check
            cur = (self.gamma,)
            if prev is not None and abs(self.gamma - prev) < TOL:
                break
            prev = self.gamma
        # normalize attacks to mean 1 (keeps gamma meaningful)
        m = sum(self.att.values()) / len(self.att)
        if m > 0:
            for t in self.att:
                self.att[t] = min(max(self.att[t] / m, ATT_LO), ATT_HI)
        # rho golden search
        self.rho = self._fit_rho(rows)
        return True

    def _fit_rho(self, rows):
        # prefilter low-score matches (tau != 1 only there)
        low = [(h, a, hg, ag, w) for h, a, hg, ag, w in rows if hg + ag <= 1]
        lam = {}
        for h, a, hg, ag, w in low:
            lam[(h, a)] = (self.gamma * self.att.get(h, 1.0) * self.dfn.get(a, 1.0),
                           self.att.get(a, 1.0) * self.dfn.get(h, 1.0))

        def nll(rho):
            s = 0.0
            for h, a, hg, ag, w in low:
                lh, la = lam[(h, a)]
                tau = self._tau(hg, ag, lh, la, rho)
                if tau <= 0:
                    return 1e9
                s -= w * math.log(tau)
            return s

        lo, hi = RHO_LO, RHO_HI
        gr = (math.sqrt(5) - 1) / 2
        x1, x2 = hi - gr * (hi - lo), lo + gr * (hi - lo)
        f1, f2 = nll(x1), nll(x2)
        for _ in range(30):
            if f1 < f2:
                hi, x2, f2 = x2, x1, f1
                x1 = hi - gr * (hi - lo)
                f1 = nll(x1)
            else:
                lo, x1, f1 = x1, x2, f2
                x2 = lo + gr * (hi - lo)
                f2 = nll(x2)
        return (lo + hi) / 2

    @staticmethod
    def _tau(x, y, lh, la, rho):
        if x == 0 and y == 0:
            return 1.0 - lh * la * rho
        if x == 0 and y == 1:
            return 1.0 + lh * rho
        if x == 1 and y == 0:
            return 1.0 + la * rho
        if x == 1 and y == 1:
            return 1.0 - rho
        return 1.0

    # ---------- prediction ----------
    def probs(self, home_id, away_id):
        lh = self.gamma * self.att.get(home_id, 1.0) * self.dfn.get(away_id, 1.0)
        la = self.att.get(away_id, 1.0) * self.dfn.get(home_id, 1.0)
        lh = min(max(lh, 0.05), 8.0)
        la = min(max(la, 0.05), 8.0)
        ph = [math.exp(-lh) * lh ** k / math.factorial(k) for k in range(MAX_GOALS + 1)]
        pa = [math.exp(-la) * la ** k / math.factorial(k) for k in range(MAX_GOALS + 1)]
        tot = 0.0
        p_home = p_draw = p_away = 0.0
        for x in range(MAX_GOALS + 1):
            for y in range(MAX_GOALS + 1):
                tau = self._tau(x, y, lh, la, self.rho)
                p = ph[x] * pa[y] * tau
                tot += p
                if x > y:
                    p_home += p
                elif x == y:
                    p_draw += p
                else:
                    p_away += p
        s = p_home + p_draw + p_away
        if s <= 0:
            return {"home": 1 / 3, "draw": 1 / 3, "away": 1 / 3}
        return {"home": p_home / s, "draw": p_draw / s, "away": p_away / s}


def datetime_date_from_str(dstr):
    from datetime import date
    parts = str(dstr)[:10].split("-")
    return date(int(parts[0]), int(parts[1]), int(parts[2]))
