# Solana Watcher Bot

A Solana memecoin trading bot with a **paper-trading engine** (pure local
decider, zero network code) and an optional, separately-gated **live
mainnet module**. It screens new launches, confirms them twice before
buying, enters with a $1 probe, adds only on proven volume, and exits on a
hard −20% stop-loss plus a take-profit ladder.

> **Not financial advice.** Memecoins are extremely risky and most go to
> zero. Paper mode uses fictional money. Live mode uses real money and
> can lose all of it. See the safety warnings below.

## Features

- **Two-pass confirmation** — a token must pass every gate in 2 separate
  runs, ≥ 10 minutes apart, before any buy. Single-snapshot rugs don't
  get in.
- **Probe entry ($1 first)** — every new position starts as a $1 test
  buy. The full size is only added later, once, if the volume proves
  real (1h volume ≥ liquidity, ≥ 300 txns/h, price still above −20%).
- **Hard stop-loss −20%** — price at or below 80% of average entry exits
  the whole position, checked before every take-profit rule.
- **Volume-watch lane** — young tokens with exploding volume but no price
  run yet are watchlisted early and re-read every cycle, so confirmation
  can complete while they are still early.
- **Early lane** — tokens ≤ 120 minutes old get a lower liquidity floor;
  all other gates identical.
- **Full exit ladder** — max-loss $ cap, fast-fail, breakeven stop, early
  TP (+30% → sell 40%), partial TP (+100% → sell 50%), full TP (+300%),
  profit lock, time exits.
- **Risk guards** — position = 10% of equity with a $75 absolute cap and
  a 2%-of-liquidity cap; daily-loss circuit breaker (−20%); a mint that
  fails once is never re-bought.
- **Live module safety** — ships disabled; four hard caps, session-based
  authorization with expiry + daily window, auto-detected capital,
  confirm-live phrase on every execution, exits never blocked.

## How it works

```
your collector ──► candidates.json ──┐
                 └► prices.json ─────┴─► engine.py ──► state.json / trades.jsonl
```

The engine imports no network modules — it *cannot* call an API or sign
anything. You feed it data from any source you trust; the field contract
is documented in `RULES.md`.

## First run

```bash
python3 setup.py
```

One command prepares everything:

- **Paper mode** is made runnable out of the box (starter
  `candidates.json` / `prices.json`; the engine creates `state.json`
  on its first run). No wallet is needed for paper mode.
- **Wallet auto-detection** — setup looks for your own Solana wallet
  (the `SOLANA_KEYPAIR` env var, then the Solana CLI default
  `~/.config/solana/id.json`, then your Solana CLI configuration). If
  one is found, it prints the detected **public address** and generates
  `live_config.json` with your wallet filled in. Live trading stays
  **disabled** — it can only start later through the session +
  confirm-phrase flow in `LIVE-MAINNET.md`.
- **No wallet found?** Setup prints the official Solana CLI install
  instructions (`solana-keygen new` for a dedicated wallet) and exits
  gracefully — paper mode still works.
- **Strategy** — if you already have a `strategy.json`, setup reports
  it as active and leaves it untouched. Otherwise it recommends the
  three presets in `strategies/` (Balanced = the neutral defaults)
  and copies nothing unless you choose:
  `python3 setup.py --strategy conservative|balanced|aggressive`.

Your keypair file is only ever read to derive its public address.
Private-key material is never printed, logged, or copied anywhere.

## Quickstart (paper mode)

```bash
# 1. Feed it data: write candidates.json + prices.json (see RULES.md)
# 2. Run the engine (creates state.json on first run)
python3 engine.py

# 3. Run the tests
python3 test_volwatch.py
python3 test_probe_sl.py

# 4. Optional: PnL card for a closed position (needs Pillow)
python3 pnl_card.py --closed <MINT>
```

Run steps 1–2 on a schedule (e.g. every 15 minutes) with cron or a loop —
see `RUNBOOK.md`.

## Run it with your own agent

This kit is built to be operated by **your own AI agent** in a fully
automatic loop — collect candidates → refresh prices → run the engine
→ report fills. The agent's operating contract is **`AGENT.md`**: the
loop, the first-run duties, the reporting discipline, and the hard
safety rules (never expose key material, never auto-enable live mode,
paper is the default).

**Strategy adaptation:** the engine reads `strategy.json` at startup
and overrides its tunables (the `SETTINGS.md` table) by name. If your
agent has its own strategy, it writes that file — the kit adapts to
it. If you have none, the agent can offer the shipped presets in
`strategies/` — `conservative`, `balanced` (the neutral defaults), and
`aggressive` — and apply one only with your OK. The engine's output
line names the active strategy in its `"strategy"` field.

## Dashboard

You never have to ask for a dashboard — it is **auto-created at
install**: `setup.py` generates `dashboard.html` (a zero-state page is
fine), and `python3 build_dashboard.py` refreshes it from
`state.json` / `trades.jsonl` after every engine run (agents do this
as part of the loop — see `AGENT.md`). It is a single self-contained
file; just open it in a browser. It shows equity, cash, open
positions, closed trades with exit reasons and PnL, daily PnL, a
**PnL calendar** (month grid of daily realized PnL with Prev/Next
month navigation and a month total), the
active strategy name, and — if live mode is configured — the wallet's
public address and live on/off status. A **Paper | Mainnet** switch
at the top swaps every section — stat cards, tables, calendar and
the PnL Card — between the paper state and the live bot's own state
files (`live_positions.json`, `live_trades.jsonl`, capital cache);
Paper is the default view.

**PnL card:** the dashboard has a **Download PnL Card** button that
renders the bot's standard summary card (equity, realized PnL $/%,
win rate, open positions, strategy, date) as a `pnl-card.png` —
plain design, one flat dark background, no images. The same card can
be generated from the command line with `python3 pnl_card.py` (needs
Pillow), e.g. for an agent to send as a Telegram photo.

On platforms with a Space/artifact system (e.g. Muse), the agent
creates the dashboard Space automatically during first-run setup and
keeps it synced — see `AGENT.md` §1.

**Telegram Mini App:** the same `dashboard.html` also works as a
Telegram Mini App — host it over HTTPS, point a bot's menu button at
it, and it auto-detects Telegram (full-height, Telegram color scheme).
Full walkthrough: **`TELEGRAM.md`**.

**Theme:** the standalone page uses the kit's own Space theme (dark
by default, light via your OS `prefers-color-scheme`); in Telegram
Mini App mode it follows Telegram's own theme instead.

## Live mode (real money)

Live trading is **off by default** and lives in `live_mainnet.py`:

```bash
cp live_config.example.json live_config.json   # or let setup.py generate it from your detected wallet
cp .env.example .env                           # set HELIUS_API_KEY
npm install @solana/web3.js                    # for the signing helper
python3 live_mainnet.py status                 # read-only check
```

Full instructions and the safety model: `RUNBOOK.md` + `LIVE-MAINNET.md`.

## Settings

Every tunable is a constant in `engine.py` (live caps live in
`live_config.json`). The shipped values are neutral defaults — the full
table with explanations is in `SETTINGS.md`. The strategy itself is
specified in `RULES.md`.

## Safety warnings

- **Use a dedicated wallet** for live mode, funded only with money you
  can afford to lose. Never point this at your main wallet.
- **Never commit** your `live_config.json`, `.env`, keypair files, or
  runtime state — the shipped `.gitignore` already excludes them; keep
  it that way.
- The caps bound position size and per-trade loss; they **cannot**
  prevent losses, especially on tokens that gap to zero between checks.
- Software is provided "as is", without warranty of any kind (MIT).

## License

MIT — see `LICENSE`.
