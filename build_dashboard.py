#!/usr/bin/env python3
"""
build_dashboard.py — render a self-contained dashboard.html from the
bot's local state.

The page carries BOTH modes behind a Paper | Mainnet switch (Paper is
the default view): stat cards, positions, closed trades, the PnL
calendar and the PnL Card all follow the active mode.

Reads (all optional — anything missing or corrupt degrades to a clean
zero-state, never a crash):
  state.json        paper state: cash, equity, open positions
  trades.jsonl      paper fill log; SELL fills are the realized trades
  strategy.json     active strategy name (else "default")
  live_config.json  live config: wallet PUBLIC address + live on/off
  live_session.json live session (preset + ends_at), if one exists
  live_positions.json   live_mainnet.py positions state {positions[]}
  live_trades.jsonl     live fill log ("type": buy/sell, ISO "ts";
                        sells carry pnl_usd — the realized trades)
  live_capital_cache.json  the bot's auto-detected capital cache
                        (capital_usd = mainnet equity, wallet_usd)

Writes dashboard.html next to this script: one file, all CSS inline,
the snapshot baked in at generation time. Re-run it after every engine
cycle to refresh. The page also works as a Telegram Mini App: the only
external request is the official Telegram Web App SDK, and an inline
auto-detect block switches to Mini App mode (ready/expand, Telegram
color scheme, "Connected as …" header) when opened inside Telegram.
Opened anywhere else it is a plain standalone page — the Telegram code
is fully guarded and never required for rendering. See TELEGRAM.md.

Only public data is rendered. A wallet address is public information;
no key material of any kind is ever read or shown here.

Pure Python 3 standard library — no dependencies.
"""

import html
import json
import os
import sys
from datetime import datetime

BASE = os.path.dirname(os.path.abspath(__file__))
STATE_F = os.path.join(BASE, "state.json")
TRADES_F = os.path.join(BASE, "trades.jsonl")
STRATEGY_F = os.path.join(BASE, "strategy.json")
LIVE_CFG_F = os.path.join(BASE, "live_config.json")
LIVE_SESS_F = os.path.join(BASE, "live_session.json")
LIVE_POSITIONS_F = os.path.join(BASE, "live_positions.json")
LIVE_TRADES_F = os.path.join(BASE, "live_trades.jsonl")
LIVE_CAP_F = os.path.join(BASE, "live_capital_cache.json")
OUT_F = os.path.join(BASE, "dashboard.html")


# ---------------------------------------------------------------------------
# tolerant loaders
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


# ---------------------------------------------------------------------------
# formatting helpers
# ---------------------------------------------------------------------------


def esc(v):
    return html.escape("" if v is None else str(v), quote=True)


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


def fmt_price(v):
    v = num(v)
    if v == 0:
        return "0"
    if v >= 1:
        return f"{v:,.4f}".rstrip("0").rstrip(".")
    return f"{v:.6g}"


def fmt_pct(v):
    v = num(v)
    return f"{'+' if v > 0 else ''}{v * 100:,.2f}%"


def fmt_ts(epoch):
    try:
        return datetime.fromtimestamp(float(epoch)).astimezone().strftime(
            "%Y-%m-%d %H:%M")
    except Exception:
        return "—"


def day_of(epoch):
    try:
        return datetime.fromtimestamp(float(epoch)).astimezone().strftime(
            "%Y-%m-%d")
    except Exception:
        return "unknown"


def pnl_class(v):
    v = num(v)
    return "pos" if v > 0 else ("neg" if v < 0 else "flat")


def parse_ts_any(v):
    """Epoch number or ISO-8601 string -> aware datetime, else None.
    Paper fills carry epoch timestamps; live_mainnet.py writes ISO
    strings (live_positions.json / live_trades.jsonl)."""
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        try:
            return datetime.fromtimestamp(float(v)).astimezone()
        except Exception:
            return None
    if isinstance(v, str):
        try:
            dt = datetime.fromisoformat(v.strip())
        except Exception:
            return None
        if dt.tzinfo is None:
            dt = dt.astimezone()
        return dt.astimezone()
    return None


def fmt_ts_any(v):
    dt = parse_ts_any(v)
    return dt.strftime("%Y-%m-%d %H:%M") if dt else "—"


def day_of_any(v):
    dt = parse_ts_any(v)
    return dt.strftime("%Y-%m-%d") if dt else "unknown"


def short_mint(m):
    m = "" if m is None else str(m)
    return m if len(m) <= 13 else m[:4] + "…" + m[-4:]


# ---------------------------------------------------------------------------
# data assembly
# ---------------------------------------------------------------------------


def strategy_name():
    d = load_json(STRATEGY_F)
    if d and isinstance(d.get("name"), str) and d["name"].strip():
        return d["name"].strip()
    return "default"


def _daily_maps(sells, day_fn):
    """Daily realized-PnL rollup + the calendar's baked maps. Only real
    YYYY-MM-DD keys enter the maps (a fill with an unreadable timestamp
    lands in the "unknown" bucket of the daily list and has no cell)."""
    daily = {}
    for f in sells:
        d = day_fn(f.get("ts"))
        slot = daily.setdefault(d, {"count": 0, "pnl": 0.0})
        slot["count"] += 1
        slot["pnl"] += num(f.get("pnl_usd"))
    daily_map = {}
    daily_count = {}
    for d, slot in daily.items():
        if len(d) == 10 and d[4] == "-" and d[7] == "-":
            daily_map[d] = round(slot["pnl"], 4)
            daily_count[d] = slot["count"]
    return daily, daily_map, daily_count


def _base_stats(equity, sells):
    realized = sum(num(f.get("pnl_usd")) for f in sells)
    wins = sum(1 for f in sells if num(f.get("pnl_usd")) > 0)
    # realized % measured against the equity the account started from
    # before those gains — same definition as pnl_card.py
    base = equity - realized
    return {
        "equity": equity,
        "realized": realized,
        "realized_pct": (realized / base) if base > 0 else 0.0,
        "wins": wins,
        "closed_count": len(sells),
        "win_pct": (wins / len(sells)) if sells else 0.0,
    }


def build_paper_model(live_configured):
    state = load_json(STATE_F) or {}
    positions = state.get("positions")
    if not isinstance(positions, list):
        positions = []
    positions = [p for p in positions if isinstance(p, dict)]

    fills = load_trades(TRADES_F)
    sells = [f for f in fills if str(f.get("side", "")).upper() == "SELL"]
    equity = num(state.get("equity"), num(state.get("cash")))
    dm = _base_stats(equity, sells)
    dm["cash"] = num(state.get("cash"))

    pos_rows = []
    for p in positions:
        invested = num(p.get("invested_usd"), num(p.get("cost_usd")))
        inv = fmt_usd(invested)
        if p.get("target_usd") is not None:
            inv += f" / {fmt_usd(p.get('target_usd'))}"
        pos_rows.append({
            "symbol": esc(p.get("symbol")),
            "probe": bool(p.get("probe")),
            "entry": esc(fmt_price(p.get("entry_price"))),
            "size": esc(fmt_usd(p.get("cost_usd"))),
            "invested": esc(inv),
            "opened": esc(fmt_ts(p.get("opened_at"))),
        })
    dm["pos_rows"] = pos_rows

    closed_rows = []
    for f in reversed(sells):
        closed_rows.append({
            "symbol": esc(f.get("symbol")),
            "reason": esc(f.get("reason")),
            "pnl": num(f.get("pnl_usd")),
            "pnl_pct": (num(f.get("pnl_pct"))
                        if f.get("pnl_pct") is not None else None),
            "closed": esc(fmt_ts(f.get("ts"))),
        })
    dm["closed_rows"] = closed_rows

    daily, daily_map, daily_count = _daily_maps(sells, day_of)
    dm["daily_rows"] = sorted(daily.items(), reverse=True)
    dm["daily_map"] = daily_map
    dm["daily_count"] = daily_count
    dm["card_strategy"] = None  # filled by build_model (paper = strategy)
    status = ("Paper trading — simulated funds "
              "(state.json / trades.jsonl).")
    if live_configured:
        status += (" Live mode is configured — open the Mainnet tab "
                   "to view it.")
    dm["status_html"] = f'<div class="mode-note">{esc(status)}</div>'
    return dm


def build_mainnet_model():
    """Mainnet dataset from live_mainnet.py's own state files:
    live_positions.json {positions[], day{}}, live_trades.jsonl
    (records keyed by "type": buy/sell, ISO "ts", pnl_usd on sells),
    live_session.json {preset, ends_at, ...}, live_config.json
    {enabled, wallet.solana_address} and live_capital_cache.json
    {capital_usd, wallet_usd} (the bot's auto-detected capital).
    Anything missing degrades to a clean zero-state."""
    cfg = load_json(LIVE_CFG_F)
    configured = cfg is not None
    wallet = {}
    if configured and isinstance(cfg.get("wallet"), dict):
        wallet = cfg["wallet"]
    address = wallet.get("solana_address") or "(not set)"
    enabled = bool(cfg.get("enabled")) if configured else False

    sess = load_json(LIVE_SESS_F) if configured else None
    if sess:
        sess_text = (f"session: preset {sess.get('preset', '?')}, "
                     f"ends {sess.get('ends_at', '?')}")
    else:
        sess_text = "session: none active"

    pstate = load_json(LIVE_POSITIONS_F) or {}
    positions = pstate.get("positions")
    if not isinstance(positions, list):
        positions = []
    positions = [p for p in positions if isinstance(p, dict)]

    fills = load_trades(LIVE_TRADES_F)
    sells = [f for f in fills
             if str(f.get("type", "")).lower() == "sell"]

    cache = load_json(LIVE_CAP_F)
    if cache is not None:
        equity = num(cache.get("capital_usd"))
        cash = num(cache.get("wallet_usd"))
    else:
        # No capital cache yet: value open positions at the monitor's
        # last mark (or cost); wallet cash is unknown -> 0.
        equity = sum(num(p.get("last_value_usd"), num(p.get("cost_usd")))
                     for p in positions)
        cash = 0.0
    dm = _base_stats(equity, sells)
    dm["cash"] = cash

    pos_rows = []
    for p in positions:
        # live positions carry no per-token entry price; Size is the
        # USD cost basis, the value column shows the monitor's last
        # mark when present, else the cost basis.
        value = p.get("last_value_usd")
        pos_rows.append({
            "symbol": esc(p.get("symbol") or short_mint(p.get("mint"))),
            "probe": False,
            "entry": "—",
            "size": esc(fmt_usd(p.get("cost_usd"))),
            "invested": esc(fmt_usd(value) if value is not None
                            else fmt_usd(p.get("cost_usd"))),
            "opened": esc(fmt_ts_any(p.get("opened_at"))),
        })
    dm["pos_rows"] = pos_rows

    closed_rows = []
    for f in reversed(sells):
        closed_rows.append({
            "symbol": esc(f.get("symbol") or short_mint(f.get("mint"))),
            "reason": esc(f.get("reason") or "sell"),
            "pnl": num(f.get("pnl_usd")),
            "pnl_pct": None,  # live fills do not record a PnL %
            "closed": esc(fmt_ts_any(f.get("ts"))),
        })
    dm["closed_rows"] = closed_rows

    daily, daily_map, daily_count = _daily_maps(sells, day_of_any)
    dm["daily_rows"] = sorted(daily.items(), reverse=True)
    dm["daily_map"] = daily_map
    dm["daily_count"] = daily_count
    dm["card_strategy"] = (f"live · {sess.get('preset')}"
                           if sess and sess.get("preset") else "live")

    if configured:
        dm["status_html"] = (
            "<table>"
            f"<tr><th>Wallet (public address)</th>"
            f'<td class="addr">{esc(address)}</td></tr>'
            f"<tr><th>Live trading</th>"
            f"<td>{'ENABLED' if enabled else 'disabled'}</td></tr>"
            f"<tr><th>Session</th><td>{esc(sess_text)}</td></tr>"
            "</table>")
    else:
        dm["status_html"] = (
            '<div class="mode-note">Live mode is not configured yet '
            "(no live_config.json) — no live session has run. "
            "See LIVE-MAINNET.md.</div>")
    info = {"configured": configured, "address": address}
    return dm, info


def build_model():
    mainnet, live_info = build_mainnet_model()
    paper = build_paper_model(live_info["configured"])
    strat = strategy_name()
    paper["card_strategy"] = strat
    return {
        "generated_at": datetime.now().astimezone().strftime(
            "%Y-%m-%d %H:%M:%S %Z"),
        "strategy": strat,
        "card_date": datetime.now().astimezone().strftime("%d %b %Y"),
        "paper": paper,
        "mainnet": mainnet,
    }


# ---------------------------------------------------------------------------
# rendering
# ---------------------------------------------------------------------------

CSS = """
:root{color-scheme:dark;--bg:#08080f;--surface:#14141f;
--surface-2:#1d1d2c;--text:#f5f3ff;--dim:#a5a3c0;--border:#2b2b40;
--accent:#2dff7a;--accent-dim:#0d3a20;--up:#2dff7a;--pink:#ff3d8a;
--pink-dim:#43102a;--yellow:#ffd60a;--yellow-dim:#3d3205;
--warn-text:#ffd60a;--red:#ff4d5e;--red-dim:#42121a;--down:#ff4d5e;
--amber:#ffb224;--amber-dim:#3a2c10;--radius:16px}
@media (prefers-color-scheme:light){:root:not(.tg){color-scheme:light;
--bg:#f2f2f7;--surface:#ffffff;--surface-2:#e9e7f2;--text:#17171f;
--dim:#4a4a5e;--border:#26263a;--accent:#12873d;--accent-dim:#e9f9ee;
--up:#0b6e2f;--pink:#d81b60;--pink-dim:#fbdcea;--yellow:#c07f00;
--yellow-dim:#faf0d7;--warn-text:#8a4d00;--red:#e03128;
--red-dim:#fdeceb;--down:#c81e2b;--amber:#9a6206;--amber-dim:#f7ecd2}}
html.tg[data-tg-scheme="light"]{color-scheme:light;
--bg:var(--tg-bg,#ffffff);--surface:var(--tg-secondary-bg,#f1f1f4);
--surface-2:var(--tg-bg,#ffffff);--text:var(--tg-text,#17171f);
--dim:var(--tg-hint,#4a4a5e);--border:#17171f;--accent:#12873d;
--accent-dim:#e9f9ee;--up:#0b6e2f;--pink:#d81b60;--pink-dim:#fbdcea;
--yellow:#c07f00;--yellow-dim:#faf0d7;--warn-text:#8a4d00;
--red:#e03128;--red-dim:#fdeceb;--down:#c81e2b;--amber:#9a6206;
--amber-dim:#f7ecd2}
*{box-sizing:border-box}
body{margin:0;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,
Helvetica,Arial,sans-serif;background:var(--bg);color:var(--text)}
.wrap{max-width:960px;margin:0 auto;padding:20px 16px 40px}
header{border-bottom:1px solid var(--border);padding-bottom:12px;
margin-bottom:18px}
h1{font-size:22px;margin:0 0 4px}
.sub{color:var(--dim);font-size:13px}
h2{font-size:16px;margin:26px 0 10px;color:var(--text)}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));
gap:10px}
.card{background:var(--surface);border:2px solid var(--border);
border-radius:var(--radius);padding:14px}
.card:nth-child(1){box-shadow:6px 6px 0 0 var(--pink)}
.card:nth-child(2){box-shadow:6px 6px 0 0 var(--accent)}
.card:nth-child(3){box-shadow:6px 6px 0 0 var(--yellow)}
.card:nth-child(4){box-shadow:6px 6px 0 0 #7c5cff}
.card:nth-child(5){box-shadow:6px 6px 0 0 var(--pink)}
.card .label{font-size:12px;color:var(--dim);text-transform:uppercase;
letter-spacing:.06em}
.card .value{font-size:22px;font-weight:600;margin-top:4px}
table{width:100%;border-collapse:collapse;background:var(--surface);
border:2px solid var(--border);border-radius:var(--radius);
overflow:hidden;font-size:14px}
th,td{padding:9px 12px;text-align:left;border-bottom:1px solid var(--surface-2)}
th{color:var(--dim);font-weight:600;font-size:12px;text-transform:uppercase;
letter-spacing:.05em}
tr:last-child td{border-bottom:none}
td.num,th.num{text-align:right}
.pos{color:var(--up)}.neg{color:var(--down)}.flat{color:var(--dim)}
.badge{display:inline-block;background:var(--yellow-dim);color:
var(--yellow);border:1px solid var(--yellow);border-radius:6px;
font-size:11px;padding:1px 6px;margin-left:6px;vertical-align:middle}
.empty{color:var(--dim);background:var(--surface);border:2px dashed
var(--border);border-radius:var(--radius);padding:16px;font-size:14px}
.addr{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:13px;
word-break:break-all}
.pnlbtn{background:var(--surface);color:var(--text);border:2px solid
var(--border);border-radius:999px;padding:10px 18px;font-size:14px;
cursor:pointer;margin:14px 0 4px}
.pnlbtn:hover{border-color:var(--dim)}
.cal-nav{display:flex;align-items:center;justify-content:space-between;
margin:4px 0 10px}
.cal-title{font-size:15px;font-weight:600;color:var(--text)}
.calbtn{background:var(--surface);color:var(--text);border:2px solid
var(--border);border-radius:999px;padding:7px 14px;font-size:13px;
cursor:pointer}
.calbtn:hover{border-color:var(--dim)}
.cal-grid{display:grid;grid-template-columns:repeat(7,1fr);gap:4px}
.cal-dow{text-align:center;color:var(--dim);font-size:11px;font-weight:600;
text-transform:uppercase;letter-spacing:.05em;padding:4px 0}
.cal-cell{background:var(--surface);border:2px solid var(--border);
border-radius:12px;min-height:56px;padding:5px 6px;overflow:hidden}
.cal-cell.filler{opacity:.45}
.cal-cell.has-pos{background:var(--accent-dim)}
.cal-cell.has-neg{background:var(--red-dim)}
.cal-cell.today{outline:2px solid var(--accent);outline-offset:-2px}
.cal-day{font-size:12px;color:var(--dim)}
.cal-pnl{font-size:12px;font-weight:600;margin-top:3px;word-break:break-all}
.cal-total{margin-top:10px;font-size:14px;color:var(--text)}
.modeswitch{display:grid;grid-template-columns:1fr 1fr;gap:6px;
width:100%;max-width:460px;margin-top:12px;background:var(--surface);
border:2px solid var(--border);border-radius:999px;padding:6px;
box-shadow:4px 4px 0 0 var(--pink)}
.modebtn{background:transparent;color:var(--dim);border:none;
border-radius:999px;padding:8px 10px;font-size:16px;font-weight:900;
text-transform:uppercase;letter-spacing:.02em;cursor:pointer}
#mode-paper.active{background:var(--pink);color:#ffffff}
#mode-mainnet.active{background:var(--accent);color:#04150a}
.mode-status{margin:16px 0 4px}
.mode-note{color:var(--dim);background:var(--surface);border:2px dashed
var(--border);border-radius:var(--radius);padding:12px 14px;
font-size:14px}
footer{margin-top:30px;color:var(--dim);font-size:12px}
"""

# Telegram Mini App auto-detect. Fully guarded: the SDK object is touched
# ONLY inside the detection condition; everything after that goes through
# the local `tg` variable, and every call is wrapped in try/catch. If the
# SDK is blocked, offline, or the page is opened in a normal browser, the
# block returns silently and the page stays a plain standalone dashboard.
TG_SCRIPT = """
<script>
(function () {
  "use strict";
  var tg = null;
  try {
    // Detection + capture on one guarded line: the SDK object is only
    // ever touched when the full detection condition holds.
    if (window.Telegram && Telegram.WebApp && Telegram.WebApp.initData) { tg = Telegram.WebApp; }
  } catch (e) { tg = null; }
  if (!tg) { return; }
  try { tg.ready(); } catch (e) {}
  try { tg.expand(); } catch (e) {}
  var rootEl = document.documentElement;
  rootEl.classList.add("tg");
  var scheme = "dark";
  try { scheme = tg.colorScheme || "dark"; } catch (e) {}
  rootEl.setAttribute("data-tg-scheme",
                      scheme === "light" ? "light" : "dark");
  var tp = {};
  try { tp = tg.themeParams || {}; } catch (e) {}
  function applyVar(name, val) {
    if (val) { try { rootEl.style.setProperty(name, val); } catch (e) {} }
  }
  applyVar("--tg-bg", tp.bg_color);
  applyVar("--tg-secondary-bg", tp.secondary_bg_color);
  applyVar("--tg-text", tp.text_color);
  applyVar("--tg-hint", tp.hint_color);
  var user = null;
  try { user = (tg.initDataUnsafe && tg.initDataUnsafe.user) || null; }
  catch (e) {}
  if (user && user.first_name) {
    var el = document.getElementById("tg-user");
    if (el) {
      el.textContent = "Connected as " + user.first_name;
      el.style.display = "";
    }
  }
})();
</script>
"""


# PnL Card button: draws the SAME standard summary card as pnl_card.py
# on an inline canvas (1200x630, one flat dark background, plain text —
# no images, no external assets) from the ACTIVE mode's stats baked
# into the page, then downloads it as pnl-card.png. Colors are the
# Space's own PnL-card palette (flat bg #0B0E11, green #00FF88, second
# green #16C784, white #F0F4F8, gray #8B949E, line #262C34; the red is
# the Space dashboard's dark --red #FF4D5E). Fully guarded: if canvas
# or the stats are unavailable it returns silently and the page stays
# intact. Works identically in standalone and Telegram Mini App modes.
PNL_SCRIPT = """
<script>
function drawPnlCard() {
  "use strict";
  try {
    var c = document.getElementById("pnl-canvas");
    if (!c || typeof c.getContext !== "function") { return; }
    var x = c.getContext("2d");
    if (!x) { return; }
    var s = window.__PNL_STATS__;
    if (!s) { return; }
    var W = 1200, MX = 64;
    x.fillStyle = "#0B0E11";
    x.fillRect(0, 0, W, 630);
    x.textAlign = "left";
    x.fillStyle = "#F0F4F8";
    x.font = "700 46px Arial, Helvetica, sans-serif";
    x.fillText("Solana Watcher Bot", MX, 102);
    x.textAlign = "right";
    x.fillStyle = "#8B949E";
    x.font = "28px Arial, Helvetica, sans-serif";
    x.fillText(s.date, W - MX, 102);
    x.textAlign = "left";
    x.font = "26px Arial, Helvetica, sans-serif";
    x.fillText("REALIZED PNL", MX, 196);
    var col = s.pnlSign > 0 ? "#00FF88" : (s.pnlSign < 0 ? "#FF4D5E"
                                           : "#8B949E");
    var pctCol = s.pnlSign > 0 ? "#16C784" : col;
    x.fillStyle = col;
    x.font = "700 100px Arial, Helvetica, sans-serif";
    x.fillText(s.pnl, MX, 300);
    x.fillStyle = pctCol;
    x.font = "700 44px Arial, Helvetica, sans-serif";
    x.fillText(s.pnlPct, MX, 366);
    x.fillStyle = "#262C34";
    x.fillRect(MX, 430, W - 2 * MX, 2);
    var stats = [["EQUITY", s.equity], ["WIN RATE", s.winRate],
                 ["OPEN POSITIONS", s.open], ["STRATEGY", s.strategy]];
    var colW = (W - 2 * MX) / stats.length;
    for (var i = 0; i < stats.length; i++) {
      var cx = MX + i * colW;
      x.fillStyle = "#8B949E";
      x.font = "22px Arial, Helvetica, sans-serif";
      x.fillText(stats[i][0], cx, 486);
      x.fillStyle = "#F0F4F8";
      x.font = "700 34px Arial, Helvetica, sans-serif";
      x.fillText(String(stats[i][1]), cx, 528);
    }
    var a = document.createElement("a");
    a.download = "pnl-card.png";
    a.href = c.toDataURL("image/png");
    document.body.appendChild(a);
    a.click();
    a.remove();
  } catch (e) {}
}
</script>
"""


# PnL calendar: a month grid rendered client-side from the ACTIVE
# mode's daily-PnL map inside window.__DATA__ (see the Paper|Mainnet
# switch). Weeks start on Monday (header labelled Mon..Sun). The
# current month shows by default; Prev/Next buttons re-render any
# month from the same map — months without data render all-empty. The
# month total is the sum of the map entries inside the visible month.
# The mode switch re-points the calendar via window.__CAL_SET__.
# Fully guarded: the whole block sits in try/catch, so a calendar
# failure can never break the rest of the page.
CAL_SCRIPT = """
<script>
(function () {
  "use strict";
  try {
    var data = {};
    var counts = {};
    if (window.__DATA__ && window.__DATA__.paper) {
      data = window.__DATA__.paper.daily || {};
      counts = window.__DATA__.paper.dailyCount || {};
    }
    var titleEl = document.getElementById("cal-title");
    var gridEl = document.getElementById("cal-grid");
    var totalEl = document.getElementById("cal-total");
    var prevEl = document.getElementById("cal-prev");
    var nextEl = document.getElementById("cal-next");
    if (!titleEl || !gridEl || !totalEl) { return; }
    var MONTHS = ["January", "February", "March", "April", "May", "June",
                  "July", "August", "September", "October", "November",
                  "December"];
    var DOW = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
    function pad(n) { return (n < 10 ? "0" : "") + n; }
    function key(y, m, d) { return y + "-" + pad(m + 1) + "-" + pad(d); }
    function fmtSigned(v) {
      var sign = v > 0 ? "+" : (v < 0 ? "-" : "");
      var parts = Math.abs(v).toFixed(2).split(".");
      parts[0] = parts[0].replace(/\\B(?=(\\d{3})+(?!\\d))/g, ",");
      return sign + "$" + parts.join(".");
    }
    var now = new Date();
    var todayKey = key(now.getFullYear(), now.getMonth(), now.getDate());
    var viewY = now.getFullYear();
    var viewM = now.getMonth();
    function render() {
      titleEl.textContent = MONTHS[viewM] + " " + viewY;
      var first = new Date(viewY, viewM, 1);
      var offset = (first.getDay() + 6) % 7; // Monday start
      var start = new Date(viewY, viewM, 1 - offset);
      var out = "";
      for (var h = 0; h < 7; h++) {
        out += '<div class="cal-dow">' + DOW[h] + "</div>";
      }
      for (var i = 0; i < 42; i++) {
        var d = new Date(start.getFullYear(), start.getMonth(),
                         start.getDate() + i);
        var k = key(d.getFullYear(), d.getMonth(), d.getDate());
        var has = Object.prototype.hasOwnProperty.call(data, k);
        var v = has ? data[k] : 0;
        var cls = "cal-cell";
        if (d.getMonth() !== viewM) { cls += " filler"; }
        if (k === todayKey) { cls += " today"; }
        if (has && v > 0) { cls += " has-pos"; }
        if (has && v < 0) { cls += " has-neg"; }
        out += '<div class="' + cls + '"><div class="cal-day">' +
               d.getDate() + "</div>";
        if (has) {
          var pc = v > 0 ? "pos" : (v < 0 ? "neg" : "flat");
          var cnt = counts[k] || 0;
          var tip = cnt ? ' title="' + cnt + ' closed trade' +
                          (cnt === 1 ? "" : "s") + '"' : "";
          out += '<div class="cal-pnl ' + pc + '"' + tip + ">" +
                 fmtSigned(v) + "</div>";
        }
        out += "</div>";
      }
      gridEl.innerHTML = out;
      var prefix = viewY + "-" + pad(viewM + 1);
      var total = 0, nClosed = 0;
      for (var kk in data) {
        if (Object.prototype.hasOwnProperty.call(data, kk) &&
            kk.indexOf(prefix) === 0) {
          total += data[kk];
          nClosed += counts[kk] || 0;
        }
      }
      totalEl.textContent = "Month total: " + fmtSigned(total) +
        (nClosed ? " \\u00b7 " + nClosed + " closed" : "");
    }
    if (prevEl) {
      prevEl.addEventListener("click", function () {
        viewM -= 1;
        if (viewM < 0) { viewM = 11; viewY -= 1; }
        render();
      });
    }
    if (nextEl) {
      nextEl.addEventListener("click", function () {
        viewM += 1;
        if (viewM > 11) { viewM = 0; viewY += 1; }
        render();
      });
    }
    // The Paper|Mainnet switch re-points the calendar at the active
    // mode's daily map; the viewed month is kept across switches.
    window.__CAL_SET__ = function (map, cnt) {
      data = map || {};
      counts = cnt || {};
      render();
    };
    render();
  } catch (e) {}
})();
</script>
"""


# Paper|Mainnet switch: swaps the ACTIVE dataset (window.__DATA__)
# into the stat cards, the positions / closed / daily tables, the
# mode-status block, the PnL calendar (via window.__CAL_SET__) and the
# PnL Card stats (window.__PNL_STATS__). All values were pre-formatted
# in Python, so the numbers a mode shows are identical whether rendered
# by Python (initial Paper view) or by this script. Fully guarded.
SWITCH_SCRIPT = """
<script>
(function () {
  "use strict";
  try {
    var D = window.__DATA__;
    if (!D || !D.paper || !D.mainnet) { return; }
    function el(id) { return document.getElementById(id); }
    function cardsHtml(d) {
      var cards = [["Equity", d.equity, ""],
                   ["Cash", d.cash, ""],
                   ["Open positions", String(d.open), ""],
                   ["Realized PnL", d.realized, d.realizedClass],
                   ["Closed trades", d.closedLabel, ""]];
      var out = "";
      for (var i = 0; i < cards.length; i++) {
        out += '<div class="card"><div class="label">' + cards[i][0] +
               '</div><div class="value ' + cards[i][2] + '">' +
               cards[i][1] + "</div></div>";
      }
      return out;
    }
    function positionsHtml(d) {
      if (!d.positions.length) {
        return '<div class="empty">No open positions.</div>';
      }
      var out = "<table><tr><th>Symbol</th>" +
        '<th class="num">Entry avg</th><th class="num">Size</th>' +
        '<th class="num">Invested / Target</th><th>Opened</th></tr>';
      for (var i = 0; i < d.positions.length; i++) {
        var p = d.positions[i];
        var badge = p.probe ? '<span class="badge">PROBE</span>' : "";
        out += "<tr><td>" + p.symbol + badge + '</td><td class="num">' +
               p.entry + '</td><td class="num">' + p.size +
               '</td><td class="num">' + p.invested + "</td><td>" +
               p.opened + "</td></tr>";
      }
      return out + "</table>";
    }
    function closedHtml(d) {
      if (!d.closed.length) {
        return '<div class="empty">No closed trades yet.</div>';
      }
      var out = "<table><tr><th>Symbol</th><th>Exit reason</th>" +
        '<th class="num">PnL</th><th class="num">PnL %</th>' +
        "<th>Closed</th></tr>";
      for (var i = 0; i < d.closed.length; i++) {
        var f = d.closed[i];
        out += "<tr><td>" + f.symbol + "</td><td>" + f.reason +
               '</td><td class="num ' + f.pnlClass + '">' + f.pnl +
               '</td><td class="num ' + f.pnlPctClass + '">' + f.pnlPct +
               "</td><td>" + f.closed + "</td></tr>";
      }
      return out + "</table>";
    }
    function dailyHtml(d) {
      if (!d.dailyRows.length) {
        return '<div class="empty">No daily PnL yet.</div>';
      }
      var out = "<table><tr><th>Date</th>" +
        '<th class="num">Closed</th><th class="num">PnL</th></tr>';
      for (var i = 0; i < d.dailyRows.length; i++) {
        var r = d.dailyRows[i];
        out += "<tr><td>" + r.day + '</td><td class="num">' + r.count +
               '</td><td class="num ' + r.pnlClass + '">' + r.pnl +
               "</td></tr>";
      }
      return out + "</table>";
    }
    function apply(mode) {
      var d = D[mode];
      if (!d) { return; }
      var bp = el("mode-paper"), bm = el("mode-mainnet");
      if (bp) { bp.classList.toggle("active", mode === "paper"); }
      if (bm) { bm.classList.toggle("active", mode === "mainnet"); }
      var sc = el("stat-cards");
      if (sc) { sc.innerHTML = cardsHtml(d); }
      var pb = el("positions-body");
      if (pb) { pb.innerHTML = positionsHtml(d); }
      var cb = el("closed-body");
      if (cb) { cb.innerHTML = closedHtml(d); }
      var db = el("daily-body");
      if (db) { db.innerHTML = dailyHtml(d); }
      var ms = el("mode-status");
      if (ms) { ms.innerHTML = d.statusHtml || ""; }
      window.__PNL_STATS__ = d.card;
      if (window.__CAL_SET__) {
        window.__CAL_SET__(d.daily, d.dailyCount);
      }
    }
    var bp2 = el("mode-paper"), bm2 = el("mode-mainnet");
    if (bp2) {
      bp2.addEventListener("click", function () { apply("paper"); });
    }
    if (bm2) {
      bm2.addEventListener("click", function () { apply("mainnet"); });
    }
    apply("paper");
  } catch (e) {}
})();
</script>
"""


def dataset(dm, card_date):
    """Pre-format one mode's display model into the baked dataset the
    page's scripts consume. All numbers are formatted here, in Python,
    so the client-side switch shows exactly what Python renders."""
    closed = []
    for r in dm["closed_rows"]:
        closed.append({
            "symbol": r["symbol"],
            "reason": r["reason"],
            "pnl": fmt_usd(r["pnl"], signed=True),
            "pnlClass": pnl_class(r["pnl"]),
            "pnlPct": (fmt_pct(r["pnl_pct"])
                        if r["pnl_pct"] is not None else "—"),
            "pnlPctClass": (pnl_class(r["pnl_pct"])
                            if r["pnl_pct"] is not None else "flat"),
            "closed": r["closed"],
        })
    daily_rows = [{
        "day": esc(day),
        "count": slot["count"],
        "pnl": fmt_usd(slot["pnl"], signed=True),
        "pnlClass": pnl_class(slot["pnl"]),
    } for day, slot in dm["daily_rows"]]
    return {
        "equity": fmt_usd(dm["equity"]),
        "cash": fmt_usd(dm["cash"]),
        "open": len(dm["pos_rows"]),
        "realized": fmt_usd(dm["realized"], signed=True),
        "realizedClass": pnl_class(dm["realized"]),
        "closedLabel": (f"{dm['wins']}/{dm['closed_count']} wins"
                        if dm["closed_count"] else "0/0 wins"),
        "positions": dm["pos_rows"],
        "closed": closed,
        "dailyRows": daily_rows,
        "daily": dm["daily_map"],
        "dailyCount": dm["daily_count"],
        "statusHtml": dm["status_html"],
        "card": {
            "equity": fmt_usd(dm["equity"]),
            "pnl": fmt_usd(dm["realized"], signed=True),
            "pnlPct": fmt_pct(dm["realized_pct"]),
            "pnlSign": (1 if dm["realized"] > 0
                        else (-1 if dm["realized"] < 0 else 0)),
            "winRate": (f"{dm['wins']}/{dm['closed_count']} wins "
                        f"({dm['win_pct'] * 100:.1f}%)"),
            "open": str(len(dm["pos_rows"])),
            "strategy": dm["card_strategy"],
            "date": card_date,
        },
    }


def _cards_html(d):
    cards = [
        ("Equity", d["equity"], ""),
        ("Cash", d["cash"], ""),
        ("Open positions", str(d["open"]), ""),
        ("Realized PnL", d["realized"], d["realizedClass"]),
        ("Closed trades", d["closedLabel"], ""),
    ]
    return "".join(
        f'<div class="card"><div class="label">{esc(label)}</div>'
        f'<div class="value {cls}">{esc(value)}</div></div>'
        for label, value, cls in cards)


def _positions_html(d):
    if not d["positions"]:
        return '<div class="empty">No open positions.</div>'
    rows = ""
    for p in d["positions"]:
        badge = '<span class="badge">PROBE</span>' if p["probe"] else ""
        rows += (
            f"<tr><td>{p['symbol']}{badge}</td>"
            f'<td class="num">{p["entry"]}</td>'
            f'<td class="num">{p["size"]}</td>'
            f'<td class="num">{p["invested"]}</td>'
            f"<td>{p['opened']}</td></tr>")
    return (
        "<table><tr><th>Symbol</th><th class=\"num\">Entry avg</th>"
        "<th class=\"num\">Size</th><th class=\"num\">Invested / Target"
        "</th><th>Opened</th></tr>" + rows + "</table>")


def _closed_html(d):
    if not d["closed"]:
        return '<div class="empty">No closed trades yet.</div>'
    rows = ""
    for f in d["closed"]:
        rows += (
            f"<tr><td>{f['symbol']}</td>"
            f"<td>{f['reason']}</td>"
            f'<td class="num {f["pnlClass"]}">{f["pnl"]}</td>'
            f'<td class="num {f["pnlPctClass"]}">{f["pnlPct"]}</td>'
            f"<td>{f['closed']}</td></tr>")
    return (
        "<table><tr><th>Symbol</th><th>Exit reason</th>"
        "<th class=\"num\">PnL</th><th class=\"num\">PnL %</th>"
        "<th>Closed</th></tr>" + rows + "</table>")


def _daily_html(d):
    if not d["dailyRows"]:
        return '<div class="empty">No daily PnL yet.</div>'
    rows = ""
    for r in d["dailyRows"]:
        rows += (
            f"<tr><td>{r['day']}</td>"
            f'<td class="num">{r["count"]}</td>'
            f'<td class="num {r["pnlClass"]}">{r["pnl"]}</td></tr>')
    return (
        "<table><tr><th>Date</th><th class=\"num\">Closed</th>"
        "<th class=\"num\">PnL</th></tr>" + rows + "</table>")


def render(m):
    data = {
        "paper": dataset(m["paper"], m["card_date"]),
        "mainnet": dataset(m["mainnet"], m["card_date"]),
    }
    paper = data["paper"]
    data_json = json.dumps(data).replace("</", "<\\/")
    pnl_json = json.dumps(paper["card"]).replace("</", "<\\/")

    toggle_html = (
        '<div class="modeswitch" role="tablist" aria-label="Mode">'
        '<button class="modebtn active" id="mode-paper" type="button">'
        "Paper</button>"
        '<button class="modebtn" id="mode-mainnet" type="button">'
        "Mainnet</button></div>"
        f"<script>window.__DATA__ = {data_json};</script>")

    calendar_html = (
        '<div class="cal-nav">'
        '<button class="calbtn" id="cal-prev" type="button">'
        "&larr; Prev</button>"
        '<div class="cal-title" id="cal-title"></div>'
        '<button class="calbtn" id="cal-next" type="button">'
        "Next &rarr;</button></div>"
        '<div class="cal-grid" id="cal-grid"></div>'
        '<div class="cal-total" id="cal-total"></div>')

    pnl_html = (
        '<div><button class="pnlbtn" onclick="drawPnlCard()">'
        "Download PnL Card</button></div>"
        '<canvas id="pnl-canvas" width="1200" height="630" '
        'style="display:none"></canvas>'
        f"<script>window.__PNL_STATS__ = {pnl_json};</script>")

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Solana Watcher Bot — Dashboard</title>
<script src="https://telegram.org/js/telegram-web-app.js"></script>
<style>{CSS}</style>
</head>
<body>
<div class="wrap">
<header>
<h1>Solana Watcher Bot</h1>
<div class="sub">Generated {esc(m['generated_at'])} &middot; Strategy:
{esc(m['strategy'])}</div>
<div class="sub" id="tg-user" style="display:none"></div>
{toggle_html}
<div class="mode-status" id="mode-status">{paper['statusHtml']}</div>
</header>
<div class="cards" id="stat-cards">{_cards_html(paper)}</div>
{pnl_html}
<h2>Open positions</h2>
<div id="positions-body">{_positions_html(paper)}</div>
<h2>Closed trades</h2>
<div id="closed-body">{_closed_html(paper)}</div>
<h2>PnL calendar</h2>
{calendar_html}
<h2>Daily PnL</h2>
<div id="daily-body">{_daily_html(paper)}</div>
<footer>Paper &amp; mainnet dashboard — a snapshot baked in at generation
time. Re-run build_dashboard.py to refresh. Not financial advice.</footer>
</div>
{PNL_SCRIPT}
{CAL_SCRIPT}
{SWITCH_SCRIPT}
{TG_SCRIPT}
</body>
</html>
"""


def main():
    model = build_model()
    page = render(model)
    with open(OUT_F, "w") as f:
        f.write(page)
    print(json.dumps({
        "ok": True, "dashboard": OUT_F,
        "positions": len(model["paper"]["pos_rows"]),
        "closed": model["paper"]["closed_count"],
        "realized_pnl_usd": round(model["paper"]["realized"], 4),
        "mainnet_positions": len(model["mainnet"]["pos_rows"]),
        "mainnet_closed": model["mainnet"]["closed_count"],
        "mainnet_realized_pnl_usd": round(model["mainnet"]["realized"], 4),
    }))
    return 0


if __name__ == "__main__":
    sys.exit(main())
