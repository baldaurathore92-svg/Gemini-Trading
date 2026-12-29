#!/usr/bin/env python3
"""Production Scanner for Engine #2: W3 Zero-STT Domestic ETF Dual Momentum.

Strategy:
- Universe: Official NSE Equity & Gold/Silver Commodity ETFs (>= ₹5 Cr 20d Median Turnover).
  * Excludes International/FoF ETFs (MON100, MAFANG, HNGSNGBEES, MASPTOP50, MONQ50, MAHKTECH) & Debt/Liquid ETFs.
  * Deduplicated to #1 most liquid ETF per Underlying Key.
- Selection (Monthly Rebalance every ~20 trading days):
  * Trend Filter: Close > EMA50 and 60-Day Return > +2%
  * Rank by Risk-Adjusted Momentum: ret_60d / Ann_Vol_20d -> Top 2 ETFs
- Volatility Targeting (12% Annualized Vol Target):
  * Each slot weight = min(48%, 48% * (12% / max(Ann_Vol_20d, 6%)))
  * Remainder automatically stays safe in LIQUIDBEES / LIQUIDCASE!
- Daily Trend-Break Exit (Run daily or pass --open):
  * If any held ETF closes below EMA50 -> Exit next morning at 09:30 AM (T+1 Open).

Data: the same SQLite as daily_scanner_vps.py, refreshed from the Data-Recorder API (DATA_API_URL,
DATA_API_TOKEN) before every scan unless --no-fetch is given.

Usage:
  python3 etf_w3_monthly_scanner.py --capital 150000
  python3 etf_w3_monthly_scanner.py --capital 150000 --open PHARMABEES:22.5,GOLDBEES:102
"""

from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta, timezone
import sqlite3
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

import nse_symbols
from daily_scanner_vps import DB_PATH, LOOKBACK_SESSIONS, ensure_tables, sync_from_api

BASE_DIR = Path(__file__).resolve().parent
ETF_MASTER_PATH = BASE_DIR / "data" / "eq_etfseclist.csv"
IST = timezone(timedelta(hours=5, minutes=30))
INTL_PAT = "MON100|MAFANG|HNGSNGBEES|MASPTOP50|MONQ50|MAHKTECH|EBBETF"


def _expected_nse_date(now_ist: datetime | None = None) -> date:
    now = now_ist or datetime.now(IST)
    d = now.date()
    if d.weekday() == 5:
        return d - timedelta(days=1)
    if d.weekday() == 6:
        return d - timedelta(days=2)
    if now.hour < 16:
        d = d - timedelta(days=3 if d.weekday() == 0 else 1)
    return d


def _parse_open(raw: str | None) -> dict[str, float]:
    out: dict[str, float] = {}
    if not raw:
        return out
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        if ":" not in part:
            raise ValueError(f"Invalid --open item '{part}'. Use SYMBOL:PRICE format, e.g. PHARMABEES:32.5")
        s, p_str = part.split(":", 1)
        try:
            px = float(p_str.strip())
        except ValueError as exc:
            raise ValueError(f"Invalid price in --open item '{part}'.") from exc
        if px <= 0:
            raise ValueError(f"Price must be > 0 in --open item '{part}'.")
        out[s.strip().upper()] = px
    return out


def run_w3_scan(
    capital: float,
    top_k: int = 2,
    vol_target_ann: float = 0.12,
    as_of_dt: str | None = None,
    open_positions: dict[str, float] | None = None,
    allow_stale: bool = False,
    expected_dt: str | None = None,
    sync_warnings: list[str] | None = None,
) -> None:
    if capital <= 0:
        raise ValueError("--capital must be greater than 0.")
    open_positions = open_positions or {}
    if not DB_PATH.exists():
        raise RuntimeError(f"Missing {DB_PATH}. Run without --no-fetch to sync from the Data-Recorder API.")
    if not ETF_MASTER_PATH.exists():
        raise RuntimeError(f"Missing {ETF_MASTER_PATH}. Run without --no-fetch to download the NSE ETF master.")

    etf_age_d = (time.time() - ETF_MASTER_PATH.stat().st_mtime) / 86400.0
    etf_df = pd.read_csv(ETF_MASTER_PATH)
    etf_df.columns = [c.strip() for c in etf_df.columns]

    conn = sqlite3.connect(str(DB_PATH))
    renames = nse_symbols.load(conn)
    latest_dt = as_of_dt or conn.execute("SELECT MAX(dt) FROM eod_bhav").fetchone()[0]
    if not latest_dt:
        conn.close()
        raise RuntimeError("eod_bhav table is empty — run without --no-fetch to sync from the Data-Recorder API.")
    if as_of_dt is None and not allow_stale:
        expected_iso = expected_dt or _expected_nse_date().strftime("%Y-%m-%d")
        if latest_dt < expected_iso:
            conn.close()
            print(
                f"🛑 STALE DATA GUARD BLOCKED W3 SCAN: DB latest is {latest_dt}, expected {expected_iso}. "
                "The Data-Recorder API has not verified the latest session yet; run again later, or pass --allow-stale.",
                file=sys.stderr,
            )
            for w in sync_warnings or []:
                print(f"  - {w}", file=sys.stderr)
            raise SystemExit(2)

    dts = [
        r[0]
        for r in conn.execute(
            "SELECT DISTINCT dt FROM eod_bhav WHERE dt <= ? ORDER BY dt DESC LIMIT ?",
            (latest_dt, LOOKBACK_SESSIONS),
        ).fetchall()
    ]
    if not dts:
        conn.close()
        raise RuntimeError(f"No NSE Bhavcopy data found on or before {latest_dt}.")
    min_dt = min(dts)
    # ETF master names are today's; an ETF renamed since (NETFSILVER -> SILVERBEES) is found under every old name.
    etf_syms = nse_symbols.master_symbols(etf_df["Symbol"], ETF_MASTER_PATH, renames)
    etf_type_map = dict(zip(etf_syms, etf_df["ETF Underlying"].str.strip().str.upper()))
    etf_key_map = dict(zip(etf_syms, etf_df["Underlying Key"].str.strip()))
    valid_etfs = {s for s, t in etf_type_map.items() if t in ("EQUITY", "COMMODITY")}
    query_syms = sorted(valid_etfs | {old for old in renames if nse_symbols.canonical_one(old, "0000", renames) in valid_etfs})
    ph = ",".join("?" for _ in query_syms)
    df = pd.read_sql_query(
        f"""
        SELECT dt, symbol, series, open, high, low, close, turnover_lacs
        FROM eod_bhav
        WHERE series IN ('EQ', 'BE') AND dt >= ? AND dt <= ? AND close > 0 AND vol > 0 AND symbol IN ({ph})
        ORDER BY symbol, dt
        """,
        conn,
        params=[min_dt, latest_dt, *query_syms],
    )
    df["nse_symbol"] = df["symbol"]
    df["symbol"] = nse_symbols.canonical(df["symbol"], df["dt"], renames)
    df = df[df["symbol"].isin(valid_etfs)]
    df = df.sort_values(["symbol", "dt"], kind="stable").drop_duplicates(["symbol", "dt"], keep="last").reset_index(drop=True)
    has_ca_tbl = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='corp_actions'").fetchone()
    major_ca_set = (
        {(r[0], nse_symbols.canonical_one(r[1], r[0], renames)) for r in conn.execute("SELECT ex_dt, symbol FROM corp_actions WHERE is_major = 1 AND ex_dt >= ? AND ex_dt <= ?", (min_dt, latest_dt)).fetchall()}
        if has_ca_tbl else set()
    )
    conn.close()

    g = df.groupby("symbol", sort=False)
    prev_c = g["close"].shift(1)
    df["ret_1d"] = df["close"] / prev_c - 1.0
    df["ret_60d"] = df["close"] / g["close"].shift(60) - 1.0
    df["ca_flag"] = [(d, s) in major_ca_set for d, s in zip(df["dt"], df["symbol"])]
    df["split_flag"] = (
        df["ca_flag"]
        | ((df["open"] / prev_c - 1.0).abs() > 0.25)
        | ((df["close"] / prev_c - 1.0).abs() > 0.28)
    )
    df["split_last_20d"] = g["split_flag"].transform(lambda s: s.astype(int).rolling(20, min_periods=1).max() > 0)
    df["ema50"] = g["close"].transform(lambda s: s.ewm(span=50, adjust=False).mean())
    df["med_turn_20d"] = g["turnover_lacs"].transform(lambda s: s.rolling(20, min_periods=20).median())
    df["ann_vol"] = g["ret_1d"].transform(lambda s: s.rolling(20, min_periods=15).std()) * np.sqrt(250.0)

    today = df[(df["dt"] == latest_dt) & (df["series"] == "EQ")].copy()
    today["etf_type"] = today["symbol"].map(etf_type_map).fillna("")
    today["etf_key"] = today["symbol"].map(etf_key_map).fillna("")

    print("=" * 88)
    print(f"W3 ZERO-STT DOMESTIC ETF SCANNER (Vol-Target {vol_target_ann*100:.0f}% + EMA50 Exit) | Date: {latest_dt} | Cap: ₹{capital:,.0f}")
    if etf_age_d > 14.0:
        print(f"⚠️ WARN: Official NSE ETF Master ({ETF_MASTER_PATH.name}) is {etf_age_d:.0f} days old — run without --no-fetch to refresh!")
    for w in sync_warnings or []:
        print(f"⚠️ [SYNC] {w}")
    print("=" * 88)

    open_positions = {nse_symbols.canonical_one(k, latest_dt, renames): v for k, v in open_positions.items()}
    if open_positions:
        print("\n[OPEN ETF DAILY EMA50 HEALTH CHECK]")
        tidx = today.set_index("symbol")
        for sym, epx in open_positions.items():
            if sym not in tidx.index:
                print(f"  - {sym}: not found in today's Bhavcopy.")
                continue
            r = tidx.loc[sym]
            cls, e50 = float(r["close"]), float(r["ema50"])
            pnl = (cls / epx - 1.0) * 100.0
            status = "🚨 CLOSE < EMA50 -> EXIT T+1 09:30 AM" if cls < e50 else "HOLD ✅ (Above EMA50)"
            print(f"  - {sym}: Close={cls:.2f} (Entry {epx:.2f} = {pnl:+.2f}%) | EMA50={e50:.2f} -> {status}")

    cands = today[
        (~today["split_flag"])
        & (~today["split_last_20d"])
        & (today["med_turn_20d"] >= 500.0)
        & (today["close"] > today["ema50"])
        & (~today["symbol"].str.contains(INTL_PAT, regex=True))
    ].copy()

    if not cands.empty:
        cands = cands.sort_values("med_turn_20d", ascending=False).drop_duplicates(subset=["etf_key"], keep="first")
        cands = cands[(cands["ret_60d"] > 0.02) & (cands["ann_vol"] > 0.03)].copy()

    if cands.empty:
        print("\nNo domestic ETFs passed Trend + 60d Momentum (>+2%). Park 100% in LIQUIDBEES / LIQUIDCASE.")
        return

    cands["score"] = cands["ret_60d"] / cands["ann_vol"]
    top = cands.sort_values("score", ascending=False).head(top_k)

    base_wt = 0.96 / top_k
    rows = []
    tot_wt = 0.0
    for _, r in top.iterrows():
        cls = float(r["close"])
        av = float(r["ann_vol"])
        wt = min(base_wt, base_wt * (vol_target_ann / max(av, 0.06)))
        alloc = capital * wt
        qty = int(alloc / cls)
        tot_wt += wt
        rows.append(
            {
                "Symbol": r["nse_symbol"],  # today's NSE name, the one to order
                "Type": r["etf_type"],
                "Underlying": r["etf_key"][:22],
                "Close": round(cls, 2),
                "EMA50": round(float(r["ema50"]), 2),
                "Ret60d%": round(float(r["ret_60d"]) * 100, 1),
                "AnnVol%": round(av * 100, 1),
                "Score": round(float(r["score"]), 2),
                "Wt%": round(wt * 100, 1),
                "Alloc₹": round(qty * cls, 0),
                "Qty": qty,
            }
        )

    print(f"\nTop-{top_k} Monthly Target Allocation (Rebalance every 20 trading days at T+1 Open):")
    print(pd.DataFrame(rows).to_string(index=False))
    idle_pct = max(0.0, (1.0 - tot_wt) * 100.0)
    print(f"\nIdle Cash -> Park {idle_pct:.1f}% (≈ ₹{capital * idle_pct / 100.0:,.0f}) in LIQUIDBEES / LIQUIDCASE.")
    print("Daily Rule: If any held ETF closes < EMA50 -> exit next morning at 09:30 AM (T+1 Open).")


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--capital", type=float, default=150_000.0, help="Capital allocated to W3 ETF engine (e.g. 30% of ₹5L = ₹1.5L)")
    p.add_argument("--open", type=str, default=None, help="Open ETFs for daily EMA50 check, e.g. PHARMABEES:22.5,GOLDBEES:102")
    p.add_argument("--date", type=str, default=None, help="Optional YYYY-MM-DD historical scan date")
    p.add_argument("--allow-stale", action="store_true", help="Override Stale Data safety block")
    p.add_argument("--no-fetch", action="store_true", help="Skip the Data-Recorder API sync (offline DB inspection)")
    args = p.parse_args()
    sync_warns: list[str] = []
    expected_dt = None
    if not args.no_fetch:
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(DB_PATH))
        ensure_tables(conn)
        sync_warns, expected_dt = sync_from_api(conn)
        conn.close()
    run_w3_scan(
        capital=args.capital, as_of_dt=args.date, open_positions=_parse_open(args.open),
        allow_stale=args.allow_stale, expected_dt=expected_dt, sync_warnings=sync_warns,
    )


if __name__ == "__main__":
    main()
