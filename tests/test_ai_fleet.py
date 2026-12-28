"""Hermetic tests for the folded-in AI fleet collector and its MCP tool.

No router, no cluster, no ssh: the network helpers are mocked, so the suite
runs anywhere and never touches the live fleet.
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "config.json"


def load_ai_fleet():
    os.environ["REVERB_MINER_MANAGER_CONFIG"] = str(FIXTURE)
    loader = importlib.machinery.SourceFileLoader("ai_fleet_test", str(ROOT / "ai-fleet.py"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


ROUTER_HEALTH = {"status": "ok", "model": "test-model", "service": "strata"}
ROUTER_MODELS = {"data": [
    {"id": "qwen4", "owned_by": "fleet-llm-router",
     "meta": {"qwen4_chain": ["lane-a", "lane-b"], "context": 204800,
              "concurrency": 8, "capabilities": ["tools"]}},
    {"id": "lane-a", "owned_by": "fleet-llm-router",
     "meta": {"upstream": "lane-a", "concurrency": 8, "context": 204800,
              "capabilities": ["tools"], "tools": True}},
    {"id": "lane-b", "owned_by": "fleet-llm-router",
     "meta": {"upstream": "lane-b", "concurrency": 1, "context": 204800}},
]}
METRICS_TEXT = """# HELP fleet_llm_router_active_requests
fleet_llm_router_active_requests 3
fleet_llm_router_admission_active 2
fleet_llm_router_admission_waiting 1
fleet_llm_router_admission_wait_seconds_count 4
fleet_llm_router_admission_wait_seconds_sum 6.6
fleet_llm_router_requests_total{upstream="lane-a",endpoint="/v1/chat",status="200"} 10
fleet_llm_router_upstream_healthy{upstream="lane-a"} 1
fleet_llm_router_upstream_healthy{upstream="lane-b"} 0
fleet_llm_router_routing_decisions_total{selected_upstream="lane-a",model="qwen4"} 10
"""


def fake_transport(module, seen=None):
    """Point every network helper at canned responses."""
    def record(url, token):
        if seen is not None:
            seen.append((url, token))

    def fake_get_json(url, timeout=None, token=""):
        record(url, token)
        if url.endswith("/healthz"):
            return ROUTER_HEALTH
        if url.endswith("/v1/models"):
            return ROUTER_MODELS
        raise AssertionError(f"unexpected json url {url}")

    def fake_get_text(url, timeout=None, token=""):
        record(url, token)
        if url.endswith("/metrics"):
            return METRICS_TEXT
        raise AssertionError(f"unexpected text url {url}")

    module._get_json = fake_get_json
    module._get_text = fake_get_text
    module._run = lambda argv, timeout: (0, "", "")


class Collector(unittest.TestCase):
    def setUp(self):
        self.mod = load_ai_fleet()
        fd, self._token_path = tempfile.mkstemp(prefix="ai-fleet-token-")
        os.close(fd)
        Path(self._token_path).write_text("unit-test-token", encoding="utf-8")
        self._old_token_env = os.environ.get("AI_FLEET_ROUTER_TOKEN_FILE")
        os.environ["AI_FLEET_ROUTER_TOKEN_FILE"] = self._token_path
        self.calls = []
        fake_transport(self.mod, self.calls)

    def tearDown(self):
        if self._old_token_env is None:
            os.environ.pop("AI_FLEET_ROUTER_TOKEN_FILE", None)
        else:
            os.environ["AI_FLEET_ROUTER_TOKEN_FILE"] = self._old_token_env
        Path(self._token_path).unlink(missing_ok=True)

    def test_summarize_metrics_reads_admission_concurrency(self):
        metrics = self.mod.parse_prometheus(METRICS_TEXT)
        summary = self.mod.summarize_metrics(metrics)
        self.assertEqual(summary["activeRequests"], 3)
        self.assertEqual(summary["admissionActive"], 2)
        self.assertEqual(summary["admissionWaiting"], 1)
        self.assertEqual(summary["admissionWaitSecondsMean"], 1.65)
        self.assertEqual(summary["requestsTotal"], 10)
        self.assertTrue(summary["upstreamHealthy"]["lane-a"])
        self.assertFalse(summary["upstreamHealthy"]["lane-b"])

    def test_collect_ai_fleet_returns_lanes_with_concurrency(self):
        payload = self.mod.collect_ai_fleet({
            "routerUrls": ["http://router.test:8088"],
            "namespaces": [],
            "modelDirs": [],
            "hosts": {},
        })
        self.assertTrue(payload["initialized"])
        self.assertTrue(payload["router"]["ok"])
        self.assertEqual(payload["router"]["health"]["status"], "ok")
        names = {lane["name"]: lane for lane in payload["lanes"]}
        self.assertIn("lane-a", names)
        self.assertEqual(names["lane-a"]["concurrency"], 8)
        self.assertEqual(names["lane-a"]["healthy"], True)
        self.assertEqual(names["lane-b"]["concurrency"], 1)
        self.assertEqual(names["lane-b"]["healthy"], False)
        self.assertTrue(any(url.endswith("/healthz") for url, _ in self.calls))
        self.assertTrue(
            all(token == "unit-test-token" for _, token in self.calls),
            "every router request must carry the configured token",
        )
        self.assertEqual(
            self.mod._router_headers("unit-test-token")["Authorization"],
            "Bearer unit-test-token",
        )
        self.assertNotIn("Authorization", self.mod._router_headers(""))

    def test_router_skips_metrics_and_uses_healthz_without_token(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AI_FLEET_ROUTER_TOKEN_FILE", None)
            calls = []
            fake_transport(self.mod, calls)
            payload = self.mod.collect_ai_fleet({
                "routerUrls": ["http://router.test:8088"],
                "namespaces": [], "modelDirs": [], "hosts": {},
            })
        self.assertTrue(payload["router"]["ok"])
        self.assertEqual(payload["router"]["health"]["status"], "ok")
        self.assertTrue(any(url.endswith("/healthz") for url, _ in calls))
        self.assertFalse(
            any(url.endswith("/metrics") for url, _ in calls),
            "without a token the plugin must not call authenticated /metrics",
        )
        self.assertIn("token", payload["router"]["metricsError"])
        self.assertTrue(all(token == "" for _, token in calls))

    def test_collect_ai_fleet_degrades_without_router(self):
        payload = self.mod.collect_ai_fleet({
            "routerUrls": [], "namespaces": [], "modelDirs": [], "hosts": {},
        })
        self.assertFalse(payload["router"]["ok"])
        self.assertEqual(payload["lanes"], [])
        self.assertIn("router", payload)


class RouterTokenConfig(unittest.TestCase):
    def test_config_reads_router_token_file(self):
        mod = load_ai_fleet()
        self.assertEqual(mod._router_token({"routerTokenFile": ""}), "")
        self.assertEqual(mod._router_token({"routerTokenFile": "/nonexistent/token"}), "")


class TimeoutHandling(unittest.TestCase):
    def setUp(self):
        self.mod = load_ai_fleet()

    def test_run_timeout_returns_error_tuple(self):
        with mock.patch.object(
            self.mod.subprocess, "run",
            side_effect=subprocess.TimeoutExpired(["ssh", "host", "true"], 5),
        ):
            code, out, err = self.mod._run(["ssh", "host", "true"], 5)
        self.assertEqual(code, 124)
        self.assertEqual(out, "")
        self.assertIn("timeout", err.lower())

    def test_remote_gpu_timeout_is_a_failed_row_not_a_crash(self):
        with mock.patch.object(
            self.mod.subprocess, "run",
            side_effect=subprocess.TimeoutExpired(["ssh", "alpha", "nvidia-smi"], 5),
        ):
            result = self.mod.collect_gpus({"alpha": {"local": False, "ssh": "alpha"}})
        self.assertFalse(result["ok"])
        self.assertEqual(len(result["hosts"]), 1)
        self.assertEqual(result["hosts"][0]["host"], "alpha")
        self.assertFalse(result["hosts"][0]["ok"])
        self.assertIn("timeout", result["hosts"][0]["error"].lower())

    def test_collect_ai_fleet_survives_unreachable_gpu_host(self):
        with mock.patch.object(
            self.mod.subprocess, "run",
            side_effect=subprocess.TimeoutExpired(["ssh", "alpha", "nvidia-smi"], 5),
        ):
            payload = self.mod.collect_ai_fleet({
                "routerUrls": [], "namespaces": [], "modelDirs": [],
                "hosts": {"alpha": {"local": False, "ssh": "alpha"}},
            })
        self.assertTrue(payload["initialized"])
        self.assertFalse(payload["gpus"]["ok"])
        self.assertEqual(payload["gpus"]["hosts"][0]["host"], "alpha")


class McpSurface(unittest.TestCase):
    def test_ai_fleet_status_tool_is_listed(self):
        os.environ["REVERB_MINER_MANAGER_CONFIG"] = str(FIXTURE)
        loader = importlib.machinery.SourceFileLoader(
            "reverb_mcp_ai_test", str(ROOT / "reverb-miner-mcp"))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        module = importlib.util.module_from_spec(spec)
        loader.exec_module(module)
        names = [tool["name"] for tool in module.TOOLS]
        self.assertIn("ai_fleet_status", names)

    def test_ai_fleet_status_tool_is_read_only_and_degrades_offline(self):
        os.environ["REVERB_MINER_MANAGER_CONFIG"] = str(FIXTURE)
        loader = importlib.machinery.SourceFileLoader(
            "reverb_mcp_ai_offline", str(ROOT / "reverb-miner-mcp"))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        module = importlib.util.module_from_spec(spec)
        loader.exec_module(module)
        # The fixture's router url points at a dead port; the tool must
        # degrade, not raise.
        result = module.call_tool("ai_fleet_status", {})
        self.assertIn("router", result)
        self.assertIn("lanes", result)


if __name__ == "__main__":
    unittest.main()