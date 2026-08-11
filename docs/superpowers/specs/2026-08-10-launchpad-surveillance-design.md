# On-chain launchpad surveillance — Robinhood Chain

**Date:** 2026-08-10
**Status:** Design approved, pending implementation plan
**Chain:** Robinhood Chain mainnet (Arbitrum Orbit L2, chainId 4663)

## Goal

Detect **new launchpad factories** on Robinhood Chain as early as possible — ideally while
the deployer is still quietly testing, before the launchpad is public.

This is a level above a conventional "new token on a known factory" scanner. The target is
the *factory itself*, which by definition has never been seen before. Output is a live feed
for a human operator; detection quality matters more than latency, since the aim is to notice
a launchpad hours or days before others, not to win a block race.

## Measured facts

Every number below was measured against mainnet during design. None is assumed.

| Fact | Value | Consequence |
|---|---|---|
| Chain depth | 32.34M blocks, 100ms block time | Full-block backfill = 32M requests. Non-viable. |
| Throughput | ~8.5M tx/day, ~861k blocks/day | Per-block RPC on the live path is unaffordable. |
| `Initialize` events in history | ~270k | Log-driven backfill is the only viable shape. |
| Distinct hook addresses in history | ~7,800 (upper bound) | `eth_getCode` fan-out is the dominant backfill cost, still minutes. |
| Mint events (`Transfer` from `0x0`) | 1.7–2.3M/day, **top-10 contracts = 99.4%** | Tripwire needs a learned suppression list. |
| Top-level contract creations | ~2,900/day | Classification load is trivial once creations are obtainable. |
| Sequencer feed | 10.5 GB/day, decodable | Creations available **free, pre-confirmation**. |
| Skeleton hashing | 38 raw codehashes → 31 identities, 0 over-merges | Fixes the immutables problem below. |

## Findings that shaped the design

### 1. Raw codehash cannot identify a launchpad

Verified on-chain: two hooks with identical V4 permission flags had byte-identical
10,342-byte runtime code **except two 20-byte address immutables** at offsets 1763 and 5092.

```
0x441f773b3bb1ed4c6457d0528624112e43c02acc   05edc8ce…5406
0x778b0c4eea7d35d66513b587ba87fc9084b0eacc   c103fce9…57ae
```

Solidity bakes `immutable` values into runtime bytecode at deploy time, so a per-token hook
produces a **unique codehash per launch**. An alert keyed on "codehash never seen before"
would fire once per *token*, not once per *launchpad* — inverting the intended behaviour and
growing the corpus without bound.

**Resolution:** identity = `keccak(skeleton)`, where skeleton is runtime code with the
trailing CBOR metadata stripped and all PUSH20/PUSH32 operands zeroed. Measured on 41 real
hooks: collapses 38 codehashes to 31 identities, with zero skeleton groups spanning multiple
code lengths (no evidence of over-merging).

### 2. Contract creations are free via the sequencer feed

`wss://feed.mainnet.chain.robinhood.com` is **not** a JSON-RPC endpoint — it is the Arbitrum
sequencer feed relay. It ignores `eth_subscribe` and broadcasts every sequenced message
(`kind: 3`, sender `0xa4b0…73657175656e636572`).

Its payload decodes: base64 `l2Msg` → batch (`0x03`) → length-prefixed signed txs (`0x04`) →
RLP. Verified by decoding 2,961 transactions in 30s (8.46M/day, cross-validating the chain's
published ~10M/day figure) and extracting `to == b""` creations.

This matters because scanning every block for creations would cost ~861k RPC calls/day. The
feed delivers the same transactions **pre-confirmation at zero RPC cost**, for bandwidth
alone.

### 3. The two endpoints have opposite constraints

| | Public RPC | QuickNode (Discover tier) |
|---|---|---|
| `eth_getLogs` block range | **Unlimited** (accepts full 32.3M span) | **5 blocks** (`-32615`, "upgrade from discover plan") |
| `eth_getLogs` result cap | 10,000 logs/query | — |
| Address-less log subscription | N/A (no `eth_subscribe`) | **Supported**, 1.29 GB/day measured |
| Rate limit | Aggressive (429s above ~2–5 req/s) | Generous |

Backfilling through the paid endpoint's 5-block cap would need **6.47M requests**. Through
the public endpoint's result-count cap it needs a few hundred. The endpoints are therefore
split by what each is actually good at — this is a deliberate design decision, not a
workaround, though upgrading the QuickNode plan would consolidate it.

## Architecture

Three sources feed one classifier. The classifier is **pure** — bytes in, verdict out, no
I/O. That boundary is what lets backfill and live share a single definition of "is this a
launchpad", and makes the whole detection surface testable against recorded fixtures with no
network access.

```
sequencer feed ─┐                                    ┌─→ ConsoleSink
provider WS ────┼─→ classifier ─→ cluster ─→ store ──┤
public RPC ─────┘        ↑                     │     └─→ (future sinks)
                         └──── watch ──────────┘
```

| Module | Responsibility |
|---|---|
| `feed/` | Sequencer feed client: WS, Arbitrum L2 message decode, RLP tx decode |
| `rpc/` | Async clients for both endpoints: retry, token bucket, adaptive range splitting |
| `sources/backfill.py` | Paginate `Initialize` logs genesis→head; seed corpus and baseline |
| `sources/live.py` | WS subscriptions: PoolManager `Initialize`, mint tripwire |
| `classifier/` | `skeleton.py`, `hookflags.py`, `bytecode.py`, `score.py` — **pure, no I/O** |
| `cluster/` | Deployer EOA → its other deploys in a time window (live only) |
| `watch/` | Confirmed launchpad → dynamic subscription set (token addrs, poolIds) |
| `store/` | SQLite: identities, candidates, launchpads, suppression list, cursors |
| `alerts/` | `AlertSink` protocol + `ConsoleSink` |

### Sources

**A. Sequencer feed** (free, pre-confirmation) — decode top-level creations (~2,900/day) and
classify their **init code before the contract exists on chain**. This is the earliness path.
It cannot see internal `CREATE2` deploys, which is what source B covers.

**B. Provider WS** (QuickNode) — two standing subscriptions:
- PoolManager `Initialize` (`0xdd466e67…`) → poolId, both currencies, hook address
- Mint tripwire: `Transfer` (`0xddf252ad…`) with `topics[1] = 0x0`
  - 3 topics = ERC-20 mint (new token); 4 topics = ERC-721 mint (LP position → lock signal)
  - Catches internally-created tokens the feed cannot see
  - **Suppression list is mandatory:** 10 contracts produce 99.4% of ~2M daily events. An
    already-classified address exceeding **1,000 mints/hour** (default, config) is muted;
    muting is reversible and re-evaluated daily. Inbound stays ~1.3 GB/day; post-suppression
    classification load is ~10–15k novel addresses/day.

**C. Public RPC** — backfill `eth_getLogs` with adaptive splitting against the 10k-result cap,
paced to stay under the rate limit. `eth_getCode` fan-out runs against QuickNode.

### Classifier

**Identity:** `(code_length, keccak(skeleton))`. A previously unseen identity is a candidate.

**Signals — none individually decisive:**

- **Hook permission bits.** V4 enforces `address & 0x3FFF == permissions` on-chain, so
  decoding is reliable *once an address is known to be a hook* (it appeared as `hooks` in an
  `Initialize` event). For a fresh deploy it is weak alone: 21% of random addresses
  (3473/16384) pass a low-popcount filter. **Scored, not decided.**
- **`BEFORE_SWAP_RETURNS_DELTA` (bit 3).** The hook prices the swap instead of the AMM curve
  — which is what a bonding curve is. Strongest single tell; observed live on multiple hooks.
- **PoolManager address** (`0x8366a3…40951`) present as a `PUSH20` immutable in runtime code.
- **Launchpad verb selectors:** `create`, `deploy`, `migrate`, `graduate`, `collectFees`.
- **Hook callback selectors.** `BaseHook` implements **all 14** callbacks and reverts on
  unpermitted ones, so test for *superset consistency* — never equality.
- **Deployer burst:** ≥3 contracts from a fresh EOA within **1 hour** (default, config).
  Live only; historical clustering is not recoverable without trace APIs.

**Promotion:** `CANDIDATE → WATCHED → CONFIRMED | COLD`

- Bytecode signals → WATCHED, provisional alert
- Behaviour → CONFIRMED (pool initializes against it, token mints, swap lands)
- No behaviour within the window → **COLD, never suppressed.** A launchpad deployed quietly
  and activated three weeks later is precisely the target case; COLD re-alerts on first real
  activity.

### Dynamic watch set

`eth_subscribe` filters are immutable, and the watch set grows with every launch. Changes are
debounced ~2s, then the new subscription opens **before** the old one closes, with the seam
anchored by `eth_blockNumber` at subscribe time and repaired via `eth_getLogs`. Overlap is
safe: everything downstream dedupes on `(blockHash, logIndex)` through a bounded LRU.
Reconnect reuses the same path, so the rare path runs constantly instead of rotting.

**Caches:** address→codehash and skeleton→verdict. A launchpad's 400th deployment costs zero
RPC to classify.

**Reorgs:** accepted risk. Store block hash per processed event; re-scan on parent-hash
mismatch during gap-fill. Orbit can reorg on sequencer failover or L1 force-inclusion, but a
full reorg handler is not justified for v1.

## Build order

**Phase 0 — scaffold.** Project structure, config (addresses from `docs/unilist.md`),
SQLite schema, `.env` for endpoints (already gitignored; **no credentials in the repo**).

**Phase 1 — classifier (pure, TDD).** `skeleton.py` first, tested against the three hooks
captured during design: `0x441f…2acc` and `0x778b…eacc` must produce the **same** skeleton
hash; `0x14bc…eacc` must differ. Then hook flags, bytecode scan, scoring. No network in any
test.

**Phase 2 — backfill + calibration gate.** Paginated `Initialize` scan, then `eth_getCode`
per distinct hook. **This is the validation gate:** hooks with the most pools are known-good
launchpads by construction. If the classifier does not recover the **top 10**, it is wrong and
Phase 3 does not begin. This phase also measures the true novel-identity rate — the single
number that sets alert volume, unknowable before it runs.

**Phase 3 — live via provider WS.** `Initialize` + mint tripwire with suppression list,
promotion state machine, watch set, seam repair, reconnect.

**Phase 4 — live via sequencer feed.** L2 message and RLP decoding, top-level creation
classification. Sequenced last deliberately: it is the most code, and Phase 3 already ships a
working tool. This phase buys earliness on a system that already works.

**Phase 5 — alerts.** `AlertSink` protocol + `ConsoleSink`.

## Verification

- **Phase 1:** unit tests, no network. Skeleton normalization proven against captured hook
  bytecode; hook-flag decoding property-tested across all 2^14 permission values.
- **Phase 2 (gate):** run backfill; assert the top-10-by-pool-count hooks all classify as
  launchpads. Report novel-identity rate and skeleton collision groups.
- **Phase 3:** 24h mainnet run. Confirm cursor continuity (zero gaps), measure actual alert
  volume, confirm the suppression list forms and holds bandwidth near 1.3 GB/day.
- **Phase 4:** cross-check feed-derived creations against `eth_getBlockByNumber` over a
  sampled range — every feed creation must appear on chain.

## Deliberate cuts

No mempool, no `debug_trace*`, no multi-chain abstraction (chain config is a dict, not a
plugin system), no web UI.

**No Jaccard fingerprint similarity.** A similarity threshold with no labelled data behind it
manufactures false positives. Exact skeleton match earns its place; similarity does not.
Revisit only after Phase 2 produces a labelled corpus.

## Known risks

1. **Novel-identity alert rate is unmeasured.** If ~7,800 historical hooks map to many
   distinct skeletons, alert volume could be high. Phase 2 measures it before Phase 3 builds
   on it; scoring thresholds are config, not code, so calibration does not require a rewrite.
2. **Skeleton over-merging.** Zeroing all PUSH20/PUSH32 operands could collide genuinely
   distinct launchpads sharing a compiler template. No evidence in the 41-hook sample; Phase
   2 checks collision groups across the full corpus.
3. **Public RPC dependency for backfill.** Backfill relies on an endpoint with no SLA. It is
   a one-off cost paid at startup, and upgrading the QuickNode plan removes the dependency.
4. **Feed has no logs.** The sequencer feed carries transactions only, so events still come
   from provider WS. The two live sources are complementary, not redundant.
