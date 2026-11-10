# Contributing

`master` is guarded by `.github/workflows/merge-when-green.yaml` (copied from
reverb256/homelab-ops). Never push to `master` and never run `gh pr merge`.

1. Open a PR from a branch.
2. `ci` (job `check`, on the self-hosted `arc-omarchy-miners` runner) must be green.
3. Add the `ready-to-merge` label after reading the diff. The gate squash-merges
   once every check on the head SHA is green and the branch is not behind.

The update-branch step uses the fleet-merge-gate GitHub App when
`vars.MERGE_GATE_APP_ID` and `secrets.MERGE_GATE_APP_PRIVATE_KEY` are set and the
App is installed on this repo; otherwise it falls back to `GITHUB_TOKEN`.
