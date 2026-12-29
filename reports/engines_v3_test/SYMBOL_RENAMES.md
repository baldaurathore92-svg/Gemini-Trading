# NSE symbol renames: `trading_upstox.db` और उसका असर

## समस्या

NSE कभी-कभी किसी stock या ETF का नाम बदलता है, जैसे AMIORG → ACUTAAS (2025-06-02), NETFSILVER → SILVERBEES
(2022-05-10) और TATAMOTORS → TMPV (2025-10-24)। Bhavcopy में हर दिन उस दिन का नाम होता है, इसलिए एक ही security
के दो अलग इतिहास बन जाते हैं। इसके अलावा NSE उसके सारे पुराने corporate actions नए नाम से दिखाता है। नतीजा:

- **Indicators टूटते हैं:** नाम बदलते दिन EMA50, ATR14, 20 दिन के medians और 60 दिन का return फिर शून्य से शुरू होते हैं।
- **खुली position गायब होती है:** backtest में नाम बदलने से पहले खरीदा stock data से गायब हो जाता है और कभी बिकता नहीं।
- **Split या demerger छूटता है:** नाम बदलने से पहले का action price इतिहास से नहीं जुड़ता, क्योंकि वह नए नाम से दर्ज है।
  ऐसे 62 बड़े actions मिले, जैसे AMIORG का split (2025-04-25), TATAMOTORS का demerger (2025-10-14) और HEG का
  split (2024-10-18)।
- **पुराने ETF को stock समझा जाता है:** पुराना ETF नाम NSE की आज की ETF list में नहीं होता। जैसे 2023-12-20 से पहले
  ICICITECH, ICICIBANKP, ICICISILVE; 2022-05-10 से पहले NETFSILVER, NETFPHARMA।

## इलाज

- **`trading_upstox.db`:** API data (2020-03-02 .. 2026-12-28) के साथ:
  - `symbol_renames`: NSE की पूरी symbol-change list (`symbolchange.csv`)। इसमें 1,084 नाम-बदलाव हैं, जिनमें से
    281 हमारे data के समय में पड़ते हैं।
  - `corp_actions` में 706 actions (62 बड़े) उस नाम से भी जोड़े गए जो ex-date पर चल रहा था।
- **`nse_symbols.py`:** हर (symbol, date) को security के सबसे नए NSE नाम से जोड़ता है, chain समेत (IBULISL → YAARII →
  YAARI → IBULLSLTD)। नाम बदलने की तारीख से पहले की rows ही नए नाम पर जाती हैं, इसलिए NSE किसी पुराने नाम को
  बाद में दूसरी company को दे भी दे, तो वह नहीं जुड़ता।
- **एक ही नियम तीनों जगह:** `backtest_champion_v3.py`, `daily_scanner_vps.py` और `etf_w3_monthly_scanner.py`
  तीनों यही नियम लगाते हैं: rows, F&O list, corporate actions और ETF master, सब एक नाम पर।
- **Scanner क्या दिखाता है:** buy list में उस दिन का असली NSE नाम, जिससे order दिया जाता है।
- **Live sync:** scanner हर हफ़्ते NSE से नई list लेता है। गलत answer आए तो पुरानी list रहती है।
- **पुराना तरीका:** `--no-renames` से backtest पुराने तरीके से भी चलता है, तुलना के लिए।

## असर: अच्छे trades छूटे थे या नहीं?

नहीं। नाम ठीक करने से कोई अच्छा trade वापस नहीं आया; उल्टा 2 नए **घाटे वाले** trades जुड़े:

| | Renames के बिना | Renames के साथ |
|---|---|---|
| 2021–2026, ₹5L, v3: trades / win% / PF | 64 / 73.4% / 5.24 | **66 / 71.2% / 4.39** |
| Pure CAGR / Max DD | 12.88% / −4.73% | **11.86% / −4.73%** |
| 6% LiquidBees सहित CAGR | 19.26% | 18.26% |
| 70% v3 + 30% W3: CAGR / DD | 18.10% / −3.09% | 17.32% / −3.19% |
| 2023-03-22 .. 2026-12-28: trades / PF / CAGR | 57 / 5.81 / 19.06% | **59 / 4.72 / 17.35%** |
| W3 (offset 0) CAGR | 15.13% | 14.98% |

Signal सिर्फ़ 3 दिन बदले:
- **2024-07-15, AEGISLOG:** नया trade, −₹13,664 (hard SL)। पहले नाम बदलने के बाद इसका इतिहास छोटा था, इसलिए यह चुना नहीं जाता था।
- **2024-12-10, SUVENPHAR:** अब COHANCE नाम से, वही trade।
- **2025-05-05, GOLDADD:** नया trade (पुराना नाम GOLDETFADD), −₹4,017। पहले यह ETF stock माना जाता था, इसलिए छूट जाता था।

उन दो घाटों के बाद drawdown throttle (2 लगातार SL या −2% DD पर risk आधा) कुछ समय चालू रहा। इसलिए बाद के कुछ अच्छे
trades आधे आकार के बने, जैसे BHARTIHEXA (+₹24,582 की जगह +₹12,069) और KARURVYSYA (+₹10,643 की जगह +₹5,075)।
बाकी फ़र्क इसी छोटे equity path का है।

W3 में 16 दिन ETF का चुनाव बदला। ज़्यादातर ITIETF (पुराना नाम ICICITECH) जुड़ा, जो पहले दिखता ही नहीं था। CAGR लगभग वही रहा।

**नतीजा:** पुराने नंबर नाम-बदलाव की गलती से थोड़े अच्छे दिख रहे थे। नए, सही नंबर ही आगे की उम्मीद का आधार हैं।

## Live scanner बनाम backtest (renames के साथ, 2021-01-01 .. 2026-12-28)

| Engine | एक जैसे दिन |
|---|---|
| Engine #1 (v3): picks = backtest signal | **1,484 / 1,484** (71 दिन signal वाले) |
| Engine #2 (W3): Top-2 ETF और वज़न = backtest | **1,484 / 1,484** |

## Files
- `backtest_2021_2026_renames.txt`, `backtest_2023_window_renames.txt`: backtest का पूरा output
- `trades_2021_2026_renames.csv`: 66 trades
- `v3_scanner_vs_backtest_renames.csv`, `w3_scanner_vs_backtest_renames.csv`: हर दिन का मिलान
