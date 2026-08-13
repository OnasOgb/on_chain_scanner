# on_chain_scanner

A launchpad-detection tool for Robinhood Chain (an EVM chain). It classifies
Uniswap V4 hook contracts by their runtime bytecode to identify which hooks
are token-launchpad implementations, without relying on source verification
or ABI metadata.

## What's here

- **`scanner.classifier`** — a pure bytecode classifier. Normalizes runtime
  code into a length+digest "identity" (stripping Solidity's CBOR metadata
  and zeroing immutable-address PUSH operands so that per-token deployments
  of the same launchpad contract collapse onto one identity), then scores
  each identity against bonding-curve and hook-permission signals to label
  it `LAUNCHPAD`, `CANDIDATE`, or `IGNORE`.
- **`scanner.sources.backfill`** — a log-driven, resumable backfill pipeline.
  Scans PoolManager's `Initialize` event from genesis to head to reconstruct
  every pool and hook that has ever existed, classifying each distinct hook
  identity exactly once and persisting results to SQLite (`scanner.store`).
  New pools also store `tx_hash`, Initialize `tx.from` as `deployer`, and
  ERC-20 name/symbol for unseen currencies.
- **`scanner.sources.enrich`** — resumable historical backfill for deployer
  (`eth_getTransactionByHash.from`), distinct token name/symbol, and a
  sampled chain clock used to estimate `created_at`. Deployer fetches are
  pipelined against QuickNode (~25 rps) with batched DB upserts.
- **`scanner.calibrate`** — the Phase 2 gate: checks whether the classifier
  recovers the hooks with the most pools (a free labelled corpus — the
  highest-pool-count hooks are known-good launchpads). Fails loudly if the
  classifier misses one, rather than silently shipping a broken model.

Live detection (subscribing to new pools/mints as they happen on-chain) is a
future phase — nothing here holds an open WebSocket subscription yet. See
`docs/superpowers/specs/` for the full design and phase breakdown.

## Setup

Copy `.env.example` to `.env` and fill in your RPC endpoints:

```
cp .env.example .env
```

## Usage

```
uv run python -m scanner backfill    # scan Initialize logs from genesis to head
uv run python -m scanner enrich      # deployer, token name/symbol, created-at clock (resumable; TTY progress bar)
uv run python -m scanner calibrate   # run the Phase 2 gate; exits 1 on failure
uv run python -m scanner dashboard   # serve a read-only data browser (requires: uv pip install -e '.[dashboard]')
```

The `--db` argument defaults to the `DATABASE_URL` environment variable. To use a
different database, pass `--db <path>` explicitly. Without `DATABASE_URL` or `--db`,
it defaults to local SQLite (`scanner.db`).

The `dashboard` command serves a read-only browser UI on `http://127.0.0.1:8000` by default.
Paging, sorting, and tab switches show a loading overlay instead of freezing on the previous page.
It reads `DATABASE_URL` from `.env` the same way `backfill`/`calibrate`/`enrich` do. Tables can be
filtered in the UI (search including token symbol/name and deployer, label/score,
created-from/to block) and sorted by clicking a column header. Pool `created_at` is
estimated from sampled block time (`genesis_unix + block_number * block_ms / 1000`)
and shown as UTC ISO plus local time. Hex values are shortened; click to copy.
`deployer` / token metadata stay `—` until `scanner enrich` (or a later `backfill`)
fills them. Use `--port <port>` to serve on a different port:

```
uv run python -m scanner dashboard --port 9000
```

## Tests

```
uv run pytest
```
