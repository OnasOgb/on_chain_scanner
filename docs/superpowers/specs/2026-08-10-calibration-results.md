# Phase 2 calibration results

**Date:** 2026-08-11 (corrected re-run after a final-review fix)
**Chain:** Robinhood Chain mainnet (chainId 4663)
**Range:** genesis (block 0) → block 33,366,470 (live head at completion)
**Command:** `uv run python -m scanner backfill` then `uv run python -m scanner calibrate`

## Correction notice

This backfill was run **twice**. The first run (documented in this file's
original version, now superseded) used a buggy `strip_metadata` that trusted
a contract's trailing two bytes as a CBOR-metadata length with only a bounds
check, never verifying the removed region actually looked like CBOR. On the
`fee_hook` fixture — the chain's #1-ranked launchpad by pool count, with no
genuine CBOR trailer — this coincidentally passed the bounds check and
stripped 21,429 of 25,533 bytes, computing its identity from a 4,104-byte
fragment. The final whole-branch review caught this, traced it to the
real backfilled database (which contained implausibly short stored
identities, as small as 64 bytes), and it was fixed before merge: the
region is now only stripped when it actually starts with a CBOR map header.
See `docs/superpowers/plans/2026-08-10-launchpad-surveillance-phase-0-2.md`'s
ledger for the full fix history. **Every number below is from the corrected
re-run**, not the original.

## Raw counts

| Metric | Value |
|---|---|
| Pools (`Initialize` events) | 337,051 |
| Contracts (distinct hook addresses seen) | 5,051 |
| Identities (distinct normalized skeletons) | 1,228 |

Design-time estimate was ~270k pools / ~7,800 hooks, extrapolated from a
100k-block sample taken when the chain was younger. Actual pools came in
~25% higher; actual distinct hook addresses came in ~35% lower. Both are
within the ±3x margin the design spec flagged as uncertain, and directionally
make sense — chain activity has grown since the sample was taken (raising
pool count), and address reuse/clustering is evidently a bit higher than a
short sample suggested (lowering distinct-address count).

(The identity count landing at exactly 1,228 in both the buggy and
corrected runs is coincidence, not evidence the bug was harmless — the two
runs disagree on *which* contracts collapse into which identities. `fee_hook`
alone moved from a wrongly-shared 4,104-byte skeleton to its own correct
25,533-byte one; the net count happened to land in the same place.)

## Identity collapse — validates the Task 3 design thesis on real data

**5,051 contracts → 1,228 identities, a 4.11x average collapse ratio.**

This is the number that matters most from this run. Task 3 proved on two
hand-picked fixture contracts that Solidity's `immutable` values (baked into
runtime bytecode) make raw codehash the wrong identity key, and that a
normalized skeleton hash fixes it. This run proves the same holds at
production scale: skeleton normalization is not a toy fix for a
constructed example, it materially collapses real deployment noise.

**Novel-identity rate: 24.3%** (1,228 / 5,051) — the number that sets live
alert volume, unknowable before this run. Roughly 1 in 4 new hook
*addresses* seen live will correspond to a genuinely new *identity*; the
other 3 in 4 are redeployments of something already known and should cost
nothing to classify (per the address→codehash and codehash→verdict caches
specified for the live phase).

## Collision groups — the spec-mandated check this bug should have been caught by

The design spec required reporting "skeleton collision groups" as part of
Phase 2 verification, specifically as the check that catches over-merging.
This was not implemented in Task 11 as originally executed — the final
review flagged the gap, and a `Store.identity_groups()` method was added in
the same fix wave that corrected `strip_metadata`. Run against the
corrected corpus:

| Metric | Value |
|---|---|
| Identities shared by 2+ addresses (collision groups) | 373 |
| Contracts participating in a collision group | 4,196 / 5,051 (83.1%) |
| Largest group | 1,409 addresses sharing one identity (length 12,140) |

The largest group — 1,409 distinct addresses, one identity — is exactly the
pattern the whole design is built around: a launchpad that deploys a fresh,
near-identical hook per token still collapses to one entry. At 83.1% of all
contracts participating in some collision group, address-level noise
dominates the corpus, which is what makes identity-based (not
address-based) tracking the right design.

This check is now available (`Store.identity_groups(min_size=2)`) for any
future recalibration to run before trusting new numbers — had it existed
during the original Task 11 run, the group at length 4,104 (claiming
`fee_hook`'s pool count) would likely have stood out as suspiciously small
for the top-ranked hook, surfacing the bug before this document was ever
written the first time.

## Label distribution

| Label | Identities | Share |
|---|---|---|
| LAUNCHPAD | 1,093 | 89.0% |
| CANDIDATE | 103 | 8.4% |
| IGNORE | 32 | 2.6% |

Unchanged by the correction (the mis-truncated `fee_hook` still scored
LAUNCHPAD before and after, since its score comes from bonding-curve/hook
signals evaluated on raw code, not the skeleton). This confirms the
precision expectation flagged during Task 6's design and review: with the
starting weights, "is a V4 hook implementing the interface and referencing
PoolManager" is currently almost the same claim as "is a launchpad." 89%
LAUNCHPAD is recall-safe but not a usable precision number — scoring
weights need real tuning against this labelled corpus before the live
phase's alert volume would be tolerable. Thresholds and weights are config
(`Config.score_weights`, `launchpad_threshold`, `candidate_threshold`), so
this tuning does not require a code change.

## Gate result: PASS

```
top hooks by pool count:
  [OK  ] 0x4e3468951d49f2eea976ed0d6e75ffcb44a9a544  68,069 pools
  [OK  ] 0x48b8f6ad3a1b4aa477314c9a23035b8f84dde8cc  14,808 pools
  [OK  ] 0x745d717620052a97a22deee2e5eba59583f3e0cc  5,690 pools
  [OK  ] 0x5cf8e499c7c466c7e2cf127bdf129f57151e65dc  4,623 pools
  [OK  ] 0xefe669814e5eec33406bd50ffa8331618d076aec  2,347 pools
  [OK  ] 0x14bcc18fdb0e7a427122b9c2f1a40ff7d63eaacc  2,257 pools
  [OK  ] 0x75a54357d9c78a2db19004a5fdc76c50f9242aec  1,633 pools
  [OK  ] 0x8aa375f7186f86bbac7b13ab01db189ebe50c0c4  1,479 pools
  [OK  ] 0xbffe76cc9e506285032b2e5d1b74b579e39ac0cc  792 pools
  [OK  ] 0x441f773b3bb1ed4c6457d0528624112e43c02acc  759 pools

GATE: PASS
```

10/10 of the top hooks by pool count — the known-good launchpads by
construction — were recovered as CANDIDATE or LAUNCHPAD. Exit code 0. Note
this table is keyed on **contract address**, not identity — `strip_metadata`
correctness affects which contracts share an identity, not which addresses
appear here, so this table is unchanged in shape by the fix (only pool
counts shifted slightly, reflecting ~200k blocks of chain growth between
the two backfill runs).

**Four of these ten addresses are fixture contracts captured during design:**
`0x4e346895…` (`fee_hook`, rank #1), `0x14bcc18f…` (`distinct`, rank #6),
`0x75a54357…` (`curve_hook`, rank #7), `0x441f773b…` (`pair_a`, rank #10).
This is not independent confirmation of anything — per Task 2's own design
notes, these fixtures were deliberately chosen *because* they were the
largest launchpads by pool count on this chain at the time, and the
starting weights were dry-run tuned against exactly these five contracts.
Since pool counts only grow, four of five fixtures reappearing near the top
of a larger later ranking is close to guaranteed by construction, not
evidence the classifier generalizes. (The fifth fixture, `pair_b`, shares
`pair_a`'s skeleton identity by design but is ranked separately by address
and falls outside the top 10 on its own pool count.)

The genuine out-of-sample recall evidence is the other **six** top-10
hooks, which are not fixtures and were never seen during design:
`0x48b8f6ad…`, `0x745d7176…`, `0x5cf8e499…`, `0xefe66981…`, `0x8aa375f7…`,
`0xbffe76cc…`. All six were recovered as CANDIDATE or LAUNCHPAD without the
classifier ever having been tuned against them — that is the real signal
this gate provides.

## Operational findings from running this at real scale

Findings from actually running against 33M+ blocks of live data, all now
resolved in the same final-review fix wave as the `strip_metadata` bug:

1. **`JsonRpcClient`'s retry loop did not catch `ssl.SSLError`.** A
   transient `SSLV3_ALERT_BAD_RECORD_MAC` during a long-lived connection to
   the public RPC endpoint escaped the retry predicate (which only caught
   `httpx.TimeoutException`/`httpx.TransportError`) and crashed an
   in-progress backfill run outright. The resumable design handled the
   consequence correctly at the time — the cursor had persisted at the last
   completed chunk, and re-running `backfill` picked up cleanly — but this
   was a real gap. **Fixed**: `ssl.SSLError` is now in the retried-exception
   tuple in `src/scanner/rpc/client.py`, with a covering test.
2. **No other correctness issues surfaced from the resumable-backfill
   design itself.** Across three real interruptions (an agent session
   limit, the SSL crash above, and one silently-failed background process
   launch that was a tooling issue rather than a code issue), the cursor
   never lost data, never double-counted, and never skipped a block.

## What this means for Phase 3

The design survives contact with real data, including a real defect found
and fixed in the process: recall is proven (10/10 gate pass, six of which
are genuinely out-of-sample), the identity-collapse mechanism the whole
detection scheme rests on is validated at scale (4.11x collapse, 83.1% of
contracts in a collision group, a 1,409-member group), and the SSL
retry gap is closed. Precision needs calibration — 89% LAUNCHPAD share is
not a deployable alert rate — but that is weight/threshold tuning against
this document's corpus, not a redesign. The next plan (Phase 3: live
provider WS, mint tripwire, promotion state machine) should begin from
these numbers rather than the design-time estimates, and should run
`Store.identity_groups()` again after any future recalibration as a
standing sanity check, not a one-off.
