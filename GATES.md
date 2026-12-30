# Gates

`./run-gates.sh` is self-contained and uses `tests/fixtures/config.json`; it does
not read the user's real config or touch a cluster. Run it in CI or on a build
host, not on an interactive workstation.

| Gate | Check | Pass |
|---|---|---|
| Config | `reverb-miner-config validate --config tests/fixtures/config.json` | summary JSON, exit 0 |
| Example | `python3 reverb-miner-config validate --config config.example.json` | exit 0 |
| Syntax | `python3 -m py_compile ...` over core modules and CLI scripts | exit 0 |
| Unit suite | `python3 -m unittest discover -s tests -p 'test_*.py' -v` | all tests pass |
| MCP surface | `reverb-miner-mcp --config ... --list-tools` and stdio handshake tests | tools list and `config_summary` return JSON-RPC results |
| MCP safety | `miner_control` / `strata_control` with fixture default `mcp.allow_control=false` | returns an error result |
| Windows | `windows/ReverbMinerManager` builds and `config.example.json` parses | build succeeds on a Windows/.NET host |
