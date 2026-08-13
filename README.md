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
uv run python -m scanner calibrate   # run the Phase 2 gate; exits 1 on failure
uv run python -m scanner dashboard   # serve a read-only data browser (requires: uv pip install -e '.[dashboard]')
```

The `--db` argument defaults to the `DATABASE_URL` environment variable. To use a
different database, pass `--db <path>` explicitly. Without `DATABASE_URL` or `--db`,
it defaults to local SQLite (`scanner.db`).

The `dashboard` command serves a read-only browser UI on `http://127.0.0.1:8000` by default.
Use `--port <port>` to serve on a different port:

```
uv run python -m scanner dashboard --port 9000
```

## Tests

```
uv run pytest
```
