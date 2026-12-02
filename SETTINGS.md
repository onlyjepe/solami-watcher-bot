# Settings

All strategy tunables are constants at the top of `engine.py`. The values
below are the **neutral defaults** shipped with this repo — they are a sane
starting point, not a promise of profit. Tune them to your own risk
tolerance and re-run the tests after changing anything.

Any of these values can also be overridden **by name** in a `strategy.json`
file next to `engine.py` — the engine loads it at startup, ignores unknown
keys with a warning, and reports the active strategy name in its output.
Ready-made presets live in `strategies/` (`balanced.json` is exactly the
table below); see `AGENT.md` §3 for how they are applied.

## Sizing & risk (paper engine)

| Constant | Default | What it does |
|---|---|---|
| `START_CAPITAL` | 100.0 | Starting paper equity (USD) for a fresh `state.json` |
| `SIZE_PCT` | 0.10 | Position target size = 10% of current equity |
| `MAX_POS_USD` | 75.0 | Absolute cap per position (USD) |
| `MAX_LOSS_USD` | 40.0 | Hard exit: unrealized loss beyond −$40 sells the position in full |
| `MAX_LIQ_PCT` | 0.02 | Position may not exceed 2% of the pool's liquidity |
| `MAX_POSITIONS` | 5 | Max simultaneous open positions |
| `MAX_BUYS_RUN` | 2 | Max new buys per engine run |
| `MAX_BUYS_DAY` | 10 | Max new buys per day |
| `DAILY_HALT_LOSS` | 0.20 | Daily-loss circuit breaker: day loss ≥ 20% of day-start equity halts new buys |
| `FEE_PCT` | 0.01 | Simulated fee per fill (1%) |
| `SLIP_PCT` | 0.01 | Simulated slippage per fill (1%) |

## Probe entry & volume add-on

| Constant | Default | What it does |
|---|---|---|
| `PROBE_USD` | 1.0 | First fill of every new position is exactly $1 (a test buy) |
| `ADD_MIN_VOL_LIQ` | 1.0 | Add-on requires `volume_1h_usd` ≥ 1.0 × liquidity |
| `ADD_MIN_TXNS_H1` | 300 | Add-on requires ≥ 300 transactions in the last hour |
| `ADD_MIN_PRICE_RATIO` | 0.80 | Add-on requires price ≥ 0.80 × average entry (never average down into the stop) |

The add-on tops a probe position up to its recorded `target_usd` (the normal
sizing result) exactly once, only when **all three** conditions hold on fresh
data. Missing volume fields = no add-on (fail-closed).

## Buy gates

| Constant | Default | What it does |
|---|---|---|
| `MIN_LIQUIDITY` | 10000 | Liquidity floor (USD), standard lane |
| `MIN_LIQ_EARLY` | 5000 | Liquidity floor (USD), early lane (age ≤ `EARLY_AGE_MAX_MIN`) |
| `EARLY_AGE_MAX_MIN` | 120 | Early-lane window: token age in minutes |
| `MIN_LIQ_MCAP_RATIO` | 0.02 | Liquidity must be ≥ 2% of market cap |
| `MIN_HOLDERS` | 100 | Minimum holder count |
| `MAX_TOP10` | 50.0 | Max % of supply held by the top 10 wallets |
| `MAX_DEV` | 10.0 | Max % held by the developer wallet |
| `MAX_BUNDLER` | 30.0 | Max % flagged as bundler-held |
| `MAX_INSIDER` | 30.0 | Max % flagged as insider-held |
| `MAX_TAX` | 5.0 | Max buy+sell tax % |
| `MIN_PRESSURE` | 1.0 | Min buys/sells ratio over 1h |
| `MAX_PRESSURE` | 3.0 | Buys/sells above this = one-sided frenzy, rejected |
| `MIN_TXNS_H1_TOTAL` | 500 | Min total 1h transactions (when the field is present) |
| `MIN_TXN_BUYS_H1` | 20 | Min 1h buys (when the field is present) |
| `ANTI_CHASE_H1` | 300.0 | 1h change above +300% → skip (do not chase) |
| `EARLY_MAX_H1` | 100.0 | Entries only while 1h change ≤ +100% (early, not late) |
| `MAX_DOWN_H1` | −20.0 | 1h change below −20% → never buy |
| `MAX_DROP_M5` | −10.0 | 5m change ≤ −10% = actively rolling over → skip |
| `MAX_SPIKE_M5` | +50.0 | 5m change ≥ +50% = vertical candle → skip |
| `REGIME_SOL_H1_BLOCK` | −3.0 | SOL 1h change ≤ −3% (or unknown) blocks all new buys |

Only **explicitly bad** values fail a gate; a missing (`null`) field does not
auto-fail, except where noted (the SOL regime check fails closed).

## Two-pass confirmation & watchlist

| Constant | Default | What it does |
|---|---|---|
| `CONFIRM_PASSES` | 2 | A mint must pass the gates in 2 separate runs before any buy |
| `CONFIRM_MIN_AGE_SEC` | 600 | The first pass must be ≥ 10 minutes old before the buy |
| `WATCH_TTL_SEC` | 10800 | Watch entries not re-passed within 3h are pruned |
| `DEAD_FAILS` | 1 | After 1 SL/FAST_FAIL exit, a mint is marked dead and never re-bought |

## Volume-watch lane

| Constant | Default | What it does |
|---|---|---|
| `VOL_WATCH_MAX_AGE_MIN` | 120 | Only tokens ≤ 120 min old can be volume-watched |
| `VOL_WATCH_MIN_TXNS_H1` | 300 | 1h transactions that count as a volume surge |
| `VOL_WATCH_MIN_VOL_LIQ` | 1.0 | …or `volume_1h_usd` ≥ 1.0 × liquidity qualifies |
| `VOL_WATCH_MIN_LIQ` | 5000 | Minimum liquidity (USD) for watch admission |
| `VOL_WATCH_MIN_HOLDERS` | 25 | Minimum holders for watch admission |

Admission puts the token on the watchlist at `n=0`; it changes **nothing**
about the buy gates — a buy still needs the full two-pass confirmation.

## Exit ladder (checked in this order every run)

| Constant | Default | What it does |
|---|---|---|
| `SL_TRIGGER_RATIO` | 0.80 | **Hard stop-loss −20%**: price ≤ 0.80 × avg entry → full exit (SL) |
| `FAST_FAIL_AGE_MIN` | 60 | Fast-fail only applies in the first 60 minutes |
| `FAST_FAIL_DROP` | 0.88 | Price ≤ 88% of entry within 60 min → FAST_FAIL exit |
| `FAST_FAIL_RATIO` | 0.8 | …or 1h buys/sells ratio < 0.8 within 60 min → FAST_FAIL |
| `BE_ARM` | 0.30 | Peak net PnL ≥ +30% arms the breakeven stop |
| `TP_EARLY_AT` / `TP_EARLY_FRAC` | 0.30 / 0.40 | At +30% net, sell 40% |
| `TP_PARTIAL_AT` / `TP_PARTIAL_FRAC` | 1.0 / 0.50 | At +100% net, sell 50% |
| `TP_NET` | 3.0 | At +300% net, sell everything |
| `PL_ARM` / `PL_RETRACE` | 1.0 / 0.50 | Profit lock arms at +100% peak; exit when PnL retraces to 50% of peak |
| `TIME_EXIT_H` | 24 | Hard time exit after 24h |
| `TIME_EXIT_UNARMED_H` | 12 | Time exit after 12h if the profit lock never armed |

## Live mode (`live_config.json`)

Live caps mirror the same ideas: max position % of capital (10%) **and** an
absolute USD cap ($75), max loss per trade ($40) with auto-exit, a daily-loss
circuit breaker (20%), and a 10-second monitor interval. Capital is
auto-detected from the wallet's real balance — never typed in. See
`live_config.example.json` and `LIVE-MAINNET.md`.
