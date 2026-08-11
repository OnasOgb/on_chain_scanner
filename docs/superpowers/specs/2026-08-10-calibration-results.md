# Phase 2 calibration results

**Date:** 2026-08-11
**Chain:** Robinhood Chain mainnet (chainId 4663)
**Range:** genesis (block 0) → block 33,338,429 (live head at completion)
**Command:** `uv run python -m scanner backfill` then `uv run python -m scanner calibrate`

## Raw counts

| Metric | Value |
|---|---|
| Pools (`Initialize` events) | 336,871 |
| Contracts (distinct hook addresses seen) | 5,045 |
| Identities (distinct normalized skeletons) | 1,228 |

Design-time estimate was ~270k pools / ~7,800 hooks, extrapolated from a
100k-block sample taken when the chain was younger. Actual pools came in
~25% higher; actual distinct hook addresses came in ~35% lower. Both are
within the ±3x margin the design spec flagged as uncertain, and directionally
make sense — chain activity has grown since the sample was taken (raising
pool count), and address reuse/clustering is evidently a bit higher than a
short sample suggested (lowering distinct-address count).

## Identity collapse — validates the Task 3 design thesis on real data

**5,045 contracts → 1,228 identities, a 4.11x average collapse ratio.**

This is the number that matters most from this run. Task 3 proved on two
hand-picked fixture contracts that Solidity's `immutable` values (baked into
runtime bytecode) make raw codehash the wrong identity key, and that a
normalized skeleton hash fixes it. This run proves the same holds at
production scale: skeleton normalization is not a toy fix for a
constructed example, it materially collapses real deployment noise.

**Novel-identity rate: 24.3%** (1,228 / 5,045) — the number that sets live
alert volume, unknowable before this run. Roughly 1 in 4 new hook
*addresses* seen live will correspond to a genuinely new *identity*; the
other 3 in 4 are redeployments of something already known and should cost
nothing to classify (per the address→codehash and codehash→verdict caches
specified for the live phase).

## Label distribution

| Label | Identities | Share |
|---|---|---|
| LAUNCHPAD | 1,093 | 89.0% |
| CANDIDATE | 103 | 8.4% |
| IGNORE | 32 | 2.6% |

This confirms the precision expectation flagged during Task 6's design and
review: with the starting weights, "is a V4 hook implementing the interface
and referencing PoolManager" is currently almost the same claim as "is a
launchpad." 89% LAUNCHPAD is recall-safe but not a usable precision number —
scoring weights need real tuning against this labelled corpus before the
live phase's alert volume would be tolerable. Thresholds and weights are
config (`Config.score_weights`, `launchpad_threshold`, `candidate_threshold`),
so this tuning does not require a code change.

## Gate result: PASS

```
top hooks by pool count:
  [OK  ] 0x4e3468951d49f2eea976ed0d6e75ffcb44a9a544  68,016 pools
  [OK  ] 0x48b8f6ad3a1b4aa477314c9a23035b8f84dde8cc  14,808 pools
  [OK  ] 0x745d717620052a97a22deee2e5eba59583f3e0cc  5,690 pools
  [OK  ] 0x5cf8e499c7c466c7e2cf127bdf129f57151e65dc  4,623 pools
  [OK  ] 0xefe669814e5eec33406bd50ffa8331618d076aec  2,347 pools
  [OK  ] 0x14bcc18fdb0e7a427122b9c2f1a40ff7d63eaacc  2,257 pools
  [OK  ] 0x75a54357d9c78a2db19004a5fdc76c50f9242aec  1,629 pools
  [OK  ] 0x8aa375f7186f86bbac7b13ab01db189ebe50c0c4  1,479 pools
  [OK  ] 0xbffe76cc9e506285032b2e5d1b74b579e39ac0cc  792 pools
  [OK  ] 0x441f773b3bb1ed4c6457d0528624112e43c02acc  759 pools

GATE: PASS
```

10/10 of the top hooks by pool count — the known-good launchpads by
construction — were recovered as CANDIDATE or LAUNCHPAD. Exit code 0.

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

Two things surfaced only by actually running against 33M blocks of live
data — exactly the kind of finding a calibration gate exists to surface,
distinct from the classification results above:

1. **`JsonRpcClient`'s retry loop does not catch `ssl.SSLError`.** A
   transient `SSLV3_ALERT_BAD_RECORD_MAC` during a long-lived connection to
   the public RPC endpoint escaped the retry predicate (which only catches
   `httpx.TimeoutException`/`httpx.TransportError`) and crashed the
   in-progress backfill process outright. The resumable design handled the
   consequence correctly — the cursor had persisted at the last completed
   chunk, and simply re-running `backfill` picked up cleanly — but the
   client itself should be hardened to retry this class of error rather
   than relying on the operator to notice and restart. Worth a follow-up
   fix to `src/scanner/rpc/client.py`'s exception handling before Phase 3
   depends on long-lived live connections rather than a one-shot backfill.
2. **No other correctness issues surfaced.** Aside from the transport-layer
   crash above, the full genesis→head scan completed with no data
   integrity issues: the resumed cursor picked up at exactly the right
   block, no gaps or duplicate pools were observed, and the final `done:`
   line's incremental counts matched the delta implied by the cursor
   position at time of the earlier crash.

## What this means for Phase 3

The design survives contact with real data: recall is proven (10/10 gate
pass, using launchpads discovered independently of the fixtures used to
build the classifier), and the identity-collapse mechanism the whole
detection scheme rests on is validated at scale (4.11x collapse across
5,045 real contracts). Precision needs calibration — 89% LAUNCHPAD share
is not a deployable alert rate — but that is weight/threshold tuning
against `docs/superpowers/specs/2026-08-10-calibration-results.md`'s own
corpus, not a redesign. The next plan (Phase 3: live provider WS, mint
tripwire, promotion state machine) should begin from these numbers rather
than the design-time estimates, and should include the SSL retry-handling
fix as a prerequisite given the live path holds a connection open
indefinitely rather than for one backfill run.
