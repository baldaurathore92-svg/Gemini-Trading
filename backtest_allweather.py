#!/usr/bin/env python3
"""ALL-WEATHER mix backtest: Engine #1 v3 + Engine #3 momentum (vol-target 15%) + Engine #4 R9c panic buyer.

  python3 backtest_allweather.py [--db data/trading_upstox.db] [--out reports/allweather]

All before income tax, Rs 5 lakh, real yearly LiquidBees on idle cash, exact contract-note charges. Engines run
unchanged from their scripts (backtest_champion_v2_u5.run_u5_champion, engine3_momentum.simulate,
engine4_mean_reversion.simulate with PANIC). Robustness: slippage stress, Engine #3 vol-target grid, R9c settings
grid with a walk-forward, random picks on the same panic days, start-date and weight sensitivity.
Writes mixes.csv, yearly.csv, yearly_dd.csv, correlation.csv, robustness.csv, summary.json and equity.png.
"""

from __future__ import annotations

import argparse
import dataclasses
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
START, END = "2021-03-01", "2026-12-28"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=str(G.DB_PATH))
    ap.add_argument("--out", default="reports/allweather")
    ap.add_argument("--random", type=int, default=20)
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    conn = sqlite3.connect(f"file:{a.db}?mode=ro", uri=True)
    print("[1/5] panel ...", flush=True)
    piv = E3.load_panel(conn, last_dt=END, master_path=G.ETF_MASTER_PATH)
    renames = E3.load_renames(conn)
    E4.attach_etf(piv, G.ETF_MASTER_PATH, renames)
    E4.attach_fo(piv, conn, renames)
    kw = dict(start=START, end=END, liq_rates=G.REAL_LIQ_YR, charges=G.calc_exact_charges)

    print("[2/5] engines ...", flush=True)
    e3vt = E3.simulate(piv, E3.Params(vol_target=0.15), **kw)
    e3 = E3.simulate(piv, E3.Params(), **kw)
    r9 = E4.simulate(piv, E4.PANIC, slip=0.0015, **kw)
    r9_3x = E4.simulate(piv, E4.PANIC, slip=0.0024, **kw)
    dates, by_dt, reg, get_fo_set, ret_piv = G.load_clean_4yr_dataset(conn)
    _, _, v3 = G.run_u5_champion(dates, by_dt, reg, get_fo_set, ret_piv, initial_capital=CAP, max_pos=6, risk_pct=0.016,
                                 max_pos_pct=0.28, liq_rate=-1.0, amihud_max=1.0)
    _, _, v3t = G.run_u5_champion(dates, by_dt, reg, get_fo_set, ret_piv, initial_capital=CAP, max_pos=6, risk_pct=0.016,
                                  max_pos_pct=0.28, liq_rate=-1.0, amihud_max=1.0, slip_stock=0.0024, delivery_brok=20.0)
    w3, _ = G.run_w3_etf(dates, by_dt, initial_capital=CAP, rebal_offset=0, liq_rate=-1.0)
    w0 = e3vt["equity"].index[0]

    def rb(s: pd.Series) -> pd.Series:
        s = s[s.index >= w0].dropna()
        return s / s.iloc[0] * CAP

    C = {"v3": rb(v3["equity"]), "v3_torture": rb(v3t["equity"]), "W3": rb(w3["equity"]), "E3": rb(e3["equity"]),
         "E3vt": rb(e3vt["equity"]), "R9c": rb(r9["equity"]), "R9c_3x": rb(r9_3x["equity"]),
         "Nifty50": rb(piv["adj_close"]["NIFTYBEES"].dropna())}

    print("[3/5] mixes ...", flush=True)
    mixes = {
        "ALL-WEATHER 50% v3 + 25% E3vt + 25% R9c": {"v3": .5, "E3vt": .25, "R9c": .25},
        "ALL-WEATHER, torture (v3 3x slip + ₹20, R9c 3x slip)": {"v3_torture": .5, "E3vt": .25, "R9c_3x": .25},
        "40% v3 + 30% E3vt + 30% R9c": {"v3": .4, "E3vt": .3, "R9c": .3},
        "60% v3 + 20% E3vt + 20% R9c": {"v3": .6, "E3vt": .2, "R9c": .2},
        "70% v3 + 30% R9c": {"v3": .7, "R9c": .3},
        "MIX-GROWTH 60% v3 + 40% E3": {"v3": .6, "E3": .4},
        "Gemini 70% v3 + 30% W3": {"v3": .7, "W3": .3},
    }
    series = {"Engine #1 v3": C["v3"], "Engine #3 E3 (vol-target 15%)": C["E3vt"], "Engine #3 E3 (no target)": C["E3"],
              "Engine #4 R9c panic": C["R9c"], "Nifty 50": C["Nifty50"]}
    for name, w in mixes.items():
        series[name] = G.mix_engines({k: C[k] for k in w}, w)
    rows = []
    for name, s in series.items():
        y = E3.yearly(s)
        rows.append({"portfolio": name, **E3.metrics(s, CAP), "worst_year%": float(y["ret%"].min()),
                     "worst_year_dd%": float(y["dd%"].min())})
    tbl = pd.DataFrame(rows)
    yearly = pd.concat({k: E3.yearly(v)["ret%"] for k, v in series.items()}, axis=1).T
    yearly_dd = pd.concat({k: E3.yearly(v)["dd%"] for k, v in series.items()}, axis=1).T
    corr = pd.DataFrame({k: C[k].pct_change() for k in ("v3", "W3", "E3vt", "R9c", "Nifty50")}).dropna().corr().round(3)

    print("[4/5] robustness ...", flush=True)
    rob = []
    aw = {"v3": .5, "E3vt": .25, "R9c": .25}
    for vt in (0.12, 0.15, 0.20):
        e = rb(E3.simulate(piv, E3.Params(vol_target=vt), **kw)["equity"])
        m = E3.metrics(G.mix_engines({"v3": C["v3"], "E3vt": e, "R9c": C["R9c"]}, aw), CAP)
        rob.append({"test": f"E3 vol-target {vt:.0%} in the mix", **m, **{f"E3 alone {k}": v for k, v in E3.metrics(e, CAP).items() if k in ('cagr%', 'dd%')}})
    grid = {}
    for b in (0.25, 0.30, 0.35):
        for rs in (10, 15, 20):
            pp = dataclasses.replace(E4.PANIC, panic_b20=b, rsi_entry=float(rs))
            grid[(b, rs)] = E4.simulate(piv, pp, slip=0.0015, **kw)["equity"]
            rob.append({"test": f"R9c Breadth20<{b:.0%} RSI2<{rs}", **E3.metrics(grid[(b, rs)], CAP)})
    wf, wf_rows = [], []
    for y in range(2022, 2027):
        best, bs = None, -1e9
        for k, eq in grid.items():
            part = eq[(eq.index >= f"{y - 2}-01-01") & (eq.index <= f"{y - 1}-12-31")]
            if len(part) > 60:
                m = E3.metrics(part / part.iloc[0] * CAP, CAP)
                if m["calmar"] > bs:
                    best, bs = k, m["calmar"]
        eq = grid[best]
        prev, part = eq[eq.index < f"{y}-01-01"], eq[(eq.index >= f"{y}-01-01") & (eq.index <= f"{y}-12-31")]
        r = part.pct_change()
        r.iloc[0] = part.iloc[0] / prev.iloc[-1] - 1
        wf.append(r)
        wf_rows.append({"year": y, "chosen_b20_rsi": str(best), "oos_ret%": round((part.iloc[-1] / prev.iloc[-1] - 1) * 100, 2)})
    wf_eq = (1 + pd.concat(wf)).cumprod() * CAP
    rob.append({"test": "R9c walk-forward 2022-2026 (settings from previous 2 years)", **E3.metrics(wf_eq, CAP)})
    rng = np.random.default_rng(11)
    rand = [E3.metrics(E4.simulate(piv, E4.PANIC, slip=0.0015, random_pick=rng, **kw)["equity"], CAP)["cagr%"]
            for _ in range(a.random)]
    rob.append({"test": f"R9c random picks on the same panic days ({a.random} runs): median", "cagr%": float(np.median(rand)),
                "max_random_cagr%": float(max(rand))})
    for st in ("2022-01-01", "2023-01-01"):
        s = G.mix_engines({k: C[k][C[k].index >= st] for k in aw}, aw)
        rob.append({"test": f"ALL-WEATHER starting {st}", **E3.metrics(s, float(s.iloc[0]))})
    rob = pd.DataFrame(rob)
    conn.close()

    print("[5/5] files ...", flush=True)
    tbl.to_csv(out / "mixes.csv", index=False)
    yearly.to_csv(out / "yearly.csv")
    yearly_dd.to_csv(out / "yearly_dd.csv")
    corr.to_csv(out / "correlation.csv")
    rob.to_csv(out / "robustness.csv", index=False)
    pd.DataFrame(wf_rows).to_csv(out / "r9c_walk_forward.csv", index=False)
    r9["trades"].to_csv(out / "r9c_trades.csv", index=False)
    pd.DataFrame(series).to_csv(out / "equity.csv")
    summary = {"window": [w0, END], "r9c": {**E4.trade_stats(r9), **E3.metrics(r9["equity"], CAP)},
               "e3vt": {"trades": len(e3vt["trades"]), "avg_exposure": round(float(e3vt["exposure"].mean()), 3),
                        **E3.metrics(e3vt["equity"], CAP)}, "seconds": round(time.time() - t0)}
    (out / "summary.json").write_text(json.dumps(summary, indent=2, default=float))
    try:
        import os

        os.environ.setdefault("MPLCONFIGDIR", "/tmp/mpl")
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt

        fig, (ax, ax2) = plt.subplots(2, 1, figsize=(11, 8), sharex=True, gridspec_kw={"height_ratios": [2, 1]})
        for k in ("ALL-WEATHER 50% v3 + 25% E3vt + 25% R9c", "MIX-GROWTH 60% v3 + 40% E3", "Gemini 70% v3 + 30% W3",
                  "Engine #3 E3 (no target)", "Nifty 50"):
            s = series[k]
            ax.plot(pd.to_datetime(s.index), s / 1e5, label=k, lw=2.4 if k.startswith("ALL") else 1.2)
            ax2.plot(pd.to_datetime(s.index), (s / s.cummax() - 1) * 100, lw=2.0 if k.startswith("ALL") else 1.0)
        ax.set_yscale("log")
        ax.set_ylabel("Rs lakh (log)")
        ax.set_title("ALL-WEATHER mix vs others, before tax (Apr 2021 - Dec 2026)")
        ax.legend(fontsize=8)
        ax.grid(alpha=0.3)
        ax2.set_ylabel("drawdown %")
        ax2.grid(alpha=0.3)
        fig.tight_layout()
        fig.savefig(out / "equity.png", dpi=120)
    except ImportError:
        pass
    pd.set_option("display.width", 230)
    print("\n", tbl.to_string(index=False))
    print("\nYearly %:\n", yearly.to_string())
    print("\nYearly DD %:\n", yearly_dd.to_string())
    print("\nCorrelation:\n", corr.to_string())
    print("\nRobustness:\n", rob.to_string(index=False))
    print("\nR9c walk-forward:\n", pd.DataFrame(wf_rows).to_string(index=False))
    print(json.dumps(summary, indent=1, default=float))
    print(f"done in {time.time() - t0:.0f}s")


if __name__ == "__main__":
    main()
