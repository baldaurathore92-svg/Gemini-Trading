#!/usr/bin/env python3
"""Production Daily EOD Scanner for Small VPS (NSE Cash Delivery — Zero F&O Trading).

Strategy: Engine #1 — Champion v3 (U5 + Amihud Stealth Absorption <= 1.0x)
6.5-yr audit (2020-06..2026-12, ₹5L, before tax): 71 trades, Win 70.4%, PF 4.67, Pure CAGR 12.2%, DD -4.7%
(17.4% CAGR with real LiquidBees). Rules were tuned on 2023-26, so expect less going forward.
- Universe: Pure Non-F&O Cash Midcaps (>=₹25 Cr, ATR 1.5-5.5%, Deliv% >= 38%, Amihud <= 1.0x) + #1 Gold/Silver ETF (0% STT).
- Automatically downloads NSE Cash & F&O Bhavcopy (Mon-Sun incl. special weekend sessions, DATE1/TradDt & Min-Row guards) + Official NSE Holiday Calendar + Corporate Actions.
- Computes Market Breadth Regime (GREEN / YELLOW / RED) + Intra-day & Open-Position 30d Correlation Guard (<=0.55).
- Enforces EXACT backtest Portfolio Caps:
  * Max Simultaneous Positions (auto: 3 for <₹75k, 4 for ₹1L, 5 conservative, 6 for ₹5L; override via --max-pos)
  * Max 2 Commodity ETFs total & never 2 ETFs of the same underlying (GOLD / SILVER)
  * Free-Cash Cap + Sequential Cash Deduction across Candidate #1 & #2 (pass --free-cash or --open SYM:ENTRY:QTY)
- Outputs exact ready-to-place orders for tomorrow:
  * Symbol, Type (NON_FO_STOCK / GOLD_SILVER_ETF), AmihudR
  * ATR-Risk-Parity Qty (default 1.6% risk / 28% max cap, capped by Free Cash * 0.99; pass --conservative for 1.1% / 25%)
  * Entry: 09:30 AM Marketable Limit Buy (<= MaxBuy +2.5%; 1-min verified best fill)
  * Strat SL (15:20 Close): Entry - 1.5 * ATR14 | Broker Hard SL (SL-M preferred): Entry - 2.0 * ATR14
    (an SL-Limit does not fill on a gap below it: check pending SL orders at 09:15-09:20 every morning)
  * Book 50% & Hard BE Lock: Entry + 2.2 * ATR14 (book 50% qty & move Broker HARD SL to Entry + 0.6%)
  * Target Limit (remaining 50%): Entry + 5.5 * ATR14 | Max Hold: 50 Trading Days

Usage on VPS (cron at 18:30 IST Daily):
  python3 daily_scanner_vps.py --capital 100000
  python3 daily_scanner_vps.py --capital 100000 --open RAYMOND:617:40,GOLDBEES:102:200
  python3 daily_scanner_vps.py --capital 100000 --free-cash 45000 --open RAYMOND:617,GOLDBEES:102
  python3 daily_scanner_vps.py --capital 100000 --conservative   # ultra-safe 1.1% risk mode
  python3 daily_scanner_vps.py --capital 100000 --no-amihud      # classic U5 without Amihud filter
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
UPSTOX_DB_PATH = BASE_DIR / "data" / "trading_upstox.db"
LEGACY_DB_PATH = BASE_DIR / "data" / "trading.db"
DB_PATH = UPSTOX_DB_PATH if (UPSTOX_DB_PATH.exists() or not LEGACY_DB_PATH.exists()) else LEGACY_DB_PATH
ETF_MASTER_PATH = BASE_DIR / "data" / "eq_etfseclist.csv"
IST = timezone(timedelta(hours=5, minutes=30))
ETF_REFRESH_MAX_AGE_DAYS = 7
HOLIDAY_REFRESH_MAX_AGE_DAYS = 30
FO_MAX_LAG_DAYS_LIVE = 7
GAP_RETRY_LOOKBACK_DAYS = 90    # Retry any failed/missing Cash or F&O trading day for 90 calendar days (never drop after 7d!)
WEEKEND_LOOKBACK_DAYS = 14      # Check recent Sat/Sun for NSE special sessions (Budget, DR switchover, Muhurat)
GAP_BLOCK_DAYS = 30             # Block live Buy orders if an unexplained missing weekday exists inside last 30 calendar days
GAP_WARN_DAYS = 60              # Warn loudly on any unexplained missing weekday inside last 60 calendar days
DOWNLOAD_WORKERS = 2        # Polite concurrency so NSE/Akamai WAF never rate-limits bootstrap downloads
DOWNLOAD_PACE_SEC = 0.20    # Brief pause between requests during multi-day downloads
MIN_CASH_ROWS = 1500        # 4-yr NSE EQ+BE min is 1,951 (current ~2,900) — rejects truncated/corrupt CSVs
MIN_EQ_SCAN_ROWS = 1400     # 4-yr NSE EQ-only min is 1,679 (current ~2,830) — scan-time sanity guard
MIN_FO_ROWS = 140           # 4-yr NSE F&O STF min is 178 (current ~215) — rejects truncated/corrupt ZIPs
MIN_FO_STOCKS_SCAN = 100    # Scan-time STF guard (NSE listed only ~136 stock futures in 2020; ~220 today)
LOOKBACK_SESSIONS = 400     # Sessions loaded per scan: EMA50 from 400 sessions == backtest's full-history EMA50
SYMBOL_CHANGE_URL = "https://nsearchives.nseindia.com/content/equities/symbolchange.csv"
SYMBOL_CHANGE_PATH = BASE_DIR / "data" / "nse_symbolchange.csv"
SYMBOL_CHANGE_MAX_AGE_DAYS = 7
MIN_ETF_ROWS = 100          # Official NSE ETF Master has ~250+ ETFs — rejects broken responses

CASH_URL = "https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_{ddmmyyyy}.csv"
FO_URL = "https://nsearchives.nseindia.com/content/fo/BhavCopy_NSE_FO_0_0_0_{yyyymmdd}_F_0000.csv.zip"
ETF_URL = "https://nsearchives.nseindia.com/content/equities/eq_etfseclist.csv"
CA_URL = "https://www.nseindia.com/api/corporates-corporateActions?index=equities&from_date={from_d}&to_date={to_d}"
HOLIDAY_URL = "https://www.nseindia.com/api/holiday-master?type=trading"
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


def _expected_nse_date(now_ist: datetime | None = None, holidays: set[str] | None = None) -> date:
    """Return the latest NSE trading date expected to have EOD Bhavcopy (IST + Holiday-aware)."""
    now = now_ist or datetime.now(IST)
    hols = holidays or set()
    d = now.date()
    # Weekday before 16:00 IST -> market not closed yet -> start stepping back from yesterday
    if d.weekday() < 5 and now.hour < 16:
        d = d - timedelta(days=1)
    # Step back past BOTH weekends AND official NSE CM trading holidays
    for _ in range(15):
        if d.weekday() < 5 and d.strftime("%Y-%m-%d") not in hols:
            return d
        d = d - timedelta(days=1)
    return d


def _http_get_with_retry(
    session: requests.Session, url: str, timeout: int = 15, retries: int = 2
) -> requests.Response:
    """Polite HTTP GET with automatic retry/backoff on transient 429/5xx/network errors."""
    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        try:
            r = session.get(url, headers=HEADERS, timeout=timeout)
            if r.status_code in (429, 500, 502, 503, 504) and attempt < retries:
                time.sleep(0.8 * (attempt + 1))
                continue
            return r
        except requests.RequestException as exc:
            last_exc = exc
            if attempt < retries:
                time.sleep(0.8 * (attempt + 1))
            else:
                raise
    assert last_exc is not None
    raise last_exc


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
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS nse_holidays (
            dt TEXT PRIMARY KEY,
            description TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS nse_non_sessions (
            dt TEXT PRIMARY KEY,
            reason TEXT NOT NULL,
            checked_at TEXT NOT NULL
        );
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS symbol_renames (
            old_sym TEXT PRIMARY KEY,
            new_sym TEXT NOT NULL,
            canonical_sym TEXT NOT NULL,
            old_end_dt TEXT NOT NULL,
            new_start_dt TEXT NOT NULL,
            close_match REAL NOT NULL
        );
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_ren_canon ON symbol_renames(canonical_sym);")
    conn.commit()


def _load_holidays_map(conn: sqlite3.Connection) -> dict[str, str]:
    has_tbl = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='nse_holidays'").fetchone()
    if not has_tbl:
        return {}
    return {r[0]: r[1] for r in conn.execute("SELECT dt, description FROM nse_holidays").fetchall()}


def _load_non_sessions_set(conn: sqlite3.Connection) -> set[str]:
    has_tbl = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='nse_non_sessions'").fetchone()
    if not has_tbl:
        return set()
    return {r[0] for r in conn.execute("SELECT dt FROM nse_non_sessions").fetchall()}


def _sync_and_load_rename_map(
    conn: sqlite3.Connection,
    df_win: pd.DataFrame,
    latest_dt: str,
    persist: bool = True,
) -> tuple[dict[str, str], list[tuple[str, str, str]]]:
    """Load verified symbol_renames (old_sym -> canonical_sym) AND auto-detect any newly renamed
    NSE stocks/ETFs inside df_win via exact consecutive-day close == prev_close continuity.

    Two sources fill the table: NSE's official symbolchange.csv (refreshed weekly by _sync_nse_symbol_changes,
    catches renames with suspension gaps) and this exact-paisa next-session detector (catches the few renames
    NSE's list misses, e.g. SETFGOLD -> SBIGOLD and SETFNIF50 -> SBINIFTY50 on 2026-10-30).
    """
    has_tbl = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='symbol_renames'").fetchone()
    direct: dict[str, tuple[str, str, str, float]] = {}
    if has_tbl:
        for osym, nsym, _canon, oend, nstart, px in conn.execute(
            "SELECT old_sym, new_sym, canonical_sym, old_end_dt, new_start_dt, close_match FROM symbol_renames"
        ).fetchall():
            direct[osym] = (nsym, oend, nstart, float(px))

    newly_found: list[tuple[str, str, str]] = []
    if not df_win.empty and "prev_close" in df_win.columns:
        dts = sorted(df_win["dt"].unique())
        if len(dts) >= 2:
            dt_idx = {d: i for i, d in enumerate(dts)}
            min_dt_w = dts[0]
            first_row: dict[str, tuple[str, float | None]] = {}
            last_row: dict[str, tuple[str, float]] = {}
            for dt, sym, pc, c in zip(
                df_win["dt"].values, df_win["symbol"].values, df_win["prev_close"].values, df_win["close"].values
            ):
                if sym not in first_row:
                    first_row[sym] = (dt, float(pc) if pd.notna(pc) else None)
                last_row[sym] = (dt, float(c))

            started_by_i: dict[int, list[tuple[str, str, float | None]]] = {}
            ended: list[tuple[str, int, str, float]] = []
            for sym, (fdt, fpc) in first_row.items():
                ldt, lc = last_row[sym]
                if ldt < latest_dt and lc >= 1.0 and sym not in direct:
                    ended.append((sym, dt_idx[ldt], ldt, lc))
                if fdt > min_dt_w:
                    started_by_i.setdefault(dt_idx[fdt], []).append((sym, fdt, fpc))

            used_new = {v[0] for v in direct.values()}
            for osym, oi, oldt, olc in ended:
                matches = []
                # STRICT: exact paisa (old last Close == new first Prev_Close) on the very next session only, so a
                # coincidental IPO / relisting can never be stitched. Gapped renames come from NSE's official list.
                for nsym, nfdt, nfpc in started_by_i.get(oi + 1, []):
                    if nsym != osym and nfpc is not None and abs(nfpc - olc) < 0.005:
                        matches.append((1, nsym, nfdt))
                if len(matches) == 1:
                    _, nsym, nfdt = matches[0]
                    if nsym not in used_new:
                        direct[osym] = (nsym, oldt, nfdt, round(olc, 2))
                        used_new.add(nsym)
                        newly_found.append((osym, nsym, nfdt))

    def _resolve(s: str) -> str:
        seen = {s}
        cur = s
        while cur in direct:
            nxt = direct[cur][0]
            if nxt in seen:
                break
            seen.add(nxt)
            cur = nxt
        return cur

    ren_map = {osym: _resolve(osym) for osym in direct}
    if persist and newly_found and has_tbl:
        up_rows = [(osym, v[0], ren_map[osym], v[1], v[2], v[3]) for osym, v in direct.items()]
        conn.executemany("INSERT OR REPLACE INTO symbol_renames VALUES (?,?,?,?,?,?)", up_rows)
        conn.commit()
    return ren_map, newly_found


def _detect_missing_gaps(
    conn: sqlite3.Connection,
    latest_dt: str,
    holidays_map: dict[str, str],
    non_sessions_set: set[str],
    warn_days: int = GAP_WARN_DAYS,
    block_days: int = GAP_BLOCK_DAYS,
) -> tuple[list[str], list[str], list[str]]:
    """Audit eod_bhav & fo_fut for unexplained missing weekdays (holes) inside last warn_days.

    Returns (recent_cash_gaps_within_block_days, older_cash_gaps, missing_fo_dates_last_30_sessions).
    """
    end_d = date.fromisoformat(latest_dt)
    start_d = end_d - timedelta(days=warn_days)
    block_cut = (end_d - timedelta(days=block_days)).strftime("%Y-%m-%d")
    start_iso = start_d.strftime("%Y-%m-%d")
    eod_dts = {
        r[0]
        for r in conn.execute("SELECT DISTINCT dt FROM eod_bhav WHERE dt >= ? AND dt <= ?", (start_iso, latest_dt)).fetchall()
    }
    fo_dts = {
        r[0]
        for r in conn.execute("SELECT DISTINCT dt FROM fo_fut WHERE dt >= ? AND dt <= ?", (start_iso, latest_dt)).fetchall()
    }
    recent_gaps: list[str] = []
    older_gaps: list[str] = []
    d = start_d
    while d <= end_d:
        iso = d.strftime("%Y-%m-%d")
        if d.weekday() < 5 and iso not in eod_dts and iso not in holidays_map and iso not in non_sessions_set:
            if iso >= block_cut:
                recent_gaps.append(iso)
            else:
                older_gaps.append(iso)
        d += timedelta(days=1)

    recent_30_eod = sorted(eod_dts)[-30:]
    fo_gaps = [dt for dt in recent_30_eod if dt not in fo_dts]
    return recent_gaps, older_gaps, fo_gaps


CA_HISTORY_DAYS = 5 * 365    # Engine #3 needs ~13 months and Engine #4 (EMA200 on adjusted prices) ~5 years of actions
CA_MIN_HISTORY_DAYS = 400    # backfill when the oldest stored ex-date is newer than this (fresh or old 200-day VPS DB)
CA_CHUNK_DAYS = 365          # the NSE API is asked for one year at a time


def _ca_windows(today: date, oldest: date | None) -> list[tuple[date, date]]:
    """Windows for the NSE corporate-actions API: always the last 45 days plus the next 15 (announced ex-dates);
    plus 5 years of history in 1-year chunks when the table is empty or holds less than CA_MIN_HISTORY_DAYS."""
    recent_from = today - timedelta(days=45)
    wins = [(recent_from, today + timedelta(days=15))]
    if oldest is None or (today - oldest).days < CA_MIN_HISTORY_DAYS:
        target = today - timedelta(days=CA_HISTORY_DAYS)
        end = recent_from - timedelta(days=1)
        while end >= target:
            start = max(target, end - timedelta(days=CA_CHUNK_DAYS - 1))
            wins.append((start, end))
            end = start - timedelta(days=1)
    return wins


def _sync_corp_actions(conn: sqlite3.Connection, sess: requests.Session, today: date) -> list[str]:
    """Fetch NSE corporate actions (bonus, split, dividend, rights, demerger) into corp_actions.
    Subjects are stored with single spaces so a re-download never adds a whitespace-only duplicate."""
    warnings_out: list[str] = []
    oldest_iso = conn.execute("SELECT MIN(ex_dt) FROM corp_actions").fetchone()[0]
    oldest = date.fromisoformat(oldest_iso) if oldest_iso else None
    wins = _ca_windows(today, oldest)
    if len(wins) > 1:
        print(f"[BOOTSTRAP] corp_actions history starts {oldest_iso or 'nowhere'}; fetching {len(wins) - 1} yearly "
              f"chunk(s) back to {wins[-1][0]} for Engines #3/#4")
    total = major = 0
    for w_from, w_to in wins:
        ca_from, ca_to = w_from.strftime("%d-%m-%Y"), w_to.strftime("%d-%m-%Y")
        try:
            r_ca = _http_get_with_retry(sess, CA_URL.format(from_d=ca_from, to_d=ca_to), timeout=30)
            if r_ca.status_code != 200:
                raise ValueError(f"HTTP {r_ca.status_code}")
            payload = r_ca.json()
            if not isinstance(payload, list):
                raise ValueError(f"unexpected JSON type {type(payload).__name__}")
            ca_rows = []
            for item in payload:
                sym = (item.get("symbol") or "").strip().upper()
                ex_raw = (item.get("exDate") or "").strip()
                ser = (item.get("series") or "").strip().upper()
                subj = " ".join((item.get("subject") or "").split())
                if not sym or not subj or not ex_raw or ex_raw == "-":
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
                total += len(ca_rows)
                major += sum(x[4] for x in ca_rows)
        except Exception as exc:
            msg = f"NSE Corporate Actions sync failed ({ca_from}..{ca_to}): {type(exc).__name__}: {exc}"
            print(f"[SYNC WARN] {msg}", file=sys.stderr)
            warnings_out.append(msg)
        if len(wins) > 1:
            time.sleep(DOWNLOAD_PACE_SEC)
    if total:
        print(f"[SYNC] Official NSE Corporate Actions ({len(wins)} window(s)): {total} rows ({major} major)")
    new_oldest = conn.execute("SELECT MIN(ex_dt) FROM corp_actions").fetchone()[0]
    if new_oldest is None or (today - date.fromisoformat(new_oldest)).days < CA_MIN_HISTORY_DAYS:
        warnings_out.append(
            f"corp_actions history starts {new_oldest or 'nowhere'}: Engines #3/#4 need ~5 years of bonus/split data. "
            "Copy the full trading_upstox.db to this VPS (preferred) or rerun later."
        )
    return warnings_out


def _sync_nse_symbol_changes(conn: sqlite3.Connection, sess: requests.Session) -> list[str]:
    """Weekly refresh of NSE's official symbol-change list into symbol_renames (atomic file, never shrinks the table).

    Every listed old -> new pair is stored; a pair the exact-paisa detector already found is kept as it is.
    canonical_sym is then recomputed for every row so chains (IBULISL -> YAARII -> YAARI) resolve to the newest name.
    """
    warnings_out: list[str] = []
    age = (time.time() - SYMBOL_CHANGE_PATH.stat().st_mtime) / 86400.0 if SYMBOL_CHANGE_PATH.exists() else None
    if age is None or age >= SYMBOL_CHANGE_MAX_AGE_DAYS:
        try:
            r = _http_get_with_retry(sess, SYMBOL_CHANGE_URL, timeout=20)
            text = r.content.decode("utf-8-sig", "replace") if r.status_code == 200 else ""
            if r.status_code == 200 and "OLD SYMBOL" in text[:300].upper() and text.count("\n") >= 500:
                tmp_p = SYMBOL_CHANGE_PATH.with_suffix(".csv.tmp")
                tmp_p.write_bytes(r.content)
                tmp_p.replace(SYMBOL_CHANGE_PATH)
                print(f"[SYNC] Official NSE Symbol-Change List refreshed ({text.count(chr(10)) - 1} renames)")
            else:
                msg = f"NSE Symbol-Change List refresh rejected: HTTP {r.status_code}; using cached copy"
                print(f"[SYNC WARN] {msg}", file=sys.stderr)
                warnings_out.append(msg)
        except Exception as exc:
            msg = f"NSE Symbol-Change List refresh failed: {type(exc).__name__}: {exc}; using cached copy"
            print(f"[SYNC WARN] {msg}", file=sys.stderr)
            warnings_out.append(msg)
    if not SYMBOL_CHANGE_PATH.exists():
        return warnings_out
    pairs: dict[str, tuple[str, str]] = {}
    for raw in csv.DictReader(io.StringIO(SYMBOL_CHANGE_PATH.read_text(encoding="utf-8-sig", errors="replace"))):
        row = {(k or "").strip().upper(): (v or "").strip() for k, v in raw.items()}
        old, new = row.get("OLD SYMBOL", "").upper(), row.get("NEW SYMBOL", "").upper()
        try:
            eff = datetime.strptime(row.get("EFFECTIVE DATE", "").title(), "%d-%b-%Y").strftime("%Y-%m-%d")
        except ValueError:
            continue
        if old and new and old != new and (old not in pairs or eff > pairs[old][1]):
            pairs[old] = (new, eff)
    known = {r[0] for r in conn.execute("SELECT old_sym FROM symbol_renames").fetchall()}
    todo = {o: v for o, v in pairs.items() if o not in known}
    last_close: dict[str, tuple[str, float]] = {}
    if todo:
        ph = ",".join("?" * len(todo))
        for sym, last, close in conn.execute(
            f"SELECT e.symbol, e.dt, e.close FROM eod_bhav e JOIN (SELECT symbol, MAX(dt) AS dt FROM eod_bhav "
            f"WHERE symbol IN ({ph}) GROUP BY symbol) m ON e.symbol = m.symbol AND e.dt = m.dt",
            list(todo),
        ).fetchall():
            last_close[sym] = (last, float(close))
    rows = [
        (old, new, new, last_close.get(old, (eff, 0.0))[0], eff, last_close.get(old, (eff, 0.0))[1])
        for old, (new, eff) in todo.items()
    ]
    if rows:
        conn.executemany("INSERT OR IGNORE INTO symbol_renames VALUES (?,?,?,?,?,?)", rows)
    direct = dict(conn.execute("SELECT old_sym, new_sym FROM symbol_renames").fetchall())

    def _resolve(sym: str) -> str:
        seen = {sym}
        while sym in direct and direct[sym] not in seen:
            sym = direct[sym]
            seen.add(sym)
        return sym

    conn.executemany("UPDATE symbol_renames SET canonical_sym = ? WHERE old_sym = ?", [(_resolve(o), o) for o in direct])
    conn.commit()
    if rows:
        print(f"[SYNC] symbol_renames: +{len(rows)} official NSE renames ({len(direct)} total)")
    return warnings_out


def sync_recent_days(conn: sqlite3.Connection, lookback_days: int = GAP_RETRY_LOOKBACK_DAYS) -> list[str]:
    """Fetch Official NSE Holiday Calendar, Cash & F&O Bhavcopy, ETF Master, and Corporate Actions.

    FAIL-LOUD, GAP-PROOF & POLITE DESIGN:
    - Syncs official NSE CM Holiday Calendar first (skips holiday downloads & prevents holiday false alarms).
    - Retries ANY missing non-holiday weekday in the last 90 calendar days until downloaded (never drops after 7d!).
    - Caches ONLY confirmed past (d < today) 404/holiday-duplicate dates in nse_non_sessions; network/HTTP/corrupt
      errors are NEVER cached so they automatically retry on every future run!
    - Checks recent 14 days of weekends (Sat/Sun) so NSE special weekend sessions are NEVER missed.
    - Retries missing F&O Bhavcopy for EVERY Cash trading day in the last 90 days!
    """
    from concurrent.futures import ThreadPoolExecutor

    warnings_out: list[str] = []
    today = datetime.now(IST).date()
    today_iso = today.strftime("%Y-%m-%d")
    sess = requests.Session()

    # 0. Sync Official NSE CM Holiday Calendar (when empty, >= 30d old, or current year not yet cached)
    hol_meta = conn.execute("SELECT COUNT(*), MAX(updated_at) FROM nse_holidays").fetchone()
    hol_cur_yr = conn.execute("SELECT COUNT(*) FROM nse_holidays WHERE dt LIKE ?", (f"{today.year}-%",)).fetchone()[0]
    hol_needs_sync = (hol_meta[0] == 0) or (hol_cur_yr == 0)
    if not hol_needs_sync and hol_meta[1]:
        try:
            hol_needs_sync = (today - date.fromisoformat(hol_meta[1][:10])).days >= HOLIDAY_REFRESH_MAX_AGE_DAYS
        except ValueError:
            hol_needs_sync = True
    if hol_needs_sync:
        try:
            r_h = _http_get_with_retry(sess, HOLIDAY_URL, timeout=15)
            if r_h.status_code == 200:
                cm_list = r_h.json().get("CM", [])
                h_rows = []
                for item in cm_list:
                    raw_dt = (item.get("tradingDate") or "").strip()
                    desc = (item.get("description") or "").strip() or "NSE Trading Holiday"
                    if not raw_dt:
                        continue
                    # Skip Muhurat / special evening sessions (e.g. Diwali Laxmi Pujan*) from full-holiday list
                    if (
                        str(item.get("morning_session") or "").strip().lower() == "open"
                        or str(item.get("evening_session") or "").strip().lower() == "open"
                        or "muhurat" in desc.lower()
                        or "laxmi pujan" in desc.lower()
                        or "*" in desc
                    ):
                        continue
                    try:
                        iso_h = datetime.strptime(raw_dt, "%d-%b-%Y").strftime("%Y-%m-%d")
                    except ValueError:
                        continue
                    h_rows.append((iso_h, desc, today_iso))
                if len(h_rows) >= 5:
                    conn.executemany("INSERT OR REPLACE INTO nse_holidays VALUES (?,?,?)", h_rows)
                    conn.commit()
                    print(f"[SYNC] Official NSE CM Holiday Calendar: {len(h_rows)} holidays cached")
                else:
                    msg = f"NSE Holiday Calendar sync returned suspiciously few rows ({len(h_rows)})"
                    print(f"[SYNC WARN] {msg}", file=sys.stderr)
                    warnings_out.append(msg)
            else:
                msg = f"NSE Holiday Calendar sync failed: HTTP {r_h.status_code}"
                print(f"[SYNC WARN] {msg}", file=sys.stderr)
                warnings_out.append(msg)
        except Exception as exc:
            msg = f"NSE Holiday Calendar sync failed: {type(exc).__name__}: {exc}"
            print(f"[SYNC WARN] {msg}", file=sys.stderr)
            warnings_out.append(msg)

    holidays_set = set(_load_holidays_map(conn).keys())
    non_sessions_set = _load_non_sessions_set(conn)
    existing_cash = {r[0] for r in conn.execute("SELECT DISTINCT dt FROM eod_bhav").fetchall()}
    existing_fo = {r[0] for r in conn.execute("SELECT DISTINCT dt FROM fo_fut").fetchall()}

    cash_lookback = 190 if len(existing_cash) < 120 else max(lookback_days, GAP_RETRY_LOOKBACK_DAYS)
    if len(existing_cash) < 120:
        print(f"[BOOTSTRAP] Fresh DB ({len(existing_cash)} days) — fetching last {cash_lookback} calendar days of NSE Cash Bhavcopy ({DOWNLOAD_WORKERS} polite workers)...")

    # Check ALL missing weekdays in last 90d (or 190d bootstrap) + weekends in last 14d (for special sessions)!
    # Confirmed past 404/holidays are in nse_non_sessions, so normal daily runs fetch ONLY today (1 request!).
    cash_dates: list[date] = []
    for o in range(cash_lookback, -1, -1):
        d = today - timedelta(days=o)
        iso = d.strftime("%Y-%m-%d")
        if iso in existing_cash or iso in holidays_set or iso in non_sessions_set:
            continue
        if d.weekday() >= 5 and o > WEEKEND_LOOKBACK_DAYS and len(existing_cash) >= 120:
            continue
        cash_dates.append(d)

    def _fetch_cash(d: date) -> tuple[str, list[tuple], str | None, str | None]:
        iso = d.strftime("%Y-%m-%d")
        url = CASH_URL.format(ddmmyyyy=d.strftime("%d%m%Y"))
        worker_sess = requests.Session()
        try:
            if len(cash_dates) > 2:
                time.sleep(DOWNLOAD_PACE_SEC)
            r = _http_get_with_retry(worker_sess, url, timeout=15)
            if r.status_code == 404:
                # Only cache as confirmed non-session if strictly in the past (d < today)!
                return iso, [], None, ("HTTP_404" if d < today else None)
            if r.status_code != 200:
                return iso, [], f"Cash Bhavcopy {iso}: HTTP {r.status_code}", None
            if "SYMBOL" not in r.text[:250]:
                return iso, [], f"Cash Bhavcopy {iso}: unexpected response body (NSE block/HTML?)", None
            rows_by_sym: dict[str, tuple] = {}
            for raw in csv.DictReader(io.StringIO(r.text)):
                row = {k.strip(): (v.strip() if v else "") for k, v in raw.items() if k}
                d1 = row.get("DATE1", "").strip()
                if d1:
                    try:
                        if datetime.strptime(d1, "%d-%b-%Y").date() != d:
                            return iso, [], None, ("HOLIDAY_DUP" if d < today else None)
                    except ValueError:
                        if d1.upper() != d.strftime("%d-%b-%Y").upper():
                            return iso, [], None, ("HOLIDAY_DUP" if d < today else None)
                ser = row.get("SERIES")
                if ser not in ("EQ", "BE"):
                    continue
                sym = row["SYMBOL"]
                if sym in rows_by_sym and rows_by_sym[sym][2] == "EQ" and ser != "EQ":
                    continue
                rows_by_sym[sym] = (
                    iso, sym, ser,
                    _f(row.get("PREV_CLOSE")), _f(row.get("OPEN_PRICE")),
                    _f(row.get("HIGH_PRICE")), _f(row.get("LOW_PRICE")),
                    _f(row.get("CLOSE_PRICE")), _f(row.get("AVG_PRICE")),
                    _i(row.get("TTL_TRD_QNTY")), _f(row.get("TURNOVER_LACS")),
                    _i(row.get("NO_OF_TRADES")), _i(row.get("DELIV_QTY")),
                    _f(row.get("DELIV_PER")),
                )
            rows = list(rows_by_sym.values())
            if len(rows) < MIN_CASH_ROWS:
                return (
                    iso,
                    [],
                    f"Cash Bhavcopy {iso}: rejected truncated/corrupt file ({len(rows)} < {MIN_CASH_ROWS} EQ+BE rows)",
                    None,
                )
            return iso, rows, None, None
        except Exception as exc:
            return iso, [], f"Cash Bhavcopy {iso}: {type(exc).__name__}: {exc}", None
        finally:
            worker_sess.close()

    if cash_dates:
        with ThreadPoolExecutor(max_workers=DOWNLOAD_WORKERS) as ex:
            for iso, rows, err, non_sess_rsn in ex.map(_fetch_cash, cash_dates):
                if err:
                    print(f"[SYNC ERROR] {err}", file=sys.stderr)
                    warnings_out.append(err)
                elif rows:
                    conn.executemany(
                        "INSERT OR REPLACE INTO eod_bhav VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        rows,
                    )
                    conn.execute("DELETE FROM nse_non_sessions WHERE dt = ?", (iso,))
                    existing_cash.add(iso)
                    print(f"[SYNC] Cash Bhavcopy {iso}: {len(rows)} rows")
                elif non_sess_rsn:
                    conn.execute(
                        "INSERT OR IGNORE INTO nse_non_sessions VALUES (?,?,?)",
                        (iso, non_sess_rsn, today_iso),
                    )
        conn.commit()

    # F&O Bhavcopy: retry EVERY Cash trading date in last 90 calendar days that is missing from fo_fut!
    fo_cut_iso = (today - timedelta(days=max(lookback_days, GAP_RETRY_LOOKBACK_DAYS))).strftime("%Y-%m-%d")
    fo_dates = sorted(
        date.fromisoformat(iso)
        for iso in existing_cash
        if iso >= fo_cut_iso and iso not in existing_fo
    )
    for d in fo_dates:
        iso = d.strftime("%Y-%m-%d")
        url = FO_URL.format(yyyymmdd=d.strftime("%Y%m%d"))
        try:
            if len(fo_dates) > 2:
                time.sleep(DOWNLOAD_PACE_SEC)
            r = _http_get_with_retry(sess, url, timeout=15)
            if r.status_code == 404:
                continue  # Normal on unscheduled holiday or pre-upload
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
            if len(out) >= MIN_FO_ROWS:
                conn.executemany(
                    "INSERT OR REPLACE INTO fo_fut VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    out,
                )
                conn.commit()
                print(f"[SYNC] F&O Exclusion List {iso}: {len(out)} symbols")
            else:
                msg = f"F&O Bhavcopy {iso}: rejected truncated/corrupt file ({len(out)} < {MIN_FO_ROWS} STF/IDF symbols)"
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
            r = _http_get_with_retry(sess, ETF_URL, timeout=15)
            lines_etf = r.text.splitlines() if r.status_code == 200 else []
            if r.status_code == 200 and "Symbol" in r.text[:250] and (len(lines_etf) - 1) >= MIN_ETF_ROWS:
                ETF_MASTER_PATH.parent.mkdir(parents=True, exist_ok=True)
                tmp_p = ETF_MASTER_PATH.with_suffix(".csv.tmp")
                tmp_p.write_bytes(r.content)
                tmp_p.replace(ETF_MASTER_PATH)
                print(f"[SYNC] Official NSE ETF Master refreshed ({len(lines_etf)-1} ETFs)")
            else:
                msg = f"ETF Master refresh rejected: HTTP {r.status_code} ({max(0, len(lines_etf)-1)} < {MIN_ETF_ROWS} ETFs); using cached copy ({etf_age_days:.0f}d old)"
                print(f"[SYNC WARN] {msg}", file=sys.stderr)
                warnings_out.append(msg)
        except Exception as exc:
            msg = f"ETF Master refresh failed: {type(exc).__name__}: {exc}; using cached copy ({etf_age_days:.0f}d old)"
            print(f"[SYNC WARN] {msg}", file=sys.stderr)
            warnings_out.append(msg)

    warnings_out += _sync_corp_actions(conn, sess, today)
    warnings_out += _sync_nse_symbol_changes(conn, sess)
    sess.close()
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
    amihud_max: float | None = 1.0,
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
    holidays_map = _load_holidays_map(conn)
    non_sessions_set = _load_non_sessions_set(conn)
    # Load last ~200 trading days for exact EMA50 convergence, ATR14, 120d High, and 30d correlation
    latest_dt = as_of_dt or conn.execute("SELECT MAX(dt) FROM eod_bhav").fetchone()[0]
    if not latest_dt:
        conn.close()
        raise RuntimeError("eod_bhav table is empty — run without --no-fetch to download NSE Bhavcopy.")

    # GUARD #4: Live Holiday + Cash Bhavcopy Freshness Check — NEVER silently trade yesterday's stale data!
    if live_mode and as_of_dt is None:
        now_ist = datetime.now(IST)
        today_ist_iso = now_ist.date().strftime("%Y-%m-%d")
        if today_ist_iso in holidays_map and latest_dt < today_ist_iso and not allow_stale:
            conn.close()
            h_msg = (
                f"🏖️ NSE TRADING HOLIDAY TODAY ({today_ist_iso}: {holidays_map[today_ist_iso]}) — "
                "Market closed, skipping daily scan (no new Buy orders)."
            )
            print(h_msg)
            _send_telegram_if_configured(h_msg)
            return
        expected_iso = _expected_nse_date(now_ist, set(holidays_map.keys())).strftime("%Y-%m-%d")
        if latest_dt < expected_iso:
            conn.close()
            alert = [
                "=" * 88,
                f"🛑 STALE DATA GUARD BLOCKED SCAN | DB Latest: {latest_dt} | Expected: {expected_iso}",
                "Today's NSE Cash Bhavcopy is NOT in SQLite (unscheduled holiday, delayed upload, or download failed).",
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

    # GUARD #5: Missing-Day Gap Audit — NEVER silently tolerate a missing weekday hole inside the last 60 days!
    recent_gaps, older_gaps, fo_gaps = _detect_missing_gaps(conn, latest_dt, holidays_map, non_sessions_set)
    if recent_gaps:
        g_txt = ", ".join(recent_gaps)
        if live_mode and as_of_dt is None and not allow_stale:
            conn.close()
            alert = [
                "=" * 88,
                f"🛑 MISSING-DAY GAP GUARD BLOCKED SCAN | Unexplained Missing Cash Date(s) (last {GAP_BLOCK_DAYS}d): {g_txt}",
                "These weekdays are missing from eod_bhav and NOT confirmed in nse_holidays / nse_non_sessions.",
                "Missing days corrupt EMA20, ATR14, DelivX & Amihud! Fix NSE sync (or pass --allow-stale to override).",
            ]
            if sync_warnings:
                alert.append("\n[SYNC ERRORS REPORTED]:")
                alert.extend(f"  - {w}" for w in sync_warnings)
            alert.append("=" * 88)
            msg = "\n".join(alert)
            print(msg, file=sys.stderr)
            _send_telegram_if_configured(msg)
            raise SystemExit(2)
        sync_warnings.append(f"MISSING CASH TRADING DAY GAP (last {GAP_BLOCK_DAYS}d): {g_txt}")
    if older_gaps:
        sync_warnings.append(f"OLDER MISSING CASH DAY GAP ({GAP_BLOCK_DAYS+1}-{GAP_WARN_DAYS}d): {', '.join(older_gaps)}")
    if fo_gaps:
        sync_warnings.append(f"MISSING F&O BHAVCOPY DATE(S) (last 30 sessions): {', '.join(fo_gaps[-5:])}")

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

    # Load BOTH EQ and BE series for continuous rolling indicators (fixes BE->EQ gap corruption!)
    # Include prev_close so live auto-rename stitching works with 0-day delay even for brand-new renames!
    df = pd.read_sql_query(
        """
        SELECT dt, symbol, series, prev_close, open, high, low, close, vwap,
               vol, turnover_lacs, trades, deliv_pct
        FROM eod_bhav
        WHERE series IN ('EQ', 'BE') AND dt >= ? AND dt <= ? AND close > 0 AND vol > 0 AND trades > 0
        ORDER BY dt, symbol
        """,
        conn,
        params=(min_dt, latest_dt),
    )

    # Auto-detect & stitch ticker renames (old_sym -> canonical_sym) so renamed stocks/ETFs keep 100%
    # uninterrupted 200d history AND pre-rename corporate actions match immediately (0-day delay!).
    ren_map, new_renames = _sync_and_load_rename_map(conn, df, latest_dt, persist=(as_of_dt is None))
    if new_renames:
        sync_warnings.append(
            "AUTO-DETECTED TICKER RENAME(S): "
            + ", ".join(f"{o}->{n} ({d})" for o, n, d in new_renames)
        )
    if ren_map:
        df["symbol"] = df["symbol"].map(lambda s: ren_map.get(s, s))
        # Map user-supplied --open positions if an open stock just renamed
        remapped_open: dict[str, tuple[float, int | None]] = {}
        for osym, oval in open_positions_map.items():
            csym = ren_map.get(osym, osym)
            if csym != osym:
                sync_warnings.append(f"OPEN POSITION RENAMED: mapped {osym} -> {csym}")
            remapped_open[csym] = oval
        open_positions_map = remapped_open
    df = (
        df.sort_values(["symbol", "dt", "series"], ascending=[True, True, False])
        .drop_duplicates(["symbol", "dt"], keep="first")
        .reset_index(drop=True)
    )

    # Load Official NSE Major Corporate Actions & canonicalize symbols so pre-rename CAs ALWAYS match!
    up_end = (date.fromisoformat(latest_dt) + timedelta(days=7)).strftime("%Y-%m-%d")
    ca_rows = conn.execute(
        "SELECT ex_dt, symbol, subject FROM corp_actions WHERE is_major = 1 AND ex_dt >= ? AND ex_dt <= ?",
        (min_dt, up_end),
    ).fetchall()
    major_ca_map: dict[tuple[str, str], str] = {}
    upcoming_ca_map: dict[str, list[tuple[str, str]]] = {}
    for ex_dt, csym, csubj in ca_rows:
        csym_c = ren_map.get(csym, csym) if ren_map else csym
        if ex_dt <= latest_dt:
            major_ca_map[(ex_dt, csym_c)] = csubj
        else:
            upcoming_ca_map.setdefault(csym_c, []).append((ex_dt, csubj))
    tot_ca_db = conn.execute("SELECT COUNT(*) FROM corp_actions WHERE is_major = 1").fetchone()[0]

    # GUARD #2: F&O Exclusion List Freshness & Row-Count Check — NEVER silently use an outdated/truncated F&O list!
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
        ren_map.get(r[0], r[0]) if ren_map else r[0]
        for r in conn.execute(
            "SELECT DISTINCT symbol FROM fo_fut WHERE dt = ? AND inst_type = 'STF'",
            (fo_dt,),
        ).fetchall()
    }
    conn.close()

    if len(fo_syms) < MIN_FO_STOCKS_SCAN and not allow_stale:
        msg = (
            f"🛑 CORRUPT F&O DATA GUARD BLOCKED SCAN: F&O list for {fo_dt} has only {len(fo_syms)} STF symbols "
            f"(< {MIN_FO_STOCKS_SCAN} minimum). Refusing to scan with incomplete F&O exclusion list!"
        )
        print(msg, file=sys.stderr)
        _send_telegram_if_configured(msg)
        raise SystemExit(2)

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
    # Amihud Illiquidity / Stealth Absorption Ratio (Yakov Amihud 2002): |ret_1d| / Turnover_Cr vs 20d stock median
    df["amihud"] = df["ret_1d"].abs() / (df["turnover_lacs"] / 100.0).replace(0, np.nan)
    df["amihud_med20"] = g["amihud"].transform(lambda s: s.shift(1).rolling(20, min_periods=15).median())
    df["amihud_ratio"] = df["amihud"] / df["amihud_med20"].replace(0, np.nan)
    rng = (df["high"] - df["low"]).replace(0, np.nan)
    df["close_pos"] = (df["close"] - df["low"]) / rng
    df["upper_wick"] = (df["high"] - np.maximum(df["open"], df["close"])) / rng

    today_all = df[df["dt"] == latest_dt].copy()
    today = today_all[today_all["series"] == "EQ"].copy()
    if len(today) < MIN_EQ_SCAN_ROWS and not allow_stale:
        msg = (
            f"🛑 CORRUPT CASH DATA GUARD BLOCKED SCAN: {latest_dt} has only {len(today)} EQ stocks "
            f"(< {MIN_EQ_SCAN_ROWS} minimum). Refusing to compute Breadth or Buy orders on incomplete Bhavcopy!"
        )
        print(msg, file=sys.stderr)
        _send_telegram_if_configured(msg)
        raise SystemExit(2)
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
    strat_lbl = (f"Engine #1 Champion v3 (U5+Amihud<={amihud_max:.1f}x | 6.5y audit: PF 4.67 / Win 70.4%)"
                 if amihud_max is not None else "Classic U5 (No Amihud | 6.5y audit: PF 2.79)")
    lines.append(f"NSE DAILY CASH SCANNER — {strat_lbl} | Date: {latest_dt} | Cap: ₹{tot_eq:,.0f}{mode_lbl}")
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
    lines.append(
        f"DB: {DB_PATH.name} | F&O Excluded: {len(fo_syms)} ({fo_dt}) | ETF Master: {len(etf_df)} ({etf_age_d:.1f}d old) | "
        f"NSE CorpActions: {tot_ca_db} major | Renames: {len(ren_map)} stitched"
    )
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
                alerts.append("🚨 INST. DELIVERY DUMP (hold>=2d) -> EXIT T+1 09:30")
            elif (cls / oentry - 1.0) >= 0.015 and r1 <= -1.5 and dx >= 1.5 and cls < vw and not bool(r["ca_flag"]):
                alerts.append("🚨 PROFIT DELIVERY DUMP (P2, hold>=2d) -> EXIT T+1 09:30")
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
        & (today["close"] >= 20.0)     # Exact parity with backtest: skips <₹20 penny/micro-unit ETFs (e.g. TATAGOLD)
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
        & (True if amihud_max is None else (today["amihud_ratio"].notna() & (today["amihud_ratio"] <= amihud_max)))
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
        amr = float(r["amihud_ratio"]) if pd.notna(r["amihud_ratio"]) else 9.99
        note = "OK" if pos_val >= 12_000 else "SMALL(<12k DP)"
        if cash_capped:
            note += " | Cash-Capped"
        if float(r["dist_ema20"]) <= 0.0:
            note += " | EMA20<=0%(A+)"
        if -15.0 <= d6m <= -5.0 and 1.5 <= float(r["deliv_ratio"]) <= 2.5:
            note += " | SweetSpot"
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
                "AmihudR": round(amr, 2),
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
    lines.append("\nExecution Rules for Tomorrow (Engine #1 Champion v3 — U5 + Amihud<=1.0x):")
    lines.append("  1. Entry: 09:30 AM Marketable Limit Buy (LTP+0.10%, <=MaxBuy). Skip if >8x news/circuit frenzy spike.")
    lines.append("  2. Pre-Buy Check: No Qtr Result/Board Meeting in next 3 days, Circuit >= 10%, Spread <= 0.15%.")
    lines.append("  3. On Fill: Immediately place the Broker Hard SL at Hard_SL. Use SL-M (market) if your broker has it:")
    lines.append("     an SL-Limit 0.3% below the trigger does NOT fill when the stock opens below it.")
    lines.append("     Every morning 09:15-09:20: if a stock opened below its Hard SL and the order is still pending,")
    lines.append("     sell it at market (the backtest exits at that open price).")
    lines.append("  4. Day-1 15:10 PM (M6): If Close < Intraday VWAP AND <= Entry - 1.0*ATR -> Exit INTRADAY (0.025% STT).")
    lines.append("  5. At Book50% (+2.2 ATR): Book 50% Qty & move the Broker Hard SL of the remaining 50% to Entry * 1.006!")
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
    p.add_argument("--no-amihud", action="store_true", help="Disable Amihud <= 1.0x Stealth Absorption filter (classic U5 mode)")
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
        sync_warns = sync_recent_days(conn, lookback_days=GAP_RETRY_LOOKBACK_DAYS)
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
        amihud_max=None if args.no_amihud else 1.0,
    )


if __name__ == "__main__":
    main()
