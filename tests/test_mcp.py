"""Tests for the stdio/HTTP MCP surface."""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "config.json"


def load_mcp():
    os.environ["REVERB_MINER_MANAGER_CONFIG"] = str(FIXTURE)
    loader = importlib.machinery.SourceFileLoader("reverb_mcp_test", str(ROOT / "reverb-miner-mcp"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class McpProtocol(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mcp = load_mcp()

    def test_initialize_and_tools_list(self):
        init = self.mcp.handle_rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        self.assertEqual(init["result"]["serverInfo"]["name"], "reverb-miner-manager")
        listing = self.mcp.handle_rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        names = [tool["name"] for tool in listing["result"]["tools"]]
        for expected in ("config_summary", "config_get", "fleet_status",
                         "gpu_status", "reconcile", "miner_control",
                         "strata_status", "strata_control"):
            self.assertIn(expected, names)

    def test_config_tools_are_redacted_and_do_not_need_cluster(self):
        response = self.mcp.handle_rpc({
            "jsonrpc": "2.0", "id": 3, "method": "tools/call",
            "params": {"name": "config_summary", "arguments": {}},
        })
        payload = json.loads(response["result"]["content"][0]["text"])
        self.assertEqual(payload["hosts"], ["alpha", "beta", "winbox"])
        response = self.mcp.handle_rpc({
            "jsonrpc": "2.0", "id": 4, "method": "tools/call",
            "params": {"name": "config_get", "arguments": {}},
        })
        self.assertFalse(response["result"]["isError"])
        self.assertIn("TEST_MINER_API_KEY", response["result"]["content"][0]["text"])

    def test_control_is_refused_unless_allow_control_is_true(self):
        response = self.mcp.handle_rpc({
            "jsonrpc": "2.0", "id": 5, "method": "tools/call",
            "params": {"name": "miner_control", "arguments": {
                "action": "pause", "host": "alpha", "unit": "peakminer-1000"}},
        })
        self.assertTrue(response["result"]["isError"])
        self.assertIn("allow_control", response["result"]["content"][0]["text"])

    def test_strata_control_is_refused_unless_allow_control_is_true(self):
        response = self.mcp.handle_rpc({
            "jsonrpc": "2.0", "id": 7, "method": "tools/call",
            "params": {"name": "strata_control", "arguments": {
                "action": "stop", "host": "winbox"}},
        })
        self.assertTrue(response["result"]["isError"])
        self.assertIn("allow_control", response["result"]["content"][0]["text"])

    def test_strata_status_reports_without_network(self):
        response = self.mcp.handle_rpc({
            "jsonrpc": "2.0", "id": 8, "method": "tools/call",
            "params": {"name": "strata_status", "arguments": {}},
        })
        payload = json.loads(response["result"]["content"][0]["text"])
        self.assertEqual(payload["configured"], 1)
        row = payload["rows"][0]
        self.assertEqual(row["host"], "winbox")
        self.assertEqual(row["state"], "down")
        self.assertIn("no ip configured", row["error"])

    def test_unknown_method_returns_json_rpc_error(self):
        response = self.mcp.handle_rpc({"jsonrpc": "2.0", "id": 6, "method": "nope"})
        self.assertEqual(response["error"]["code"], -32601)

    def test_stdio_server_answers_initialize_and_tool_call(self):
        messages = "\n".join([
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize"}),
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
            json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                        "params": {"name": "config_summary", "arguments": {}}}),
        ]) + "\n"
        env = dict(os.environ)
        env["REVERB_MINER_MANAGER_CONFIG"] = str(FIXTURE)
        completed = subprocess.run(
            [sys.executable, str(ROOT / "reverb-miner-mcp")],
            input=messages, capture_output=True, text=True, timeout=30, env=env, check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        lines = [json.loads(line) for line in completed.stdout.splitlines() if line.strip()]
        self.assertEqual(len(lines), 3)
        self.assertEqual(lines[0]["id"], 1)
        self.assertIn("tools", lines[1]["result"])
        self.assertEqual(lines[2]["id"], 3)
        self.assertFalse(lines[2]["result"]["isError"])

    def test_disabled_mcp_is_refused(self):
        with tempfile_config({"mcp": {"enabled": False}}) as path:
            env = dict(os.environ)
            env["REVERB_MINER_MANAGER_CONFIG"] = str(path)
            completed = subprocess.run(
                [sys.executable, str(ROOT / "reverb-miner-mcp")],
                input="", capture_output=True, text=True, timeout=30, env=env, check=False,
            )
        self.assertEqual(completed.returncode, 2)
        self.assertIn("mcp.enabled is false", completed.stderr)


class _tempfile_config:
    def __init__(self, overrides):
        self.overrides = overrides
        self.tmp = None
        self.path = None

    def __enter__(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        data = json.loads(FIXTURE.read_text())
        for section, value in self.overrides.items():
            if isinstance(value, dict) and isinstance(data.get(section), dict):
                data[section].update(value)
            else:
                data[section] = value
        self.path = Path(self.tmp.name) / "config.json"
        self.path.write_text(json.dumps(data))
        return self.path

    def __exit__(self, *_exc):
        self.tmp.cleanup()


def tempfile_config(overrides):
    return _tempfile_config(overrides)


if __name__ == "__main__":
    unittest.main()
