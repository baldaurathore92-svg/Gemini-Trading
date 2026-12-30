#!/usr/bin/env python3
"""One daily command for all engines with a capital split (MIX engine) — NSE Cash Delivery.

  Engine #1  daily_scanner_vps.py        Champion v3 (U5 + Amihud <= 1.0x): non-F&O midcap swing + #1 Gold/Silver ETF
  Engine #2  etf_w3_monthly_scanner.py   W3 Zero-STT domestic ETF dual momentum (monthly)
  Engine #3  engine3_momentum.py         12-1 month momentum Top-20 (monthly, last NSE session of the month)
  Engine #4  engine4_mean_reversion.py   R9c market-panic buyer (only when Breadth20 < 30%)

Engine #1 runs first and downloads today's NSE files (cash, F&O, holidays, corporate actions, ETF master, symbol
changes). If its stale-data or missing-day guard blocks (exit 2), nothing else runs. Engines #2 and #3 then use the
same fresh database (--no-fetch). Each engine gets its share of the capital:

  --mix allweather 50% v3 + 25% E3 (vol-target 15%) + 25% R9c   (backtest Apr 2021-Dec 2026, before tax:
                  20.5% CAGR, max DD -8.1%, every year >= +7.9%; see reports/allweather/REPORT.md)
  --mix growth    60% v3 + 40% E3            (backtest Apr 2021-Dec 2026, before tax: 24.4% CAGR, max DD -14.6%)
  --mix trio      40% v3 + 20% W3 + 40% E3   (22.9% CAGR, max DD -15.6%)
  --mix gemini    70% v3 + 30% W3            (16.1% CAGR, max DD -3.3%)
  --weights 0.5,0.1,0.4,0                    custom v3,W3,E3,E4 weights (sum 1)

Rebalance the capital split between engines once a year (first session of January), not more often.

Usage on VPS (cron 19:15 IST daily, again 20:30 IST):
  python3 run_all_engines_vps.py --capital 500000 --mix growth
  python3 run_all_engines_vps.py --capital 500000 --mix growth --open1 RAYMOND:617:40 --open3 TCS:12,RELIANCE:20
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
MIXES = {"allweather": (0.5, 0.0, 0.25, 0.25), "growth": (0.6, 0.0, 0.4, 0.0), "trio": (0.4, 0.2, 0.4, 0.0),
         "gemini": (0.7, 0.3, 0.0, 0.0)}
VOL_TARGET = {"allweather": 0.15}  # Engine #3 volatility target per mix


def _run(args: list[str], capture: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, *args], cwd=BASE_DIR, text=True, capture_output=capture)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--capital", type=float, required=True, help="Total account capital in INR")
    p.add_argument("--mix", choices=sorted(MIXES), default="allweather")
    p.add_argument("--weights", default=None, help="custom v3,W3,E3,E4 weights, e.g. 0.5,0.1,0.4,0")
    p.add_argument("--vol-target", type=float, default=None, help="Engine #3 volatility target (default per mix)")
    p.add_argument("--open1", default=None, help="Engine #1 open positions SYM:ENTRY:QTY,...")
    p.add_argument("--open2", default=None, help="Engine #2 open ETFs SYM:ENTRY,...")
    p.add_argument("--open3", default=None, help="Engine #3 holdings SYM:QTY,...")
    p.add_argument("--open4", default=None, help="Engine #4 holdings SYM:QTY:ENTRY_DATE,...")
    p.add_argument("--date", default=None, help="historical YYYY-MM-DD (offline, no NSE download)")
    p.add_argument("--allow-stale", action="store_true")
    a = p.parse_args()
    if a.capital <= 0:
        raise ValueError("--capital must be > 0")
    w = tuple(float(x) for x in a.weights.split(",")) if a.weights else MIXES[a.mix]
    if len(w) == 3:
        w = (*w, 0.0)
    if len(w) != 4 or min(w) < 0 or abs(sum(w) - 1.0) > 1e-6:
        raise ValueError("--weights needs four non-negative numbers (v3,W3,E3,E4) that sum to 1, e.g. 0.5,0,0.25,0.25")
    vt = a.vol_target if a.vol_target is not None else (0.0 if a.weights else VOL_TARGET.get(a.mix, 0.0))
    if w[0] <= 0:
        raise ValueError("Engine #1 does the NSE download and every data guard; give it a weight > 0")
    cap = [round(a.capital * x) for x in w]
    print("=" * 96)
    print(f"MIX ENGINE [{a.weights or a.mix}] | Capital ₹{a.capital:,.0f} -> #1 v3 ₹{cap[0]:,} | #2 W3 ₹{cap[1]:,} | "
          f"#3 Momentum ₹{cap[2]:,}{f' (vol-target {vt:.0%})' if vt else ''} | #4 Panic ₹{cap[3]:,}")
    print("Rebalance the split between engines only once a year (first session of January).")
    print("=" * 96, flush=True)

    hist = ["--date", a.date, "--no-fetch"] if a.date else []
    stale = ["--allow-stale"] if a.allow_stale else []
    e1 = ["daily_scanner_vps.py", "--capital", str(cap[0]), *hist, *stale]
    if a.open1:
        e1 += ["--open", a.open1]
    r1 = _run(e1)
    if r1.returncode != 0:
        print(f"\n🛑 Engine #1 stopped with exit {r1.returncode} (stale data / missing day / sync error). "
              "Engines #2 and #3 NOT run on unsafe data.", file=sys.stderr)
        raise SystemExit(r1.returncode)

    if cap[1] > 0:
        print("\n" + "#" * 96, flush=True)
        e2 = ["etf_w3_monthly_scanner.py", "--capital", str(cap[1]), *(["--date", a.date] if a.date else []), *stale]
        if a.open2:
            e2 += ["--open", a.open2]
        r2 = _run(e2, capture=True)
        print(r2.stdout, end="")
        if r2.stderr.strip():
            print(r2.stderr, file=sys.stderr, end="")
        if not a.date:
            import daily_scanner_vps as dsv

            dsv._send_telegram_if_configured(r2.stdout + (r2.stderr or ""))
    if cap[2] > 0:
        print("\n" + "#" * 96, flush=True)
        e3 = ["engine3_momentum.py", "--capital", str(cap[2]), "--no-fetch", *(["--date", a.date] if a.date else []), *stale]
        if a.open3:
            e3 += ["--open", a.open3]
        if vt:
            e3 += ["--vol-target", str(vt)]
        _run(e3)
    if cap[3] > 0:
        print("\n" + "#" * 96, flush=True)
        e4 = ["engine4_mean_reversion.py", "--mode", "panic", "--capital", str(cap[3]), "--no-fetch",
              *(["--date", a.date] if a.date else []), *stale]
        if a.open4:
            e4 += ["--open", a.open4]
        _run(e4)


if __name__ == "__main__":
    main()
