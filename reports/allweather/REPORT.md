# ALL-WEATHER Mix: Engine #1 v3 + Engine #3 (vol-target 15%) + Engine #4 R9c Panic Buyer

सारे नंबर **income tax से पहले** के हैं: ₹5 लाख, अप्रैल 2021 से दिसंबर 2026 (5.75 साल), खाली cash पर असली सालाना
LiquidBees ब्याज, और contract-note के हिसाब से पूरे charges। तीनों engines अपनी scripts से बिना बदलाव चलाए गए। दोबारा
बनाने के लिए: `python3 backtest_allweather.py` (लगभग 10 मिनट)।

## 1. तीन हिस्से
| Engine | कब कमाता है | अकेले: CAGR / Max DD |
|---|---|---|
| **#1 Champion v3** (Gemini) | अच्छा बाज़ार (GREEN): भारी delivery वाले non-F&O midcap pullback | 18.4% / −4.6% |
| **#3 Momentum + vol-target 15%** | तेज़ी: 12-1 महीने के Top-20; उतार-चढ़ाव बढ़े तो पैसा अपने-आप घटे | 20.6% / −17.1% |
| **#4 R9c Panic Buyer** (Gemini की खोज) | घबराहट: Breadth20 < 30% वाले दिन oversold non-F&O uptrend stocks | 22.5% / −17.4% |

- **v3 और R9c एक-दूसरे के पूरक हैं:** v3 घबराहट में बंद रहता है, और R9c ठीक उसी समय जागता है। दोनों का correlation **−0.015** है।
- **Momentum बाज़ार के साथ चलता है:** Nifty से correlation 0.59। उसकी बड़ी गिरावट को vol-target आधा कर देता है (−36% से −17%)।

## 2. नतीजा
| Portfolio | CAGR | Max DD | Sharpe | सबसे खराब साल |
|---|---|---|---|---|
| **ALL-WEATHER 50% v3 + 25% E3vt + 25% R9c** | **20.5%** | **−8.1%** | **2.45** | **+7.9%** |
| ALL-WEATHER, torture (v3: 3x slippage + ₹20/order; R9c: 3x slippage) | 19.0% | −8.5% | 2.30 | +7.1% |
| 60% v3 + 20% E3vt + 20% R9c | 20.1% | −6.5% | 2.70 | +7.5% |
| 70% v3 + 30% R9c | 19.7% | −5.1% | 2.76 | +9.2% |
| MIX-GROWTH 60% v3 + 40% E3 (पहले वाला) | 24.4% | −14.6% | 1.88 | +3.6% |
| Gemini 70% v3 + 30% W3 | 16.1% | −3.3% | 2.70 | +3.5% |
| Nifty 50 | 11.2% | −16.1% | 0.92 | −2.2% |

साल-दर-साल (ALL-WEATHER):

| | 2021 (Apr–Dec) | 2022 | 2023 | 2024 | 2025 | 2026 |
|---|---|---|---|---|---|---|
| Return | +21.3% | +7.9% | +24.6% | +22.9% | +17.3% | +23.9% |
| साल के अंदर max DD | −1.9% | −6.1% | −3.5% | −4.8% | −7.2% | −3.7% |

तुलना में Gemini का 70/30 हर साल +3.5% से +29.9% तक रहा, और Nifty 50 −2.2% से +21.0% तक। ALL-WEATHER
का **हर साल +7.9% या उससे ज़्यादा** रहा, और 2022 व 2025 जैसे कमज़ोर सालों में भी अच्छा कमाया।

![Equity](equity.png)

## 3. मज़बूती की जाँच
| जाँच | नतीजा |
|---|---|
| E3 vol-target 12% / 15% / 20% | मिश्रण 19.7% / 20.5% / 21.1%, DD −7.2% / −8.1% / −9.7% |
| R9c की 9 settings (Breadth 25/30/35%, RSI 10/15/20) | सभी 17.4% से 25.8%; default (30%, 15) चुना हुआ नहीं, बीच का है |
| R9c walk-forward (हर साल पिछले 2 साल का सबसे अच्छा setting, 2022–26) | **21.8%**, DD −15.5%; हर साल +11% से +32% |
| R9c: उन्हीं panic दिनों पर random stocks (20 runs) | median 8.7%, सबसे अच्छा 16.9%; R9c का 23.3% सबसे ऊपर |
| ALL-WEATHER जनवरी 2022 से | 19.2%, DD −8.1% |
| ALL-WEATHER जनवरी 2023 से | 22.2%, DD −8.1% |
| Live scanner = backtest | E3 vol-target: 69/69 rebalance पर exposure हूबहू; R9c: सभी panic दिनों पर buy list हूबहू |

Data में सावधानियाँ जो लागू हैं:
- prices total-return हैं (bonus, split, consolidation, demerger और cash dividend के हिसाब से adjusted)।
- NSE की list का जो split भाव से मेल नहीं खाता, वह लागू नहीं होता।
- हर दिन की F&O list उसी दिन की है।
- 302 नाम-बदलाव जुड़े हैं।
- Upper या lower circuit पर lock हो तो fill नहीं माना।
- खरीद-बिक्री अगले दिन के open पर।

## 4. ईमानदार सावधानियाँ
1. **चुने हुए नियम:** v3 के नियम 2023–26 पर बने, और R9c 19 तरीकों में से चुना गया। Walk-forward और random जाँच पास होने के
   बावजूद आगे के लिए **15–18%** की उम्मीद रखें, 20% की नहीं।
2. **R9c की खरीद घबराहट वाले दिन होती है,** जब spread बढ़ जाता है। 3x slippage पर भी मिश्रण 19% रहा, पर असली fill
   पहले paper trading या 1-minute data से जाँचें।
3. **F&O में जुड़ने वाला stock:** एक trade (FORCEMOT, 2026-04-01) signal के अगले दिन F&O में जुड़ गया। ऐसे stock को
   खरीदने से पहले NSE का circular देख लें।
4. **हर engine का पैसा अलग खाते/हिसाब में रखें,** और हिस्सों को साल में सिर्फ़ एक बार (जनवरी) वापस 50/25/25 पर लाएँ।
5. **Tax से पहले:** ज़्यादातर trades short-term हैं, जिन पर 20% tax लगेगा (आपकी ₹2 लाख ITR के हिसाब से पहले ~₹2 लाख की
   छूट बची रहती है)। CA से पक्का करें।

यह report पढ़ाई और जाँच के लिए है, निवेश सलाह नहीं।

## 5. चलाना
```
python3 run_all_engines_vps.py --capital 500000 --mix allweather    # cron 19:15 IST रोज़
```
- **Engine #1** हर दिन चलता है, और NSE से data भी वही लाता है।
- **Engine #3** (vol-target 15%) महीने के आख़िरी session पर orders देता है, और बताता है कि कितना % लगाना है।
- **Engine #4** सिर्फ़ panic दिनों पर buy देता है। Holdings `--open4 SYM:QTY:ENTRY_DATE` से दें।

## Files
`mixes.csv`, `yearly.csv`, `yearly_dd.csv`, `correlation.csv`, `robustness.csv`, `r9c_walk_forward.csv`,
`r9c_trades.csv`, `equity.csv`, `summary.json`, `equity.png`
