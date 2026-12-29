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
  - `symbol_renames`: NSE की पूरी symbol-change list (`symbolchange.csv`, 1,084 नाम-बदलाव, `source = 'nse'`), और
    20 ऐसे नाम-बदलाव जो NSE की list में नहीं हैं (`source = 'detected'`)। कुल 301 हमारे data के समय में पड़ते हैं।
  - **NSE की list से छूटे 20 बदलाव** price continuity से पकड़े गए: किसी symbol का आख़िरी दिन ठीक अगले symbol के पहले दिन
    से पहले का session हो, और नए symbol का पहला PREV_CLOSE पुराने के आख़िरी close से पैसे तक मिले। जैसे SETFGOLD →
    SBIGOLD और SETFNIF50 → SBINIFTY50 (2026-10-30), PHILIPCARB → PCBL, RUCHI → PATANJALI, ICICIGOLD → GOLDIETF।
  - `corp_actions` में 716 actions उस नाम से भी जोड़े गए जो ex-date पर चल रहा था (62 बड़े)।
- **`nse_symbols.py`:** हर (symbol, date) को security के सबसे नए NSE नाम से जोड़ता है, chain समेत (IBULISL → YAARII →
  YAARI → IBULLSLTD)। नाम बदलने की तारीख से पहले की rows ही नए नाम पर जाती हैं, इसलिए NSE किसी पुराने नाम को
  बाद में दूसरी company को दे भी दे, तो वह नहीं जुड़ता।
- **एक ही नियम तीनों जगह:** `backtest_champion_v3.py`, `daily_scanner_vps.py` और `etf_w3_monthly_scanner.py`
  तीनों यही नियम लगाते हैं: rows, F&O list, corporate actions और ETF master, सब एक नाम पर।
- **Scanner क्या दिखाता है:** buy list में उस दिन का असली NSE नाम, जिससे order दिया जाता है।
- **Live sync:** scanner हर हफ़्ते NSE से नई list लेता है। गलत answer आए तो पुरानी list रहती है।
- **पुराना तरीका:** `--no-renames` से backtest पुराने तरीके से भी चलता है, तुलना के लिए।

## असर: अच्छे trades छूटे थे या नहीं?

ज़्यादा नहीं। नाम ठीक करने से 5 नए trades आए (2 मुनाफ़े, 3 घाटे) और 1 गलत trade हटा:

| | Renames के बिना | Renames के साथ |
|---|---|---|
| 2021–2026, ₹5L, v3: trades / win% / PF | 64 / 73.4% / 5.24 | **68 / 70.6% / 4.52** |
| Pure CAGR / Max DD | 12.88% / −4.73% | **12.31% / −4.73%** |
| 6% LiquidBees सहित CAGR | 19.26% | 18.43% |
| 70% v3 + 30% W3: CAGR / DD | 18.10% / −3.09% | 17.45% / −3.17% |
| 2023-03-22 .. 2026-12-28: trades / PF / CAGR | 57 / 5.81 / 19.06% | **61 / 4.88 / 18.12%** |
| W3 (offset 0) CAGR | 15.13% | 14.98% |

- **नए, मुनाफ़े वाले:** SBIGOLD +₹15,994 (target) और +₹585। SBI Gold ETF का नाम 2026-10-30 तक SETFGOLD था, जो आज की
  ETF list में नहीं, इसलिए वह stock माना जाता था और छूट जाता था।
- **नए, घाटे वाले:** AEGISLOG −₹13,664, GOLDADD −₹4,017 (पुराना नाम GOLDETFADD), SHYAMMETL −₹4,982।
- **हटा:** SETFNIF50 (+₹2,490)। यह SBI Nifty 50 ETF है, यानी equity ETF। v3 सिर्फ़ stocks और Gold/Silver ETF खरीदता है,
  इसलिए यह trade गलत था। पहले इसे stock मान लिया गया था।
- **वही trade, नया नाम:** SUVENPHAR अब COHANCE नाम से।

नए घाटों के बाद drawdown throttle (2 लगातार SL या −2% DD पर risk आधा) कुछ समय चालू रहा। इसलिए बाद के कुछ अच्छे
trades आधे आकार के बने, जैसे BHARTIHEXA (+₹24,582 की जगह +₹12,069) और KARURVYSYA (+₹10,643 की जगह +₹5,075)।
बाकी फ़र्क इसी छोटे equity path का है।

W3 में 16 दिन ETF का चुनाव बदला। ज़्यादातर ITIETF (पुराना नाम ICICITECH) जुड़ा, जो पहले दिखता ही नहीं था। CAGR लगभग वही रहा।

**नतीजा:** पुराने नंबर नाम-बदलाव की गलती से थोड़े अच्छे दिख रहे थे। नए, सही नंबर ही आगे की उम्मीद का आधार हैं।

## Live scanner बनाम backtest (renames के साथ, 2021-01-01 .. 2026-12-28)

| Engine | एक जैसे दिन |
|---|---|
| Engine #1 (v3): picks = backtest signal | **1,484 / 1,484** (72 दिन signal वाले) |
| Engine #2 (W3): Top-2 ETF और वज़न = backtest | **1,484 / 1,484** |

## Files
- `backtest_2021_2026_renames.txt`, `backtest_2023_window_renames.txt`: backtest का पूरा output
- `trades_2021_2026_renames.csv`: 68 trades
- `v3_scanner_vs_backtest_renames.csv`, `w3_scanner_vs_backtest_renames.csv`: हर दिन का मिलान
