# Strategy Rules

Solana Watcher Bot is a **local decision engine**. It never touches the
network: a separate collector (yours) writes two JSON files, the engine
reads them, decides, and rewrites its own state. All tunables live in
`engine.py` — see `SETTINGS.md` for the full table. The numbers below are
the shipped neutral defaults.

## Data contract

### `candidates.json` — array of candidate objects (rewritten every run)

| Field | Meaning |
|---|---|
| `mint` | Token mint address (unique key) |
| `symbol`, `name` | Display labels |
| `price_usd` | Current price |
| `liquidity_usd`, `mcap_usd` | Pool liquidity / market cap (USD) |
| `age_min` | Token age in minutes (required for the early lane) |
| `price_change_m5_pct`, `price_change_h1_pct` | Price change % over 5m / 1h |
| `holders` | Holder count |
| `top10_pct`, `dev_pct`, `bundler_pct`, `insider_pct` | Distribution / risk percentages |
| `tax_pct` | Buy+sell tax % |
| `is_honeypot` | `true`/`false`/`null` |
| `mint_revoked`, `freeze_revoked` | Authority flags |
| `txns_h1_buys`, `txns_h1_sells` | Transactions over the last hour |
| `volume_1h_usd` | USD volume over the last hour (when available) |
| `source` | Where the candidate came from (free-form label) |

Any field you cannot observe must be `null` — never estimate. Only
explicitly bad values fail the safety gates; unknown fields are skipped
(fail-closed exceptions: the SOL regime check, and the add-on volume check).

### `prices.json` — current prices (rewritten every run)

- `"sol_h1_pct"`: SOL price change % over 1h. `null` blocks all new buys.
- One entry per open position, keyed by mint. Either a plain number (price)
  or an object: `{"price": …, "volume_1h_usd": …, "txns_h1": …,
  "liquidity_usd": …}`. The object form is required for the volume add-on —
  omit fields you cannot observe; the add-on then simply does not fire.

### Outputs

- `state.json` — cash, equity, positions, watchlist, dead mints, day state.
- `trades.jsonl` — one line per fill (BUY/SELL with reason).
- Stdout — exactly one JSON line per run:
  `{"ok", "fills", "errors", "candidates", "passed", "vol_watch_new",
  "vol_watch_active", "positions", "equity", "cash"}`.

## Entry rules

1. **Safety + factor gates** (see SETTINGS.md): liquidity, liquidity/mcap
   ratio, holders, top-10/dev/bundler/insider caps, tax cap,
   honeypot/authority flags, buy-pressure band, transaction floors.
2. **Momentum shape**: no chasing (1h > +300% skip), entries only early
   (1h ≤ +100%), never buy a token already down > 20% in 1h, never buy into
   a live 5m dump (≤ −10%) or a vertical 5m spike (≥ +50%).
3. **Early lane**: tokens aged ≤ 120 min get the lower liquidity floor
   ($5,000 instead of $10,000); every other gate is identical.
4. **Regime**: if SOL is down ≥ 3% in 1h (or unknown), no new buys at all.
5. **Two-pass confirmation**: a mint must pass all gates in **2 separate
   runs**, with the first pass at least **10 minutes** old, before any buy.
   The watchlist tracks candidates between runs (3h TTL).
6. **Volume-watch lane**: a young token (≤ 120 min) with surging volume
   (≥ 300 txns in 1h with buy pressure ≥ 1.0, or 1h USD volume ≥ its
   liquidity), price still in the −20%…+120% 1h band, liquidity ≥ $5,000
   and holders ≥ 25 is admitted to the watchlist at `n=0` even if it fails
   the buy gates — so it is re-read every run and can complete its two
   passes while it is still early. Admission never relaxes the buy gates.
7. **Probe entry**: the first fill of every new position is exactly
   **$1**. The normal size (10% of equity, capped at $75, at most 2% of
   pool liquidity, at most the available cash) is recorded as the
   position's target.
8. **Volume add-on**: on a later run, a probe position is topped up to its
   target exactly once — only if 1h USD volume ≥ its liquidity, 1h
   transactions ≥ 300, and price ≥ 0.80 × average entry. Missing data =
   no add-on.
9. **Dead mints**: a mint that exits via SL or FAST_FAIL once is marked
   dead and never bought again.
10. **Daily circuit breaker**: day loss ≥ 20% of day-start equity halts
    new buys for the rest of the day. Exits are never halted.

## Exit ladder (in order, every run, every position)

1. **EMERGENCY / MAX_LOSS** — unrealized loss beyond −$40: full exit.
2. **SL** — hard stop-loss: price ≤ 0.80 × average entry (−20%): full exit.
3. **FAST_FAIL** — within the first 60 min: price ≤ 88% of entry, or the
   1h buys/sells ratio < 0.8: full exit.
4. **BE** — breakeven stop once peak PnL ≥ +30%.
5. **TP_EARLY** — at +30% net: sell 40%.
6. **TP_PARTIAL** — at +100% net: sell 50%.
7. **TP** — at +300% net: full exit.
8. **PROFIT_LOCK** — armed at +100% peak; exit when PnL retraces to 50%
   of the peak.
9. **TIME_EXIT** — 24h hard cap; 12h if the profit lock never armed.

Simulated costs: 1% fee + 1% slippage on every fill (paper mode).

## Live mode

`live_mainnet.py` is a separate module (the paper engine never imports
it). It executes the same style of strategy on mainnet through Jupiter,
with its own hard caps, a session model (one authorization = one session
with an expiry and a daily window), auto-detected capital, and a
confirm-live phrase on every execution command. It ships **disabled**.
See `LIVE-MAINNET.md`.
