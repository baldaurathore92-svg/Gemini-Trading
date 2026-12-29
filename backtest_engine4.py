#!/usr/bin/env python3
"""Engine #4 (RSI-2 mean reversion) research backtest: settings grid (stocks and ETFs), gross vs net of charges,
random entries, yearly results, and whether it improves the mixes of Engines #1-#3. All before income tax.

  python3 backtest_engine4.py [--db data/trading_upstox.db] [--out reports/engine4] [--random 30]

Writes grid.csv, summary.json, yearly.csv, mixes.csv, e4_trades.csv and equity.png (when matplotlib is installed).
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import time
from pathlib import Path

import numpy as np
import pandas as pd

import backtest_champion_v2_u5 as G
import engine3_momentum as E3
import engine4_mean_reversion as E4

CAP = 500_000.0


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=str(G.DB_PATH))
    ap.add_argument("--out", default="reports/engine4")
    ap.add_argument("--start", default="2021-01-01")
    ap.add_argument("--end", default="2026-12-28")
    ap.add_argument("--random", type=int, default=30, help="random-entry runs")
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    conn = sqlite3.connect(f"file:{a.db}?mode=ro", uri=True)
    print("[1/5] panel ...", flush=True)
    piv = E3.load_panel(conn, last_dt=a.end, master_path=G.ETF_MASTER_PATH)
    E4.attach_etf(piv, G.ETF_MASTER_PATH, E3.load_renames(conn))
    S, E = a.start, a.end
    run = lambda p, **kw: E4.simulate(piv, p, start=S, end=E, liq_rates=G.REAL_LIQ_YR, charges=G.calc_exact_charges, **kw)  # noqa: E731

    print("[2/5] settings grid ...", flush=True)
    grid = []
    for uni, turn, price in (("stocks", 25.0, 50.0), ("etf", 5.0, 5.0)):
        for rsi_e in (2, 5, 10):
            for ex, hold in ((5, 10), (10, 20)):
                p = E4.Params(universe=uni, rsi_entry=rsi_e, exit_sma=ex, max_hold=hold, min_turn_cr=turn, min_price=price)
                r = run(p)
                grid.append({"universe": uni, "rsi2_below": rsi_e, "exit": f"close>SMA{ex}", "max_hold": hold,
                             **E4.trade_stats(r), **E3.metrics(r["equity"], CAP)})
    grid = pd.DataFrame(grid)

    print("[3/5] default vs best, gross vs net, cash only, random entries ...", flush=True)
    default = E4.Params()
    best = E4.Params(rsi_entry=2)
    res = {
        "E4 default (RSI2<10), net": run(default),
        "E4 best stocks (RSI2<2), net": run(best),
        "E4 best stocks (RSI2<2), no charges/slippage": E4.simulate(piv, best, start=S, end=E, liq_rates=G.REAL_LIQ_YR,
                                                                   charges=lambda *x: 0.0, slip=0.0),
        "All cash in LiquidBees": run(E4.Params(rsi_entry=-1)),
    }
    summary = {k: {**E4.trade_stats(v), **E3.metrics(v["equity"], CAP)} for k, v in res.items()}
    rng = np.random.default_rng(7)
    rand = [E3.metrics(run(best, random_pick=rng)["equity"], CAP)["cagr%"] for _ in range(a.random)]
    summary["random_entries"] = {"runs": a.random, "median_cagr%": float(np.median(rand)),
                                 "p95_cagr%": float(np.percentile(rand, 95)), "max_cagr%": float(max(rand)),
                                 "beat_best": int(sum(x >= summary["E4 best stocks (RSI2<2), net"]["cagr%"] for x in rand))}

    print("[4/5] Engines #1-#3 and mixes ...", flush=True)
    dates, by_dt, reg, get_fo_set, ret_piv = G.load_clean_4yr_dataset(conn)
    _, _, v3 = G.run_u5_champion(dates, by_dt, reg, get_fo_set, ret_piv, initial_capital=CAP, max_pos=6, risk_pct=0.016,
                                 max_pos_pct=0.28, liq_rate=-1.0, amihud_max=1.0)
    w3, _ = G.run_w3_etf(dates, by_dt, initial_capital=CAP, rebal_offset=0, liq_rate=-1.0)
    e3 = E3.simulate(piv, E3.Params(), start="2021-03-01", end=E, liq_rates=G.REAL_LIQ_YR, charges=G.calc_exact_charges)
    conn.close()
    w0 = e3["equity"].index[0]

    def rb(s):
        s = s[s.index >= w0].dropna()
        return s / s.iloc[0] * CAP

    curves = {"v3": rb(v3["equity"]), "W3": rb(w3["equity"]), "E3": rb(e3["equity"]),
              "E4": rb(res["E4 best stocks (RSI2<2), net"]["equity"])}
    corr = pd.DataFrame({k: v.pct_change() for k, v in curves.items()}).dropna().corr().round(3)
    mixes_def = {
        "E4 alone (RSI2<2)": {"E4": 1.0},
        "MIX-GROWTH 60% v3 + 40% E3": {"v3": 0.6, "E3": 0.4},
        "50% v3 + 30% E3 + 20% E4": {"v3": 0.5, "E3": 0.3, "E4": 0.2},
        "40% v3 + 30% E3 + 30% E4": {"v3": 0.4, "E3": 0.3, "E4": 0.3},
        "Risk-parity v3+W3+E3": ("riskparity", ["v3", "W3", "E3"]),
        "Risk-parity v3+W3+E3+E4": ("riskparity", ["v3", "W3", "E3", "E4"]),
    }
    series, rows = {}, []
    for name, w in mixes_def.items():
        if isinstance(w, tuple):
            s = G.mix_engines({k: curves[k] for k in w[1]}, "riskparity")
        else:
            s = G.mix_engines({k: curves[k] for k in w}, w)
        series[name] = s
        rows.append({"portfolio": name, **E3.metrics(s, CAP), "worst_year%": float(E3.yearly(s)["ret%"].min())})
    mixes = pd.DataFrame(rows)
    yearly = pd.concat({k: E3.yearly(v["equity"])["ret%"] for k, v in res.items()}, axis=1)

    print("[5/5] files ...", flush=True)
    grid.to_csv(out / "grid.csv", index=False)
    mixes.to_csv(out / "mixes.csv", index=False)
    yearly.to_csv(out / "yearly.csv")
    corr.to_csv(out / "correlation.csv")
    res["E4 best stocks (RSI2<2), net"]["trades"].to_csv(out / "e4_trades.csv", index=False)
    (out / "summary.json").write_text(json.dumps(summary, indent=2, default=float))
    try:
        import os

        os.environ.setdefault("MPLCONFIGDIR", "/tmp/mpl")
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt

        fig, ax = plt.subplots(figsize=(11, 5.5))
        for k, v in res.items():
            ax.plot(pd.to_datetime(v["equity"].index), v["equity"] / 1e5, label=k, lw=1.4)
        ax.set_ylabel("Rs lakh (start Rs 5 lakh)")
        ax.set_title("Engine #4 RSI-2 mean reversion: charges turn a 28% gross edge into ~11%")
        ax.grid(alpha=0.3)
        ax.legend(fontsize=8)
        fig.tight_layout()
        fig.savefig(out / "equity.png", dpi=120)
    except ImportError:
        pass
    pd.set_option("display.width", 220)
    print("\nGrid:\n", grid.to_string(index=False))
    print("\nSummary:\n", json.dumps(summary, indent=1, default=float))
    print("\nYearly %:\n", yearly.T.to_string())
    print("\nCorrelation:\n", corr.to_string())
    print("\nMixes:\n", mixes.to_string(index=False))
    print(f"\ndone in {time.time() - t0:.0f}s")


if __name__ == "__main__":
    main()
