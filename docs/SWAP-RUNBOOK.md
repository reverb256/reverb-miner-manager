# Card swap runbook

This runbook covers card ownership and card-by-card mining swaps. The same
pattern fits other surfaces: overlap, prove, shift, drain, receipt. Report
user-visible errors, capacity dip, latency, and lost work as four separate
measurements. Never blend them into one "zero downtime" claim.

The ledger in `swap.py` records decisions, guards, timestamps, and receipts.
It does not run live miner changes or measure hashrate by itself. Operators (or
a later control integration) supply the proof and observations.

## Swap budget

```
visible gap = detect + drain + stop + resource-free observed + boot + load
              + warm + prove + shift - overlap - queue cover
```

Overlap capacity and queue cover are the terms that can drive the visible gap
to zero. Where neither exists, the honest label is a capacity dip with a named
percentage, or queue-held with zero failed work inside the deadline.

## State machine and guards

The transitions, actions, and guard names are data in
`state_machines.swap`. Default states:

`stable_old` → `staged` → `proved` → `shifting` → `draining_old` →
`stable_new`, plus `rolling_back` and `failed_safe`.

Guards fail closed. Missing evidence is a refusal, never a pass.

| Action | Required guard evidence |
|---|---|
| `stage` | Card has one recorded owner; `old_owner` matches; `old_version`, `new_version`, `new_config_hash` are set; `new_version` differs from `old_version`; `autotune_cache_version` equals `new_version` (configurable). |
| `prove` | `proof` object with `kind`, `passed: true`, `receipt_hash`, positive `samples` and `window_seconds`; mining proof needs `accepted_shares >= 1`, `stale`, `rejected`, and a window at least `swap.share_window_seconds`. |
| `shift` | `rollback_trigger` names the automatic rollback signals before traffic moves; the rollback target was already proved. |
| `drain` | `new_accepts_work: true` and `old_stopped_accepting: true`. Old drains only after the new version accepts work. |
| `promote` | `old_drained: true` and `resource_released: true`; optional positive `rollback_drill_seconds`. |
| `rollback` | `rollback_target` is a version that was proved; ownership returns to that version's owner. |
| `fail` | Non-empty `reason`; receipt is written. |
| `reset` | Returns `rolling_back` or `failed_safe` to `stable_old`. |

Refused states include: shifting before prove passes, draining old before the
new version accepts work, two owners of one card, rollback to a version that
was never proved, and a second swap starting while one is mid-drain.

Every action needs a unique `event_id`. A replayed event id is refused with
`REPLAYED_EVENT` and changes no state. State is written atomically to
`swap.state_file`; a corrupt state file is refused without overwrite.

## Card ownership mutex

- `acquire` gives one owner a card; a second owner is refused with
  `OWNER_CONFLICT`.
- `release` is refused while a swap is active.
- Ownership moves to `new_owner` only on `promote`.
- Rollback returns ownership to the version's owner.

## Card-by-card roll

Use the canary card first. The rest of the fleet is the overlap capacity: one
card drains while the others keep mining.

1. `plan`: order the roll canary first and check each step's expected fleet
   hashrate against `swap.min_fleet_hashrate_ratio` (default `0.85`). A plan
   below the floor is not approved.
2. `acquire` the card for the old owner.
3. `stage` the new miner/config; version the autotune cache with the new
   binary and keep it on disk.
4. `prove` the canary with accepted shares at expected difficulty in the named
   share window. Also watch stale share rate, reject rate, power, and
   temperature.
5. `shift` with the rollback trigger written first.
6. `drain`: stop accepting new work, finish or abandon the current share by a
   named rule, observe VRAM freed and clocks settled, then start the new
   version.
7. `promote`: first accepted share passed, old resources released, and the
   receipt is written. Count the card back into fleet capacity and continue to
   the next card.

For a same-card change with no overlap, report the measured capacity dip and
lost hashrate-minutes. Do not call it zero downtime.

## Mining receipt

Per card (`mining_card_receipt` / `mining-roll-receipt` input `cards[]`):

- `old_version`, `new_version`, `new_config_hash`, `autotune_cache_version`
- payout address hash only (`wallet_address` is hashed; the raw address is
  never written to the receipt)
- `stop_ts`, `first_accepted_ts`, `gap_seconds`
- `baseline_hashrate`, `lost_hashrate_minutes`
  (`baseline_hashrate * gap_seconds / 60`)
- `hashrate_before`, `hashrate_during`, `hashrate_after`
- `power_peak_w`, `temp_peak_c`
- `shares`: accepted, stale, rejected in the named window
- `proved`, `rejected_share_spike`, `cache_versioned`, `receipt_hash`

Fleet (`mining_roll_receipt`):

- `baseline_fleet_hashrate`
- `minimum_fleet_hashrate` and `minimum_fleet_hashrate_ratio` from
  `fleet_hashrate_samples` (observed, not assumed)
- `capacity_dip_percent` = `1 - ratio`
- `planned_minimum_fleet_ratio` (plan-time baseline estimate)
- `lost_hashrate_minutes` total, `rejected_share_spikes`
- `wallet_address_hash` (all cards must match; mismatch is refused)
- `good_swap`: true only when every card is proved, no rejected-share spike,
  autotune caches are versioned, the minimum fleet ratio was observed, and it
  meets the floor
- `rollback` target and timed drill seconds when supplied
- `receipt_hash`

If `fleet_hashrate_samples` is missing, `measured` is false,
`minimum_fleet_hashrate_ratio` is null, and `good_swap` is false. Unknown is
not green.

## CLI and MCP

```bash
# order the roll, canary first
reverb-miner-swap plan --input cards.json

# apply a ledger action (every payload has action, card, event_id)
reverb-miner-swap apply --input stage.json

# inspect card state and last receipt
reverb-miner-swap status [card]

# assemble a content-free mining receipt
reverb-miner-swap mining-receipt --input roll.json
```

Exit codes: `0` ok/approved, `1` named refusal or unapproved plan, `2` config
error. `--state PATH` overrides `swap.state_file`.

MCP tools: `swap_status`, `swap_plan`, `swap_receipt` (read-only), and
`swap_action` (requires `mcp.allow_control: true`). Receipt files are written
to `swap.receipt_dir` (default: `receipts/` beside the state file).

## Honesty constraint

A receipt records supplied observations and guards. No live swap drill,
filled-context probe, or hardware measurement is claimed until one is actually
run and its receipt is stored. Until then the honest labels are planned drain,
capacity dip with a measured percentage, and queue-held with zero failures
inside the deadline.
