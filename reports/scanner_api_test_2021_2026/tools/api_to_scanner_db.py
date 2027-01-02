#!/usr/bin/env python3
"""Build daily_scanner_vps.py's data/trading.db from the Data-Recorder API instead of NSE.

  python3 api_to_scanner_db.py SCANNER_DIR --base http://127.0.0.1:8787 --token TOKEN --start 2026-06-22

Reads /v1/eod/health (refuses unless ready, or --allow-not-ready), then pages /v1/eod, /v1/fo/futures and
/v1/corp-actions, and writes the scanner's own tables (eod_bhav, fo_fut, corp_actions) with the scanner's
ensure_tables(), so the scanner runs unchanged with --no-fetch.
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

import requests


def pages(session, base, path, params, cursor_keys):
    """Every row of a cursor-paged endpoint."""
    params = dict(params, limit=50000)
    while True:
        response = session.get(base + path, params=params, timeout=120)
        response.raise_for_status()
        body = response.json()
        yield from body["rows"]
        if body["count"] < params["limit"]:
            return
        for name, key in cursor_keys.items():
            params[name] = body["next_after"][key]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("scanner_dir")
    parser.add_argument("--base", required=True)
    parser.add_argument("--token", required=True)
    parser.add_argument("--start", required=True)
    parser.add_argument("--end")
    parser.add_argument("--allow-not-ready", action="store_true")
    args = parser.parse_args()
    scanner_dir = Path(args.scanner_dir).resolve()
    sys.path.insert(0, str(scanner_dir))
    import daily_scanner_vps as sv

    session = requests.Session()
    session.headers["Authorization"] = f"Bearer {args.token}"
    health = session.get(args.base + "/v1/eod/health", timeout=60).json()
    print(f"[api] status={health['status']} ready={health['ready']} ready_for={health['ready_for']} "
          f"latest_trading_day={health['latest_trading_day']}")
    if not health["ready"] and not args.allow_not_ready:
        print("[api] EOD data is not ready for the latest trading day; not building the scanner database")
        return 2
    end = args.end or health["ready_for"]
    window = {"start": args.start, "end": end}

    db = scanner_dir / "data" / "trading.db"
    db.parent.mkdir(parents=True, exist_ok=True)
    db.unlink(missing_ok=True)
    conn = sqlite3.connect(db)
    sv.ensure_tables(conn)
    cash = [
        (r["trade_date"], r["symbol"], r["series"], r["prev_close"], r["open"], r["high"], r["low"], r["close"],
         r["avg_price"], r["tot_vol"], r["turnover_lacs"], r["no_of_trades"], r["deliv_qty"], r["deliv_pct"])
        for r in pages(session, args.base, "/v1/eod", window,
                       {"after_date": "trade_date", "after_symbol": "symbol", "after_series": "series"})
    ]
    conn.executemany("INSERT INTO eod_bhav VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", cash)
    futures = [
        (r["trade_date"], r["symbol"], r["inst_type"], r["near_expiry"], r["dte"], r["near_close"],
         r["underlying_close"] or 0.0, r["basis_pct"] or 0.0, r["near_oi"], r["near_oi_change"] or 0,
         r["total_oi"], r["total_oi_change"] or 0, r["rollover_pct"])
        for r in pages(session, args.base, "/v1/fo/futures", window,
                       {"after_date": "trade_date", "after_symbol": "symbol", "after_inst_type": "inst_type"})
    ]
    conn.executemany("INSERT OR REPLACE INTO fo_fut VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", futures)
    actions = [
        (r["ex_date"], r["symbol"], r["series"] or "", r["subject"],
         1 if any(k in r["subject"].lower() for k in sv.MAJOR_CA_KEYS) else 0)
        for r in pages(session, args.base, "/v1/corp-actions", {"start": args.start},
                       {"after_date": "ex_date", "after_symbol": "symbol", "after_subject": "subject"})
    ]
    conn.executemany("INSERT OR REPLACE INTO corp_actions VALUES (?,?,?,?,?)", actions)
    conn.commit()
    conn.close()
    print(f"[api] wrote {len(cash):,} cash rows, {len(futures):,} futures rows, {len(actions):,} corporate actions "
          f"({args.start} .. {end}) to {db}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
