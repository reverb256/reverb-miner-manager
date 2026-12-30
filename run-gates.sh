#!/usr/bin/env bash
# Reverb Miner Manager gates.
# Uses the tracked generic fixture config so it needs no cluster, SSH keys, or
# private inventory. Run this on CI/the build host, not on the operator workstation.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")"
export REVERB_MINER_MANAGER_CONFIG="${REVERB_MINER_MANAGER_CONFIG:-$PWD/tests/fixtures/config.json}"
export MINERS_NO_CACHE=1
export AI_FLEET_NO_CACHE=1
unset OMARCHY_MINERS_HOSTS

echo "== Python syntax =="
python3 -m py_compile config.py state.py swap.py fleet.py poll.py gpu.py reconcile.py
for script in reverb-miner-config reverb-miner-mcp reverb-miner-swap prl-revenue xmr-revenue miner-control ai-control strata-control; do
  python3 -m py_compile "$script"
done

echo "== Config schema =="
python3 reverb-miner-config validate --config "$REVERB_MINER_MANAGER_CONFIG" >/dev/null
echo "config ok"

echo "== MCP tool surface =="
python3 reverb-miner-mcp --config "$REVERB_MINER_MANAGER_CONFIG" --list-tools >/dev/null
echo "mcp tools ok"

echo "== Model.js lane model tests =="
if command -v node >/dev/null 2>&1; then
  node --test tests/model_lanes.test.mjs
else
  echo "node not found; skipped"
fi

echo "== Unit tests =="
python3 -m unittest discover -s tests -p 'test_*.py' -v

echo "all gates passed"
