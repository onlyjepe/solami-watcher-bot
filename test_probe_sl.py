#!/usr/bin/env python3
"""Probe-entry / add-on / hard-SL tests .
Runs engine.main() against temp state/candidates/prices files with a
patched clock. Real state untouched.

Covers:
- a confirmed NEW buy fills exactly $1.00 (probe) with target_usd recorded
- the add-on fires only when ALL THREE volume conditions pass
  (volume_1h_usd >= 1.0 x liquidity, txns_h1 >= 300, price >= 0.80 x entry)
- the add-on is blocked when the volume fields are missing (fail-closed)
- the hard stop-loss exits in full at -20% (price <= 0.80 x avg entry)
- the hard stop-loss does NOT fire at -19% (price = 0.81 x entry)
"""
import contextlib
import io
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import engine

TMP = tempfile.mkdtemp(prefix="probe-sl-test-")
engine.STATE_F = os.path.join(TMP, "state.json")
engine.CAND_F = os.path.join(TMP, "candidates.json")
engine.PRICE_F = os.path.join(TMP, "prices.json")
engine.TRADES_F = os.path.join(TMP, "trades.jsonl")

T = [1_700_000_000.0]
engine.time.time = lambda: T[0]

MINT = "PROBEmint"
ENTRY = 1e-5

CAND = {
    "mint": MINT, "symbol": "PROBE", "price_usd": ENTRY,
    "mint_revoked": True, "freeze_revoked": True, "is_honeypot": False,
    "tax_pct": 1.0, "top10_pct": 20.0, "dev_pct": 2.0, "bundler_pct": 5.0,
    "insider_pct": 1.0,
    "source": "gmgn_new", "holders": 500, "liquidity_usd": 20000,
    "mcap_usd": 100000, "price_change_h1_pct": 45.0,
    "price_change_m5_pct": 5.0, "age_min": 35,
    "txns_h1_buys": 600, "txns_h1_sells": 500,
}


def write_state(positions=None, cash=100.0, buys_today=0):
    with open(engine.STATE_F, "w") as f:
        json.dump({
            "cash": cash, "equity": cash, "positions": positions or [],
            "closed_trades": 0, "day_start_equity": 100.0,
            "day_key": engine.day_key(T[0]), "buys_today": buys_today,
            "dead_mints": {}, "day_halt_latched": False, "watch": {},
            "started_at": "test",
        }, f)


def write_prices(obj):
    with open(engine.PRICE_F, "w") as f:
        json.dump(obj, f)


def run(cands):
    with open(engine.CAND_F, "w") as f:
        json.dump(cands, f)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        engine.main()
    out = json.loads(buf.getvalue().strip().splitlines()[-1])
    with open(engine.STATE_F) as f:
        state = json.load(f)
    return out, state


def probe_position():
    tokens = (1.0 - 0.01) / (ENTRY * 1.01)  # $1 probe fill, engine math
    return {"mint": MINT, "symbol": "PROBE", "source": "gmgn",
            "entry_price": ENTRY, "tokens": tokens, "cost_usd": 1.0,
            "opened_at": T[0] - 900, "peak_pnl_pct": 0.0,
            "be_armed": False, "tp_partial_done": False,
            "last_price": ENTRY, "probe": True,
            "target_usd": 10.0, "invested_usd": 1.0}


def full_position():
    tokens = (10.0 - 0.10) / (ENTRY * 1.01)  # $10 position, engine math
    return {"mint": MINT, "symbol": "PROBE", "source": "gmgn",
            "entry_price": ENTRY, "tokens": tokens, "cost_usd": 10.0,
            "opened_at": T[0] - 7200, "peak_pnl_pct": 0.0,
            "be_armed": False, "tp_partial_done": False,
            "last_price": ENTRY, "probe": False,
            "target_usd": 10.0, "invested_usd": 10.0}


fails = []

# --- Test 1: confirmed buy = $1 probe, target recorded ---
write_state()
write_prices({"sol_h1_pct": 0.5})
out, st = run([CAND])
if out["fills"]:
    fails.append("t1 run1 must not buy before confirmation: %s" % out)
T[0] += 660
out, st = run([CAND])
f0 = out["fills"][0] if out["fills"] else {}
if not (len(out["fills"]) == 1 and f0.get("side") == "BUY"
        and f0.get("reason") == "ENTRY" and f0.get("size_usd") == 1.0
        and f0.get("probe") is True and f0.get("target_usd") == 10.0):
    fails.append("t1 probe fill wrong (want $1.00 ENTRY, target 10.0): %s" % out)
pos = st["positions"][0] if st["positions"] else {}
if not (pos.get("probe") is True and pos.get("target_usd") == 10.0
        and pos.get("invested_usd") == 1.0 and pos.get("cost_usd") == 1.0):
    fails.append("t1 position probe fields wrong: %s" % pos)
if abs(st["cash"] - 99.0) > 1e-9:
    fails.append("t1 cash must be 99.0 after the $1 probe: %s" % st["cash"])

# --- Test 2: add-on fires when all three volume conditions pass ---
T[0] += 900
write_prices({MINT: {"price": ENTRY, "volume_1h_usd": 25000,
                     "txns_h1": 900, "liquidity_usd": 20000},
              "sol_h1_pct": 0.5})
out, st = run([])
f0 = out["fills"][0] if out["fills"] else {}
if not (len(out["fills"]) == 1 and f0.get("side") == "BUY"
        and f0.get("reason") == "ADD" and f0.get("size_usd") == 9.0):
    fails.append("t2 add-on fill wrong (want ADD $9.00): %s" % out)
pos = st["positions"][0] if st["positions"] else {}
if not (pos.get("probe") is False and pos.get("cost_usd") == 10.0
        and pos.get("invested_usd") == 10.0
        and abs(pos.get("entry_price", 0) - ENTRY) < 1e-12):
    fails.append("t2 position after add-on wrong: %s" % pos)
if abs(st["cash"] - 90.0) > 1e-9:
    fails.append("t2 cash must be 90.0 after the add-on: %s" % st["cash"])

# --- Test 3: add-on blocked without complete fresh volume data ---
blocked_cases = [
    ("plain price only", {MINT: ENTRY, "sol_h1_pct": 0.5}),
    ("txns_h1 missing", {MINT: {"price": ENTRY, "volume_1h_usd": 25000,
                                 "liquidity_usd": 20000},
                          "sol_h1_pct": 0.5}),
    ("volume below liquidity", {MINT: {"price": ENTRY, "volume_1h_usd": 10000,
                                       "txns_h1": 900, "liquidity_usd": 20000},
                                 "sol_h1_pct": 0.5}),
    ("txns below 300", {MINT: {"price": ENTRY, "volume_1h_usd": 25000,
                               "txns_h1": 100, "liquidity_usd": 20000},
                         "sol_h1_pct": 0.5}),
]
for name, prices in blocked_cases:
    write_state(positions=[probe_position()], cash=99.0, buys_today=1)
    write_prices(prices)
    out, st = run([])
    pos = st["positions"][0] if st["positions"] else {}
    if out["fills"] or pos.get("probe") is not True or pos.get("cost_usd") != 1.0:
        fails.append("t3 add-on must stay blocked (%s): fills=%s pos=%s"
                     % (name, out["fills"], pos))

# --- Test 4: hard SL exits in full at -20% ---
write_state(positions=[full_position()], cash=90.0, buys_today=1)
write_prices({MINT: engine.SL_TRIGGER_RATIO * ENTRY, "sol_h1_pct": 0.5})
out, st = run([])
f0 = out["fills"][0] if out["fills"] else {}
if not (len(out["fills"]) == 1 and f0.get("side") == "SELL"
        and f0.get("reason") == "SL" and st["positions"] == []
        and st.get("dead_mints", {}).get(MINT) == 1):
    fails.append("t4 SL at -20%% wrong: fills=%s positions=%s dead=%s"
                 % (out["fills"], st["positions"], st.get("dead_mints")))

# --- Test 5: hard SL does NOT fire at -19% ---
write_state(positions=[full_position()], cash=90.0, buys_today=1)
write_prices({MINT: 0.81 * ENTRY, "sol_h1_pct": 0.5})
out, st = run([])
if out["fills"] or len(st["positions"]) != 1:
    fails.append("t5 no exit may fire at -19%%: fills=%s positions=%s"
                 % (out["fills"], st["positions"]))

if fails:
    print("FAIL")
    for f in fails:
        print(" -", f)
    sys.exit(1)
print("ALL PASS (probe $1 + target, add-on all-conditions, add-on blocked x4, SL at -20%, no SL at -19%)")
