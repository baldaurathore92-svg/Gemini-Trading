#!/usr/bin/env python3
"""Production Daily EOD Scanner for Small VPS (NSE Cash Delivery — Zero F&O Trading).

Strategy: Champion v2 (U5 — 100% Holiday-Clean 909-Day Strict-Partial Audit: PF 3.18 / DD -4.29%)
- Universe: Pure Non-F&O Cash Midcaps (>=₹25 Cr, ATR 1.5-5.5%, Deliv% >= 38%) + #1 Gold/Silver ETF (0% STT).
- Automatically downloads today's NSE Cash Bhavcopy + F&O Bhavcopy (with DATE1 / TradDt holiday-duplicate guards) + Official NSE Corporate Actions.
- Computes Market Breadth Regime (GREEN / YELLOW / RED) + Intra-day & Open-Position 30d Correlation Guard (<=0.55).
- Enforces EXACT backtest Portfolio Caps:
  * Max Simultaneous Positions (auto: 3 for <₹75k, 4 for ₹1L, 5 conservative, 6 for ₹5L; override via --max-pos)
  * Max 2 Commodity ETFs total & never 2 ETFs of the same underlying (GOLD / SILVER)
  * Free-Cash Cap + Sequential Cash Deduction across Candidate #1 & #2 (pass --free-cash or --open SYM:ENTRY:QTY)
- Outputs exact ready-to-place orders for tomorrow:
  * Symbol, Type (NON_FO_STOCK / GOLD_SILVER_ETF)
  * ATR-Risk-Parity Qty (default 1.6% risk / 28% max cap, capped by Free Cash * 0.99; pass --conservative for 1.1% / 25%)
  * Entry: 09:30 AM Marketable Limit Buy (<= MaxBuy +2.5%; 1-min verified best fill)
  * Strat SL (15:20 Close): Entry - 1.5 * ATR14 | Broker Hard SL-Limit: Entry - 2.0 * ATR14
  * Book 50% & Hard BE Lock: Entry + 2.2 * ATR14 (book 50% qty & move Broker HARD SL to Entry + 0.6%)
  * Target Limit (remaining 50%): Entry + 5.5 * ATR14 | Max Hold: 50 Trading Days

Usage on VPS (cron at 18:30 IST Mon-Fri):
  python3 daily_scanner_vps.py --capital 100000
  python3 daily_scanner_vps.py --capital 100000 --open RAYMOND:617:40,GOLDBEES:102:200
  python3 daily_scanner_vps.py --capital 100000 --free-cash 45000 --open RAYMOND:617,GOLDBEES:102
  python3 daily_scanner_vps.py --capital 100000 --conservative   # ultra-safe 1.1% risk mode
  python3 daily_scanner_vps.py --capital 50000 --no-fetch        # scan local SQLite only
"""

from __future__ import annotations

import argparse
import csv
import io
import sqlite3
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import sys
import time

import numpy as np
import pandas as pd
import requests

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "data" / "trading.db"
ETF_MASTER_PATH = BASE_DIR / "data" / "eq_etfseclist.csv"
IST = timezone(timedelta(hours=5, minutes=30))
ETF_REFRESH_MAX_AGE_DAYS = 7
FO_MAX_LAG_DAYS_LIVE = 7

CASH_URL = "https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_{ddmmyyyy}.csv"
FO_URL = "https://nsearchives.nseindia.com/content/fo/BhavCopy_NSE_FO_0_0_0_{yyyymmdd}_F_0000.csv.zip"
ETF_URL = "https://nsearchives.nseindia.com/content/equities/eq_etfseclist.csv"
CA_URL = "https://www.nseindia.com/api/corporates-corporateActions?index=equities&from_date={from_d}&to_date={to_d}"
MAJOR_CA_KEYS = ("bonus", "split", "sub-division", "rights", "special", "demerg", "arrangement", "consolidation", "capital reduction")
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "*/*",
    "Referer": "https://www.nseindia.com/",
}


def _default_max_pos(capital: float, conservative: bool = False) -> int:
    """Exact max simultaneous position cap matching backtest_champion_v2_u5.py."""
    if capital < 75_000.0:
        return 3
    if capital < 250_000.0:
        return 4
    return 5 if conservative else 6


def _expected_nse_date(now_ist: datetime | None = None) -> date:
    """Return the latest NSE weekday date expected to have EOD Bhavcopy (IST-aware)."""
    now = now_ist or datetime.now(IST)
    d = now.date()
    if d.weekday() == 5:  # Saturday -> Friday
        return d - timedelta(days=1)
    if d.weekday() == 6:  # Sunday -> Friday
        return d - timedelta(days=2)
    # Weekday before 16:00 IST -> market not closed yet -> previous weekday
    if now.hour < 16:
        d = d - timedelta(days=3 if d.weekday() == 0 else 1)
    return d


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
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS corp_actions (
            ex_dt TEXT NOT NULL, symbol TEXT NOT NULL, series TEXT NOT NULL,
            subject TEXT NOT NULL, is_major INTEGER NOT NULL,
            PRIMARY KEY (ex_dt, symbol, subject)
        );
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_ca_sym_dt ON corp_actions(symbol, ex_dt);")
    conn.commit()


def sync_recent_days(conn: sqlite3.Connection, lookback_days: int = 7) -> list[str]:
    """Fetch missing NSE Cash, F&O Bhavcopy, and weekly ETF Master into SQLite.

    FAIL-LOUD DESIGN: Never silently swallows network/HTTP/parse errors.
    Returns a list of human-readable warning/error strings to surface in the report & Telegram.
    """
    from concurrent.futures import ThreadPoolExecutor

    warnings_out: list[str] = []
    existing_cash = {r[0] for r in conn.execute("SELECT DISTINCT dt FROM eod_bhav").fetchall()}
    existing_fo = {r[0] for r in conn.execute("SELECT DISTINCT dt FROM fo_fut").fetchall()}

    cash_lookback = 190 if len(existing_cash) < 120 else lookback_days
    if cash_lookback > lookback_days:
        print(f"[BOOTSTRAP] Fresh DB ({len(existing_cash)} days) — fetching last {cash_lookback} calendar days of NSE Cash Bhavcopy...")

    today = datetime.now(IST).date()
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

    def _fetch_cash(d: date) -> tuple[str, list[tuple], str | None]:
        iso = d.strftime("%Y-%m-%d")
        url = CASH_URL.format(ddmmyyyy=d.strftime("%d%m%Y"))
        try:
            r = requests.get(url, headers=HEADERS, timeout=15)
            if r.status_code == 404:
                return iso, [], None  # Normal on NSE public holidays or before EOD upload
            if r.status_code != 200:
                return iso, [], f"Cash Bhavcopy {iso}: HTTP {r.status_code}"
            if "SYMBOL" not in r.text[:250]:
                return iso, [], f"Cash Bhavcopy {iso}: unexpected response body (NSE block/HTML?)"
            rows = []
            for raw in csv.DictReader(io.StringIO(r.text)):
                row = {k.strip(): (v.strip() if v else "") for k, v in raw.items() if k}
                d1 = row.get("DATE1", "").strip()
                if d1:
                    try:
                        if datetime.strptime(d1, "%d-%b-%Y").date() != d:
                            return iso, [], None  # NSE holiday duplicate file -> safely ignore!
                    except ValueError:
                        if d1.upper() != d.strftime("%d-%b-%Y").upper():
                            return iso, [], None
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
            return iso, rows, None
        except Exception as exc:
            return iso, [], f"Cash Bhavcopy {iso}: {type(exc).__name__}: {exc}"

    if cash_dates:
        with ThreadPoolExecutor(max_workers=8) as ex:
            for iso, rows, err in ex.map(_fetch_cash, cash_dates):
                if err:
                    print(f"[SYNC ERROR] {err}", file=sys.stderr)
                    warnings_out.append(err)
                elif rows:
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
            if r.status_code == 404:
                continue  # Normal on NSE holiday or pre-upload
            if r.status_code != 200 or len(r.content) <= 500:
                msg = f"F&O Bhavcopy {iso}: HTTP {r.status_code} (len={len(r.content)})"
                print(f"[SYNC ERROR] {msg}", file=sys.stderr)
                warnings_out.append(msg)
                continue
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
            else:
                msg = f"F&O Bhavcopy {iso}: parsed 0 STF/IDF rows (schema changed?)"
                print(f"[SYNC ERROR] {msg}", file=sys.stderr)
                warnings_out.append(msg)
        except Exception as exc:
            msg = f"F&O Bhavcopy {iso}: {type(exc).__name__}: {exc}"
            print(f"[SYNC ERROR] {msg}", file=sys.stderr)
            warnings_out.append(msg)

    # Auto-refresh Official NSE ETF Master every 7 days (atomic write so existing file is never corrupted!)
    etf_needs_refresh = not ETF_MASTER_PATH.exists()
    etf_age_days = 0.0
    if not etf_needs_refresh:
        etf_age_days = (time.time() - ETF_MASTER_PATH.stat().st_mtime) / 86400.0
        etf_needs_refresh = etf_age_days >= ETF_REFRESH_MAX_AGE_DAYS
    if etf_needs_refresh:
        try:
            r = requests.get(ETF_URL, headers=HEADERS, timeout=15)
            lines_etf = r.text.splitlines() if r.status_code == 200 else []
            if r.status_code == 200 and "Symbol" in r.text[:250] and len(lines_etf) >= 50:
                ETF_MASTER_PATH.parent.mkdir(parents=True, exist_ok=True)
                tmp_p = ETF_MASTER_PATH.with_suffix(".csv.tmp")
                tmp_p.write_bytes(r.content)
                tmp_p.replace(ETF_MASTER_PATH)
                print(f"[SYNC] Official NSE ETF Master refreshed ({len(lines_etf)-1} ETFs)")
            else:
                msg = f"ETF Master refresh failed: HTTP {r.status_code} (rows={len(lines_etf)}); using cached copy ({etf_age_days:.0f}d old)"
                print(f"[SYNC WARN] {msg}", file=sys.stderr)
                warnings_out.append(msg)
        except Exception as exc:
            msg = f"ETF Master refresh failed: {type(exc).__name__}: {exc}; using cached copy ({etf_age_days:.0f}d old)"
            print(f"[SYNC WARN] {msg}", file=sys.stderr)
            warnings_out.append(msg)

    # Sync Official NSE Corporate Actions (Bonus, Split, Special Dividend, Rights, Demerger)
    ca_count = conn.execute("SELECT COUNT(*) FROM corp_actions").fetchone()[0]
    ca_back = 200 if ca_count == 0 else 45
    ca_from = (today - timedelta(days=ca_back)).strftime("%d-%m-%Y")
    ca_to = (today + timedelta(days=15)).strftime("%d-%m-%Y")
    try:
        r_ca = requests.get(CA_URL.format(from_d=ca_from, to_d=ca_to), headers=HEADERS, timeout=20)
        if r_ca.status_code == 200:
            ca_rows = []
            for item in r_ca.json():
                sym = (item.get("symbol") or "").strip().upper()
                ex_raw = (item.get("exDate") or "").strip()
                ser = (item.get("series") or "").strip().upper()
                subj = (item.get("subject") or "").strip()
                if not sym or not ex_raw or ex_raw == "-":
                    continue
                try:
                    ex_iso = datetime.strptime(ex_raw, "%d-%b-%Y").strftime("%Y-%m-%d")
                except ValueError:
                    continue
                is_maj = 1 if any(k in subj.lower() for k in MAJOR_CA_KEYS) else 0
                ca_rows.append((ex_iso, sym, ser, subj, is_maj))
            if ca_rows:
                conn.executemany("INSERT OR REPLACE INTO corp_actions VALUES (?,?,?,?,?)", ca_rows)
                conn.commit()
                maj_n = sum(x[4] for x in ca_rows)
                print(f"[SYNC] Official NSE Corporate Actions ({ca_from}..{ca_to}): {len(ca_rows)} total ({maj_n} major)")
        else:
            msg = f"NSE Corporate Actions sync failed: HTTP {r_ca.status_code}"
            print(f"[SYNC WARN] {msg}", file=sys.stderr)
            warnings_out.append(msg)
    except Exception as exc:
        msg = f"NSE Corporate Actions sync failed: {type(exc).__name__}: {exc}"
        print(f"[SYNC WARN] {msg}", file=sys.stderr)
        warnings_out.append(msg)

    return warnings_out


def run_daily_scan(
    capital: float,
    risk_pct: float = 0.016,
    max_pos_pct: float = 0.28,
    as_of_dt: str | None = None,
    half_risk: bool = False,
    open_positions: dict[str, tuple[float, int | None]] | dict[str, float] | None = None,
    sync_warnings: list[str] | None = None,
    allow_stale: bool = False,
    live_mode: bool = False,
    max_pos: int | None = None,
    free_cash: float | None = None,
) -> None:
    norm_open: dict[str, tuple[float, int | None]] = {}
    for k, v in (open_positions or {}).items():
        if isinstance(v, tuple):
            norm_open[k] = (float(v[0]), int(v[1]) if v[1] is not None else None)
        else:
            norm_open[k] = (float(v), None)
    open_positions_map = norm_open
    max_pos_eff = max_pos if (max_pos is not None and max_pos > 0) else _default_max_pos(capital, conservative=(risk_pct <= 0.012))
    sync_warnings = list(sync_warnings or [])
    eff_risk = risk_pct * (0.5 if half_risk else 1.0)
    eff_max_pos = max_pos_pct * (0.5 if half_risk else 1.0)

    conn = sqlite3.connect(str(DB_PATH))
    ensure_tables(conn)
    # Load last ~200 trading days for exact EMA50 convergence, ATR14, 120d High, and 30d correlation
    latest_dt = as_of_dt or conn.execute("SELECT MAX(dt) FROM eod_bhav").fetchone()[0]
    if not latest_dt:
        conn.close()
        raise RuntimeError("eod_bhav table is empty — run without --no-fetch to download NSE Bhavcopy.")

    # GUARD #4: Live Cash Bhavcopy Freshness Check — NEVER silently trade yesterday's stale data!
    if live_mode and as_of_dt is None:
        expected_iso = _expected_nse_date().strftime("%Y-%m-%d")
        if latest_dt < expected_iso:
            conn.close()
            alert = [
                "=" * 88,
                f"🛑 STALE DATA GUARD BLOCKED SCAN | DB Latest: {latest_dt} | Expected: {expected_iso}",
                "Today's NSE Cash Bhavcopy is NOT in SQLite (NSE holiday, delayed upload, or download failed).",
                "Refusing to generate Buy orders on OLD data! Pass --allow-stale ONLY if you intentionally want to view old data.",
            ]
            if sync_warnings:
                alert.append("\n[SYNC ERRORS REPORTED]:")
                alert.extend(f"  - {w}" for w in sync_warnings)
            alert.append("=" * 88)
            msg = "\n".join(alert)
            if not allow_stale:
                print(msg, file=sys.stderr)
                _send_telegram_if_configured(msg)
                raise SystemExit(2)
            sync_warnings.append(f"STALE CASH DATA OVERRIDDEN (--allow-stale): DB={latest_dt} vs Expected={expected_iso}")
            conn = sqlite3.connect(str(DB_PATH))

    dts = [
        r[0]
        for r in conn.execute(
            "SELECT DISTINCT dt FROM eod_bhav WHERE dt <= ? ORDER BY dt DESC LIMIT 200",
            (latest_dt,),
        ).fetchall()
    ]
    if not dts:
        conn.close()
        raise RuntimeError(f"No NSE Bhavcopy data found on or before {latest_dt}.")
    min_dt = min(dts)

    # Load BOTH EQ and BE series for continuous rolling indicators (fixes BE->EQ gap corruption!)
    # Today's buyable universe & market breadth are still strictly filtered to series == 'EQ'.
    df = pd.read_sql_query(
        """
        SELECT dt, symbol, series, open, high, low, close, vwap,
               vol, turnover_lacs, trades, deliv_pct
        FROM eod_bhav
        WHERE series IN ('EQ', 'BE') AND dt >= ? AND dt <= ? AND close > 0 AND vol > 0 AND trades > 0
        ORDER BY symbol, dt
        """,
        conn,
        params=(min_dt, latest_dt),
    )

    # Load Official NSE Major Corporate Actions (Bonus, Split, Special Dividend, Rights, Demerger)
    up_end = (date.fromisoformat(latest_dt) + timedelta(days=7)).strftime("%Y-%m-%d")
    ca_rows = conn.execute(
        "SELECT ex_dt, symbol, subject FROM corp_actions WHERE is_major = 1 AND ex_dt >= ? AND ex_dt <= ?",
        (min_dt, up_end),
    ).fetchall()
    major_ca_map: dict[tuple[str, str], str] = {}
    upcoming_ca_map: dict[str, list[tuple[str, str]]] = {}
    for ex_dt, csym, csubj in ca_rows:
        if ex_dt <= latest_dt:
            major_ca_map[(ex_dt, csym)] = csubj
        else:
            upcoming_ca_map.setdefault(csym, []).append((ex_dt, csubj))
    tot_ca_db = conn.execute("SELECT COUNT(*) FROM corp_actions WHERE is_major = 1").fetchone()[0]

    # GUARD #2: F&O Exclusion List Freshness Check — NEVER silently use an outdated F&O list!
    fo_dt_row = conn.execute("SELECT MAX(dt) FROM fo_fut WHERE dt <= ?", (latest_dt,)).fetchone()
    fo_dt = fo_dt_row[0] if fo_dt_row and fo_dt_row[0] else None
    if not fo_dt:
        conn.close()
        raise RuntimeError("F&O Bhavcopy table (fo_fut) is empty — cannot safely exclude F&O stocks. Run without --no-fetch.")
    fo_lag_days = (date.fromisoformat(latest_dt) - date.fromisoformat(fo_dt)).days
    if fo_lag_days > 0:
        if as_of_dt is None and fo_lag_days > FO_MAX_LAG_DAYS_LIVE and not allow_stale:
            conn.close()
            msg = (
                f"🛑 STALE F&O GUARD BLOCKED SCAN: F&O Exclusion List is {fo_lag_days} days behind Cash Bhavcopy "
                f"(F&O={fo_dt} vs Cash={latest_dt}). Refusing to risk trading newly-added F&O stocks! "
                "Fix NSE F&O sync or pass --allow-stale to override."
            )
            print(msg, file=sys.stderr)
            _send_telegram_if_configured(msg)
            raise SystemExit(2)
        sync_warnings.append(f"F&O Exclusion List lag: using {fo_dt} for Cash {latest_dt} ({fo_lag_days}d behind)")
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

    # In NSE BE (Trade-to-Trade) series, 100% of traded volume is mandatory delivery (Bhavcopy leaves DELIV_PER as '-').
    df["deliv_pct"] = np.where((df["series"] == "BE") & (df["deliv_pct"].isna() | (df["deliv_pct"] <= 0)), 100.0, df["deliv_pct"].fillna(0.0))
    df["deliv_val_lacs"] = df["turnover_lacs"] * (df["deliv_pct"] / 100.0)
    df["avg_trdsz"] = df["vol"] / df["trades"]

    g = df.groupby("symbol", sort=False)
    prev_c = g["close"].shift(1)
    df["ret_1d"] = df["close"] / prev_c - 1.0
    # Official NSE Corporate Action Guard (catches ALL Bonus 1:10..10:1, Splits, Special Dividends, Rights, Demergers!)
    # Plus price-drop fallback (>25% open / >28% close) in case NSE CA API is temporarily unreachable.
    df["ca_subject"] = [major_ca_map.get((d, s), "") for d, s in zip(df["dt"], df["symbol"])]
    df["ca_flag"] = df["ca_subject"] != ""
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
    df["ret_5d"] = df["close"] / g["close"].shift(5) - 1.0
    df["dist_ema20"] = df["close"] / df["ema20"] - 1.0
    df["high_120d"] = g["high"].transform(lambda s: s.rolling(120, min_periods=40).max())
    df["dist_hi120"] = df["close"] / df["high_120d"] - 1.0
    df["deliv_ratio"] = df["deliv_val_lacs"] / df["avg_deliv_20d"].replace(0, np.nan)
    df["trdsz_ratio"] = df["avg_trdsz"] / df["avg_trdsz_20d"].replace(0, np.nan)
    rng = (df["high"] - df["low"]).replace(0, np.nan)
    df["close_pos"] = (df["close"] - df["low"]) / rng
    df["upper_wick"] = (df["high"] - np.maximum(df["open"], df["close"])) / rng

    today_all = df[df["dt"] == latest_dt].copy()
    today = today_all[today_all["series"] == "EQ"].copy()
    liq_mkt = today[(today["med_turn_20d"] >= 2000.0) & (~today["split_flag"])]
    b20 = float((liq_mkt["close"] > liq_mkt["ema20"]).mean())
    b50 = float((liq_mkt["close"] > liq_mkt["ema50"]).mean())
    regime = "GREEN" if b20 >= 0.50 else ("YELLOW" if b20 >= 0.35 else "RED")
    gate_open = (regime == "GREEN") and (b50 >= 0.45)

    # Compute deployed value, total equity, free cash, and open ETF counts (100% synced with backtest_champion_v2_u5.py)
    today_all_idx = today_all.set_index("symbol")
    deployed_val = 0.0
    all_have_qty = bool(open_positions_map) and all(q is not None for _, q in open_positions_map.values())
    if all_have_qty:
        for osym, (oentry, oqty) in open_positions_map.items():
            mkt_px = float(today_all_idx.loc[osym, "close"]) if osym in today_all_idx.index else oentry
            deployed_val += int(oqty or 0) * mkt_px

    if not open_positions_map:
        avail_cash = float(free_cash) if free_cash is not None else float(capital)
        tot_eq = max(float(capital), avail_cash) if free_cash is not None else float(capital)
        cash_note = "100% Free Cash" if free_cash is None else f"Free Cash ₹{avail_cash:,.0f}"
    elif all_have_qty:
        if free_cash is not None:
            avail_cash = float(free_cash)
            tot_eq = avail_cash + deployed_val
            cash_note = f"EXACT (Deployed ₹{deployed_val:,.0f} + Free ₹{avail_cash:,.0f})"
        else:
            tot_eq = float(capital)
            avail_cash = max(0.0, tot_eq - deployed_val)
            cash_note = f"EXACT from Qty (Cap ₹{tot_eq:,.0f} - Deployed ₹{deployed_val:,.0f})"
    else:
        if free_cash is not None:
            avail_cash = float(free_cash)
            tot_eq = max(float(capital), avail_cash)
            cash_note = f"EXACT via --free-cash ₹{avail_cash:,.0f}"
        else:
            est_locked = float(capital) * min(1.0, len(open_positions_map) / max(max_pos_eff, 1))
            tot_eq = float(capital)
            avail_cash = max(0.0, tot_eq - est_locked)
            cash_note = f"ESTIMATED (~₹{avail_cash:,.0f} free)"
            sync_warnings.append(
                f"CASH ESTIMATE: --open has {len(open_positions_map)} position(s) without :QTY and no --free-cash; "
                f"estimated Free Cash ≈ ₹{avail_cash:,.0f}. Pass --free-cash <INR> or --open SYM:ENTRY:QTY for exact sizing!"
            )

    slots_left = max(0, max_pos_eff - len(open_positions_map))
    open_etf_count = 0
    open_etf_keys: set[str] = set()
    for osym in open_positions_map:
        otype = etf_type_map.get(osym, "STOCK")
        if otype != "STOCK":
            open_etf_count += 1
            okey = etf_key_map.get(osym, "")
            if okey:
                open_etf_keys.add(okey)

    lines: list[str] = []
    lines.append("=" * 88)
    mode_lbl = f" | Risk {eff_risk*100:.2f}%"
    if half_risk:
        mode_lbl += " (HALF-RISK)"
    lines.append(f"NSE DAILY CASH SCANNER — Champion v2 (U5: PF 3.18 / DD -4.29%) | Date: {latest_dt} | Cap: ₹{tot_eq:,.0f}{mode_lbl}")
    lines.append(
        f"Portfolio -> Open Slots: {len(open_positions_map)}/{max_pos_eff} ({slots_left} free) | "
        f"Free Cash: ₹{avail_cash:,.0f} [{cash_note}]"
    )
    lines.append(
        f"Breadth -> EMA20: {b20*100:.1f}% | EMA50: {b50*100:.1f}% | Regime: {regime} | "
        f"Gate: {'OPEN ✅' if gate_open else 'CLOSED 🛑 (Keep Cash in LiquidBees)'}"
    )
    if b20 < 0.35:
        lines.append("⚠️ MARKET-CRASH SHIELD ACTIVE (Breadth20 < 35%): Exit any OPEN positions currently below Entry next morning at 09:30 AM (T+1)!")
    etf_age_d = (time.time() - ETF_MASTER_PATH.stat().st_mtime) / 86400.0
    lines.append(f"F&O Excluded: {len(fo_syms)} ({fo_dt}) | ETF Master: {len(etf_df)} ({etf_age_d:.1f}d old) | NSE CorpActions: {tot_ca_db} major")
    if sync_warnings:
        lines.append("⚠️ [DATA / SYNC WARNINGS]:")
        for w in sync_warnings:
            lines.append(f"   - {w}")
    lines.append("=" * 88)

    # --- Monitor currently open positions for Institutional Delivery Dump, Crash Shield, BE Shift & Corporate Actions ---
    if open_positions_map:
        lines.append("\n[OPEN POSITION HEALTH CHECK]")
        for osym, (oentry, oqty) in open_positions_map.items():
            if osym not in today_all_idx.index:
                lines.append(f"  - {osym}: not found in today's Bhavcopy (check symbol / trading halt).")
                continue
            r = today_all_idx.loc[osym]
            cls = float(r["close"])
            pnl_pct = (cls / oentry - 1.0) * 100.0
            r1 = float(r["ret_1d"]) * 100.0 if pd.notna(r["ret_1d"]) else 0.0
            dx = float(r["deliv_ratio"]) if pd.notna(r["deliv_ratio"]) else 0.0
            vw = float(r["vwap"]) if pd.notna(r["vwap"]) else cls
            alerts = []
            if str(r["series"]) == "BE":
                alerts.append("⚠️ MOVED TO BE (T2T) SURVEILLANCE SERIES — review exit!")
            if bool(r["ca_flag"]):
                alerts.append(f"ℹ️ EX-DATE TODAY: {r['ca_subject']} (update Broker SL/Target!)")
            if osym in upcoming_ca_map:
                nxt_dt, nxt_sub = upcoming_ca_map[osym][0]
                alerts.append(f"📅 UPCOMING CA on {nxt_dt}: {nxt_sub}")
            if b20 < 0.35 and cls < oentry and not bool(r["ca_flag"]):
                alerts.append("🚨 MARKET-CRASH SHIELD -> EXIT T+1 09:30")
            if cls < oentry and r1 <= -2.0 and dx >= 1.5 and cls < vw and not bool(r["ca_flag"]):
                alerts.append("🚨 INST. DELIVERY DUMP -> EXIT T+1 09:30")
            elif (cls / oentry - 1.0) >= 0.015 and r1 <= -1.5 and dx >= 1.5 and cls < vw and not bool(r["ca_flag"]):
                alerts.append("🚨 PROFIT DELIVERY DUMP (P2) -> EXIT T+1 09:30")
            status = " | ".join(alerts) if alerts else "HOLD ✅"
            qty_txt = f" | Qty={oqty} (₹{oqty * cls:,.0f})" if oqty is not None else ""
            lines.append(f"  - {osym}: Close={cls:.2f} (vs Entry {oentry:.2f} = {pnl_pct:+.2f}%){qty_txt} | 1d={r1:+.1f}% | DelivX={dx:.2f}x -> {status}")

    # Enforce Portfolio Slot Cap & Minimum Free Cash BEFORE recommending any new buys!
    min_order = min(10_000.0, tot_eq * 0.10)
    if slots_left <= 0:
        lines.append(f"\n🛑 MAX POSITIONS REACHED ({len(open_positions_map)}/{max_pos_eff} open) — No new Buy orders today! Wait for an open trade to exit.")
        report = "\n".join(lines)
        print(report)
        _send_telegram_if_configured(report)
        return
    if avail_cash * 0.99 < min_order:
        lines.append(
            f"\n🛑 INSUFFICIENT FREE CASH (₹{avail_cash:,.0f} available < min order ₹{min_order:,.0f}) — "
            "No new Buy orders today! Wait for cash to free up."
        )
        report = "\n".join(lines)
        print(report)
        _send_telegram_if_configured(report)
        return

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
    if open_positions_map and not cands.empty:
        cands = cands[~cands["symbol"].isin(open_positions_map.keys())].copy()

    if cands.empty or not gate_open:
        if not gate_open and not cands.empty:
            lines.append(f"\n({len(cands)} stock(s) matched pattern, but Entry Gate is CLOSED 🛑 due to weak Breadth — SKIP!)")
        else:
            lines.append("\nNo candidates qualified today. Keep idle capital in LIQUIDBEES / LIQUIDCASE.")
        report = "\n".join(lines)
        print(report)
        _send_telegram_if_configured(report)
        return

    # Score & sequentially pick up to min(2, slots_left) candidates with:
    # 1) ETF Cap (max 2 ETFs total, never 2 ETFs of same underlying)
    # 2) 30-day Pairwise Correlation Guard (<=0.55 against open_positions + already picked today)
    # 3) Exact Backtest Free-Cash Cap (alloc <= avail_cash * 0.99, min_order, sequential cash deduction!)
    cands["score"] = cands["deliv_ratio"] * cands["trdsz_ratio"]
    cands = cands.sort_values("score", ascending=False)

    recent_dts = sorted(df["dt"].unique())[-31:]
    sub_syms = set(cands["symbol"]) | set(open_positions_map.keys())
    piv = (
        df[df["dt"].isin(recent_dts) & df["symbol"].isin(sub_syms)]
        .pivot(index="dt", columns="symbol", values="close")
        .pct_change(fill_method=None)
    )

    max_today = min(2, slots_left)
    out_rows = []
    active_syms = list(open_positions_map.keys())
    rem_cash = avail_cash
    for _, r in cands.iterrows():
        if len(out_rows) >= max_today:
            break
        sym = str(r["symbol"])
        if r["type"] == "GOLD_SILVER_ETF":
            if open_etf_count >= 2:
                lines.append(f"  [ETF CAP] Skipped {sym} (already holding {open_etf_count}/2 Commodity ETFs)")
                continue
            ekey = str(r["etf_key"])
            if ekey and ekey in open_etf_keys:
                lines.append(f"  [ETF DUP] Skipped {sym} (already holding {ekey} ETF)")
                continue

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

        cls = float(r["close"])
        atr = float(r["atr14"])
        strat_sl_dist = 1.5 * atr
        hard_sl_dist = 2.0 * atr
        qty_risk = int((tot_eq * eff_risk) / max(strat_sl_dist, cls * 0.01))
        alloc_cap = min(qty_risk * cls, tot_eq * eff_max_pos, rem_cash * 0.99)
        qty = int(alloc_cap / cls)
        pos_val = qty * cls
        if qty <= 0 or pos_val < min_order:
            lines.append(
                f"  [SKIP CASH/SIZE] {sym} (Close ₹{cls:,.2f} -> Qty={qty}, Val ₹{pos_val:,.0f} < min ₹{min_order:,.0f} | Free Cash ₹{rem_cash:,.0f})"
            )
            continue

        cash_capped = (rem_cash * 0.99) < min(qty_risk * cls, tot_eq * eff_max_pos)
        rem_cash = max(0.0, rem_cash - pos_val)
        active_syms.append(sym)
        if r["type"] == "GOLD_SILVER_ETF":
            open_etf_count += 1
            if str(r["etf_key"]):
                open_etf_keys.add(str(r["etf_key"]))

        d6m = float(r["dist_hi120"]) * 100.0 if pd.notna(r["dist_hi120"]) else 0.0
        note = "OK" if pos_val >= 12_000 else "SMALL(<12k DP)"
        if cash_capped:
            note += " | Cash-Capped"
        if -15.0 <= d6m <= -5.0 and 1.5 <= float(r["deliv_ratio"]) <= 2.5:
            note += " | A+ SweetSpot"
        if sym in upcoming_ca_map:
            nxt_dt, nxt_sub = upcoming_ca_map[sym][0]
            note += f" | ⚠️ CA {nxt_dt} ({nxt_sub[:18]})"
        out_rows.append(
            {
                "Symbol": sym,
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
        lines.append("\nNo candidates qualified after Correlation / ETF / Free-Cash filters. Keep idle cash in LiquidBees.")
        report = "\n".join(lines)
        print(report)
        _send_telegram_if_configured(report)
        return

    lines.append(
        f"\nTop Candidates (Picked {len(out_rows)}/{max_today} allowed today | Slots after buy: "
        f"{len(open_positions_map) + len(out_rows)}/{max_pos_eff} | Skip if 09:30 gap > +2.5% or < -4.0%):"
    )
    lines.append(pd.DataFrame(out_rows).to_string(index=False))
    lines.append(f"Remaining Free Cash after these orders: ₹{rem_cash:,.0f} (keep in LIQUIDBEES / LIQUIDCASE)")
    lines.append("\nExecution Rules for Tomorrow (Champion v2 U5 — Clean 909-Day + Upstox 1-Min Verified):")
    lines.append("  1. Entry: 09:30 AM Marketable Limit Buy (LTP+0.10%, <=MaxBuy). Skip if >8x news/circuit frenzy spike.")
    lines.append("  2. Pre-Buy Check: No Qtr Result/Board Meeting in next 3 days, Circuit >= 10%, Spread <= 0.15%.")
    lines.append("  3. On Fill: Immediately place Broker Hard SL-Limit at Hard_SL (Limit 0.3% below trigger).")
    lines.append("  4. Day-1 15:10 PM (M6): If Close < Intraday VWAP AND <= Entry - 1.0*ATR -> Exit INTRADAY (0.025% STT).")
    lines.append("  5. At Book50% (+2.2 ATR): Book 50% Qty & move Broker HARD SL-Limit of remaining 50% to Entry * 1.006!")
    lines.append("  6. Runner Target: Let remaining risk-free 50% ride to Target (+5.5 ATR) | Max Hold: 50 Trading Days (exit 1d before Qtr Result).")
    lines.append("  7. Crash Shield: If evening Breadth20 drops < 35% (RED) -> Exit underwater open trades next morning at 09:30 AM (T+1).")
    lines.append("  8. Mid-Trade Dump: Pass --open SYM:ENTRY:QTY daily -> If 🚨 INST. or PROFIT DELIVERY DUMP triggers, exit at 09:30 AM (T+1).")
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
    except requests.RequestException as exc:
        print(f"[TELEGRAM WARN] Failed to send Telegram alert: {exc}", file=sys.stderr)


def _parse_open_arg(raw: str | None) -> dict[str, tuple[float, int | None]]:
    out: dict[str, tuple[float, int | None]] = {}
    if not raw:
        return out
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        fields = [f.strip() for f in part.split(":")]
        if len(fields) not in (2, 3) or not fields[0]:
            raise ValueError(
                f"Invalid --open item '{part}'. Use SYMBOL:PRICE or SYMBOL:PRICE:QTY, e.g. RAYMOND:617:40,GOLDBEES:102:200"
            )
        sym = fields[0].upper()
        try:
            px = float(fields[1])
        except ValueError as exc:
            raise ValueError(f"Invalid price in --open item '{part}'. Use plain numbers without commas.") from exc
        if px <= 0:
            raise ValueError(f"Price must be > 0 in --open item '{part}'.")
        qty: int | None = None
        if len(fields) == 3 and fields[2] != "":
            try:
                qty = int(float(fields[2]))
            except ValueError as exc:
                raise ValueError(f"Invalid qty in --open item '{part}'.") from exc
            if qty <= 0:
                raise ValueError(f"Qty must be > 0 in --open item '{part}'.")
        out[sym] = (px, qty)
    return out


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--capital", type=float, default=100_000.0, help="Total trading capital (equity) in INR")
    p.add_argument("--free-cash", type=float, default=None, help="Exact available free cash in INR (auto-computed if --open uses SYM:ENTRY:QTY)")
    p.add_argument("--max-pos", type=int, default=None, help="Max simultaneous open positions (auto: 3 <₹75k, 4 ₹1L, 5 conservative, 6 ₹5L)")
    p.add_argument("--conservative", action="store_true", help="Ultra-safe 1.1% risk / 25% cap mode (instead of default U5 1.6% / 28%)")
    p.add_argument("--half-risk", action="store_true", help="Drawdown throttle: cut risk 50% after 2 consecutive losses or >2% DD")
    p.add_argument("--open", type=str, default=None, help="Open positions, e.g. RAYMOND:617:40,GOLDBEES:102:200 (QTY optional)")
    p.add_argument("--no-fetch", action="store_true", help="Skip downloading new NSE files (offline DB inspection)")
    p.add_argument("--allow-stale", action="store_true", help="Override Stale Cash / Stale F&O safety blocks (use with caution)")
    p.add_argument("--date", type=str, default=None, help="Optional YYYY-MM-DD historical scan date")
    args = p.parse_args()

    if args.capital <= 0:
        raise ValueError("--capital must be greater than 0.")
    if args.free_cash is not None and args.free_cash < 0:
        raise ValueError("--free-cash must be >= 0.")
    if args.max_pos is not None and args.max_pos <= 0:
        raise ValueError("--max-pos must be >= 1.")
    open_pos = _parse_open_arg(args.open)

    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH))
    ensure_tables(conn)
    sync_warns: list[str] = []
    if not args.no_fetch:
        sync_warns = sync_recent_days(conn, lookback_days=5)
    conn.close()

    run_daily_scan(
        capital=args.capital,
        risk_pct=0.011 if args.conservative else 0.016,
        max_pos_pct=0.25 if args.conservative else 0.28,
        as_of_dt=args.date,
        half_risk=args.half_risk,
        open_positions=open_pos,
        sync_warnings=sync_warns,
        allow_stale=args.allow_stale,
        live_mode=(not args.no_fetch and args.date is None),
        max_pos=args.max_pos,
        free_cash=args.free_cash,
    )


if __name__ == "__main__":
    main()
