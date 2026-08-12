# Data Model

This document explains the four core datasets used by the on-chain scanner: **contracts**, **identities**, **pools**, and **cursors**.

## Overview

The on-chain scanner is a launchpad-detection tool for Robinhood Chain that classifies Uniswap V4 hook contracts by their runtime bytecode to identify which hooks are token-launchpad implementations, without relying on source verification or ABI metadata.

## The Four Datasets

### 1. Contracts

**Purpose:** Track individual contract deployments and their bytecode fingerprints.

**Schema:**

| Field | Type | Description |
|-------|------|-------------|
| `address` | TEXT (PK) | Smart contract address |
| `length` | INTEGER | Bytecode length |
| `digest` | TEXT | Hash/digest of the contract bytecode |
| `first_seen_block` | INTEGER | Block number where contract was first observed |

**Why:** Many launchpad contracts are deployed repeatedly with the same code but different immutable values (tokens, parameters). This table stores every unique contract address so you can map any address back to its bytecode classification.

### 2. Identities

**Purpose:** Classify bytecode patterns into categories (LAUNCHPAD, CANDIDATE, IGNORE).

**Schema:**

| Field | Type | Description |
|-------|------|-------------|
| `length` | INTEGER | Bytecode length (part of composite key) |
| `digest` | TEXT | Bytecode hash (part of composite key) |
| `label` | TEXT | Classification/label for the identity (LAUNCHPAD, CANDIDATE, IGNORE) |
| `score` | INTEGER | Scoring metric |
| `permissions` | INTEGER | Bitfield for hook permissions |
| `bonding_curve` | INTEGER | Related bonding curve data |
| `reasons` | TEXT | Explanation/reasoning for the classification |

**Why:** This table stores the actual classification logic. Groups contracts with identical bytecode structure into one "identity" (via length + digest). The skeleton normalization strips out Solidity metadata and zeroes immutable-address PUSH operands so per-token deployments collapse onto one identity. Efficient: you only classify once per unique bytecode, even if 100 different addresses have that same code.

### 3. Pools

**Purpose:** Track Uniswap V4 liquidity pools and provide ground truth for validation.

**Schema:**

| Field | Type | Description |
|-------|------|-------------|
| `pool_id` | TEXT (PK) | Unique pool identifier |
| `hook` | TEXT | Address/reference to pool hook contract |
| `currency0` | TEXT | First token/currency in the pair |
| `currency1` | TEXT | Second token/currency in the pair |
| `block_number` | INTEGER | Block where pool was created/identified |

**Why:** Provides the ground truth for validation. Pools with many instances = known-good launchpads. Used in "Phase 2 calibration" — the classifier is validated against high-pool-count hooks (they're verified real launchpads just by popularity). This ensures the classifier doesn't silently ship a broken model.

### 4. Cursors

**Purpose:** Track scanning progress for resumable backfill operations.

**Schema:**

| Field | Type | Description |
|-------|------|-------------|
| `name` | TEXT (PK) | Identifier for the cursor (e.g., which data source or scanner) |
| `block_number` | INTEGER | Current block number for that cursor (tracks scanning progress) |

**Why:** The backfill pipeline scans `PoolManager.Initialize` events from genesis to head (potentially millions of blocks). Cursors let you resume a crashed or paused scan without restarting from block 0. Essential for dealing with large chains.

## Relationships

### Contracts → Identities (Many-to-One)

Multiple contract addresses can map to a single identity via the composite key `(length, digest)`:

- The `contracts` table has an index `idx_contracts_identity` on `(length, digest)` — which matches identities' primary key
- This is the core deduplication mechanism: many deployed contract addresses with the same bytecode structure collapse to one identity
- **Example:** If two different contracts have identical bytecode, they get the same `(length, digest)` and thus the same identity/classification

### Contracts → Pools (Indirect)

The pool's `hook` field contains a contract address:

- There's an index `idx_pools_hook` on the hook field to find pools by their hook contract
- This links pools to specific contract deployments
- Allows finding all pools that use a particular hook implementation

### Cursors (Independent)

Tracks scanning progress separately by name:

- No direct foreign key relationship to other tables
- Just maintains sync state for each scanner/data source
- Example cursor names: `contract_scanner`, `pool_scanner`

## The Normalization Pattern

From the store code:

> "Identity is (length, digest), so many contract addresses collapse onto one launchpad identity — the point of skeleton normalization."

This deduplication is intentional: it groups contracts by bytecode structure, so classification happens at the identity level (one label/score per bytecode), not per deployment address.

## The Workflow

```
Scan pools → Extract hook contracts → Normalize bytecode → Classify identity → Store verdict
  (pools)      (contracts)            (by length+digest)   (identities)
                                                                 ↓
                                    Validate: do top-pool hooks match predicted labels?
```

1. **Scan pools:** Extract all `PoolManager.Initialize` events to get every Uniswap V4 pool ever created
2. **Extract contracts:** Identify the hook contract address for each pool
3. **Normalize bytecode:** Fetch and normalize the bytecode — strip metadata and immutables to get the skeleton
4. **Classify identity:** Run the classifier on the normalized bytecode to assign a label and score
5. **Store verdict:** Record the classification in the `identities` table
6. **Validate:** In Phase 2 calibration, verify that high-pool-count hooks match predicted labels (sanity check)

## Database Operations

See `src/scanner/store.py` for the full Store API. Key operations:

- `record_contract(address, identity, block_number)` — map a contract address to its bytecode identity
- `record_verdict(verdict)` — store a classification for an identity
- `record_pool(pool_id, hook, currency0, currency1, block_number)` — track a liquidity pool
- `set_cursor(name, block_number)` — update scanning progress
- `get_cursor(name)` — retrieve scanning progress
- `label_for_address(address)` — look up the classification for a contract address
- `identity_groups(min_size)` — find groups of addresses sharing one identity (collision detection)
