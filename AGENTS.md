# AGENTS.md — omarchy-miners

Omarchy bar plugin: miner and local-AI control/status for the fleet GPUs.

Standing rules for every agent working here (Grok Bot fleet, Hermes profiles, OpenHands workers). Short on purpose; keep it accurate.

## Owner

- Owner bot: **Infra**. AI agents handle all engineering work including merges; labels and merges are applied by AI without human approval. Reverb is the creative director, not an engineer and not the reviewer.
- Default branch: `master`.

## Build and test

```bash
for f in $(git ls-files '*.py'); do python3 -m py_compile "$f"; done
python3 -c "import json; m=json.load(open('manifest.json')); assert m['id'].startswith('io.github.reverb256.')"
bash run-gates.sh        # desktop only (needs the Wayland session); see GATES.md
```

- Miner start/stop/pause changes affect live mining: AI agents review and gate these changes; live actions need Reverb's yes.

## Merging

- Never push to `master`. Work on a branch and open a PR.
- AI agents handle all merges: an AI agent reviews the exact head, deployment consequences, safety, rollback and relevant checks, posts evidence as a PR comment, then adds `ready-to-merge`. The `merge-when-green` workflow squash-merges once every check on the head commit is green. No human approval is required; never hold a PR for the creative director.
- No force-push, rebase, amend or `--no-verify`. If a PR is behind, merge `master` into the branch (the gate does this itself with a merge-style update-branch).
- Builds and tests run in CI, on the k3s ARC runner scale sets (`arc-<repo>`).
  zephyr is the operator's desktop, **not a work lane**: never run builds,
  suites, pytest loops or retry storms there. Never on sentry or forge. See R107.

## Visual style

- Follow the fleet visual system in `DesktopCard.qml` and `components/DesktopRow.qml`; the drop-down panel and all rows use the same glass surfaces, pill chips, and tone rules.
- Colour comes only from `Commons.Color` and `Style`: `accent` marks nominal active/selected state, `urgent` is reserved for anomalies and stop confirms, and `muted`/dim mark paused/idle. No hardcoded hex.
- Workspace rule: `OMARCHY-PLUGIN-DESIGN.md` at the `~/Work` root.

## Secrets and personal details

- No secrets, tokens, keys, `.env` files, databases or tool/session state (`.hermes/`, `.cursor/`, `.claude/` and the like) in any commit. Stage explicit paths; never `git add -A` or `git add .`.
- No personal details: real names, addresses, city, phone numbers, or home network layout.
- Commit as `Reverb <129622142+reverb256@users.noreply.github.com>`.
- A leakguard block is a finding to report, never something to work around.
