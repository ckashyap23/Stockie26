"""Fit the price-move betas in data/tuning.yaml (market_anchor.rules.*.nifty_beta) from history.

    python -m app.calibration.fit_price_betas [--days 720] [--write]

For every NIFTY session D in the last `--days` days (hourly bars reach back about 730 days on Yahoo):
  y = NIFTY open gap on D, %:            open(D) / close(previous session) - 1
  x = each rule's instrument move, %:    last hourly close at or before previous session 15:30 IST -> at or before D at the cutoff
      (the same window and the same Yahoo source the live run uses; holidays are handled by using the real previous session)
One multiple regression y = a + sum(b_i x_i) separates correlated instruments (S&P down usually comes with yields and the dollar
moving too), so the fitted betas can be added side by side as the live run does. nifty_beta = |b| when the sign matches the rule's
`bearish_when`; a wrong-signed or insignificant (|t| < 2) beta is reported and, with --write, left unchanged.
"""
from __future__ import annotations

import argparse
import math
import re
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import requests

from app.config import get_settings
from app.tuning import DEFAULT_PATH, load_tuning

IST = ZoneInfo("Asia/Kolkata")
CHART = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
HEADERS = {"User-Agent": "Mozilla/5.0 (news-signal-service)"}


def _bars(symbol: str, start: datetime, end: datetime, interval: str) -> list[tuple[int, float | None, float]]:
    """[(unix ts, open, close)] with a close."""
    params = {"period1": int(start.timestamp()), "period2": int(end.timestamp()), "interval": interval, "includePrePost": "true"}
    response = requests.get(CHART.format(symbol=symbol), params=params, headers=HEADERS, timeout=60)
    response.raise_for_status()
    result = (response.json().get("chart") or {}).get("result") or []
    if not result:
        return []
    quote = ((result[0].get("indicators") or {}).get("quote") or [{}])[0]
    opens, closes = quote.get("open") or [], quote.get("close") or []
    return [(t, o, c) for t, o, c in zip(result[0].get("timestamp") or [], opens, closes) if c is not None]


def _last_at(bars: list[tuple[int, float | None, float]], moment: datetime) -> float | None:
    cutoff, value = moment.timestamp(), None
    for t, _, c in bars:  # bars are time-ordered
        if t > cutoff:
            break
        value = c
    return value


def _ols(rows: list[list[float]], y: list[float]) -> tuple[list[float], list[float], float]:
    """(coefficients, t-stats, R^2) for y = X b with X including an intercept column. Pure Python (no numpy in this service)."""
    n, k = len(rows), len(rows[0])
    xtx = [[sum(r[i] * r[j] for r in rows) for j in range(k)] for i in range(k)]
    xty = [sum(r[i] * yi for r, yi in zip(rows, y)) for i in range(k)]
    inv = [row[:] + [1.0 if i == j else 0.0 for j in range(k)] for i, row in enumerate(xtx)]
    for c in range(k):  # Gauss-Jordan with partial pivoting
        p = max(range(c, k), key=lambda r: abs(inv[r][c]))
        inv[c], inv[p] = inv[p], inv[c]
        if abs(inv[c][c]) < 1e-12:
            raise ValueError("singular design matrix (an instrument never moved?)")
        piv = inv[c][c]
        inv[c] = [v / piv for v in inv[c]]
        for r in range(k):
            if r != c:
                f = inv[r][c]
                inv[r] = [a - f * b for a, b in zip(inv[r], inv[c])]
    inv = [row[k:] for row in inv]
    beta = [sum(inv[i][j] * xty[j] for j in range(k)) for i in range(k)]
    resid = [yi - sum(b * x for b, x in zip(beta, r)) for r, yi in zip(rows, y)]
    sse = sum(e * e for e in resid)
    mean = sum(y) / n
    sst = sum((yi - mean) ** 2 for yi in y)
    sigma2 = sse / max(1, n - k)
    tstats = [b / math.sqrt(sigma2 * inv[i][i]) if inv[i][i] > 0 else 0.0 for i, b in enumerate(beta)]
    return beta, tstats, (1 - sse / sst) if sst else 0.0


def fit(days: int = 720) -> dict:
    settings, tuning = get_settings(), load_tuning(DEFAULT_PATH)
    rules = [r for r in tuning.anchor_rules if r.seed]
    if not rules:
        raise SystemExit("No market_anchor rules with a seed in tuning.yaml: nothing to fit.")
    end = datetime.now(IST)
    start = end - timedelta(days=min(days, 725))
    nifty = _bars("^NSEI", start - timedelta(days=7), end, "1d")
    sessions = [(datetime.fromtimestamp(t, IST).date(), o, c) for t, o, c in nifty if o]
    hourly = {r.symbol: _bars(r.symbol, start - timedelta(days=7), end, "60m") for r in rules}
    rows, y, used = [], [], []
    for (prev_day, _, prev_close), (day, day_open, _) in zip(sessions, sessions[1:]):
        if datetime.combine(day, time(0), tzinfo=IST) < start or not prev_close:
            continue
        w0 = datetime.combine(prev_day, settings.window_start_time, tzinfo=IST)
        w1 = datetime.combine(day, settings.window_end_time, tzinfo=IST)
        moves = []
        for r in rules:
            a, b = _last_at(hourly[r.symbol], w0), _last_at(hourly[r.symbol], w1)
            moves.append((b - a) / a * 100 if a and b is not None else None)
        if any(m is None for m in moves):
            continue
        rows.append([1.0, *moves])
        y.append((day_open / prev_close - 1) * 100)
        used.append(day)
    if len(rows) < 60:
        raise SystemExit(f"Only {len(rows)} usable sessions; need at least 60.")
    beta, tstats, r2 = _ols(rows, y)
    out = {"sessions": len(rows), "from": used[0].isoformat(), "to": used[-1].isoformat(), "r2": round(r2, 3),
           "intercept": round(beta[0], 4), "rules": []}
    for i, r in enumerate(rules, start=1):
        uni_beta, uni_t, uni_r2 = _ols([[1.0, row[i]] for row in rows], y)
        expected = -1 if r.bearish_when == "up" else 1
        b, t = beta[i], tstats[i]
        ok = (b > 0) == (expected > 0) and abs(t) >= 2
        out["rules"].append({"group": r.group, "symbol": r.symbol, "seed": r.seed, "current": r.nifty_beta,
                             "beta": round(b, 4), "t": round(t, 2), "univariate_beta": round(uni_beta[1], 4),
                             "univariate_r2": round(uni_r2, 3), "suggested": round(abs(b), 3) if ok else None,
                             "note": "" if ok else ("wrong sign" if (b > 0) != (expected > 0) else "not significant (|t| < 2)")})
    return out


def write(result: dict) -> list[str]:
    """Replace nifty_beta in each fitted rule's line of tuning.yaml; returns the changed groups."""
    text, changed = DEFAULT_PATH.read_text(encoding="utf-8"), []
    for rule in result["rules"]:
        if rule["suggested"] is None:
            continue
        pattern = re.compile(rf"^(\s*{re.escape(rule['group'])}:\s*\{{.*?nifty_beta:\s*)[0-9.]+", re.MULTILINE)
        text, n = pattern.subn(lambda m: f"{m.group(1)}{rule['suggested']:g}", text, count=1)
        if n:
            changed.append(rule["group"])
    DEFAULT_PATH.write_text(text, encoding="utf-8")
    return changed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--days", type=int, default=720)
    parser.add_argument("--write", action="store_true", help="write significant, right-signed betas into data/tuning.yaml")
    args = parser.parse_args(argv)
    result = fit(args.days)
    print(f"NIFTY open gap ~ window moves: {result['sessions']} sessions {result['from']} -> {result['to']}, "
          f"R^2 {result['r2']}, intercept {result['intercept']:+.3f}%")
    print(f"{'group':<13}{'symbol':<8}{'beta':>9}{'t':>7}{'uni beta':>10}{'uni R2':>8}{'current':>9}{'suggest':>9}  note")
    for r in result["rules"]:
        print(f"{r['group']:<13}{r['symbol']:<8}{r['beta']:>+9.4f}{r['t']:>7.2f}{r['univariate_beta']:>+10.4f}"
              f"{r['univariate_r2']:>8.3f}{r['current']:>9g}{(r['suggested'] if r['suggested'] is not None else '-'):>9}  {r['note']}")
    if args.write:
        changed = write(result)
        print(f"Updated {DEFAULT_PATH.name}: {', '.join(changed) or 'nothing (no significant, right-signed beta)'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
