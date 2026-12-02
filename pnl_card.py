#!/usr/bin/env python3
"""
pnl_card.py — the standard PnL summary card for the Solana Watcher Bot.

Renders ONE summary card (1200x630 PNG) with a plain, flat dark
background — no background images, no glow effects, no external assets
(system fonts only). This is the same card the dashboard's "PnL Card"
button draws in the browser; both use identical stats and definitions.

Stats (identical to build_dashboard.py):
  equity          state.json "equity" (fallback: "cash")
  realized PnL    sum of pnl_usd over all SELL fills in trades.jsonl
  realized %      realized / (equity - realized) — i.e. measured against
                  the equity the account started from before those gains
  win rate        SELL fills with pnl_usd > 0, out of all SELL fills
  open positions  len(state.json "positions")

Reads ONLY the bot's own records in this directory (state.json,
trades.jsonl, strategy.json). Anything missing or corrupt degrades to
a zero-state card — it never crashes, so it is safe to call from hooks.

Usage:
  python3 pnl_card.py              write pnl-card.png here, print its path
  python3 pnl_card.py --out PATH   write to PATH instead

Legacy flags from the per-token card era (--all, --token, --closed) are
still accepted so existing hooks and docs keep working; they render the
same standard summary card.

Needs Pillow (the dashboard itself needs no dependencies).
"""

import argparse
import json
import os
import sys
from datetime import datetime

from PIL import Image, ImageDraw, ImageFont

BASE = os.path.dirname(os.path.abspath(__file__))
STATE_F = os.path.join(BASE, "state.json")
TRADES_F = os.path.join(BASE, "trades.jsonl")
STRATEGY_F = os.path.join(BASE, "strategy.json")
OUT_F = os.path.join(BASE, "pnl-card.png")

W, H = 1200, 630
# The Space's own PnL-card palette (flat, always dark — no images, no
# effects): bg / green / second green / white / gray / line. The red is
# the Space dashboard's dark --red; its card palette defines no red.
BG = (11, 14, 17)            # #0B0E11 — one flat color, nothing else
WHITE = (240, 244, 248)      # #F0F4F8
GRAY = (139, 148, 158)       # #8B949E
GREEN = (0, 255, 136)        # #00FF88
GREEN_DIM = (22, 199, 132)   # #16C784
RED = (255, 77, 94)          # #FF4D5E
LINE = (38, 44, 52)          # #262C34
MX = 64                      # left/right margin

FONT_CANDIDATES_BOLD = [
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
]
FONT_CANDIDATES_REG = [
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
]


def _font(cands, size):
    for p in cands:
        if os.path.exists(p):
            return ImageFont.truetype(p, size)
    return ImageFont.load_default()


def fit_font(cands, text, max_width, start_size, min_size=20):
    size = start_size
    probe = ImageDraw.Draw(Image.new("RGB", (8, 8)))
    while size > min_size:
        f = _font(cands, size)
        if probe.textlength(text, font=f) <= max_width:
            return f
        size -= 4
    return _font(cands, min_size)


# ---------------------------------------------------------------------------
# data — same definitions as build_dashboard.py
# ---------------------------------------------------------------------------


def load_json(path):
    try:
        with open(path) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else None
    except Exception:
        return None


def load_trades(path):
    rows = []
    try:
        with open(path) as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    d = json.loads(line)
                except Exception:
                    continue
                if isinstance(d, dict):
                    rows.append(d)
    except Exception:
        pass
    return rows


def num(v, default=0.0):
    try:
        if v is None or isinstance(v, bool):
            return default
        return float(v)
    except Exception:
        return default


def build_stats():
    state = load_json(STATE_F) or {}
    positions = state.get("positions")
    if not isinstance(positions, list):
        positions = []
    fills = load_trades(TRADES_F)
    sells = [f for f in fills if str(f.get("side", "")).upper() == "SELL"]
    realized = sum(num(f.get("pnl_usd")) for f in sells)
    wins = sum(1 for f in sells if num(f.get("pnl_usd")) > 0)
    equity = num(state.get("equity"), num(state.get("cash")))
    base = equity - realized
    realized_pct = (realized / base) if base > 0 else 0.0
    strat = load_json(STRATEGY_F) or {}
    name = strat.get("name")
    return {
        "equity": equity,
        "realized": realized,
        "realized_pct": realized_pct,
        "wins": wins,
        "closed": len(sells),
        "win_pct": (wins / len(sells)) if sells else 0.0,
        "open": len(positions),
        "strategy": name.strip() if isinstance(name, str) and name.strip()
                    else "default",
        "date": datetime.now().astimezone().strftime("%d %b %Y"),
    }


# ---------------------------------------------------------------------------
# formatting — mirrors build_dashboard.py
# ---------------------------------------------------------------------------


def fmt_usd(v, signed=False):
    v = num(v)
    sign = ""
    if signed:
        sign = "+" if v > 0 else ("-" if v < 0 else "")
        v = abs(v)
    elif v < 0:
        sign = "-"
        v = abs(v)
    return f"{sign}${v:,.2f}"


def fmt_pct(frac):
    v = num(frac)
    return f"{'+' if v > 0 else ''}{v * 100:,.2f}%"


def pnl_color(v):
    v = num(v)
    return GREEN if v > 0 else (RED if v < 0 else GRAY)


# ---------------------------------------------------------------------------
# drawing — plain flat card, no effects
# ---------------------------------------------------------------------------


def draw_card(s):
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)

    # header: bot name left, date right
    tf = _font(FONT_CANDIDATES_BOLD, 46)
    d.text((MX, 52), "Solana Watcher Bot", font=tf, fill=WHITE)
    df = _font(FONT_CANDIDATES_REG, 28)
    dw = d.textlength(s["date"], font=df)
    d.text((W - MX - dw, 64), s["date"], font=df, fill=GRAY)

    # realized PnL hero
    lf = _font(FONT_CANDIDATES_REG, 26)
    d.text((MX, 168), "REALIZED PNL", font=lf, fill=GRAY)
    color = pnl_color(s["realized"])
    pnl_txt = fmt_usd(s["realized"], signed=True)
    pf = fit_font(FONT_CANDIDATES_BOLD, pnl_txt, W - 2 * MX, 100)
    d.text((MX, 208), pnl_txt, font=pf, fill=color)
    xf = _font(FONT_CANDIDATES_BOLD, 44)
    pct_color = GREEN_DIM if s["realized"] > 0 else color
    d.text((MX, 330), fmt_pct(s["realized_pct"]), font=xf, fill=pct_color)

    # divider
    d.line([MX, 430, W - MX, 430], fill=LINE, width=2)

    # stats row
    win_txt = (f"{s['wins']}/{s['closed']} wins "
               f"({s['win_pct'] * 100:.1f}%)")
    stats = [
        ("EQUITY", fmt_usd(s["equity"])),
        ("WIN RATE", win_txt),
        ("OPEN POSITIONS", str(s["open"])),
        ("STRATEGY", s["strategy"]),
    ]
    col_w = (W - 2 * MX) / len(stats)
    lab_f = _font(FONT_CANDIDATES_REG, 22)
    for i, (lab, val) in enumerate(stats):
        x = MX + i * col_w
        d.text((x, 466), lab, font=lab_f, fill=GRAY)
        vf = fit_font(FONT_CANDIDATES_BOLD, val, col_w - 16, 34, min_size=18)
        d.text((x, 502), val, font=vf, fill=WHITE)

    return img


def main():
    ap = argparse.ArgumentParser(
        description="Standard PnL summary card (plain, no background)")
    ap.add_argument("--out", metavar="PATH",
                    help="output PNG path (default: pnl-card.png here)")
    # legacy per-token flags: accepted, render the summary card
    ap.add_argument("--all", action="store_true",
                    help="(legacy) same as a plain run")
    ap.add_argument("--token", metavar="SYMBOL",
                    help="(legacy) same as a plain run")
    ap.add_argument("--closed", metavar="MINT",
                    help="(legacy) same as a plain run")
    args = ap.parse_args()

    out = args.out or OUT_F
    draw_card(build_stats()).save(out, "PNG")
    print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
