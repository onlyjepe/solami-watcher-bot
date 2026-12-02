#!/usr/bin/env node
/**
 * sign_send.js — signing helper for live_mainnet.py.
 *
 * Reads ONE JSON object on stdin:
 *   { tx_b64, mode: "sign" | "send", rpc_url, keypair_path }
 * keypair_path may be omitted when SOLANA_KEYPAIR is set in the
 * environment (live_mainnet.py normally passes the resolved path —
 * config file value, with SOLANA_KEYPAIR winning when set).
 * - Loads the Solana CLI keypair file (JSON array of 64 bytes) in-process.
 * - Deserializes the (versioned) transaction built by Jupiter, signs it.
 * - mode "sign": prints { signer, signed_tx_b64 }.
 * - mode "send": submits via the given RPC URL, prints { signer, signature }.
 *
 * Prints NOTHING else to stdout. Key material is never printed or logged.
 * The rpc_url may carry a credential surrogate — never echoed anywhere.
 */
const fs = require("fs");
const path = require("path");

const WEB3 = require.resolve("@solana/web3.js", { paths: [process.env.SOLANA_WATCHER_NODE_MODULES || "./node_modules", "."] });

function fail(msg) {
  process.stderr.write(JSON.stringify({ error: String(msg) }) + "\n");
  process.exit(1);
}

async function main() {
  let input = "";
  process.stdin.setEncoding("utf8");
  for await (const chunk of process.stdin) input += chunk;
  let req;
  try {
    req = JSON.parse(input);
  } catch (e) {
    fail("bad stdin JSON");
  }
  const { tx_b64, mode, rpc_url } = req || {};
  const keypair_path = (req && req.keypair_path) ||
    process.env.SOLANA_KEYPAIR || "";
  if (!tx_b64 || !keypair_path || (mode !== "sign" && mode !== "send")) {
    fail("missing/invalid fields: need tx_b64, keypair_path, mode sign|send");
  }
  if (mode === "send" && !rpc_url) fail("send mode needs rpc_url");

  let web3;
  try {
    web3 = require(WEB3);
  } catch (e) {
    fail("@solana/web3.js not resolvable at " + WEB3);
  }

  let secret;
  try {
    secret = JSON.parse(fs.readFileSync(keypair_path, "utf8"));
  } catch (e) {
    fail("keypair file unreadable: " + path.basename(keypair_path));
  }
  const kp = web3.Keypair.fromSecretKey(Uint8Array.from(secret));
  secret = null; // drop the parsed copy; kp holds what it needs

  let tx;
  try {
    tx = web3.VersionedTransaction.deserialize(Buffer.from(tx_b64, "base64"));
  } catch (e) {
    fail("tx deserialize failed: " + e.message);
  }
  tx.sign([kp]);

  if (mode === "sign") {
    process.stdout.write(JSON.stringify({
      signer: kp.publicKey.toBase58(),
      signed_tx_b64: Buffer.from(tx.serialize()).toString("base64"),
    }) + "\n");
    return;
  }

  const conn = new web3.Connection(rpc_url, "confirmed");
  try {
    const sig = await conn.sendRawTransaction(tx.serialize(), {
      skipPreflight: false,
      maxRetries: 3,
    });
    process.stdout.write(JSON.stringify({
      signer: kp.publicKey.toBase58(),
      signature: sig,
    }) + "\n");
  } catch (e) {
    // web3.js errors can embed the endpoint URL — strip anything URL-like.
    fail("send failed: " + String(e.message || e).replace(/https?:\/\/\S+/g, "<rpc>"));
  }
}

main().catch((e) => fail(e.message || e));
