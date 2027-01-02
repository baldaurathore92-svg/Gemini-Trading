#!/usr/bin/env python3
"""Per-day comparison of the scanner's reports: A (its own NSE download), B (only the Data-Recorder API) and
B2 (the API's data restricted to the days A has). Writes daily_report.csv, REPORT.md and every B report.

  python3 daily_report.py FULL_DIR OUT_DIR START END
"""

from __future__ import annotations

import csv
import datetime as dt
import re
import sqlite3
import sys
from collections import Counter
from pathlib import Path

FULL, OUT = Path(sys.argv[1]), Path(sys.argv[2])
START, END = sys.argv[3], sys.argv[4]
OUT.mkdir(parents=True, exist_ok=True)
WEEKDAY = ["सोम", "मंगल", "बुध", "गुरु", "शुक्र", "शनि", "रवि"]

# Why A (the scanner's own download) has no data for a day that NSE and the API have.
MISSING_IN_A = {
    "2021-11-04": "Muhurat session; NSE के पास इस दिन की full bhavcopy नहीं (3 Nov की file देता है). API ने पुरानी cm bhavcopy से लिया",
    "2022-08-08": "NSE यह bhavcopy .csv नाम से Excel (.xlsx) में देता है; scanner उसे पढ़ नहीं पाता. API पढ़ता है",
}
FO_MISSING_IN_A = {
    "2021-03-30": "NSE के archive में इस दिन की F&O bhavcopy नहीं; API ने F&O market activity report से ली",
}


def parse(path: Path) -> dict:
    text = path.read_text()
    m = re.search(r"EMA20: ([\d.na]+)% \| EMA50: ([\d.na]+)% \| Regime: (\w+) \| Gate: (\w+)", text)
    picks = []
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if line.strip().startswith("Symbol") and "Type" in line:
            for row in lines[i + 1:]:
                if not row.strip() or row.startswith("Remaining"):
                    break
                f = row.split()
                if len(f) > 13:
                    picks.append({"symbol": f[0], "type": f[1], "close": f[2], "qty": f[6], "maxbuy": f[8],
                                  "strat_sl": f[9], "hard_sl": f[10], "target": f[12]})
    warnings = [l.strip()[2:] for l in lines if l.startswith("   - ")]
    exit_code = re.search(r"--- exit (\d+) ---", text)
    return {
        "text": text,
        "b20": m.group(1) if m else "",
        "b50": m.group(2) if m else "",
        "regime": m.group(3) if m else "",
        "gate": ("OPEN" if m.group(4) == "OPEN" else "CLOSED") if m else "",
        "picks": picks,
        "warnings": warnings,
        "exit": exit_code.group(1) if exit_code else "?",
    }


def fo_list(conn, day):
    """The F&O exclusion list the scanner uses for `day`: date and number of stock futures."""
    fo_dt = conn.execute("SELECT MAX(dt) FROM fo_fut WHERE dt <= ?", (day,)).fetchone()[0]
    n = conn.execute("SELECT COUNT(DISTINCT symbol) FROM fo_fut WHERE dt=? AND inst_type='STF'", (fo_dt,)).fetchone()[0]
    return fo_dt, n


def window(conn, day):
    return [r[0] for r in conn.execute(
        "SELECT DISTINCT dt FROM eod_bhav WHERE dt <= ? ORDER BY dt DESC LIMIT 200", (day,))]


def main() -> None:
    db = {k: sqlite3.connect(f"file:{FULL / k / 'data/trading.db'}?mode=ro", uri=True) for k in ("A", "B", "B2")}
    days = {k: {r[0] for r in c.execute("SELECT DISTINCT dt FROM eod_bhav WHERE dt BETWEEN ? AND ?", (START, END))}
            for k, c in db.items()}
    a_days_all = {r[0] for r in db["A"].execute("SELECT DISTINCT dt FROM eod_bhav")}
    rows, counts = [], Counter()
    all_b_reports = []
    for day in sorted(days["B"] | days["A"]):
        rep = {k: parse(FULL / k / "scans" / f"{day}.txt") for k in ("A", "B", "B2") if day in days[k]}
        b, a, b2 = rep.get("B"), rep.get("A"), rep.get("B2")
        weekday = WEEKDAY[dt.date.fromisoformat(day).weekday()]
        fo_b = fo_list(db["B"], day)
        if a is None:
            status = "सिर्फ़ API में"
            if day in MISSING_IN_A:
                reason = MISSING_IN_A[day]
            else:
                reason = "weekend का NSE special session; scanner सिर्फ़ सोम-शुक्र download करता है"
        elif a["text"] == b["text"]:
            status, reason = "एक जैसा", ""
        else:
            extra = [d for d in window(db["B"], day) if d not in a_days_all]
            causes = []
            if extra:
                causes.append("API के 200 दिन के window में A से ज़्यादा sessions: " + ", ".join(sorted(extra)))
            if fo_list(db["A"], day) != fo_b:
                causes.append(f"F&O list: A {fo_list(db['A'], day)[0]}, API {fo_b[0]}"
                              + (f" ({FO_MISSING_IN_A[fo_b[0]]})" if fo_b[0] in FO_MISSING_IN_A else ""))
            status = "अलग"
            reason = "; ".join(causes) or "?"
        b2_same = "" if a is None else ("हाँ" if b2 and b2["text"] == a["text"] else "नहीं")
        counts[status] += 1
        if b2_same:
            counts["B2 " + b2_same] += 1
        fmt = lambda r: "" if r is None else " ".join(f"{p['symbol']}({p['qty']})" for p in r["picks"]) or "-"
        rows.append({
            "date": day, "day": weekday,
            "api_regime": b["regime"], "api_ema20_pct": b["b20"], "api_ema50_pct": b["b50"], "api_gate": b["gate"],
            "api_candidates": fmt(b), "api_fo_list_date": fo_b[0], "api_fo_stocks": fo_b[1],
            "api_warnings": " | ".join(b["warnings"]),
            "nse_regime": a["regime"] if a else "", "nse_ema20_pct": a["b20"] if a else "",
            "nse_ema50_pct": a["b50"] if a else "", "nse_gate": a["gate"] if a else "",
            "nse_candidates": fmt(a), "result": status, "same_days_check": b2_same, "reason": reason,
        })
        all_b_reports.append(f"\n{'#' * 100}\n# {day} ({weekday})  [API]  मिलान: {status}"
                             + (f"  ({reason})" if reason else "") + f"\n{'#' * 100}\n" + b["text"])
    with (OUT / "daily_report.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    (OUT / "api_scanner_reports_every_day.txt").write_text("".join(all_b_reports))
    return rows, counts


if __name__ == "__main__":
    rows, counts = main()
    print(counts)
    print(Counter(r["date"][:4] + " " + r["result"] for r in rows))
    for r in rows:
        if r["result"] != "एक जैसा" or r["same_days_check"] == "नहीं":
            print(r["date"], r["result"], r["same_days_check"], r["reason"][:150])
