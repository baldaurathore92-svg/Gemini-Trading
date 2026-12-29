#!/usr/bin/env python3
"""Production Standalone Scanner for Engine #2: W3 Zero-STT Domestic ETF Dual Momentum.

Strategy: Engine #2 (6.5-yr audit 2020-06..2026-12, ₹5L, real LiquidBees, before tax: 11.8%-15.7% CAGR over the
5 rebalance offsets, max DD -8.4% to -14.4%, corr 0.07 with Champion v3 | Shared-Pool with v3: 18.6% CAGR, DD -5.0%):
- Universe: Official NSE Equity & Gold/Silver Commodity ETFs (>= ₹5 Cr 20d Median Turnover).
  * Excludes International/FoF ETFs (MON100, MAFANG, HNGSNGBEES, MASPTOP50, MONQ50, MAHKTECH) & Debt/Liquid ETFs.
  * Deduplicated to #1 most liquid ETF per Underlying Key.
- Selection (Monthly Rebalance every ~20 trading days):
  * Trend Filter: Close > EMA50 and 60-Day Return > +2%
  * Rank by Risk-Adjusted Momentum: ret_60d / Ann_Vol_20d -> Top 2 ETFs
- Volatility Targeting (12% Annualized Vol Target):
  * Siloed mode (default): each slot max 48% (96% total)
  * Shared-Pool mode (--shared-pool): each slot max 25% (50% total), capped by --free-cash * 0.99,
    and automatically skips any ETF/metal already held in Champion v3 (--v3-open).
  * Remainder automatically stays safe in LIQUIDBEES / LIQUIDCASE!
- Daily Trend-Break Exit (Run daily or pass --open):
  * If any held ETF closes below EMA50 (and NOT on Corporate Action Ex-Date) -> Exit next morning at 09:30 AM.

Usage:
  python3 etf_w3_monthly_scanner.py --capital 150000
  python3 etf_w3_monthly_scanner.py --capital 500000 --shared-pool --free-cash 320000 --v3-open GOLDBEES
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

BASE_DIR = Path(__file__).resolve().parent
UPSTOX_DB_PATH = BASE_DIR / "data" / "trading_upstox.db"
LEGACY_DB_PATH = BASE_DIR / "data" / "trading.db"
DB_PATH = UPSTOX_DB_PATH if (UPSTOX_DB_PATH.exists() or not LEGACY_DB_PATH.exists()) else LEGACY_DB_PATH
ETF_MASTER_PATH = BASE_DIR / "data" / "eq_etfseclist.csv"
IST = timezone(timedelta(hours=5, minutes=30))
INTL_PAT = "MON100|MAFANG|HNGSNGBEES|MASPTOP50|MONQ50|MAHKTECH|EBBETF"
GAP_BLOCK_DAYS = 30
GAP_WARN_DAYS = 60


def _expected_nse_date(now_ist: datetime | None = None, holidays: set[str] | None = None) -> date:
    now = now_ist or datetime.now(IST)
    hols = holidays or set()
    d = now.date()
    if d.weekday() < 5 and now.hour < 16:
        d = d - timedelta(days=1)
    for _ in range(15):
        if d.weekday() < 5 and d.strftime("%Y-%m-%d") not in hols:
            return d
        d = d - timedelta(days=1)
    return d


def _parse_open(raw: str | None) -> dict[str, float | None]:
    out: dict[str, float | None] = {}
    if not raw:
        return out
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        if ":" not in part:
            out[part.upper()] = None
            continue
        s, p_str = part.split(":", 1)
        try:
            px = float(p_str.strip())
        except ValueError as exc:
            raise ValueError(f"Invalid price in --open item '{part}'.") from exc
        if px <= 0:
            raise ValueError(f"Price must be > 0 in --open item '{part}'.")
        out[s.strip().upper()] = px
    return out


def _parse_syms(raw: str | None) -> set[str]:
    if not raw:
        return set()
    return {p.split(":", 1)[0].strip().upper() for p in raw.split(",") if p.strip()}


def run_w3_scan(
    capital: float,
    top_k: int = 2,
    vol_target_ann: float = 0.12,
    as_of_dt: str | None = None,
    open_positions: dict[str, float | None] | None = None,
    allow_stale: bool = False,
    shared_pool: bool = False,
    free_cash: float | None = None,
    v3_open_syms: set[str] | None = None,
) -> None:
    if capital <= 0:
        raise ValueError("--capital must be greater than 0.")
    if free_cash is not None and free_cash < 0:
        raise ValueError("--free-cash must be >= 0.")
    open_positions = open_positions or {}
    v3_open_syms = v3_open_syms or set()
    if not DB_PATH.exists():
        raise RuntimeError(f"Missing {DB_PATH}. Run daily_scanner_vps.py first to sync NSE data.")
    if not ETF_MASTER_PATH.exists():
        raise RuntimeError(f"Missing {ETF_MASTER_PATH}. Run daily_scanner_vps.py first to sync NSE data.")

    etf_age_d = (time.time() - ETF_MASTER_PATH.stat().st_mtime) / 86400.0
    etf_df = pd.read_csv(ETF_MASTER_PATH)
    etf_df.columns = [c.strip() for c in etf_df.columns]
    etf_type_map = dict(zip(etf_df["Symbol"].str.strip(), etf_df["ETF Underlying"].str.strip().str.upper()))
    etf_key_map = dict(zip(etf_df["Symbol"].str.strip(), etf_df["Underlying Key"].str.strip()))
    valid_etfs = [s for s, t in etf_type_map.items() if t in ("EQUITY", "COMMODITY")]

    conn = sqlite3.connect(str(DB_PATH))
    has_hol_tbl = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='nse_holidays'").fetchone()
    holidays_map = (
        {r[0]: r[1] for r in conn.execute("SELECT dt, description FROM nse_holidays").fetchall()}
        if has_hol_tbl else {}
    )
    has_ns_tbl = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='nse_non_sessions'").fetchone()
    non_sessions_set = (
        {r[0] for r in conn.execute("SELECT dt FROM nse_non_sessions").fetchall()}
        if has_ns_tbl else set()
    )
    has_ren_tbl = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='symbol_renames'").fetchone()
    ren_map: dict[str, str] = (
        dict(conn.execute("SELECT old_sym, canonical_sym FROM symbol_renames").fetchall())
        if has_ren_tbl else {}
    )

    latest_dt = as_of_dt or conn.execute("SELECT MAX(dt) FROM eod_bhav").fetchone()[0]
    if not latest_dt:
        conn.close()
        raise RuntimeError("eod_bhav table is empty — run daily_scanner_vps.py first.")
    if as_of_dt is None and not allow_stale:
        now_ist = datetime.now(IST)
        today_iso = now_ist.date().strftime("%Y-%m-%d")
        if today_iso in holidays_map and latest_dt < today_iso:
            conn.close()
            print(f"🏖️ NSE TRADING HOLIDAY TODAY ({today_iso}: {holidays_map[today_iso]}) — Skipping W3 scan.")
            return
        expected_iso = _expected_nse_date(now_ist, set(holidays_map.keys())).strftime("%Y-%m-%d")
        if latest_dt < expected_iso:
            conn.close()
            print(
                f"🛑 STALE DATA GUARD BLOCKED W3 SCAN: DB latest is {latest_dt}, expected {expected_iso}. "
                "Run daily_scanner_vps.py first to sync today's NSE Bhavcopy, or pass --allow-stale.",
                file=sys.stderr,
            )
            raise SystemExit(2)

    # Missing-Day Gap Audit (last 60 calendar days; block live W3 orders on unexplained holes in last 30d)
    end_d = date.fromisoformat(latest_dt)
    start_iso = (end_d - timedelta(days=GAP_WARN_DAYS)).strftime("%Y-%m-%d")
    block_cut = (end_d - timedelta(days=GAP_BLOCK_DAYS)).strftime("%Y-%m-%d")
    eod_recent = {
        r[0]
        for r in conn.execute("SELECT DISTINCT dt FROM eod_bhav WHERE dt >= ? AND dt <= ?", (start_iso, latest_dt)).fetchall()
    }
    recent_gaps, older_gaps = [], []
    d_cur = end_d - timedelta(days=GAP_WARN_DAYS)
    while d_cur <= end_d:
        iso_c = d_cur.strftime("%Y-%m-%d")
        if d_cur.weekday() < 5 and iso_c not in eod_recent and iso_c not in holidays_map and iso_c not in non_sessions_set:
            (recent_gaps if iso_c >= block_cut else older_gaps).append(iso_c)
        d_cur += timedelta(days=1)
    gap_warnings: list[str] = []
    if recent_gaps:
        if as_of_dt is None and not allow_stale:
            conn.close()
            print(
                f"🛑 MISSING-DAY GAP GUARD BLOCKED W3 SCAN: Unexplained missing weekday(s) in last {GAP_BLOCK_DAYS}d: "
                f"{', '.join(recent_gaps)}. Run daily_scanner_vps.py to backfill missing Bhavcopy (or pass --allow-stale).",
                file=sys.stderr,
            )
            raise SystemExit(2)
        gap_warnings.append(f"MISSING CASH DAY GAP (last {GAP_BLOCK_DAYS}d): {', '.join(recent_gaps)}")
    if older_gaps:
        gap_warnings.append(f"OLDER MISSING CASH DAY GAP ({GAP_BLOCK_DAYS+1}-{GAP_WARN_DAYS}d): {', '.join(older_gaps)}")

    # Canonicalize user inputs & include all historical ETF aliases (e.g. SETFGOLD->SBIGOLD, HDFCMFGETF->HDFCGOLD)
    open_positions = {ren_map.get(k, k): v for k, v in open_positions.items()}
    v3_open_syms = {ren_map.get(s, s) for s in v3_open_syms}
    target_canon = set(valid_etfs) | set(open_positions.keys())
    old_aliases = {osym for osym, csym in ren_map.items() if csym in target_canon}
    query_syms = sorted(target_canon | old_aliases)

    dts = [
        r[0]
        for r in conn.execute(
            "SELECT DISTINCT dt FROM eod_bhav WHERE dt <= ? ORDER BY dt DESC LIMIT ?",
            (latest_dt, 400),  # 400 sessions: EMA50 identical to backtest_champion_v2_u5.py
        ).fetchall()
    ]
    if not dts:
        conn.close()
        raise RuntimeError(f"No NSE Bhavcopy data found on or before {latest_dt}.")
    min_dt = min(dts)
    ph = ",".join("?" for _ in query_syms)
    df = pd.read_sql_query(
        f"""
        SELECT dt, symbol, series, open, high, low, close, turnover_lacs
        FROM eod_bhav
        WHERE series IN ('EQ', 'BE') AND dt >= ? AND dt <= ? AND close > 0 AND vol > 0 AND symbol IN ({ph})
        ORDER BY dt, symbol
        """,
        conn,
        params=[min_dt, latest_dt, *query_syms],
    )
    if ren_map and not df.empty:
        df["symbol"] = df["symbol"].map(lambda s: ren_map.get(s, s))
    df = (
        df.sort_values(["symbol", "dt", "series"], ascending=[True, True, False])
        .drop_duplicates(["symbol", "dt"], keep="first")
        .reset_index(drop=True)
    )

    has_ca_tbl = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='corp_actions'").fetchone()
    major_ca_map: dict[tuple[str, str], str] = {}
    upcoming_ca_map: dict[str, list[tuple[str, str]]] = {}
    if has_ca_tbl:
        up_end = (date.fromisoformat(latest_dt) + timedelta(days=7)).strftime("%Y-%m-%d")
        for ex_dt, csym, csubj in conn.execute(
            "SELECT ex_dt, symbol, subject FROM corp_actions WHERE is_major = 1 AND ex_dt >= ? AND ex_dt <= ?",
            (min_dt, up_end),
        ).fetchall():
            csym_c = ren_map.get(csym, csym) if ren_map else csym
            if ex_dt <= latest_dt:
                major_ca_map[(ex_dt, csym_c)] = csubj
            else:
                upcoming_ca_map.setdefault(csym_c, []).append((ex_dt, csubj))
    conn.close()

    g = df.groupby("symbol", sort=False)
    prev_c = g["close"].shift(1)
    df["ret_1d"] = df["close"] / prev_c - 1.0
    df["ret_60d"] = df["close"] / g["close"].shift(60) - 1.0
    df["ca_subject"] = [major_ca_map.get((d, s), "") for d, s in zip(df["dt"], df["symbol"])]
    df["ca_flag"] = df["ca_subject"] != ""
    df["split_flag"] = (
        df["ca_flag"]
        | ((df["open"] / prev_c - 1.0).abs() > 0.25)
        | ((df["close"] / prev_c - 1.0).abs() > 0.28)
    )
    df["split_last_20d"] = g["split_flag"].transform(lambda s: s.astype(int).rolling(20, min_periods=1).max() > 0)
    df["ema50"] = g["close"].transform(lambda s: s.ewm(span=50, adjust=False).mean())
    df["med_turn_20d"] = g["turnover_lacs"].transform(lambda s: s.rolling(20, min_periods=20).median())
    df["ann_vol"] = g["ret_1d"].transform(lambda s: s.rolling(20, min_periods=15).std()) * np.sqrt(250.0)

    today_all = df[df["dt"] == latest_dt].copy()
    today = today_all[(today_all["series"] == "EQ") & (today_all["symbol"].isin(valid_etfs))].copy()
    today["etf_type"] = today["symbol"].map(etf_type_map).fillna("")
    today["etf_key"] = today["symbol"].map(etf_key_map).fillna("")

    avail_cash = float(free_cash) if free_cash is not None else float(capital)
    max_tot_wt = 0.50 if shared_pool else 0.96
    mode_lbl = "SHARED-POOL (Max 50% Sweep)" if shared_pool else "SILOED (Max 96%)"

    print("=" * 88)
    print(f"W3 ZERO-STT DOMESTIC ETF SCANNER [{mode_lbl} | Vol-Target {vol_target_ann*100:.0f}% + EMA50]")
    print(f"Date: {latest_dt} | DB: {DB_PATH.name} | Renames: {len(ren_map)} | Cap: ₹{capital:,.0f} | Free Cash: ₹{avail_cash:,.0f}")
    if etf_age_d > 14.0:
        print(f"⚠️ WARN: Official NSE ETF Master ({ETF_MASTER_PATH.name}) is {etf_age_d:.0f} days old — run daily_scanner_vps.py to refresh!")
    for gw in gap_warnings:
        print(f"⚠️ [DATA GAP WARN]: {gw}")
    print("=" * 88)

    if open_positions:
        print("\n[OPEN ETF DAILY EMA50 HEALTH CHECK]")
        tidx = today_all.set_index("symbol")
        for sym, epx in open_positions.items():
            if sym not in tidx.index:
                print(f"  - {sym}: not found in today's Bhavcopy.")
                continue
            r = tidx.loc[sym]
            cls, e50 = float(r["close"]), float(r["ema50"])
            alerts = []
            if str(r["series"]) == "BE":
                alerts.append("⚠️ MOVED TO BE SERIES")
            if bool(r["ca_flag"]):
                alerts.append(f"ℹ️ EX-DATE TODAY: {r['ca_subject']} (do NOT false-exit on unadjusted drop!)")
            if sym in upcoming_ca_map:
                nxt_dt, nxt_sub = upcoming_ca_map[sym][0]
                alerts.append(f"📅 UPCOMING CA {nxt_dt}: {nxt_sub}")
            if cls < e50 and not bool(r["ca_flag"]):
                alerts.append("🚨 CLOSE < EMA50 -> EXIT T+1 09:30 AM")
            status = " | ".join(alerts) if alerts else "HOLD ✅ (Above EMA50)"
            pnl_txt = f" (Entry {epx:.2f} = {(cls / epx - 1.0) * 100.0:+.2f}%)" if epx is not None else ""
            print(f"  - {sym}: Close={cls:.2f}{pnl_txt} | EMA50={e50:.2f} -> {status}")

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

    # Exclude symbols or same underlying metal already held in Champion v3 (Shared-Pool overlap guard)
    v3_keys = {etf_key_map.get(s, "") for s in v3_open_syms if etf_key_map.get(s, "")}
    base_wt = max_tot_wt / top_k
    min_order = min(8_000.0, capital * 0.08)
    rows = []
    tot_alloc = 0.0
    rem_cash = avail_cash
    for _, r in top.iterrows():
        sym = str(r["symbol"])
        ekey = str(r["etf_key"])
        if sym in v3_open_syms or (ekey and ekey in v3_keys):
            print(f"  [V3 OVERLAP GUARD] Skipped {sym} ({ekey}) — already held in Champion v3!")
            continue
        cls = float(r["close"])
        av = float(r["ann_vol"])
        wt = min(base_wt, base_wt * (vol_target_ann / max(av, 0.06)))
        target_alloc = capital * wt
        alloc_cap = min(target_alloc, rem_cash * 0.99)
        qty = int(alloc_cap / cls)
        pos_val = qty * cls
        if qty <= 0 or pos_val < min_order:
            print(f"  [SKIP CASH/SIZE] {sym} (Alloc ₹{pos_val:,.0f} < min ₹{min_order:,.0f} | Free Cash ₹{rem_cash:,.0f})")
            continue
        note = "Cash-Capped" if (rem_cash * 0.99) < target_alloc else "OK"
        if sym in upcoming_ca_map:
            nxt_dt, nxt_sub = upcoming_ca_map[sym][0]
            note += f" | ⚠️ CA {nxt_dt}"
        rem_cash = max(0.0, rem_cash - pos_val)
        tot_alloc += pos_val
        rows.append(
            {
                "Symbol": sym,
                "Type": r["etf_type"],
                "Underlying": ekey[:22],
                "Close": round(cls, 2),
                "EMA50": round(float(r["ema50"]), 2),
                "Ret60d%": round(float(r["ret_60d"]) * 100, 1),
                "AnnVol%": round(av * 100, 1),
                "Score": round(float(r["score"]), 2),
                "Wt%": round((pos_val / capital) * 100.0, 1),
                "Alloc₹": round(pos_val, 0),
                "Qty": qty,
                "Note": note,
            }
        )

    if not rows:
        print("\nNo W3 ETF orders executable after Overlap / Free-Cash guards. Keep cash in LIQUIDBEES / LIQUIDCASE.")
        return

    print(f"\nTop-{top_k} Monthly Target Allocation (Rebalance every 20 trading days at T+1 Open):")
    print(pd.DataFrame(rows).to_string(index=False))
    print(f"\nRemaining Idle Cash -> Park ₹{rem_cash:,.0f} ({rem_cash / capital * 100.0:.1f}% of Cap) in LIQUIDBEES / LIQUIDCASE.")
    print("Daily Rule: If any held ETF closes < EMA50 (non-CA day) -> exit next morning at 09:30 AM (T+1 Open).")


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--capital", type=float, default=150_000.0, help="Total capital (use full account capital with --shared-pool)")
    p.add_argument("--free-cash", type=float, default=None, help="Available free cash in INR (caps W3 allocation to free_cash * 0.99)")
    p.add_argument("--shared-pool", action="store_true", help="Shared-Pool mode (max 50% W3 idle-cash sweep = 25% per slot)")
    p.add_argument("--v3-open", type=str, default=None, help="Symbols held in Champion v3 to prevent duplicate ETF/metal overlap, e.g. GOLDBEES")
    p.add_argument("--open", type=str, default=None, help="Open W3 ETFs for daily EMA50 check, e.g. PHARMABEES:22.5,GOLDBEES:102 (or plain PHARMABEES)")
    p.add_argument("--date", type=str, default=None, help="Optional YYYY-MM-DD historical scan date")
    p.add_argument("--allow-stale", action="store_true", help="Override Stale Data safety block")
    args = p.parse_args()
    run_w3_scan(
        capital=args.capital,
        as_of_dt=args.date,
        open_positions=_parse_open(args.open),
        allow_stale=args.allow_stale,
        shared_pool=args.shared_pool,
        free_cash=args.free_cash,
        v3_open_syms=_parse_syms(args.v3_open),
    )


if __name__ == "__main__":
    main()
