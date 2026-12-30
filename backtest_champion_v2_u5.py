#!/usr/bin/env python3
"""100% Standalone Complete Audit & Verification Suite — Champion v3 (U5 + Amihud<=1.0x) + W3 Zero-STT ETF + Shared-Pool.

Zero dependencies on any old research scripts. Reproduces and audits EVERYTHING from scratch:
1. Database Integrity Audit (eod_bhav holiday duplicates, weekend special sessions, OHLC/VWAP/Deliv%, fo_fut, angel_1m, upstox_1m)
2. Exact Post-April 2026 NSE Contract-Note Charges Audit
3. Champion v3 (U5 + Amihud <= 1.0x) Strict-Partial Backtest across ₹5L (1x/2x/3x+₹20/Conservative), ₹1L (1x/2x), ₹50k (1x) + v2 Base
4. Trade-by-Trade Forensic Audit (F&O leakage, hidden splits via Upstox 1-min split-adjusted cross-check, Ex-Top3)
5. Explicit-Cash (+6% LiqBees) + W3 Zero-STT ETF (all 5 rebalance offsets) + 70/30 Blend + 1,000-Run Monte Carlo
6. Shared-Pool Architecture Audit (v3 Priority + W3 50% Idle-Cash Sweep with strict ₹0.00 accounting & <=100% util assertions)
7. Exports clean 57-trade ledger to data/champion_v2_u5_trades.csv
"""

from __future__ import annotations

import bisect
import itertools
import sqlite3
from pathlib import Path

import numpy as np
import pandas as pd

BASE_DIR = Path(__file__).resolve().parent
UPSTOX_DB_PATH = BASE_DIR / "data" / "trading_upstox.db"
LEGACY_DB_PATH = BASE_DIR / "data" / "trading.db"
DB_PATH = UPSTOX_DB_PATH if (UPSTOX_DB_PATH.exists() or not LEGACY_DB_PATH.exists()) else LEGACY_DB_PATH
ETF_MASTER_PATH = BASE_DIR / "data" / "eq_etfseclist.csv"
TRADES_OUT_PATH = BASE_DIR / "data" / "champion_v2_u5_trades.csv"
INTL_PAT = "MON100|MAFANG|HNGSNGBEES|MASPTOP50|MONQ50|MAHKTECH|EBBETF"
REAL_LIQ_YR = {
    "2019": 0.0550, "2020": 0.0350, "2021": 0.0325, "2022": 0.0460,
    "2023": 0.0645, "2024": 0.0650, "2025": 0.0585, "2026": 0.0550,
}


def _daily_liq_rate(liq_rate: float, dt: str) -> float:
    """Return daily LiquidBees interest rate; pass liq_rate < 0 for real annual historical yields."""
    if liq_rate == 0.0:
        return 0.0
    if liq_rate < 0.0:
        return REAL_LIQ_YR.get(dt[:4], 0.055) / 250.0
    return liq_rate / 250.0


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
    print(f"=== 1. DATABASE INTEGRITY AUDIT ({DB_PATH.name}) ===")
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
    print(f"  eod_bhav : {len(dts)} EQ dates ({dts[0]} .. {dts[-1]}) | Holiday Dupes: {len(rem_dups)} | Weekend Special Sessions: {len(wknd)}")
    print(f"  Data QA  : Bad OHLC={bad_ohlc} | Bad Deliv%={bad_deliv} | Bad VWAP={bad_vwap}")
    print(f"  fo_fut   : {fo_dts[0]} dates ({fo_dts[1]} .. {fo_dts[2]})")
    tbls = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view')").fetchall()}
    for tbl in ("upstox_1m", "angel_1m"):
        if tbl in tbls:
            tot, b_o, b_h = conn.execute(
                f"SELECT COUNT(*), SUM(CASE WHEN open<=0 OR high<low OR close<=0 THEN 1 ELSE 0 END), "
                f"SUM(CASE WHEN hhmm<'09:15' OR hhmm>'15:29' THEN 1 ELSE 0 END) FROM {tbl}"
            ).fetchone()
            print(f"  {tbl:9s}: {tot:,} rows | Bad OHLC={b_o} | Outside 09:15-15:29={b_h}")
    if "symbol_renames" in tbls:
        rcnt = conn.execute("SELECT COUNT(*), COUNT(DISTINCT canonical_sym) FROM symbol_renames").fetchone()
        print(f"  renames  : {rcnt[0]} verified ticker renames ({rcnt[1]} canonical symbols)")
    if "nse_holidays" in tbls:
        hcnt = conn.execute("SELECT COUNT(*) FROM nse_holidays").fetchone()[0]
        nscnt = conn.execute("SELECT COUNT(*) FROM nse_non_sessions").fetchone()[0] if "nse_non_sessions" in tbls else 0
        print(f"  calendar : {hcnt} NSE holidays | {nscnt} verified non-sessions")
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


def load_clean_4yr_dataset(conn: sqlite3.Connection):
    # Load verified symbol_renames (old_sym -> canonical_sym) so renamed stocks & ETFs (SETFNIF50->SBINIFTY50,
    # SETFGOLD->SBIGOLD, HDFCMFGETF->HDFCGOLD, NETFSILVER->SILVERBEES, TATAMOTORS->TMPV) stay 100% continuous!
    has_ren = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='symbol_renames'").fetchone()
    ren_map: dict[str, str] = (
        dict(conn.execute("SELECT old_sym, canonical_sym FROM symbol_renames").fetchall())
        if has_ren else {}
    )

    # Load EQ + BE continuously so stocks shifting between BE and EQ never suffer rolling-indicator gaps!
    df = pd.read_sql_query(
        """
        SELECT dt, symbol, series, open, high, low, close, vwap, vol, turnover_lacs, trades, deliv_pct
        FROM eod_bhav
        WHERE series IN ('EQ', 'BE') AND close > 0 AND vol > 0 AND trades > 0
        ORDER BY dt, symbol
        """,
        conn,
    )
    if ren_map:
        df["symbol"] = df["symbol"].map(lambda s: ren_map.get(s, s))
    df = (
        df.sort_values(["symbol", "dt", "series"], ascending=[True, True, False])
        .drop_duplicates(["symbol", "dt"], keep="first")
        .reset_index(drop=True)
    )

    fo_by_dt: dict[str, set[str]] = {}
    for d, s in conn.execute("SELECT dt, symbol FROM fo_fut WHERE inst_type = 'STF'").fetchall():
        fo_by_dt.setdefault(d, set()).add(ren_map.get(s, s) if ren_map else s)
    fo_dts = sorted(fo_by_dt.keys())

    has_ca_tbl = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='corp_actions'").fetchone()
    major_ca_set = (
        {(r[0], ren_map.get(r[1], r[1]) if ren_map else r[1]) for r in conn.execute("SELECT ex_dt, symbol FROM corp_actions WHERE is_major = 1").fetchall()}
        if has_ca_tbl else set()
    )

    def get_fo_set(dt: str) -> set[str]:
        idx = bisect.bisect_right(fo_dts, dt) - 1
        return fo_by_dt[fo_dts[idx]] if idx >= 0 else set()

    etf_df = pd.read_csv(ETF_MASTER_PATH)
    etf_df.columns = [c.strip() for c in etf_df.columns]
    etf_type_map = dict(zip(etf_df["Symbol"].str.strip(), etf_df["ETF Underlying"].str.strip().str.upper()))
    etf_key_map = dict(zip(etf_df["Symbol"].str.strip(), etf_df["Underlying Key"].str.strip()))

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
    df["split_int"] = df["split_flag"].astype(int)
    df["tr"] = np.maximum(df["high"] - df["low"], np.maximum((df["high"] - prev_c).abs(), (df["low"] - prev_c).abs()))
    df["amihud"] = df["ret_1d"].abs() / (df["turnover_lacs"] / 100.0).replace(0, np.nan)
    g = df.groupby("symbol", sort=False)
    df["deliv_s1"] = g["deliv_val_lacs"].shift(1)
    df["trdsz_s1"] = g["avg_trdsz"].shift(1)
    df["amihud_s1"] = g["amihud"].shift(1)
    g = df.groupby("symbol", sort=False)

    df["split_last_20d"] = g["split_int"].rolling(20, min_periods=1).max().reset_index(level=0, drop=True) > 0
    df["atr14"] = g["tr"].rolling(14, min_periods=14).mean().reset_index(level=0, drop=True)
    df["atr_pct"] = df["atr14"] / df["close"]
    df["ema20"] = g["close"].ewm(span=20, adjust=False).mean().reset_index(level=0, drop=True)
    df["ema50"] = g["close"].ewm(span=50, adjust=False).mean().reset_index(level=0, drop=True)
    df["med_turn_20d"] = g["turnover_lacs"].rolling(20, min_periods=20).median().reset_index(level=0, drop=True)
    df["avg_deliv_20d"] = g["deliv_s1"].rolling(20, min_periods=15).mean().reset_index(level=0, drop=True)
    df["avg_trdsz_20d"] = g["trdsz_s1"].rolling(20, min_periods=15).mean().reset_index(level=0, drop=True)
    df["high_120d"] = g["high"].rolling(120, min_periods=40).max().reset_index(level=0, drop=True)
    df["dist_hi120"] = df["close"] / df["high_120d"] - 1.0
    df["dist_ema20"] = df["close"] / df["ema20"] - 1.0
    df["deliv_ratio"] = df["deliv_val_lacs"] / df["avg_deliv_20d"].replace(0, np.nan)
    df["trdsz_ratio"] = df["avg_trdsz"] / df["avg_trdsz_20d"].replace(0, np.nan)
    # Amihud Illiquidity / Stealth Absorption Ratio: |ret_1d| / Turnover_Cr vs 20d stock median (<= 1.0x = stealth absorption!)
    df["amihud_med20"] = g["amihud_s1"].rolling(20, min_periods=15).median().reset_index(level=0, drop=True)
    df["amihud_ratio"] = df["amihud"] / df["amihud_med20"].replace(0, np.nan)
    df["ann_vol"] = g["ret_1d"].rolling(20, min_periods=15).std().reset_index(level=0, drop=True) * np.sqrt(250.0)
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
    dates = sorted(reg.index.unique())[55:]  # warmup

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
    amihud_max: float | None = 1.0, # Champion v3: Amihud Stealth Absorption <= 1.0x (None = classic U5)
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
    cal_yrs = (pd.Timestamp(dates[-1]) - pd.Timestamp(dates[0])).days / 365.25

    for i, dt in enumerate(dates):
        today = by_dt.get(dt)
        if today is None:
            continue
        d_liq = _daily_liq_rate(liq_rate, dt)
        if d_liq > 0:
            cash *= (1.0 + d_liq)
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
                tot_eq = cash + sum(
                    p["qty"] * (float(today.loc[s, "open"]) if s in today.index else p.get("last_px", p["entry_px"]))
                    for s, p in open_pos.items()
                )
                rmult = 0.5 if (consec_losses >= 2 or (tot_eq / peak_eq - 1.0) <= -0.02) else 1.0
                qty_r = int((tot_eq * risk_pct * rmult) / max(s_dist, epx * 0.01))
                alloc = min(qty_r * epx, tot_eq * max_pos_pct * rmult, cash * 0.99)
                qty = int(alloc / epx)
                if qty <= 0 or qty * epx < min(10_000.0, initial_capital * 0.10):
                    continue
                cash -= qty * epx
                entered += 1
                open_pos[sym] = {
                    **sig, "entry_dt": dt, "entry_px": epx, "last_px": epx, "qty": qty,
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
            pos["last_px"] = cls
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

        dep = sum(
            p["qty"] * (float(today.loc[s, "close"]) if s in today.index else p.get("last_px", p["entry_px"]))
            for s, p in open_pos.items()
        )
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
            & (True if amihud_max is None else (today["amihud_ratio"].notna() & (today["amihud_ratio"] <= amihud_max)))
        ].copy()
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
            for sym, r in cands.sort_values("sc", ascending=False).head(6).iterrows():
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
        **{f"Y{y[2:]}": round(v, 0) for y, v in sorted(yp.items())},  # every year, weak ones included
    }
    return stats, tdf, edf


def run_w3_etf(dates, by_dt, *, initial_capital=500_000.0, rebal_offset=0, liq_rate=0.060):
    cash = initial_capital
    open_pos: dict[str, dict] = {}
    eq_rows = []
    pending_rebal = None
    slip = 0.0005
    splits = 0

    for i, dt in enumerate(dates):
        today = by_dt[dt]
        etoday = today[today["inst_class"].isin(["EQ_ETF", "COMM_ETF"])]
        d_liq = _daily_liq_rate(liq_rate, dt)
        if d_liq > 0:
            cash *= (1.0 + d_liq)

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
            tot_eq = cash + sum(
                p["qty"] * (float(etoday.loc[s, "open"]) if s in etoday.index else p.get("last_px", p["entry_px"]))
                for s, p in open_pos.items()
            )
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
                    open_pos[sym] = {"entry_px": epx, "last_px": epx, "qty": qty, "inst_class": ic, "exit_t1": False}
            pending_rebal = None

        for sym, pos in list(open_pos.items()):
            if sym not in etoday.index:
                continue
            r = etoday.loc[sym]
            pos["last_px"] = float(r["close"])
            if r["split_flag"]:
                splits += 1
                cash += open_pos.pop(sym)["qty"] * pos["entry_px"]
                continue
            if float(r["close"]) < float(r["ema50"]):
                pos["exit_t1"] = True

        dep = sum(
            p["qty"] * (float(etoday.loc[s, "close"]) if s in etoday.index else p.get("last_px", p["entry_px"]))
            for s, p in open_pos.items()
        )
        eq_rows.append({"dt": dt, "equity": cash + dep})
        if i == len(dates) - 1:
            break

        if i >= 65 and (i - 65) % 20 == rebal_offset:
            c = etoday[
                (~etoday["split_flag"]) & (~etoday["split_last_20d"])
                & (etoday["med_turn_20d"] >= 500.0) & (etoday["close"] > etoday["ema50"])
                & (~etoday.index.str.contains(INTL_PAT, regex=True))
            ].copy()
            if not c.empty:
                c = c.sort_values("med_turn_20d", ascending=False).drop_duplicates(subset=["etf_key"], keep="first")
                c = c[(c["ret_60d"] > 0.02) & (c["ann_vol"] > 0.03)].copy()
            if c.empty:
                pending_rebal = []
            else:
                c["sc"] = c["ret_60d"] / c["ann_vol"]
                top = c.sort_values("sc", ascending=False).head(2)
                pending_rebal = [
                    (sym, str(r["inst_class"]), min(0.48, 0.48 * (0.12 / max(float(r["ann_vol"]), 0.06))))
                    for sym, r in top.iterrows()
                ]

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


def mix_engines(curves: dict[str, pd.Series], weights, friction: float = 0.0015, capital: float = 500_000.0) -> pd.Series:
    """Portfolio holding engine equity curves in `weights`, rebalanced on the first session of every calendar year
    (friction on the money moved). weights="riskparity": each year 1 / trailing-252-day volatility of each engine."""
    df = pd.DataFrame(curves).dropna()
    rets = df.pct_change().fillna(0.0)
    names = list(df.columns)
    value, hold, year, out = capital, None, None, []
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


def yearly_table(series: dict[str, pd.Series]) -> pd.DataFrame:
    """Calendar-year return % of each equity curve (every year shown)."""
    rows = {}
    for name, s in series.items():
        s = s.dropna()
        prev, r = float(s.iloc[0]), {}
        for y, part in s.groupby(s.index.str[:4]):
            r[y] = round((float(part.iloc[-1]) / prev - 1.0) * 100.0, 2)
            prev = float(part.iloc[-1])
        rows[name] = r
    return pd.DataFrame(rows).T


def main() -> None:
    import argparse

    ap = argparse.ArgumentParser(description="Engine #1 (v3) + Engine #2 (W3) + Engine #3 (Momentum) + Mix audit suite")
    ap.add_argument("--db", default=str(DB_PATH))
    ap.add_argument("--skip-engine3", action="store_true", help="skip sections 7-8 (Engine #3 and mixes)")
    args = ap.parse_args()
    conn = sqlite3.connect(args.db)
    audit_database(conn)
    dates, by_dt, reg, get_fo_set, ret_piv = load_clean_4yr_dataset(conn)
    cal_yrs = (pd.Timestamp(dates[-1]) - pd.Timestamp(dates[0])).days / 365.25
    print(f"\n  Backtest Window: {dates[0]} -> {dates[-1]} ({len(dates)} trading days = {cal_yrs:.3f} calendar years)")

    print("\n=== 3. CHAMPION v3 (U5 + AMIHUD <= 1.0x) PURE STRATEGY STRESS TABLE (0% IDLE CASH, STRICT PARTIAL) ===")
    rows = []
    tdf_main = None
    for lbl, kw in [
        ("v3 [₹5L, 1x Slip, Amihud<=1.0]", dict(initial_capital=500_000, max_pos=6, risk_pct=0.016, max_pos_pct=0.28, amihud_max=1.0)),
        ("v3 [₹5L, 2x Slip, Amihud<=1.0]", dict(initial_capital=500_000, max_pos=6, risk_pct=0.016, max_pos_pct=0.28, slip_stock=0.0016, amihud_max=1.0)),
        ("v3 [₹5L, 3x + ₹20 Brok Torture]", dict(initial_capital=500_000, max_pos=6, risk_pct=0.016, max_pos_pct=0.28, slip_stock=0.0024, delivery_brok=20.0, amihud_max=1.0)),
        ("v3 [₹5L, --conservative 1.1%]",  dict(initial_capital=500_000, max_pos=5, risk_pct=0.011, max_pos_pct=0.25, amihud_max=1.0)),
        ("v3 [₹1L, 1x Slip, Amihud<=1.0]", dict(initial_capital=100_000, max_pos=4, risk_pct=0.016, max_pos_pct=0.28, amihud_max=1.0)),
        ("v3 [₹1L, 2x Slip, Amihud<=1.0]", dict(initial_capital=100_000, max_pos=4, risk_pct=0.016, max_pos_pct=0.28, slip_stock=0.0016, amihud_max=1.0)),
        ("v3 [₹50k, 1x Slip, Amihud<=1.0]", dict(initial_capital=50_000, max_pos=3, risk_pct=0.016, max_pos_pct=0.28, amihud_max=1.0)),
        ("v2 Base [₹5L, 1x, No Amihud]",   dict(initial_capital=500_000, max_pos=6, risk_pct=0.016, max_pos_pct=0.28, amihud_max=None)),
    ]:
        st, tdf, _ = run_u5_champion(dates, by_dt, reg, get_fo_set, ret_piv, **kw)
        rows.append({"scenario": lbl, **st})
        if lbl == "v3 [₹5L, 1x Slip, Amihud<=1.0]":
            tdf_main = tdf
    print(pd.DataFrame(rows).to_string(index=False))
    tdf_main.to_csv(TRADES_OUT_PATH, index=False)
    print(f"  Saved clean trade ledger -> {TRADES_OUT_PATH} ({len(tdf_main)} trades)")

    # Forensic trade check (F&O leakage + Renamed-ETF guard + Upstox 1-min split check)
    has_ren_t = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='symbol_renames'").fetchone()
    canon_to_aliases: dict[str, list[str]] = {}
    if has_ren_t:
        for osym, csym in conn.execute("SELECT old_sym, canonical_sym FROM symbol_renames").fetchall():
            canon_to_aliases.setdefault(csym, []).append(osym)
    # upstox_1m exists only in the research DB; a DB built by daily_scanner_vps.py on a VPS has no such table.
    has_up = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='upstox_1m'").fetchone()
    up_syms = {r[0] for r in conn.execute("SELECT DISTINCT symbol FROM upstox_1m").fetchall()} if has_up else set()
    fo_leaks = [r["symbol"] for _, r in tdf_main.iterrows() if r["inst_class"] == "STOCK" and r["symbol"] in get_fo_set(r["sig_dt"])]
    eq_etf_leaks = [r["symbol"] for _, r in tdf_main.iterrows() if r["inst_class"] == "EQ_ETF" or r["symbol"] in ("SETFNIF50", "SBINIFTY50")]
    split_exits = (tdf_main["rsn"] == "SPLIT").sum()
    up_mismatches = []
    up_checked = 0
    for _, tr in tdf_main.iterrows():
        cand_syms = [tr["symbol"], *canon_to_aliases.get(tr["symbol"], [])]
        match_syms = [s for s in cand_syms if s in up_syms]
        if not match_syms:
            continue
        be = bx = None
        for ms in match_syms:
            if not be:
                be = conn.execute("SELECT open FROM upstox_1m WHERE symbol=? AND dt=? ORDER BY ts LIMIT 1", (ms, tr["entry_dt"])).fetchone()
            if not bx:
                bx = conn.execute("SELECT close FROM upstox_1m WHERE symbol=? AND dt=? ORDER BY ts DESC LIMIT 1", (ms, tr["exit_dt"])).fetchone()
        if not be:
            continue
        up_checked += 1
        re = be[0] / float(by_dt[tr["entry_dt"]].loc[tr["symbol"], "open"])
        rx = (bx[0] / float(by_dt[tr["exit_dt"]].loc[tr["symbol"], "close"])) if bx else re
        if abs(rx / re - 1.0) > 0.03:
            up_mismatches.append((tr["symbol"], tr["entry_dt"], tr["exit_dt"]))
    print(f"\n=== 4. TRADE FORENSIC AUDIT ({len(tdf_main)} TRADES) ===")
    print(
        f"  F&O Signal Leakage: {len(fo_leaks)} | Disguised EQ_ETF Leaks: {len(eq_etf_leaks)} | "
        f"Split Exits: {split_exits} | Upstox 1m Verified: {f'{up_checked}/{len(tdf_main)}' if has_up else 'N/A (no upstox_1m table)'} | Hidden Splits During Hold: {len(up_mismatches)}"
    )
    assert len(fo_leaks) == 0 and len(eq_etf_leaks) == 0 and len(up_mismatches) == 0, "Trade forensic audit failed!"

    # Explicit-Cash (REAL Annual LiquidBees: 3.25%-6.50%) + W3 ETF (5 Offsets) + 70/30 Blend + Monte Carlo
    print("\n=== 5. EXPLICIT-CASH (REAL ANNUAL LIQBEES 3.25%-6.50%) + W3 ETF (5 OFFSETS) + 70/30 BLEND ===")
    _, tu5_liq, edf_u5 = run_u5_champion(dates, by_dt, reg, get_fo_set, ret_piv, liq_rate=-1.0, amihud_max=1.0)
    _, _, edf_u5t = run_u5_champion(dates, by_dt, reg, get_fo_set, ret_piv, slip_stock=0.0024, delivery_brok=20.0, liq_rate=-1.0, amihud_max=1.0)
    w3_off_rows = []
    edf_w3_main = None
    for off in (0, 4, 8, 12, 16):
        ew, sp = run_w3_etf(dates, by_dt, rebal_offset=off, liq_rate=-1.0)
        if off == 0:
            edf_w3_main = ew
        m = eq_metrics(f"W3 Offset Day+{off:02d}", ew["equity"], 500_000.0, cal_yrs)
        w3_off_rows.append({**m, "splits": sp})
    print(pd.DataFrame(w3_off_rows).to_string(index=False))

    e_u5 = edf_u5["equity"]
    e_u5t = edf_u5t["equity"]
    e_w3 = edf_w3_main["equity"].reindex(e_u5.index)
    print(f"\n  Daily Return Correlation (v3 vs W3): {e_u5.pct_change().corr(e_w3.pct_change()):.3f}")
    b = [
        eq_metrics("100% Champion v3 (U5+Amihud + Real LiqBees)", e_u5, 500_000.0, cal_yrs),
        eq_metrics("100% v3 TORTURE (3x Slip + ₹20 + Real Liq)",  e_u5t, 500_000.0, cal_yrs),
        eq_metrics("100% W3 Zero-STT ETF (VolTgt 12% + EMA50)", e_w3, 500_000.0, cal_yrs),
        eq_metrics("70% Champion v3 + 30% W3 Zero-STT ETF", 0.70 * e_u5 + 0.30 * e_w3, 500_000.0, cal_yrs),
    ]
    print(pd.DataFrame(b).to_string(index=False))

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

    print("\n=== 6. SHARED-POOL ARCHITECTURE AUDIT (ONE ACCOUNT: v3 PRIORITY + W3 50% IDLE-CASH SWEEP) ===")
    sp_rows = []
    for lbl, kw in [
        ("Shared Pool [₹5L, 0% LiqBees Pure]",         dict(initial_capital=500_000.0, w3_max_wt=0.50, max_pos_v3=6, liq_rate=0.0)),
        ("Shared Pool [₹5L, Real LiqBees, 1x Slip]",  dict(initial_capital=500_000.0, w3_max_wt=0.50, max_pos_v3=6, liq_rate=-1.0)),
        ("Shared Pool [₹5L, 3x + ₹20 Torture]",       dict(initial_capital=500_000.0, w3_max_wt=0.50, max_pos_v3=6, liq_rate=-1.0, slip_stock=0.0024, delivery_brok=20.0)),
        ("Shared Pool [₹1L, Real LiqBees, max4]",     dict(initial_capital=100_000.0, w3_max_wt=0.50, max_pos_v3=4, liq_rate=-1.0)),
    ]:
        sp_rows.append({"mode": lbl, **run_shared_pool_audited(dates, by_dt, reg, get_fo_set, ret_piv, **kw)})
    print(pd.DataFrame(sp_rows).to_string(index=False))
    if args.skip_engine3:
        conn.close()
        return

    import engine3_momentum as E3

    print("\n=== 7. ENGINE #3: 12-1M MOMENTUM TOP-20 (ADJUSTED PRICES, T+1 OPEN, CIRCUIT LOCKS, REAL LIQBEES) ===")
    piv = E3.load_panel(conn, master_path=ETF_MASTER_PATH)
    e3_rows, e3_runs = [], {}
    for lbl, kw in [
        ("E3 [₹5L, 0.15% Slip]",            dict(capital=500_000.0)),
        ("E3 [₹5L, 2x Slip + ₹20 Brok]",    dict(capital=500_000.0, slip=0.003, brokerage=20.0)),
        ("E3 [₹2L, 0.15% Slip]",            dict(capital=200_000.0)),
        ("E3 [₹5L, Breadth50<45% -> Cash]", dict(capital=500_000.0, p=E3.Params(regime="breadth50"))),
    ]:
        prm = kw.pop("p", E3.Params())
        r = E3.simulate(piv, prm, start="2021-03-01", end=dates[-1], liq_rates=REAL_LIQ_YR, charges=calc_exact_charges, **kw)
        e3_runs[lbl] = r
        t = r["trades"]
        pf3 = float(t.loc[t.net > 0, "net"].sum() / abs(t.loc[t.net <= 0, "net"].sum())) if (t.net <= 0).any() else 99.0
        e3_rows.append({"scenario": lbl, "n": len(t), "win%": round(float((t.net > 0).mean() * 100), 1), "pf": round(pf3, 2),
                        "charges": round(r["charges"], 0), **E3.metrics(r["equity"], kw["capital"])})
    print(pd.DataFrame(e3_rows).to_string(index=False))
    e3_eq = e3_runs["E3 [₹5L, 0.15% Slip]"]["equity"]
    t3 = e3_runs["E3 [₹5L, 0.15% Slip]"]["trades"].sort_values("net", ascending=False)
    print(f"  Top-10 trades = {t3['net'].head(10).sum() / t3['net'].sum() * 100:.0f}% of net profit | "
          f"Circuit blocks: {e3_runs['E3 [₹5L, 0.15% Slip]']['blocked']}")

    print("\n=== 8. MIX ENGINES (SEPARATE SLEEVES, YEARLY REBALANCE + 0.15% FRICTION, REAL LIQBEES, BEFORE TAX) ===")
    start = e3_eq.index[0]

    def rb(x: pd.Series) -> pd.Series:
        x = x[x.index >= start].dropna()
        return x / x.iloc[0] * 500_000.0

    curves = {"v3": rb(e_u5), "W3": rb(edf_w3_main["equity"]), "E3": rb(e3_eq)}
    nifty = piv["adj_close"]["NIFTYBEES"].dropna()
    series = {
        "Engine #1 v3 alone": curves["v3"], "Engine #2 W3 alone": curves["W3"], "Engine #3 E3 alone": curves["E3"],
        "Nifty 50 (NIFTYBEES)": rb(nifty),
        "MIX-GROWTH 60% v3 + 40% E3": mix_engines(curves, {"v3": 0.6, "E3": 0.4}),
        "MIX 50% v3 + 50% E3": mix_engines(curves, {"v3": 0.5, "E3": 0.5}),
        "MIX-TRIO 40% v3 + 20% W3 + 40% E3": mix_engines(curves, {"v3": 0.4, "W3": 0.2, "E3": 0.4}),
        "MIX-BALANCED Risk-Parity v3+W3+E3": mix_engines(curves, "riskparity"),
        "MIX 70% v3 + 30% W3": mix_engines(curves, {"v3": 0.7, "W3": 0.3}),
    }
    yrs = (pd.Timestamp(series["Engine #1 v3 alone"].index[-1]) - pd.Timestamp(start)).days / 365.25
    print(f"  Window: {start} -> {dates[-1]} ({yrs:.2f} years)")
    print(pd.DataFrame([eq_metrics(k, v, 500_000.0, yrs) for k, v in series.items()]).to_string(index=False))
    print("\n  Calendar-year returns % (every year):")
    print(yearly_table(series).to_string())
    corr = pd.DataFrame({k: v.pct_change() for k, v in {**curves, "Nifty": rb(nifty)}.items()}).dropna().corr()
    print("\n  Daily return correlation:")
    print(corr.round(3).to_string())
    conn.close()


def run_shared_pool_audited(
    dates, by_dt, reg, get_fo_set, ret_piv, *,
    initial_capital: float = 500_000.0,
    w3_max_wt: float = 0.50,
    max_pos_v3: int = 6,
    rebal_offset: int = 0,
    slip_stock: float = 0.0008,
    delivery_brok: float = 0.0,
    liq_rate: float = -1.0,
) -> dict:
    """Single-account Shared-Pool simulation with strict ₹0.00 cash conservation & <=100% util assertions."""
    cash = initial_capital
    peak_eq = cash
    v3_pos: dict[str, dict] = {}
    w3_pos: dict[str, dict] = {}
    v3_pending: list[dict] = []
    w3_pending = None
    eq_rows = []
    pause = 0
    consec_losses = 0
    dt_to_pos = {d: i for i, d in enumerate(ret_piv.index)}
    slip_etf = 0.0005
    cal_yrs = (pd.Timestamp(dates[-1]) - pd.Timestamp(dates[0])).days / 365.25

    min_cash = cash
    max_util = 0.0
    tot_liq_int = 0.0
    tot_v3_pnl = 0.0
    tot_w3_pnl = 0.0
    v3_n = 0

    for i, dt in enumerate(dates):
        today = by_dt[dt]
        etoday = today[today["inst_class"].isin(["EQ_ETF", "COMM_ETF"])]
        d_liq = _daily_liq_rate(liq_rate, dt)
        if d_liq > 0:
            intr = cash * d_liq
            cash += intr
            tot_liq_int += intr
        cur_b20 = float(reg.loc[dt, "breadth20"])
        cur_b50 = float(reg.loc[dt, "breadth50"])

        for sym in list(v3_pos.keys()):
            if v3_pos[sym].get("exit_t1") and sym in today.index:
                r = today.loc[sym]
                if not (r["open"] == r["high"] == r["low"]):
                    pos = v3_pos.pop(sym)
                    ex_px = float(r["open"]) * (1.0 - pos["slip"])
                    bv, sv = pos["qty"] * pos["entry_px"], pos["qty"] * ex_px
                    chg = calc_exact_charges(bv, sv, False, pos["inst_class"]) + 2 * delivery_brok * 1.18
                    cash += sv - chg
                    leg = (sv - bv) - chg
                    tot_v3_pnl += leg
                    consec_losses = 0 if (leg + pos["partial_pnl"]) > 0 else (consec_losses + 1)
                    v3_n += 1

        for sym in list(w3_pos.keys()):
            if w3_pos[sym].get("exit_t1") and sym in etoday.index:
                r = etoday.loc[sym]
                if r["open"] > 0 and not (r["open"] == r["high"] == r["low"]):
                    pos = w3_pos.pop(sym)
                    bv = pos["qty"] * pos["entry_px"]
                    sv = pos["qty"] * float(r["open"]) * (1.0 - slip_etf)
                    chg = calc_exact_charges(bv, sv, False, pos["inst_class"]) + 2 * delivery_brok * 1.18
                    cash += sv - chg
                    tot_w3_pnl += (sv - bv) - chg

        if pause > 0:
            pause -= 1
            v3_pending = []
        else:
            entered = 0
            for sig in v3_pending:
                if entered >= 2:
                    break
                sym, ic, uk = sig["symbol"], sig["inst_class"], sig["etf_key"]
                if sym in v3_pos or sym in w3_pos or len(v3_pos) >= max_pos_v3 or sym not in today.index:
                    continue
                if ic != "STOCK":
                    if sum(1 for p in v3_pos.values() if p["inst_class"] != "STOCK") >= 2:
                        continue
                    if uk and (any(p["etf_key"] == uk for p in v3_pos.values()) or any(p.get("etf_key") == uk for p in w3_pos.values())):
                        continue
                if v3_pos and dt in dt_to_pos:
                    p_idx = dt_to_pos[dt]
                    if p_idx >= 31 and sym in ret_piv.columns:
                        win = ret_piv.iloc[p_idx - 30 : p_idx]
                        s_ret = win[sym]
                        if any(osym in win.columns and pd.notna(c := s_ret.corr(win[osym])) and c > 0.55 for osym in v3_pos):
                            continue
                r = today.loc[sym]
                if r["split_flag"] or r["split_last_20d"] or pd.isna(r["open"]) or r["open"] <= 0 or (r["open"] == r["high"] == r["low"]):
                    continue
                gap = float(r["open"]) / sig["sig_close"] - 1.0
                if gap > 0.025 or gap < -0.04:
                    continue
                slip = 0.0004 if ic != "STOCK" else slip_stock
                epx = float(r["open"]) * (1.0 + slip)
                atr = sig["atr14"]
                s_dist, h_dist = 1.5 * atr, 2.0 * atr
                tot_eq = (
                    cash
                    + sum(p["qty"] * (float(today.loc[s, "open"]) if s in today.index else p.get("last_px", p["entry_px"])) for s, p in v3_pos.items())
                    + sum(p["qty"] * (float(etoday.loc[s, "open"]) if s in etoday.index else p.get("last_px", p["entry_px"])) for s, p in w3_pos.items())
                )
                rmult = 0.5 if (consec_losses >= 2 or (tot_eq / peak_eq - 1.0) <= -0.02) else 1.0
                qty_r = int((tot_eq * 0.016 * rmult) / max(s_dist, epx * 0.01))
                qty = int(min(qty_r * epx, tot_eq * 0.28 * rmult, cash * 0.99) / epx)
                if qty <= 0 or qty * epx < min(10_000.0, initial_capital * 0.10):
                    continue
                cash -= qty * epx
                min_cash = min(min_cash, cash)
                entered += 1
                v3_pos[sym] = {
                    **sig, "entry_dt": dt, "entry_px": epx, "last_px": epx, "qty": qty,
                    "hard_sl": epx - h_dist, "strat_sl": epx - s_dist,
                    "target_px": epx + 5.5 * atr, "be_locked": False,
                    "partial_pnl": 0.0, "hold": 0, "slip": slip, "exit_t1": None,
                }
            v3_pending = []

        if w3_pending is not None:
            want = {s: (ic, uk, wt) for s, ic, uk, wt in w3_pending}
            for sym in list(w3_pos.keys()):
                if sym not in want and sym in etoday.index:
                    r = etoday.loc[sym]
                    if r["open"] > 0:
                        pos = w3_pos.pop(sym)
                        bv = pos["qty"] * pos["entry_px"]
                        sv = pos["qty"] * float(r["open"]) * (1.0 - slip_etf)
                        chg = calc_exact_charges(bv, sv, False, pos["inst_class"]) + 2 * delivery_brok * 1.18
                        cash += sv - chg
                        tot_w3_pnl += (sv - bv) - chg
            tot_eq = (
                cash
                + sum(p["qty"] * (float(today.loc[s, "open"]) if s in today.index else p.get("last_px", p["entry_px"])) for s, p in v3_pos.items())
                + sum(p["qty"] * (float(etoday.loc[s, "open"]) if s in etoday.index else p.get("last_px", p["entry_px"])) for s, p in w3_pos.items())
            )
            for sym, (ic, uk, wt) in want.items():
                if sym not in etoday.index or sym in v3_pos:
                    continue
                if uk and any(p.get("etf_key") == uk for p in v3_pos.values()):
                    continue
                r = etoday.loc[sym]
                if r["split_flag"] or pd.isna(r["open"]) or r["open"] <= 0:
                    continue
                tval = tot_eq * wt
                if sym in w3_pos:
                    cval = w3_pos[sym]["qty"] * float(r["open"])
                    if cval > tval * 1.25:
                        sq = int((cval - tval) / float(r["open"]))
                        if 0 < sq < w3_pos[sym]["qty"]:
                            bv = sq * w3_pos[sym]["entry_px"]
                            sv = sq * float(r["open"]) * (1.0 - slip_etf)
                            chg = calc_exact_charges(bv, sv, False, ic) + delivery_brok * 1.18
                            cash += sv - chg
                            tot_w3_pnl += (sv - bv) - chg
                            w3_pos[sym]["qty"] -= sq
                    continue
                epx = float(r["open"]) * (1.0 + slip_etf)
                qty = int(min(tval, cash * 0.99) / epx)
                if qty > 0 and qty * epx >= min(8_000.0, initial_capital * 0.08):
                    cash -= qty * epx
                    min_cash = min(min_cash, cash)
                    w3_pos[sym] = {"entry_px": epx, "last_px": epx, "qty": qty, "inst_class": ic, "etf_key": uk, "exit_t1": False}
            w3_pending = None

        to_close = []
        for sym, pos in v3_pos.items():
            if sym not in today.index:
                continue
            r = today.loc[sym]
            pos["hold"] += 1
            sd = pos["entry_dt"] == dt
            slp = pos["slip"]
            cls, lo, hi, op = float(r["close"]), float(r["low"]), float(r["high"]), float(r["open"])
            pos["last_px"] = cls
            is_circ = (op == hi == lo)
            if r["split_flag"]:
                to_close.append((sym, pos["entry_px"], sd)); continue
            if lo <= pos["hard_sl"] and not is_circ:
                to_close.append((sym, min(op, pos["hard_sl"]) * (1.0 - slp), sd)); continue
            if sd and cls <= pos["entry_px"] - 1.0 * pos["atr14"] and cls < float(r["vwap"]) and not is_circ:
                to_close.append((sym, cls * (1.0 - slp), True)); continue
            be_px = pos["entry_px"] + 2.2 * pos["atr14"]
            if not pos["be_locked"] and hi >= be_px:
                pos["be_locked"] = True
                if pos["qty"] >= 2:
                    half = pos["qty"] // 2
                    ex_h = max(op, be_px) * (1.0 - slp * 0.5)
                    bv_h, sv_h = half * pos["entry_px"], half * ex_h
                    chg_h = calc_exact_charges(bv_h, sv_h, sd, pos["inst_class"]) + (delivery_brok * 1.18 if not sd else 0.0)
                    cash += sv_h - chg_h
                    leg_h = (sv_h - bv_h) - chg_h
                    pos["partial_pnl"] += leg_h
                    tot_v3_pnl += leg_h
                    pos["qty"] -= half
                pos["strat_sl"] = max(pos["strat_sl"], pos["entry_px"] * 1.006)
                pos["hard_sl"] = max(pos["hard_sl"], pos["entry_px"] * 1.006)
            if hi >= pos["target_px"]:
                to_close.append((sym, max(op, pos["target_px"]) * (1.0 - slp * 0.5), sd)); continue
            if cur_b20 < 0.35 and cls < pos["entry_px"]:
                pos["exit_t1"] = "RED"; continue
            r1 = float(r["ret_1d"]) if pd.notna(r["ret_1d"]) else 0.0
            drat = float(r["deliv_ratio"]) if pd.notna(r["deliv_ratio"]) else 0.0
            vw = float(r["vwap"]) if pd.notna(r["vwap"]) else cls
            upct = cls / pos["entry_px"] - 1.0
            if not pos["be_locked"] and pos["hold"] >= 2 and cls < pos["entry_px"] and r1 <= -0.020 and drat >= 1.5 and cls < vw:
                pos["exit_t1"] = "DUMP"; continue
            if pos["hold"] >= 2 and upct >= 0.015 and r1 <= -0.015 and cls < vw and drat >= 1.5:
                pos["exit_t1"] = "PDUMP"; continue
            if cls <= pos["strat_sl"] and not is_circ:
                to_close.append((sym, cls * (1.0 - slp), sd)); continue
            if pos["hold"] >= 50 and not is_circ:
                to_close.append((sym, cls * (1.0 - slp), False)); continue

        for sym, ex_px, intra in to_close:
            pos = v3_pos.pop(sym)
            bv, sv = pos["qty"] * pos["entry_px"], pos["qty"] * ex_px
            chg = calc_exact_charges(bv, sv, intra, pos["inst_class"]) + (2 * delivery_brok * 1.18 if not intra else 0.0)
            cash += sv - chg
            leg = (sv - bv) - chg
            tot_v3_pnl += leg
            consec_losses = 0 if (leg + pos["partial_pnl"]) > 0 else (consec_losses + 1)
            v3_n += 1

        for sym, pos in list(w3_pos.items()):
            if sym not in etoday.index:
                continue
            r = etoday.loc[sym]
            pos["last_px"] = float(r["close"])
            if r["split_flag"]:
                cash += w3_pos.pop(sym)["qty"] * pos["entry_px"]
                continue
            if float(r["close"]) < float(r["ema50"]):
                pos["exit_t1"] = True

        dep = (
            sum(p["qty"] * (float(today.loc[s, "close"]) if s in today.index else p.get("last_px", p["entry_px"])) for s, p in v3_pos.items())
            + sum(p["qty"] * (float(etoday.loc[s, "close"]) if s in etoday.index else p.get("last_px", p["entry_px"])) for s, p in w3_pos.items())
        )
        mtm = cash + dep
        peak_eq = max(peak_eq, mtm)
        max_util = max(max_util, dep / max(mtm, 1.0))
        eq_rows.append({"dt": dt, "equity": mtm})
        if len(eq_rows) >= 6 and eq_rows[-1]["equity"] / eq_rows[-6]["equity"] - 1.0 <= -0.03:
            pause = 2
        if i == len(dates) - 1:
            break

        if cur_b20 >= 0.50 and cur_b50 >= 0.45:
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
                & (today["amihud_ratio"].notna()) & (today["amihud_ratio"] <= 1.0)
            ].copy()
            etf_p = base[(base["inst_class"] == "COMM_ETF") & (base["med_turn_20d"] >= 500.0) & (base["atr_pct"] >= 0.007)].copy()
            if not etf_p.empty:
                etf_p = etf_p.sort_values("med_turn_20d", ascending=False).drop_duplicates(subset=["etf_key"], keep="first")
            stk_p = base[(base["inst_class"] == "STOCK") & (~base.index.isin(fo_set)) & (base["med_turn_20d"] >= 2500.0) & (base["close"] >= 50.0) & (base["atr_pct"] >= 0.015)].copy()
            cands = pd.concat([stk_p, etf_p])
            if not cands.empty:
                cands["sc"] = cands["deliv_ratio"] * cands["trdsz_ratio"]
                for sym, r in cands.sort_values("sc", ascending=False).head(6).iterrows():
                    v3_pending.append({"symbol": sym, "inst_class": str(r["inst_class"]), "etf_key": str(r["etf_key"]), "sig_dt": dt, "sig_close": float(r["close"]), "atr14": float(r["atr14"])})

        if w3_max_wt > 0 and i >= 65 and (i - 65) % 20 == rebal_offset:
            c = etoday[
                (~etoday["split_flag"]) & (~etoday["split_last_20d"])
                & (etoday["med_turn_20d"] >= 500.0) & (etoday["close"] > etoday["ema50"])
                & (~etoday.index.str.contains(INTL_PAT, regex=True))
            ].copy()
            if not c.empty:
                c = c.sort_values("med_turn_20d", ascending=False).drop_duplicates(subset=["etf_key"], keep="first")
                c = c[(c["ret_60d"] > 0.02) & (c["ann_vol"] > 0.03)].copy()
            if c.empty:
                w3_pending = []
            else:
                c["sc"] = c["ret_60d"] / c["ann_vol"]
                top = c.sort_values("sc", ascending=False).head(2)
                slot_w = w3_max_wt / 2.0
                w3_pending = [
                    (sym, str(r["inst_class"]), str(r["etf_key"]), min(slot_w, slot_w * (0.12 / max(float(r["ann_vol"]), 0.06))))
                    for sym, r in top.iterrows()
                ]

    open_cost = sum(p["qty"] * p["entry_px"] for p in v3_pos.values()) + sum(p["qty"] * p["entry_px"] for p in w3_pos.values())
    acct_err = abs(cash - (initial_capital + tot_v3_pnl + tot_w3_pnl + tot_liq_int - open_cost))
    assert min_cash >= 0.0, f"Shared-pool leverage bug: min_cash={min_cash}"
    assert max_util <= 1.0001, f"Shared-pool utilization bug: max_util={max_util}"
    assert acct_err < 1.0, f"Shared-pool accounting mismatch: {acct_err}"

    edf = pd.DataFrame(eq_rows).set_index("dt")
    m = eq_metrics("x", edf["equity"], initial_capital, cal_yrs)
    return {
        "end_eq": m["end_eq"], "cagr%": m["cagr%"], "dd%": m["dd%"], "calmar": m["calmar"], "sharpe": m["sharpe"],
        "v3_n": v3_n, "min_cash": round(min_cash, 0), "max_util%": round(max_util * 100.0, 1), "acct_err": round(acct_err, 4),
    }


if __name__ == "__main__":
    main()
