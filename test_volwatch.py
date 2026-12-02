#!/usr/bin/env python3
"""Volume-watch lane tests . Runs engine.main() against temp
state/candidates/prices files with a patched clock. Real state untouched."""
import contextlib
import io
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import engine

TMP = tempfile.mkdtemp(prefix="volwatch-test-")
engine.STATE_F = os.path.join(TMP, "state.json")
engine.CAND_F = os.path.join(TMP, "candidates.json")
engine.PRICE_F = os.path.join(TMP, "prices.json")
engine.TRADES_F = os.path.join(TMP, "trades.jsonl")

T = [1_700_000_000.0]
engine.time.time = lambda: T[0]

BASE_CAND = {
    "mint": "VOL1mint", "symbol": "VOL1", "price_usd": 1e-5,
    "mint_revoked": True, "freeze_revoked": True, "is_honeypot": False,
    "tax_pct": 1.0, "top10_pct": 20.0, "dev_pct": 2.0, "bundler_pct": 5.0,
    "insider_pct": 1.0,
    "source": "gmgn_new",
}


def write_state():
    with open(engine.STATE_F, "w") as f:
        json.dump({
            "cash": 100.0, "equity": 100.0, "positions": [],
            "closed_trades": 0, "day_start_equity": 100.0,
            "day_key": engine.day_key(T[0]), "buys_today": 0,
            "dead_mints": {}, "day_halt_latched": False, "watch": {},
            "started_at": "test",
        }, f)


def write_prices():
    with open(engine.PRICE_F, "w") as f:
        json.dump({"sol_h1_pct": 0.5}, f)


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


fails = []

# --- Run 1: pre-move volume surge, holders below the buy gate ---
write_state()
write_prices()
surge = dict(BASE_CAND, holders=50, liquidity_usd=6000, mcap_usd=50000,
             price_change_h1_pct=30.0, price_change_m5_pct=4.0, age_min=20,
             txns_h1_buys=500, txns_h1_sells=400)
vida = dict(BASE_CAND, mint="VIDA2mint", symbol="VIDA2", holders=5000,
            liquidity_usd=50000, mcap_usd=400000, price_change_h1_pct=5000.0,
            price_change_m5_pct=10.0, age_min=30,
            txns_h1_buys=9000, txns_h1_sells=8000)
honey = dict(BASE_CAND, mint="HONEYmint", symbol="HONEY", is_honeypot=True,
             holders=50, liquidity_usd=6000, mcap_usd=50000,
             price_change_h1_pct=25.0, price_change_m5_pct=3.0, age_min=15,
             txns_h1_buys=700, txns_h1_sells=600)
out, st = run([surge, vida, honey])
w = st.get("watch", {})
if not (out["ok"] and out["fills"] == [] and out.get("vol_watch_new") == 1):
    fails.append("run1 result wrong: %s" % out)
if not (w.get("VOL1mint", {}).get("n") == 0 and w.get("VOL1mint", {}).get("vol") is True):
    fails.append("run1 VOL1 not admitted as vol-watch n=0: %s" % w)
if "VIDA2mint" in w:
    fails.append("run1 VIDA2 (already flew) wrongly admitted")
if "HONEYmint" in w:
    fails.append("run1 HONEY (honeypot) wrongly admitted")

# --- Run 2 (+15 min): VOL1 now passes every buy gate -> n=1, no buy yet ---
T[0] += 900
grown = dict(BASE_CAND, holders=500, liquidity_usd=20000, mcap_usd=100000,
             price_change_h1_pct=45.0, price_change_m5_pct=5.0, age_min=35,
             txns_h1_buys=600, txns_h1_sells=500)
out, st = run([grown])
w = st.get("watch", {})
if not (out["fills"] == [] and w.get("VOL1mint", {}).get("n") == 1):
    fails.append("run2 expected n=1 and no buy: out=%s watch=%s" % (out, w))
if w.get("VOL1mint", {}).get("pass_first") != T[0]:
    fails.append("run2 pass_first not set to first gate pass: %s" % w.get("VOL1mint"))

# --- Run 3 (+11 min after first pass): passes again -> BUY executes ---
T[0] += 660
out, st = run([dict(grown, age_min=46)])
if not (len(out["fills"]) == 1 and out["fills"][0]["side"] == "BUY"
        and out["fills"][0]["symbol"] == "VOL1"):
    fails.append("run3 expected one BUY fill for VOL1: %s" % out)
if not (len(st["positions"]) == 1 and "VOL1mint" not in st.get("watch", {})):
    fails.append("run3 position/watch state wrong: positions=%s watch=%s"
                 % (st["positions"], st.get("watch")))

# --- Direct signal checks ---
if engine.volume_watch_signal(dict(BASE_CAND, holders=10, liquidity_usd=6000,
                                   mcap_usd=50000, price_change_h1_pct=20.0,
                                   price_change_m5_pct=2.0, age_min=10,
                                   txns_h1_buys=500, txns_h1_sells=400)):
    fails.append("holders=10 (< VOL_WATCH_MIN_HOLDERS) must not signal")
if engine.volume_watch_signal(dict(BASE_CAND, holders=50, liquidity_usd=6000,
                                   mcap_usd=50000, price_change_h1_pct=20.0,
                                   price_change_m5_pct=2.0, age_min=300,
                                   txns_h1_buys=500, txns_h1_sells=400)):
    fails.append("age 300 min (> VOL_WATCH_MAX_AGE_MIN) must not signal")
if not engine.volume_watch_signal(dict(BASE_CAND, holders=None,
                                       liquidity_usd=8000, mcap_usd=60000,
                                       price_change_h1_pct=15.0,
                                       price_change_m5_pct=1.0, age_min=40,
                                       txns_h1_buys=None, txns_h1_sells=None,
                                       volume_1h_usd=12000)):
    fails.append("volume_1h_usd >= liq path must signal")

if fails:
    print("FAIL")
    for f in fails:
        print(" -", f)
    sys.exit(1)
print("ALL PASS (3 engine runs + 3 signal checks)")
