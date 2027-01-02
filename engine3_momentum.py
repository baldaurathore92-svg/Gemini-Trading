#!/usr/bin/env python3
"""Engine #3: 12-1 Month Momentum, Top-20 NSE stocks, monthly rebalance (NSE Cash Delivery).

Rules (fixed before testing; the backtest also shows a walk-forward and a parameter grid):
- Universe, every day from that day's bhavcopy (no survivorship bias): EQ-series stocks (no ETFs, no debt or
  liquid funds), 20-day median turnover >= ₹25 Cr, close >= ₹50, at least 13 months of history, and no
  unexplained overnight gap of more than 40% in the last 12 months (a split NSE did not list).
- Signal (last trading day of each month): return from 12 months ago to 1 month ago (252 and 21 sessions), on
  total-return prices (adjusted for bonus, split, consolidation, demerger and cash dividends). Rank high to low.
  A listed split or bonus that the ex-date price did not follow is not applied; the stock is skipped for 12 months.
- Portfolio: the Top-20, equal weight. A stock already held stays while it ranks in the Top-40 (buffer), so
  turnover and charges stay low. Trades at the next session's open.
- Circuit: no buy when the stock opens locked at its upper circuit, no sell when locked at the lower circuit
  (the sell is tried again the next day).
- Regime filter (optional, --regime): `breadth50` = all cash when fewer than 45% of liquid stocks close above
  their EMA50; `trend200` = all cash when NIFTYBEES closes below its 200-day average. Default: none.
- Volatility target (optional, --vol-target 0.15): at each rebalance invest min(1, 15% / volatility of the new
  equal-weight basket over the last 63 sessions) of capital; holdings more than 25% off their target are resized.
  Backtest 2021-04..2026-12: max drawdown about halves (-36% -> ~-19%), CAGR about 32% -> ~22%.
- Idle cash: LIQUIDBEES / LIQUIDCASE.

Data: the same SQLite as daily_scanner_vps.py (eod_bhav, corp_actions, symbol_renames, nse_holidays), refreshed from
NSE by daily_scanner_vps.sync_recent_days() unless --no-fetch is given.

Usage on VPS (cron after daily_scanner_vps.py, e.g. 19:15 IST daily; orders only on the month's last session):
  python3 engine3_momentum.py --capital 200000                       # today's Top-20 and orders
  python3 engine3_momentum.py --capital 200000 --open TCS:12,RELIANCE:20  # with current holdings (SYM:QTY)
  python3 engine3_momentum.py --capital 200000 --no-fetch --date 2026-11-30
"""

from __future__ import annotations

import argparse
import math
import re
import sqlite3
import sys
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

BASE_DIR = Path(__file__).resolve().parent
LIQ_GUARD = "LIQUID|GILT|SDL|BHARATBOND|EBBETF|GSEC"
MIN_ORDER = 2_000.0  # ₹; smaller orders are skipped
GAP_LIMIT = 0.40  # an overnight move beyond ±40% without a corporate action is treated as bad data
SESSIONS_PER_MONTH = 21

_BONUS = re.compile(r"bonus\s*(\d+)\s*:\s*(\d+)", re.I)  # "Bonus Ncrps 1:116" (preference shares) never matches
_RUPEES = re.compile(r"(?:rs|re|inr)\.?\s*(\d+(?:\.\d+)?)", re.I)
FACTOR_TOLERANCE = 0.25  # a share-count factor must match the ex-date open / previous close within 25%
_FACE = re.compile(r"from\s*(?:rs|re)?\.?\s*([\d.]+)\s*/?-?.*?to\s*(?:rs|re)?\.?\s*([\d.]+)", re.I)


@dataclass(frozen=True)
class Params:
    lookback_m: int = 12
    skip_m: int = 1
    top_n: int = 20
    buffer: float = 2.0  # keep a held stock while its rank <= buffer * top_n
    min_turn_cr: float = 25.0
    min_price: float = 50.0
    regime: str = "none"  # none | breadth50 | trend200
    vol_target: float = 0.0  # e.g. 0.15: invest min(1, 15% / basket volatility) of capital; 0 = always 100%
    vt_lookback: int = 63

    def label(self) -> str:
        vt = f" VT{self.vol_target * 100:.0f}%" if self.vol_target else ""
        return f"{self.lookback_m}-{self.skip_m}M Top{self.top_n} {self.regime}{vt}"


VT_BAND = 0.25  # with a volatility target, resize a held stock only when it is more than 25% off its target value


def exposure(piv: dict, dt: str, p: Params, basket: list[str]) -> tuple[float, float]:
    """(share of capital to invest, annualised volatility) for the equal-weight `basket` over the last
    p.vt_lookback sessions up to `dt` (only past data). (1.0, nan) without a volatility target."""
    if not p.vol_target or not basket:
        return 1.0, float("nan")
    ac = piv["adj_close"]
    i = ac.index.get_loc(dt)
    win = ac.iloc[max(0, i - p.vt_lookback): i + 1][[b for b in basket if b in ac.columns]]
    r = win.pct_change(fill_method=None).iloc[1:].mean(axis=1, skipna=True)
    vol = float(r.std() * np.sqrt(250.0)) if len(r) > 10 else float("nan")
    if not np.isfinite(vol) or vol <= 0:
        return 1.0, vol
    return min(1.0, p.vol_target / vol), vol


# --- Corporate-action price adjustment ---


def price_factor(subject: str) -> float | None:
    """Multiplier for prices before the ex-date from one NSE subject; None for a demerger (taken from the
    ex-date's special pre-open price), 1.0 when the action does not change the share count."""
    text = " ".join((subject or "").split())
    low = text.lower()
    factor = 1.0
    m = _BONUS.search(text)
    if m and int(m.group(1)) > 0 and int(m.group(2)) > 0:
        new, old = int(m.group(1)), int(m.group(2))
        factor *= old / (new + old)
    if "split" in low or "sub-division" in low or "consolidation" in low:
        f = _FACE.search(text)
        if f:
            try:
                face_from, face_to = float(f.group(1).rstrip(".")), float(f.group(2).rstrip("."))
                if face_from > 0 and face_to > 0:
                    factor *= face_to / face_from
            except ValueError:
                pass
    if "demerg" in low and factor == 1.0:
        return None
    return factor


def dividend_amount(subject: str) -> float:
    """Rupees per share paid in cash by one NSE subject (all dividends in it added), 0 when none."""
    low = (subject or "").lower()
    if "dividend" not in low:
        return 0.0
    return sum(float(x) for x in _RUPEES.findall(subject or ""))


def load_renames(conn: sqlite3.Connection) -> dict[str, str]:
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='symbol_renames'").fetchone():
        return {}
    cols = {r[1] for r in conn.execute("PRAGMA table_info(symbol_renames)")}
    if {"old_sym", "canonical_sym"} <= cols:
        return dict(conn.execute("SELECT old_sym, canonical_sym FROM symbol_renames").fetchall())
    return {}


def etf_symbols(master_path: Path, renames: dict[str, str]) -> set[str]:
    if not master_path.exists():
        raise RuntimeError(f"Missing NSE ETF master {master_path}; run daily_scanner_vps.py once to download it.")
    etf = pd.read_csv(master_path)
    etf.columns = [c.strip() for c in etf.columns]
    names = set(etf["Symbol"].astype(str).str.strip())
    return names | {renames.get(s, s) for s in names}


def load_panel(conn: sqlite3.Connection, first_dt: str | None = None, last_dt: str | None = None,
               master_path: Path | None = None) -> dict:
    """Adjusted daily panel (date x symbol pivots) of EQ/BE rows, newest NSE names, ETFs flagged."""
    renames = load_renames(conn)
    where, params = "", []
    if first_dt:
        where += " AND dt >= ?"
        params.append(first_dt)
    if last_dt:
        where += " AND dt <= ?"
        params.append(last_dt)
    df = pd.read_sql_query(
        "SELECT dt, symbol, series, prev_close, open, high, low, close, turnover_lacs FROM eod_bhav "
        f"WHERE series IN ('EQ','BE') AND close > 0 AND open > 0{where}",
        conn, params=params,
    )
    df["nse_symbol"] = df["symbol"]
    if renames:
        df["symbol"] = df["symbol"].map(lambda s: renames.get(s, s))
    df = (df.sort_values(["symbol", "dt", "series"], ascending=[True, True, False])
            .drop_duplicates(["symbol", "dt"], keep="first").reset_index(drop=True))

    # Corporate actions on (canonical symbol, ex-date): share-count factors (bonus, split, consolidation),
    # demergers from the ex-date's special pre-open price, and cash dividends as (P - D) / P (total-return prices).
    ca = conn.execute("SELECT ex_dt, symbol, subject, is_major FROM corp_actions").fetchall()
    fixed: dict[tuple[str, str], float] = {}
    demerger: set[tuple[str, str]] = set()
    dividend: dict[tuple[str, str], float] = {}
    seen: set[tuple[str, str, str]] = set()
    for ex_dt, sym, subject, major in ca:
        key = (ex_dt, renames.get(sym, sym))
        norm = " ".join(str(subject).split()).lower()
        if (key[0], key[1], norm) in seen:  # the same action stored under the old and the new name, or re-spaced
            continue
        seen.add((key[0], key[1], norm))
        amt = dividend_amount(subject)
        if amt > 0:
            dividend[key] = dividend.get(key, 0.0) + amt
        if not major:
            continue
        f = price_factor(subject)
        if f is None:
            demerger.add(key)
        elif f != 1.0:
            fixed[key] = fixed.get(key, 1.0) * f
    keys = list(zip(df["dt"], df["symbol"]))
    f = np.array([fixed.get(k, 1.0) for k in keys])
    is_dm = np.array([k in demerger for k in keys])
    raw_gap = (df["open"] / df["prev_close"]).to_numpy()
    # A listed split / bonus that the price did not follow (NSE list wrong or the date moved) is not applied:
    # the stock is treated as bad data for 12 months instead of getting a fake 2x jump.
    contradicts = (f != 1.0) & (np.abs(raw_gap / f - 1.0) > FACTOR_TOLERANCE)
    f = np.where(contradicts, 1.0, f)
    dm_f = np.where((raw_gap > 0.2) & (raw_gap < 1.0), raw_gap, 1.0)
    f = np.where(is_dm & (f == 1.0), dm_f, f)
    div = np.array([dividend.get(k, 0.0) for k in keys]) / df["prev_close"].to_numpy()
    f = f * np.where((div > 0) & (div < 0.3), 1.0 - div, 1.0)
    has_ca = np.array([k in fixed or k in demerger for k in keys]) & ~contradicts
    df["f"] = f
    # Price multiplier of a row = product of the factors of all LATER ex-dates of that symbol.
    df["cp"] = df.iloc[::-1].groupby("symbol", sort=False)["f"].cumprod().iloc[::-1]
    df["mult"] = df["cp"] / df["f"]
    df["adj_open"] = df["open"] * df["mult"]
    df["adj_close"] = df["close"] * df["mult"]
    # Gap check on adjusted prices: a >40% overnight move with no corporate action is bad data (unlisted split).
    prev_adj = df.groupby("symbol", sort=False)["adj_close"].shift(1)
    gap = (df["adj_open"] / prev_adj - 1.0).abs()
    df["bad_gap"] = (((gap > GAP_LIMIT) & ~has_ca) | contradicts).astype(float)
    df["med_turn_20d"] = (df.groupby("symbol", sort=False)["turnover_lacs"]
                            .rolling(20, min_periods=20).median().reset_index(level=0, drop=True))

    etfs = etf_symbols(master_path or BASE_DIR / "data" / "eq_etfseclist.csv", renames)
    df["is_fund"] = df["symbol"].isin(etfs) | df["symbol"].str.contains(LIQ_GUARD, regex=True)

    piv = {}
    for col in ("adj_open", "adj_close", "open", "high", "low", "close", "prev_close", "med_turn_20d", "bad_gap"):
        piv[col] = df.pivot(index="dt", columns="symbol", values=col).sort_index()
    piv["is_eq"] = df.assign(e=(df["series"] == "EQ")).pivot(index="dt", columns="symbol", values="e").reindex_like(piv["close"]).fillna(False).astype(bool)
    piv["nse_symbol"] = df.pivot(index="dt", columns="symbol", values="nse_symbol").reindex_like(piv["close"])
    funds = set(df.loc[df["is_fund"], "symbol"])
    piv["bad_12m"] = piv["bad_gap"].fillna(0.0).rolling(252, min_periods=1).max() > 0
    ac = piv["adj_close"]
    ema50 = ac.ewm(span=50, adjust=False).mean()
    liquid = (piv["med_turn_20d"] >= 2000.0) & piv["is_eq"]
    liquid = liquid & ~liquid.columns.isin(funds)
    above = (ac > ema50) & liquid
    piv["breadth50"] = above.sum(axis=1) / liquid.sum(axis=1).replace(0, np.nan)
    nb = ac["NIFTYBEES"] if "NIFTYBEES" in ac else pd.Series(np.nan, index=ac.index)
    piv["nifty_below_200"] = nb < nb.rolling(200, min_periods=200).mean()
    piv["funds"] = funds
    piv["dates"] = list(ac.index)
    return piv


def month_end_signal_days(dates: list[str]) -> list[str]:
    """Last stored session of each month that has a later session (so the trade day exists)."""
    out = []
    for a, b in zip(dates, dates[1:]):
        if a[:7] != b[:7]:
            out.append(a)
    return out


def ranking(piv: dict, dt: str, p: Params) -> pd.DataFrame:
    """Eligible stocks on signal day `dt`, ranked by momentum (best first)."""
    ac = piv["adj_close"]
    i = ac.index.get_loc(dt)
    L, S = p.lookback_m * SESSIONS_PER_MONTH, p.skip_m * SESSIONS_PER_MONTH
    if i < L:
        return pd.DataFrame(columns=["mom", "close", "med_turn_cr"])
    past, recent = ac.iloc[i - L], ac.iloc[i - S]
    today_close = piv["close"].iloc[i]
    mom = recent / past - 1.0
    ok = (
        piv["is_eq"].iloc[i]
        & ~ac.columns.isin(piv["funds"])
        & (piv["med_turn_20d"].iloc[i] >= p.min_turn_cr * 100.0)
        & (today_close >= p.min_price)
        & ~piv["bad_12m"].iloc[i]
        & mom.notna()
        & ac.iloc[i - L : i + 1].notna().sum().ge(int(0.9 * (L + 1)))  # traded on >= 90% of the window
    )
    out = pd.DataFrame({"mom": mom[ok], "close": today_close[ok], "med_turn_cr": piv["med_turn_20d"].iloc[i][ok] / 100.0})
    out["nse_symbol"] = piv["nse_symbol"].iloc[i][ok]
    return out.sort_values("mom", ascending=False)


def risk_off(piv: dict, dt: str, p: Params) -> bool:
    if p.regime == "breadth50":
        b = piv["breadth50"].get(dt)
        return bool(pd.notna(b) and b < 0.45)
    if p.regime == "trend200":
        return bool(piv["nifty_below_200"].get(dt, False))
    return False


def plan(piv: dict, dt: str, p: Params, held: set[str]) -> tuple[list[str], list[str], pd.DataFrame]:
    """(sell, buy in priority order, ranking) for signal day `dt` given held symbols."""
    rk = ranking(piv, dt, p)
    if risk_off(piv, dt, p):
        return sorted(held), [], rk
    order = list(rk.index)
    keep_zone = set(order[: int(p.buffer * p.top_n)])
    keep = [s for s in held if s in keep_zone]
    sell = sorted(held - set(keep))
    slots = max(0, p.top_n - len(keep))
    buy = [s for s in order if s not in held][:slots]
    return sell, buy, rk


# --- Backtest ---


def simulate(piv: dict, p: Params, *, capital: float = 500_000.0, start: str, end: str, slip: float = 0.0015,
             brokerage: float = 0.0, liq_rates: dict[str, float] | None = None, charges=None) -> dict:
    """Daily simulation from the first signal day >= start to end. Returns equity, trades and stats."""
    if charges is None:
        from backtest_champion_v2_u5 import calc_exact_charges as charges  # same contract-note math as v3 / W3
    dates = [d for d in piv["dates"] if d <= end]
    signals = set(d for d in month_end_signal_days(dates) if d >= start)
    first_sig = min(signals)
    dates = [d for d in dates if d >= first_sig]
    AO, AC = piv["adj_open"], piv["adj_close"]
    O, H, Lo, PC = piv["open"], piv["high"], piv["low"], piv["prev_close"]
    cash = capital
    pos: dict[str, dict] = {}
    last_px: dict[str, float] = {}
    pend_sell: set[str] = set()
    pend_buy: list[str] = []
    pend_rebal, pend_expo = False, 1.0
    expo_hist: list[tuple[str, float]] = []
    eq, trades = [], []
    n_charges = 0.0
    blocked = {"buy_upper": 0, "sell_lower": 0, "missing_exit": 0}

    def sell(sym, px_adj, dt, why):
        nonlocal cash, n_charges
        q = pos.pop(sym)
        value = q["qty"] * px_adj
        chg = charges(q["cost"], value, False, "STOCK") + 2 * brokerage * 1.18
        cash += value - chg
        n_charges += chg
        trades.append({"symbol": sym, "entry_dt": q["dt"], "exit_dt": dt, "cost": round(q["cost"], 2),
                       "value": round(value, 2), "net": round(value - q["cost"] - chg, 2), "why": why})

    for dt in dates:
        if liq_rates:
            cash *= 1.0 + liq_rates.get(dt[:4], 0.055) / 250.0
        o_row, ao_row = O.loc[dt], AO.loc[dt]
        h_row, l_row, pc_row = H.loc[dt], Lo.loc[dt], PC.loc[dt]
        # Sells first, at the open.
        for sym in sorted(pend_sell):
            if sym not in pos:
                pend_sell.discard(sym)
                continue
            if pd.isna(o_row.get(sym)):
                continue
            if o_row[sym] == h_row[sym] == l_row[sym] and o_row[sym] < pc_row[sym]:
                blocked["sell_lower"] += 1
                continue
            sell(sym, ao_row[sym] * (1.0 - slip), dt, "rebalance")
            pend_sell.discard(sym)
        if pend_rebal and p.vol_target:
            equity = cash + sum(q["qty"] * last_px.get(s, 0.0) for s, q in pos.items())
            target = equity * pend_expo / p.top_n
            for sym in list(pos):
                if pd.isna(o_row.get(sym)) or o_row[sym] == h_row[sym] == l_row[sym]:
                    continue  # no fill on a circuit-locked open
                px = ao_row[sym]
                q = pos[sym]
                cur = q["qty"] * px
                if cur > target * (1 + VT_BAND):
                    n = math.floor((cur - target) / px)
                    if 0 < n < q["qty"] and n * px >= MIN_ORDER:
                        part_cost = q["cost"] * n / q["qty"]
                        value = n * px * (1.0 - slip)
                        chg = charges(part_cost, value, False, "STOCK") + brokerage * 1.18
                        cash += value - chg
                        n_charges += chg
                        trades.append({"symbol": sym, "entry_dt": q["dt"], "exit_dt": dt, "cost": round(part_cost, 2),
                                       "value": round(value, 2), "net": round(value - part_cost - chg, 2), "why": "vol-trim"})
                        q["qty"] -= n
                        q["cost"] -= part_cost
                elif cur < target * (1 - VT_BAND):
                    buy_px = px * (1.0 + slip)
                    n = math.floor(min(target - cur, cash * 0.995) / buy_px)
                    if n > 0 and n * buy_px >= MIN_ORDER:
                        cash -= n * buy_px
                        q["qty"] += n
                        q["cost"] += n * buy_px
        pend_rebal = False
        if pend_buy:
            equity = cash + sum(q["qty"] * last_px.get(s, 0.0) for s, q in pos.items())
            target = equity * (pend_expo if p.vol_target else 1.0) / p.top_n
            for sym in pend_buy:
                if pd.isna(o_row.get(sym)):
                    continue
                if o_row[sym] == h_row[sym] == l_row[sym] and o_row[sym] > pc_row[sym]:
                    blocked["buy_upper"] += 1
                    continue
                px = ao_row[sym] * (1.0 + slip)
                qty = math.floor(min(target, cash * 0.995) / px)
                if qty <= 0 or qty * px < MIN_ORDER:
                    continue
                cash -= qty * px
                pos[sym] = {"qty": qty, "cost": qty * px, "dt": dt, "missing": 0}
            pend_buy = []
        # Mark to market; a holding without rows for 20 sessions (suspension or delisting) exits at its last close.
        ac_row = AC.loc[dt]
        for sym in list(pos):
            v = ac_row.get(sym)
            if pd.notna(v):
                last_px[sym] = float(v)
                pos[sym]["missing"] = 0
            else:
                pos[sym]["missing"] += 1
                if pos[sym]["missing"] >= 20:
                    blocked["missing_exit"] += 1
                    sell(sym, last_px.get(sym, 0.0) * (1.0 - slip), dt, "no data 20 sessions")
        equity = cash + sum(q["qty"] * last_px.get(s, 0.0) for s, q in pos.items())
        eq.append((dt, equity, len(pos)))
        if dt in signals:
            s, b, _ = plan(piv, dt, p, set(pos))
            pend_sell = set(s)
            pend_buy = b
            pend_expo, _ = exposure(piv, dt, p, [x for x in pos if x not in pend_sell] + b)
            pend_rebal = True
            expo_hist.append((dt, pend_expo))
    e = pd.DataFrame(eq, columns=["dt", "equity", "n_pos"]).set_index("dt")
    t = pd.DataFrame(trades)
    return {"equity": e["equity"], "n_pos": e["n_pos"], "trades": t, "charges": n_charges, "blocked": blocked,
            "params": p, "exposure": pd.Series(dict(expo_hist))}


def metrics(eq: pd.Series, capital: float | None = None) -> dict:
    eq = eq.dropna()
    cap = capital or float(eq.iloc[0])
    yrs = (pd.Timestamp(eq.index[-1]) - pd.Timestamp(eq.index[0])).days / 365.25
    cagr = ((eq.iloc[-1] / cap) ** (1 / yrs) - 1) * 100 if yrs > 0 else 0.0
    dd = float(((eq / eq.cummax() - 1) * 100).min())
    r = eq.pct_change().dropna()
    sharpe = float(r.mean() / r.std() * np.sqrt(250)) if r.std() > 0 else 0.0
    return {"end": round(float(eq.iloc[-1]), 0), "cagr%": round(cagr, 2), "dd%": round(dd, 2),
            "calmar": round(cagr / abs(dd), 2) if dd < 0 else 99.0, "sharpe": round(sharpe, 2)}


def yearly(eq: pd.Series) -> pd.DataFrame:
    """Return and max drawdown of each calendar year."""
    eq = eq.dropna()
    idx = pd.to_datetime(eq.index)
    s = pd.Series(eq.values, index=idx)
    rows = []
    prev_end = s.iloc[0]
    for y, part in s.groupby(s.index.year):
        start = prev_end
        path = pd.concat([pd.Series([start]), part.reset_index(drop=True)])
        rows.append({"year": int(y), "ret%": round((part.iloc[-1] / start - 1) * 100, 2),
                     "dd%": round(float(((path / path.cummax() - 1) * 100).min()), 2)})
        prev_end = part.iloc[-1]
    return pd.DataFrame(rows).set_index("year")


# --- Live scanner ---


def _parse_open(raw: str | None) -> dict[str, int]:
    out: dict[str, int] = {}
    for part in (raw or "").split(","):
        part = part.strip()
        if not part:
            continue
        sym, _, qty = part.partition(":")
        try:
            q = int(float(qty)) if qty else 0
        except ValueError as exc:
            raise ValueError(f"Invalid --open item '{part}'. Use SYMBOL:QTY, e.g. TCS:12") from exc
        out[sym.strip().upper()] = q
    return out


def _is_last_session_of_month(conn: sqlite3.Connection, day: str) -> tuple[bool, str]:
    """(is `day` the last NSE session of its month, next session date) from the NSE holiday list."""
    hol = set()
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='nse_holidays'").fetchone():
        hol = {r[0] for r in conn.execute("SELECT dt FROM nse_holidays")}
    d = date.fromisoformat(day) + timedelta(days=1)
    for _ in range(15):
        if d.weekday() < 5 and d.isoformat() not in hol:
            break
        d += timedelta(days=1)
    return d.isoformat()[:7] != day[:7], d.isoformat()


def run_scan(capital: float, as_of: str | None, open_pos: dict[str, int], p: Params, db_path: Path,
             sync: bool, allow_stale: bool) -> None:
    import daily_scanner_vps as dsv  # same database, NSE sync and stale-data rules as Engine #1

    conn = sqlite3.connect(str(db_path))
    dsv.ensure_tables(conn)
    warnings = dsv.sync_recent_days(conn) if sync else []
    latest = as_of or conn.execute("SELECT MAX(dt) FROM eod_bhav").fetchone()[0]
    if not latest:
        raise RuntimeError("eod_bhav is empty; run without --no-fetch first.")
    if as_of is None and sync and not allow_stale:
        hol = {r[0] for r in conn.execute("SELECT dt FROM nse_holidays")} if conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='nse_holidays'").fetchone() else set()
        expected = dsv._expected_nse_date(None, hol).isoformat()
        if latest < expected:
            print(f"🛑 STALE DATA: DB latest {latest}, expected {expected}. Run again later or pass --allow-stale.",
                  file=sys.stderr)
            for w in warnings:
                print("  -", w, file=sys.stderr)
            raise SystemExit(2)
    first = conn.execute(
        "SELECT MIN(dt) FROM (SELECT DISTINCT dt FROM eod_bhav WHERE dt <= ? ORDER BY dt DESC LIMIT 400)", (latest,)
    ).fetchone()[0]
    n_have = conn.execute("SELECT COUNT(DISTINCT dt) FROM eod_bhav WHERE dt >= ? AND dt <= ?", (first, latest)).fetchone()[0]
    if n_have < 300:
        warnings = list(warnings) + [
            f"only {n_have} sessions of history: 12-1M momentum needs 273+ and the vol target 63 more. "
            "Copy the full trading_upstox.db to this VPS."
        ]
    piv = load_panel(conn, first, latest, dsv.ETF_MASTER_PATH)
    renames = load_renames(conn)
    month_end, next_session = _is_last_session_of_month(conn, latest)
    conn.close()
    held = {renames.get(s, s): q for s, q in open_pos.items()}
    sell, buy, rk = plan(piv, latest, p, set(held))
    expo, bvol = exposure(piv, latest, p, [x for x in held if x not in sell] + buy)
    target_val = capital * expo / p.top_n
    off = risk_off(piv, latest, p)
    b50 = piv["breadth50"].get(latest)

    lines: list[str] = ["=" * 96]
    lines.append(f"ENGINE #3 — {p.label()} MOMENTUM (NSE Cash Delivery) | Date: {latest} | Cap: ₹{capital:,.0f} | Slot: ₹{target_val:,.0f}")
    lines.append(
        f"Breadth50: {b50 * 100:.1f}% | NIFTYBEES < 200DMA: {'YES' if piv['nifty_below_200'].get(latest, False) else 'NO'} | "
        f"Regime Filter: {p.regime} -> {'RISK-OFF 🛑 (100% LIQUIDBEES)' if off else 'INVESTED ✅'}"
    )
    if p.vol_target:
        lines.append(f"Volatility Target {p.vol_target * 100:.0f}%: basket vol {bvol * 100:.1f}% -> INVEST {expo * 100:.0f}% "
                     f"(₹{capital * expo:,.0f}), rest ₹{capital * (1 - expo):,.0f} in LIQUIDBEES")
    if month_end:
        lines.append(f"📅 REBALANCE DAY: last NSE session of the month -> place orders at the open on {next_session}")
    else:
        lines.append(f"ℹ️ Not a rebalance day (next signal: last NSE session of {latest[:7]}). List shown for reference only.")
    if warnings:
        lines.append("⚠️ [DATA / SYNC WARNINGS]:")
        lines.extend(f"   - {w}" for w in warnings)
    lines.append("=" * 96)
    if rk.empty:
        lines.append("No eligible stocks (history too short?).")
    else:
        top = rk.head(int(p.buffer * p.top_n)).copy()
        top["rank"] = range(1, len(top) + 1)
        rows = []
        for sym, r in top.head(p.top_n).iterrows():
            status = "HOLD" if sym in held else ("BUY" if sym in buy else "-")
            qty = int(target_val / r["close"]) if status == "BUY" else (held.get(sym) or "")
            rows.append({"Rank": int(r["rank"]), "Symbol": r["nse_symbol"], "Close": round(r["close"], 2),
                         "Mom12-1%": round(r["mom"] * 100, 1), "Turn20dCr": round(r["med_turn_cr"], 1),
                         "Action": status, "Qty": qty})
        lines.append(f"\nTop-{p.top_n} by {p.lookback_m}-{p.skip_m} Month Momentum (held stocks stay while rank <= "
                     f"{int(p.buffer * p.top_n)}):")
        lines.append(pd.DataFrame(rows).to_string(index=False))
        if held:
            lines.append("\n[OPEN POSITION CHECK]")
            for sym, q in held.items():
                rnk = (list(rk.index).index(sym) + 1) if sym in rk.index else None
                act = "🚨 SELL at next open" if sym in sell else "HOLD ✅"
                if sym not in sell and p.vol_target and sym in piv["close"].columns and q:
                    px = float(piv["close"].at[latest, sym])
                    tq = int(target_val / px)
                    if abs(q * px - target_val) > VT_BAND * target_val:
                        act = f"RESIZE to qty {tq} ({'trim' if q > tq else 'add'} {abs(q - tq)}) at next open"
                lines.append(f"  - {sym}: Qty={q} | Rank {rnk or 'not eligible'} -> {act}")
        if month_end:
            lines.append("\nOrders for the next open:")
            lines.append("  SELL: " + (", ".join(sell) if sell else "-"))
            lines.append("  BUY : " + (", ".join(f"{rk.loc[s, 'nse_symbol']} x{int(target_val / rk.loc[s, 'close'])}"
                                               for s in buy) if buy else "-"))
        lines.append("\nExecution Rules (Engine #3):")
        lines.append("  1. Trade ONLY on the first session after the month's last session, 09:15-09:30 AM, limit <= open +1%.")
        lines.append("  2. Skip a BUY locked at upper circuit; a SELL locked at lower circuit is retried the next morning.")
        lines.append("  3. Equal weight: each stock ≈ capital / 20. No stop-loss: exits happen only at the monthly rebalance.")
        lines.append("  4. Never change the settings after a bad month (walk-forward test: re-tuning cut CAGR to 11.7%).")
        lines.append("  5. Keep leftover cash in LIQUIDBEES / LIQUIDCASE.")
    report = "\n".join(lines)
    print(report)
    if as_of is None:
        dsv._send_telegram_if_configured(report)


def main() -> None:
    ap = argparse.ArgumentParser(description="Engine #3: 12-1 month momentum Top-20")
    ap.add_argument("--capital", type=float, default=200_000.0)
    ap.add_argument("--open", default=None, help="current holdings SYM:QTY,SYM:QTY")
    ap.add_argument("--date", default=None, help="historical scan date YYYY-MM-DD")
    ap.add_argument("--no-fetch", action="store_true", help="skip the NSE sync")
    ap.add_argument("--allow-stale", action="store_true")
    ap.add_argument("--top", type=int, default=20)
    ap.add_argument("--regime", choices=["none", "breadth50", "trend200"], default="none")
    ap.add_argument("--vol-target", type=float, default=0.0, help="e.g. 0.15 = invest min(1, 15%% / basket vol)")
    ap.add_argument("--db", default=None, help="SQLite path (default: daily_scanner_vps.DB_PATH)")
    a = ap.parse_args()
    if a.capital <= 0:
        raise ValueError("--capital must be > 0")
    import daily_scanner_vps as dsv

    run_scan(a.capital, a.date, _parse_open(a.open), Params(top_n=a.top, regime=a.regime, vol_target=a.vol_target),
             Path(a.db) if a.db else dsv.DB_PATH, sync=not a.no_fetch, allow_stale=a.allow_stale)


if __name__ == "__main__":
    main()
