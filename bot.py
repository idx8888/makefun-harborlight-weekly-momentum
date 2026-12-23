"""Harborlight Weekly Momentum -- live paper bot for predicted-stocks-week-01.

Runs on our own infrastructure against predicted.gg's paper US-equity
markets across the five NYSE sessions of the race week (23, 24, 28, 29 and
30 Dec 2026; 24 Dec closes early at 13:00 ET). Paper money only: a
predicted.gg agent trades a simulated account, nothing here touches real
funds.

Scoring is annualized MPPM at gamma=10 over the five trading-day splits,
with paid places only above the cash-par floor (MPPM > 0). That objective
punishes variance roughly five times as hard as it rewards mean return, so
the strategy is deliberately unheroic:

* Exposure ramps up over the week instead of going all-in on day one:
  target long exposure is about 18% of equity in session 1, rising to
  roughly 42% by session 4, then the book is flattened into the final
  close on 30 Dec so the last split is locked in cash. A bot that starts
  late (a missed session counts as a flat day either way) simply targets
  the current session's rung, in capped steps, rather than doubling up to
  "catch up".
* The universe is diversified large-cap / index names (SPY, QQQ, DIA, IWM,
  AAPL, MSFT, NVDA, AMZN, GOOGL, META), intersected with the venue's live
  stock instrument list. Each session, names are scored on trend (last
  close vs 5- and 20-day averages) and 10-day momentum, weighted by
  inverse 20-day volatility, and only the top six uptrending names are
  held, each capped at 9% of equity. If nothing is in an uptrend the
  target collapses to a small 8% SPY position: enough activity to clear
  the >=10 window-fills gate, little directional risk against the tape.
* Risk brakes: a 2% fall from the week's peak equity halves the target;
  3.5% flattens the book and stops buying for the rest of the week.
* Race hygiene: orders only inside regular NYSE hours (09:30-16:00
  America/New_York, 13:00 close on 24 Dec), never on/after the race
  deadline 2026-12-30T22:13:00Z, stock asset class and whitelist symbols
  only, and every race order tagged client_order_id mf1.<commit8>.<n>
  with the counter persisted to disk before the order is sent, so a
  restart never reuses a tag. The bot exits by itself after the deadline.

Prices come from the public Yahoo Finance chart API (predicted.gg serves
no quotes), with Stooq's daily CSV as a last-close fallback. Sizing uses
account equity from GET /v1/account; sells use quantities from
GET /v1/positions.

Environment: CT_API_KEY and RACE_COMMIT8 (first 8 hex of the submitted
commit) are required for live trading; PREDICTED_API_URL / CT_API_URL
override the API base. BOT_DRY_RUN=1 prints the session plan and intended
first orders without a key and sends nothing. Never commit keys.
"""

from __future__ import annotations

import json
import math
import os
import re
import sys
import time
from datetime import datetime, time as dtime, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
RACE_END = datetime(2026, 12, 30, 22, 13, tzinfo=timezone.utc)
# (session date, close time ET) -- 24 Dec is the early close.
SESSIONS: list[tuple[str, dtime]] = [
    ("2026-12-23", dtime(16, 0)),
    ("2026-12-24", dtime(13, 0)),
    ("2026-12-28", dtime(16, 0)),
    ("2026-12-29", dtime(16, 0)),
    ("2026-12-30", dtime(16, 0)),
]
# Target long exposure per session index; the final session de-risks to 0.
EXPOSURE_RAMP = [0.18, 0.27, 0.36, 0.42, 0.30]
UNIVERSE = ["SPY", "QQQ", "DIA", "IWM", "AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META"]
MAX_NAMES = 6
MAX_NAME_FRAC = 0.09          # per-name cap, fraction of equity
FLAT_TAPE_FRAC = 0.08         # SPY-only target when nothing trends up
MAX_STEP_FRAC = 0.06          # max buy notional per tick, fraction of equity
MIN_ORDER_FRAC = 0.004        # ignore rebalances smaller than this
SOFT_DRAWDOWN = 0.02          # halve target past -2% from peak equity
HARD_DRAWDOWN = 0.035         # flatten + halt buys past -3.5%
TICK_SECONDS = 300
COMMIT8_RE = re.compile(r"^[0-9a-f]{8}$")


def log(msg: str) -> None:
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"[{stamp}] {msg}", flush=True)


class Ledger:
    """Persisted bot state: order counter, peak equity, halt flag, plan day."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.counter = 0
        self.peak_equity: float | None = None
        self.halted = False
        self.plan_day = ""
        self.plan_weights: dict[str, float] = {}
        if path.exists():
            try:
                doc = json.loads(path.read_text(encoding="utf-8"))
                self.counter = int(doc.get("counter", 0))
                peak = doc.get("peak_equity")
                self.peak_equity = float(peak) if peak else None
                self.halted = bool(doc.get("halted", False))
                self.plan_day = str(doc.get("plan_day", ""))
                weights = doc.get("plan_weights") or {}
                self.plan_weights = {str(k): float(v) for k, v in weights.items()}
            except (OSError, ValueError, TypeError) as exc:
                log(f"state file unreadable ({exc}); starting fresh")

    def save(self) -> None:
        doc = {
            "counter": self.counter,
            "peak_equity": self.peak_equity,
            "halted": self.halted,
            "plan_day": self.plan_day,
            "plan_weights": self.plan_weights,
        }
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
        tmp.replace(self.path)

    def next_tag(self, commit8: str) -> str:
        self.counter += 1
        self.save()  # persist before sending: a crash must not reuse a tag
        return f"mf1.{commit8}.{self.counter}"


class Venue:
    """Thin predicted.gg paper-trading client (stdlib HTTP only)."""

    def __init__(self, base_url: str, api_key: str) -> None:
        self.base = base_url.rstrip("/")
        self.key = api_key

    def call(self, method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        req = Request(
            f"{self.base}{path}",
            data=None if payload is None else json.dumps(payload).encode("utf-8"),
            method=method,
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.key}",
            },
        )
        try:
            with urlopen(req, timeout=30) as resp:
                doc = json.loads(resp.read().decode("utf-8"))
        except HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"HTTP {exc.code} {method} {path}: {body[:300]}") from exc
        if not isinstance(doc, dict):
            raise RuntimeError(f"unexpected non-object response from {path}")
        return doc

    def equity(self) -> float:
        value = float(self.call("GET", "/v1/account").get("equity") or 0.0)
        if not math.isfinite(value) or value <= 0:
            raise RuntimeError(f"bad equity from /v1/account: {value!r}")
        return value

    def holdings(self) -> dict[str, tuple[float, float]]:
        """symbol -> (qty, market value) for long stock positions."""
        out: dict[str, tuple[float, float]] = {}
        for item in self.call("GET", "/v1/positions").get("items", []):
            qty = float(item.get("qty") or 0.0)
            if qty <= 0:
                continue
            value = item.get("market_value")
            if value is None:
                mark = float(item.get("mark_price") or item.get("avg_cost") or 0.0)
                value = qty * mark
            out[str(item["symbol"])] = (qty, float(value))
        return out

    def supported_stocks(self) -> set[str]:
        try:
            doc = self.call("GET", "/v1/instruments?asset_class=stock&limit=200")
        except RuntimeError as exc:
            log(f"instrument list unavailable ({exc}); using whitelist as-is")
            return set(UNIVERSE)
        symbols = {
            str(item.get("symbol"))
            for item in doc.get("items", [])
            if item.get("symbol")
        }
        return symbols or set(UNIVERSE)

    def place(self, ledger: Ledger, commit8: str, symbol: str, side: str,
              *, notional: float | None = None, qty: float | None = None) -> None:
        if symbol not in UNIVERSE:
            raise RuntimeError(f"refusing non-whitelist symbol {symbol}")
        payload: dict[str, Any] = {
            "client_order_id": ledger.next_tag(commit8),
            "symbol": symbol,
            "asset_class": "stock",
            "side": side,
            "type": "market",
            "time_in_force": "day",
        }
        if notional is not None:
            payload["notional"] = f"{notional:.2f}"
        else:
            payload["qty"] = f"{qty:.6f}"
        accepted = self.call("POST", "/v1/orders", payload)
        order = accepted.get("order") or {}
        log(f"order {payload['client_order_id']}: {side} "
            f"{payload.get('notional') or payload.get('qty')} {symbol} "
            f"-> {order.get('status', 'accepted')}")


def daily_closes(symbol: str) -> list[float]:
    """Recent daily closes from Yahoo's public chart API; Stooq fallback."""
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
           "?range=3mo&interval=1d")
    try:
        req = Request(url, headers={"Accept": "application/json",
                                    "User-Agent": "Mozilla/5.0"})
        with urlopen(req, timeout=15) as resp:
            doc = json.loads(resp.read().decode("utf-8"))
        result = doc["chart"]["result"][0]
        closes = [float(c) for c in result["indicators"]["quote"][0]["close"]
                  if c is not None]
        live = result.get("meta", {}).get("regularMarketPrice")
        if live and closes and abs(float(live) - closes[-1]) > 1e-9:
            closes.append(float(live))  # today's provisional close
        if len(closes) >= 21:
            return closes
    except Exception as exc:  # noqa: BLE001 - any feed failure falls through
        log(f"yahoo closes failed for {symbol}: {exc}")
    try:
        req = Request(f"https://stooq.com/q/l/?s={symbol.lower()}.us"
                      "&f=sd2t2ohlcv&h&e=csv",
                      headers={"User-Agent": "Mozilla/5.0"})
        with urlopen(req, timeout=15) as resp:
            rows = resp.read().decode("utf-8", errors="replace").strip().splitlines()
        if len(rows) >= 2:
            close = float(rows[1].split(",")[6])
            if close > 0:
                return [close] * 21  # flat history: trend-neutral
    except Exception as exc:  # noqa: BLE001
        log(f"stooq fallback failed for {symbol}: {exc}")
    return []


def session_plan(symbols: list[str]) -> dict[str, float]:
    """Relative weights (summing to 1) for today's uptrending names.

    A name qualifies when its last close sits above both its 5- and 20-day
    averages; qualifying names are ranked by 10-day momentum and weighted
    by inverse 20-day volatility, top MAX_NAMES kept. Empty dict means a
    flat tape: the caller falls back to the small SPY-only target.
    """
    scored: list[tuple[str, float, float]] = []  # symbol, momentum, weight seed
    for symbol in symbols:
        closes = daily_closes(symbol)
        if len(closes) < 21:
            continue
        last = closes[-1]
        sma5 = sum(closes[-5:]) / 5.0
        sma20 = sum(closes[-20:]) / 20.0
        if last <= sma5 or last <= sma20:
            continue
        momentum = last / closes[-11] - 1.0
        rets = [closes[i] / closes[i - 1] - 1.0 for i in range(len(closes) - 20, len(closes))]
        mean = sum(rets) / len(rets)
        vol = math.sqrt(sum((r - mean) ** 2 for r in rets) / len(rets)) or 0.01
        scored.append((symbol, momentum, 1.0 / max(vol, 0.002)))
    scored.sort(key=lambda row: row[1], reverse=True)
    picked = scored[:MAX_NAMES]
    if not picked:
        return {}
    total = sum(seed for _, _, seed in picked)
    return {symbol: seed / total for symbol, _, seed in picked}


def session_index(now_et: datetime) -> int | None:
    today = now_et.strftime("%Y-%m-%d")
    for idx, (day, _close) in enumerate(SESSIONS):
        if day == today:
            return idx
    return None


def market_open(now_et: datetime) -> bool:
    idx = session_index(now_et)
    if idx is None:
        return False
    close = SESSIONS[idx][1]
    return dtime(9, 30) <= now_et.time() < close


def target_exposure(idx: int, now_et: datetime, halted: bool) -> float:
    """Exposure target for this tick, including the final-day wind-down."""
    if halted:
        return 0.0
    base = EXPOSURE_RAMP[idx]
    if idx == len(SESSIONS) - 1:
        # Final session: hold a reduced book in the morning, then walk it
        # to zero into the close so the last split settles in cash.
        minutes = now_et.hour * 60 + now_et.minute
        if minutes >= 15 * 60 + 45:
            return 0.0
        if minutes >= 15 * 60:
            return base / 2.0
    return base


def rebalance(venue: Venue, ledger: Ledger, commit8: str, symbols: list[str],
              now_et: datetime) -> None:
    idx = session_index(now_et)
    if idx is None:
        return
    equity = venue.equity()
    if ledger.peak_equity is None or equity > ledger.peak_equity:
        ledger.peak_equity = equity
        ledger.save()
    drawdown = 1.0 - equity / ledger.peak_equity
    if drawdown >= HARD_DRAWDOWN and not ledger.halted:
        ledger.halted = True
        ledger.save()
        log(f"hard drawdown brake: equity {equity:.2f} is {drawdown:.1%} below "
            f"peak {ledger.peak_equity:.2f}; flattening, no more buys this week")

    today = now_et.strftime("%Y-%m-%d")
    if ledger.plan_day != today:
        ledger.plan_weights = session_plan(symbols)
        ledger.plan_day = today
        ledger.save()
        log(f"session {idx + 1}/5 plan: "
            + (", ".join(f"{s} {w:.0%}" for s, w in sorted(ledger.plan_weights.items()))
               or "flat tape, SPY-only fallback"))

    exposure = target_exposure(idx, now_et, ledger.halted)
    if drawdown >= SOFT_DRAWDOWN and not ledger.halted:
        exposure /= 2.0
    if ledger.plan_weights:
        targets = {s: min(w * exposure, MAX_NAME_FRAC)
                   for s, w in ledger.plan_weights.items() if s in symbols}
    elif "SPY" in symbols and exposure > 0:
        targets = {"SPY": min(FLAT_TAPE_FRAC, exposure)}
    else:
        targets = {}
    if exposure == 0.0:
        targets = {}

    held = venue.holdings()
    # Sells first: anything held above target (or no longer in the plan).
    for symbol, (qty, value) in sorted(held.items()):
        if symbol not in UNIVERSE:
            log(f"holding non-whitelist {symbol}; leaving it untouched")
            continue
        want = targets.get(symbol, 0.0) * equity
        excess = value - want
        if excess < MIN_ORDER_FRAC * equity:
            continue
        sell_qty = qty if want <= 0 else qty * min(excess / value, 1.0)
        if sell_qty > 0:
            venue.place(ledger, commit8, symbol, "sell", qty=sell_qty)
    # Then buys, one capped step toward target per tick.
    if ledger.halted or exposure == 0.0:
        return
    budget = MAX_STEP_FRAC * equity
    for symbol, frac in sorted(targets.items(), key=lambda kv: -kv[1]):
        if budget <= 0:
            break
        have = held.get(symbol, (0.0, 0.0))[1]
        shortfall = frac * equity - have
        if shortfall < MIN_ORDER_FRAC * equity:
            continue
        spend = min(shortfall, budget)
        venue.place(ledger, commit8, symbol, "buy", notional=spend)
        budget -= spend


def dry_run() -> int:
    print("Harborlight Weekly Momentum -- dry run, nothing sent")
    for idx, (day, close) in enumerate(SESSIONS):
        print(f"  session {idx + 1}: {day} 09:30-{close.strftime('%H:%M')} ET, "
              f"target exposure {EXPOSURE_RAMP[idx]:.0%}"
              + (" (winds to 0 into the close)" if idx == len(SESSIONS) - 1 else ""))
    weights = session_plan(UNIVERSE)
    if weights:
        print("  today's plan weights: "
              + ", ".join(f"{s} {w:.0%}" for s, w in sorted(weights.items())))
    else:
        print(f"  flat tape today: SPY-only target {FLAT_TAPE_FRAC:.0%} of equity")
    print(f"  orders would be tagged mf1.<commit8>.<n>; race ends "
          f"{RACE_END.strftime('%Y-%m-%dT%H:%M:%SZ')}")
    return 0


def main() -> int:
    if os.environ.get("BOT_DRY_RUN", "").strip() == "1":
        return dry_run()
    commit8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
    if not COMMIT8_RE.match(commit8):
        print("RACE_COMMIT8 must be the first 8 hex chars of the submitted commit",
              file=sys.stderr)
        return 2
    api_key = os.environ.get("CT_API_KEY", "").strip()
    if not api_key:
        print("CT_API_KEY is required for live paper trading", file=sys.stderr)
        return 2
    base = (os.environ.get("PREDICTED_API_URL", "").strip()
            or os.environ.get("CT_API_URL", "").strip()
            or "https://api.predicted.gg")
    venue = Venue(base, api_key)
    ledger = Ledger(Path(__file__).resolve().parent / ".bot-state.json")
    symbols = [s for s in UNIVERSE if s in venue.supported_stocks()] or list(UNIVERSE)
    log(f"Harborlight Weekly Momentum live (paper) on {symbols}; "
        f"tag prefix mf1.{commit8}.*; counter at {ledger.counter}")

    while True:
        now = datetime.now(timezone.utc)
        if now >= RACE_END:
            log("race deadline reached; exiting")
            return 0
        now_et = now.astimezone(ET)
        if market_open(now_et):
            try:
                rebalance(venue, ledger, commit8, symbols, now_et)
            except Exception as exc:  # noqa: BLE001 - keep the week alive
                log(f"tick failed, will retry next tick: {exc}")
            time.sleep(TICK_SECONDS)
        else:
            # Sleep until the next session open (or the deadline).
            nxt = RACE_END
            for day, _close in SESSIONS:
                open_et = datetime.strptime(day, "%Y-%m-%d").replace(
                    hour=9, minute=30, tzinfo=ET)
                if open_et.astimezone(timezone.utc) > now:
                    nxt = min(nxt, open_et.astimezone(timezone.utc))
                    break
            wait = max(30.0, min((nxt - now).total_seconds(), 3600.0))
            log(f"market closed ({now_et.strftime('%Y-%m-%d %H:%M')} ET); "
                f"sleeping {wait / 60:.0f} min")
            time.sleep(wait)


if __name__ == "__main__":
    raise SystemExit(main())
