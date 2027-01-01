#!/usr/bin/env python3
"""Ember Steady Tide: a low-volatility paper-trading bot for predicted.gg.

Strategy (designed for MPPM gamma=10, which heavily penalises variance):
  * Stay mostly in cash. Maximum target exposure is 4% of equity in total:
    2.5% BTC-USD spot + 1.5% ETH-USD spot. No leverage, no perpetuals,
    no funding, no liquidation risk.
  * Trend filter: a symbol is only bought while its hourly close is above
    its 48-hour SMA and the 12-hour SMA is above the 48-hour SMA
    (public Kraken OHLC; predicted.gg serves no quotes).
  * Entries are sliced (at most 0.4% of equity per symbol per run) so the
    book builds gradually instead of in one print.
  * Exits: trend flips down, price falls 4% below average cost, the
    equity circuit breaker trips (equity <= 99,700 or >= 0.35% drawdown
    from the recorded peak -> flatten everything and halt buying), or the
    race deadline approaches (no new buys in the final 24h, flatten in
    the final 12h so the last split is cash).

Every race order carries client_order_id "mf1.<commit8>.<n>" where
<commit8> is supplied via the COMMIT8 environment variable (the first 8
hex chars of the submitted commit) and <n> is a monotonic counter kept
in the state file. The predicted.gg API key comes from the
PREDICTED_API_KEY environment variable and is never written to disk here.

Resilience: idempotent GETs retry up to 3 attempts with backoff when the
venue drops the connection; order POSTs are never auto-retried (a dropped
response may still have filled — the next round reconciles from live
positions). See test_bot.py.

Usage: COMMIT8=abcd1234 PREDICTED_API_KEY=... python3 bot.py [--dry-run]
State/log paths come from BOT_STATE / BOT_LOG (defaults beside this file).
One invocation = one polling round; run it from cron every ~30 minutes.
"""

import http.client
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

API = "https://predicted.gg"
KRAKEN = "https://api.kraken.com/0/public/OHLC"

# symbol -> (kraken pair, kraken result key, target weight of equity)
SYMBOLS = {
    "BTC-USD": ("XBTUSD", "XXBTZUSD", 0.025),
    "ETH-USD": ("ETHUSD", "XETHZUSD", 0.015),
}
SLICE_WEIGHT = 0.004          # max buy per symbol per run, fraction of equity
MIN_GAP_WEIGHT = 0.0015       # ignore gaps smaller than this
STOP_LOSS = 0.04              # exit if price < avg_cost * (1 - STOP_LOSS)
BREAKER_EQUITY = 99700.0      # flatten + halt below this equity
BREAKER_DRAWDOWN = 0.0035     # flatten + halt at this drawdown from peak
NO_BUY_AFTER = "2027-01-03T21:54:00Z"
FLATTEN_AFTER = "2027-01-04T09:54:00Z"
RACE_END = "2027-01-04T21:54:00Z"

STATE_PATH = os.environ.get("BOT_STATE", os.path.join(os.path.dirname(__file__), "bot-state.json"))
LOG_PATH = os.environ.get("BOT_LOG", os.path.join(os.path.dirname(__file__), "bot.log"))


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def log(msg):
    line = f"{now_iso()} {msg}"
    print(line)
    try:
        with open(LOG_PATH, "a") as f:
            f.write(line + "\n")
    except OSError:
        pass


RETRYABLE_GET_ERRORS = (
    http.client.RemoteDisconnected,
    ConnectionResetError,
    ConnectionAbortedError,
    TimeoutError,
    urllib.error.URLError,
)
RETRYABLE_GET_STATUSES = {502, 503, 504}


def http_json(url, api_key=None, payload=None, timeout=30, retries=3):
    """JSON request with bounded retry for idempotent GETs only.

    predicted.gg intermittently drops connections
    (RemoteDisconnected on /v1/account and /v1/positions, seen
    2026-12-31), which used to abort the whole polling round.
    GETs are retried up to `retries` attempts with backoff.
    POSTs (order placement) are NEVER auto-retried: a dropped
    response may still have filled, and re-sending could double
    the order; the next round reconciles from live positions.
    """
    data = json.dumps(payload).encode() if payload is not None else None
    headers = {"User-Agent": "ember-steady-tide/1.1"}
    if data:
        headers["Content-Type"] = "application/json"
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    attempts = retries if data is None else 1
    last_exc = None
    for attempt in range(1, attempts + 1):
        req = urllib.request.Request(url, data=data, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.status, json.loads(resp.read().decode())
        except urllib.error.HTTPError as exc:
            if data is not None or exc.code not in RETRYABLE_GET_STATUSES or attempt == attempts:
                raise
            last_exc = exc
        except RETRYABLE_GET_ERRORS as exc:
            if attempt == attempts:
                raise
            last_exc = exc
        wait = 2 * attempt
        log(f"GET {url.split('?')[0]} attempt {attempt}/{attempts} failed ({last_exc}); retrying in {wait}s")
        time.sleep(wait)


def load_state():
    try:
        with open(STATE_PATH) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"counter": 0, "peak_equity": 0.0, "halted": False, "orders_placed": 0}


def save_state(state):
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f, indent=2)
    os.replace(tmp, STATE_PATH)


def trend_up(pair, result_key):
    """Hourly closes: last > SMA48 and SMA12 > SMA48."""
    _, data = http_json(f"{KRAKEN}?pair={pair}&interval=60")
    rows = data["result"][result_key]
    closes = [float(r[4]) for r in rows]
    if len(closes) < 60:
        return False, closes[-1] if closes else 0.0
    sma12 = sum(closes[-12:]) / 12
    sma48 = sum(closes[-48:]) / 48
    return (closes[-1] > sma48 and sma12 > sma48), closes[-1]


def place_order(api_key, state, commit8, dry_run, **order):
    state["counter"] += 1
    order["client_order_id"] = f"mf1.{commit8}.{state['counter']}"
    order["asset_class"] = "crypto"
    order["type"] = "market"
    order["time_in_force"] = "gtc"
    if dry_run:
        log(f"DRY-RUN would place {order}")
        return None
    try:
        status, resp = http_json(f"{API}/v1/orders", api_key=api_key, payload=order)
    except Exception as exc:  # HTTPError carries the venue's refusal body
        body = ""
        if hasattr(exc, "read"):
            try:
                body = exc.read().decode()[:500]
            except Exception:
                pass
        log(f"ORDER FAILED {order['client_order_id']} {order['side']} {order['symbol']}: {exc} {body}")
        return None
    placed = resp.get("order", {})
    state["orders_placed"] = state.get("orders_placed", 0) + 1
    log(
        f"ORDER {order['client_order_id']} {order['side']} {order['symbol']} "
        f"notional={order.get('notional')} qty={order.get('qty')} -> "
        f"status={placed.get('status')} filled_qty={placed.get('filled_qty')} fees={placed.get('fees')}"
    )
    return placed


def main():
    dry_run = "--dry-run" in sys.argv
    api_key = os.environ.get("PREDICTED_API_KEY", "")
    commit8 = os.environ.get("COMMIT8", "")
    if not api_key:
        log("ERROR PREDICTED_API_KEY not set; aborting")
        return 2
    if len(commit8) != 8:
        log("ERROR COMMIT8 must be the 8-char submitted commit prefix; aborting")
        return 2

    state = load_state()
    now = now_iso()
    if now >= RACE_END:
        log("race window over; nothing to do")
        return 0

    _, account = http_json(f"{API}/v1/account", api_key=api_key)
    equity = float(account["equity"])
    _, pos = http_json(f"{API}/v1/positions", api_key=api_key)
    positions = {p["symbol"]: p for p in pos.get("items", [])}
    state["peak_equity"] = max(state.get("peak_equity", 0.0), equity)
    drawdown = 1.0 - equity / state["peak_equity"] if state["peak_equity"] else 0.0
    log(
        f"round equity={equity:.2f} cash={account['cash']} peak={state['peak_equity']:.2f} "
        f"drawdown={drawdown:.4%} halted={state.get('halted')} orders={state.get('orders_placed', 0)} "
        f"positions={ {s: p.get('market_value') for s, p in positions.items()} }"
    )

    flatten = now >= FLATTEN_AFTER
    breaker = equity <= BREAKER_EQUITY or drawdown >= BREAKER_DRAWDOWN
    if breaker and not state.get("halted"):
        log(f"CIRCUIT BREAKER tripped (equity={equity:.2f} drawdown={drawdown:.4%}); flattening and halting buys")
        state["halted"] = True

    for symbol, (pair, result_key, target_weight) in SYMBOLS.items():
        held = positions.get(symbol)
        held_value = float(held["market_value"]) if held and held.get("market_value") else 0.0
        try:
            up, price = trend_up(pair, result_key)
        except Exception as exc:
            log(f"{symbol} market data failed: {exc}; skipping symbol this round")
            continue
        log(f"{symbol} price={price:.2f} trend_up={up} held_value={held_value:.2f} target={target_weight * equity:.2f}")

        stop_hit = False
        if held and held.get("avg_cost"):
            stop_hit = price < float(held["avg_cost"]) * (1 - STOP_LOSS)

        if held and float(held["qty"]) > 0 and (flatten or state.get("halted") or not up or stop_hit):
            reason = "flatten" if flatten else "breaker" if state.get("halted") else "stop" if stop_hit else "trend-down"
            log(f"{symbol} selling full position ({reason}) qty={held['qty']}")
            place_order(api_key, state, commit8, dry_run,
                        symbol=symbol, side="sell", qty=str(held["qty"]),
                        position_effect="close")
            continue

        if state.get("halted") or flatten or now >= NO_BUY_AFTER or not up:
            continue
        gap = target_weight * equity - held_value
        if gap > MIN_GAP_WEIGHT * equity:
            notional = min(gap, SLICE_WEIGHT * equity)
            place_order(api_key, state, commit8, dry_run,
                        symbol=symbol, side="buy", notional=f"{notional:.2f}",
                        position_effect="open")

    save_state(state)
    return 0


if __name__ == "__main__":
    sys.exit(main())
