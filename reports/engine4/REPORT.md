# Engine #4: Mean Reversion (RSI-2 pullback) — टेस्ट रिपोर्ट

**नतीजा:** signal में असली दम है, पर **NSE delivery के charges उसे लगभग खा जाते हैं**। 2021–2026 में Engine #4 ने tax से
पहले सिर्फ़ ~10.8% सालाना कमाया, सबसे बड़ी गिरावट −16% रही। यह Nifty 50 (11.2%) से कम है। Engines #1–#3 के किसी भी
मिश्रण में इसे जोड़ने से नतीजा **खराब** हुआ। इसलिए इसे `run_all_engines_vps.py` में नहीं जोड़ा गया। Script research के
लिए रखी है।

सारे नंबर ₹5 लाख पर, tax से पहले, 2021-01-01 से 2026-12-28 तक के हैं। Charges वही हैं जो v3 में हैं, और खाली cash पर असली
LiquidBees ब्याज लगा है।

## 1. नियम (टेस्ट से पहले तय)
| | नियम |
|---|---|
| Universe | EQ stocks, 20 दिन का median turnover ≥ ₹25 Cr, भाव ≥ ₹50, कम-से-कम 220 दिन का इतिहास। F&O stocks भी शामिल। |
| Trend | Adjusted close अपने 200-दिन के औसत से ऊपर |
| Entry | RSI(2) < 10 (सबसे ज़्यादा oversold पहले), दिन में अधिकतम 2 नई खरीद, अगले दिन के open पर |
| Portfolio | अधिकतम 10 stocks, हर एक में capital का 1/10 |
| Exit | Close > 5-दिन का औसत, या 10 sessions पूरे, या entry से 15% नीचे; अगले दिन के open पर |
| Circuit | Upper circuit पर lock हो तो खरीद नहीं; lower circuit पर lock हो तो बिक्री अगले दिन |

Script: `engine4_mean_reversion.py` (live scanner)। Research: `backtest_engine4.py` (लगभग 9 मिनट)।

## 2. सबसे बड़ी बात: charges
| ₹5L, RSI2 < 2 (12 settings में सबसे अच्छा) | CAGR | Max DD | Trades | Win% | PF |
|---|---|---|---|---|---|
| **बिना charges/slippage** | **27.7%** | −13.0% | 1,584 | 67.6% | 1.73 |
| **असली charges (0.246% + 0.15% slippage हर तरफ़)** | **10.8%** | −16.2% | 1,584 | 61.0% | 1.21 |
| सिर्फ़ LiquidBees में बैठे रहना | 5.45% | 0% | 0 | | |

- **Charges का बोझ:** हर trade औसतन 3.9 दिन रहा। Charges से पहले की औसत कमाई 0.81% थी, जबकि charges और slippage लगभग 0.55% हर trade। 6 साल में **₹2.54 लाख सिर्फ़ charges** में गए।
- **Random entries से तुलना:** उन्हीं दिनों पर उसी universe के random uptrend stocks खरीदकर, उन्हीं exits और charges के साथ 30 runs चलाए। Median −6.7% CAGR रहा, और सबसे अच्छा random run भी +1.5%। यानी **RSI-2 signal में असली बढ़त है** (30 में से 0 random runs उससे आगे निकले), बस बढ़त charges से छोटी पड़ जाती है।

## 3. सारी settings (12)
Stocks universe:

| RSI2 < | Exit | CAGR | Max DD | Trades | PF |
|---|---|---|---|---|---|
| 2 | SMA5, ≤10 दिन | **10.8%** | −16.2% | 1,584 | 1.21 |
| 2 | SMA10, ≤20 दिन | 8.8% | −22.4% | 1,257 | 1.17 |
| 5 | SMA5 | 1.5% | −33.2% | 2,260 | 1.00 |
| 5 | SMA10 | 3.1% | −31.8% | 1,640 | 1.04 |
| 10 (default) | SMA5 | 0.9% | −34.2% | 2,568 | 0.99 |
| 10 | SMA10 | 0.9% | −40.2% | 1,812 | 1.01 |

ETF universe (घरेलू equity और gold/silver ETFs, ₹5 Cr+ turnover; charges सिर्फ़ ~0.04%): सारी settings में 2.9% से 6.1%
CAGR आया। Oversold ETF बहुत कम मिलते हैं, औसतन 0.3–1.9 positions, इसलिए ज़्यादातर पैसा LiquidBees में ही पड़ा रहा।
ETF में charges कम हैं, पर मौके नहीं हैं।

Default नियम (RSI2 < 10) का हर साल का हाल: 2021 +11.6%, 2022 −25.2%, 2023 +26.1%, 2024 −2.5%, 2025 −13.5%, 2026 +19.0%।

## 4. Engines #1–#3 के साथ मिश्रण (अप्रैल 2021 से)
| Portfolio | CAGR | Max DD | सबसे खराब साल |
|---|---|---|---|
| **MIX-GROWTH 60% v3 + 40% E3** | **24.4%** | −14.6% | +3.6% |
| 50% v3 + 30% E3 + 20% E4 | 21.4% | −13.1% | +1.7% |
| 40% v3 + 30% E3 + 30% E4 | 20.5% | −14.2% | +0.4% |
| Risk-parity v3 + W3 + E3 | 18.1% | −6.7% | +3.1% |
| Risk-parity v3 + W3 + E3 + E4 | 16.4% | −7.6% | +1.3% |

E4 का Engine #3 से correlation लगभग 0.60 है, यानी दोनों एक साथ गिरते हैं। इसलिए E4 जोड़ने से गिरावट कम नहीं होती, सिर्फ़ कमाई घटती है।

## 5. सबक
1. भारत में delivery पर STT दोनों तरफ़ 0.1% है। 3–5 दिन वाले छोटे trades में कमाई का बड़ा हिस्सा इसी में जाता है।
   Mean reversion के लिए इसका मतलब है: trade कम, पर हर trade में बड़ा मुनाफ़ा। यह strategy ठीक इसका उल्टा करती है।
2. Engine #1 (v3) पहले से "uptrend में pullback" खरीदता है, पर भारी delivery के सबूत के साथ और लंबा होल्ड करके
   (+5.5 ATR target)। इसीलिए वह charges के बाद भी चलता है।
3. **सलाह:** Engine #4 को असली पैसे में न चलाएँ। अगर कभी charges बहुत कम हों (जैसे STT में बदलाव), तो `backtest_engine4.py`
   दोबारा चलाकर देखें।

यह report पढ़ाई और जाँच के लिए है, निवेश सलाह नहीं।

## Files
`grid.csv`, `summary.json`, `yearly.csv`, `mixes.csv`, `correlation.csv`, `e4_trades.csv`, `equity.png`,
`sample_scan_2026-12-24.txt`
