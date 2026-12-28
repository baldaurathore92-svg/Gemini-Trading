#!/usr/bin/env python3
"""Production Daily EOD Scanner for Small VPS (NSE Cash Delivery — Zero F&O Trading).

Strategy: Champion v2 (U5 — 100% Holiday-Clean 909-Day Strict-Partial Audit: PF 3.48 / DD -3.74%)
- Universe: Pure Non-F&O Cash Midcaps (>=₹25 Cr, ATR 1.5-5.5%, Deliv% >= 38%) + #1 Gold/Silver ETF (0% STT).
- Automatically downloads today's NSE Cash Bhavcopy + F&O Bhavcopy (with DATE1 / TradDt holiday-duplicate guards).
- Computes Market Breadth Regime (GREEN / YELLOW / RED) + Intra-day & Open-Position 30d Correlation Guard (<=0.55).
- Outputs exact ready-to-place orders for tomorrow:
  * Symbol, Type (NON_FO_STOCK / GOLD_SILVER_ETF)
  * ATR-Risk-Parity Qty (default 1.6% risk / 28% max cap; pass --conservative for 1.1% / 25%)
  * Entry: 09:16-09:18 AM Marketable Limit Buy (<= MaxBuy +2.5%)
  * Strat SL (15:20 Close): Entry - 1.5 * ATR14 | Broker Hard SL-Limit: Entry - 2.0 * ATR14
  * Book 50% & Hard BE Lock: Entry + 2.2 * ATR14 (book 50% qty & move Broker HARD SL to Entry + 0.6%)
  * Target Limit (remaining 50%): Entry + 5.5 * ATR14 | Max Hold: 50 Trading Days

Usage on VPS (cron at 18:30 IST Mon-Fri):
  python3 daily_scanner_vps.py --capital 100000
  python3 daily_scanner_vps.py --capital 100000 --conservative   # ultra-safe 1.1% risk mode
  python3 daily_scanner_vps.py --capital 50000 --no-fetch        # scan local SQLite only
"""

from __future__ import annotations

import argparse
import csv
import io
import sqlite3
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import requests

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "data" / "trading.db"
ETF_MASTER_PATH = BASE_DIR / "data" / "eq_etfseclist.csv"

CASH_URL = "https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_{ddmmyyyy}.csv"
FO_URL = "https://nsearchives.nseindia.com/content/fo/BhavCopy_NSE_FO_0_0_0_{yyyymmdd}_F_0000.csv.zip"
ETF_URL = "https://nsearchives.nseindia.com/content/equities/eq_etfseclist.csv"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Referer": "https://www.nseindia.com/",
}


def _f(v: str) -> float | None:
    v = (v or "").strip()
    if not v or v == "-":
        return None
    try:
        return float(v)
    except ValueError:
        return None


def _i(v: str) -> int | None:
    v = (v or "").strip()
    if not v or v == "-":
        return None
    try:
        return int(float(v))
    except ValueError:
        return None


def ensure_tables(conn: sqlite3.Connection) -> None:
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS eod_bhav (
            dt TEXT NOT NULL, symbol TEXT NOT NULL, series TEXT NOT NULL,
            prev_close REAL, open REAL, high REAL, low REAL, close REAL, vwap REAL,
            vol INTEGER, turnover_lacs REAL, trades INTEGER, deliv_qty INTEGER, deliv_pct REAL,
            PRIMARY KEY (dt, symbol)
        );
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS fo_fut (
            dt TEXT NOT NULL, symbol TEXT NOT NULL, inst_type TEXT NOT NULL,
            near_expiry TEXT NOT NULL, dte INTEGER NOT NULL, near_close REAL, spot_close REAL,
            basis_pct REAL, near_oi INTEGER, near_oi_chg INTEGER, total_oi INTEGER,
            total_oi_chg INTEGER, rollover_pct REAL,
            PRIMARY KEY (dt, symbol)
        );
        """
    )
    conn.commit()


def sync_recent_days(conn: sqlite3.Connection, lookback_days: int = 7) -> None:
    """Fetch missing NSE Cash & F&O Bhavcopy days into SQLite.

    On a fresh VPS (DB has < 70 days), automatically bootstraps ~110 calendar days
    of Cash Bhavcopy so EMA50/ATR14/20d rolling stats work out-of-the-box.
    """
    from concurrent.futures import ThreadPoolExecutor

    existing_cash = {r[0] for r in conn.execute("SELECT DISTINCT dt FROM eod_bhav").fetchall()}
    existing_fo = {r[0] for r in conn.execute("SELECT DISTINCT dt FROM fo_fut").fetchall()}

    cash_lookback = 190 if len(existing_cash) < 120 else lookback_days
    if cash_lookback > lookback_days:
        print(f"[BOOTSTRAP] Fresh DB ({len(existing_cash)} days) — fetching last {cash_lookback} calendar days of NSE Cash Bhavcopy...")

    today = date.today()
    cash_dates = [
        today - timedelta(days=o)
        for o in range(cash_lookback, -1, -1)
        if (today - timedelta(days=o)).weekday() < 5
        and (today - timedelta(days=o)).strftime("%Y-%m-%d") not in existing_cash
    ]
    fo_dates = [
        today - timedelta(days=o)
        for o in range(lookback_days, -1, -1)
        if (today - timedelta(days=o)).weekday() < 5
        and (today - timedelta(days=o)).strftime("%Y-%m-%d") not in existing_fo
    ]

    def _fetch_cash(d: date) -> tuple[str, list[tuple]]:
        iso = d.strftime("%Y-%m-%d")
        url = CASH_URL.format(ddmmyyyy=d.strftime("%d%m%Y"))
        try:
            r = requests.get(url, headers=HEADERS, timeout=12)
            if r.status_code != 200 or "SYMBOL" not in r.text[:200]:
                return iso, []
            rows = []
            for raw in csv.DictReader(io.StringIO(r.text)):
                row = {k.strip(): (v.strip() if v else "") for k, v in raw.items() if k}
                d1 = row.get("DATE1", "").strip()
                if d1:
                    try:
                        if datetime.strptime(d1, "%d-%b-%Y").date() != d:
                            return iso, []  # NSE holiday duplicate file -> ignore!
                    except ValueError:
                        if d1.upper() != d.strftime("%d-%b-%Y").upper():
                            return iso, []
                if row.get("SERIES") not in ("EQ", "BE"):
                    continue
                rows.append(
                    (
                        iso, row["SYMBOL"], row["SERIES"],
                        _f(row.get("PREV_CLOSE")), _f(row.get("OPEN_PRICE")),
                        _f(row.get("HIGH_PRICE")), _f(row.get("LOW_PRICE")),
                        _f(row.get("CLOSE_PRICE")), _f(row.get("AVG_PRICE")),
                        _i(row.get("TTL_TRD_QNTY")), _f(row.get("TURNOVER_LACS")),
                        _i(row.get("NO_OF_TRADES")), _i(row.get("DELIV_QTY")),
                        _f(row.get("DELIV_PER")),
                    )
                )
            return iso, rows
        except requests.RequestException:
            return iso, []

    if cash_dates:
        with ThreadPoolExecutor(max_workers=8) as ex:
            for iso, rows in ex.map(_fetch_cash, cash_dates):
                if rows:
                    conn.executemany(
                        "INSERT OR REPLACE INTO eod_bhav VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        rows,
                    )
                    print(f"[SYNC] Cash Bhavcopy {iso}: {len(rows)} rows")
        conn.commit()

    # F&O Bhavcopy (ONLY needed for latest days to exclude active F&O stocks accurately!)
    for d in fo_dates:
        iso = d.strftime("%Y-%m-%d")
        url = FO_URL.format(yyyymmdd=d.strftime("%Y%m%d"))
        try:
            r = requests.get(url, headers=HEADERS, timeout=15)
            if r.status_code == 200 and len(r.content) > 500:
                zf = zipfile.ZipFile(io.BytesIO(r.content))
                grouped: dict[str, list[tuple]] = {}
                holiday_mismatch = False
                with zf.open(zf.namelist()[0]) as f:
                    for row in csv.DictReader(io.TextIOWrapper(f, encoding="utf-8", errors="ignore")):
                        td = (row.get("TradDt") or "").strip()[:10]
                        if td and td != iso:
                            holiday_mismatch = True
                            break
                        itp = (row.get("FinInstrmTp") or "").strip()
                        if itp not in ("STF", "IDF"):
                            continue
                        sym = (row.get("TckrSymb") or "").strip()
                        exp = (row.get("XpryDt") or "").strip()[:10]
                        grouped.setdefault(sym, []).append(
                            (exp, itp, _f(row.get("ClsPric")) or 0.0, _f(row.get("UndrlygPric")) or 0.0,
                             _i(row.get("OpnIntrst")) or 0, _i(row.get("ChngInOpnIntrst")) or 0)
                        )
                if holiday_mismatch:
                    continue
                out = []
                dt_obj = datetime.strptime(iso, "%Y-%m-%d")
                for sym, legs in grouped.items():
                    legs.sort(key=lambda x: x[0])
                    exp, itp, nc, sc, noi, noic = legs[0]
                    dte = (datetime.strptime(exp, "%Y-%m-%d") - dt_obj).days
                    toi = sum(x[4] for x in legs)
                    toic = sum(x[5] for x in legs)
                    roll = (sum(x[4] for x in legs[1:]) / toi * 100.0) if toi > 0 else 0.0
                    basis = ((nc - sc) / sc * 100.0) if sc > 0 else 0.0
                    out.append((iso, sym, itp, exp, dte, nc, sc, round(basis, 4), noi, noic, toi, toic, round(roll, 2)))
                if out:
                    conn.executemany(
                        "INSERT OR REPLACE INTO fo_fut VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        out,
                    )
                    conn.commit()
                    print(f"[SYNC] F&O Exclusion List {iso}: {len(out)} symbols")
        except Exception:
            pass

    if not ETF_MASTER_PATH.exists():
        try:
            r = requests.get(ETF_URL, headers=HEADERS, timeout=15)
            if r.status_code == 200 and "Symbol" in r.text[:200]:
                ETF_MASTER_PATH.parent.mkdir(parents=True, exist_ok=True)
                ETF_MASTER_PATH.write_bytes(r.content)
        except requests.RequestException:
            pass


def run_daily_scan(
    capital: float,
    risk_pct: float = 0.016,
    max_pos_pct: float = 0.28,
    as_of_dt: str | None = None,
    half_risk: bool = False,
    open_positions: dict[str, float] | None = None,
) -> None:
    open_positions = open_positions or {}
    eff_risk = risk_pct * (0.5 if half_risk else 1.0)
    eff_max_pos = max_pos_pct * (0.5 if half_risk else 1.0)

    conn = sqlite3.connect(str(DB_PATH))
    # Load last ~200 trading days for exact EMA50 convergence, ATR14, 120d High, and 30d correlation
    latest_dt = as_of_dt or conn.execute("SELECT MAX(dt) FROM eod_bhav").fetchone()[0]
    dts = [
        r[0]
        for r in conn.execute(
            "SELECT DISTINCT dt FROM eod_bhav WHERE dt <= ? ORDER BY dt DESC LIMIT 200",
            (latest_dt,),
        ).fetchall()
    ]
    min_dt = min(dts)

    df = pd.read_sql_query(
        """
        SELECT dt, symbol, series, open, high, low, close, vwap,
               vol, turnover_lacs, trades, deliv_pct
        FROM eod_bhav
        WHERE series = 'EQ' AND dt >= ? AND dt <= ? AND close > 0 AND vol > 0 AND trades > 0
        ORDER BY symbol, dt
        """,
        conn,
        params=(min_dt, latest_dt),
    )

    # Check if any open position shifted to BE (T2T surveillance) series today
    be_open_map: dict[str, tuple[float, float]] = {}
    if open_positions:
        ph = ",".join("?" for _ in open_positions)
        for s_be, c_be, vw_be in conn.execute(
            f"SELECT symbol, close, vwap FROM eod_bhav WHERE dt = ? AND series = 'BE' AND symbol IN ({ph})",
            [latest_dt, *open_positions.keys()],
        ).fetchall():
            be_open_map[s_be] = (float(c_be or 0.0), float(vw_be or 0.0))

    # Latest available F&O stock list (on or just before latest_dt)
    fo_dt_row = conn.execute("SELECT MAX(dt) FROM fo_fut WHERE dt <= ?", (latest_dt,)).fetchone()
    fo_dt = fo_dt_row[0] if fo_dt_row and fo_dt_row[0] else None
    if not fo_dt:
        conn.close()
        raise RuntimeError("F&O Bhavcopy table (fo_fut) is empty — cannot safely exclude F&O stocks. Run without --no-fetch.")
    fo_syms = {
        r[0]
        for r in conn.execute(
            "SELECT DISTINCT symbol FROM fo_fut WHERE dt = ? AND inst_type = 'STF'",
            (fo_dt,),
        ).fetchall()
    }
    conn.close()

    # Load Official NSE ETF Master
    if not ETF_MASTER_PATH.exists():
        raise RuntimeError(f"Missing official NSE ETF master file: {ETF_MASTER_PATH}. Run without --no-fetch to download it.")
    etf_df = pd.read_csv(ETF_MASTER_PATH)
    etf_df.columns = [c.strip() for c in etf_df.columns]
    etf_type_map = dict(zip(etf_df["Symbol"].str.strip(), etf_df["ETF Underlying"].str.strip().str.upper()))
    etf_key_map = dict(zip(etf_df["Symbol"].str.strip(), etf_df["Underlying Key"].str.strip()))

    df["deliv_pct"] = df["deliv_pct"].fillna(0.0)
    df["deliv_val_lacs"] = df["turnover_lacs"] * (df["deliv_pct"] / 100.0)
    df["avg_trdsz"] = df["vol"] / df["trades"]

    g = df.groupby("symbol", sort=False)
    prev_c = g["close"].shift(1)
    df["ret_1d"] = df["close"] / prev_c - 1.0
    df["split_flag"] = ((df["open"] / prev_c - 1.0).abs() > 0.25) | ((df["close"] / prev_c - 1.0).abs() > 0.28)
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
    df["ret_5d"] = df["close"] / g["close"].shift(5) - 1.0
    df["dist_ema20"] = df["close"] / df["ema20"] - 1.0
    df["high_120d"] = g["high"].transform(lambda s: s.rolling(120, min_periods=40).max())
    df["dist_hi120"] = df["close"] / df["high_120d"] - 1.0
    df["deliv_ratio"] = df["deliv_val_lacs"] / df["avg_deliv_20d"]
    df["trdsz_ratio"] = df["avg_trdsz"] / df["avg_trdsz_20d"]
    rng = (df["high"] - df["low"]).replace(0, np.nan)
    df["close_pos"] = (df["close"] - df["low"]) / rng
    df["upper_wick"] = (df["high"] - np.maximum(df["open"], df["close"])) / rng

    today = df[df["dt"] == latest_dt].copy()
    liq_mkt = today[(today["med_turn_20d"] >= 2000.0) & (~today["split_flag"])]
    b20 = float((liq_mkt["close"] > liq_mkt["ema20"]).mean())
    b50 = float((liq_mkt["close"] > liq_mkt["ema50"]).mean())
    regime = "GREEN" if b20 >= 0.50 else ("YELLOW" if b20 >= 0.35 else "RED")
    gate_open = (regime == "GREEN") and (b50 >= 0.45)

    lines: list[str] = []
    lines.append("=" * 88)
    mode_lbl = f" | Risk {eff_risk*100:.2f}%"
    if half_risk:
        mode_lbl += " (HALF-RISK)"
    lines.append(f"NSE DAILY CASH SCANNER — Champion v2 (U5: PF 3.48 / DD -3.74%) | Date: {latest_dt} | Cap: ₹{capital:,.0f}{mode_lbl}")
    lines.append(
        f"Breadth -> EMA20: {b20*100:.1f}% | EMA50: {b50*100:.1f}% | Regime: {regime} | "
        f"Gate: {'OPEN ✅' if gate_open else 'CLOSED 🛑 (Keep Cash in LiquidBees)'}"
    )
    if b20 < 0.35:
        lines.append("⚠️ MARKET-CRASH SHIELD ACTIVE (Breadth20 < 35%): Exit any OPEN positions currently below Entry next morning at 09:30 AM (T+1)!")
    lines.append(f"F&O Excluded Symbols: {len(fo_syms)} (as of {fo_dt})")
    lines.append("=" * 88)

    # --- Monitor currently open positions for Institutional Delivery Dump & Crash Shield ---
    if open_positions:
        lines.append("\n[OPEN POSITION HEALTH CHECK]")
        today_idx = today.set_index("symbol")
        for osym, oentry in open_positions.items():
            if osym not in today_idx.index:
                if osym in be_open_map:
                    c_be, _ = be_open_map[osym]
                    pnl_be = (c_be / oentry - 1.0) * 100.0 if c_be > 0 else 0.0
                    lines.append(f"  - {osym}: Close={c_be:.2f} ({pnl_be:+.2f}%) -> ⚠️ MOVED TO BE (T2T) SURVEILLANCE SERIES — review exit!")
                else:
                    lines.append(f"  - {osym}: not found in today's Bhavcopy (check symbol / trading halt).")
                continue
            r = today_idx.loc[osym]
            cls = float(r["close"])
            pnl_pct = (cls / oentry - 1.0) * 100.0
            r1 = float(r["ret_1d"]) * 100.0 if pd.notna(r["ret_1d"]) else 0.0
            dx = float(r["deliv_ratio"]) if pd.notna(r["deliv_ratio"]) else 0.0
            vw = float(r["vwap"]) if pd.notna(r["vwap"]) else cls
            alerts = []
            if b20 < 0.35 and cls < oentry:
                alerts.append("🚨 MARKET-CRASH SHIELD -> EXIT T+1 09:30")
            if cls < oentry and r1 <= -2.0 and dx >= 1.5 and cls < vw:
                alerts.append("🚨 INST. DELIVERY DUMP -> EXIT T+1 09:30")
            elif (cls / oentry - 1.0) >= 0.015 and r1 <= -1.5 and dx >= 1.5 and cls < vw:
                alerts.append("🚨 PROFIT DELIVERY DUMP (P2) -> EXIT T+1 09:30")
            status = " | ".join(alerts) if alerts else "HOLD ✅"
            lines.append(f"  - {osym}: Close={cls:.2f} (vs Entry {oentry:.2f} = {pnl_pct:+.2f}%) | 1d={r1:+.1f}% | DelivX={dx:.2f}x -> {status}")

    today["etf_type"] = today["symbol"].map(etf_type_map).fillna("STOCK")
    today["etf_key"] = today["symbol"].map(etf_key_map).fillna("")
    today["is_fo"] = today["symbol"].isin(fo_syms)

    # Guard against unlisted Liquid/Gilt ETFs
    liq_mask = today["symbol"].str.contains("LIQUID|GILT|SDL|BHARATBOND|EBBETF|GSEC", regex=True)
    today.loc[liq_mask & (today["etf_type"] == "STOCK"), "etf_type"] = "DEBT"

    base = today[
        (~today["split_flag"])
        & (~today["split_last_20d"])
        & (today["atr14"].notna())
        & (today["atr_pct"] <= 0.055)  # U5: Unlocks fast >=₹25Cr midcaps (auto-sized by Risk-Parity)
        & (today["close"] > today["ema50"])
        & (today["ema20"] > today["ema50"])
        & (today["dist_ema20"] >= -0.025)
        & (today["dist_ema20"] <= 0.020)
        & (today["ret_5d"] <= 0.01)
        & (today["close"] >= today["vwap"])
        & (today["close_pos"] >= 0.55)
        & (today["upper_wick"] <= 0.30)  # Rejects heavy upper-wick overhead supply
        & (today["deliv_pct"] >= 38.0)   # U5: Stable plateau (35-45%), captures institutional accumulation
        & (today["deliv_ratio"] >= 1.50)
        & (today["deliv_ratio"] <= 4.00)  # Block-Deal / Climax Cap
        & (today["trdsz_ratio"] >= 1.25)
        & (today["dist_hi120"] >= -0.20)  # B5: Avoid deep overhead supply (>20% below 6M high)
    ].copy()

    # 1. Pure Non-F&O Cash Midcaps
    stks = base[
        (base["etf_type"] == "STOCK")
        & (~base["is_fo"])
        & (base["med_turn_20d"] >= 2500.0)
        & (base["close"] >= 50.0)
        & (base["atr_pct"] >= 0.015)   # U5: Unlocks low-vol compounders (1.5-2.0% ATR)
    ].copy()
    stks["type"] = "NON_FO_STOCK"

    # 2. Gold/Silver Commodity ETFs (deduplicated: #1 most liquid per GOLD / SILVER, 0.00% STT)
    etfs = base[
        (base["etf_type"] == "COMMODITY")
        & (base["med_turn_20d"] >= 500.0)
        & (base["atr_pct"] >= 0.007)
    ].copy()
    if not etfs.empty:
        etfs = etfs.sort_values("med_turn_20d", ascending=False).drop_duplicates(subset=["etf_key"], keep="first")
        etfs["type"] = "GOLD_SILVER_ETF"

    cands = pd.concat([stks, etfs]) if not etfs.empty else stks
    # Exclude already-held symbols
    if open_positions and not cands.empty:
        cands = cands[~cands["symbol"].isin(open_positions.keys())].copy()

    if cands.empty or not gate_open:
        if not gate_open and not cands.empty:
            lines.append(f"\n({len(cands)} stock(s) matched pattern, but Entry Gate is CLOSED 🛑 due to weak Breadth — SKIP!)")
        else:
            lines.append("\nNo candidates qualified today. Keep idle capital in LIQUIDBEES / LIQUIDCASE.")
        report = "\n".join(lines)
        print(report)
        _send_telegram_if_configured(report)
        return

    # Score & sequentially pick up to 2 candidates with 30-day Pairwise Correlation Guard
    # (checks against BOTH open_positions AND already-picked today's Candidate #1!)
    cands["score"] = cands["deliv_ratio"] * cands["trdsz_ratio"]
    cands = cands.sort_values("score", ascending=False)

    recent_dts = sorted(df["dt"].unique())[-31:]
    sub_syms = set(cands["symbol"]) | set(open_positions.keys())
    piv = (
        df[df["dt"].isin(recent_dts) & df["symbol"].isin(sub_syms)]
        .pivot(index="dt", columns="symbol", values="close")
        .pct_change(fill_method=None)
    )

    picked_rows = []
    active_syms = list(open_positions.keys())
    for _, r in cands.iterrows():
        if len(picked_rows) >= 2:
            break
        sym = str(r["symbol"])
        blocked_by = None
        if sym in piv.columns:
            for osym in active_syms:
                if osym in piv.columns:
                    cv = piv[sym].corr(piv[osym])
                    if pd.notna(cv) and cv > 0.55:
                        blocked_by = (osym, float(cv))
                        break
        if blocked_by:
            lines.append(f"  [CORR GUARD] Skipped {sym} (30d corr={blocked_by[1]:.2f} > 0.55 with {blocked_by[0]})")
            continue
        picked_rows.append(r)
        active_syms.append(sym)

    if not picked_rows:
        lines.append("\nAll matching candidates were blocked by the 30-day Correlation Guard (>0.55). Keep idle cash in LiquidBees.")
        report = "\n".join(lines)
        print(report)
        _send_telegram_if_configured(report)
        return

    out_rows = []
    for r in picked_rows:
        cls = float(r["close"])
        atr = float(r["atr14"])
        strat_sl_dist = 1.5 * atr
        hard_sl_dist = 2.0 * atr
        qty_risk = int((capital * eff_risk) / max(strat_sl_dist, cls * 0.01))
        qty_cap = int((capital * eff_max_pos) / cls)
        qty = min(qty_risk, qty_cap)
        if qty <= 0:
            lines.append(f"  [SKIP] {r['symbol']} (Close ₹{cls:,.2f} too high for ₹{capital:,.0f} capital -> Qty=0)")
            continue
        pos_val = qty * cls
        d6m = float(r["dist_hi120"]) * 100.0 if pd.notna(r["dist_hi120"]) else 0.0
        note = "OK" if pos_val >= 12_000 else "SMALL(<12k DP)"
        if -15.0 <= d6m <= -5.0 and 1.5 <= float(r["deliv_ratio"]) <= 2.5:
            note += " | A+ SweetSpot"
        out_rows.append(
            {
                "Symbol": r["symbol"],
                "Type": r["type"],
                "Close": round(cls, 2),
                "ATR%": round(float(r["atr_pct"]) * 100, 2),
                "DelivX": round(float(r["deliv_ratio"]), 2),
                "Dist6mHi%": round(d6m, 1),
                "Qty": qty,
                "Alloc₹": round(pos_val, 0),
                "MaxBuy(+2.5%)": round(cls * 1.025, 2),
                "Strat_SL": round(cls - strat_sl_dist, 2),
                "Hard_SL": round(cls - hard_sl_dist, 2),
                "Book50%": round(cls + 2.2 * atr, 2),
                "Target(+5.5ATR)": round(cls + 5.5 * atr, 2),
                "Note": note,
            }
        )

    if not out_rows:
        lines.append("\nNo affordable candidates (Qty >= 1) for current capital.")
        report = "\n".join(lines)
        print(report)
        _send_telegram_if_configured(report)
        return

    lines.append("\nTop Candidates (Max 2/day | Skip if tomorrow 09:15 Open gaps > +2.5% or < -4.0%):")
    lines.append(pd.DataFrame(out_rows).to_string(index=False))
    lines.append("\nExecution Rules for Tomorrow (Champion v2 U5 — Clean 909-Day Strict-Partial Verified):")
    lines.append("  1. Entry: 09:16-09:18 AM Marketable Limit Buy (LTP+0.10%, <=MaxBuy). Skip ONLY extreme >8x news/circuit frenzy spikes.")
    lines.append("  2. Pre-Buy Check: No Qtr Result/Board Meeting in next 3 days, Circuit >= 10%, Spread <= 0.15%.")
    lines.append("  3. On Fill: Immediately place Broker Hard SL-Limit at Hard_SL (Limit 0.3% below trigger).")
    lines.append("  4. Day-1 15:10 PM (M6): If Close < Intraday VWAP AND <= Entry - 1.0*ATR -> Exit INTRADAY (0.025% STT).")
    lines.append("  5. At Book50% (+2.2 ATR): Book 50% Qty & move Broker HARD SL-Limit of remaining 50% to Entry * 1.006!")
    lines.append("  6. Runner Target: Let remaining risk-free 50% ride to Target (+5.5 ATR) | Max Hold: 50 Trading Days (exit 1d before Qtr Result).")
    lines.append("  7. Crash Shield: If evening Breadth20 drops < 35% (RED) -> Exit underwater open trades next morning at 09:30 AM (T+1).")
    lines.append("  8. Mid-Trade Dump: Pass --open SYM:ENTRY daily -> If 🚨 INST. or PROFIT DELIVERY DUMP triggers, exit at 09:30 AM (T+1).")
    lines.append("  9. Drawdown Throttle: After 2 consecutive SLs or >2% DD -> run with --half-risk until 1 win recovers.")

    report = "\n".join(lines)
    print(report)
    _send_telegram_if_configured(report)


def _send_telegram_if_configured(text: str) -> None:
    """Optionally send report to Telegram if TELEGRAM_BOT_TOKEN & TELEGRAM_CHAT_ID env vars are set."""
    import os

    tok = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    cid = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not tok or not cid:
        return
    try:
        requests.post(
            f"https://api.telegram.org/bot{tok}/sendMessage",
            json={"chat_id": cid, "text": f"```\n{text[:3900]}\n```", "parse_mode": "Markdown"},
            timeout=10,
        )
    except requests.RequestException:
        pass


def _parse_open_arg(raw: str | None) -> dict[str, float]:
    out: dict[str, float] = {}
    if not raw:
        return out
    for part in raw.split(","):
        part = part.strip()
        if ":" in part:
            sym, px = part.split(":", 1)
            out[sym.strip().upper()] = float(px.strip())
    return out


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--capital", type=float, default=100_000.0, help="Total trading capital in INR")
    p.add_argument("--conservative", action="store_true", help="Ultra-safe 1.1% risk / 25% cap mode (instead of default U5 1.6% / 28%)")
    p.add_argument("--half-risk", action="store_true", help="Drawdown throttle: cut risk 50% after 2 consecutive losses or >2% DD")
    p.add_argument("--open", type=str, default=None, help="Open positions for dump/corr check, e.g. INDOMIM:1240,GOLDBEES:72")
    p.add_argument("--no-fetch", action="store_true", help="Skip downloading new NSE files")
    p.add_argument("--date", type=str, default=None, help="Optional YYYY-MM-DD historical scan date")
    args = p.parse_args()

    conn = sqlite3.connect(str(DB_PATH))
    ensure_tables(conn)
    if not args.no_fetch:
        sync_recent_days(conn, lookback_days=5)
    conn.close()

    run_daily_scan(
        capital=args.capital,
        risk_pct=0.011 if args.conservative else 0.016,
        max_pos_pct=0.25 if args.conservative else 0.28,
        as_of_dt=args.date,
        half_risk=args.half_risk,
        open_positions=_parse_open_arg(args.open),
    )


if __name__ == "__main__":
    main()
