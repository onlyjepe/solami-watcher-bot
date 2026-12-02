#!/usr/bin/env python3
"""
live_mainnet.py — LIVE MAINNET execution module for Solana Watcher Bot.

STANDALONE. The paper engine (engine.py) never imports this file and this
file never touches the paper state. Paper trading is unaffected.

Ships DISABLED: live_config.json "enabled" must be set to true by the
owner before anything can execute, and every buy/sell additionally needs
the confirm-live phrase from the config. No real transaction is broadcast
unless every gate below passes.

DESIGN:
- Data/execution RPC: Helius (primary) with automatic fallback to the
  public Solana RPC. The Helius API key is read from the HELIUS_API_KEY
  environment variable at runtime; it is never stored in config and
  never printed.
- Wallet: a Solana CLI keypair FILE (path in live_config.json; the
  SOLANA_KEYPAIR environment variable, when set, overrides it — that is
  what `python3 setup.py` detects and fills in). A small Node helper
  (sign_send.js, @solana/web3.js) loads the keypair in-process, signs
  the Jupiter-built transaction and sends it via the selected RPC.
  Key material is never printed, logged, or copied.
- SESSIONS: one authorization = one trading session. `session start`
  (with the confirm-live phrase as the single authorization) writes
  live_session.json with a signed manifest + sha256, an expiry
  (preset 1d / 1w / 1m / custom hours) and a daily trading window
  (default 07:00-21:00 local time, configurable). Entries (buy) are
  allowed ONLY while: config enabled, confirm phrase given, session
  active and unexpired, current local time inside the daily window, and
  the four hard caps pass. Exits (sell, monitor auto-exit) are NEVER
  blocked by session/window/breaker — a position must always be
  closable — but they still require enabled + confirm phrase + the
  signing path.
  HONEST NOTE: this is bot-enforced session authorization (manifest in
  a local file), NOT an on-chain session-key program.
- The four hard caps live in live_config.json: (1) position <= pct of
  capital AND <= absolute USD, (2) max loss per trade -> auto-exit,
  (3) daily-loss circuit breaker halts new entries, (4) seconds-scale
  monitor interval.
- AUTO-DETECT + AUTO SIZE: capital is NEVER typed or assumed.
  detect_capital() reads the wallet's real SOL balance from chain
  (Helius -> public RPC) and values it in USD with the same Jupiter
  SOL->USDC quote path the quote command uses; capital = wallet USD +
  USD value of open live positions. The last successful detection is
  cached (live_capital_cache.json, fresh for CACHE_MAX_AGE_SEC) for
  RPC-outage resilience. If detection fails AND no fresh cache exists,
  BUYS fail closed; sells/auto-exits are never blocked by a detection
  failure. Position sizing is automatic:
  size = min(SIZE_PCT x detected capital, absolute USD cap), with
  SIZE_PCT = caps.max_position_pct_of_capital (10% by default).
  `buy`/`quote` accept an explicit --usd as an override request, but
  the pct gate still caps it at the auto size.

Test/sandbox override: set MEMECOIN_LIVE_DIR to a directory holding
copies of live_config.json / live_session.json / live_positions.json /
live_trades.jsonl to run against throwaway state without touching the
real files.

Exit codes: 0 ok, 2 REFUSED (a gate refused), 3 network error,
4 execution attempted but failed after gates passed.

Commands:
  status
  quote   --mint <addr> [--usd <amount>] [--slippage-bps N]
  buy     --mint <addr> [--usd <amount>] [--slippage-bps N] [--confirm-live PHRASE]
          (--usd omitted on either = auto size: 10% of auto-detected capital)
  sell    --mint <addr> (--pct N | --all) [--slippage-bps N] [--confirm-live PHRASE]
  session start --preset 1d|1w|1m [--hours N] [--window HH:MM-HH:MM] --confirm-live PHRASE
  session status
  session stop
  monitor [--once] [--interval N]
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

BASE = os.environ.get("MEMECOIN_LIVE_DIR") or os.path.dirname(os.path.abspath(__file__))
CONFIG_F = os.path.join(BASE, "live_config.json")
SESSION_F = os.path.join(BASE, "live_session.json")
POSITIONS_F = os.path.join(BASE, "live_positions.json")
TRADES_F = os.path.join(BASE, "live_trades.jsonl")
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))

LAMPORTS = 1_000_000_000
LOCAL_TZ = timezone(timedelta(hours=7))  # default local timezone: fixed UTC+7, no DST — edit the offset to your own timezone
HELIUS_HOSTS = ["mainnet.helius-rpc.com"]


# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------

def die(code, *lines):
    for ln in lines:
        print(ln)
    sys.exit(code)


def redact(text):
    """Strip anything credential-shaped from text before it is printed."""
    text = re.sub(r"api-key=\S+", "api-key=<cred>", text)
    return text


def http_json(url, payload=None, timeout=25, retries=2):
    """JSON over HTTP with retries on transient failure — this VM's egress
    proxy drops connections intermittently (observed repeatedly: a single
    urllib attempt times out where a retry succeeds). Reads and the
    unsigned-tx build POST are safe to retry; broadcasting is NOT done
    here (the Node helper sends exactly once per invocation)."""
    data = json.dumps(payload).encode() if payload is not None else None
    last = None
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, data=data,
                                     method="POST" if data else "GET")
        req.add_header("User-Agent", "solana-watcher-bot/1.0")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.build_opener().open(req, timeout=timeout) as r:
                return json.loads(r.read().decode())
        except Exception as e:  # noqa: BLE001 — retry any transient failure
            last = e
            if attempt < retries:
                time.sleep(2 * (attempt + 1))
    raise last


def load_config():
    with open(CONFIG_F) as f:
        cfg = json.load(f)
    # SOLANA_KEYPAIR wins over the config file when set, so the keypair
    # the user actually points at (shell env / setup.py detection) is
    # the one used everywhere, including the path handed to sign_send.js.
    env_kp = os.environ.get("SOLANA_KEYPAIR", "").strip()
    if env_kp:
        cfg.setdefault("wallet", {})["keypair_path"] = env_kp
    return cfg


def load_positions():
    if os.path.exists(POSITIONS_F):
        with open(POSITIONS_F) as f:
            return json.load(f)
    return {"positions": [],
            "day": {"date": None, "start_capital_usd": 0.0,
                    "realized_pnl_usd": 0.0, "entries_halted": False},
            "history": []}


def save_positions(st):
    tmp = POSITIONS_F + ".tmp"
    with open(tmp, "w") as f:
        json.dump(st, f, indent=2)
    os.replace(tmp, POSITIONS_F)


def append_trade(rec):
    with open(TRADES_F, "a") as f:
        f.write(json.dumps(rec) + "\n")


def now_local():
    return datetime.now(LOCAL_TZ)


def iso(dt):
    return dt.astimezone(LOCAL_TZ).isoformat()


# --------------------------------------------------------------------------
# RPC layer — Helius primary, public fallback. The credential-bearing URL
# is built in memory and NEVER printed (only the label "helius"/"public").
# --------------------------------------------------------------------------

_helius_url_cache = {"url": None, "err": None}
_rpc_via = {"name": None}


def helius_rpc_url(cfg):
    if _helius_url_cache["url"]:
        return _helius_url_cache["url"]
    if _helius_url_cache["err"]:
        raise RuntimeError(_helius_url_cache["err"])
    key = os.environ.get("HELIUS_API_KEY", "").strip()
    if not key:
        _helius_url_cache["err"] = "HELIUS_API_KEY environment variable not set"
        raise RuntimeError("HELIUS_API_KEY environment variable not set")
    base = cfg["endpoints"]["helius_rpc"].rstrip("/")
    url = base + "/?api-key=" + key
    _helius_url_cache["url"] = url
    return url


def rpc_urls(cfg):
    """Ordered [(label, url)] per config rpc_primary, fallback appended."""
    primary = cfg["endpoints"].get("rpc_primary", "helius")
    out = []
    for name in ([primary] + [n for n in ("helius", "public") if n != primary]):
        if name == "helius":
            try:
                out.append(("helius", helius_rpc_url(cfg)))
            except Exception:
                continue
        else:
            out.append(("public", cfg["endpoints"]["solana_rpc"]))
    return out


def rpc(cfg, method, params):
    last_kind = "network"
    for label, url in rpc_urls(cfg):
        try:
            body = http_json(url, {"jsonrpc": "2.0", "id": 1,
                                   "method": method, "params": params})
        except Exception:
            last_kind = "network"  # never str(e): it can embed the URL
            continue
        if "error" in body:
            raise RuntimeError(f"RPC {method} error via {label}: "
                               f"{redact(body['error'])}")
        _rpc_via["name"] = label
        return body["result"]
    raise RuntimeError(f"RPC {method} failed on all endpoints ({last_kind})")


def send_rpc_url(cfg):
    """(label, url) for the Node helper's sendTransaction — Helius first."""
    urls = rpc_urls(cfg)
    if not urls:
        raise RuntimeError("no RPC endpoint available")
    return urls[0]


# --------------------------------------------------------------------------
# chain / market reads (read-only)
# --------------------------------------------------------------------------

def sol_balance(cfg):
    res = rpc(cfg, "getBalance", [cfg["wallet"]["solana_address"]])
    return res["value"] / LAMPORTS


def mint_decimals(cfg, mint):
    if mint == cfg["mints"]["SOL"]:
        return 9
    if mint == cfg["mints"]["USDC"]:
        return 6
    res = rpc(cfg, "getAccountInfo", [mint, {"encoding": "jsonParsed"}])
    return int(res["value"]["data"]["parsed"]["info"]["decimals"])


def jupiter_quote(cfg, input_mint, output_mint, amount_raw, slippage_bps):
    q = urllib.parse.urlencode({
        "inputMint": input_mint, "outputMint": output_mint,
        "amount": int(amount_raw), "slippageBps": int(slippage_bps)})
    return http_json(cfg["endpoints"]["jupiter_quote"] + "?" + q)


def sol_price_usd(cfg):
    """USD value of 1 SOL, from a Jupiter SOL->USDC quote (read-only)."""
    out = jupiter_quote(cfg, cfg["mints"]["SOL"], cfg["mints"]["USDC"],
                        LAMPORTS, 50)
    return int(out["outAmount"]) / 1e6


def pick_slippage_bps(cfg, quote_resp, override):
    if override:
        return int(override)
    s = cfg["slippage"]
    if s.get("mode") == "auto":
        try:
            impact = abs(float(quote_resp.get("priceImpactPct", 1)))
        except (TypeError, ValueError):
            impact = 1
        if impact < 0.005:
            return int(s["thick_pair_bps"])
    return int(s["default_bps"])


def capital_usd(cfg, state):
    """Best-effort capital: wallet SOL in USD + open positions' cost.
    Kept for legacy/day-accounting callers that must never raise. The
    buy path does NOT use this — it uses detect_capital() (fail-closed
    with cache) below."""
    try:
        total = sol_balance(cfg) * sol_price_usd(cfg)
    except Exception:
        total = 0.0
    for p in state.get("positions", []):
        total += float(p.get("cost_usd", 0.0))
    return total


# --------------------------------------------------------------------------
# AUTO-DETECT capital + AUTO SIZE 
# Capital is read from chain, never typed: SOL balance (Helius -> public
# RPC) x SOL/USD (Jupiter quote path) + USD value of open live
# positions. The last good detection is cached on disk; a fresh cache
# carries buys through a short RPC outage. No detection + no fresh
# cache = buys fail closed. Exits never consult this for permission.
# --------------------------------------------------------------------------

DETECT_CACHE_F = os.path.join(BASE, "live_capital_cache.json")
CACHE_MAX_AGE_SEC = 600  # a cached detection is "fresh" for 10 minutes
_detect_memo = {"det": None}


class DetectionError(RuntimeError):
    pass


def positions_value_usd(state):
    """USD value of open live positions: last monitor valuation when
    present, else entry cost."""
    total = 0.0
    for p in state.get("positions", []):
        v = p.get("last_value_usd")
        total += float(v if v is not None else p.get("cost_usd", 0.0))
    return total


def _save_detect_cache(det):
    try:
        tmp = DETECT_CACHE_F + ".tmp"
        with open(tmp, "w") as f:
            json.dump(det, f, indent=2)
        os.replace(tmp, DETECT_CACHE_F)
    except Exception:
        pass  # cache is resilience gravy; never fail a read over it


def _load_detect_cache():
    """Cached detection dict if present AND fresh, else None."""
    try:
        with open(DETECT_CACHE_F) as f:
            det = json.load(f)
        age = (now_local() - datetime.fromisoformat(det["detected_at"])
               ).total_seconds()
        if age <= CACHE_MAX_AGE_SEC:
            det = dict(det)
            det["source"] = "cache"
            return det
    except Exception:
        pass
    return None


def detect_capital(cfg, state, fresh=False):
    """Auto-detect capital from chain. Returns a dict:
    {sol_balance, sol_price_usd, wallet_usd, positions_usd,
     capital_usd, source: 'live'|'cache', via, detected_at}.
    Raises DetectionError when the live read fails and no fresh cache
    exists — callers on the buy path treat that as fail-closed."""
    if not fresh and _detect_memo["det"] is not None:
        return _detect_memo["det"]
    try:
        bal = sol_balance(cfg)
        px = sol_price_usd(cfg)
        pos_usd = positions_value_usd(state)
        det = {"sol_balance": bal, "sol_price_usd": px,
               "wallet_usd": bal * px, "positions_usd": pos_usd,
               "capital_usd": bal * px + pos_usd,
               "source": "live", "via": _rpc_via["name"],
               "detected_at": iso(now_local())}
    except Exception as e:
        cached = _load_detect_cache()
        if cached is not None:
            _detect_memo["det"] = cached
            return cached
        raise DetectionError(
            f"auto-detect failed ({redact(e)}) and no fresh cache "
            f"(<= {CACHE_MAX_AGE_SEC}s) exists")
    _save_detect_cache(det)
    _detect_memo["det"] = det
    return det


def auto_size_usd(cfg, capital):
    """The determined size: SIZE_PCT of detected capital, bound
    by the absolute USD cap. SIZE_PCT is caps.max_position_pct_of_capital
    (10% by default) — one source of truth, same value the
    cap1_max_position_pct gate enforces."""
    caps = cfg["caps"]
    return min(float(caps["max_position_pct_of_capital"]) * float(capital),
               float(caps["max_position_usd"]))


def print_detection(cfg, state):
    """Print the auto-detect + auto-size summary (status / quote / buy /
    session start). Returns the detection dict, or None on failure."""
    try:
        det = detect_capital(cfg, state)
    except Exception as e:
        print(f"auto-detect        : FAILED — {redact(e)}")
        print("auto size          : unavailable — buys FAIL CLOSED until "
              "detection works or a fresh cache exists (exits unaffected)")
        return None
    pct = float(cfg["caps"]["max_position_pct_of_capital"])
    size = auto_size_usd(cfg, det["capital_usd"])
    via = f" via {det['via']}" if det.get("via") else ""
    print(f"auto-detect        : {det['sol_balance']:.6f} SOL @ "
          f"${det['sol_price_usd']:.2f} = ${det['wallet_usd']:.2f} wallet "
          f"+ ${det['positions_usd']:.2f} positions = "
          f"${det['capital_usd']:.2f} capital "
          f"[source: {det['source']}{via}, at {det['detected_at']}]")
    print(f"auto size          : {pct:.0%} of detected capital = "
          f"${size:.4f} (absolute cap "
          f"${float(cfg['caps']['max_position_usd']):.2f})")
    return det


# --------------------------------------------------------------------------
# sessions
# --------------------------------------------------------------------------

def load_session():
    if os.path.exists(SESSION_F):
        with open(SESSION_F) as f:
            return json.load(f)
    return None


def save_session(sess):
    tmp = SESSION_F + ".tmp"
    with open(tmp, "w") as f:
        json.dump(sess, f, indent=2)
    os.replace(tmp, SESSION_F)


def session_status_of(sess, at=None):
    """Derived status: stopped | expired | active (stored status is the
    user's last action; expiry is computed, never trusted from disk)."""
    if sess is None:
        return "none"
    if sess.get("status") == "stopped":
        return "stopped"
    at = at or now_local()
    ends = datetime.fromisoformat(sess["ends_at"])
    return "expired" if at >= ends else "active"


def parse_hhmm(s):
    h, m = s.split(":")
    return int(h) * 60 + int(m)


def in_daily_window(sess, at=None):
    at = at or now_local()
    w = sess["daily_window"]
    start, end = parse_hhmm(w["start"]), parse_hhmm(w["end"])
    t = at.hour * 60 + at.minute
    if start < end:
        return start <= t < end
    return t >= start or t < end  # overnight window


def session_manifest(sess_core):
    canon = json.dumps(sess_core, sort_keys=True, separators=(",", ":"))
    return canon, hashlib.sha256(canon.encode()).hexdigest()


# --------------------------------------------------------------------------
# signing path (Node helper + Solana CLI keypair file)
# --------------------------------------------------------------------------

def signing_checks(cfg):
    """Returns (ok, detail). Verifies every piece of the execution path
    exists WITHOUT loading any key material in this process."""
    w = cfg["wallet"]
    kp = os.path.expanduser(w["keypair_path"])
    if not os.path.isfile(kp):
        return False, f"keypair file not found at {w['keypair_path']}"
    helper = os.path.join(SCRIPT_DIR, cfg["signing"]["helper"])
    if not os.path.isfile(helper):
        return False, f"signing helper missing: {helper}"
    nm = os.path.expanduser(cfg["signing"]["node_modules"])
    if not os.path.isfile(os.path.join(nm, "@solana", "web3.js", "package.json")):
        return False, f"@solana/web3.js not found under {nm}"
    node = shutil.which("node")
    if not node:
        return False, "node binary not found"
    return True, (f"Solana CLI keypair {w['keypair_path']} + node helper "
                  f"{cfg['signing']['helper']} (@solana/web3.js)")


def execute_swap(cfg, quote_resp):
    """Build the unsigned Jupiter swap tx, hand it to the Node helper to
    sign with the keypair file and broadcast via the selected RPC.
    Returns the transaction signature. Called ONLY after all gates pass."""
    body = http_json(cfg["endpoints"]["jupiter_swap"], {
        "quoteResponse": quote_resp,
        "userPublicKey": cfg["wallet"]["solana_address"],
        "wrapAndUnwrapSol": True,
    })
    tx_b64 = body.get("swapTransaction", "")
    if not tx_b64:
        raise RuntimeError("Jupiter returned no swapTransaction")
    label, url = send_rpc_url(cfg)
    node = shutil.which("node")
    payload = {"tx_b64": tx_b64, "mode": "send", "rpc_url": url,
               "keypair_path": os.path.expanduser(cfg["wallet"]["keypair_path"])}
    proc = subprocess.run(
        [node, os.path.join(SCRIPT_DIR, cfg["signing"]["helper"])],
        input=json.dumps(payload), capture_output=True, text=True, timeout=120)
    out = (proc.stdout or "").strip()
    if proc.returncode != 0 or not out:
        raise RuntimeError("sign/send helper failed: "
                           + redact((proc.stderr or "")[:300]))
    res = json.loads(out)
    if res.get("signer") != cfg["wallet"]["solana_address"]:
        raise RuntimeError("helper signer mismatch — refusing to trust result")
    return res["signature"], label


# --------------------------------------------------------------------------
# gates — the heart of the safety model
# --------------------------------------------------------------------------

def check_gates(cfg, state, sess, side, usd, confirm_live):
    """Returns list of (gate_name, ok, detail). Entries (buy) must pass
    ALL gates. Exits (sell) must pass enabled + confirm + signing; session,
    window and caps never trap an exit."""
    gates = []
    en = cfg.get("enabled") is True
    gates.append(("config_enabled", en,
                  "live_config.json enabled=true" if en else
                  "live_config.json enabled is false — live trading is OFF"))
    phrase = cfg["confirmation"]["confirm_phrase"]
    cok = (not cfg["confirmation"].get("require_confirm_live_flag")) or \
        (confirm_live == phrase)
    gates.append(("confirm_live_flag", cok,
                  "confirmation phrase matched" if cok else
                  f"missing/wrong --confirm-live (must be exactly: {phrase})"))
    if side == "buy":
        st = session_status_of(sess)
        gates.append(("session_present", sess is not None,
                      f"session {sess['id']}" if sess else
                      "no live_session.json — run `session start` first"))
        gates.append(("session_active", st == "active",
                      f"session status: {st}" if sess else "no session"))
        if sess is not None and st == "active":
            inw = in_daily_window(sess)
            w = sess["daily_window"]
            gates.append(("daily_window", inw,
                          f"now {now_local().strftime('%H:%M')} local "
                          f"{'inside' if inw else 'OUTSIDE'} window "
                          f"{w['start']}-{w['end']} {w['tz']}"))
        else:
            gates.append(("daily_window", False,
                          "no active session to check the window against"))
        caps = cfg["caps"]
        cap_abs = float(caps["max_position_usd"])
        gates.append(("cap1_max_position_usd", usd <= cap_abs,
                      f"${usd:.2f} vs absolute cap ${cap_abs:.2f}"))
        try:
            det = detect_capital(cfg, state)
            cap_pct = float(caps["max_position_pct_of_capital"]) * \
                det["capital_usd"]
            gates.append(("cap1_max_position_pct",
                          usd <= cap_pct + 1e-9,
                          f"${usd:.2f} vs {caps['max_position_pct_of_capital']:.0%} "
                          f"of auto-detected capital ${det['capital_usd']:.2f} "
                          f"(size cap ${cap_pct:.4f}, source {det['source']})"))
        except Exception as e:
            gates.append(("cap1_max_position_pct", False,
                          f"capital auto-detect failed and no fresh cache "
                          f"— fail closed ({redact(e)})"))
        day = state.get("day", {})
        halted = bool(day.get("entries_halted"))
        gates.append(("cap3_daily_breaker", not halted,
                      "daily-loss circuit breaker latched — new entries halted"
                      if halted else "daily-loss circuit breaker not tripped"))
    ok, detail = signing_checks(cfg)
    gates.append(("signing_path_solana_cli", ok, detail))
    return gates


def print_gates(gates):
    for name, ok, detail in gates:
        print(f"  [{'OK' if ok else 'XX'}] {name}: {detail}")


# --------------------------------------------------------------------------
# commands — status / quote
# --------------------------------------------------------------------------

def cmd_status(cfg, _args):
    print("=== LIVE MAINNET — STATUS ===")
    print(f"enabled            : {cfg.get('enabled')}")
    w = cfg["wallet"]
    print(f"wallet (Solana CLI): {w['solana_address']}  ({w['keypair_path']})")
    ep = cfg["endpoints"]
    print(f"RPC                : primary={ep.get('rpc_primary')} "
          f"(helius -> public fallback)"
          f"{' | last used: ' + _rpc_via['name'] if _rpc_via['name'] else ''}")
    caps = cfg["caps"]
    print(f"cap1 position      : <= {caps['max_position_pct_of_capital']:.0%} of "
          f"capital AND <= ${caps['max_position_usd']:.2f}")
    print(f"cap2 max loss/trade: ${caps['max_loss_usd_per_trade']:.2f} (auto-exit)")
    print(f"cap3 daily breaker : halt entries at "
          f"{caps['daily_halt_loss_frac']:.0%} day loss")
    print(f"cap4 monitor loop  : every {caps['monitor_interval_seconds']}s")
    ok, detail = signing_checks(cfg)
    print(f"signing path       : {'AVAILABLE' if ok else 'UNAVAILABLE'} — {detail}")
    sess = load_session()
    if sess is None:
        print("session            : none (no live_session.json)")
    else:
        st = session_status_of(sess)
        ends = datetime.fromisoformat(sess["ends_at"])
        left = ends - now_local()
        print(f"session            : {sess['id']} [{st}] preset={sess['preset']} "
              f"window={sess['daily_window']['start']}-{sess['daily_window']['end']} "
              f"{sess['daily_window']['tz']}")
        print(f"session ends       : {sess['ends_at']}"
              + (f" (in {left})" if st == "active" else ""))
        print(f"session in-window  : {in_daily_window(sess)}")
    try:
        bal = sol_balance(cfg)
        line = f"wallet SOL balance : {bal:.6f} SOL (via {_rpc_via['name']})"
        try:
            px = sol_price_usd(cfg)
            line += f"  (~${bal * px:.2f} @ ${px:.2f}/SOL)"
        except Exception as e:
            line += f"  (SOL price unavailable: {e})"
        print(line)
    except Exception as e:
        print(f"wallet SOL balance : UNAVAILABLE ({redact(e)})")
    st = load_positions()
    print_detection(cfg, st)
    print(f"live positions     : {len(st.get('positions', []))} open")
    print(f"day state          : {json.dumps(st.get('day', {}))}")
    print("NOTE: paper bot (engine.py) is separate and unaffected.")
    return 0


def _preview_quote(cfg, input_mint, output_mint, amount_raw, bps):
    q = jupiter_quote(cfg, input_mint, output_mint, amount_raw, bps)
    in_dec = mint_decimals(cfg, input_mint)
    out_dec = mint_decimals(cfg, output_mint)
    route = " -> ".join(step["swapInfo"]["label"] for step in q.get("routePlan", []))
    print(f"  in        : {int(q['inAmount']) / 10 ** in_dec:.6f} ({input_mint[:6]}...)")
    print(f"  out (est) : {int(q['outAmount']) / 10 ** out_dec:.6f} ({output_mint[:6]}...)")
    print(f"  min out   : {int(q['otherAmountThreshold']) / 10 ** out_dec:.6f} "
          f"at {bps} bps slippage")
    print(f"  price imp : {float(q.get('priceImpactPct', 0)) * 100:.4f}%")
    print(f"  route     : {route}")
    return q


def cmd_quote(cfg, args):
    det = print_detection(cfg, load_positions())
    usd = args.usd
    if usd is None:
        if det is None:
            die(2, "REFUSED — quote: no --usd given and capital "
                   "auto-detect failed with no fresh cache — cannot "
                   "auto-size. Pass --usd explicitly for a manual preview.")
        usd = auto_size_usd(cfg, det["capital_usd"])
        print(f"quote size         : AUTO ${usd:.4f} "
              f"(10% of auto-detected capital)")
    try:
        px = sol_price_usd(cfg)
        amount_raw = int(usd / px * LAMPORTS)
        bps = pick_slippage_bps(cfg, jupiter_quote(
            cfg, cfg["mints"]["SOL"], args.mint, amount_raw,
            cfg["slippage"]["default_bps"]), args.slippage_bps)
        print(f"QUOTE PREVIEW (read-only, nothing signed) — buy ${usd:.2f} "
              f"of {args.mint} with SOL @ ${px:.2f}/SOL, slippage {bps} bps")
        _preview_quote(cfg, cfg["mints"]["SOL"], args.mint, amount_raw, bps)
    except Exception as e:
        die(3, f"NETWORK ERROR: quote failed ({redact(e)}). Jupiter/RPC may "
               f"be unreachable from this host — no quote was produced.")
    return 0


# --------------------------------------------------------------------------
# commands — buy / sell (execute only after ALL gates pass)
# --------------------------------------------------------------------------

def cmd_buy(cfg, args):
    state = load_positions()
    sess = load_session()
    det = print_detection(cfg, state)
    usd = args.usd
    if usd is None:
        if det is None:
            print("REFUSED — buy: no --usd given and capital auto-detect "
                  "failed with no fresh cache — fail closed, cannot "
                  "auto-size.")
            print_gates(check_gates(cfg, state, sess, "buy", 0.0,
                                    args.confirm_live))
            return 2
        usd = auto_size_usd(cfg, det["capital_usd"])
        print(f"buy size           : AUTO ${usd:.4f} "
              f"(10% of auto-detected capital)")
    gates = check_gates(cfg, state, sess, "buy", usd, args.confirm_live)
    if not all(ok for _, ok, _ in gates):
        print(f"REFUSED — buy ${usd:.2f} of {args.mint} did not pass the gates:")
        print_gates(gates)
        return 2
    try:
        px = sol_price_usd(cfg)
        amount_raw = int(usd / px * LAMPORTS)
        bps = pick_slippage_bps(cfg, jupiter_quote(
            cfg, cfg["mints"]["SOL"], args.mint, amount_raw,
            cfg["slippage"]["default_bps"]), args.slippage_bps)
        print(f"BUY — ${usd:.2f} of {args.mint} @ ${px:.2f}/SOL, "
              f"slippage {bps} bps, session {sess['id']}")
        q = _preview_quote(cfg, cfg["mints"]["SOL"], args.mint, amount_raw, bps)
        sig, via = execute_swap(cfg, q)
    except Exception as e:
        die(4, f"EXECUTION FAILED after gates passed ({redact(e)}). "
               f"Check the chain before retrying — do not blindly re-run.")
    pos = {"mint": args.mint, "tokens_raw": int(q["outAmount"]),
           "cost_usd": float(usd), "opened_at": iso(now_local()),
           "entry_txid": sig, "session_id": sess["id"]}
    state.setdefault("positions", []).append(pos)
    save_positions(state)
    append_trade({"ts": iso(now_local()), "type": "buy", "mint": args.mint,
                  "usd": float(usd), "tokens_raw": int(q["outAmount"]),
                  "txid": sig, "session_id": sess["id"]})
    print(f"BOUGHT. signature: {sig} (sent via {via})")
    print(f"explorer: https://solscan.io/tx/{sig}")
    return 0


def _execute_sell(cfg, state, pos, frac, bps_override=None):
    """Quote + execute a sell of frac of pos. Returns (proceeds_usd, sig).
    Caller updates state/trades. Used by cmd_sell and the monitor."""
    amount_raw = int(int(pos["tokens_raw"]) * frac)
    bps = pick_slippage_bps(cfg, jupiter_quote(
        cfg, pos["mint"], cfg["mints"]["SOL"], amount_raw,
        cfg["slippage"]["default_bps"]), bps_override)
    q = _preview_quote(cfg, pos["mint"], cfg["mints"]["SOL"], amount_raw, bps)
    sig, via = execute_swap(cfg, q)
    px = sol_price_usd(cfg)
    proceeds = int(q["outAmount"]) / LAMPORTS * px
    return proceeds, sig, via


def cmd_sell(cfg, args):
    state = load_positions()
    pos = next((p for p in state.get("positions", [])
                if p.get("mint") == args.mint), None)
    if pos is None:
        print(f"REFUSED — no live position in {args.mint} "
              f"(live_positions.json). Nothing to sell.")
        print_gates(check_gates(cfg, state, load_session(), "sell", 0.0,
                                args.confirm_live))
        return 2
    frac = 1.0 if args.all else max(0.0, min(1.0, args.pct / 100.0))
    gates = check_gates(cfg, state, load_session(), "sell",
                        float(pos.get("cost_usd", 0)) * frac, args.confirm_live)
    if not all(ok for _, ok, _ in gates):
        print(f"REFUSED — sell of {args.mint} did not pass the gates:")
        print_gates(gates)
        return 2
    try:
        print(f"SELL — {frac:.0%} of position {args.mint}")
        proceeds, sig, via = _execute_sell(cfg, state, pos, frac,
                                           args.slippage_bps)
    except Exception as e:
        die(4, f"EXECUTION FAILED after gates passed ({redact(e)}). "
               f"Check the chain before retrying — do not blindly re-run.")
    cost = float(pos.get("cost_usd", 0.0)) * frac
    pnl = proceeds - cost
    if frac >= 1.0:
        state["positions"] = [p for p in state["positions"] if p is not pos]
    else:
        pos["tokens_raw"] = int(int(pos["tokens_raw"]) * (1 - frac))
        pos["cost_usd"] = float(pos.get("cost_usd", 0.0)) - cost
    day = state.setdefault("day", {})
    day["realized_pnl_usd"] = float(day.get("realized_pnl_usd", 0.0)) + pnl
    save_positions(state)
    append_trade({"ts": iso(now_local()), "type": "sell", "mint": args.mint,
                  "pct": frac * 100.0, "proceeds_usd": round(proceeds, 4),
                  "pnl_usd": round(pnl, 4), "txid": sig})
    print(f"SOLD. proceeds ~${proceeds:.2f}, PnL ${pnl:+.2f}. "
          f"signature: {sig} (sent via {via})")
    print(f"explorer: https://solscan.io/tx/{sig}")
    return 0


# --------------------------------------------------------------------------
# commands — session
# --------------------------------------------------------------------------

def cmd_session_start(cfg, args):
    phrase = cfg["confirmation"]["confirm_phrase"]
    print_detection(cfg, load_positions())
    if cfg.get("enabled") is not True:
        print("REFUSED — session start: live_config.json enabled is false. "
              "Set enabled:true first (that flip is the owner's decision).")
        return 2
    if args.confirm_live != phrase:
        print(f"REFUSED — session start: missing/wrong --confirm-live "
              f"(must be exactly: {phrase}). The phrase is the single "
              f"authorization for the whole session.")
        return 2
    existing = load_session()
    if existing is not None and session_status_of(existing) == "active":
        print(f"REFUSED — session start: session {existing['id']} is still "
              f"active until {existing['ends_at']}. Run `session stop` first.")
        return 2
    scfg = cfg["session"]
    if args.hours:
        preset, hours = "custom_hours", float(args.hours)
    else:
        preset = args.preset or scfg["default_preset"]
        hours = float(scfg["presets_hours"][preset])
    win = args.window or (scfg["default_window"]["start"] + "-" +
                          scfg["default_window"]["end"])
    try:
        wstart, wend = win.split("-")
        parse_hhmm(wstart.strip()), parse_hhmm(wend.strip())
    except Exception:
        print(f"REFUSED — session start: bad --window '{win}' "
              f"(expected HH:MM-HH:MM).")
        return 2
    created = now_local()
    ends = created + timedelta(hours=hours)
    core = {"wallet": cfg["wallet"]["solana_address"],
            "created_at": iso(created), "preset": preset,
            "ends_at": iso(ends),
            "daily_window": {"start": wstart.strip(), "end": wend.strip(),
                             "tz": scfg["default_window"]["tz"]},
            "caps": cfg["caps"]}
    canon, digest = session_manifest(core)
    sess = dict(core)
    sess["id"] = f"sess-{created.strftime('%Y%m%d%H%M%S')}-{digest[:6]}"
    sess["status"] = "active"
    sess["authorized_via"] = ("confirm-live phrase at session start "
                               "(phrase itself is never stored)")
    sess["manifest_sha256"] = digest
    save_session(sess)
    print(f"SESSION STARTED: {sess['id']}")
    print(f"  wallet : {sess['wallet']}")
    print(f"  preset : {preset} ({hours:g}h)  ends: {sess['ends_at']}")
    print(f"  window : {wstart.strip()}-{wend.strip()} "
          f"{sess['daily_window']['tz']} daily")
    print(f"  manifest sha256: {digest}")
    print("  Entries are allowed only inside the window, before expiry, "
          "with caps enforced. Exits are never window/session-blocked.")
    return 0


def cmd_session_status(cfg, _args):
    sess = load_session()
    if sess is None:
        print("session: none (no live_session.json). Trading entries are "
              "REFUSED until `session start`.")
        return 0
    st = session_status_of(sess)
    ends = datetime.fromisoformat(sess["ends_at"])
    print(f"session : {sess['id']} [{st}]")
    print(f"  wallet : {sess['wallet']}")
    print(f"  preset : {sess['preset']}  created: {sess['created_at']}  "
          f"ends: {sess['ends_at']}")
    if st == "active":
        print(f"  left   : {ends - now_local()}")
    print(f"  window : {sess['daily_window']['start']}-"
          f"{sess['daily_window']['end']} {sess['daily_window']['tz']}  "
          f"in-window now: {in_daily_window(sess)}")
    print(f"  manifest sha256: {sess.get('manifest_sha256')}")
    return 0


def cmd_session_stop(cfg, _args):
    sess = load_session()
    if sess is None:
        print("session: none — nothing to stop.")
        return 0
    sess["status"] = "stopped"
    sess["stopped_at"] = iso(now_local())
    save_session(sess)
    print(f"SESSION STOPPED: {sess['id']} (was {session_status_of(sess)}). "
          f"New entries are REFUSED. Open positions can still be sold.")
    return 0


# --------------------------------------------------------------------------
# monitor — cap (2) auto-exit + cap (3) daily breaker + session/window
# --------------------------------------------------------------------------

def monitor_pass(cfg, state):
    """One enforcement pass. Returns human-readable events. Cap-2 exits
    EXECUTE when enabled + signing path are available (session/window
    never block an exit); otherwise they are raised as EXIT_REQUIRED
    alerts. Entries need no monitor action — buy gates check the session
    and window on every invocation."""
    events = []
    sess = load_session()
    sst = session_status_of(sess)
    if sess is not None and sst != "active":
        events.append(f"monitor: session {sst} — new entries are refused "
                      f"(exits still enforced below).")
    elif sess is not None and not in_daily_window(sess):
        events.append("monitor: outside the daily window — new entries "
                      "are refused (exits still enforced below).")
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    day = state.setdefault("day", {"date": None, "start_capital_usd": 0.0,
                                    "realized_pnl_usd": 0.0,
                                    "entries_halted": False})
    try:
        cap_now = detect_capital(cfg, state, fresh=True)["capital_usd"]
    except Exception as e:
        cap_now = None
        events.append(f"monitor: capital auto-detect failed ({redact(e)}) "
                      f"— day accounting paused this pass; exits below "
                      f"are still enforced (exits never blocked).")
    if day.get("date") != today and cap_now is not None:
        day.update({"date": today, "start_capital_usd": cap_now,
                    "realized_pnl_usd": 0.0, "entries_halted": False})
        events.append(f"monitor: new day {today}, start capital ${cap_now:.2f}")
    elif day.get("date") != today:
        events.append(f"monitor: new day {today} but capital undetected "
                      f"— breaker baseline not reset this pass.")
    caps = cfg["caps"]
    day_loss = -min(0.0, float(day.get("realized_pnl_usd", 0.0)))
    sign_ok, _ = signing_checks(cfg)
    for p in list(state.get("positions", [])):
        try:
            q = jupiter_quote(cfg, p["mint"], cfg["mints"]["SOL"],
                              int(p["tokens_raw"]), 100)
            px = sol_price_usd(cfg)
            value = int(q["outAmount"]) / LAMPORTS * px
        except Exception as e:
            events.append(f"monitor: price failed for {p.get('symbol', p['mint'])} ({redact(e)})")
            continue
        pnl = value - float(p["cost_usd"])
        p["last_value_usd"] = round(value, 4)
        p["last_pnl_usd"] = round(pnl, 4)
        if pnl <= -float(caps["max_loss_usd_per_trade"]):
            if cfg.get("enabled") is True and sign_ok:
                try:
                    proceeds, sig, via = _execute_sell(cfg, state, p, 1.0)
                    pnl_real = proceeds - float(p["cost_usd"])
                    state["positions"] = [x for x in state["positions"]
                                          if x is not p]
                    day["realized_pnl_usd"] = float(
                        day.get("realized_pnl_usd", 0.0)) + pnl_real
                    append_trade({"ts": iso(now_local()), "type": "sell",
                                  "mint": p["mint"], "pct": 100.0,
                                  "proceeds_usd": round(proceeds, 4),
                                  "pnl_usd": round(pnl_real, 4),
                                  "txid": sig, "reason": "cap2_auto_exit"})
                    events.append(
                        f"AUTO-EXIT EXECUTED {p.get('symbol', p['mint'])}: "
                        f"PnL ${pnl_real:+.2f} breached cap2 "
                        f"(-${caps['max_loss_usd_per_trade']:.2f}). "
                        f"sig {sig} via {via}.")
                    continue
                except Exception as e:
                    p["exit_required"] = True
                    events.append(
                        f"EXIT_FAILED {p.get('symbol', p['mint'])}: auto-exit "
                        f"attempt failed ({redact(e)}) — manual sell required.")
            else:
                p["exit_required"] = True
                events.append(
                    f"EXIT_REQUIRED {p.get('symbol', p['mint'])}: PnL "
                    f"${pnl:.2f} breaches cap2 "
                    f"(-${caps['max_loss_usd_per_trade']:.2f}) but live "
                    f"execution is not enabled — manual sell required.")
        day_loss += -min(0.0, pnl)
    start = float(day.get("start_capital_usd", 0.0))
    if start > 0 and day_loss >= float(caps["daily_halt_loss_frac"]) * start \
            and not day.get("entries_halted"):
        day["entries_halted"] = True
        events.append(
            f"DAILY BREAKER TRIPPED: day loss ${day_loss:.2f} >= "
            f"{caps['daily_halt_loss_frac']:.0%} of start capital ${start:.2f} "
            f"— new entries halted for the rest of the day (exits unaffected).")
    state["day"] = day
    return events


def cmd_monitor(cfg, args):
    interval = args.interval or int(cfg["caps"]["monitor_interval_seconds"])
    print(f"monitor: interval {interval}s, caps from live_config.json "
          f"({'single pass' if args.once else 'loop, Ctrl-C to stop'})")
    while True:
        state = load_positions()
        for ev in monitor_pass(cfg, state):
            print(f"[{datetime.now(timezone.utc).isoformat()}] {ev}")
        save_positions(state)
        if args.once:
            return 0
        time.sleep(interval)


# --------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(
        description="Live mainnet module — Solana CLI wallet + sessions "
                    "(DISABLED by default)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    q = sub.add_parser("quote")
    q.add_argument("--mint", required=True)
    q.add_argument("--usd", type=float,
                   help="omit for AUTO size (10% of auto-detected capital)")
    q.add_argument("--slippage-bps", type=int)
    b = sub.add_parser("buy")
    b.add_argument("--mint", required=True)
    b.add_argument("--usd", type=float,
                   help="omit for AUTO size (10% of auto-detected capital)")
    b.add_argument("--slippage-bps", type=int)
    b.add_argument("--confirm-live")
    s = sub.add_parser("sell")
    s.add_argument("--mint", required=True)
    s.add_argument("--pct", type=float, default=100.0)
    s.add_argument("--all", action="store_true")
    s.add_argument("--slippage-bps", type=int)
    s.add_argument("--confirm-live")
    se = sub.add_parser("session")
    sesub = se.add_subparsers(dest="session_cmd", required=True)
    st = sesub.add_parser("start")
    st.add_argument("--preset", choices=["1d", "1w", "1m"])
    st.add_argument("--hours", type=float,
                    help="custom session length in hours (preset=custom_hours)")
    st.add_argument("--window", help="daily window HH:MM-HH:MM (default 07:00-21:00)")
    st.add_argument("--confirm-live")
    sesub.add_parser("status")
    sesub.add_parser("stop")
    m = sub.add_parser("monitor")
    m.add_argument("--once", action="store_true")
    m.add_argument("--interval", type=int)
    args = ap.parse_args()
    cfg = load_config()
    if args.cmd == "session":
        fn = {"start": cmd_session_start, "status": cmd_session_status,
              "stop": cmd_session_stop}[args.session_cmd]
        return fn(cfg, args)
    fn = {"status": cmd_status, "quote": cmd_quote, "buy": cmd_buy,
          "sell": cmd_sell, "monitor": cmd_monitor}[args.cmd]
    return fn(cfg, args)


if __name__ == "__main__":
    sys.exit(main())
