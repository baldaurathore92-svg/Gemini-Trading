#!/usr/bin/env python3
"""NSE symbol changes (renames) for the scanners and the backtest.

NSE renames a security now and then (AMIORG -> ACUTAAS on 2025-06-02, NETFSILVER -> SILVERBEES on 2022-05-10,
TATAMOTORS -> TMPV on 2025-10-24). The bhavcopy uses the name of each day, so one security has two histories,
and NSE lists all its corporate actions, old ones too, under the newest name. Without this module:
- indicators restart on the rename day (EMA50, ATR14, 20-day medians, 60-day return);
- a position held across a rename vanishes from the data and never exits;
- a split or demerger before the rename is not matched to the price history (it sits under the new name);
- an old ETF name is not in NSE's current ETF master, so the ETF counts as a stock.

`canonical()` maps every (symbol, date) to the security's newest NSE name, following chains
(IBULISL -> YAARII -> YAARI). A row keeps its name on and after the rename date, so a symbol NSE later gives to
another company is never merged. The table `symbol_renames` in trading.db holds NSE's list
(https://nsearchives.nseindia.com/content/equities/symbolchange.csv, source 'nse'); `refresh()` replaces it every
REFRESH_MAX_AGE_DAYS days and keeps the old list when NSE's answer looks wrong.

NSE's list misses some renames (SETFGOLD -> SBIGOLD and SETFNIF50 -> SBINIFTY50 on 2026-10-30, PHILIPCARB -> PCBL,
RUCHI -> PATANJALI). `detect()` adds those from the bhavcopy itself (source 'detected'): a symbol whose last day
is the session before another symbol's first day, where the new symbol's first PREV_CLOSE equals the old one's
last close to the paisa, and no other symbol ending that day has that close.

  python3 nse_symbols.py [--db data/trading.db]   # refresh NSE's list, detect, restore corporate actions
"""

from __future__ import annotations

import argparse
import collections
import csv
import io
import sqlite3
import time
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
import requests

SYMBOL_CHANGE_URL = "https://nsearchives.nseindia.com/content/equities/symbolchange.csv"
REFRESH_MAX_AGE_DAYS = 7
MIN_ROWS = 500  # NSE's list had 1,095 rows in Dec 2026; a much shorter answer is truncated or changed
HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Referer": "https://www.nseindia.com/",
}


COLUMNS = ["old_symbol", "new_symbol", "effective_dt", "company", "source", "fetched_ts"]


def ensure_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS symbol_renames (
            old_symbol TEXT NOT NULL, new_symbol TEXT NOT NULL, effective_dt TEXT NOT NULL,
            company TEXT, source TEXT NOT NULL, fetched_ts REAL NOT NULL,
            PRIMARY KEY (old_symbol, effective_dt)
        );
        """
    )
    have = [r[1] for r in conn.execute("PRAGMA table_info(symbol_renames)")]
    if have != COLUMNS:
        raise RuntimeError(
            f"symbol_renames has columns {have}, expected {COLUMNS}; "
            "drop that table (DROP TABLE symbol_renames) and run `python3 nse_symbols.py` again"
        )
    conn.commit()


def parse(text: str) -> list[tuple[str, str, str, str]]:
    """(old, new, effective ISO date, company) rows of NSE's symbolchange.csv; ValueError when it is not that file."""
    reader = csv.DictReader(io.StringIO(text))
    fields = {(f or "").strip().upper() for f in reader.fieldnames or []}
    if not {"OLD SYMBOL", "NEW SYMBOL", "EFFECTIVE DATE"} <= fields:
        raise ValueError(f"unexpected NSE symbol-change columns: {sorted(fields)}")
    out = {}
    for raw in reader:
        row = {(k or "").strip().upper(): (v or "").strip() for k, v in raw.items()}
        old, new = row["OLD SYMBOL"].upper(), row["NEW SYMBOL"].upper()
        if not old or not new or old == new:
            continue
        try:
            eff = datetime.strptime(row["EFFECTIVE DATE"].title(), "%d-%b-%Y").date().isoformat()
        except ValueError as exc:
            raise ValueError(f"NSE symbol-change date {row['EFFECTIVE DATE']!r} for {old} is not DD-MON-YYYY") from exc
        out[(old, eff)] = (old, new, eff, row.get("NAME OF THE COMPANY", ""))
    if len(out) < MIN_ROWS:
        raise ValueError(f"NSE symbol-change list has only {len(out)} rows; expected at least {MIN_ROWS}")
    return list(out.values())


def store(conn: sqlite3.Connection, rows: list[tuple[str, str, str, str]]) -> None:
    ensure_table(conn)
    now = time.time()
    with conn:  # the old list stays until the new one is complete; detected renames are kept
        conn.execute("DELETE FROM symbol_renames WHERE source = 'nse'")
        conn.execute("DELETE FROM symbol_renames WHERE old_symbol IN ({})".format(",".join("?" * len(rows))),
                     [r[0] for r in rows])  # NSE now lists one we detected: NSE's entry wins
        conn.executemany("INSERT INTO symbol_renames VALUES (?,?,?,?,'nse',?)", [(*r, now) for r in rows])


def refresh(conn: sqlite3.Connection, force: bool = False) -> list[str]:
    """Download NSE's list when it is missing or older than REFRESH_MAX_AGE_DAYS; return warnings."""
    ensure_table(conn)
    have, fetched = conn.execute("SELECT COUNT(*), MAX(fetched_ts) FROM symbol_renames WHERE source = 'nse'").fetchone()
    age_days = (time.time() - fetched) / 86400.0 if fetched else None
    if not force and have and age_days is not None and age_days < REFRESH_MAX_AGE_DAYS:
        return []
    try:
        r = requests.get(SYMBOL_CHANGE_URL, headers=HEADERS, timeout=20)
        if r.status_code != 200:
            raise RuntimeError(f"HTTP {r.status_code}")
        rows = parse(r.content.decode("utf-8-sig", "replace"))
        store(conn, rows)
        print(f"[SYNC] NSE symbol-change list refreshed ({len(rows)} renames)")
        return []
    except (requests.RequestException, RuntimeError, ValueError) as exc:
        kept = f"using the stored list ({have} renames, {age_days:.0f}d old)" if have else "no stored list"
        return [f"NSE symbol-change list refresh failed: {type(exc).__name__}: {exc}; {kept}"]


def load(conn: sqlite3.Connection) -> dict[str, list[tuple[str, str]]]:
    """{old symbol: [(effective date, new symbol), ...] sorted by date}; {} when the table is missing or empty.
    A symbol NSE renamed, gave to another company and renamed again has two entries."""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='symbol_renames'").fetchone():
        return {}
    out: dict[str, list[tuple[str, str]]] = {}
    for old, new, eff in conn.execute("SELECT old_symbol, new_symbol, effective_dt FROM symbol_renames ORDER BY effective_dt"):
        out.setdefault(old, []).append((eff, new))
    return out


def _next(symbol: str, day: str, renames: dict[str, list[tuple[str, str]]]) -> str | None:
    """The name `symbol` got at its first rename after `day`, or None."""
    for eff, new in renames.get(symbol, ()):
        if day < eff:
            return new
    return None


def canonical(symbols: pd.Series, dates: pd.Series, renames: dict[str, list[tuple[str, str]]]) -> pd.Series:
    """Each symbol as the security's newest NSE name: renamed while its date is before the rename date."""
    sym = symbols.astype(str).to_numpy(dtype=object).copy()
    if renames:
        dts = dates.astype(str).to_numpy(dtype=object)
        todo = np.flatnonzero(pd.Series(sym).isin(renames.keys()).to_numpy())
        for i in todo:
            sym[i] = canonical_one(sym[i], dts[i], renames)
    return pd.Series(sym, index=symbols.index)


def canonical_one(symbol: str, day: str, renames: dict[str, list[tuple[str, str]]]) -> str:
    for _ in range(10):  # chains are at most a few renames long
        new = _next(symbol, day, renames)
        if new is None:
            return symbol
        symbol = new
    return symbol


def detect(conn: sqlite3.Connection) -> list[tuple[str, str, str]]:
    """Add renames NSE's list misses, found from price continuity in eod_bhav; return the added ones."""
    ensure_table(conn)
    days = [r[0] for r in conn.execute("SELECT DISTINCT dt FROM eod_bhav ORDER BY dt")]
    if len(days) < 2:
        return []
    following = dict(zip(days, days[1:]))
    known_old = {r[0] for r in conn.execute("SELECT old_symbol FROM symbol_renames")}
    ends, starts = collections.defaultdict(list), collections.defaultdict(list)
    for sym, first, last in conn.execute("SELECT symbol, MIN(dt), MAX(dt) FROM eod_bhav GROUP BY symbol"):
        if last != days[-1]:
            ends[last].append(sym)
        if first != days[0]:
            starts[first].append(sym)
    added = []
    for last_day, olds in ends.items():
        first_day = following.get(last_day)
        news = starts.get(first_day or "", [])
        if not news:
            continue
        closes = collections.defaultdict(list)
        for sym, close in conn.execute(
            f"SELECT symbol, close FROM eod_bhav WHERE dt = ? AND symbol IN ({','.join('?' * len(olds))})",
            (last_day, *olds),
        ):
            closes[round(close, 2)].append(sym)
        for sym, prev_close in conn.execute(
            f"SELECT symbol, prev_close FROM eod_bhav WHERE dt = ? AND symbol IN ({','.join('?' * len(news))})",
            (first_day, *news),
        ):
            match = closes.get(round(prev_close, 2), []) if prev_close else []
            if len(match) == 1 and match[0] not in known_old and match[0] != sym:
                added.append((match[0], sym, first_day))
                known_old.add(match[0])
    with conn:
        conn.executemany(
            "INSERT OR IGNORE INTO symbol_renames VALUES (?,?,?,'prev_close continuity','detected',?)",
            [(*a, time.time()) for a in added],
        )
    return added


def master_symbols(names, master_path, renames: dict[str, list[tuple[str, str]]]) -> list[str]:
    """Names from an NSE master file (ETF list) as newest names. A name is valid on the day the file was
    downloaded, so a stale file's old name still maps forward, and a reused name is never mapped back."""
    day = datetime.fromtimestamp(master_path.stat().st_mtime).date().isoformat()
    return [canonical_one(str(x).strip(), day, renames) for x in names]


def orphan_corporate_actions(conn: sqlite3.Connection) -> list[tuple]:
    """Corporate actions NSE lists under a security's new name for a day it traded under an old name, as rows of
    the scanner's corp_actions table under that day's name (for tools that read raw names)."""
    renames = load(conn)
    if not renames:
        return []
    older: dict[str, list[tuple[str, str]]] = {}  # new symbol -> [(effective date, old symbol)]
    for old, hops in renames.items():
        for eff, new in hops:
            older.setdefault(new, []).append((eff, old))
    out = []
    for ex_dt, symbol, series, subject, is_major in conn.execute(
        "SELECT ex_dt, symbol, series, subject, is_major FROM corp_actions"
    ):
        name = symbol
        for _ in range(10):  # walk back to the name in use on the ex-date
            before = [(eff, old) for eff, old in older.get(name, []) if ex_dt < eff]
            if not before:
                break
            name = min(before)[1]  # the rename right after the ex-date
        if name != symbol and canonical_one(name, ex_dt, renames) == symbol:
            out.append((ex_dt, name, series, subject, is_major))
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", default=str(Path(__file__).resolve().parent / "data" / "trading.db"))
    args = ap.parse_args()
    conn = sqlite3.connect(args.db)
    for w in refresh(conn, force=True):
        print("[WARN]", w)
    added = detect(conn)
    print(f"[renames] {len(added)} detected beyond NSE's list" + "".join(f"\n   {o} -> {n} ({d})" for o, n, d in added))
    rows = orphan_corporate_actions(conn)
    with conn:
        conn.executemany("INSERT OR IGNORE INTO corp_actions VALUES (?,?,?,?,?)", rows)
    total = conn.execute("SELECT source, COUNT(*) FROM symbol_renames GROUP BY source").fetchall()
    print(f"[renames] symbol_renames: {dict(total)} | corporate actions under the ex-date name: {len(rows)}")
    conn.close()


if __name__ == "__main__":
    main()
