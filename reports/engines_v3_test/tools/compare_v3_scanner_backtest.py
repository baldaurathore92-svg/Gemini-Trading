#!/usr/bin/env python3
"""Does the live v3 scanner pick what the v3 backtest would signal, day by day?

  python3 compare_v3_scanner_backtest.py SCANS_DIR SIGNALS_JSON TRADING_DB START END OUT_CSV

Backtest signals: {date: ranked candidates} on gate-open days. Scanner: its picks (no open positions, ₹1L).
The scanner's first pick must be the backtest's #1; its second pick must be the next-ranked candidate whose
30-day correlation with the first is <= 0.55 (the scanner's own rule).
"""

from __future__ import annotations

import csv
import json
import re
import sqlite3
import sys
from collections import Counter
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(sys.argv[1]).resolve().parent))
import nse_symbols  # noqa: E402  (the scanner folder's copy)

SCANS, SIGNALS, DB, START, END, OUT = sys.argv[1:7]
signals = json.loads(Path(SIGNALS).read_text())["v3"]
conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
RENAMES = nse_symbols.load(conn)
days = [r[0] for r in conn.execute(
    "SELECT DISTINCT dt FROM eod_bhav WHERE dt BETWEEN ? AND ? ORDER BY dt", (START, END))]


def scanner(day):
    text = (Path(SCANS) / f"{day}.txt").read_text()
    gate = "OPEN" if re.search(r"Gate: OPEN", text) else "CLOSED"
    picks, lines = [], text.splitlines()
    for i, line in enumerate(lines):
        if line.strip().startswith("Symbol") and "Type" in line:
            for row in lines[i + 1:]:
                if not row.strip() or row.startswith("Remaining"):
                    break
                picks.append(nse_symbols.canonical_one(row.split()[0], day, RENAMES))  # NSE name -> newest name
    return gate, picks


def second_choice(day, ranked):
    """The scanner's rule for pick #2: next candidate with 30d close-return correlation <= 0.55 to pick #1."""
    if len(ranked) < 2:
        return None
    window = [r[0] for r in conn.execute(
        "SELECT DISTINCT dt FROM eod_bhav WHERE dt <= ? ORDER BY dt DESC LIMIT 31", (day,))][::-1]
    ph = ",".join("?" * len(ranked))
    px = pd.read_sql_query(
        "SELECT dt, symbol, close FROM eod_bhav WHERE dt >= ? AND dt <= ? "
        "AND series IN ('EQ','BE') AND close > 0 AND vol > 0 AND trades > 0",
        conn, params=[window[0], day],
    )
    px["symbol"] = nse_symbols.canonical(px["symbol"], px["dt"], RENAMES)
    px = px[px["symbol"].isin(ranked)].drop_duplicates(["dt", "symbol"], keep="last")
    px = px.pivot(index="dt", columns="symbol", values="close").pct_change(fill_method=None)
    for sym in ranked[1:]:
        c = px[sym].corr(px[ranked[0]]) if sym in px and ranked[0] in px else float("nan")
        if not (pd.notna(c) and c > 0.55):
            return sym
    return None


rows, counts = [], Counter()
for day in days:
    gate, picks = scanner(day)
    ranked = signals.get(day, [])
    expect = ranked[:1] + ([s] if (s := second_choice(day, ranked)) else []) if ranked else []
    same = picks == expect
    counts["same" if same else "different"] += 1
    if picks or ranked:
        counts["days with a signal"] += 1
    rows.append({"date": day, "scanner_gate": gate, "scanner_picks": " ".join(picks) or "-",
                 "backtest_ranked": " ".join(ranked[:6]) or "-", "backtest_expected_picks": " ".join(expect) or "-",
                 "match": "yes" if same else "NO"})
with open(OUT, "w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=list(rows[0]))
    w.writeheader()
    w.writerows(rows)
print(dict(counts))
for r in rows:
    if r["match"] == "NO":
        print(r)
