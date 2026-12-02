#!/usr/bin/env python3
"""
setup.py — first-run setup for Solana Watcher Bot.

Run once after cloning:

    python3 setup.py [--strategy conservative|balanced|aggressive]

What it does:
  1. Makes paper mode runnable out of the box: creates starter
     candidates.json ([]) and prices.json ({}) if they are missing.
     (state.json is created by engine.py itself on its first run.)
  2. Looks for YOUR OWN Solana wallet, in this order:
       a. the SOLANA_KEYPAIR environment variable (path to a keypair file)
       b. ~/.config/solana/id.json  (the Solana CLI default location)
       c. the keypair path configured in the Solana CLI, when the
          `solana` CLI is installed (also used to cross-check the address)
     A keypair file counts only if it parses as a JSON array of 64 numbers
     (Solana CLI format: 32-byte seed followed by the 32-byte public key)
     or 32 numbers (a bare seed, whose public key is derived here).
  3. If a wallet is found, it generates live_config.json from
     live_config.example.json with YOUR wallet address + keypair path
     filled in. Live trading stays DISABLED (enabled: false) — it can
     only ever start through live_mainnet.py's own session +
     confirm-phrase flow. See LIVE-MAINNET.md.
  4. If no wallet is found, it prints Solana CLI install instructions
     and exits gracefully — paper mode is still fully set up.
  5. Strategy: if strategy.json already exists it is reported as the
     active strategy and left untouched. Otherwise the three presets in
     strategies/ are recommended (Balanced = the neutral defaults).
     NOTHING is copied unless you choose one, either here with
     --strategy <name> or by copying a preset to strategy.json yourself.
     An existing strategy.json is never overwritten.
  6. Generates dashboard.html (via build_dashboard.py) so the bot can
     be monitored from the very first minute — a zero-state dashboard
     is fine. A dashboard failure never fails setup.

SECURITY: this script reads a keypair file ONLY to derive its PUBLIC
address. Private-key material is never printed, logged, copied, or sent
anywhere. Pure Python 3 standard library — no dependencies.
"""

import hashlib
import json
import os
import shutil
import subprocess
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
EXAMPLE_F = os.path.join(BASE, "live_config.example.json")
CONFIG_F = os.path.join(BASE, "live_config.json")
CAND_F = os.path.join(BASE, "candidates.json")
PRICE_F = os.path.join(BASE, "prices.json")
STRATEGY_F = os.path.join(BASE, "strategy.json")
STRATEGIES_DIR = os.path.join(BASE, "strategies")
PRESET_NAMES = ("conservative", "balanced", "aggressive")
DEFAULT_KP = os.path.join(os.path.expanduser("~"), ".config", "solana", "id.json")
DEFAULT_KP_DISPLAY = "~/.config/solana/id.json"

# ---------------------------------------------------------------------------
# base58 (Bitcoin/Solana alphabet) — implemented inline, stdlib only
# ---------------------------------------------------------------------------

_B58_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def b58encode(data):
    """Encode bytes to base58. Leading zero bytes become leading '1's."""
    n = int.from_bytes(data, "big")
    out = ""
    while n > 0:
        n, r = divmod(n, 58)
        out = _B58_ALPHABET[r] + out
    pad = 0
    for byte in data:
        if byte == 0:
            pad += 1
        else:
            break
    return "1" * pad + out


# ---------------------------------------------------------------------------
# ed25519 public-key derivation from a 32-byte seed (RFC 8032 reference math,
# pure Python — only needed for bare 32-byte seed files; 64-byte Solana CLI
# keypair files already carry the public key in their second half)
# ---------------------------------------------------------------------------

_Q = 2 ** 255 - 19
_D = (-121665 * pow(121666, _Q - 2, _Q)) % _Q


def _xrecover(y):
    xx = (y * y - 1) * pow(_D * y * y + 1, _Q - 2, _Q) % _Q
    x = pow(xx, (_Q + 3) // 8, _Q)
    if (x * x - xx) % _Q != 0:
        x = (x * pow(2, (_Q - 1) // 4, _Q)) % _Q
    if x % 2 != 0:
        x = _Q - x
    return x


_BY = (4 * pow(5, _Q - 2, _Q)) % _Q
_B = (_xrecover(_BY), _BY)


def _edwards(P, Q):
    x1, y1 = P
    x2, y2 = Q
    t = _D * x1 * x2 * y1 * y2 % _Q
    x3 = (x1 * y2 + x2 * y1) * pow(1 + t, _Q - 2, _Q) % _Q
    y3 = (y1 * y2 + x1 * x2) * pow(1 - t, _Q - 2, _Q) % _Q
    return x3, y3


def _scalarmult(P, e):
    Q = (0, 1)
    while e > 0:
        if e & 1:
            Q = _edwards(Q, P)
        P = _edwards(P, P)
        e >>= 1
    return Q


def ed25519_pubkey_from_seed(seed32):
    """Derive the 32-byte ed25519 public key for a 32-byte seed."""
    h = hashlib.sha512(seed32).digest()
    a = 2 ** 254 + sum(2 ** i * ((h[i // 8] >> (i % 8)) & 1)
                       for i in range(3, 254))
    x, y = _scalarmult(_B, a)
    bits = [(y >> i) & 1 for i in range(255)] + [x & 1]
    return bytes(sum(bits[i * 8 + j] << j for j in range(8))
                 for i in range(32))


# ---------------------------------------------------------------------------
# keypair detection — reads a keypair file ONLY to derive its public address;
# the secret bytes are never printed, logged, or copied anywhere
# ---------------------------------------------------------------------------


def public_address_from_keypair_file(path):
    """Return the base58 public address for a Solana keypair file, or None
    if the file does not parse as a JSON array of 64 (or 32) byte values."""
    try:
        with open(path) as f:
            data = json.load(f)
    except Exception:
        return None
    if (not isinstance(data, list) or len(data) not in (32, 64)
            or any(not isinstance(v, int) or isinstance(v, bool)
                   or v < 0 or v > 255 for v in data)):
        return None
    raw = bytes(data)
    if len(raw) == 64:
        pub = raw[32:64]  # Solana CLI format: seed (32) || public key (32)
    else:
        pub = ed25519_pubkey_from_seed(raw)
    return b58encode(pub)


def _run_cli(args, timeout=10):
    try:
        r = subprocess.run(args, capture_output=True, text=True,
                           timeout=timeout)
        return r.stdout if r.returncode == 0 else None
    except Exception:
        return None


def cli_config_keypair_path():
    """Keypair path from `solana config get`, or None if no CLI/config."""
    out = _run_cli(["solana", "config", "get"])
    if not out:
        return None
    for line in out.splitlines():
        if "keypair" in line.lower() and ":" in line:
            p = line.split(":", 1)[1].strip()
            if p:
                return os.path.expanduser(p)
    return None


def cli_address(keypair_path):
    """Authoritative address from `solana address --keypair <path>`."""
    out = _run_cli(["solana", "address", "--keypair", keypair_path])
    if not out:
        return None
    for tok in out.split():
        if 32 <= len(tok) <= 44 and all(c in _B58_ALPHABET for c in tok):
            return tok
    return None


def detect_wallet():
    """Return (config_path, address, source) or None. config_path is what
    gets written into live_config.json as wallet.keypair_path."""
    candidates = []  # (source, fs_path, config_path)
    env_kp = os.environ.get("SOLANA_KEYPAIR", "").strip()
    if env_kp:
        candidates.append(("SOLANA_KEYPAIR environment variable",
                           os.path.expanduser(env_kp), env_kp))
    candidates.append(("Solana CLI default location",
                       DEFAULT_KP, DEFAULT_KP_DISPLAY))
    if shutil.which("solana"):
        cli_kp = cli_config_keypair_path()
        if cli_kp and all(cli_kp != fs for _, fs, _ in candidates):
            candidates.append(("Solana CLI configuration", cli_kp, cli_kp))

    for source, fs_path, cfg_path in candidates:
        if not os.path.isfile(fs_path):
            continue
        addr = public_address_from_keypair_file(fs_path)
        if addr is None:
            print(f"  note: found a file at {fs_path} ({source}) but it is "
                  "not a valid Solana keypair file — skipping it.")
            continue
        # Cross-check with the Solana CLI when it is available.
        if shutil.which("solana"):
            cli_addr = cli_address(fs_path)
            if cli_addr and cli_addr != addr:
                print(f"  note: `solana address` reports {cli_addr} for "
                      "this keypair — using the CLI value.")
                addr = cli_addr
        return cfg_path, addr, source
    return None


# ---------------------------------------------------------------------------
# setup steps
# ---------------------------------------------------------------------------


def ensure_paper_files():
    made = []
    if not os.path.exists(CAND_F):
        with open(CAND_F, "w") as f:
            f.write("[]\n")
        made.append("candidates.json (empty starter — your collector fills it)")
    if not os.path.exists(PRICE_F):
        with open(PRICE_F, "w") as f:
            f.write("{}\n")
        made.append("prices.json (empty starter)")
    return made


def write_live_config(cfg_path, address):
    """Generate/update live_config.json with the detected wallet. Only the
    wallet fields are touched; enabled is forced to false and every safety
    cap from the example (or the user's existing config) is preserved."""
    if os.path.exists(CONFIG_F):
        with open(CONFIG_F) as f:
            cfg = json.load(f)
        action = "updated"
    else:
        with open(EXAMPLE_F) as f:
            cfg = json.load(f)
        action = "created"
    wallet = cfg.setdefault("wallet", {})
    wallet["solana_address"] = address
    wallet["keypair_path"] = cfg_path
    cfg["enabled"] = False  # setup NEVER enables live trading
    with open(CONFIG_F, "w") as f:
        json.dump(cfg, f, indent=2, sort_keys=True)
        f.write("\n")
    return action


def preset_meta(name):
    """(name, description) read from strategies/<name>.json."""
    try:
        with open(os.path.join(STRATEGIES_DIR, name + ".json")) as f:
            d = json.load(f)
        return (d.get("name") or name,
                d.get("description") or "")
    except Exception:
        return name, ""


def strategy_step(chosen):
    """Report/apply the strategy selection. Returns an exit code or None."""
    if os.path.exists(STRATEGY_F):
        name = "custom"
        try:
            with open(STRATEGY_F) as f:
                d = json.load(f)
            if isinstance(d, dict) and isinstance(d.get("name"), str) \
                    and d["name"].strip():
                name = d["name"].strip()
        except Exception:
            pass
        print(f"\nStrategy: '{name}' is active (strategy.json found — left "
              "untouched;\n  it is adapted to your agent's strategy).")
        if chosen:
            print(f"  note: --strategy {chosen} ignored — an existing "
                  "strategy.json is never overwritten. Remove it first if "
                  "you really want to switch.")
        return None
    if chosen:
        if chosen not in PRESET_NAMES:
            print(f"\nerror: unknown strategy '{chosen}'. Choose one of: "
                  + ", ".join(PRESET_NAMES), file=sys.stderr)
            return 2
        src = os.path.join(STRATEGIES_DIR, chosen + ".json")
        shutil.copyfile(src, STRATEGY_F)
        _, desc = preset_meta(chosen)
        print(f"\nStrategy: preset '{chosen}' applied (copied to "
              f"strategy.json).\n  {desc}")
        return None
    print("\nStrategy: none selected — the engine runs on its built-in "
          "neutral defaults\n  (the 'balanced' values). If you have no "
          "strategy of your own, pick a preset:")
    for name in PRESET_NAMES:
        _, desc = preset_meta(name)
        tag = "  (default values)" if name == "balanced" else ""
        print(f"  - {name}{tag}: {desc}")
    print("  Apply one with:  python3 setup.py --strategy <name>"
          "\n  Or let your agent write its own strategy.json — see "
          "AGENT.md. Nothing is\n  copied unless you choose.")
    return None


INSTALL_INSTRUCTIONS = """\
No Solana wallet was detected on this machine, so live mode is NOT
configured (paper mode below is ready to use either way).

To create your own wallet with the official Solana CLI:

  1. Install the Solana CLI:
       sh -c "$(curl -sSfL https://release.anza.xyz/stable/install)"
     (then restart your shell so `solana` is on your PATH)

  2. Generate a DEDICATED keypair for this bot — never your main wallet:
       solana-keygen new --outfile ~/.config/solana/id.json

  3. Re-run this setup:
       python3 setup.py

Already have a keypair file somewhere else? Point the bot at it instead:

  SOLANA_KEYPAIR=/path/to/your/keypair.json python3 setup.py

Fund the wallet only with money you can afford to lose, and NEVER share
or commit the keypair file."""


def dashboard_step():
    """Generate dashboard.html so the bot is checkable immediately after
    install. Best-effort: a failure warns but never fails setup."""
    script = os.path.join(BASE, "build_dashboard.py")
    try:
        r = subprocess.run([sys.executable, script], capture_output=True,
                           text=True, timeout=60)
        if r.returncode != 0:
            raise RuntimeError((r.stderr or "unknown error").strip()[-200:])
    except Exception as e:
        print(f"\nwarning: dashboard.html could not be generated ({e}). "
              "Setup is unaffected — run\n  python3 build_dashboard.py "
              "any time to create it.")
        return
    print("\nDashboard: open dashboard.html in this folder to monitor "
          "the bot.")


def parse_args(argv):
    """Return (strategy_name_or_None, error_or_None)."""
    chosen = None
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--strategy" and i + 1 < len(argv):
            chosen = argv[i + 1]
            i += 2
        elif a.startswith("--strategy="):
            chosen = a.split("=", 1)[1]
            i += 1
        elif a in ("-h", "--help"):
            return None, "help"
        else:
            return None, f"unknown argument: {a}"
    return chosen, None


def main(argv):
    chosen, err = parse_args(argv)
    if err == "help":
        print(__doc__)
        return 0
    if err:
        print(f"error: {err}\nusage: python3 setup.py "
              "[--strategy conservative|balanced|aggressive]",
              file=sys.stderr)
        return 2
    if chosen and chosen not in PRESET_NAMES:
        print(f"error: unknown strategy '{chosen}'. Choose one of: "
              + ", ".join(PRESET_NAMES), file=sys.stderr)
        return 2

    print("Solana Watcher Bot — first-run setup")
    print("=" * 38)

    made = ensure_paper_files()
    if made:
        print("\nPaper mode starter files created:")
        for m in made:
            print(f"  - {m}")
    else:
        print("\nPaper mode files already present (candidates.json, "
              "prices.json).")

    found = detect_wallet()
    if found is None:
        print()
        print(INSTALL_INSTRUCTIONS)
    else:
        cfg_path, address, source = found
        action = write_live_config(cfg_path, address)
        print(f"\nSolana wallet detected ({source}):")
        print(f"  public address : {address}")
        print(f"  keypair path   : {cfg_path}")
        print(f"  live_config.json {action} with this wallet.")
        print("  live trading   : still DISABLED (enabled: false) — it "
              "starts only via\n                   live_mainnet.py's "
              "session + confirm-phrase flow (see LIVE-MAINNET.md).")

    rc = strategy_step(chosen)
    if rc:
        return rc

    dashboard_step()

    print("\nNext steps:")
    print("  paper mode :  python3 engine.py")
    print("  agent mode :  hand this repo to your AI agent — AGENT.md is "
          "its contract")
    print("  live mode  :  read LIVE-MAINNET.md before touching anything")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
