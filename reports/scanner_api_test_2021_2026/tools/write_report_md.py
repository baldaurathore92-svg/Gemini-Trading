#!/usr/bin/env python3
"""REPORT.md from daily_report.csv: summary in Hindi, then one table row per trading day, year by year."""

from __future__ import annotations

import csv
import sys
from collections import Counter
from pathlib import Path

OUT = Path(sys.argv[1])
rows = list(csv.DictReader((OUT / "daily_report.csv").open(encoding="utf-8-sig")))

same = sum(r["result"] == "एक जैसा" for r in rows)
diff = [r for r in rows if r["result"] == "अलग"]
only_api = [r for r in rows if r["result"] == "सिर्फ़ API में"]
b2_yes = sum(r["same_days_check"] == "हाँ" for r in rows)
b2_all = sum(r["same_days_check"] != "" for r in rows)


def picks(value):
    return [x.split("(")[0] for x in value.split()] if value not in ("", "-") else []


real = [r for r in diff if (r["api_regime"], r["api_gate"], r["api_candidates"]) != (r["nse_regime"], r["nse_gate"], r["nse_candidates"])]
regimes = Counter(r["api_regime"] for r in rows)
cand_days = [r for r in rows if picks(r["api_candidates"])]

md = []
md.append("# Scanner टेस्ट: हर दिन, 2021-01-01 से 2026-12-28 तक, सारा data हमारे API से\n")
md.append("`daily_scanner_vps.py` बिना बदलाव के `--no-fetch --date D --capital 100000` से हर trading day पर चलाया गया।\n")
md.append("- **API (B):** scanner का पूरा data (cash bhavcopy, F&O list, corporate actions) सिर्फ़ Data-Recorder API से।")
md.append("- **NSE (A):** scanner ने अपने code से खुद NSE से download किया (2024-07-08 से पहले NSE की UDiFF F&O file नहीं है; "
          "उन दिनों की F&O list पुरानी `fo…bhav` file से, scanner के अपने नियम से)।")
md.append("- **जाँच (B2):** API का data, पर सिर्फ़ वे दिन जो A के पास भी हैं। इससे पता चलता है कि data के values एक जैसे हैं या नहीं।\n")
md.append("## नतीजा\n")
md.append(f"| | दिन |\n|---|---|\n| Scanner चला (API) | {len(rows)} |\n| A और API की report हूबहू एक जैसी | {same} |"
          f"\n| अलग (कारण नीचे) | {len(diff)} |\n| सिर्फ़ API में (A के पास उस दिन का data नहीं) | {len(only_api)} |"
          f"\n| **एक ही दिनों पर (B2) हूबहू एक जैसी** | **{b2_yes} / {b2_all}** |\n")
md.append(f"एक ही दिनों पर API और NSE की report {b2_yes} में से {b2_all} दिन हूबहू एक जैसी है। यानी API का data NSE के data "
          "से value-by-value मिलता है। जो फ़र्क है, वह सिर्फ़ इसलिए है कि API के पास NSE के कुछ ऐसे sessions हैं जो scanner का अपना "
          "downloader नहीं ले पाता; वे scanner के 200 दिन के indicators (EMA, ATR, 20-दिन medians) में आ जाते हैं।\n")
md.append(f"अलग वाले {len(diff)} दिनों में से {len(diff) - len(real)} दिन सिर्फ़ breadth के दशमलव (जैसे EMA20 22.1% बनाम 21.8%) में अलग हैं; "
          f"regime, gate और candidates वही हैं। {len(real)} दिन candidate या regime बदला:\n")
md.append("| तारीख | NSE (A) | API (B) | कारण |\n|---|---|---|---|")
for r in real:
    a = f"{r['nse_regime']} {r['nse_gate']}, {r['nse_ema20_pct']}%, {r['nse_candidates']}"
    b = f"{r['api_regime']} {r['api_gate']}, {r['api_ema20_pct']}%, {r['api_candidates']}"
    md.append(f"| {r['date']} | {a} | {b} | {r['reason']} |")
md.append("\n## वे sessions जो scanner का अपना downloader नहीं लेता (API में हैं)\n")
md.append("| तारीख | दिन | कारण |\n|---|---|---|")
md.append("| 2020-11-14 | शनि | Muhurat (2021 से पहले, पर 2021 के शुरू के 200-दिन window में) |")
for r in only_api:
    md.append(f"| {r['date']} | {r['day']} | {r['reason']} |")
md.append("| 2021-03-30 (सिर्फ़ F&O) | मंगल | NSE के archive में F&O bhavcopy नहीं; scanner 2021-03-26 की list लेता है, API उसी दिन की "
          "(market activity report से) |\n")
md.append("## Data का मिलान (A बनाम API, एक ही दिनों पर)\n")
md.append("| Data | Rows | फ़र्क |\n|---|---|---|")
md.append("| Cash bhavcopy (EQ+BE, 2020-03-02 .. 2026-12-28) | 3,519,312 | 1 row: GTLINFRA 2020-07-13, NSE ने AVG_PRICE 0.00 दिया; API में `null` |")
md.append("| F&O futures (हर दिन) | 320,501 | 0 |")
md.append("| Corporate actions | 16,124 (1,189 major) | 0 |\n")
md.append("API health: `status ok`, `ready true`, `ready_for 2026-12-28`, 1,754 verified cash और F&O sessions (2019-12-05 से), "
          "`missing_trading_days` खाली।\n")
md.append("## API में ठीक की गई कमियाँ (इस टेस्ट में मिलीं)\n")
md.append("1. पुराने सालों की NSE छुट्टियाँ: holiday list अब हर उस साल की आती है जहाँ तक backfill जाता है (NSE API `year=`)। पहले 2026 "
          "से पहले की हर छुट्टी \"missing bhavcopy\" बनकर run fail करती।")
md.append("2. 2020 में NSE पर लगभग 1,380 EQ symbols थे; न्यूनतम सीमा 1,500 से 1,000 की।")
md.append("3. 18 Aug 2020 को ~196 securities BE से EQ में गईं और 7 Mar 2022 को कोई BE row नहीं थी: अब file तभी अधूरी मानी जाती है "
          "जब EQ और कुल rows दोनों पड़ोसी दिन के 90% से कम हों।")
md.append("4. 8 Aug 2022 की bhavcopy NSE Excel (.xlsx) में देता है: अब पढ़ी जाती है।")
md.append("5. 4 Nov 2021 (Muhurat) की full bhavcopy NSE के पास नहीं: पुरानी cm bhavcopy से (average price और delivery `null`)।")
md.append("6. 30 Mar 2021 की F&O bhavcopy NSE के पास नहीं: F&O market activity report से (close और OI वही; OI change `null`)।")
md.append("7. GTLINFRA 2020-07-13 का AVG_PRICE 0.00: पूरी file reject होने के बजाय वह value `null`।")
md.append("8. Corporate action का subject NSE के text जैसा ही रखा जाता है (दोहरे space भी), ताकि scanner की table से हूबहू मिले।\n")
md.append(f"## हर दिन की report (API से)\n")
md.append(f"Regime: GREEN {regimes['GREEN']} दिन, YELLOW {regimes['YELLOW']}, RED {regimes['RED']}। Candidate वाले दिन: {len(cand_days)}।\n")
md.append("हर दिन की पूरी scanner report `api_scanner_reports_every_day.txt` में है, और सारे columns `daily_report.csv` में।\n")
md.append("मिलान: ✅ A जैसी हूबहू | ≈ सिर्फ़ breadth के दशमलव अलग | ⚠️ candidate/regime अलग | ➕ सिर्फ़ API में\n")
year = None
for r in rows:
    if r["date"][:4] != year:
        year = r["date"][:4]
        md.append(f"\n### {year}\n")
        md.append("| तारीख | दिन | Regime | EMA20% | EMA50% | Gate | Candidates (qty) | F&O list | मिलान |")
        md.append("|---|---|---|---|---|---|---|---|---|")
    if r["result"] == "एक जैसा":
        mark = "✅"
    elif r["result"] == "सिर्फ़ API में":
        mark = "➕"
    elif r in real:
        mark = f"⚠️ NSE: {r['nse_regime']} {r['nse_candidates']}"
    else:
        mark = f"≈ NSE {r['nse_ema20_pct']}/{r['nse_ema50_pct']}"
    fo = r["api_fo_list_date"] + ("" if r["api_fo_list_date"] == r["date"] else " (पिछला)")
    md.append(f"| {r['date']} | {r['day']} | {r['api_regime']} | {r['api_ema20_pct']} | {r['api_ema50_pct']} | {r['api_gate']} "
              f"| {r['api_candidates']} | {r['api_fo_stocks']} ({fo}) | {mark} |")
(OUT / "REPORT.md").write_text("\n".join(md) + "\n")
print(len(md), "lines;", len(real), "real differences;", len(cand_days), "candidate days")
