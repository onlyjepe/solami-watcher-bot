# Telegram Mini App — install guide

The kit's `dashboard.html` doubles as a **Telegram Mini App**: the same
page, opened from a chat menu button inside Telegram, auto-detects the
Telegram Web App environment, expands to full height, follows
Telegram's light/dark color scheme, and shows who opened it. Opened in
a normal browser it is simply the standalone dashboard — nothing about
the bot changes.

This guide is written for **an AI agent and its owner** working
together (Hermes, Muse, or any other agent platform — the steps are
platform-neutral). The agent does the mechanical steps; the owner does
exactly two things: create the Telegram bot and hand over its token
through a secure channel.

## What you end up with

- A Telegram bot (e.g. `@YourWatcherBot`) whose chat **menu button**
  opens the live dashboard as a Mini App.
- The dashboard stays current because the agent republishes it after
  every engine run (step 4).

## 1. The owner creates the bot (BotFather)

Owner only:

1. In Telegram, open **@BotFather** → `/newbot` → pick a name and a
   username ending in `bot`.
2. BotFather replies with an **HTTP API token**. Treat it like a
   password.
3. Hand the token to your agent **through your platform's secure
   channel** (secret store / secure prompt — whatever your agent
   platform provides).

> **Token rules, no exceptions:** the token is never written into this
> repo, never committed, never printed in logs or chat transcripts,
> and never stored in any file that syncs. The agent uses it only to
> call `setChatMenuButton` (step 3) and then forgets it / keeps it in
> the platform's secret store.

## 2. Host dashboard.html over HTTPS

Telegram Mini Apps must be served over **HTTPS**. The dashboard is a
single static file, so any static host works.

**Default, zero-cost: GitHub Pages from this very repo**

1. Push this repo to GitHub (the dashboard's runtime files —
   `state.json`, `trades.jsonl`, `live_config.json`, keypairs — are
   already excluded by `.gitignore`; keep it that way).
2. Repo → **Settings → Pages** → *Build and deployment* → Source:
   **Deploy from a branch** → pick your branch and `/ (root)` → Save.
3. After a minute the page is live at
   `https://<your-user>.github.io/<repo>/dashboard.html`.

Alternatives: Netlify, Vercel, Cloudflare Pages, any static web host —
upload `dashboard.html` and note its HTTPS URL.

> **Privacy note:** the hosted page is a public URL. It shows paper
> equity, positions, closed trades, and — only if `live_config.json`
> exists locally at generation time — the live wallet's **public**
> address (public information) and live on/off status. It never
> contains key material. If you don't want the numbers public, use a
> host with access control or an unguessable path, or skip the Mini
> App and just open the local file.

## 3. Register the Mini App on the bot

Two equivalent routes; pick one.

**Route A — BotFather (no code):** @BotFather → `/newapp` → select
your bot → title, description, photo → give the **Web App URL** (the
HTTPS dashboard URL from step 2) → pick a short name. Then set the
menu button: @BotFather → `/mybots` → your bot → **Bot Settings →
Menu Button** → enter the same URL.

**Route B — Bot API (agent runs this once):**

```bash
curl -s "https://api.telegram.org/bot<BOT_TOKEN>/setChatMenuButton" \
  -H "Content-Type: application/json" \
  -d '{
    "menu_button": {
      "type": "web_app",
      "text": "Dashboard",
      "web_app": { "url": "https://<your-user>.github.io/<repo>/dashboard.html" }
    }
  }'
```

`<BOT_TOKEN>` is a placeholder — the agent substitutes the real token
from the secure channel at call time and does not echo it back.

Done: open the bot's chat, tap the **Dashboard** menu button — the
Mini App opens, detects Telegram, and shows the dashboard with a
"Connected as \<your name\>" line in the header.

## 4. Keep it fresh (agent, every run)

The Mini App shows whatever `dashboard.html` was last published — the
data is baked in at generation time. So the agent's loop gains one
step (also in `AGENT.md` §2):

1. `python3 engine.py`
2. `python3 build_dashboard.py`
3. Republish: for GitHub Pages, `git add -f dashboard.html &&
   git commit -m "dashboard" && git push` (the `-f` is needed because
   `dashboard.html` is listed in this kit's `.gitignore` as a runtime
   artifact — force-add it in the *hosting* repo, or publish from a
   separate hosting copy). For other hosts, re-upload the file.

A dashboard that is a cycle or two old is normal — it carries its
"Generated …" timestamp in the header.

## 5. Security notes

- **Read-only.** In this kit the Mini App is display only: no buttons
  that trade, no wallet actions, no inputs. Opening it cannot move
  funds or change the bot.
- **Identity is display-only here.** The "Connected as …" name comes
  from `Telegram.WebApp.initDataUnsafe`, which is **unverified** —
  fine for a greeting, never for authorization. If you ever extend
  the Mini App beyond display, validate `initData` server-side
  (HMAC with the bot token, per Telegram's docs) before trusting the
  identity for anything.
- **The token stays secret** (step 1). If it ever leaks, revoke it in
  @BotFather (`/revoke`) and issue a new one.
- Live trading is untouched by all of this: it still starts only
  through `live_mainnet.py`'s session + confirm-phrase flow
  (`LIVE-MAINNET.md`), never from the Mini App.

## 6. Platforms

Nothing here is tied to one agent platform. Hermes, Muse, or any
agent that can (a) run the loop in `AGENT.md`, (b) hold the bot token
in a secret store, and (c) republish one static file can front the
owner's Telegram chat with the bot and carry this dashboard as its
menu-button Mini App. The same bot identity serves both the chat and
the dashboard.
