# Live Mainnet Module

`live_mainnet.py` executes trades on Solana mainnet through Jupiter. It is
a standalone module: the paper engine never imports it, and it never
touches the paper state.

**It ships DISABLED.** Nothing can execute until the owner sets
`"enabled": true` in their own `live_config.json`, and every buy/sell
additionally requires the confirm-live phrase from that config.

## Safety design

- **Four hard caps** (in `live_config.json`):
  1. Position size ≤ % of capital **and** ≤ an absolute USD cap.
  2. Hard max loss per trade → automatic exit.
  3. Daily-loss circuit breaker halts **new entries** (never exits).
  4. Seconds-scale monitor interval (default 10s) for auto-exits.
- **Sessions**: one authorization = one session. `session start` writes a
  signed manifest + sha256 (`live_session.json`) with an expiry
  (1d / 1w / 1m / custom hours) and a daily trading window. Entries are
  allowed only inside an active session and inside the window.
  This is bot-enforced authorization in a local file — honestly **not**
  an on-chain session-key program.
- **Auto-detected capital**: the wallet's real SOL balance is read from
  chain and valued via the same Jupiter quote path used for trades;
  capital = wallet USD + open positions' value. Sizing is automatic
  (min of % cap and USD cap). If detection fails and no fresh cache
  exists, buys fail closed; sells are never blocked by a detection
  failure.
- **Exits are never blocked** by session, window, or breaker.
- **Keys**: the Helius API key comes from the `HELIUS_API_KEY`
  environment variable only. The wallet keypair is a Solana CLI keypair
  file loaded in-process by `sign_send.js`; key material is never
  printed, logged, or copied.

## Commands

```
python3 live_mainnet.py status
python3 live_mainnet.py quote   --mint <addr> [--usd N] [--slippage-bps N]
python3 live_mainnet.py buy     --mint <addr> [--usd N] [--confirm-live PHRASE]
python3 live_mainnet.py sell    --mint <addr> (--pct N | --all) [--confirm-live PHRASE]
python3 live_mainnet.py session start --preset 1d|1w|1m [--hours N] [--window HH:MM-HH:MM] --confirm-live PHRASE
python3 live_mainnet.py session status
python3 live_mainnet.py session stop
python3 live_mainnet.py monitor [--once] [--interval N] [--confirm-live PHRASE]
```

Exit codes: 0 ok · 2 refused by a gate · 3 network error · 4 execution
attempted but failed after the gates passed.

## Honest limitations

- A local-file session manifest is only as trustworthy as the machine
  running it. Anyone with shell access to the machine and the keypair
  file controls the wallet. Use a dedicated, minimally funded wallet.
- Memecoins can go to zero between monitor ticks. The caps bound the
  size of a loss; they cannot prevent losses.
- This software is provided as-is, without any warranty. It is not
  financial advice.
