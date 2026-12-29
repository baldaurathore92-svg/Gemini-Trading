#!/usr/bin/env python3
"""Run daily_scanner_vps.py --no-fetch --date D for every trading day D in START..END of one scanner folder.

  python3 scan_all.py SCANNER_DIR PYTHON START END [WORKERS]

Each report goes to SCANNER_DIR/scans/D.txt (stdout, then stderr and the exit code), so a stopped run
resumes where it stopped. The ETF-master age line is dropped: it only shows the file's modification time.
"""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

FOLDER, PY, START, END = Path(sys.argv[1]).resolve(), os.path.abspath(sys.argv[2]), sys.argv[3], sys.argv[4]
WORKERS = int(sys.argv[5]) if len(sys.argv) > 5 else 8
OUT = FOLDER / "scans"


def scan(day: str) -> str:
    run = subprocess.run(
        [PY, "daily_scanner_vps.py", "--no-fetch", "--date", day, "--capital", "100000"],
        cwd=FOLDER, capture_output=True, text=True,
    )
    stdout = "\n".join(line for line in run.stdout.splitlines() if "ETF Master:" not in line)
    text = f"{stdout}\n--- stderr ---\n{run.stderr.strip()}\n--- exit {run.returncode} ---\n"
    tmp = OUT / f"{day}.tmp"
    tmp.write_text(text)
    tmp.replace(OUT / f"{day}.txt")
    return day


def main() -> None:
    OUT.mkdir(exist_ok=True)
    conn = sqlite3.connect(f"file:{FOLDER / 'data' / 'trading.db'}?mode=ro", uri=True)
    days = [r[0] for r in conn.execute(
        "SELECT DISTINCT dt FROM eod_bhav WHERE dt BETWEEN ? AND ? ORDER BY dt", (START, END))]
    conn.close()
    todo = [d for d in days if not (OUT / f"{d}.txt").exists()]
    print(f"[{FOLDER.name}] {len(days)} trading days, {len(todo)} to scan", flush=True)
    started = time.time()
    with ThreadPoolExecutor(WORKERS) as pool:
        for n, _ in enumerate(pool.map(scan, todo), 1):
            if n % 100 == 0:
                print(f"[{FOLDER.name}] {n}/{len(todo)} in {time.time() - started:.0f}s", flush=True)
    print(f"[{FOLDER.name}] done in {time.time() - started:.0f}s", flush=True)


if __name__ == "__main__":
    main()
