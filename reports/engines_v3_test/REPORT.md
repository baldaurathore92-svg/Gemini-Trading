# Engine #1 (Champion v3) और Engine #2 (W3 ETF) का टेस्ट

> **नोट:** इस report के नंबर NSE symbol renames के बिना हैं। Renames के साथ सही नंबर `SYMBOL_RENAMES.md` में हैं:
> 2021–2026 पर v3 के 66 trades, PF 4.39, pure CAGR 11.86%; 70/30 मिश्रण 17.32% CAGR, drawdown −3.19%।

सारा data Data-Recorder API से है: 2020-03-02 से 2026-12-28 तक की cash bhavcopy, हर दिन की F&O list और corporate
actions। Backtest: `backtest_champion_v3.py`। Scanners: `daily_scanner_vps.py` (Engine #1) और
`etf_w3_monthly_scanner.py` (Engine #2)।

## 1. Gemini के नंबर बनाम हमारे data पर (उसी समय-खंड पर, 2023-03-22 .. 2026-12-28)

| | Gemini | हमारा टेस्ट |
|---|---|---|
| Engine #1 trades (₹5L) | 57 | **57** |
| Win% | 73.7% | **73.7%** |
| Profit factor | 5.85 | **5.81** |
| Pure CAGR | 20.42% | 19.06% |
| CAGR, LiquidBees 6% सहित | 25.90% | 24.44% |
| Max DD | −4.67% | −4.69% |
| Monte Carlo 95th लगातार SL | 4 | **4** |
| W3, 5 rebalance offsets का CAGR | 15.4% – 17.5% | 14.9% – 18.1% |
| W3 का Max DD | (नहीं बताया) | **−8.9% से −14.4%** |
| v3 और W3 का correlation | 0.048 | 0.067 |
| 70% v3 + 30% W3 CAGR | 23.54% | 21.90% |
| 70/30 Max DD | −2.98% | −3.28% |
| 70/30 Sharpe | 3.62 | 3.39 |

Trades, win% और PF लगभग वही हैं। CAGR थोड़ा कम है, क्योंकि हमारा समय-खंड 3.77 साल का है। Amihud filter से
v2 के मुकाबले PF 3.08 से 5.81 हुआ (70 trades से 57)।

Amihud के दो तरीके एक जैसे नतीजे देते हैं: पिछले 20 दिनों का median, या आज समेत 20 दिनों का median। Filter सिर्फ़
stocks पर लगाने से (ETF पर नहीं) PF 5.95 हुआ।

## 2. पूरे 6 साल पर (2021-01-01 .. 2026-12-28): 2021–2022 out-of-sample

| ₹5L | Trades | Win% | PF | Pure CAGR | Max DD |
|---|---|---|---|---|---|
| v3, 1x slippage | 64 | 73.4% | 5.24 | **12.88%** | −4.73% |
| v3, 3x slippage + ₹20 brokerage | 64 | 70.3% | 4.42 | 11.68% | −4.88% |
| v3, ₹1L | 61 | 73.8% | 5.04 | 12.07% | −4.75% |
| v2 (Amihud के बिना) | 81 | 64.2% | 3.01 | 10.51% | −5.28% |

| Portfolio (LiquidBees 6%) | CAGR | Max DD | Sharpe |
|---|---|---|---|
| 100% v3 | 19.26% | −4.65% | 3.04 |
| 100% W3 | 15.13% | −11.32% | 1.55 |
| 70% v3 + 30% W3 | 18.10% | **−3.09%** | 3.21 |

v3 का साल-दर-साल हिसाब (₹5L, pure):

| साल | Trades | Win% | Net ₹ |
|---|---|---|---|
| 2021 | 3 | 100% | +45,107 |
| 2022 | 4 | 50% | −114 |
| 2023 | 9 | 56% | −3,257 |
| 2024 | 22 | 73% | +1,16,957 |
| 2025 | 15 | 80% | +1,24,190 |
| 2026 | 11 | 82% | +1,97,212 |

ध्यान देने की बातें:
- 2021–2023 में 16 trades से सिर्फ़ +₹41,700 (₹5L पर) आए। लगभग सारा मुनाफ़ा 2024–2026 का है, जो वही समय है जिस पर
  नियम बनाए गए। 6 साल में 64 trades बहुत कम हैं; PF का अंदाज़ा इतने trades से पक्का नहीं होता।
- "LiquidBees सहित" CAGR में खाली cash पर रोज़ 6% सालाना जुड़ता है। 2021–2022 में असली liquid fund yield लगभग 3.5–4%
  थी, इसलिए उन सालों के नंबर ज़्यादा दिखते हैं।
- W3 का drawdown −8.5% से −14.5% तक जाता है; अकेले W3 चलाने पर यह डर ज़्यादा है।
- 70/30 blend का drawdown सबसे कम (−3.1%) है।

कम data (सिर्फ़ सोम–शुक्र के दिन, weekend sessions हटाकर) पर 2023–2026: v3 के 56 trades, 75% win, PF 5.80, DD −4.26%।
नतीजा लगभग वही है।

## 3. Live scanner बनाम backtest: हर दिन मिलान (2021-01-01 .. 2026-12-28, 1,484 दिन)

| Engine | एक जैसे दिन |
|---|---|
| Engine #1: scanner के picks = backtest के signal (#1, और correlation ≤ 0.55 वाला #2) | **1,484 / 1,484** (69 दिन signal वाले) |
| Engine #2: scanner के Top-2 ETF और उनका वज़न = backtest का चुनाव | **1,484 / 1,484** |

पहली बार W3 में 1 दिन (2021-12-31) अलग आया। उस दिन GOLDBEES का close 41.48 था और EMA50 41.4807, यानी फ़र्क 0.0007
रुपये का था। Scanner 200 दिनों से EMA50 निकालता था और backtest पूरे इतिहास से। अब दोनों scanners 400 sessions
लेते हैं (EMA50 का फ़र्क ~1e-7), और सारे दिन मिलते हैं।

## 4. API से live run (2026-12-28)

- नई DB: scanner ने API से 432 sessions (640 calendar days) लिए, 1 min 37 s में। अगले run में सिर्फ़ आख़िरी 10 दिन।
- Engine #1: YELLOW, gate बंद, कोई candidate नहीं। Live report पुराने DB की report से हूबहू मिली।
- Engine #2 (₹1.5L): PHARMABEES 43.6% (2,018 units), PVTBANIETF 39.3% (1,849 units), 17.2% LiquidBees में। ये Gemini
  के example से हूबहू मिलते हैं।
- Token न हो या गलत हो: `[SYNC ERROR]` दिखता है और scan नहीं चलता।

## Files

- `backtest_2023_window.txt`, `backtest_2021_2026.txt`, `backtest_2023_weekdays_only.txt`: backtest का पूरा output
- `trades_2021_2026.csv`: v3 के 64 trades (₹5L, 1x)
- `v3_scanner_vs_backtest.csv`, `w3_scanner_vs_backtest.csv`: हर दिन का मिलान
- `tools/`: मिलान की scripts
