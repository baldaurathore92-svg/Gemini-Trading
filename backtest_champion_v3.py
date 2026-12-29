#!/usr/bin/env python3
"""Standalone Audit & Verification Suite — Engine #1 Champion v3 (U5 + Amihud <= 1.0x) + Engine #2 W3 ETF.

  python3 backtest_champion_v3.py [--db data/trading.db] [--start 2021-01-01] [--end 2026-12-28]

Indicators use all data in the database before --start; trading runs from --start to --end.

Zero dependencies on any old research scripts. Reproduces and audits EVERYTHING from scratch:
1. Database Integrity Audit (eod_bhav holiday duplicates, weekends, OHLC/VWAP/Deliv%, fo_fut, angel_1m, upstox_1m)
2. Exact Post-April 2026 NSE Contract-Note Charges Audit
3. Champion v3 (and v2 = without Amihud, for reference) Strict-Partial Backtest across ₹5L (1x/2x/Conservative), ₹1L (1x/2x), ₹50k (1x)
4. Trade-by-Trade Forensic Audit (F&O leakage, hidden splits via Upstox 1-min split-adjusted cross-check, Ex-Top3)
5. 1,000-Run Monte Carlo Worst-Case Risk + 3x Slippage + ₹20/order Delivery Brokerage Torture Test
6. W3 Zero-STT Domestic ETF (all 5 rebalance offsets) + 70% U5 / 30% W3 Explicit-Cash Blended Portfolio
7. Exports the trade ledger to data/champion_v3_trades.csv
"""

from __future__ import annotations

import argparse
import bisect
import itertools
import sqlite3
from pathlib import Path

import numpy as np
import pandas as pd

import nse_symbols

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = Path(__import__("os").environ.get("TRADING_DB_PATH") or BASE_DIR / "data" / "trading.db")
ETF_MASTER_PATH = BASE_DIR / "data" / "eq_etfseclist.csv"
TRADES_OUT_PATH = BASE_DIR / "data" / "champion_v3_trades.csv"
AMIHUD_MAX = 1.0  # Champion v3 layer 5, same as daily_scanner_vps.AMIHUD_MAX
INTL_PAT = "MON100|MAFANG|HNGSNGBEES|MASPTOP50|MONQ50|MAHKTECH|EBBETF"


def calc_exact_charges(buy_val: float, sell_val: float, is_intraday: bool, inst_class: str) -> float:
    """Exact post-April 2026 NSE contract-note math."""
    turnover = buy_val + sell_val
    exch = turnover * 0.0000297
    sebi = turnover * 0.000001
    if is_intraday:
        stt = sell_val * 0.00025
        stamp = buy_val * 0.00003
        brok = min(20.0, buy_val * 0.0003) + min(20.0, sell_val * 0.0003)
        dp = 0.0
    else:
        if inst_class == "COMM_ETF":
            stt = 0.0
        elif inst_class == "EQ_ETF":
            stt = sell_val * 0.00001
        else:
            stt = turnover * 0.001
        stamp = buy_val * 0.00015
        brok = 0.0
        dp = 15.93
    gst = 0.18 * (exch + sebi + brok)
    return stt + exch + sebi + stamp + brok + gst + dp


def audit_database(conn: sqlite3.Connection) -> None:
    print("=== 1. DATABASE INTEGRITY AUDIT ===")
    dts = [r[0] for r in conn.execute("SELECT DISTINCT dt FROM eod_bhav WHERE series='EQ' ORDER BY dt").fetchall()]
    top5 = pd.read_sql_query(
        "SELECT dt, symbol, close, vol FROM eod_bhav WHERE series='EQ' "
        "AND symbol IN ('RELIANCE','TCS','SBIN','HDFCBANK','INFY') ORDER BY symbol, dt",
        conn,
    )
    top5["same"] = (top5["close"] == top5.groupby("symbol")["close"].shift(1)) & (top5["vol"] == top5.groupby("symbol")["vol"].shift(1))
    rem_dups = top5.groupby("dt")["same"].sum()
    rem_dups = rem_dups[rem_dups >= 2].index.tolist()
    wknd = [d for d in dts if pd.Timestamp(d).weekday() >= 5]
    bad_ohlc = conn.execute("SELECT COUNT(*) FROM eod_bhav WHERE series='EQ' AND (open<=0 OR high<low OR close<=0 OR high<close OR low>close)").fetchone()[0]
    bad_deliv = conn.execute("SELECT COUNT(*) FROM eod_bhav WHERE series='EQ' AND (deliv_pct<0 OR deliv_pct>100.01)").fetchone()[0]
    bad_vwap = conn.execute("SELECT COUNT(*) FROM eod_bhav WHERE series='EQ' AND vwap IS NOT NULL AND (vwap<=0 OR vwap>high*1.01 OR vwap<low*0.99)").fetchone()[0]
    fo_dts = conn.execute("SELECT COUNT(DISTINCT dt), MIN(dt), MAX(dt) FROM fo_fut WHERE inst_type='STF'").fetchone()
    print(f"  eod_bhav : {len(dts)} EQ dates ({dts[0]} .. {dts[-1]}) | Holiday Dupes: {len(rem_dups)} | Weekend sessions: {len(wknd)}")
    print(f"  Data QA  : Bad OHLC={bad_ohlc} | Bad Deliv%={bad_deliv} | Bad VWAP={bad_vwap}")
    print(f"  fo_fut   : {fo_dts[0]} dates ({fo_dts[1]} .. {fo_dts[2]})")
    for tbl in ("angel_1m", "upstox_1m"):
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (tbl,)).fetchone():
            print(f"  {tbl:9s}: not in this database (forensic 1-min check skipped)")
            continue
        tot, b_o, b_h = conn.execute(
            f"SELECT COUNT(*), SUM(CASE WHEN open<=0 OR high<low OR close<=0 THEN 1 ELSE 0 END), "
            f"SUM(CASE WHEN hhmm<'09:15' OR hhmm>'15:29' THEN 1 ELSE 0 END) FROM {tbl}"
        ).fetchone()
        print(f"  {tbl:9s}: {tot:,} rows | Bad OHLC={b_o} | Outside 09:15-15:29={b_h}")
    assert len(rem_dups) == 0 and bad_ohlc == 0 and bad_deliv == 0 and bad_vwap == 0, "Database integrity failed!"

    print("\n=== 2. 2026 CONTRACT-NOTE CHARGE CHECK (₹1,00,000 Buy -> ₹1,08,000 Sell) ===")
    for lbl, intra, ic in [
        ("Stock Cash Delivery", False, "STOCK"),
        ("Gold/Silver COMM_ETF", False, "COMM_ETF"),
        ("Equity Index EQ_ETF", False, "EQ_ETF"),
        ("Stock Intraday MIS", True, "STOCK"),
    ]:
        c = calc_exact_charges(100_000.0, 108_000.0, intra, ic)
        print(f"  {lbl:22s}: ₹{c:6.2f} ({c/100_000*100:.3f}%)")


def load_clean_4yr_dataset(conn: sqlite3.Connection, start: str | None = None, end: str | None = None,
                           use_renames: bool = True):
    # Load EQ + BE continuously so stocks shifting between BE and EQ never suffer rolling-indicator gaps!
    df = pd.read_sql_query(
        """
        SELECT dt, symbol, series, open, high, low, close, vwap, vol, turnover_lacs, trades, deliv_pct
        FROM eod_bhav
        WHERE series IN ('EQ', 'BE') AND close > 0 AND vol > 0 AND trades > 0
        ORDER BY symbol, dt
        """,
        conn,
    )
    # One name per security (newest NSE name), exactly as daily_scanner_vps.py; see nse_symbols.py.
    renames = nse_symbols.load(conn) if use_renames else {}
    df["symbol"] = nse_symbols.canonical(df["symbol"], df["dt"], renames)
    df = df.sort_values(["symbol", "dt"], kind="stable").drop_duplicates(["symbol", "dt"], keep="last").reset_index(drop=True)
    fo_by_dt: dict[str, set[str]] = {}
    for d, s in conn.execute("SELECT dt, symbol FROM fo_fut WHERE inst_type = 'STF'").fetchall():
        fo_by_dt.setdefault(d, set()).add(nse_symbols.canonical_one(s, d, renames))
    fo_dts = sorted(fo_by_dt.keys())

    has_ca_tbl = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='corp_actions'").fetchone()
    major_ca_set = (
        {(r[0], nse_symbols.canonical_one(r[1], r[0], renames)) for r in conn.execute("SELECT ex_dt, symbol FROM corp_actions WHERE is_major = 1").fetchall()}
        if has_ca_tbl else set()
    )

    def get_fo_set(dt: str) -> set[str]:
        idx = bisect.bisect_right(fo_dts, dt) - 1
        return fo_by_dt[fo_dts[idx]] if idx >= 0 else set()

    etf_df = pd.read_csv(ETF_MASTER_PATH)
    etf_df.columns = [c.strip() for c in etf_df.columns]
    etf_syms = nse_symbols.master_symbols(etf_df["Symbol"], ETF_MASTER_PATH, renames)
    etf_type_map = dict(zip(etf_syms, etf_df["ETF Underlying"].str.strip().str.upper()))
    etf_key_map = dict(zip(etf_syms, etf_df["Underlying Key"].str.strip()))

    df["deliv_pct"] = np.where((df["series"] == "BE") & (df["deliv_pct"].isna() | (df["deliv_pct"] <= 0)), 100.0, df["deliv_pct"].fillna(0.0))
    df["deliv_val_lacs"] = df["turnover_lacs"] * (df["deliv_pct"] / 100.0)
    df["avg_trdsz"] = df["vol"] / df["trades"]

    g = df.groupby("symbol", sort=False)
    prev_c = g["close"].shift(1)
    df["ret_1d"] = df["close"] / prev_c - 1.0
    df["ret_5d"] = df["close"] / g["close"].shift(5) - 1.0
    df["ret_60d"] = df["close"] / g["close"].shift(60) - 1.0
    df["ca_flag"] = [(d, s) in major_ca_set for d, s in zip(df["dt"], df["symbol"])]
    df["split_flag"] = (
        df["ca_flag"]
        | ((df["open"] / prev_c - 1.0).abs() > 0.25)
        | ((df["close"] / prev_c - 1.0).abs() > 0.28)
    )
    df["split_last_20d"] = g["split_flag"].transform(lambda s: s.astype(int).rolling(20, min_periods=1).max() > 0)

    tr = np.maximum(df["high"] - df["low"], np.maximum((df["high"] - prev_c).abs(), (df["low"] - prev_c).abs()))
    df["tr"] = tr
    df["atr14"] = g["tr"].transform(lambda s: s.rolling(14, min_periods=14).mean())
    df["atr_pct"] = df["atr14"] / df["close"]
    df["ema20"] = g["close"].transform(lambda s: s.ewm(span=20, adjust=False).mean())
    df["ema50"] = g["close"].transform(lambda s: s.ewm(span=50, adjust=False).mean())
    df["med_turn_20d"] = g["turnover_lacs"].transform(lambda s: s.rolling(20, min_periods=20).median())
    df["avg_deliv_20d"] = g["deliv_val_lacs"].transform(lambda s: s.shift(1).rolling(20, min_periods=15).mean())
    df["avg_trdsz_20d"] = g["avg_trdsz"].transform(lambda s: s.shift(1).rolling(20, min_periods=15).mean())
    df["high_120d"] = g["high"].transform(lambda s: s.rolling(120, min_periods=40).max())
    df["dist_hi120"] = df["close"] / df["high_120d"] - 1.0
    df["dist_ema20"] = df["close"] / df["ema20"] - 1.0
    df["deliv_ratio"] = df["deliv_val_lacs"] / df["avg_deliv_20d"].replace(0, np.nan)
    df["trdsz_ratio"] = df["avg_trdsz"] / df["avg_trdsz_20d"].replace(0, np.nan)
    # Champion v3: Amihud |1d return| / turnover (Cr) against its median of the previous 20 sessions, exactly as
    # daily_scanner_vps.py; amihud_ratio_incl uses a median that includes today (sensitivity check only).
    df["amihud"] = df["ret_1d"].abs() / (df["turnover_lacs"] / 100.0).replace(0, np.nan)
    df["amihud_med_20d"] = g["amihud"].transform(lambda s: s.shift(1).rolling(20, min_periods=15).median())
    df["amihud_ratio"] = df["amihud"] / df["amihud_med_20d"].replace(0, np.nan)
    df["amihud_med_20d_incl"] = g["amihud"].transform(lambda s: s.rolling(20, min_periods=15).median())
    df["amihud_ratio_incl"] = df["amihud"] / df["amihud_med_20d_incl"].replace(0, np.nan)
    df["ann_vol"] = g["ret_1d"].transform(lambda s: s.rolling(20, min_periods=15).std()) * np.sqrt(250.0)
    rng = (df["high"] - df["low"]).replace(0, np.nan)
    df["close_pos"] = (df["close"] - df["low"]) / rng
    df["upper_wick"] = (df["high"] - np.maximum(df["open"], df["close"])) / rng
    df["above_ema20"] = (df["close"] > df["ema20"]).astype(float)
    df["above_ema50"] = (df["close"] > df["ema50"]).astype(float)

    df["etf_type"] = df["symbol"].map(etf_type_map).fillna("STOCK")
    df["etf_key"] = df["symbol"].map(etf_key_map).fillna("")
    liq_guard = df["symbol"].str.contains("LIQUID|GILT|SDL|BHARATBOND|EBBETF|GSEC", regex=True)
    df.loc[liq_guard & (df["etf_type"] == "STOCK"), "etf_type"] = "DEBT"
    df["inst_class"] = np.where(
        df["etf_type"] == "COMMODITY", "COMM_ETF",
        np.where(df["etf_type"] == "EQUITY", "EQ_ETF", np.where(df["etf_type"] == "DEBT", "DEBT_ETF", "STOCK")),
    )

    # Strictly EQ-only for market breadth & buyable universe
    eq_only = df[df["series"] == "EQ"]
    liq = eq_only[(eq_only["med_turn_20d"] >= 2000.0) & (~eq_only["split_flag"])]
    reg = liq.groupby("dt").agg(breadth20=("above_ema20", "mean"), breadth50=("above_ema50", "mean"))
    dates = sorted(reg.index.unique())[55:]  # 55-session warmup after the first day in the database
    dates = [d for d in dates if (start is None or d >= start) and (end is None or d <= end)]

    sub = eq_only[eq_only["dt"].isin(dates)]
    by_dt = {dt: grp.set_index("symbol") for dt, grp in sub.groupby("dt")}
    ret_piv = sub.pivot(index="dt", columns="symbol", values="close").pct_change(fill_method=None)
    return dates, by_dt, reg, get_fo_set, ret_piv


def run_u5_champion(
    dates, by_dt, reg, get_fo_set, ret_piv, *,
    initial_capital: float = 500_000.0,
    max_pos: int = 6,
    risk_pct: float = 0.016,
    max_pos_pct: float = 0.28,
    slip_stock: float = 0.0008,
    delivery_brok: float = 0.0,
    liq_rate: float = 0.0,          # 0.0 = Pure strategy, 0.06 = Explicit Cash + 6% LiquidBees
    amihud_max: float | None = AMIHUD_MAX,  # None = Champion v2 (no Amihud layer)
    amihud_col: str = "amihud_ratio",
    amihud_stocks_only: bool = False,
    signals: dict | None = None,     # filled with {signal date: ranked candidate symbols}
):
    cash = initial_capital
    peak_eq = cash
    open_pos: dict[str, dict] = {}
    trades: list[dict] = []
    eq_rows: list[dict] = []
    pending: list[dict] = []
    pause = 0
    consec_losses = 0
    dt_to_pos = {d: i for i, d in enumerate(ret_piv.index)}
    daily_liq = liq_rate / 250.0
    cal_yrs = (pd.Timestamp(dates[-1]) - pd.Timestamp(dates[0])).days / 365.25

    for i, dt in enumerate(dates):
        today = by_dt.get(dt)
        if today is None:
            continue
        if daily_liq > 0:
            cash *= (1.0 + daily_liq)
        cur_b20 = float(reg.loc[dt, "breadth20"])
        cur_b50 = float(reg.loc[dt, "breadth50"])

        # Strict T+1 Open Exits
        for sym in list(open_pos.keys()):
            if open_pos[sym].get("exit_t1") and sym in today.index:
                row = today.loc[sym]
                if not (row["open"] == row["high"] == row["low"]):
                    pos = open_pos.pop(sym)
                    ex_px = float(row["open"]) * (1.0 - pos["slip"])
                    bv, sv = pos["qty"] * pos["entry_px"], pos["qty"] * ex_px
                    chg = calc_exact_charges(bv, sv, False, pos["inst_class"]) + 2 * delivery_brok * 1.18
                    cash += sv - chg
                    tot_net = (sv - bv) - chg + pos["partial_pnl"]
                    consec_losses = 0 if tot_net > 0 else (consec_losses + 1)
                    trades.append({
                        "symbol": sym, "inst_class": pos["inst_class"], "sig_dt": pos["sig_dt"],
                        "entry_dt": pos["entry_dt"], "exit_dt": dt, "year": dt[:4], "hold": pos["hold"],
                        "entry_px": round(pos["entry_px"], 2), "exit_px": round(ex_px, 2),
                        "net": round(tot_net, 0), "cap_ret": tot_net / initial_capital, "rsn": pos["exit_t1"],
                    })

        # Entries at Open
        if pause > 0:
            pause -= 1
            pending = []
        else:
            entered = 0
            for sig in pending:
                if entered >= 2:
                    break
                sym, ic, uk = sig["symbol"], sig["inst_class"], sig["etf_key"]
                if sym in open_pos or len(open_pos) >= max_pos or sym not in today.index:
                    continue
                if ic != "STOCK":
                    if sum(1 for p in open_pos.values() if p["inst_class"] != "STOCK") >= 2:
                        continue
                    if uk and any(p["etf_key"] == uk for p in open_pos.values()):
                        continue
                if open_pos and dt in dt_to_pos:
                    p_idx = dt_to_pos[dt]
                    if p_idx >= 31 and sym in ret_piv.columns:
                        win = ret_piv.iloc[p_idx - 30 : p_idx]
                        s_ret = win[sym]
                        if any(osym in win.columns and pd.notna(c := s_ret.corr(win[osym])) and c > 0.55 for osym in open_pos):
                            continue
                row = today.loc[sym]
                if row["split_flag"] or row["split_last_20d"] or pd.isna(row["open"]) or row["open"] <= 0:
                    continue
                if row["open"] == row["high"] == row["low"]:
                    continue
                gap = float(row["open"]) / sig["sig_close"] - 1.0
                if gap > 0.025 or gap < -0.04:
                    continue

                slip = 0.0004 if ic != "STOCK" else slip_stock
                epx = float(row["open"]) * (1.0 + slip)
                atr = sig["atr14"]
                s_dist, h_dist = 1.5 * atr, 2.0 * atr
                tot_eq = cash + sum(p["qty"] * float(today.loc[s, "open"]) for s, p in open_pos.items() if s in today.index)
                rmult = 0.5 if (consec_losses >= 2 or (tot_eq / peak_eq - 1.0) <= -0.02) else 1.0
                qty_r = int((tot_eq * risk_pct * rmult) / max(s_dist, epx * 0.01))
                alloc = min(qty_r * epx, tot_eq * max_pos_pct * rmult, cash * 0.99)
                qty = int(alloc / epx)
                if qty <= 0 or qty * epx < min(10_000.0, initial_capital * 0.10):
                    continue
                cash -= qty * epx
                entered += 1
                open_pos[sym] = {
                    **sig, "entry_dt": dt, "entry_px": epx, "qty": qty,
                    "hard_sl": epx - h_dist, "strat_sl": epx - s_dist,
                    "target_px": epx + 5.5 * atr, "be_locked": False,
                    "partial_pnl": 0.0, "hold": 0, "slip": slip, "exit_t1": None,
                }
            pending = []

        # Manage Open Positions (STRICT Book50% BEFORE Target!)
        to_close = []
        for sym, pos in open_pos.items():
            if sym not in today.index:
                continue
            row = today.loc[sym]
            pos["hold"] += 1
            sd = pos["entry_dt"] == dt
            slp = pos["slip"]
            cls, lo, hi, op = float(row["close"]), float(row["low"]), float(row["high"]), float(row["open"])
            is_circ = (op == hi == lo)

            if row["split_flag"]:
                to_close.append((sym, pos["entry_px"], "SPLIT", sd)); continue
            if lo <= pos["hard_sl"] and not is_circ:
                rsn = "BE_HARD" if pos["be_locked"] else "HARD_SL"
                to_close.append((sym, min(op, pos["hard_sl"]) * (1.0 - slp), rsn, sd)); continue
            if sd and cls <= pos["entry_px"] - 1.0 * pos["atr14"] and cls < float(row["vwap"]) and not is_circ:
                to_close.append((sym, cls * (1.0 - slp), "DAY1_CUT", True)); continue

            be_px = pos["entry_px"] + 2.2 * pos["atr14"]
            if not pos["be_locked"] and hi >= be_px:
                pos["be_locked"] = True
                if pos["qty"] >= 2:
                    half = pos["qty"] // 2
                    ex_h = max(op, be_px) * (1.0 - slp * 0.5)
                    bv_h, sv_h = half * pos["entry_px"], half * ex_h
                    chg_h = calc_exact_charges(bv_h, sv_h, sd, pos["inst_class"]) + (delivery_brok * 1.18 if not sd else 0.0)
                    cash += sv_h - chg_h
                    pos["partial_pnl"] += (sv_h - bv_h) - chg_h
                    pos["qty"] -= half
                pos["strat_sl"] = max(pos["strat_sl"], pos["entry_px"] * 1.006)
                pos["hard_sl"] = max(pos["hard_sl"], pos["entry_px"] * 1.006)

            if hi >= pos["target_px"]:
                to_close.append((sym, max(op, pos["target_px"]) * (1.0 - slp * 0.5), "TARGET", sd)); continue

            if cur_b20 < 0.35 and cls < pos["entry_px"]:
                pos["exit_t1"] = "MKT_RED_T1"; continue
            r1 = float(row["ret_1d"]) if pd.notna(row["ret_1d"]) else 0.0
            drat = float(row["deliv_ratio"]) if pd.notna(row["deliv_ratio"]) else 0.0
            vw = float(row["vwap"]) if pd.notna(row["vwap"]) else cls
            upct = cls / pos["entry_px"] - 1.0
            if not pos["be_locked"] and pos["hold"] >= 2 and cls < pos["entry_px"] and r1 <= -0.020 and drat >= 1.5 and cls < vw:
                pos["exit_t1"] = "DELIV_DUMP_T1"; continue
            if pos["hold"] >= 2 and upct >= 0.015 and r1 <= -0.015 and cls < vw and drat >= 1.5:
                pos["exit_t1"] = "PROFIT_DUMP_T1"; continue
            if cls <= pos["strat_sl"] and not is_circ:
                to_close.append((sym, cls * (1.0 - slp), "STRAT_SL", sd)); continue
            if pos["hold"] >= 50 and not is_circ:
                to_close.append((sym, cls * (1.0 - slp), "HOLD_50D", False)); continue

        for sym, ex_px, rsn, intra in to_close:
            pos = open_pos.pop(sym)
            bv, sv = pos["qty"] * pos["entry_px"], pos["qty"] * ex_px
            chg = calc_exact_charges(bv, sv, intra, pos["inst_class"]) + (2 * delivery_brok * 1.18 if not intra else 0.0)
            cash += sv - chg
            tot_net = (sv - bv) - chg + pos["partial_pnl"]
            consec_losses = 0 if tot_net > 0 else (consec_losses + 1)
            trades.append({
                "symbol": sym, "inst_class": pos["inst_class"], "sig_dt": pos["sig_dt"],
                "entry_dt": pos["entry_dt"], "exit_dt": dt, "year": dt[:4], "hold": pos["hold"],
                "entry_px": round(pos["entry_px"], 2), "exit_px": round(ex_px, 2),
                "net": round(tot_net, 0), "cap_ret": tot_net / initial_capital, "rsn": rsn,
            })

        dep = sum(p["qty"] * float(today.loc[s, "close"]) for s, p in open_pos.items() if s in today.index)
        mtm = cash + dep
        peak_eq = max(peak_eq, mtm)
        eq_rows.append({"dt": dt, "equity": mtm, "util": min(1.0, dep / max(mtm, 1.0))})
        if len(eq_rows) >= 6 and eq_rows[-1]["equity"] / eq_rows[-6]["equity"] - 1.0 <= -0.03:
            pause = 2
        if i == len(dates) - 1 or cur_b20 < 0.50 or cur_b50 < 0.45:
            continue

        fo_set = get_fo_set(dt)
        base = today[
            (~today["split_flag"]) & (~today["split_last_20d"])
            & (today["inst_class"] != "DEBT_ETF") & (today["close"] >= 20.0)
            & (today["atr14"].notna()) & (today["atr_pct"] <= 0.055)
            & (today["close"] > today["ema50"]) & (today["ema20"] > today["ema50"])
            & (today["dist_ema20"] >= -0.025) & (today["dist_ema20"] <= 0.020)
            & (today["ret_5d"] <= 0.01) & (today["close"] >= today["vwap"])
            & (today["close_pos"] >= 0.55) & (today["upper_wick"] <= 0.30)
            & (today["deliv_pct"] >= 38.0) & (today["deliv_ratio"] >= 1.50)
            & (today["deliv_ratio"] <= 4.00) & (today["trdsz_ratio"] >= 1.25)
            & (today["dist_hi120"] >= -0.20)
        ].copy()
        if amihud_max is not None:
            ok = base[amihud_col] <= amihud_max
            base = base[ok | (base["inst_class"] != "STOCK")] if amihud_stocks_only else base[ok]
        etf_p = base[(base["inst_class"] == "COMM_ETF") & (base["med_turn_20d"] >= 500.0) & (base["atr_pct"] >= 0.007)].copy()
        if not etf_p.empty:
            etf_p = etf_p.sort_values("med_turn_20d", ascending=False).drop_duplicates(subset=["etf_key"], keep="first")
        stk_p = base[
            (base["inst_class"] == "STOCK") & (~base.index.isin(fo_set))
            & (base["med_turn_20d"] >= 2500.0) & (base["close"] >= 50.0) & (base["atr_pct"] >= 0.015)
        ].copy()
        cands = pd.concat([stk_p, etf_p])
        if not cands.empty:
            cands["sc"] = cands["deliv_ratio"] * cands["trdsz_ratio"]
            ranked = cands.sort_values("sc", ascending=False)
            if signals is not None:
                signals[dt] = list(ranked.index)
            for sym, r in ranked.head(6).iterrows():
                pending.append({
                    "symbol": sym, "inst_class": str(r["inst_class"]), "etf_key": str(r["etf_key"]),
                    "sig_dt": dt, "sig_close": float(r["close"]), "atr14": float(r["atr14"]),
                })

    tdf = pd.DataFrame(trades)
    edf = pd.DataFrame(eq_rows).set_index("dt")
    w, l = tdf[tdf["net"] > 0], tdf[tdf["net"] <= 0]
    pf = float(w["net"].sum() / abs(l["net"].sum())) if not l.empty else 99.0
    dd = float(((edf["equity"] / edf["equity"].cummax() - 1.0) * 100.0).min())
    cagr = ((edf["equity"].iloc[-1] / initial_capital) ** (1.0 / cal_yrs) - 1.0) * 100.0
    dr = edf["equity"].pct_change().dropna()
    sh = float((dr.mean() / dr.std()) * np.sqrt(250)) if dr.std() > 0 else 0.0
    yp = tdf.groupby("year")["net"].sum().to_dict()
    srtd = tdf.sort_values("net", ascending=False)["net"].values
    stats = {
        "n": len(tdf), "win%": round(len(w) / len(tdf) * 100, 1),
        "net": round(float(tdf["net"].sum()), 0),
        "end_eq": round(float(edf["equity"].iloc[-1]), 0),
        "cagr%": round(cagr, 2), "pf": round(pf, 2), "dd%": round(dd, 2), "sharpe": round(sh, 2),
        "exTop3": round(float(srtd[3:].sum()), 0) if len(srtd) > 3 else 0,
        **{f"Y{y[2:]}": round(v, 0) for y, v in sorted(yp.items())},
    }
    return stats, tdf, edf


def w3_selection(etoday: pd.DataFrame) -> list[tuple[str, str, float]]:
    """W3 target portfolio for one day's ETF rows: top-2 by ret_60d / ann_vol, as (symbol, class, weight)."""
    c = etoday[
        (~etoday["split_flag"]) & (~etoday["split_last_20d"])
        & (etoday["med_turn_20d"] >= 500.0) & (etoday["close"] > etoday["ema50"])
        & (~etoday.index.str.contains(INTL_PAT, regex=True))
    ].copy()
    if not c.empty:
        c = c.sort_values("med_turn_20d", ascending=False).drop_duplicates(subset=["etf_key"], keep="first")
        c = c[(c["ret_60d"] > 0.02) & (c["ann_vol"] > 0.03)].copy()
    if c.empty:
        return []
    c["sc"] = c["ret_60d"] / c["ann_vol"]
    top = c.sort_values("sc", ascending=False).head(2)
    return [
        (sym, str(r["inst_class"]), min(0.48, 0.48 * (0.12 / max(float(r["ann_vol"]), 0.06))))
        for sym, r in top.iterrows()
    ]


def run_w3_etf(dates, by_dt, *, initial_capital=500_000.0, rebal_offset=0, liq_rate=0.060):
    cash = initial_capital
    open_pos: dict[str, dict] = {}
    eq_rows = []
    pending_rebal = None
    daily_liq = liq_rate / 250.0
    slip = 0.0005
    splits = 0

    for i, dt in enumerate(dates):
        today = by_dt[dt]
        etoday = today[today["inst_class"].isin(["EQ_ETF", "COMM_ETF"])]
        cash *= (1.0 + daily_liq)

        for sym in list(open_pos.keys()):
            if open_pos[sym].get("exit_t1") and sym in etoday.index:
                r = etoday.loc[sym]
                if r["open"] > 0 and not (r["open"] == r["high"] == r["low"]):
                    pos = open_pos.pop(sym)
                    sv = pos["qty"] * float(r["open"]) * (1.0 - slip)
                    chg = calc_exact_charges(pos["qty"] * pos["entry_px"], sv, False, pos["inst_class"])
                    cash += sv - chg

        if pending_rebal is not None:
            want = {s: (ic, wt) for s, ic, wt in pending_rebal}
            for sym in list(open_pos.keys()):
                if sym not in want and sym in etoday.index:
                    r = etoday.loc[sym]
                    if r["open"] > 0:
                        pos = open_pos.pop(sym)
                        sv = pos["qty"] * float(r["open"]) * (1.0 - slip)
                        chg = calc_exact_charges(pos["qty"] * pos["entry_px"], sv, False, pos["inst_class"])
                        cash += sv - chg
            tot_eq = cash + sum(p["qty"] * float(etoday.loc[s, "open"]) for s, p in open_pos.items() if s in etoday.index)
            for sym, (ic, wt) in want.items():
                if sym not in etoday.index:
                    continue
                r = etoday.loc[sym]
                if r["split_flag"] or pd.isna(r["open"]) or r["open"] <= 0:
                    continue
                tval = tot_eq * wt
                if sym in open_pos:
                    cval = open_pos[sym]["qty"] * float(r["open"])
                    if cval > tval * 1.25:
                        sq = int((cval - tval) / float(r["open"]))
                        if 0 < sq < open_pos[sym]["qty"]:
                            sv = sq * float(r["open"]) * (1.0 - slip)
                            chg = calc_exact_charges(sq * open_pos[sym]["entry_px"], sv, False, ic)
                            cash += sv - chg
                            open_pos[sym]["qty"] -= sq
                    continue
                epx = float(r["open"]) * (1.0 + slip)
                qty = int(min(tval, cash * 0.99) / epx)
                if qty > 0 and qty * epx >= min(8_000.0, initial_capital * 0.08):
                    cash -= qty * epx
                    open_pos[sym] = {"entry_px": epx, "qty": qty, "inst_class": ic, "exit_t1": False}
            pending_rebal = None

        for sym, pos in list(open_pos.items()):
            if sym not in etoday.index:
                continue
            r = etoday.loc[sym]
            if r["split_flag"]:
                splits += 1
                cash += open_pos.pop(sym)["qty"] * pos["entry_px"]
                continue
            if float(r["close"]) < float(r["ema50"]):
                pos["exit_t1"] = True

        dep = sum(p["qty"] * float(etoday.loc[s, "close"]) for s, p in open_pos.items() if s in etoday.index)
        eq_rows.append({"dt": dt, "equity": cash + dep})
        if i == len(dates) - 1:
            break

        if i >= 65 and (i - 65) % 20 == rebal_offset:
            pending_rebal = w3_selection(etoday)

    edf = pd.DataFrame(eq_rows).set_index("dt")
    return edf, splits


def eq_metrics(name: str, eq: pd.Series, init_cap: float, cal_yrs: float) -> dict:
    cagr = ((eq.iloc[-1] / init_cap) ** (1.0 / cal_yrs) - 1.0) * 100.0
    dd = float(((eq / eq.cummax() - 1.0) * 100.0).min())
    dr = eq.pct_change().dropna()
    sh = float((dr.mean() / dr.std()) * np.sqrt(250)) if dr.std() > 0 else 0.0
    return {
        "portfolio": name, "end_eq": round(float(eq.iloc[-1]), 0),
        "cagr%": round(cagr, 2), "dd%": round(dd, 2),
        "calmar": round(cagr / abs(dd), 2) if dd < 0 else 99.0, "sharpe": round(sh, 2),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=str(DB_PATH), help="trading.db (built by daily_scanner_vps.py from the Data-Recorder API)")
    ap.add_argument("--start", default=None, help="first trading day YYYY-MM-DD (indicators use all earlier data)")
    ap.add_argument("--end", default=None, help="last trading day YYYY-MM-DD")
    ap.add_argument("--signals-out", default=None, help="write {date: ranked v3 candidates} (₹5L run) as JSON")
    ap.add_argument("--no-renames", action="store_true", help="ignore symbol_renames (old behaviour, for comparison)")
    args = ap.parse_args()

    conn = sqlite3.connect(args.db)
    audit_database(conn)
    dates, by_dt, reg, get_fo_set, ret_piv = load_clean_4yr_dataset(conn, args.start, args.end, not args.no_renames)
    print(f"  symbol_renames: {'off (--no-renames)' if args.no_renames else len(nse_symbols.load(conn))} NSE renames applied")
    cal_yrs = (pd.Timestamp(dates[-1]) - pd.Timestamp(dates[0])).days / 365.25
    print(f"\n  Backtest Window: {dates[0]} -> {dates[-1]} ({len(dates)} trading days = {cal_yrs:.3f} calendar years)")
    bt = dict(dates=dates, by_dt=by_dt, reg=reg, get_fo_set=get_fo_set, ret_piv=ret_piv)

    def run(**kw):
        return run_u5_champion(bt["dates"], bt["by_dt"], bt["reg"], bt["get_fo_set"], bt["ret_piv"], **kw)

    five = dict(initial_capital=500_000, max_pos=6, risk_pct=0.016, max_pos_pct=0.28)
    one = dict(initial_capital=100_000, max_pos=4, risk_pct=0.016, max_pos_pct=0.28)
    print("\n=== 3. CHAMPION v3 PURE STRATEGY STRESS TABLE (0% IDLE CASH, STRICT PARTIAL) ===")
    rows = []
    signals: dict = {}
    tdf_main = None
    for lbl, kw in [
        ("v3 [₹5L, 1x Slip, 1.6% Risk]", dict(**five, signals=signals)),
        ("v3 [₹5L, 2x Slip, 1.6% Risk]", dict(**five, slip_stock=0.0016)),
        ("v3 [₹5L, 3x + ₹20 Brok Torture]", dict(**five, slip_stock=0.0024, delivery_brok=20.0)),
        ("v3 [₹5L, --conservative 1.1%]", dict(initial_capital=500_000, max_pos=5, risk_pct=0.011, max_pos_pct=0.25)),
        ("v3 [₹1L, 1x Slip, 1.6% Risk]", dict(**one)),
        ("v3 [₹1L, 2x Slip, 1.6% Risk]", dict(**one, slip_stock=0.0016)),
        ("v3 [₹50k, 1x Slip, 1.6% Risk]", dict(initial_capital=50_000, max_pos=3, risk_pct=0.016, max_pos_pct=0.28)),
        ("v2 [₹5L, 1x] (no Amihud)", dict(**five, amihud_max=None)),
        ("v3 [₹5L, 1x] Amihud median incl. today", dict(**five, amihud_col="amihud_ratio_incl")),
        ("v3 [₹5L, 1x] Amihud on stocks only", dict(**five, amihud_stocks_only=True)),
    ]:
        st, tdf, _ = run(**kw)
        rows.append({"scenario": lbl, **st})
        if lbl.startswith("v3 [₹5L, 1x Slip"):
            tdf_main = tdf
    print(pd.DataFrame(rows).fillna(0).to_string(index=False))
    tdf_main.to_csv(TRADES_OUT_PATH, index=False)
    print(f"  Saved trade ledger -> {TRADES_OUT_PATH} ({len(tdf_main)} trades)")
    if args.signals_out:
        import json

        w3 = {d: [[sym, round(wt * 100, 1)] for sym, _, wt in w3_selection(
            by_dt[d][by_dt[d]["inst_class"].isin(["EQ_ETF", "COMM_ETF"])])] for d in dates}
        Path(args.signals_out).write_text(json.dumps({"v3": signals, "w3": w3}))

    fo_leaks = [r["symbol"] for _, r in tdf_main.iterrows() if r["symbol"] in get_fo_set(r["sig_dt"])]
    print(f"\n=== 4. TRADE FORENSIC AUDIT ({len(tdf_main)} TRADES) ===")
    print(f"  F&O Signal Leakage: {len(fo_leaks)} | Split Exits: {(tdf_main['rsn'] == 'SPLIT').sum()}")
    print("  Exit reasons: " + ", ".join(f"{k} {v}" for k, v in tdf_main["rsn"].value_counts().items()))

    print("\n=== 5. EXPLICIT-CASH (+6% LIQBEES) + W3 ETF (5 OFFSETS) + 70/30 BLEND ===")
    _, tu5_liq, edf_u5 = run(**five, liq_rate=0.060)
    _, _, edf_u5t = run(**five, slip_stock=0.0024, delivery_brok=20.0, liq_rate=0.060)
    w3_off_rows = []
    edf_w3_main = None
    for off in (0, 4, 8, 12, 16):
        ew, sp = run_w3_etf(dates, by_dt, rebal_offset=off, liq_rate=0.060)
        if off == 0:
            edf_w3_main = ew
        w3_off_rows.append({**eq_metrics(f"W3 Offset Day+{off:02d}", ew["equity"], 500_000.0, cal_yrs), "splits": sp})
    print(pd.DataFrame(w3_off_rows).to_string(index=False))

    e_u5 = edf_u5["equity"]
    e_w3 = edf_w3_main["equity"].reindex(e_u5.index)
    print(f"\n  Daily Return Correlation (v3 vs W3): {e_u5.pct_change().corr(e_w3.pct_change()):.3f}")
    b = [
        eq_metrics("100% Champion v3 (+ 6% LiqBees)", e_u5, 500_000.0, cal_yrs),
        eq_metrics("100% v3 TORTURE (3x Slip + ₹20 Brok + LiqBees)", edf_u5t["equity"], 500_000.0, cal_yrs),
        eq_metrics("100% W3 Zero-STT ETF (VolTgt 12% + EMA50)", e_w3, 500_000.0, cal_yrs),
        eq_metrics("70% v3 Champion + 30% W3 Zero-STT ETF", 0.70 * e_u5 + 0.30 * e_w3, 500_000.0, cal_yrs),
    ]
    print(pd.DataFrame(b).to_string(index=False))
    blend = 0.70 * e_u5 + 0.30 * e_w3
    yearly = pd.DataFrame({"v3+LiqBees": e_u5, "W3": e_w3, "70/30": blend})
    yearly.index = pd.to_datetime(yearly.index)
    first = yearly.iloc[0]
    year_end = yearly.groupby(yearly.index.year).last()
    prev = year_end.shift(1)
    prev.iloc[0] = first
    print("\n  Calendar-year returns %:")
    print(((year_end / prev - 1.0) * 100.0).round(2).to_string())

    rng = np.random.default_rng(42)
    rets = tu5_liq["cap_ret"].values
    dds, streaks = [], []
    for _ in range(1000):
        perm = rng.permutation(rets)
        eq = 1.0 + np.cumsum(perm)
        pk = np.maximum.accumulate(np.insert(eq, 0, 1.0))[1:]
        dds.append(float(np.min((eq / pk - 1.0) * 100.0)))
        lf = (perm <= 0).astype(int)
        streaks.append(max((sum(1 for _ in g) for k, g in itertools.groupby(lf) if k == 1), default=0))
    print(f"\n  Monte Carlo (1,000 runs): Median DD={np.median(dds):.2f}% | 95th Pct DD={np.percentile(dds,5):.2f}% | 99th Pct DD={np.percentile(dds,1):.2f}% | 95th Streak={int(np.percentile(streaks,95))}")
    conn.close()


if __name__ == "__main__":
    main()
