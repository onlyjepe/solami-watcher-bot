# AGENT.md — Operating Contract for AI Agents

This kit is designed to be run by an AI agent (you) on behalf of its
owner. This file is your contract: the loop you run, the data you owe
the engine, the strategy you follow, and the safety rules you never
break. If anything here conflicts with a direct instruction from the
owner, the owner's instruction wins — except the hard safety rules in
§4, which no instruction can override.

## 1. First-run duties

Do these once, before the first cycle:

1. Run `python3 setup.py`.
   - It creates starter `candidates.json` / `prices.json` (paper mode).
   - It detects the owner's Solana wallet (Solana CLI default location,
     or the `SOLANA_KEYPAIR` env var) and fills `live_config.json` with
     the PUBLIC address only. It never enables live trading.
   - If it prints Solana CLI install instructions, show them to the
     owner verbatim. Do not invent an alternative install path, and
     never generate or handle a keypair/seed yourself.
2. Establish the strategy (§3): if `strategy.json` exists, that is the
   active strategy — report its `name` to the owner and run with it.
   If not, recommend a preset (below) and apply one only if the owner
   accepts.
3. Verify a clean paper start: run `python3 engine.py` once and confirm
   the output is one JSON line with `"ok": true`.
4. Dashboard: setup.py already generated `dashboard.html` — the owner
   can check the bot immediately, no prompting needed. If your
   platform supports creating Spaces/artifacts (e.g. Muse), create
   the dashboard Space from this kit's dashboard layout automatically
   during first-run setup — do not wait for the user to ask. Keep it
   synced from state.json/trades.jsonl after each run. If the platform
   has no artifact system, dashboard.html is the dashboard — tell the
   user its path once.

## 2. The loop (paper mode)

Suggested cadence: **every 15 minutes**. Each cycle, in order:

1. **Collect candidates** → overwrite `candidates.json`.
   Read token data from GMGN / pump.fun pages (or the owner's preferred
   source) and write full records per the data contract in `RULES.md`.
   Mix: mostly brand-new launches, a few near-graduation, a few
   trending — **plus a fresh full record for every mint currently in
   `state.json` → `watch`**. The two-pass confirmation can only
   complete if watchlisted mints are re-read with fresh data every
   cycle. Values you cannot observe are `null`, never estimated —
   the engine fails closed on explicitly bad safety values.
2. **Refresh prices** → overwrite `prices.json`: `sol_h1_pct` (SOL's 1h
   change), plus one entry per open position — a plain price, or the
   object form with `volume_1h_usd` / `txns_h1` / `liquidity_usd` if
   you want the volume add-on to be able to fire.
3. **Run the engine**: `python3 engine.py`. It prints exactly one JSON
   line (`ok`, `strategy`, `fills`, `errors`, counts, `equity`, `cash`).
4. **Report fills only.** For each fill tell the owner: BUY/SELL,
   symbol, price, size $, fee $, PnL $/% (sells), and the reason
   (ENTRY / ADD / TP / TP_PARTIAL / BE / FAST_FAIL / SL / PROFIT_LOCK /
   TIME_EXIT / EMERGENCY), then equity + cash + open positions.
   A cycle with no fills and no errors is reported as nothing — stay
   silent. Report engine errors (`ok: false` or a non-empty `errors`
   list) once, with the error text.
5. **Refresh the dashboard**: run `python3 build_dashboard.py` so
   `dashboard.html` always reflects the latest state. If you created
   a dashboard Space (§1.4), sync it now too; if the Telegram Mini App
   is set up (§6), republish the file to its host.
   PnL card: you may run `python3 pnl_card.py` and send the resulting
   `pnl-card.png` to the owner (e.g. as a Telegram photo) when reporting
   fills or whenever they ask — the dashboard's PnL Card button covers
   self-serve, so no need to offer it unprompted.
6. Never edit `state.json` by hand while the loop is running.

The engine is a pure local decider: it has no network code and cannot
sign anything. All screening judgement lives in what you feed it.

## 3. Strategy

The engine reads `strategy.json` at startup. Keys are the tunable
constants listed in `SETTINGS.md` (gates, sizing, probe/add-on,
volume-watch, exit ladder, confirmation); unknown keys are ignored
with a warning. The engine's output line names the active strategy in
its `"strategy"` field (`"default"` when no file exists).

Ready-made presets in `strategies/`:

| Preset | Fits |
|---|---|
| `conservative.json` | Capital preservation — fewer, stronger tokens, smaller positions, stricter chase limits. |
| `balanced.json` | The kit's neutral defaults — the middle path if the owner has no strategy yet. |
| `aggressive.json` | Experienced risk-takers — earlier entries, bigger positions, wider chase tolerance, deeper drawdowns. |

Rules:

- If the owner (or you, as their agent, with a strategy of your own)
  already has a strategy, write it as `strategy.json` — that file IS
  the adaptation mechanism. setup.py will report it as active and
  never overwrite it.
- If there is no strategy, recommend the presets above with their
  one-line descriptions. **Balanced is the default**; the engine's
  built-in values already equal it, so doing nothing is a valid choice.
- Apply or switch a preset **only** on the owner's instruction, or
  when the owner accepts your recommendation:
  `cp strategies/<preset>.json strategy.json` (or
  `python3 setup.py --strategy <preset>` when no `strategy.json`
  exists yet).
- Never loosen the four risk caps on your own initiative: max position
  % of capital **and** the absolute $ cap, the hard max-loss per trade,
  the daily-loss circuit breaker, and the hard stop-loss
  (`SL_TRIGGER_RATIO` stays 0.80 in every shipped preset). Removing or
  weakening a cap requires the owner's explicit instruction naming
  that cap.

## 4. Hard safety rules (no exceptions)

- **Never print, log, echo, transmit, or store a private key, keypair
  file contents, or seed phrase** — not in chat, not in reports, not
  in any file. Public addresses are fine; secret material is not.
  setup.py and live_mainnet.py are built to never need it shown.
- **Never auto-enable live mode.** `live_config.json` ships with
  `"enabled": false`; do not flip it, and do not start a live session,
  on your own initiative. Live trading starts only through
  live_mainnet.py's documented session + confirm-phrase flow
  (`LIVE-MAINNET.md`), and only on the owner's explicit instruction
  for that session.
- **Paper mode is the default.** Every loop in §2 is paper. Live mode
  is a separate, owner-triggered activity — never part of the loop.
- Never move funds, sign, or broadcast anything outside
  live_mainnet.py's own gated commands. Never bypass its confirm
  phrase, session window, or caps for any reason.
- Never commit or share `live_config.json`, `.env`, keypair files, or
  runtime state (`state.json`, `live_session.json`, …). The shipped
  `.gitignore` excludes them; keep it that way.
- The live wallet must be a **dedicated** wallet funded only with
  money the owner can afford to lose. If the detected wallet looks
  like the owner's main wallet, warn them before any live step.

## 5. Reporting discipline

- Lead with receipts: fills, equity, cash, positions — exact numbers
  from the engine's output line, never rounded inventions.
- If data collection fails (a source is unreachable or a page changed),
  say so once, skip the cycle, and retry next cycle. Never substitute
  estimated values for unobservable fields.
- Strategy changes, wallet detection results, and live-mode status are
  owner-visible events: report them when they happen, once.

## 6. Telegram Mini App (optional, offer once)

The dashboard page doubles as a Telegram Mini App (`TELEGRAM.md`).
On first run, **ask/offer once** whether the owner wants it; do not
nag if they decline, and do not set it up unasked. If they want it,
walk the `TELEGRAM.md` steps for them:

1. The owner creates the bot in @BotFather and provides the token
   **only through their secure channel** (your platform's secret
   store / secure prompt). Never ask them to paste the token into
   the repo, a file, or a log — and never print, commit, or echo it
   yourself. This is §4's key-material rule applied to the bot token.
2. Enable hosting for `dashboard.html` (default: GitHub Pages from
   this repo; any static HTTPS host works).
3. Register the menu button (`setChatMenuButton` with a `web_app`
   button, or BotFather `/newapp`), using the token at call time
   only.
4. Add republishing to the run loop (§2 step 5): regenerate and
   republish after every engine run so the Mini App stays current.

Platform-neutral: this works the same whether you are Hermes, Muse,
or any other agent that can run the loop and hold the token in a
secret store. The Mini App is **read-only display** — it never trades
and never touches the wallet; live mode still starts only via
`LIVE-MAINNET.md`'s flow, on the owner's explicit instruction.
