# Intelligent visual hierarchy for RMM (io.github.reverb256.miners)

Date: 2026-12-30
Status: Approved (approach B)

## Goal

Make the plugin condensed and organized. The user sees an overall view of the
most important facts first, then clicks a machine for more detail, then one more
clicked layer below that. Reduce on-screen density without hiding data.

## Scope

- In scope: Panel (main window) and DesktopCard of RMM.
- Out of scope: BarWidget (stays a compact glyph). No change to data collection,
  polling, or host wiring.

## Approach B — machine-first hierarchy

Three layers:

- Layer 0 (always visible): compact fleet summary strip.
  - Hashrate, power, GPU count, AI status, gateway status.
  - One row, no scrolling needed to see the big numbers.
- Layer 1 (click a machine): one row per host (machine).
  - Status chip, host name, key stat (hashrate or tok/s), GPU count.
  - Click expands that machine's detail inline.
- Layer 2 (one more click): per-GPU and per-engine detail for that host.
  - GPU rows (temp, power, hashrate, toggle).
  - Inference engines grouped under their host (compact card when more than one).
  - Lanes for that host.

Engines move from a separate top-level section to under their host. This matches
the new optional `host` field in engineMetrics.

## Component changes

- Panel.qml: replace flat sections with summary strip + machine list + detail.
  - Add `selectedMachineKey` state and `toggleMachineDetail(key)`.
  - Reuse MinerRow for layer 1, GPU rows for layer 2.
  - Reuse InferenceEngineCard in compact mode when a host has more than one engine.
- DesktopCard.qml: same hierarchy but smaller; machine rows expand to show GPUs.
- SummaryStrip.qml: keep as layer 0; trim to essential numbers only.
- MachineRow (new or extend MinerRow): layer 1 row with status chip + key stat.
- GpuDetail (new): layer 2 per-GPU detail (already added by active session).

## Data mapping

- Host identity comes from the `host` field in engineMetrics (fallback to lane
  name conventions when missing).
- GPUs already carry host in miner data.
- Engines grouped by `host`; engines without a host fall back to an "unassigned"
  group at the bottom.

## Visual rules (OMARCHY-PLUGIN-DESIGN.md)

- Glass hero / nested tile for layer 0 summary.
- Row card for layer 1 machine rows (accent when live, muted when idle).
- Alert card only for anomalies (down, hot, stale).
- Status chips: accent for active/ok, muted/dim for paused/idle, urgent for down.
- No hardcoded colours; use Commons.Color and Style.
- Fixed widths for numbers so they do not move between polls.

## Motion and accessibility

- Expand/collapse uses Style.duration(120) colour and height transitions.
- Respect reduced motion.
- Keyboard: Enter/Space toggles a machine row; Escape collapses.
- Screen reader: announce expanded/collapsed state.

## Harmonization with omarchy-miners

The same three-layer hierarchy and visual rules should be applied to the
omarchy-miners plugin (DesktopCard.qml and Panel.qml) so both plugins look and
behave the same. Reuse the same component names and layer model. Do this as a
follow-up change in the omarchy-miners repo, not in this branch.

## Risks

- More state in Panel.qml; keep state in one place (selectedMachineKey).
- Fleet-contract tests may assert section order; update tests, not weaken them.
- Compact engine card must still show enough when only one engine exists.
- Host matching must not break when `host` is missing (fallback).

## Handoff

Implement in the active worktree feat/panel-card-language. Run focused tests
(test_ai_fleet, test_fleet_contract, test_local_miner_auth) and gates before PR.
