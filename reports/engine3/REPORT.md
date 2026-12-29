# Engine #3: 12-1 Month Momentum, और Gemini के engines के साथ मिश्रण

सारे नंबर **income tax से पहले** के हैं। Charges (STT, stamp, exchange, DP, GST) वही हैं जो Gemini के v3 और W3
backtest में हैं, और खाली cash पर हर साल का असली LiquidBees ब्याज लगा है। समय-खंड: **2021-03-31 से 2026-12-28**
(5.75 साल), ₹5 लाख से शुरुआत।

Data: NSE bhavcopy 2020-03-02 से 2026-12-28 तक, साथ में corporate actions और 302 नाम-बदलाव। हर दिन का universe उसी
दिन की bhavcopy से बनता है, इसलिए delisted stocks भी शामिल हैं (survivorship bias नहीं)।

## 1. Engine #3 के नियम (टेस्ट से पहले तय किए गए)

| | नियम |
|---|---|
| Universe | EQ series के stocks (ETF, debt या liquid fund नहीं), 20 दिन का median turnover ≥ ₹25 Cr, भाव ≥ ₹50, कम-से-कम 13 महीने का इतिहास। F&O stocks भी शामिल। |
| Signal | हर महीने के आख़िरी session पर: 12 महीने पहले से 1 महीने पहले तक का return (252 और 21 sessions), **total-return prices** पर। Prices bonus, split, consolidation, demerger और cash dividend के हिसाब से adjusted। |
| Portfolio | Top-20, बराबर हिस्से में। जो stock पहले से है, वह Top-40 में रहे तो बना रहता है (buffer), ताकि trades और charges कम हों। |
| Trade | अगले session के open पर। Upper circuit पर lock हो तो खरीद नहीं; lower circuit पर lock हो तो बिक्री अगले दिन। |
| Data guard | बिना corporate action के 40% से ज़्यादा की overnight चाल (NSE की list से छूटा split), या NSE की list का ऐसा split/bonus जिसे ex-date का भाव नहीं मानता (MOTOGENFIN 2020, DVL 2021) — ऐसा stock 12 महीने बाहर। |
| Filter | Default में कोई नहीं। `--regime breadth50` या `--regime trend200` से विकल्प। |

Scripts:
- **`engine3_momentum.py`:** live scanner। NSE sync और database `daily_scanner_vps.py` वाले ही हैं। यह Top-20, BUY/HOLD/SELL और quantity बताता है।
- **`backtest_engine3_mix.py`:** इस report के सारे नंबर (लगभग 2.5 मिनट)।

**Live scanner = backtest:** सभी 69 rebalance तारीख़ों पर scanner का Top-20 backtest से हूबहू मिला (69/69)।
Scanner का एक नमूना output `sample_scan_2026-11-30.txt` में है।

## 2. Engine #3 अकेले

| ₹5L, default | नतीजा |
|---|---|
| CAGR | **31.96%** |
| Max drawdown | **−36.0%** (जुलाई 2024 → मार्च 2025, smallcap गिरावट) |
| Sharpe | 1.16 |
| Trades / win% / PF | 329 / 48.6% / 1.85 |
| कुल charges | ₹43,414 |
| 2x slippage + ₹20 brokerage हर order पर | 30.19%, DD −36.4% |
| ₹2L (हर stock में ₹10,000) | 31.94%, DD −35.2% |
| ₹2L, Top-10 | 33.24%, DD **−43.4%** |

| साल | 2021 (Apr–Dec) | 2022 | 2023 | 2024 | 2025 | 2026 |
|---|---|---|---|---|---|---|
| Return | +33.0% | +0.5% | +76.1% | +44.7% | **−5.0%** | +52.0% |
| साल के अंदर max DD | −11.7% | −28.3% | −20.0% | −18.8% | **−29.9%** | −18.8% |

Nifty 50 (NIFTYBEES) ने इसी समय में 11.18% CAGR दिया (DD −16.1%), और Midcap 100 ने 17.93% (DD −22.9%)।

### मज़बूती की जाँच
- **Parameter grid:** lookback 6/9/12 महीने × Top 10/20/30 × filter (none/breadth50/trend200), यानी 27 combinations।
  **सभी 27 मुनाफ़े में** रहे: CAGR 14.1% से 32.7%, drawdown −23.9% से −43.8%। Momentum का फ़ायदा किसी एक setting पर
  टिका नहीं है, पर हर setting में बड़ी गिरावट आती है।
- **Filter से गिरावट कम, कमाई भी कम:** `trend200` पर 21.7% (DD −26.4%), `breadth50` पर 22.1% (DD −31.0%)।
- **Rebalance के दिन की किस्मत:** महीने के आख़िरी session की जगह 5वें, 10वें या 15वें session पर rebalance करने से CAGR
  29.8%–31.9% रहा, पर drawdown −35.7% से **−41.6%** तक गया। आगे के लिए −40% की गिरावट मानकर चलें।
- **शुरुआत की तारीख़:** जून 2021 से 29.0%, जनवरी 2022 से 27.2%, जनवरी 2023 से 40.1%; हर बार drawdown लगभग −36%।
- **Walk-forward:** हर साल पिछले 2 साल का सबसे अच्छा setting चुनकर अगले साल चलाया (2023–2026)। नतीजा सिर्फ़
  **11.7% CAGR, DD −35%**, जबकि बिना बदले default ने उन्हीं सालों में कहीं ज़्यादा कमाया। मतलब: **settings बार-बार
  मत बदलिए।** Textbook नियम (12-1, Top-20) को बिना छेड़े चलाना बेहतर है। Default नियम data देखकर नहीं चुना गया था।
- **कमाई कुछ trades में केंद्रित:** सबसे अच्छे 10 trades (329 में से) से कुल मुनाफ़े का **69%** आया, जैसे STLTECH,
  RVNL, MTARTECH, TITAGARH, IRCON, MAZDOCK। सब असली चालें हैं, जिन्हें raw prices और corporate actions से मिलाया गया।
- **Corporate actions की जाँच:** 567 split/bonus/consolidation में से 565 का factor ex-date के भाव से 25% के अंदर मिला;
  बाकी 2 (MOTOGENFIN, DVL) लागू नहीं किए गए। Preference shares या debentures वाले bonus ("Bonus Ncrps 1:116") share
  count नहीं बदलते और adjust नहीं होते। Cash dividends भी adjust होते हैं (BPCL 2021 में 11.8%, TVTODAY 2023 में 21.8%)।
- **समय का असर:** 2021–2026 भारत में small/midcap और PSU की बड़ी तेज़ी का दौर था। Momentum के लिए बुरे दौर, जैसे 2008
  या मार्च 2020 का crash, इस data में नहीं हैं। आगे का नतीजा इससे कम हो सकता है।

## 3. मिश्रण (Mix engine)

हर engine का अलग हिस्सा रखा गया, और हर साल के पहले session पर हिस्से वापस तय वज़न पर लाए गए (0.15% खर्च के साथ)।
v3 और W3 Gemini के code (`backtest_champion_v2_u5.py`) से बिना बदलाव लिए गए।

| Portfolio (₹5L) | CAGR | Max DD | Sharpe | सबसे खराब साल |
|---|---|---|---|---|
| E3 अकेले | 31.96% | −36.0% | 1.16 | −5.0% |
| v3 अकेले | 18.35% | −4.6% | 2.65 | +6.1% |
| W3 अकेले | 10.67% | −11.2% | 1.07 | −2.6% |
| **50% v3 + 50% E3** | **25.74%** | −18.3% | 1.67 | +3.0% |
| **60% v3 + 40% E3** | **24.41%** | **−14.6%** | **1.88** | **+3.6%** |
| 40% v3 + 20% W3 + 40% E3 | 22.94% | −15.6% | 1.74 | +1.9% |
| 34% v3 + 33% W3 + 33% E3 | 20.99% | −13.7% | 1.78 | +1.2% |
| Risk-parity v3 + W3 + E3 | 18.12% | −6.7% | 2.31 | +3.1% |
| 70% v3 + 30% W3 (Gemini का) | 16.06% | −3.3% | 2.70 | +3.5% |
| Nifty 50 | 11.18% | −16.1% | 0.92 | −2.2% |

**Risk-parity:** हर साल वज़न पिछले 1 साल के उतार-चढ़ाव के उल्टे अनुपात में तय होता है।

साल-दर-साल return:

| | 2021 | 2022 | 2023 | 2024 | 2025 | 2026 |
|---|---|---|---|---|---|---|
| 60% v3 + 40% E3 | +20.2% | +3.6% | +34.7% | +30.0% | +13.7% | +41.4% |
| 50% v3 + 50% E3 | +22.3% | +3.0% | +41.7% | +32.1% | +10.3% | +43.2% |
| Risk-parity | +14.3% | +3.1% | +12.8% | +21.5% | +26.4% | +27.6% |
| 70% v3 + 30% W3 | +7.6% | +3.5% | +8.4% | +19.0% | +29.9% | +26.1% |

**मिश्रण क्यों काम करता है:** E3 और v3 के रोज़ के return का correlation सिर्फ़ **0.11** है। E3 के बुरे साल (2022,
2025) में v3 ने कमाया, और v3 के धीमे साल (2021, 2023) में E3 ने। E3 बाज़ार के साथ चलता है (Nifty से correlation 0.61,
Midcap से 0.71), जबकि v3 लगभग स्वतंत्र है (0.07)।

![Equity](equity.png)
![Drawdown](drawdown.png)

### सुझाव
- **ज़्यादा मुनाफ़े के लिए: 60% v3 + 40% E3** ("Mix-Growth")। 24.4% CAGR, सबसे बुरी गिरावट −14.6%, हर साल मुनाफ़ा।
  50/50 ज़्यादा कमाता है (25.7%), पर गिरावट −18% तक जाती है।
- **कम डर के लिए: Risk-parity** ("Mix-Balanced")। 18.1% CAGR, गिरावट सिर्फ़ −6.7%।
- E3 अकेले तभी चलाएँ जब −35% से −40% की गिरावट सहने का मन हो।

### ज़रूरी सावधानियाँ
1. **v3 का हिस्सा in-sample है:** v3 के नियम 2023–2026 के data पर चुने गए थे। Gemini की walk-forward जाँच में v3 का pure
   नतीजा लगभग 10% (LiquidBees सहित ~15%) आया। वह मानें तो मिश्रण का CAGR लगभग 2–3 points कम होगा।
2. **E3 के नतीजे तेज़ बाज़ार के दौर के हैं:** आगे के लिए 15–20% की उम्मीद ज़्यादा ईमानदार है।
3. **एक ही stock दोनों में हो सकता है:** v3 और E3 दोनों में एक ही stock आ सकता है। हर engine का पैसा और हिसाब अलग रखें।
4. **असली पैसे से पहले:** 2–3 महीने paper trading करें, यानी signal लिखें, खरीदें नहीं, और बाद में मिलाएँ।

## 4. Tax (आपकी ₹2 लाख की ITR income के हिसाब से)

ऊपर के सारे नंबर tax से पहले हैं, जैसा आपने कहा। मोटा हिसाब (नई tax व्यवस्था, FY 2025-26 से):
- **Short-term gain (1 साल से कम):** इन engines के ज़्यादातर trades ऐसे हैं। इन पर **20% tax** (+4% cess) लगता है।
- **बची हुई छूट:** नई व्यवस्था में ₹4 लाख तक income पर tax नहीं। आपकी बाकी income ₹2 लाख है, इसलिए बची हुई **₹2 लाख की
  छूट** short-term gain में से घट सकती है।
- **Rebate:** Section 87A का rebate short-term gain (111A) पर नहीं मिलता।
- **Long-term gain (1 साल से ज़्यादा):** साल में ₹1.25 लाख तक छूट, उसके ऊपर 12.5%।

यह सामान्य जानकारी है। अपने CA से ज़रूर पक्का करें। यह report पढ़ाई और जाँच के लिए है, निवेश सलाह नहीं।

## Files
- `mixes.csv`, `yearly.csv`, `yearly_dd.csv`: सारे portfolios के नतीजे और साल-दर-साल हिसाब
- `grid.csv`: 27 settings
- `walk_forward.csv`: हर साल का चुना हुआ setting और उसका नतीजा
- `e3_trades.csv`: E3 के 329 trades
- `correlation.csv`, `equity.csv`, `summary.json`, `equity.png`, `drawdown.png`
- `full_audit_suite_output.txt`: `backtest_champion_v2_u5.py` का पूरा output (sections 1–8)
- `sample_scan_2026-11-30.txt`: live scanner का नमूना
