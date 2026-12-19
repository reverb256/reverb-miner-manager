# Contributing

1. Keep the repo free of private inventory: no personal host names, private IPs,
   credentials, or homelab paths. Runtime inventory belongs in the user's JSON
   config or the tracked generic fixture `tests/fixtures/config.json`.
2. Make new behavior config-driven. Update `config.py`, `config.example.json`,
   the fixture, and `README.md` together when the schema changes.
3. Keep read-only paths read-only: status tools must never mutate hosts or the
   cluster. Control paths stay explicit, confirmed, and gated.
4. Add or update hermetic tests under `tests/`. The suite must run with Python
   stdlib only, no cluster, no SSH, and no network.
5. Open a PR and let the PR CI check run. Do not commit credentials.
