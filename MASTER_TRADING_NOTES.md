# NSE Cash Delivery Swing Quant — Master Trading Notes (Engine #1 v3 + Engine #2 W3 + Engine #3 Momentum + MIX)

## 0. ताज़ा 6.5-साल ऑडिट (2020-06 .. 2026-12, ₹5 लाख, असली सालाना LiquidBees, tax से पहले)

यह हिस्सा सबसे नया है; नीचे के पुराने हिस्सों के नंबर (914-दिन, PF 5.85) 2023-26 के in-sample हैं।
`python3 backtest_champion_v2_u5.py` से सारे नंबर दोबारा बनते हैं (sections 3-8)।

| Engine / Mix | CAGR | Max DD | नोट |
|---|---|---|---|
| Engine #1 v3 (pure, 0% cash ब्याज) | 12.2% | −4.7% | 71 trades, Win 70.4%, PF 4.67 |
| Engine #1 v3 + असली LiquidBees | 17.4% | −4.6% | नियम 2023-26 पर बने: आगे कम उम्मीद रखें |
| Engine #2 W3 (5 offsets) | 11.8% – 15.7% | −8.4% से −14.4% | |
| Shared-Pool v3 + W3 | 18.6% | −5.0% | |
| Engine #3 Momentum Top-20 (2021-04 से) | 32.0% | **−36.0%** (rebalance दिन बदलने पर −41.6% तक) | 329 trades, Top-10 trades = 69% मुनाफ़ा; re-tuning (walk-forward) सिर्फ़ 11.7% |
| **ALL-WEATHER 50% v3 + 25% E3 (vol-target 15%) + 25% R9c** | **20.5%** | **−8.1%** | हर साल ≥ +7.9%; torture में 19.0% (`reports/allweather/REPORT.md`) |
| Engine #4 R9c Panic Buyer (Gemini की खोज) | 22.5% | −17.4% | सिर्फ़ Breadth20 < 30% पर; v3 से correlation −0.015; walk-forward 21.8% |
| Engine #3 + vol-target 15% | 20.6% | −17.1% | गिरावट आधी (−36% → −17%) |
| **MIX-GROWTH 60% v3 + 40% E3** | **24.4%** | **−14.6%** | हर साल मुनाफ़ा (2022: +3.6%) |
| MIX-TRIO 40% v3 + 20% W3 + 40% E3 | 22.9% | −15.6% | |
| MIX-BALANCED Risk-Parity | 18.1% | −6.7% | |
| Nifty 50 (NIFTYBEES) | 11.2% | −16.1% | |

| Engine #4 Mean Reversion RSI-2 (research, फेल) | 10.8% | −16.2% | charges से पहले 27.7%; ₹2.54 लाख charges में; हर mix को खराब करता है |

रोज़ का एक command: `python3 run_all_engines_vps.py --capital 500000 --mix allweather` (cron 19:15 IST, default)।
Engine #4 सिर्फ़ `--mode panic` (R9c) में; रोज़ वाला RSI-2 (`--mode daily`) फेल है (`reports/engine4/REPORT.md`)।
Engine #3 की पूरी report: `reports/engine3/REPORT.md`।

---

<!-- पुराने नोट्स -->
## (पुराने नोट्स) Champion v3: `U5 + Amihud <= 1.0x`, 914-दिन ऑडिट (2023-26, in-sample)

> **अंतिम अपडेट:** `2026-12-29` | **डेटाबेस:** `100% Holiday-Clean` (`988` रियल NSE ट्रेडिंग दिन जिनमें `7` असली Weekend Sessions शामिल, `914` पोस्ट-वॉर्मअप दिन, `0` हॉलिडे डुप्लिकेट, `0` स्प्लिट लीक, `799` Major NSE Corporate Actions, `20` Official NSE CM Holidays, `8.66L` Upstox + `7.20L` Angel One 1-Min बार्स) | **ब्रोकरेज/चार्जेस:** पोस्ट-अप्रैल 2026 सटीक NSE कॉन्ट्रैक्ट-नोट (`0.246%` स्टॉक डिलीवरी, `0.038%` Gold/Silver ETF, `0.085%` इंट्राडे) + Strict Partial (`Book 50%` पहले, फिर `Target`) + Strict `T+1 Open` एग्जिट।

---

## 1. फाइनल सिस्टम: **Champion v3 (`U5 + Amihud Stealth Absorption <= 1.0x`)**

### यूनिवर्स (`0%` Survivorship Bias — कोई Static Nifty 500 नहीं!)
रोज़ाना पूरे NSE के Bhavcopy (`EQ + BE` निरंतर इंडिकेटर्स, केवल `EQ` खरीद योग्य) से अपने-आप:
1. **Pure Non-F&O Cash Midcaps:** `20-Day Median Turnover >= ₹25 Cr`, `Close >= ₹50`, सक्रिय NSE F&O लिस्ट से बाहर (`~218` शेयर), **`ATR14% = 1.5% – 5.5%`**।
2. **#1 Gold / Silver Commodity ETFs:** `>= ₹5 Cr` टर्नओवर, `ATR14% >= 0.7%`, `0.00% STT`, हर मेटल (GOLD / SILVER) में केवल सबसे लिक्विड #1 ETF (अधिकतम 2 ETF एक साथ, कभी एक ही मेटल के 2 नहीं)।
3. `DEBT` / `LIQUID` / `GILT` / `BE` (T2T) और पिछले 20 दिन में Official NSE Corporate Action (Bonus `1:10..10:1`, Split, Special Dividend, Rights, Demerger) वाले शेयर पूरी तरह बाहर।

### मार्केट ब्रेड्थ गेट (Market Regime Shield)
- लिक्विड NSE `EQ` यूनिवर्स (`>= ₹20 Cr`) में:
  - **`GREEN (OPEN ✅)`:** `Breadth20 >= 50%` **AND** `Breadth50 >= 45%` → नई खरीद चालू।
  - **`YELLOW (CLOSED 🛑)`:** `35% <= Breadth20 < 50%` → कोई नई खरीद नहीं (कैश `LIQUIDBEES` / `LIQUIDCASE` में सुरक्षित)।
  - **`RED (CRASH SHIELD 🚨)`:** `Breadth20 < 35%` → कोई नई खरीद नहीं + जो भी खुला शेयर Entry से नीचे हो, अगली सुबह `09:30 AM (T+1)` पर एग्जिट।

### 100% Bhavcopy एंट्री नियम (शाम 6:30 PM पर स्कैन)
| नियम | मान (Champion v3) |
| :--- | :--- |
| ट्रेंड | `Close > EMA50` और `EMA20 > EMA50` |
| पुलबैक ज़ोन | `EMA20` से `-2.5%` से `+2.0%` के बीच (`EMA20 <= 0%` सबसे ज़्यादा A+ 78% Win!) + `5-Day Return <= +1.0%` |
| ओवरहेड सप्लाई फ़िल्टर (`B5`) | 6-महीने के हाई (`120d High`) से `20%` से ज़्यादा नीचे न हो (`dist_hi120 >= -20%`) |
| कैंडल की मजबूती | `Close >= VWAP`, `Close_Pos >= 0.55`, `Upper_Wick <= 30%` |
| संस्थागत डिलीवरी सिग्नेचर | **`Deliv% >= 38%`**, `DelivX = 1.5x – 4.0x` (Block-deal कैप), `Avg Trade Size >= 1.25x` |
| **Amihud Stealth Absorption (`v3` अपग्रेड!)** | **`(|ret_1d| ÷ Turnover_Cr)` ÷ 20-दिन का मीडियन `<= 1.0x`** — भारी डिलीवरी के साथ शांत भाव = संस्थागत चुपचाप संचय! |
| पोर्टफोलियो व कैश सुरक्षा | अधिकतम `2` नए ट्रेड/दिन, `max_pos` स्लॉट कैप (`3` <₹75k, `4` ₹1L, `5` conservative, `6` ₹5L), `Free Cash * 0.99` कैप व sequential कटौती, `30d Corr <= 0.55` |

### एंट्री, साइज़िंग और एग्जिट नियम
- **एंट्री (सुबह `09:30 AM` — 1-Min वेरिफाइड बेस्ट फ़िल):** Marketable Limit Buy (`LTP + 0.10%`, `<= Close * 1.025`). अगर Gap `> +2.5%` या `< -4.0%`, या Spread `> 0.15%`, या अगले 3–5 दिन में Qtr Result/Board Meeting हो, या `Circuit < 10%`, या `>8x` न्यूज़ फ़्रेंज़ी स्पाइक हो → **SKIP**।
- **पोजीशन साइज़िंग (ATR Risk-Parity + Free-Cash Cap):**
  - डिफ़ॉल्ट **`1.6%` रिस्क / `28%` मैक्स कैप** (या अल्ट्रा-सेफ `--conservative`: **`1.1%` रिस्क / `25%` मैक्स कैप**), हमेशा `Free Cash * 0.99` से सीमित (`min_order = min(₹10k, 10% cap)`)।
  - **Drawdown Throttle (`--half-risk`):** 2 लगातार SL या `>2%` DD होने पर अगली जीत तक रिस्क आधा (50%)।
- **एग्जिट मैट्रिक्स (6 नियम):**
  1. **Broker Hard SL-Limit:** `Entry - 2.0 * ATR14` (खरीदते ही तुरंत ब्रोकर पर लगाएँ)।
  2. **Day-1 Intraday Cut (`M6`, 15:10 PM):** केवल खरीद वाले दिन अगर 15:10 पर `Close < Intraday VWAP` और `<= Entry - 1.0 * ATR` → Intraday में काटें (`0.025%` STT)।
  3. **15:20 Closing SL (`Strat SL`):** `Close <= Entry - 1.5 * ATR14` → `15:20` पर एग्जिट।
  4. **Book 50% + Risk-Free BE Lock:** `Entry + 2.2 * ATR14` छूते ही **50% क्वांटिटी बुक करें** और बचे 50% का **Broker Hard SL = `Entry * 1.006`** कर दें।
  5. **Runner Target & Max Hold:** बचे हुए Risk-Free 50% का टारगेट **`Entry + 5.5 * ATR14`** | **Max Hold = `50 Trading Days`** (Qtr Result आए तो 1 दिन पहले एग्जिट)।
  6. **Bhavcopy Institutional Dump / Crash Shield (`Strict T+1 09:30 AM`, Ex-Date सुरक्षित):**
     - Loss-Side Dump: घाटे में शेयर `1d <= -2.0%`, `DelivX >= 1.5x`, `Close < VWAP` → अगली सुबह 09:30 एग्जिट।
     - Profit-Side Dump (`P2`): `+1.5%` से ऊपर प्रॉफिट में `1d <= -1.5%`, `DelivX >= 1.5x`, `Close < VWAP` → अगली सुबह 09:30 एग्जिट।

---

## 2. 100% क्लीन `914`-दिन वेरिफाइड नतीजे (2023–2026, Strict Partial, 0 Dupes, 7 Weekend Sessions)

| सिस्टम / कैपिटल (`0%` Idle Cash) | ट्रेड | Win% | नेट प्रॉफिट | Pure CAGR | PF | Max DD | Sharpe | Ex-Top-3 प्रॉफिट | सालाना (Y23 / Y24 / Y25 / Y26) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| **`v3` [₹5L, 1x Slip, Amihud<=1.0]** | **57** | **73.7%** | **`+₹4,40,057`** | **`20.42%`** | **5.85** | `-4.69%` | **2.72** | **`+₹3,38,181`** | `-0.7k / +132.1k / +119.6k / +189.0k` |
| **`v3` [₹5L, 2x Slip, Amihud<=1.0]** | 57 | 70.2% | **`+₹3,84,778`** | `18.44%` | **4.70** | `-4.72%` | 2.48 | `+₹2,88,966` | `-15.1k / +112.6k / +110.7k / +176.6k` |
| **`v3` [₹5L, 3x + ₹20 Brok Torture]** | 57 | 70.2% | **`+₹3,70,397`** | `17.90%` | **4.49** | `-4.87%` | 2.41 | `+₹2,76,812` | `-16.6k / +108.6k / +106.8k / +171.6k` |
| **`v3` [₹5L, `--conservative` 1.1%]** | 57 | 73.7% | **`+₹3,16,082`** | `15.48%` | **5.42** | **`-3.89%`** | 2.66 | `+₹2,52,152` | `-0.8k / +96.2k / +102.0k / +118.7k` |
| **`v3` [₹1,00,000, 1x Slip, max4]** | **54** | **74.1%** | **`+₹83,735`** | **`19.66%`** | **5.79** | `-4.72%` | **2.69** | **`+₹63,971`** | `-0.3k / +25.9k / +21.5k / +36.6k` |
| **`v3` [₹1,00,000, 2x Slip, max4]** | 53 | 69.8% | **`+₹62,353`** | `15.70%` | **4.26** | `-4.72%` | 2.24 | `+₹44,933` | `-3.1k / +15.0k / +18.5k / +31.9k` |
| **`v3` [₹50,000, 1x Slip, max3]** | 46 | 73.9% | **`+₹29,744`** | `15.13%` | **5.08** | `-4.82%` | 2.37 | `+₹21,335` | `-0.2k / +7.2k / +7.7k / +15.0k` |
| *तुलना: `v2 Base` [₹5L, No Amihud]* | 69 | 63.8% | `+₹3,51,949` | `16.76%` | 3.29 | `-4.69%` | 2.20 | `+₹2,57,863` | `+13.3k / +127.8k / +98.4k / +112.5k` |

### Explicit Cash + 6% LiquidBees व **Shared-Pool Architecture** (₹5L से शुरुआत, 3.68 साल)
- **`100% Champion v3 (U5+Amihud + 6% LiqBees)`:** `₹5,00,000 → ₹11,66,795` (**`25.90%` CAGR**, `DD -4.67%`, `Calmar 5.55`, `Sharpe 3.30`)
- **`70% Champion v3 + 30% W3 Zero-STT ETF` (Siloed, `Corr = 0.048`):** `₹5,00,000 → ₹10,88,354` (**`23.54%` CAGR**, **`Max DD -2.98%`**, **`Calmar 7.90`**, **`Sharpe 3.62`**)
- **🏆 `SHARED POOL (1 ही ब्रोकर अकाउंट: v3 Priority + W3 50% Idle-Cash Sweep, ₹0.00 Accounting Error, 0% लीवरेज)`:**
  - **₹5L (`0%` LiquidBees — शुद्ध स्ट्रैटेजी):** `₹5,00,000 → ₹11,41,370` (**`25.15%` Pure CAGR**, `DD -4.72%`, `Sharpe 2.79`)
  - **₹5L (`6%` LiquidBees सहित):** `₹5,00,000 → ₹13,39,334` (**`30.71%` CAGR**, **`Max DD -3.89%`**, `Sharpe 3.27`)
  - **₹5L Torture (`3x` Slip + `₹20` Brok + LiqBees):** **`27.92%` CAGR**, `Max DD -3.96%`, `Sharpe 3.00`
  - **₹1L (`6%` LiquidBees, `max4`):** `₹1,00,000 → ₹2,57,159` (**`29.26%` CAGR**, `Max DD -4.08%`, `Sharpe 3.18`)
- **`1,000-Run Monte Carlo` (`v3`):** Median DD **`-3.50%`** | 95th Pct Worst DD **`-6.11%`** | 99th Pct DD **`-7.65%`** | 95th Losing Streak **`4`**!
- **Independent Fresh-Eyes Audits (`5/5 PASS`):** `0` secrets, `0` silent `except: pass`, Time-Travel **`0.00%` Lookahead Proof**, `5/5` Live Scanner↔Backtest Parity across 2023–2026, `0` F&O leaks, `0` Split Exits, `43/57` Upstox 1-Min verified (`0` hidden splits).

---

## 3. प्रोडक्शन सुरक्षा कवच (`daily_scanner_vps.py` — सभी लाइव वेरिफाइड ✅)
1. **Official NSE Corporate Actions API (`corp_actions`):** सभी Bonus (`1:10..10:1`), Split, Special Dividend, Rights, Demerger को पकड़ता है → `ℹ️ EX-DATE TODAY` (फेक डंप अलर्ट बंद) + 7 दिन पहले `📅 UPCOMING CA` चेतावनी + 20-दिन cooldown।
2. **Official NSE CM Holiday Calendar (`nse_holidays`) + Mon–Sun Weekend Support:** छुट्टी पर फ़ॉल्स एरर नहीं (`exit 0`), और Budget Sat/Sun, DR Sat, Diwali Muhurat Sun जैसे सभी स्पेशल सेशन अपने-आप डाउनलोड होते हैं।
3. **`EQ + BE` Indicator Continuity:** `BE` (T2T) से `EQ` लौटने वाले शेयरों में नकली गैप या `DelivX=infx` नहीं आता (`BE` डिलीवरी = 100% अनिवार्य)।
4. **Fail-Loud Min-Row & Stale Guards:** Cash `< 1,500` rows, F&O `< 140` symbols, ETF `< 100` rows रिजेक्ट; पुराने डेटा या >7 दिन पुराने F&O पर हार्ड ब्लॉक (`SystemExit 2`)।
5. **Polite Downloader:** `2` वर्कर्स + `0.20s` pacing + `429/5xx` retry/backoff (Akamai WAF ब्लॉक से सुरक्षित)।
6. **Exact Portfolio & Cash Caps:** `max_pos` स्लॉट लिमिट (`3/4/5/6`), max `2` ETFs (एक मेटल का 1 ही), और `Free Cash * 0.99` पर sequential कटौती।

---

## 4. क्या-क्या फेल हुआ (`33+` तरीके — दोबारा कभी समय व पैसा बर्बाद न करें ❌)
1. **16/16 Cash Intraday सेटअप्स** (`15m ORB`, `VWAP Pullback`, `Gap-Down Reclaim`, `Gap-Up Short`, `Intraday Amihud 6/6`): 4-साल Upstox 1-Min पर सब लॉस में।
2. **YouTube Morning Short (`M1/M2/ORB`):** 2x स्लिपेज पर सभी 5 वर्ज़न लॉस में।
3. **F&O स्टॉक्स में Cash Delivery व F&O Long-Buildup (`OI + Basis`):** `-₹1.09L`, `-27%` DD।
4. **Textbook 60d/120d High Breakout, VCP (`PF 1.07`), Stock Momentum Top-5/8, `B4 PEAD`, `6/6` BAB/Low-Vol (`-2.7%` से `+4.5%` CAGR), `RSI-2` Panic Reversion (`-51%` DD), Residual Momentum (`-32%` DD)।**
5. **Early BE (`+1.5 ATR`) व Tight Hard SL (`-1.7 ATR`):** 13 बड़े विनर्स कटते हैं (`-₹1.13L` नेट नुकसान)।
6. **Morning `09:15–09:29` Intraday Amihud फ़िल्टर व `TOD-RVOL <= 3.0x`:** आधे विनर छूटते हैं — EOD Bhavcopy `Amihud <= 1.0x` + `09:30 AM` एंट्री सर्वश्रेष्ठ है।

---

## 5. रोज़ाना VPS कमांड (शाम 6:30 PM, Daily Mon–Sun)
```bash
# 1. सामान्य स्कैन (डिफ़ॉल्ट Champion v3: U5 + Amihud <= 1.0x, 1.6% रिस्क / 28% कैप)
python3 daily_scanner_vps.py --capital 100000

# 2. अगर कोई पोजीशन खुली हो (SYMBOL:ENTRY:QTY लिखें — Free Cash और स्लॉट अपने-आप गिनेगा!)
python3 daily_scanner_vps.py --capital 100000 --open RAYMOND:617:40,GOLDBEES:102:200

# 3. Shared-Pool मोड (₹1L पर: महीने में 1 बार W3 को 50% = ₹50k, रोज़ v3 को कुल ₹1L + बचा Free Cash!)
python3 etf_w3_monthly_scanner.py --capital 50000
python3 daily_scanner_vps.py --capital 100000 --free-cash 60000 --open RAYMOND:617:40

# 4. अल्ट्रा-सेफ मोड (1.1% रिस्क / 25% कैप), हाफ़-रिस्क, या Classic U5 तुलना
python3 daily_scanner_vps.py --capital 100000 --conservative
python3 daily_scanner_vps.py --capital 100000 --half-risk
python3 daily_scanner_vps.py --capital 100000 --no-amihud
```

---

## 6. नया VPS: पहले पूरा DB copy करें
- सबसे सही तरीका: अपना पूरा `data/trading_upstox.db` (2020 से अब तक) VPS के `data/` में copy करें।
- खाली DB पर `daily_scanner_vps.py` सिर्फ़ ~190 दिन के bhavcopy लाता है। Engine #1 के लिए यह काफ़ी है, पर Engine #3 को 300+ और Engine #4 को 1,000+ sessions चाहिए। कम इतिहास पर दोनों scanner चेतावनी देते हैं।
- Corporate actions: अगर `corp_actions` में सबसे पुरानी तारीख 400 दिन से नई है (खाली या पुराना 200-दिन वाला DB), तो scanner अपने-आप 5 साल का इतिहास 1-1 साल के टुकड़ों में ले आता है।

## 7. रोज़ की checklist (2 मिनट)
**सुबह 09:15–09:20**
1. कोई stop-loss order अटका तो नहीं? शेयर stop से नीचे खुला और order pending है → उसी समय market पर बेचें (backtest उसी open भाव पर बेचता है)। Broker में SL-M हो तो वही लगाएँ।
2. कल के scanner के BUY: 09:30 पर limit order, MaxBuy से ऊपर नहीं।
3. Engine #4: stop सिर्फ़ closing price पर देखा जाता है, दिन में GTT नहीं लगाना।

**शाम 18:30 के बाद**
1. सभी खुली positions `--open` में डालें (Engine #1: `SYM:ENTRY:QTY`, Engine #4: `SYM:QTY:ENTRY_DATE`)। भूल गए तो exit alert नहीं आएगा।
2. `TRADE_DIARY_TEMPLATE.csv` की copy (`trade_diary.csv`) में हर BUY / SELL / छोड़ा हुआ trade लिखें।

## 8. Trade diary क्यों
- **असली खर्च:** scanner का भाव और आपका असली भाव, दोनों लिखें। 20 trades के बाद औसत फ़र्क देखें। Backtest Engine #1 पर 0.08% और Engine #4 पर 0.15% मानता है।
- **छोड़े हुए trades:** ASM / 5% circuit / result की वजह से छोड़ा trade भी लिखें (`action=SKIP`)। Backtest ने ये trades लिए थे, और Engine #1 की 57% कमाई सिर्फ़ 10 trades से आई। 6 महीने बाद देखें कि छोड़े गए trades फ़ायदे में जाते या नुकसान में।
