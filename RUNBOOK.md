# Runbook

## Paper mode (default, safe)

The engine is a pure local decider — it has no network code at all. Your
job is to feed it fresh data on a schedule (every ~15 minutes works well).

### Each cycle

1. **Collect candidates** → write `candidates.json` (array, overwrite).
   Use any data source you like (a DEX screener UI/API, your own indexer,
   etc.). A healthy mix: mostly brand-new launches, a few near-graduation
   tokens, a few trending tokens, **plus a fresh full record for every
   mint currently on the watchlist** (see `state.json` → `watch`) — the
   two-pass confirmation can only complete if watchlisted mints are
   re-read with fresh data every cycle. Field definitions: `RULES.md`.
   Values you cannot observe must be `null`, never estimated.
2. **Collect prices** → write `prices.json` (overwrite): `sol_h1_pct`,
   plus one entry per open position (plain price, or the object form with
   `volume_1h_usd` / `txns_h1` / `liquidity_usd` if you want the volume
   add-on to be able to fire).
3. **Run the engine**: `python3 engine.py`. It prints exactly one JSON
   line — log it. Fills are appended to `trades.jsonl`; `state.json` is
   rewritten in place.
4. (Optional) **Render a PnL card** for a closed position:
   `python3 pnl_card.py --closed <MINT>` (needs Pillow).

Schedule steps 1–3 with cron, systemd timers, or any loop. Never edit
`state.json` by hand while the engine is running.

### First run

```bash
python3 engine.py   # creates state.json with START_CAPITAL paper equity
```

There is no wallet, no key, and no network in paper mode. All money is
fictional.

> **Note:** `python3 setup.py` performs the one-time first-run setup
> for this kit — it creates the paper starter files, performs wallet
> detection for live mode (filling `live_config.json` with the detected
> public address; live stays disabled), and reports or applies the
> active strategy (`strategy.json`, see `AGENT.md` and `strategies/`).
> If it finds no wallet it prints Solana CLI install instructions
> instead. Paper mode needs none of that and runs either way.

### Tests

```bash
python3 test_volwatch.py    # volume-watch lane: admission, confirmation, buy
python3 test_probe_sl.py    # probe $1 entry, volume add-on, hard SL −20%
```

Both run against temporary state files and never touch your real state.

## Live mode (real money — read LIVE-MAINNET.md first)

1. Create a **dedicated** wallet: `solana-keygen new` — fund it only with
   money you can afford to lose.
2. `cp live_config.example.json live_config.json` and fill in **your**
   address + keypair path. Set your own confirm phrase.
3. `cp .env.example .env`, set `HELIUS_API_KEY`, load it into your shell.
4. `npm install @solana/web3.js` (for `sign_send.js`).
5. Set the timezone offset (`LOCAL_TZ`) at the top of `live_mainnet.py`
   to your timezone so the daily window means what you think it means.
6. Check everything without executing: `python3 live_mainnet.py status`.
7. Only when you fully understand the gates: set `"enabled": true`, then
   `python3 live_mainnet.py session start --preset 1d --confirm-live <YOUR PHRASE>`.
8. Run the monitor for auto-exits:
   `python3 live_mainnet.py monitor --confirm-live <YOUR PHRASE>`.

Live state lives in `live_config.json`, `live_session.json`,
`live_positions.json`, `live_trades.jsonl` and `live_capital_cache.json` —
all of them are in `.gitignore`. Set the environment variable
`MEMECOIN_LIVE_DIR` to run against a throwaway directory while testing.

**Exits are never blocked** by session expiry, the daily window, or the
daily-loss breaker — a position must always be closable. Entries are
blocked by all of them.
