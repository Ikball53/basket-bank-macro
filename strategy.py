#!/usr/bin/env python3
"""Basket Bank Macro — live bot for make.fun predicted-crypto-race-01.

Runs on our own machine (never in the grader sandbox) against the
predicted.gg paper-trading API. Standard library only (urllib).

Idea, in one paragraph: the race score punishes variance and drawdown
(gamma = 10), so the winning shape is a large, diversified majors basket
that banks a modest profit early and then sits in cash. We deploy up to
85% of the $100k paper equity into BTC/ETH/SOL weighted 50/30/20, split
into small tranches so the fill count is naturally healthy and no single
order trips a per-order volume cap. The moment the basket is up +0.70%
of deployed capital we flatten everything and never re-enter. A hard
stop flattens on a 1.2% equity drawdown from the peak, and a time stop
flattens inside the final hour of the window. Cash after banking wins.

predicted.gg serves no quote endpoint, so profit checks read the
account equity and open positions the API reports.

Environment:
    CT_API_KEY     API key for https://api.predicted.gg (required to trade)
    RACE_COMMIT8   first 8 chars of the entry commit SHA (order tagging)

Usage:
    python3 strategy.py --dry-run   # plan only, place no orders
    python3 strategy.py --status    # print account / positions / state
    python3 strategy.py --step      # one decision tick (cron-friendly)
    python3 strategy.py --flatten   # manual bank: sell all, never re-enter
    python3 strategy.py --self-test # offline checks, no network or key
    python3 strategy.py             # loop ticks until banked or stopped
"""

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

API_BASE = "https://api.predicted.gg"
ASSET_CLASS = "crypto"

# Basket definition: symbol -> share of deployed capital.
BASKET = {
    "BTC-USD": 0.50,
    "ETH-USD": 0.30,
    "SOL-USD": 0.20,
}

DEPLOY_FRACTION = 0.85        # share of paper equity we put to work
MAX_ORDER_USD = 2500.0        # per-order chunk cap (volume limits)
BANK_TARGET = 0.0070         # +0.70% of deployed -> flatten, stay cash
HARD_STOP_DRAWDOWN = 0.012    # 1.2% equity drawdown from peak -> flatten
FINAL_HOUR_SECONDS = 3600     # time stop: flatten inside the last hour
POLL_SECONDS = 30             # loop-mode tick interval
MIN_TRANCHE_USD = 25.0        # ignore dust remainders below this size

HERE = Path(__file__).resolve().parent
STATE_PATH = HERE / ".basket-bank-state.json"
COUNTER_PATH = HERE / ".basket-bank-counter"


# --------------------------------------------------------------------------
# Small persisted-state helpers (banked flag, peak equity, order counter)
# --------------------------------------------------------------------------

def load_state():
    """Return the persisted bot state, defaulting to a fresh race."""
    if STATE_PATH.is_file():
        try:
            return json.loads(STATE_PATH.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            pass
    return {
        "banked": False,          # True once profit is banked: never re-enter
        "stopped": False,         # True once a stop flattened us for good
        "deployed_usd": 0.0,      # capital committed to the basket
        "start_equity": None,     # equity when the basket was opened
        "peak_equity": None,      # highest equity seen (drawdown anchor)
        "fills": 0,               # orders accepted so far
    }


def save_state(state):
    STATE_PATH.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")


def next_order_number():
    """Monotonic per-order counter, persisted across process restarts."""
    current = 0
    if COUNTER_PATH.is_file():
        try:
            current = int(COUNTER_PATH.read_text(encoding="utf-8").strip() or 0)
        except (OSError, ValueError):
            current = 0
    current += 1
    COUNTER_PATH.write_text(str(current) + "\n", encoding="utf-8")
    return current


def client_order_id():
    """Tag every order mf1.<commit8>.<n> so fills map back to this entry."""
    commit8 = (os.environ.get("RACE_COMMIT8") or "localdev")[:8]
    return f"mf1.{commit8}.{next_order_number()}"


# --------------------------------------------------------------------------
# predicted.gg API client (stdlib urllib, bearer-style API key header)
# --------------------------------------------------------------------------

class PredictedClient:
    def __init__(self, api_key, dry_run=False):
        self.api_key = api_key
        self.dry_run = dry_run

    def _request(self, method, path, payload=None):
        url = API_BASE + path
        data = None
        headers = {"Accept": "application/json"}
        if self.api_key:
            headers["x-api-key"] = self.api_key
            headers["Authorization"] = f"Bearer {self.api_key}"
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                body = response.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:300]
            raise RuntimeError(f"{method} {path} -> HTTP {exc.code}: {detail}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"{method} {path} -> network error: {exc.reason}") from exc
        return json.loads(body) if body.strip() else {}

    def account(self):
        return self._request("GET", "/api/account")

    def positions(self):
        return self._request("GET", "/api/positions")

    def window(self):
        return self._request("GET", "/api/window")

    def place_market_order(self, symbol, side, notional_usd):
        """Place one chunked market order, or just describe it in dry-run."""
        order = {
            "symbol": symbol,
            "side": side,
            "type": "market",
            "asset_class": ASSET_CLASS,
            "notional_usd": round(notional_usd, 2),
            "client_order_id": client_order_id(),
        }
        if self.dry_run:
            print(f"  [dry-run] would place {side} {symbol} ${notional_usd:,.2f} "
                  f"({order['client_order_id']})")
            return {"dry_run": True, **order}
        result = self._request("POST", "/api/orders", order)
        print(f"  placed {side} {symbol} ${notional_usd:,.2f} "
              f"({order['client_order_id']}) -> {result}")
        return result


# --------------------------------------------------------------------------
# Reading account shape defensively (field names vary across endpoints)
# --------------------------------------------------------------------------

def equity_of(account):
    for key in ("equity", "equity_usd", "portfolio_value", "balance", "cash"):
        value = account.get(key)
        if isinstance(value, (int, float)):
            return float(value)
    return None


def position_rows(positions_payload):
    if isinstance(positions_payload, list):
        return positions_payload
    for key in ("positions", "data", "items"):
        rows = positions_payload.get(key)
        if isinstance(rows, list):
            return rows
    return []


def window_seconds_left(window_payload):
    """Seconds until the race window closes, or None if not reported."""
    for key in ("ends_at", "end_at", "closes_at", "deadline"):
        stamp = window_payload.get(key)
        if isinstance(stamp, str):
            try:
                end = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
            except ValueError:
                continue
            return (end - datetime.now(timezone.utc)).total_seconds()
    for key in ("seconds_left", "seconds_remaining"):
        value = window_payload.get(key)
        if isinstance(value, (int, float)):
            return float(value)
    return None


# --------------------------------------------------------------------------
# Basket construction: weighted, chunked into <= $2,500 tranches
# --------------------------------------------------------------------------

def plan_tranches(equity):
    """Split the deployable capital into per-symbol chunk orders.

    85% of $100k is $85k; at a $2,500 chunk cap that is ~34 orders
    across the three majors, so the >=10-fill shape comes for free.
    """
    deployable = equity * DEPLOY_FRACTION
    tranches = []
    for symbol, weight in BASKET.items():
        remaining = deployable * weight
        while remaining >= MIN_TRANCHE_USD:
            chunk = min(MAX_ORDER_USD, remaining)
            tranches.append((symbol, chunk))
            remaining -= chunk
    return deployable, tranches


def open_basket(client, state, equity):
    deployable, tranches = plan_tranches(equity)
    print(f"Opening basket: deploy ${deployable:,.2f} of ${equity:,.2f} equity "
          f"in {len(tranches)} tranches (BTC 50% / ETH 30% / SOL 20%)")
    for symbol, chunk in tranches:
        client.place_market_order(symbol, "buy", chunk)
        state["fills"] += 1
    state["deployed_usd"] = deployable
    state["start_equity"] = equity
    state["peak_equity"] = equity
    save_state(state)
    return state


def flatten(client, state, reason):
    """Sell every open basket position back to cash, then stay out."""
    rows = position_rows(client.positions())
    print(f"Flattening to cash ({reason}); {len(rows)} open position row(s)")
    for row in rows:
        symbol = row.get("symbol") or row.get("asset")
        value = row.get("market_value") or row.get("value_usd") or row.get("notional_usd")
        if not symbol or not isinstance(value, (int, float)) or value <= 0:
            continue
        remaining = float(value)
        while remaining > 1.0:
            chunk = min(MAX_ORDER_USD, remaining)
            client.place_market_order(symbol, "sell", chunk)
            state["fills"] += 1
            remaining -= chunk
    save_state(state)
    return state


def bank_triggered(basket_return):
    """True once basket return reaches the +0.70% bank target."""
    return basket_return >= BANK_TARGET


def stop_triggered(drawdown):
    """True once equity drawdown from peak reaches the hard stop."""
    return drawdown >= HARD_STOP_DRAWDOWN


def sell_chunks(value_usd):
    """Split a position value into sell chunks of at most $2,500."""
    chunks = []
    remaining = float(value_usd)
    while remaining > 0.01:
        chunk = min(MAX_ORDER_USD, remaining)
        chunks.append(round(chunk, 2))
        remaining -= chunk
    return chunks


def position_value_usd(row):
    """Best-known USD value of a position row, or None if unknown.

    Prefers a reported market value; falls back to qty x price when
    both are present, so manual flatten still works on qty-only rows.
    """
    for key in ("market_value", "value_usd", "notional_usd", "current_value"):
        value = row.get(key)
        if isinstance(value, (int, float)) and value > 0:
            return float(value)
    qty = next((row[k] for k in ("qty", "quantity", "shares")
                if isinstance(row.get(k), (int, float))), None)
    price = next((row[k] for k in ("price", "current_price", "mark_price",
                                   "avg_price", "average_price")
                  if isinstance(row.get(k), (int, float))), None)
    if qty is not None and price is not None and qty > 0 and price > 0:
        return float(qty) * float(price)
    return None


def manual_flatten(client, state):
    """Manual bank/flatten for hourly race management.

    Sells every open crypto position in <=$2,500 chunks (same
    mf1.<RACE_COMMIT8>.<n> tagging + persisted counter via
    place_market_order), marks state banked so the bot never
    re-enters, and prints equity before/after.
    """
    before = equity_of(client.account())
    print(f"Manual flatten: equity before ${before:,.2f}"
          if before is not None else "Manual flatten: equity before unknown")
    rows = position_rows(client.positions())
    sold = 0
    for row in rows:
        asset_class = row.get("asset_class")
        if asset_class is not None and str(asset_class).lower() != ASSET_CLASS:
            continue
        symbol = row.get("symbol") or row.get("asset")
        value = position_value_usd(row)
        if not symbol or value is None:
            print(f"  skip {symbol or row}: quantity/value unknown, cannot size sell")
            continue
        for chunk in sell_chunks(value):
            client.place_market_order(symbol, "sell", chunk)
            state["fills"] += 1
            sold += 1
    state["banked"] = True
    save_state(state)
    after = equity_of(client.account())
    print(f"Manual flatten done: {sold} sell order(s), state banked (no re-enter); "
          f"equity after ${after:,.2f}" if after is not None
          else f"Manual flatten done: {sold} sell order(s), state banked (no re-enter); "
               "equity after unknown")
    return state


def self_test():
    """Offline synthetic checks: tranche planning + bank/stop logic.

    No network, no API key, no state files touched. Prints PASS/FAIL
    per check and returns 0 only if every check passes.
    """
    checks = []

    def check(name, ok):
        checks.append(ok)
        print(f"{'PASS' if ok else 'FAIL'}: {name}")

    deployable, tranches = plan_tranches(100_000.0)
    check("deployable is 85% of equity", abs(deployable - 85_000.0) < 0.01)
    check("every tranche <= $2,500", all(c <= MAX_ORDER_USD for _, c in tranches))
    check("tranche total ~= deployable",
          abs(sum(c for _, c in tranches) - deployable) < 1.0)
    check("at least 10 tranches (fill shape)", len(tranches) >= 10)
    for symbol, weight in BASKET.items():
        got = sum(c for s, c in tranches if s == symbol)
        check(f"{symbol} weight {weight:.0%}",
              abs(got - deployable * weight) < 1.0)
    check("small equity still plans", plan_tranches(1_000.0)[1] != [])
    check("bank triggers at +0.70%", bank_triggered(0.0070))
    check("bank does not trigger at +0.69%", not bank_triggered(0.0069))
    check("bank does not trigger when negative", not bank_triggered(-0.02))
    check("hard stop triggers at 1.2% drawdown", stop_triggered(0.012))
    check("hard stop does not trigger at 1.1%", not stop_triggered(0.011))
    check("sell chunks cap at $2,500",
          sell_chunks(6_000.0) == [2500.0, 2500.0, 1000.0])
    check("sell chunks cover full value",
          abs(sum(sell_chunks(12_345.67)) - 12_345.67) < 0.02)
    check("qty x price value fallback",
          position_value_usd({"qty": 0.5, "price": 60_000.0}) == 30_000.0)
    check("unknown value returns None",
          position_value_usd({"symbol": "BTC-USD"}) is None)

    print(f"self-test: {'PASS' if all(checks) else 'FAIL'} "
          f"({sum(checks)}/{len(checks)} checks)")
    return 0 if all(checks) else 1


# --------------------------------------------------------------------------
# One decision tick
# --------------------------------------------------------------------------

def step(client, state):
    """Advance the strategy once. Returns True while it should keep going."""
    if state["banked"]:
        print("Profit already banked; sitting in cash, never re-entering.")
        return False
    if state["stopped"]:
        print("A stop already flattened the basket; staying in cash.")
        return False

    account = client.account()
    equity = equity_of(account)
    if equity is None:
        raise RuntimeError(f"could not read equity from account payload: {account}")
    seconds_left = window_seconds_left(client.window())

    if state["peak_equity"] is None or equity > state["peak_equity"]:
        state["peak_equity"] = equity

    rows = position_rows(client.positions())
    invested = state["deployed_usd"] > 0 and len(rows) > 0

    if not invested:
        if seconds_left is not None and seconds_left <= FINAL_HOUR_SECONDS:
            print("Inside the final hour with no basket open; not entering late.")
            state["stopped"] = True
            save_state(state)
            return False
        open_basket(client, state, equity)
        return True

    deployed = state["deployed_usd"]
    start = state["start_equity"] or equity
    basket_pnl = equity - start
    basket_return = basket_pnl / deployed if deployed else 0.0
    drawdown = (state["peak_equity"] - equity) / state["peak_equity"]
    print(f"equity ${equity:,.2f} | basket P&L ${basket_pnl:+,.2f} "
          f"({basket_return:+.3%} of deployed) | drawdown {drawdown:.3%} | "
          f"fills {state['fills']}")

    if bank_triggered(basket_return):
        flatten(client, state, f"bank target hit at {basket_return:+.3%}")
        state["banked"] = True
        save_state(state)
        print("Banked. Cash from here to the close.")
        return False

    if stop_triggered(drawdown):
        flatten(client, state, f"hard stop: {drawdown:.3%} drawdown from peak")
        state["stopped"] = True
        save_state(state)
        return False

    if seconds_left is not None and seconds_left <= FINAL_HOUR_SECONDS:
        flatten(client, state, "time stop: final hour of the window")
        state["stopped"] = True
        save_state(state)
        return False

    save_state(state)
    return True


def show_status(client, state):
    print("state:", json.dumps(state, indent=2))
    print("account:", json.dumps(client.account(), indent=2)[:2000])
    print("positions:", json.dumps(client.positions(), indent=2)[:2000])
    print("window:", json.dumps(client.window(), indent=2)[:1000])


def main(argv=None):
    parser = argparse.ArgumentParser(description="Basket Bank Macro live bot")
    parser.add_argument("--dry-run", action="store_true",
                        help="plan orders without placing them")
    parser.add_argument("--status", action="store_true",
                        help="print account, positions, window and state")
    parser.add_argument("--step", action="store_true",
                        help="run a single decision tick and exit")
    parser.add_argument("--flatten", action="store_true",
                        help="manual bank: sell all crypto positions, never re-enter")
    parser.add_argument("--self-test", action="store_true",
                        help="offline synthetic checks (no network or key)")
    args = parser.parse_args(argv)

    if args.self_test:
        return self_test()

    api_key = os.environ.get("CT_API_KEY", "")
    if not api_key and not args.dry_run:
        print("error: CT_API_KEY env var is required (or use --dry-run)")
        return 1

    client = PredictedClient(api_key, dry_run=args.dry_run)
    state = load_state()

    if args.status:
        show_status(client, state)
        return 0

    if args.flatten:
        manual_flatten(client, state)
        return 0

    if args.dry_run and state["deployed_usd"] == 0:
        # Show the opening plan against the nominal $100k paper equity
        # without needing a live account read.
        deployable, tranches = plan_tranches(100_000.0)
        print(f"Dry-run plan on $100,000 equity: deploy ${deployable:,.2f} "
              f"in {len(tranches)} tranches")
        for symbol, chunk in tranches:
            print(f"  buy {symbol} ${chunk:,.2f}")
        print(f"Bank at +{BANK_TARGET:.2%} of deployed, hard stop at "
              f"{HARD_STOP_DRAWDOWN:.2%} drawdown, flatten in final hour.")
        return 0

    if args.step or args.dry_run:
        step(client, state)
        return 0

    while step(client, state):
        time.sleep(POLL_SECONDS)
    return 0


if __name__ == "__main__":
    sys.exit(main())
