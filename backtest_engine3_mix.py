#!/usr/bin/env python3
"""Engine #3 (12-1M momentum) backtest, robustness checks, and mixes with Gemini's Engine #1 (Champion v3) and
Engine #2 (W3 ETF).

  python3 backtest_engine3_mix.py [--db data/trading_upstox.db] [--out reports/engine3] [--end 2026-12-28]

All results are before income tax. Charges use the same contract-note math as backtest_champion_v2_u5.py, idle
cash earns the real yearly LiquidBees yield (REAL_LIQ_YR), and v3 / W3 come unchanged from
backtest_champion_v2_u5.py (run_u5_champion, run_w3_etf).

Writes to --out: summary.json, yearly.csv, grid.csv, walk_forward.csv, mixes.csv, e3_trades.csv, equity.csv and
equity.png / drawdown.png when matplotlib is installed.
"""

from __future__ import annotations

import argparse
import itertools
import json
import sqlite3
import time
from pathlib import Path

import numpy as np
import pandas as pd

import backtest_champion_v2_u5 as G
import engine3_momentum as E3

CAPITAL = 500_000.0
FRICTION = 0.0015  # cost of moving money between engines at the yearly rebalance


def mix(curves: dict[str, pd.Series], weights: dict[str, float] | str, friction: float = FRICTION) -> pd.Series:
    """Value of a portfolio that holds the engines in `weights` and rebalances on the first session of every
    calendar year. weights='riskparity' sets each year's weights to 1 / trailing-252-day volatility."""
    df = pd.DataFrame(curves).dropna()
    rets = df.pct_change().fillna(0.0)
    names = list(df.columns)
    value = CAPITAL
    out = []
    hold = None
    year = None
    for i, dt in enumerate(df.index):
        if dt[:4] != year:
            year = dt[:4]
            if weights == "riskparity":
                hist = rets.iloc[max(0, i - 252):i]
                vol = hist.std() if len(hist) >= 60 else pd.Series(1.0, index=names)
                w = (1.0 / vol.replace(0, np.nan)).fillna(0.0)
                w = (w / w.sum()).to_dict()
            else:
                w = weights
            target = {n: value * w.get(n, 0.0) for n in names}
            if hold is not None:
                value -= friction * sum(abs(hold[n] - target[n]) for n in names) / 2
                target = {n: value * w.get(n, 0.0) for n in names}
            hold = target
        else:
            for n in names:
                hold[n] *= 1.0 + rets.at[dt, n]
        value = sum(hold.values())
        out.append(value)
    return pd.Series(out, index=df.index)


def rebase(s: pd.Series, start: str, end: str) -> pd.Series:
    s = s[(s.index >= start) & (s.index <= end)].dropna()
    return s / s.iloc[0] * CAPITAL


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=str(G.DB_PATH))
    ap.add_argument("--out", default="reports/engine3")
    ap.add_argument("--start", default="2021-03-01", help="first Engine #3 signal month (needs 13 months of data)")
    ap.add_argument("--end", default="2026-12-28")
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    conn = sqlite3.connect(f"file:{a.db}?mode=ro", uri=True)
    liq = G.REAL_LIQ_YR

    print("[1/6] Engine #3 panel (adjusted prices) ...", flush=True)
    piv = E3.load_panel(conn, last_dt=a.end, master_path=G.ETF_MASTER_PATH)
    base = E3.Params()

    print("[2/6] Engine #3 default + cost stress + capital sizes ...", flush=True)
    runs = {
        "E3 ₹5L (default)": dict(p=base, capital=CAPITAL),
        "E3 ₹5L 2x slippage + ₹20/order": dict(p=base, capital=CAPITAL, slip=0.003, brokerage=20.0),
        "E3 ₹2L": dict(p=base, capital=200_000.0),
        "E3 ₹2L Top-10": dict(p=E3.Params(top_n=10), capital=200_000.0),
        "E3 ₹5L no idle-cash interest": dict(p=base, capital=CAPITAL, no_liq=True),
    }
    res = {}
    for name, kw in runs.items():
        no_liq = kw.pop("no_liq", False)
        res[name] = E3.simulate(piv, kw.pop("p"), start=a.start, end=a.end, liq_rates=None if no_liq else liq, **kw)
    e3 = res["E3 ₹5L (default)"]
    window = (e3["equity"].index[0], e3["equity"].index[-1])

    print("[3/6] Parameter grid (27 combinations) ...", flush=True)
    grid_rows, grid_eq = [], {}
    for lb, top, reg in itertools.product((6, 9, 12), (10, 20, 30), ("none", "breadth50", "trend200")):
        p = E3.Params(lookback_m=lb, top_n=top, regime=reg)
        r = E3.simulate(piv, p, start=a.start, end=a.end, liq_rates=liq)
        eq = rebase(r["equity"], *window)
        grid_eq[p.label()] = eq
        grid_rows.append({"lookback_m": lb, "top_n": top, "regime": reg, "trades": len(r["trades"]),
                          **E3.metrics(eq, CAPITAL)})
    grid = pd.DataFrame(grid_rows)

    print("[4/6] Walk-forward (choose on previous 2 years by Calmar, apply next year) ...", flush=True)
    wf_rows, wf_rets = [], []
    years = sorted({d[:4] for d in e3["equity"].index})
    for y in years[2:]:
        tr_start, tr_end = f"{int(y) - 2}-01-01", f"{int(y) - 1}-12-31"
        best, best_score = None, -1e9
        for label, eq in grid_eq.items():
            part = eq[(eq.index >= tr_start) & (eq.index <= tr_end)]
            if len(part) < 120:
                continue
            m = E3.metrics(part / part.iloc[0] * CAPITAL, CAPITAL)
            score = m["calmar"]
            if score > best_score:
                best, best_score = label, score
        eq = grid_eq[best]
        prev = eq[eq.index < f"{y}-01-01"]
        part = eq[(eq.index >= f"{y}-01-01") & (eq.index <= f"{y}-12-31")]
        r = part.pct_change()
        r.iloc[0] = part.iloc[0] / prev.iloc[-1] - 1
        wf_rets.append(r)
        path = pd.concat([pd.Series([prev.iloc[-1]]), part.reset_index(drop=True)])
        wf_rows.append({"year": y, "chosen": best, "train_calmar": best_score,
                        "oos_ret%": round((part.iloc[-1] / prev.iloc[-1] - 1) * 100, 2),
                        "oos_dd%": round(float(((path / path.cummax() - 1) * 100).min()), 2),
                        "default_ret%": round((rebase(e3["equity"], *window)[lambda s: (s.index >= f'{y}-01-01') & (s.index <= f'{y}-12-31')].iloc[-1]
                                               / rebase(e3["equity"], *window)[lambda s: s.index < f'{y}-01-01'].iloc[-1] - 1) * 100, 2)})
    wf_eq = (1 + pd.concat(wf_rets)).cumprod() * CAPITAL
    wf = pd.DataFrame(wf_rows)

    print("[5/6] Gemini Engine #1 (Champion v3) and Engine #2 (W3) ...", flush=True)
    dates, by_dt, reg, get_fo_set, ret_piv = G.load_clean_4yr_dataset(conn)
    _, v3_trades, v3_edf = G.run_u5_champion(dates, by_dt, reg, get_fo_set, ret_piv, initial_capital=CAPITAL,
                                             max_pos=6, risk_pct=0.016, max_pos_pct=0.28, liq_rate=-1.0, amihud_max=1.0)
    w3_edf, _ = G.run_w3_etf(dates, by_dt, initial_capital=CAPITAL, rebal_offset=0, liq_rate=-1.0)
    conn.close()

    print("[6/6] Mixes, benchmarks, report files ...", flush=True)
    ac = piv["adj_close"]
    curves = {
        "E3": rebase(e3["equity"], *window),
        "v3": rebase(v3_edf["equity"], *window),
        "W3": rebase(w3_edf["equity"], *window),
    }
    bench = {"Nifty 50 (NIFTYBEES)": rebase(ac["NIFTYBEES"].dropna(), *window)}
    mid = "MOMID100" if "MOMID100" in ac else None
    if mid:
        bench["Midcap 100 (MOMID100)"] = rebase(ac[mid].dropna(), *window)
    mixes_def = {
        "50% v3 + 50% E3": {"v3": 0.5, "E3": 0.5},
        "60% v3 + 40% E3": {"v3": 0.6, "E3": 0.4},
        "40% v3 + 20% W3 + 40% E3": {"v3": 0.4, "W3": 0.2, "E3": 0.4},
        "34% v3 + 33% W3 + 33% E3": {"v3": 0.34, "W3": 0.33, "E3": 0.33},
        "70% v3 + 30% W3 (Gemini)": {"v3": 0.7, "W3": 0.3},
        "Risk-parity v3 + W3 + E3": "riskparity",
    }
    series = {**{f"{k} alone": v for k, v in curves.items()}, **bench,
              "E3 walk-forward": rebase(wf_eq, wf_eq.index[0], window[1])}
    for name, w in mixes_def.items():
        series[name] = mix(curves, w)
    mix_rows = []
    for name, s in series.items():
        m = E3.metrics(s, float(s.iloc[0]))
        y = E3.yearly(s)
        worst = float(y["ret%"].min())
        mix_rows.append({"portfolio": name, "from": s.index[0], **m, "worst_year%": worst})
    mixes = pd.DataFrame(mix_rows)
    yearly_tbl = pd.concat({k: E3.yearly(v)["ret%"] for k, v in series.items()}, axis=1)
    yearly_dd = pd.concat({k: E3.yearly(v)["dd%"] for k, v in series.items()}, axis=1)
    corr = pd.DataFrame({k: v.pct_change() for k, v in {**curves, **bench}.items()}).dropna().corr().round(3)

    def stats_of(r):
        t = r["trades"]
        win = float((t["net"] > 0).mean() * 100) if len(t) else 0.0
        pf = float(t.loc[t.net > 0, "net"].sum() / abs(t.loc[t.net <= 0, "net"].sum())) if (t.net <= 0).any() else 99.0
        return {"trades": len(t), "win%": round(win, 1), "pf": round(pf, 2), "charges": round(r["charges"], 0),
                "avg_positions": round(float(r["n_pos"].mean()), 1), **r["blocked"],
                **E3.metrics(r["equity"], float(r["equity"].iloc[0]))}

    e3_stats = {k: stats_of(v) for k, v in res.items()}
    t = e3["trades"].sort_values("net", ascending=False)
    top_share = float(t["net"].head(10).sum() / t["net"].sum() * 100) if t["net"].sum() > 0 else None

    grid.to_csv(out / "grid.csv", index=False)
    wf.to_csv(out / "walk_forward.csv", index=False)
    mixes.to_csv(out / "mixes.csv", index=False)
    yearly_tbl.to_csv(out / "yearly.csv")
    yearly_dd.to_csv(out / "yearly_dd.csv")
    corr.to_csv(out / "correlation.csv")
    e3["trades"].to_csv(out / "e3_trades.csv", index=False)
    pd.DataFrame(series).to_csv(out / "equity.csv")
    summary = {"window": window, "e3": e3_stats, "top10_share_of_profit%": top_share,
               "v3_trades": len(v3_trades), "seconds": round(time.time() - t0)}
    (out / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False, default=str))

    try:
        import os

        os.environ.setdefault("MPLCONFIGDIR", "/tmp/mpl")
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt

        show = ["E3 alone", "v3 alone", "W3 alone", "Nifty 50 (NIFTYBEES)", "50% v3 + 50% E3",
                "40% v3 + 20% W3 + 40% E3", "Risk-parity v3 + W3 + E3"]
        fig, ax = plt.subplots(figsize=(11, 6))
        for k in show:
            s = series[k]
            ax.plot(pd.to_datetime(s.index), s / 1e5, label=k, lw=2.2 if "%" in k or "parity" in k else 1.3)
        ax.set_yscale("log")
        ax.set_ylabel("₹ lakh (start ₹5 lakh, log scale)".replace("₹", "Rs "))
        ax.set_title("Engine #3 and mixes, before tax (Apr 2021 - Dec 2026)")
        ax.grid(alpha=0.3)
        ax.legend(fontsize=8)
        fig.tight_layout()
        fig.savefig(out / "equity.png", dpi=120)
        fig, ax = plt.subplots(figsize=(11, 4))
        for k in show:
            s = series[k]
            ax.plot(pd.to_datetime(s.index), (s / s.cummax() - 1) * 100, label=k, lw=1.2)
        ax.set_ylabel("drawdown %")
        ax.grid(alpha=0.3)
        ax.legend(fontsize=7, ncol=2)
        fig.tight_layout()
        fig.savefig(out / "drawdown.png", dpi=120)
    except ImportError:
        print("matplotlib not installed: no charts")

    pd.set_option("display.width", 200)
    print("\nE3 runs:\n", pd.DataFrame(e3_stats).T.to_string())
    print("\nGrid (sorted by Calmar):\n", grid.sort_values("calmar", ascending=False).to_string(index=False))
    print("\nWalk-forward:\n", wf.to_string(index=False))
    print("\nPortfolios:\n", mixes.to_string(index=False))
    print("\nYearly return %:\n", yearly_tbl.T.to_string())
    print("\nYearly max DD %:\n", yearly_dd.T.to_string())
    print("\nCorrelation of daily returns:\n", corr.to_string())
    print(f"\nTop-10 E3 trades = {top_share:.0f}% of E3 net profit | done in {time.time() - t0:.0f}s")


if __name__ == "__main__":
    main()
