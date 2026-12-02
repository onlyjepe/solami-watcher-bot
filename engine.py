#!/usr/bin/env python3
"""
Solana Watcher Bot — paper engine — PURE LOCAL DECIDER. No network, ever.

Data in : candidates.json + prices.json (written by the browser step from
          gmgn.ai / pump.fun page content) and state.json, all in this dir.
Data out: fills appended to trades.jsonl, state.json rewritten, and ONE JSON
          line on stdout:
          {"ok":bool,"strategy":name,"fills":[...],"errors":[...],
           "candidates":n,"passed":n,"positions":n,"equity":x,"cash":x}

Safety: this file intentionally imports no network modules (no requests,
urllib, socket, http). It cannot call any API and cannot sign or send
anything. PAPER ONLY — all money here is fictional.

Rules implemented: see RULES.md (same dir). Only explicitly bad safety
values fail the gates; unknown (null) fields do not auto-fail.
See gate_check.
"""

import json
import os
import sys
import time
from datetime import datetime

BASE = os.path.dirname(os.path.abspath(__file__))
STRATEGY_F = os.path.join(BASE, "strategy.json")
STATE_F = os.path.join(BASE, "state.json")
CAND_F = os.path.join(BASE, "candidates.json")
PRICE_F = os.path.join(BASE, "prices.json")
TRADES_F = os.path.join(BASE, "trades.jsonl")

# ---- strategy constants (RULES.md) ----
START_CAPITAL = 100.0
SIZE_PCT = 0.10  # position size = 10% of current equity
SIZE_USD = 1.0  # legacy fixed size, unused (sizing is SIZE_PCT of equity)
MAX_POS_USD = 75.0  # absolute cap per position, USD
MAX_LOSS_USD = 40.0  # hard exit: a position bleeding past -$40 unrealized is sold in full
MIN_SIZE = 1.0  # legacy minimum size, no longer a gate (kept for state compatibility)
MAX_LIQ_PCT = 0.02         # position <= 2% of pool liquidity
PROBE_USD = 1.0  # probe entry: a NEW position's first fill is exactly $1.00; the full sizing-formula amount is recorded as target_usd and only added later by the add-on rule below
ADD_MIN_VOL_LIQ = 1.0      # add-on volume gate: volume_1h_usd >= 1.0 x liquidity_usd (same value as VOL_WATCH_MIN_VOL_LIQ below — the volume-watch lane's surge bar)
ADD_MIN_TXNS_H1 = 300      # add-on volume gate: txns h1 (buys+sells) >= 300 (same value as VOL_WATCH_MIN_TXNS_H1 below)
ADD_MIN_PRICE_RATIO = 0.80 # add-on price gate: current price >= 0.80 x avg entry price (never average down into a position already at the -20% stop)
MAX_POSITIONS = 5
MAX_BUYS_RUN = 2
MAX_BUYS_DAY = 10
DAILY_HALT_LOSS = 0.20  # daily-loss circuit breaker: halt new buys if day loss >= 20% of day-start equity
FEE_PCT = 0.01             # 1% fee per fill
SLIP_PCT = 0.01            # 1% slippage per fill

# Hard safety gates. Only EXPLICITLY bad values fail; unknown (null)
# fields do not auto-fail (many data sources rarely expose every field,
# and failing closed on every null would starve all candidates).
MAX_TAX = 5.0
MAX_TOP10 = 50.0
MAX_DEV = 10.0
MAX_BUNDLER = 30.0  # bundler-heavy coins are often pre-loaded dumps
MAX_INSIDER = 30.0
MIN_HOLDERS = 100  # sub-100-holder coins are effectively one-wallet rugs
MAX_DOWN_H1 = -20.0        # down more than 20% in 1h -> never buy
MIN_TXN_BUYS_H1 = 20

  # factors
REGIME_SOL_H1_BLOCK = -3.0   # SOL 1h <= -3% blocks new buys (None = block)
ANTI_CHASE_H1 = 300.0       # h1 change > +1000% -> skip, do not chase
EARLY_MAX_H1 = 100.0  # entry window: only buy EARLY (h1 <= +120%); above = too late
MIN_TXNS_H1_TOTAL = 500      # stable volume floor: buys+sells in 1h, only when data present
MAX_PRESSURE = 3.0           # buys/sells above this = one-sided frenzy, not stable volume
MIN_PRESSURE = 1.0  # minimum txns h1 buys/sells ratio required
MIN_LIQUIDITY = 10000.0  # absolute liquidity floor, USD
MIN_LIQ_EARLY = 5000.0  # early-lane floor: coins aged <= 120 min may pass at this lower liquidity so fresh launches are catchable before they trend
EARLY_AGE_MAX_MIN = 120      # early lane window: token age in minutes
MIN_LIQ_MCAP_RATIO = 0.02  # liquidity must be >= 2% of market cap
MAX_DROP_M5 = -10.0  # entry fix : m5 <= -10% = price is actively rolling over RIGHT NOW — never buy into a live dump (m5 was collected but never used in gate_check)
MAX_SPIKE_M5 = 50.0  # entry fix : m5 >= +50% = vertical candle — buying here is buying the exact top
CONFIRM_PASSES = 2  # a mint must pass gate_check in 2 separate engine runs before any buy executes (state["watch"]); kills single-snapshot entries
CONFIRM_MIN_AGE_SEC = 600    # ...and the first pass must be at least 10 min old, so the coin demonstrably survived past its first dump window
WATCH_TTL_SEC = 3 * 3600     # watch entries not re-passed within 3h are pruned

# Volume-watch lane: a young token whose 1h transaction volume is
# exploding while its price has NOT run yet is admitted to the watch
# (n=0) even though it does not pass the buy gates yet, so the watch
# re-read tracks it every run and the normal two-pass confirmation can
# complete while h1 is still inside the entry window — instead of the
# coin first surfacing on a trending list after it already flew.
# Admission changes NOTHING about the buy gates: a buy still needs
# CONFIRM_PASSES real gate passes and CONFIRM_MIN_AGE_SEC measured from
# the FIRST GATE PASS (pass_first), never from admission.
VOL_WATCH_MAX_AGE_MIN = 120   # same early window as the early lane
VOL_WATCH_MIN_TXNS_H1 = 300   # buys+sells in 1h = the volume-surge signal
VOL_WATCH_MIN_VOL_LIQ = 1.0   # when volume_1h_usd is collected, vol >= 1x liquidity also qualifies
VOL_WATCH_MIN_LIQ = 5000.0    # a real pool must exist, but it may still sit below the buy floors — that is the point of the lane
VOL_WATCH_MIN_HOLDERS = 25    # some distribution has started; the buy gate still demands MIN_HOLDERS
BE_ARM = 0.30                # peak net PnL >= +30% arms breakeven stop
FAST_FAIL_AGE_MIN = 60
FAST_FAIL_DROP = 0.88  # price <= 88% of entry within 60 min -> fast fail exit
FAST_FAIL_RATIO = 0.8        # or txns h1 ratio < 0.8 within 60 min
TP_PARTIAL_AT = 1.0          # first touch of +100% net -> sell 50%
TP_PARTIAL_FRAC = 0.50
TP_EARLY_AT = 0.30  # early take-profit: sell TP_EARLY_FRAC at +30% net
TP_EARLY_FRAC = 0.40

# exits
TP_NET = 3.0                 # +300% net -> full sell
SL_TRIGGER_RATIO = 0.80  # HARD STOP-LOSS -20% per entry: current price <= 0.80 x avg entry price -> full sell SL, checked every run for every position BEFORE any TP-type exit
PL_ARM = 1.0                 # profit lock arms at peak >= +100%
PL_RETRACE = 0.50            # exit when PnL <= 50% of peak
TIME_EXIT_H = 24             # hard time exit
TIME_EXIT_UNARMED_H = 12     # time exit if profit lock never armed
DEAD_FAILS = 1  # SL/FAST_FAIL count at which a mint is marked dead and never re-bought


# ---- strategy overrides (strategy.json) ----
# If strategy.json exists next to this file, the tunable constants above
# can be overridden BY NAME. Only whitelisted tunables (exactly the
# SETTINGS.md table) are accepted; unknown keys and non-numeric values
# are ignored with a warning on STDERR (stdout stays exactly one JSON
# line). No strategy.json = the neutral defaults above, unchanged.
# Ready-made presets live in strategies/ — see AGENT.md for how an
# operator agent applies or switches them (owner's instruction only).
STRATEGY_TUNABLES = (
    "START_CAPITAL", "SIZE_PCT", "MAX_POS_USD", "MAX_LOSS_USD",
    "MAX_LIQ_PCT", "MAX_POSITIONS", "MAX_BUYS_RUN", "MAX_BUYS_DAY",
    "DAILY_HALT_LOSS", "FEE_PCT", "SLIP_PCT",
    "PROBE_USD", "ADD_MIN_VOL_LIQ", "ADD_MIN_TXNS_H1",
    "ADD_MIN_PRICE_RATIO",
    "MIN_LIQUIDITY", "MIN_LIQ_EARLY", "EARLY_AGE_MAX_MIN",
    "MIN_LIQ_MCAP_RATIO", "MIN_HOLDERS", "MAX_TOP10", "MAX_DEV",
    "MAX_BUNDLER", "MAX_INSIDER", "MAX_TAX", "MIN_PRESSURE",
    "MAX_PRESSURE", "MIN_TXNS_H1_TOTAL", "MIN_TXN_BUYS_H1",
    "ANTI_CHASE_H1", "EARLY_MAX_H1", "MAX_DOWN_H1", "MAX_DROP_M5",
    "MAX_SPIKE_M5", "REGIME_SOL_H1_BLOCK",
    "CONFIRM_PASSES", "CONFIRM_MIN_AGE_SEC", "WATCH_TTL_SEC", "DEAD_FAILS",
    "VOL_WATCH_MAX_AGE_MIN", "VOL_WATCH_MIN_TXNS_H1",
    "VOL_WATCH_MIN_VOL_LIQ", "VOL_WATCH_MIN_LIQ", "VOL_WATCH_MIN_HOLDERS",
    "SL_TRIGGER_RATIO", "FAST_FAIL_AGE_MIN", "FAST_FAIL_DROP",
    "FAST_FAIL_RATIO", "BE_ARM", "TP_EARLY_AT", "TP_EARLY_FRAC",
    "TP_PARTIAL_AT", "TP_PARTIAL_FRAC", "TP_NET", "PL_ARM", "PL_RETRACE",
    "TIME_EXIT_H", "TIME_EXIT_UNARMED_H",
)

ACTIVE_STRATEGY = "default"


def _apply_strategy_overrides():
    global ACTIVE_STRATEGY
    try:
        with open(STRATEGY_F) as f:
            strat = json.load(f)
    except FileNotFoundError:
        return
    except Exception as e:
        print("strategy.json: unreadable (%s) - using defaults" % e,
              file=sys.stderr)
        return
    if not isinstance(strat, dict):
        print("strategy.json: not a JSON object - using defaults",
              file=sys.stderr)
        return
    name = strat.get("name")
    if isinstance(name, str) and name.strip():
        ACTIVE_STRATEGY = name.strip()
    for key, value in strat.items():
        if key in ("name", "description"):
            continue
        if key not in STRATEGY_TUNABLES:
            print("strategy.json: unknown key %r ignored" % key,
                  file=sys.stderr)
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            print("strategy.json: key %r is not a number - ignored" % key,
                  file=sys.stderr)
            continue
        globals()[key] = value


_apply_strategy_overrides()


def load_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except FileNotFoundError:
        return default
    except Exception:
        return default


def day_key(ts):
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d")


def sell_proceeds(tokens, price):
    """Net cash received for selling `tokens` at `price` (after slip + fee)."""
    gross = tokens * price * (1.0 - SLIP_PCT)
    fee = gross * FEE_PCT
    return gross - fee, fee


def net_pnl(pos, price):
    """(pnl_usd, pnl_pct) if the whole position were sold at `price` now."""
    proceeds, _ = sell_proceeds(pos["tokens"], price)
    pnl = proceeds - pos["cost_usd"]
    pct = (proceeds / pos["cost_usd"] - 1.0) if pos["cost_usd"] > 0 else 0.0
    return pnl, pct


def price_of(prices, mint):
    """Current price for a mint from prices.json. Two entry shapes are
    supported: a plain number (price only), or an object
    {"price": n, "volume_1h_usd": ..., "txns_h1": ..., "liquidity_usd": ...}
    written by the collection step for open positions (the extra fields
    feed the probe add-on rule). Returns None when no usable price."""
    v = prices.get(mint)
    if isinstance(v, dict):
        p = v.get("price")
        return p if isinstance(p, (int, float)) else None
    return v if isinstance(v, (int, float)) else None


def market_of(prices, mint):
    """The per-position market dict from prices.json ({} when the entry
    is a plain price number or absent — add-on data is then unavailable
    and the add-on stays blocked, fail-closed)."""
    v = prices.get(mint)
    return v if isinstance(v, dict) else {}


def equity_of(state, prices):
    total = state["cash"]
    for pos in state["positions"]:
        p = price_of(prices, pos["mint"])
        if not isinstance(p, (int, float)) or p <= 0:
            p = pos.get("last_price") or pos["entry_price"]
        total += pos["tokens"] * p
    return total


def gate_check(c):
    """Return None if the candidate passes every hard gate + factor gate,
    else a short skip reason. Only
    explicitly BAD values fail; unknown (null) fields are skipped, not
    failed — the browser scrape rarely exposes freeze/honeypot at all,
    and fail-closed on nulls starved the engine to 0 candidates."""
    if not c.get("mint") or not c.get("symbol"):
        return "missing_identity"
    price = c.get("price_usd")
    if not isinstance(price, (int, float)) or price <= 0:
        return "no_price"
    # --- hard safety gates (fail only on explicitly bad values) ---
    if c.get("mint_revoked") is False:
        return "mint_not_revoked"
    if c.get("freeze_revoked") is False:
        return "freeze_not_revoked"
    if c.get("is_honeypot") is True:
        return "honeypot_flagged"
    tax = c.get("tax_pct")
    if isinstance(tax, (int, float)) and tax > MAX_TAX:
        return "tax"
    for field, limit, name in (
        ("top10_pct", MAX_TOP10, "top10"),
        ("dev_pct", MAX_DEV, "dev"),
        ("bundler_pct", MAX_BUNDLER, "bundler"),
        ("insider_pct", MAX_INSIDER, "insider"),
    ):
        v = c.get(field)
        if isinstance(v, (int, float)) and v > limit:
            return name
    holders = c.get("holders")
    if isinstance(holders, (int, float)) and holders < MIN_HOLDERS:
        return "holders"
    # --- momentum gates ---
    h1 = c.get("price_change_h1_pct")
    if not isinstance(h1, (int, float)):
        return "no_h1_change"
    if h1 < MAX_DOWN_H1:
        return "down_too_much_h1"
    if h1 > ANTI_CHASE_H1:  # factor 2: anti-chase hard ceiling
        return "anti_chase"
    if h1 > EARLY_MAX_H1:  # already ran — catch it early or not at all
        return "too_late"
    m5 = c.get("price_change_m5_pct")
    if isinstance(m5, (int, float)):
        if m5 <= MAX_DROP_M5:  # actively dumping in the last 5 minutes
            return "rolling_over"
        if m5 >= MAX_SPIKE_M5:  # vertical candle — this is the top, not an entry
            return "vertical_spike"
    # --- liquidity floor (factor 4) ---
    liq = c.get("liquidity_usd")
    if not isinstance(liq, (int, float)):
        liq = 0.0
    age = c.get("age_min")
    liq_floor = MIN_LIQ_EARLY if isinstance(age, (int, float)) and age <= EARLY_AGE_MAX_MIN else MIN_LIQUIDITY
    if liq < liq_floor:
        return "liquidity_floor"
    mcap = c.get("mcap_usd")
    if isinstance(mcap, (int, float)) and mcap > 0 and liq < MIN_LIQ_MCAP_RATIO * mcap:
        return "liquidity_vs_mcap"
    # --- buy/sell pressure (factor 3): only when both fields exist ---
    buys, sells = c.get("txns_h1_buys"), c.get("txns_h1_sells")
    if isinstance(buys, (int, float)) and isinstance(sells, (int, float)):
        if sells > 0 and buys / sells < MIN_PRESSURE:
            return "pressure"
        if sells == 0 and buys <= 0:
            return "pressure"
        # stable volume : enough two-sided traffic,
        # not a thin market and not a one-sided frenzy spike
        if buys + sells < MIN_TXNS_H1_TOTAL:
            return "thin_volume"
        if sells > 0 and buys / sells > MAX_PRESSURE:
            return "volume_unstable"
    # --- at least one real buy signal ---
    if isinstance(buys, (int, float)) and buys >= MIN_TXN_BUYS_H1:
        return None
    # aggressive fallback: when the buys field is unknown (pump.fun board
    # rows carry no transaction counts), a positive 1h move counts as the
    # signal
    if not isinstance(buys, (int, float)) and h1 > 0:
        return None
    return "no_buy_signal"


def volume_watch_signal(c):
    """True when a candidate shows the pre-move volume pattern: young,
    heavily traded, price not yet run, and no explicitly bad safety
    value. Used ONLY for watch admission — never as a buy signal; the
    buy still goes through gate_check + two-pass confirmation."""
    if not c.get("mint") or not c.get("symbol"):
        return False
    price = c.get("price_usd")
    if not isinstance(price, (int, float)) or price <= 0:
        return False
    # explicitly bad safety values keep a coin out of the watch entirely
    if c.get("mint_revoked") is False or c.get("freeze_revoked") is False:
        return False
    if c.get("is_honeypot") is True:
        return False
    tax = c.get("tax_pct")
    if isinstance(tax, (int, float)) and tax > MAX_TAX:
        return False
    for field, limit in (("bundler_pct", MAX_BUNDLER), ("dev_pct", MAX_DEV),
                         ("top10_pct", MAX_TOP10),
                         ("insider_pct", MAX_INSIDER)):
        v = c.get(field)
        if isinstance(v, (int, float)) and v > limit:
            return False
    age = c.get("age_min")
    if not isinstance(age, (int, float)) or age > VOL_WATCH_MAX_AGE_MIN:
        return False
    h1 = c.get("price_change_h1_pct")
    if not isinstance(h1, (int, float)):
        return False
    if h1 < MAX_DOWN_H1 or h1 > EARLY_MAX_H1:
        return False  # already dumped, or already flew (an already-flew case lands here)
    m5 = c.get("price_change_m5_pct")
    if isinstance(m5, (int, float)) and m5 <= MAX_DROP_M5:
        return False  # actively rolling over right now
    liq = c.get("liquidity_usd")
    if not isinstance(liq, (int, float)) or liq < VOL_WATCH_MIN_LIQ:
        return False
    holders = c.get("holders")
    if isinstance(holders, (int, float)) and holders < VOL_WATCH_MIN_HOLDERS:
        return False
    # the volume signal itself: 1h transaction count, or USD volume
    # relative to liquidity when the collection provides it
    buys, sells = c.get("txns_h1_buys"), c.get("txns_h1_sells")
    if isinstance(buys, (int, float)) and isinstance(sells, (int, float)):
        if buys + sells >= VOL_WATCH_MIN_TXNS_H1 and buys > 0:
            if sells == 0 or buys / sells >= MIN_PRESSURE:
                return True
    vol = c.get("volume_1h_usd")
    if isinstance(vol, (int, float)) and liq > 0 and vol >= VOL_WATCH_MIN_VOL_LIQ * liq:
        return True
    return False


def main():
    fills = []
    errors = []
    now = time.time()

    state = load_json(STATE_F, None)
    if state is None:
        state = {
            "cash": START_CAPITAL, "equity": START_CAPITAL, "positions": [],
            "closed_trades": 0, "day_start_equity": START_CAPITAL,
            "day_key": day_key(now), "buys_today": 0, "dead_mints": {},
            "day_halt_latched": False, "watch": {},
            "started_at": datetime.fromtimestamp(now).astimezone().isoformat(),
        }
        errors.append("state.json missing/corrupt - reinitialised")

    candidates = load_json(CAND_F, None)
    if candidates is None:
        errors.append("candidates.json missing/corrupt - treated as empty")
        candidates = []
    prices = load_json(PRICE_F, None)
    if prices is None:
        errors.append("prices.json missing/corrupt - treated as empty")
        prices = {}

    cand_by_mint = {c.get("mint"): c for c in candidates if isinstance(c, dict) and c.get("mint")}
    sol_h1 = prices.get("sol_h1_pct")

    # ---- day rollover ----
    if state.get("day_key") != day_key(now):
        state["day_start_equity"] = equity_of(state, prices)
        state["buys_today"] = 0
        state["day_key"] = day_key(now)
        state["day_halt_latched"] = False

    equity_start = equity_of(state, prices)
    day_loss_frac = 0.0
    if state.get("day_start_equity", 0) > 0:
        day_loss_frac = (state["day_start_equity"] - equity_start) / state["day_start_equity"]
    # Latch: once the daily halt trips, it stays tripped for the rest of the
  # day even if equity recovers above the threshold (: equity
    # fell -23.1% then recovered to -19.2%, which silently re-armed buys).
    if day_loss_frac >= DAILY_HALT_LOSS:
        state["day_halt_latched"] = True
    halted = bool(state.get("day_halt_latched")) or day_loss_frac >= DAILY_HALT_LOSS

    # refresh last_price for open positions
    for pos in state["positions"]:
        p = price_of(prices, pos["mint"])
        if isinstance(p, (int, float)) and p > 0:
            pos["last_price"] = p

    # ================= EXITS =================
    survivors = []
    for pos in state["positions"]:
        price = price_of(prices, pos["mint"])
        if not isinstance(price, (int, float)) or price <= 0:
            errors.append("PRICE_MISS %s - exit not evaluated" % pos.get("symbol"))
            survivors.append(pos)
            continue

        pnl_usd, pnl_pct = net_pnl(pos, price)
        if pnl_pct > pos.get("peak_pnl_pct", 0.0):
            pos["peak_pnl_pct"] = pnl_pct
        if pnl_pct >= BE_ARM:
            pos["be_armed"] = True
        age_min = (now - pos["opened_at"]) / 60.0
        age_h = age_min / 60.0
        recheck = cand_by_mint.get(pos["mint"], {})

        def full_sell(reason):
            proceeds, fee = sell_proceeds(pos["tokens"], price)
            state["cash"] += proceeds
            state["closed_trades"] += 1
            fills.append({
                "ts": now, "side": "SELL", "symbol": pos["symbol"],
                "mint": pos["mint"], "source": pos.get("source"),
                "price": price, "size_usd": round(proceeds, 4),
                "fee_usd": round(fee, 4), "pnl_usd": round(proceeds - pos["cost_usd"], 4),
                "pnl_pct": round(net_pnl(pos, price)[1], 4), "reason": reason,
            })
            if reason in ("SL", "FAST_FAIL"):
                dm = state.setdefault("dead_mints", {})
                dm[pos["mint"]] = dm.get(pos["mint"], 0) + 1

        # 1. emergency: safety turned red on recheck (only if data present)
        if recheck.get("is_honeypot") is True or recheck.get("mint_revoked") is False:
            full_sell("EMERGENCY")
            continue
        # 1b. HARD STOP-LOSS -20% per entry (:21
  # local time): price at or below 80% of the (volume-weighted) average
        # entry price exits in full, every run, probe or not, BEFORE any
        # TP-type exit. entry_price is the avg entry, so a completed
        # add-on moves the stop to the blended entry.
        if price <= SL_TRIGGER_RATIO * pos["entry_price"]:
            full_sell("SL")
            continue
        # 2. take profit +300% net
        if pnl_pct >= TP_NET:
            full_sell("TP")
            continue
  # 3a. early TP ( alert-stats ladder): first touch of +30% -> sell 40%
        if not pos.get("tp_early_done") and pnl_pct >= TP_EARLY_AT:
            early_tokens = pos["tokens"] * TP_EARLY_FRAC
            proceeds, fee = sell_proceeds(early_tokens, price)
            basis_early = pos["cost_usd"] * TP_EARLY_FRAC
            state["cash"] += proceeds
            fills.append({
                "ts": now, "side": "SELL", "symbol": pos["symbol"],
                "mint": pos["mint"], "source": pos.get("source"),
                "price": price, "size_usd": round(proceeds, 4),
                "fee_usd": round(fee, 4), "pnl_usd": round(proceeds - basis_early, 4),
                "pnl_pct": round(pnl_pct, 4), "reason": "TP_EARLY",
            })
            pos["tokens"] -= early_tokens
            pos["cost_usd"] -= basis_early
            pos["tp_early_done"] = True
            pnl_usd, pnl_pct = net_pnl(pos, price)
        # 3. partial TP (factor 7): first touch of +100% -> sell 50%
        if not pos.get("tp_partial_done") and pnl_pct >= TP_PARTIAL_AT:
            half_tokens = pos["tokens"] * TP_PARTIAL_FRAC
            proceeds, fee = sell_proceeds(half_tokens, price)
            basis_half = pos["cost_usd"] * TP_PARTIAL_FRAC
            state["cash"] += proceeds
            fills.append({
                "ts": now, "side": "SELL", "symbol": pos["symbol"],
                "mint": pos["mint"], "source": pos.get("source"),
                "price": price, "size_usd": round(proceeds, 4),
                "fee_usd": round(fee, 4), "pnl_usd": round(proceeds - basis_half, 4),
                "pnl_pct": round(pnl_pct, 4), "reason": "TP_PARTIAL",
            })
            pos["tokens"] -= half_tokens
            pos["cost_usd"] -= basis_half
            pos["tp_partial_done"] = True
            pnl_usd, pnl_pct = net_pnl(pos, price)
  # 3b. hard dollar loss cap (risk guard ): no single position bleeds past -$40
        if pnl_usd <= -MAX_LOSS_USD:
            full_sell("MAX_LOSS")
            continue
        # 4. breakeven stop (factor 5)
        if pos.get("be_armed") and pnl_pct <= 0.0:
            full_sell("BE")
            continue
        # 5. fast-fail (factor 6), before SL
        if age_min <= FAST_FAIL_AGE_MIN:
            ff = price <= FAST_FAIL_DROP * pos["entry_price"]
            if not ff:
                rb, rs = recheck.get("txns_h1_buys"), recheck.get("txns_h1_sells")
                if isinstance(rb, (int, float)) and isinstance(rs, (int, float)) and rs > 0:
                    ff = (rb / rs) < FAST_FAIL_RATIO
            if ff:
                full_sell("FAST_FAIL")
                continue
        # 6. (the old net -35% stop-loss lived here — replaced by the
        # hard -20% price stop at step 1b above, )
        # 7. profit lock: peak >= +100%, retrace to <= 50% of peak
        peak = pos.get("peak_pnl_pct", 0.0)
        if peak >= PL_ARM and pnl_pct <= PL_RETRACE * peak:
            full_sell("PROFIT_LOCK")
            continue
        # 8. time exits
        if age_h >= TIME_EXIT_H or (age_h >= TIME_EXIT_UNARMED_H and peak < PL_ARM):
            full_sell("TIME_EXIT")
            continue

        survivors.append(pos)
    state["positions"] = survivors

    # ================= ADD-ONS (probe completion) =================
    # A probe position is topped up to
    # its target_usd ONLY when the volume is demonstrably there. Decided
    # per run from the position's FRESH market fields in prices.json
    # (volume_1h_usd, txns_h1, liquidity_usd — written by the collection
    # step for open positions). Fail-closed: any field missing -> no
    # add-on this run. Runs after exits, so a position that just hit the
    # -20% stop is already gone; the price condition below additionally
    # refuses to average into a position at/past the stop. One add-on
    # per position, ever (probe flips to False once it fires).
    for pos in state["positions"]:
        if not pos.get("probe"):
            continue
        price = price_of(prices, pos["mint"])
        if not isinstance(price, (int, float)) or price <= 0:
            continue
        mkt = market_of(prices, pos["mint"])
        vol = mkt.get("volume_1h_usd")
        liq_now = mkt.get("liquidity_usd")
        txns = mkt.get("txns_h1")
        if not isinstance(txns, (int, float)):
            tb, ts_ = mkt.get("txns_h1_buys"), mkt.get("txns_h1_sells")
            if isinstance(tb, (int, float)) and isinstance(ts_, (int, float)):
                txns = tb + ts_
        if not isinstance(vol, (int, float)) \
                or not isinstance(liq_now, (int, float)) \
                or not isinstance(txns, (int, float)):
            continue  # no fresh volume data -> no add-on (fail-closed)
        if vol < ADD_MIN_VOL_LIQ * liq_now or txns < ADD_MIN_TXNS_H1:
            continue  # volume not proven yet — probe stays at $1
        if price < ADD_MIN_PRICE_RATIO * pos["entry_price"]:
            continue  # never add into a position already down at the stop zone
        invested = pos.get("invested_usd", pos["cost_usd"])
        remainder = pos.get("target_usd", invested) - invested
        if remainder <= 0:
            pos["probe"] = False  # target already met — nothing to add, ever
            continue
        add = min(remainder, state["cash"])
        if add <= 0:
            continue  # no cash this run — probe stays open for the next run
        fee = add * FEE_PCT
        eff_price = price * (1.0 + SLIP_PCT)
        add_tokens = (add - fee) / eff_price
        new_tokens = pos["tokens"] + add_tokens
        # volume-weighted average entry across probe + add-on
        pos["entry_price"] = (pos["tokens"] * pos["entry_price"]
                              + add_tokens * price) / new_tokens
        pos["tokens"] = new_tokens
        pos["cost_usd"] += add
        pos["invested_usd"] = invested + add
        pos["probe"] = False  # the one add-on has now fired
        pos["last_price"] = price
        state["cash"] -= add
        fills.append({
            "ts": now, "side": "BUY", "symbol": pos["symbol"],
            "mint": pos["mint"], "source": pos.get("source"),
            "price": price, "size_usd": round(add, 4),
            "fee_usd": round(fee, 4), "reason": "ADD",
        })

    # ================= BUYS =================
    # factor 1: regime filter — missing sol_h1 also blocks (fail-closed)
    regime_ok = isinstance(sol_h1, (int, float)) and sol_h1 > REGIME_SOL_H1_BLOCK
    passed = 0
    vol_admitted = 0
    buys_this_run = 0
    held = {p["mint"] for p in state["positions"]}
    dead = state.get("dead_mints", {})

    if regime_ok and not halted:
        equity_now = equity_of(state, prices)
        # buy priority: earliest momentum first (lowest h1 first) — the
        # run's buy slots go to coins caught at the start of the move
        ordered = sorted(
            (c for c in candidates if isinstance(c, dict)),
            key=lambda c: c.get("price_change_h1_pct")
            if isinstance(c.get("price_change_h1_pct"), (int, float)) else 1e18,
        )
  # two-run confirmation watch (entry fix ): prune stale
        # entries, then every gate-passing mint is recorded; a buy executes
        # only on a later run once the mint has CONFIRM_PASSES passes and
        # its first pass is >= CONFIRM_MIN_AGE_SEC old
        watch = state.setdefault("watch", {})
        for m in [m for m, w in list(watch.items())
                  if not isinstance(w, dict)
                  or now - w.get("last", 0) > WATCH_TTL_SEC]:
            del watch[m]
        for c in ordered:
            if not isinstance(c, dict):
                continue
            if gate_check(c) is not None:
                # volume-watch lane: not buyable yet, but showing the
                # pre-move volume pattern -> admit/track it in the watch
                # (n stays 0 until a REAL gate pass) so the re-read
                # follows it every run and confirmation can complete
                # while the price is still inside the entry window
                mint0 = c.get("mint")
                if mint0 and mint0 not in held \
                        and dead.get(mint0, 0) < DEAD_FAILS \
                        and volume_watch_signal(c):
                    w0 = watch.get(mint0)
                    if isinstance(w0, dict):
                        w0["last"] = now  # still surging — keep it alive
                        w0["vol"] = True
                    else:
                        watch[mint0] = {"first": now, "last": now,
                                        "n": 0, "vol": True}
                        vol_admitted += 1
                continue
            passed += 1
            mint = c["mint"]
            w = watch.get(mint)
            if isinstance(w, dict):
                w["n"] = w.get("n", 0) + 1
                w["last"] = now
                if "pass_first" not in w:
                    w["pass_first"] = now
            else:
                w = {"first": now, "last": now, "n": 1, "pass_first": now}
                watch[mint] = w
            if buys_this_run >= MAX_BUYS_RUN:
                continue
            if state.get("buys_today", 0) >= MAX_BUYS_DAY:
                continue
            if len(state["positions"]) >= MAX_POSITIONS:
                continue
            if mint in held or dead.get(mint, 0) >= DEAD_FAILS:
                continue
            if w["n"] < CONFIRM_PASSES or (now - w.get("pass_first", w["first"])) < CONFIRM_MIN_AGE_SEC:
                continue  # passed the gates, not yet confirmed — no buy yet (age measured from the first GATE PASS, so volume-watch admission time never shortens the confirmation window)
            price = c["price_usd"]
            liq = c.get("liquidity_usd") or 0.0
            target = min(SIZE_PCT * equity_now, MAX_POS_USD, MAX_LIQ_PCT * liq, state["cash"])
            if target <= 0:
                continue  # sanity only
            # PROBE ENTRY : the first
            # fill is exactly $1.00; the sizing-formula amount above is
            # kept as target_usd and only added later if the volume
            # proves out (add-on phase). When the formula size is <= $1
            # the position is simply complete at entry (probe False).
            is_probe = target > PROBE_USD
            size = PROBE_USD if is_probe else target
            fee = size * FEE_PCT
            eff_price = price * (1.0 + SLIP_PCT)
            tokens = (size - fee) / eff_price
            state["cash"] -= size
            state["positions"].append({
                "mint": mint, "symbol": c["symbol"], "source": c.get("source"),
                "entry_price": price, "tokens": tokens, "cost_usd": size,
                "opened_at": now, "peak_pnl_pct": 0.0,
                "be_armed": False, "tp_partial_done": False, "last_price": price,
                "probe": is_probe, "target_usd": target, "invested_usd": size,
            })
            held.add(mint)
            watch.pop(mint, None)
            buys_this_run += 1
            state["buys_today"] = state.get("buys_today", 0) + 1
            fill = {
                "ts": now, "side": "BUY", "symbol": c["symbol"], "mint": mint,
                "source": c.get("source"), "price": price,
                "size_usd": round(size, 4), "fee_usd": round(fee, 4),
                "reason": "ENTRY",
            }
            if is_probe:
                fill["probe"] = True
                fill["target_usd"] = round(target, 4)
            fills.append(fill)
    else:
        # still count gate-passing candidates for reporting when only the
        # regime/halt blocks execution
        for c in candidates:
            if isinstance(c, dict) and gate_check(c) is None:
                passed += 1

    # ================= PERSIST + REPORT =================
    state["equity"] = round(equity_of(state, prices), 2)
    cash_out = round(state["cash"], 2)  # display only; state keeps precision

    with open(TRADES_F, "a") as f:
        for fill in fills:
            f.write(json.dumps(fill) + "\n")
    with open(STATE_F, "w") as f:
        json.dump(state, f, indent=2)

  # ---- PnL card hook ----
    # AFTER persist, so a card failure can never affect the run: when a
    # position fully closes this run, ask pnl_card.py to render the
    # standard summary card (pnl-card.png) from the current state and
    # trades. Runs as a subprocess with captured output + timeout;
    # every failure is swallowed on purpose.
    try:
        import subprocess
        closed_mints = []
        for fill in fills:
            if fill.get("side") == "SELL" and fill.get("reason") in (
                    "TP", "SL", "BE", "FAST_FAIL", "EMERGENCY",
                    "PROFIT_LOCK", "TIME_EXIT"):
                if fill.get("mint") not in closed_mints:
                    closed_mints.append(fill.get("mint"))
        for mint in closed_mints:
            try:
                subprocess.run(
                    [sys.executable,
                     os.path.join(BASE, "pnl_card.py"),
                     "--closed", mint],
                    capture_output=True, timeout=30)
            except Exception:
                pass
    except Exception:
        pass

    print(json.dumps({
        "ok": True,
        "strategy": ACTIVE_STRATEGY,
        "fills": fills,
        "errors": errors,
        "candidates": len(candidates),
        "passed": passed,
        "vol_watch_new": vol_admitted,
        "vol_watch_active": sum(1 for w in state.get("watch", {}).values()
                                if isinstance(w, dict) and w.get("vol")),
        "positions": len(state["positions"]),
        "equity": state["equity"],
        "cash": cash_out,
    }))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # never crash without the contract line
        print(json.dumps({
            "ok": False, "strategy": ACTIVE_STRATEGY,
            "fills": [], "errors": ["engine_exception: %s" % e],
            "candidates": 0, "passed": 0, "positions": 0,
            "equity": 0, "cash": 0,
        }))
        sys.exit(0)
