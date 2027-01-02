#!/usr/bin/env python3
"""Reference database A: daily_scanner_vps.py downloads NSE data with its own code, day by day.

  python3 scanner_own_download.py SCANNER_DIR FIRST_DAY LAST_DAY [PASSES]

The scanner's sync_recent_days() is called with its clock set to FIRST_DAY+190 days, then stepped 30 days
at a time to LAST_DAY, exactly as if it had run every month since 2020: its own cash parser, its own
UDiFF F&O parser and its own corporate-action request (its window is 45 days back, 15 ahead). A second
pass fills days a network error skipped.

NSE has no UDiFF F&O file before 2024-07-08, so the scanner itself cannot get an F&O list for older days.
For those days only, the older fo<DDMONYYYY>bhav file is parsed here with the scanner's own fo_fut row
rules (nearest expiry, total OI, rollover); its underlying price is 0, as the scanner stores a missing one.
Those days are listed in data/fo_old_format_days.txt.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import sqlite3
import sys
import time
import zipfile
from pathlib import Path

import requests

SCANNER = Path(sys.argv[1]).resolve()
FIRST, LAST = dt.date.fromisoformat(sys.argv[2]), dt.date.fromisoformat(sys.argv[3])
PASSES = int(sys.argv[4]) if len(sys.argv) > 4 else 2
sys.path.insert(0, str(SCANNER))
import daily_scanner_vps as sv  # noqa: E402

OLD_FO = "https://nsearchives.nseindia.com/content/historical/DERIVATIVES/{y}/{m}/fo{d}bhav.csv.zip"
REAL_DATETIME = sv.datetime


def clock_at(day: dt.date):
    class Clock(REAL_DATETIME):
        @classmethod
        def now(cls, tz=None):
            return REAL_DATETIME(day.year, day.month, day.day, 20, 0, tzinfo=sv.IST).astimezone(tz)

    return Clock


def scanner_sync(conn, day: dt.date, lookback: int) -> list[str]:
    sv.datetime = clock_at(day)
    try:
        return sv.sync_recent_days(conn, lookback_days=lookback)
    finally:
        sv.datetime = REAL_DATETIME


def get(url: str):
    for attempt in range(5):
        try:
            r = requests.get(url, headers=sv.HEADERS, timeout=30)
            if r.status_code in (200, 404):
                return r
        except requests.RequestException:
            pass
        time.sleep(3 * (attempt + 1))
    raise RuntimeError(f"NSE did not answer {url}")


def old_fo_rows(day: dt.date) -> list[tuple]:
    """fo_fut rows from the pre-UDiFF F&O file, grouped like sync_recent_days() groups UDiFF legs."""
    r = get(OLD_FO.format(y=day.year, m=day.strftime("%b").upper(), d=day.strftime("%d%b%Y").upper()))
    if r.status_code != 200 or len(r.content) <= 500:
        return []
    iso, grouped = day.isoformat(), {}
    with zipfile.ZipFile(io.BytesIO(r.content)) as zf, zf.open(zf.namelist()[0]) as f:
        for row in csv.DictReader(io.TextIOWrapper(f, encoding="utf-8", errors="ignore")):
            row = {k.strip(): (v or "").strip() for k, v in row.items() if k}
            if dt.datetime.strptime(row["TIMESTAMP"], "%d-%b-%Y").date() != day:
                return []  # another day's file
            itp = {"FUTSTK": "STF", "FUTIDX": "IDF"}.get(row.get("INSTRUMENT"))
            if not itp:
                continue
            exp = dt.datetime.strptime(row["EXPIRY_DT"], "%d-%b-%Y").date().isoformat()
            grouped.setdefault(row["SYMBOL"], []).append(
                (exp, itp, sv._f(row.get("CLOSE")) or 0.0, 0.0, sv._i(row.get("OPEN_INT")) or 0,
                 sv._i(row.get("CHG_IN_OI")) or 0)
            )
    out = []
    for sym, legs in grouped.items():
        legs.sort(key=lambda x: x[0])
        exp, itp, nc, sc, noi, noic = legs[0]
        dte = (dt.date.fromisoformat(exp) - day).days
        toi = sum(x[4] for x in legs)
        toic = sum(x[5] for x in legs)
        roll = (sum(x[4] for x in legs[1:]) / toi * 100.0) if toi > 0 else 0.0
        out.append((iso, sym, itp, exp, dte, nc, sc, 0.0, noi, noic, toi, toic, round(roll, 2)))
    return out


def main() -> None:
    db = SCANNER / "data" / "trading.db"
    db.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db)
    sv.ensure_tables(conn)
    # Steps already finished in an earlier run of this script (it may be stopped at any time).
    state = SCANNER / "data" / "build_state.txt"
    done = set(state.read_text().split()) if state.exists() else set()
    for n in range(PASSES):
        day, warnings = FIRST + dt.timedelta(days=190), []
        while True:
            step = f"{n + 1}:{day}"
            if step not in done:
                warnings += scanner_sync(conn, day, 190 if day == FIRST + dt.timedelta(days=190) else 35)
                with state.open("a") as f:
                    f.write(step + "\n")
                print(f"[pass {n + 1}] scanner clock {day}: {len(warnings)} warnings so far", flush=True)
            if day >= LAST:
                break
            day = min(day + dt.timedelta(days=30), LAST)
        print(f"[pass {n + 1}] done; warnings: {len(warnings)}", flush=True)
        for w in warnings[:40]:
            print("   ", w, flush=True)

    cash_days = [r[0] for r in conn.execute("SELECT DISTINCT dt FROM eod_bhav ORDER BY dt")]
    fo_days = {r[0] for r in conn.execute("SELECT DISTINCT dt FROM fo_fut")}
    old = []
    for iso in cash_days:
        if iso in fo_days:
            continue
        rows = old_fo_rows(dt.date.fromisoformat(iso))
        if rows:
            conn.executemany("INSERT OR REPLACE INTO fo_fut VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
            conn.commit()
            old.append(iso)
        else:
            print(f"[old F&O] {iso}: no F&O file", flush=True)
        time.sleep(0.3)
    (SCANNER / "data" / "fo_old_format_days.txt").write_text("".join(d + "\n" for d in old))
    print(f"[old F&O] {len(old)} days from the pre-UDiFF file", flush=True)
    for q in ("SELECT COUNT(DISTINCT dt), MIN(dt), MAX(dt), COUNT(*) FROM eod_bhav",
              "SELECT COUNT(DISTINCT dt), MIN(dt), MAX(dt), COUNT(*) FROM fo_fut",
              "SELECT COUNT(*), MIN(ex_dt), MAX(ex_dt), SUM(is_major) FROM corp_actions"):
        print(q.split("FROM")[1].strip(), conn.execute(q).fetchone(), flush=True)
    conn.close()


if __name__ == "__main__":
    main()
