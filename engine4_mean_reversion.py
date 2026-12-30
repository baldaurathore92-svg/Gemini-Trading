#!/usr/bin/env python3
"""Engine #4: Short-term Mean Reversion in long-term uptrends (RSI-2 pullback), NSE Cash Delivery.

Rules (fixed before testing; the backtest also shows a parameter grid, a walk-forward and random entries):
- Universe, every day from that day's bhavcopy: EQ-series stocks (no ETFs / debt funds), 20-day median turnover
  >= ₹25 Cr, close >= ₹50, at least 220 sessions of history, no unexplained >40% overnight gap in 12 months.
  F&O stocks are allowed (only cash delivery is traded).
- Trend: adjusted close above its 200-day average (buy dips only in uptrends).
- Entry signal (after the close): RSI(2) < 10 on adjusted closes. Most oversold first; at most 2 new buys a day.
- Portfolio: at most 10 stocks, equal weight (capital / 10). Buy at the next session's open.
- Exit signal (after the close): adjusted close above its 5-day average, or 10 sessions held, or close 15% below
  the entry price. Sell at the next session's open.
- Circuit: no buy when locked at the upper circuit; a sell locked at the lower circuit is tried the next day.
- Idle cash: LIQUIDBEES / LIQUIDCASE.

Prices are adjusted for bonus, split, consolidation and demerger (engine3_momentum.load_panel), so a corporate
action never looks like a crash. Data: the same SQLite as daily_scanner_vps.py, refreshed from NSE unless --no-fetch.

DEFAULT --mode panic (R9c, first found by Gemini): buys ONLY on market-panic days (Breadth20 < 30% of liquid
stocks above EMA20), non-F&O stocks >= ₹25 Cr above their EMA200 with RSI(2) < 15 and a 3-day fall of >= 5%; max 5
stocks; exit at the next open after a close above EMA5, a close 10% below entry, or 10 sessions. Idle ~75% of the
time. Backtest 2021-04..2026-12 (total-return prices, 0.15% slippage, before tax): ~23% CAGR, max DD ~-17%, every year
positive, correlation -0.02 with Engine #1 (reports/allweather/REPORT.md).

--mode daily (RSI-2 every day): ⚠️ research only. After delivery charges (STT 0.1% each side) it earned ~10.8% a year 2021-26 with a -16% drawdown,
below Nifty, and it lowered every mix of Engines #1-#3 (reports/engine4/REPORT.md). Not part of run_all_engines_vps.py.

Usage (cron after daily_scanner_vps.py, e.g. 19:15 IST daily; orders at the next open):
  python3 engine4_mean_reversion.py --capital 200000
  python3 engine4_mean_reversion.py --capital 200000 --open TCS:12:2026-12-21,INFY:20:2026-12-24   # SYM:QTY:ENTRY_DATE
  python3 engine4_mean_reversion.py --capital 200000 --no-fetch --date 2026-11-30
"""

from __future__ import annotations

import argparse
import math
import sqlite3
import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

import engine3_momentum as E3

MIN_ORDER = 2_000.0


@dataclass(frozen=True)
class Params:
    rsi_entry: float = 10.0
    max_pos: int = 10
    max_new_per_day: int = 2
    exit_sma: int = 5
    max_hold: int = 10
    stop_pct: float = 0.15  # exit when the close is this far below the entry (0 = no stop)
    trend_sma: int = 200
    min_turn_cr: float = 25.0
    min_price: float = 50.0
    universe: str = "stocks"  # stocks | etf (domestic equity + gold/silver ETFs: ~0.04% charges instead of ~0.25%)
    mode: str = "daily"  # daily | panic (R9c: buy only when market breadth collapses)
    panic_b20: float = 0.30  # panic mode: fewer than 30% of liquid stocks above their EMA20
    drop3: float = -0.05  # panic mode: stock fell at least 5% in 3 sessions

    def label(self) -> str:
        if self.mode == "panic":
            return (f"PANIC R9c (Breadth20<{self.panic_b20:.0%}, non-F&O, RSI2<{self.rsi_entry:g}, 3d<={self.drop3:.0%}, "
                    f"EMA5-exit, hold<={self.max_hold}, max{self.max_pos}, stop{self.stop_pct:.0%})")
        return (f"{self.universe.upper()} RSI2<{self.rsi_entry:g} SMA{self.exit_sma}-exit hold<={self.max_hold} "
                f"max{self.max_pos} stop{self.stop_pct:.0%}")


PANIC = Params(mode="panic", rsi_entry=15.0, max_pos=5, max_new_per_day=5, max_hold=10, stop_pct=0.10)


INTL_PAT = "MON100|MAFANG|HNGSNGBEES|MASPTOP50|MONQ50|MAHKTECH|EBBETF|NASDAQ|HANGSENG|FANG|SP500"


def etf_classes(master_path: Path, renames: dict[str, str]) -> tuple[dict[str, str], dict[str, str]]:
    """(symbol -> EQ_ETF | COMM_ETF, symbol -> underlying key) for domestic equity and gold/silver ETFs."""
    etf = pd.read_csv(master_path)
    etf.columns = [c.strip() for c in etf.columns]
    cls, key = {}, {}
    for sym, typ, uk in zip(etf["Symbol"].astype(str).str.strip(), etf["ETF Underlying"].astype(str).str.strip().str.upper(),
                            etf["Underlying Key"].astype(str).str.strip()):
        if typ not in ("EQUITY", "COMMODITY") or pd.Series([sym]).str.contains(INTL_PAT, regex=True).iloc[0]:
            continue
        c = "EQ_ETF" if typ == "EQUITY" else "COMM_ETF"
        for s in {sym, renames.get(sym, sym)}:
            cls[s], key[s] = c, uk
    return cls, key


def rsi(close: pd.DataFrame, n: int = 2) -> pd.DataFrame:
    """Wilder RSI per column (NaN gaps stay NaN)."""
    d = close.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return 100 - 100 / (1 + up / dn.replace(0, np.nan))


def attach_etf(piv: dict, master_path: Path, renames: dict[str, str]) -> dict:
    piv["etf_cls"] = etf_classes(master_path, renames)
    return piv


def attach_fo(piv: dict, conn, renames: dict[str, str]) -> dict:
    """piv["fo_mask"]: True where a stock is in that day's NSE F&O list (latest list on or before the day)."""
    rows = conn.execute("SELECT dt, symbol FROM fo_fut WHERE inst_type = 'STF'").fetchall()
    fo = pd.DataFrame({"dt": [r[0] for r in rows], "symbol": [renames.get(r[1], r[1]) for r in rows]})
    fo["v"] = True
    m = fo.drop_duplicates(["dt", "symbol"]).pivot(index="dt", columns="symbol", values="v")
    m = m.reindex(columns=piv["adj_close"].columns).fillna(False).astype(bool)
    m = m.reindex(m.index.union(piv["adj_close"].index)).ffill().reindex(piv["adj_close"].index)
    piv["fo_mask"] = m.fillna(False).astype(bool)
    return piv


def add_signals(piv: dict, p: Params) -> dict:
    """Signal pivots for parameters `p` (cached on the panel by the parts that depend on p)."""
    ac = piv["adj_close"]
    key = ("e4", p.mode, p.universe, p.trend_sma, p.exit_sma, p.min_turn_cr, p.min_price, p.panic_b20)
    if p.mode == "panic" and key not in piv:
        funds = ac.columns.isin(piv["funds"])
        liquid = (piv["med_turn_20d"] >= 2000.0) & piv["is_eq"] & ~funds
        b20 = ((ac > ac.ewm(span=20, adjust=False).mean()) & liquid).sum(axis=1) / liquid.sum(axis=1).replace(0, np.nan)
        hist = ac.notna().cumsum()
        elig = (piv["is_eq"] & ~funds & ~piv["fo_mask"] & (piv["med_turn_20d"] >= p.min_turn_cr * 100.0)
                & (piv["close"] >= p.min_price) & ~piv["bad_12m"] & (hist >= 220)
                & (ac > ac.ewm(span=p.trend_sma, adjust=False).mean()))
        elig = elig.mul(b20 < p.panic_b20, axis=0).astype(bool)
        piv[key] = {"elig": elig, "sma_x": ac.ewm(span=p.exit_sma, adjust=False).mean(),
                    "ret3": ac / ac.shift(3) - 1.0, "breadth20": b20}
    if key not in piv:
        sma_t = ac.rolling(p.trend_sma, min_periods=p.trend_sma).mean()
        sma_x = ac.rolling(p.exit_sma, min_periods=p.exit_sma).mean()
        hist = ac.notna().cumsum()
        if p.universe == "etf":
            cls, ukey = piv["etf_cls"]
            member = ac.columns.isin(list(cls))
            liquid = piv["med_turn_20d"] >= p.min_turn_cr * 100.0
            # One ETF per underlying (the most liquid that day), as in W3.
            mt = piv["med_turn_20d"].where(liquid & member)
            keys = pd.Series({c: ukey.get(c, c) for c in ac.columns})
            best = mt.T.groupby(keys).transform("max").T
            top = (mt == best) & mt.notna()
            elig = top & (piv["close"] >= p.min_price) & ~piv["bad_12m"] & (hist >= 220) & (ac > sma_t)
        else:
            funds = ac.columns.isin(piv["funds"])
            elig = (
                piv["is_eq"]
                & ~funds
                & (piv["med_turn_20d"] >= p.min_turn_cr * 100.0)
                & (piv["close"] >= p.min_price)
                & ~piv["bad_12m"]
                & (hist >= 220)
                & (ac > sma_t)
            )
        piv[key] = {"elig": elig, "sma_x": sma_x}
    if "rsi2" not in piv:
        piv["rsi2"] = rsi(ac, 2)
    return {**piv[key], "rsi2": piv["rsi2"]}


def candidates(piv: dict, sig: dict, dt: str, p: Params, held: set[str]) -> pd.DataFrame:
    """Oversold stocks on `dt` in uptrends, most oversold first."""
    r = sig["rsi2"].loc[dt]
    ok = sig["elig"].loc[dt] & (r < p.rsi_entry) & ~r.index.isin(list(held))
    if p.mode == "panic":
        ok &= sig["ret3"].loc[dt] <= p.drop3
    out = pd.DataFrame({"rsi2": r[ok], "close": piv["close"].loc[dt][ok],
                        "turn_cr": piv["med_turn_20d"].loc[dt][ok] / 100.0,
                        "nse_symbol": piv["nse_symbol"].loc[dt][ok]})
    return out.sort_values(["rsi2", "turn_cr"], ascending=[True, False])


def exit_reason(piv: dict, sig: dict, dt: str, p: Params, sym: str, entry_adj: float, held_days: int) -> str | None:
    c = piv["adj_close"].at[dt, sym]
    if pd.isna(c):
        return None
    if c > sig["sma_x"].at[dt, sym]:
        return f"close>{'EMA' if p.mode == 'panic' else 'SMA'}{p.exit_sma}"
    if p.stop_pct > 0 and c <= entry_adj * (1 - p.stop_pct):
        return f"stop -{p.stop_pct:.0%}"
    if held_days >= p.max_hold:
        return f"{p.max_hold} sessions"
    return None


def simulate(piv: dict, p: Params, *, capital: float = 500_000.0, start: str, end: str, slip: float = 0.0015,
             brokerage: float = 0.0, liq_rates: dict[str, float] | None = None, charges=None,
             random_pick: np.random.Generator | None = None, random_pool: str = "uptrend") -> dict:
    """Daily simulation. random_pick: replace the RSI-2 choice by random eligible stocks (same count per day)."""
    if charges is None:
        from backtest_champion_v2_u5 import calc_exact_charges as charges
    sig = add_signals(piv, p)
    if p.universe == "etf":
        slip = min(slip, 0.0008)  # liquid ETFs trade within a few paise of NAV
    dates = [d for d in piv["dates"] if start <= d <= end]
    AO, AC = piv["adj_open"], piv["adj_close"]
    O, H, Lo, PC = piv["open"], piv["high"], piv["low"], piv["prev_close"]
    cash = capital
    pos: dict[str, dict] = {}
    last_px: dict[str, float] = {}
    pend_sell: dict[str, str] = {}
    pend_buy: list[str] = []
    eq, trades = [], []
    tot_chg = 0.0
    blocked = {"buy_upper": 0, "sell_lower": 0, "missing_exit": 0}

    def sell(sym, px_adj, dt, why):
        nonlocal cash, tot_chg
        q = pos.pop(sym)
        value = q["qty"] * px_adj
        chg = charges(q["cost"], value, False, q["cls"]) + 2 * brokerage * 1.18
        cash += value - chg
        tot_chg += chg
        trades.append({"symbol": sym, "entry_dt": q["dt"], "exit_dt": dt, "days": q["days"], "cost": round(q["cost"], 2),
                       "value": round(value, 2), "net": round(value - q["cost"] - chg, 2), "why": why})

    for dt in dates:
        if liq_rates:
            cash *= 1.0 + liq_rates.get(dt[:4], 0.055) / 250.0
        o_row, ao_row, h_row, l_row, pc_row = O.loc[dt], AO.loc[dt], H.loc[dt], Lo.loc[dt], PC.loc[dt]
        for sym, why in list(pend_sell.items()):
            if sym not in pos:
                pend_sell.pop(sym)
                continue
            if pd.isna(o_row.get(sym)):
                continue
            if o_row[sym] == h_row[sym] == l_row[sym] and o_row[sym] < pc_row[sym]:
                blocked["sell_lower"] += 1
                continue
            sell(sym, ao_row[sym] * (1.0 - slip), dt, why)
            pend_sell.pop(sym)
        if pend_buy:
            equity = cash + sum(q["qty"] * last_px.get(s, 0.0) for s, q in pos.items())
            target = equity / p.max_pos
            for sym in pend_buy:
                if len(pos) >= p.max_pos or pd.isna(o_row.get(sym)):
                    continue
                if o_row[sym] == h_row[sym] == l_row[sym] and o_row[sym] > pc_row[sym]:
                    blocked["buy_upper"] += 1
                    continue
                px = ao_row[sym] * (1.0 + slip)
                qty = math.floor(min(target, cash * 0.995) / px)
                if qty <= 0 or qty * px < MIN_ORDER:
                    continue
                cash -= qty * px
                pos[sym] = {"qty": qty, "cost": qty * px, "entry_adj": px, "dt": dt, "days": 0, "missing": 0,
                            "cls": piv["etf_cls"][0].get(sym, "STOCK") if p.universe == "etf" else "STOCK"}
            pend_buy = []
        ac_row = AC.loc[dt]
        for sym in list(pos):
            v = ac_row.get(sym)
            if pd.notna(v):
                last_px[sym] = float(v)
                pos[sym]["missing"] = 0
                pos[sym]["days"] += 1
            else:
                pos[sym]["missing"] += 1
                if pos[sym]["missing"] >= 20:
                    blocked["missing_exit"] += 1
                    sell(sym, last_px.get(sym, 0.0) * (1.0 - slip), dt, "no data 20 sessions")
        equity = cash + sum(q["qty"] * last_px.get(s, 0.0) for s, q in pos.items())
        eq.append((dt, equity, len(pos)))
        # Signals after the close, executed at the next open.
        for sym, q in pos.items():
            if sym not in pend_sell:
                why = exit_reason(piv, sig, dt, p, sym, q["entry_adj"], q["days"])
                if why:
                    pend_sell[sym] = why
        slots = p.max_pos - len(pos) + len(pend_sell)
        n_new = min(p.max_new_per_day, max(0, slots))
        if n_new:
            c = candidates(piv, sig, dt, p, set(pos))
            if random_pick is not None:
                k = min(n_new, len(c))
                if k:
                    pool = sig["elig"].loc[dt]
                    if random_pool != "uptrend":
                        pool = piv["is_eq"].loc[dt] & (piv["med_turn_20d"].loc[dt] >= p.min_turn_cr * 100.0)
                    names = [s for s in pool[pool].index if s not in pos]
                    pend_buy = list(random_pick.choice(names, size=min(k, len(names)), replace=False)) if names else []
            else:
                pend_buy = list(c.index[:n_new])
    e = pd.DataFrame(eq, columns=["dt", "equity", "n_pos"]).set_index("dt")
    return {"equity": e["equity"], "n_pos": e["n_pos"], "trades": pd.DataFrame(trades), "charges": tot_chg,
            "blocked": blocked, "params": p}


def trade_stats(r: dict) -> dict:
    t = r["trades"]
    if t.empty:
        return {"trades": 0}
    pf = float(t.loc[t.net > 0, "net"].sum() / abs(t.loc[t.net <= 0, "net"].sum())) if (t.net <= 0).any() else 99.0
    ret = t["value"] / t["cost"] - 1
    return {"trades": len(t), "win%": round(float((t.net > 0).mean() * 100), 1), "pf": round(pf, 2),
            "avg_trade%": round(float(ret.mean() * 100), 2), "avg_days": round(float(t["days"].mean()), 1),
            "charges": round(r["charges"], 0), "avg_positions": round(float(r["n_pos"].mean()), 1)}


# --- Live scanner ---


def _parse_open(raw: str | None) -> dict[str, tuple[int, str | None]]:
    out = {}
    for part in (raw or "").split(","):
        part = part.strip()
        if not part:
            continue
        f = part.split(":")
        try:
            out[f[0].strip().upper()] = (int(float(f[1])) if len(f) > 1 and f[1] else 0, f[2].strip() if len(f) > 2 else None)
        except ValueError as exc:
            raise ValueError(f"Invalid --open item '{part}'. Use SYM:QTY:ENTRY_DATE, e.g. TCS:12:2026-12-21") from exc
    return out


def run_scan(capital: float, as_of: str | None, open_pos: dict, p: Params, db_path: Path, sync: bool,
             allow_stale: bool) -> None:
    import daily_scanner_vps as dsv

    conn = sqlite3.connect(str(db_path))
    dsv.ensure_tables(conn)
    warnings = dsv.sync_recent_days(conn) if sync else []
    latest = as_of or conn.execute("SELECT MAX(dt) FROM eod_bhav").fetchone()[0]
    if not latest:
        raise RuntimeError("eod_bhav is empty; run without --no-fetch first.")
    if as_of is None and sync and not allow_stale:
        hol = {r[0] for r in conn.execute("SELECT dt FROM nse_holidays")}
        expected = dsv._expected_nse_date(None, hol).isoformat()
        if latest < expected:
            print(f"🛑 STALE DATA: DB latest {latest}, expected {expected}. Run again later or pass --allow-stale.",
                  file=sys.stderr)
            raise SystemExit(2)
    # Panic mode uses EMA200: 1,300 sessions make it equal to the backtest's full-history EMA200 (weight left on the
    # first day 0.99^1300 ≈ 2e-6); daily mode uses SMA200 and needs 400.
    n_sessions = 1300 if p.mode == "panic" else 400
    first = conn.execute(
        "SELECT MIN(dt) FROM (SELECT DISTINCT dt FROM eod_bhav WHERE dt <= ? ORDER BY dt DESC LIMIT ?)", (latest, n_sessions)
    ).fetchone()[0]
    n_have = conn.execute("SELECT COUNT(DISTINCT dt) FROM eod_bhav WHERE dt >= ? AND dt <= ?", (first, latest)).fetchone()[0]
    min_need = 1000 if p.mode == "panic" else 250
    if n_have < min_need:
        warnings = list(warnings) + [
            f"only {n_have} sessions of history (needs >= {min_need}; the backtest used the full history): "
            f"{'EMA' if p.mode == 'panic' else 'SMA'}{p.trend_sma} can differ from the backtest. "
            "Copy the full trading_upstox.db to this VPS."
        ]
    piv = E3.load_panel(conn, first, latest, dsv.ETF_MASTER_PATH)
    renames = E3.load_renames(conn)
    attach_etf(piv, dsv.ETF_MASTER_PATH, renames)
    attach_fo(piv, conn, renames)
    conn.close()
    sig = add_signals(piv, p)
    dates = piv["dates"]
    held = {renames.get(s, s): v for s, v in open_pos.items()}
    lines = ["=" * 96]
    lines.append(f"ENGINE #4 — MEAN REVERSION ({p.label()}) | Date: {latest} | Cap: ₹{capital:,.0f} | "
                 f"Slot: ₹{capital / p.max_pos:,.0f}")
    if warnings:
        lines.append("⚠️ [DATA / SYNC WARNINGS]:")
        lines.extend(f"   - {w}" for w in warnings)
    lines.append("=" * 96)
    sells = []
    if held:
        lines.append("[OPEN POSITION CHECK] (exit signals use today's close; sell at the next open)")
        for sym, (qty, edt) in held.items():
            if sym not in piv["adj_close"].columns or pd.isna(piv["adj_close"].at[latest, sym]):
                lines.append(f"  - {sym}: not in today's bhavcopy (check symbol / halt)")
                continue
            if edt and edt in dates:
                days = sum(1 for d in dates if edt <= d <= latest and pd.notna(piv["adj_close"].at[d, sym]))
                entry_adj = piv["adj_open"].at[edt, sym]
            else:
                days, entry_adj = 0, piv["adj_close"].at[latest, sym]
            why = exit_reason(piv, sig, latest, p, sym, float(entry_adj), days)
            c, sx = piv["close"].at[latest, sym], sig["sma_x"].at[latest, sym]
            lines.append(f"  - {sym}: Qty={qty} | Close {c:.2f} vs {'EMA' if p.mode == 'panic' else 'SMA'}{p.exit_sma} {sx:.2f} | held {days} sessions -> "
                         + (f"🚨 SELL at next open ({why})" if why else "HOLD ✅"))
            if why:
                sells.append(sym)
    slots = p.max_pos - len(held) + len(sells)
    n_new = min(p.max_new_per_day, max(0, slots))
    c = candidates(piv, sig, latest, p, set(held))
    if p.mode == "panic":
        b20 = sig["breadth20"].get(latest)
        lines.append(f"Market Breadth20: {b20 * 100:.1f}% -> " + ("🚨 PANIC MODE ON (buy oversold non-F&O uptrend stocks)"
                     if b20 < p.panic_b20 else f"no panic (needs < {p.panic_b20:.0%}); no new buys, keep cash in LIQUIDBEES"))
    lines.append(f"\nOversold uptrend stocks (RSI2 < {p.rsi_entry:g}, close > {'EMA' if p.mode == 'panic' else 'SMA'}{p.trend_sma}): {len(c)} | "
                 f"free slots {max(0, slots)}/{p.max_pos} | new buys allowed today: {n_new}")
    if not c.empty:
        show = c.head(8).copy()
        show["Action"] = ["BUY" if i < n_new else "-" for i in range(len(show))]
        show["Qty"] = [int((capital / p.max_pos) / x) if a == "BUY" else "" for x, a in zip(show["close"], show["Action"])]
        # The backtest also skips a pick that does not fit one slot (it does not move down the list).
        show["Action"] = ["SKIP (price > slot)" if a == "BUY" and q == 0 else a for a, q in zip(show["Action"], show["Qty"])]
        tbl = pd.DataFrame({"Symbol": show["nse_symbol"], "Close": show["close"].round(2), "RSI2": show["rsi2"].round(1),
                            "Turn20dCr": show["turn_cr"].round(1), "Action": show["Action"], "Qty": show["Qty"]})
        lines.append(tbl.to_string(index=False))
    else:
        lines.append("No oversold uptrend stocks today. Keep idle cash in LIQUIDBEES / LIQUIDCASE.")
    lines.append("\nExecution Rules (Engine #4):")
    lines.append("  1. BUY at the next open (09:15-09:20, limit <= open +0.5%). Skip a stock locked at upper circuit.")
    lines.append(f"  2. SELL at the next open when the close is above {'EMA' if p.mode == 'panic' else 'SMA'}{p.exit_sma}, after {p.max_hold} sessions, "
                 f"or the CLOSE is {p.stop_pct:.0%} below entry.")
    lines.append("     The stop is checked on the closing price, exactly like the backtest: no intraday GTT / SL order.")
    lines.append("     The scanner counts the sessions only if --open has the ENTRY_DATE.")
    lines.append(f"  3. Max {p.max_pos} stocks, each ≈ capital / {p.max_pos}; max {p.max_new_per_day} new buys a day.")
    lines.append("  4. Pass every holding with --open SYM:QTY:ENTRY_DATE so the exit rules can be checked.")
    report = "\n".join(lines)
    print(report)
    if as_of is None:
        dsv._send_telegram_if_configured(report)


def main() -> None:
    ap = argparse.ArgumentParser(description="Engine #4: RSI-2 mean reversion in uptrends")
    ap.add_argument("--capital", type=float, default=200_000.0)
    ap.add_argument("--open", default=None, help="holdings SYM:QTY:ENTRY_DATE,...")
    ap.add_argument("--date", default=None)
    ap.add_argument("--no-fetch", action="store_true")
    ap.add_argument("--allow-stale", action="store_true")
    ap.add_argument("--db", default=None)
    ap.add_argument("--rsi", type=float, default=2.0, help="daily mode RSI(2) entry threshold (backtest: 2 was the least bad)")
    ap.add_argument("--mode", choices=["daily", "panic"], default="panic", help="panic = R9c market-panic buyer (default)")
    a = ap.parse_args()
    if a.capital <= 0:
        raise ValueError("--capital must be > 0")
    import daily_scanner_vps as dsv

    run_scan(a.capital, a.date, _parse_open(a.open), (PANIC if a.mode == "panic" else Params(rsi_entry=a.rsi)), Path(a.db) if a.db else dsv.DB_PATH,
             sync=not a.no_fetch, allow_stale=a.allow_stale)


if __name__ == "__main__":
    main()
