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


def fake_transport(module, seen=None, inspect_entries=None, inspect_active=None):
    """Point every network helper at canned responses."""
    inspect_entries = [] if inspect_entries is None else inspect_entries
    inspect_active = [] if inspect_active is None else inspect_active

    def record(url, token):
        if seen is not None:
            seen.append((url, token))

    def fake_get_json(url, timeout=None, token=""):
        record(url, token)
        if url.endswith("/healthz"):
            return ROUTER_HEALTH
        if url.endswith("/v1/models"):
            return ROUTER_MODELS
        if url.split("?", 1)[0].endswith("/inspect"):
            return {"router": "fleet-llm-router", "count": len(inspect_entries),
                    "active_count": len(inspect_active),
                    "entries": inspect_entries, "active": inspect_active}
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
        self._old_client_token_env = os.environ.get("AI_FLEET_CLIENT_TOKEN_FILE")
        os.environ["AI_FLEET_ROUTER_TOKEN_FILE"] = self._token_path
        os.environ["AI_FLEET_CLIENT_TOKEN_FILE"] = self._token_path
        self.calls = []
        fake_transport(self.mod, self.calls)

    def tearDown(self):
        if self._old_token_env is None:
            os.environ.pop("AI_FLEET_ROUTER_TOKEN_FILE", None)
        else:
            os.environ["AI_FLEET_ROUTER_TOKEN_FILE"] = self._old_token_env
        if self._old_client_token_env is None:
            os.environ.pop("AI_FLEET_CLIENT_TOKEN_FILE", None)
        else:
            os.environ["AI_FLEET_CLIENT_TOKEN_FILE"] = self._old_client_token_env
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
        self.assertTrue(any(url.endswith("/healthz") and token == "" for url, token in self.calls))
        self.assertTrue(
            all(token == "unit-test-token" for url, token in self.calls if not url.endswith("/healthz")),
            "data/operator router requests must carry their configured token",
        )
        self.assertEqual(
            self.mod._router_headers("unit-test-token")["Authorization"],
            "Bearer unit-test-token",
        )
        self.assertNotIn("Authorization", self.mod._router_headers(""))

    def test_router_skips_metrics_and_uses_healthz_without_token(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AI_FLEET_ROUTER_TOKEN_FILE", None)
            os.environ.pop("AI_FLEET_CLIENT_TOKEN_FILE", None)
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
        self.assertFalse(
            any(url.split("?", 1)[0].endswith("/inspect") for url, _ in calls),
            "without a token the plugin must not call authenticated /inspect",
        )
        self.assertIn("token", payload["router"]["metricsError"])
        self.assertFalse(payload["origins"]["ok"])
        self.assertIn("token", payload["origins"]["error"])
        self.assertTrue(all(token == "" for _, token in calls))

    def test_client_and_operator_tokens_are_split(self):
        fd, client_path = tempfile.mkstemp(prefix="ai-fleet-client-token-")
        os.close(fd)
        try:
            Path(client_path).write_text("client-token", encoding="utf-8")
            os.environ["AI_FLEET_CLIENT_TOKEN_FILE"] = client_path
            os.environ["AI_FLEET_ROUTER_TOKEN_FILE"] = self._token_path
            calls = []
            fake_transport(self.mod, calls)
            payload = self.mod.collect_ai_fleet({
                "routerUrls": ["http://router.test:8088"],
                "namespaces": [], "modelDirs": [], "hosts": {},
            })
            self.assertTrue(payload["router"]["ok"])
            self.assertEqual(
                [token for url, token in calls if url.endswith("/v1/models")],
                ["client-token"],
            )
            self.assertEqual(
                [token for url, token in calls if url.endswith("/metrics")],
                ["unit-test-token"],
            )
            self.assertEqual(
                [token for url, token in calls if url.split("?", 1)[0].endswith("/inspect")],
                ["unit-test-token"],
            )
        finally:
            Path(client_path).unlink(missing_ok=True)

    def test_collect_ai_fleet_degrades_without_router(self):
        payload = self.mod.collect_ai_fleet({
            "routerUrls": [], "namespaces": [], "modelDirs": [], "hosts": {},
        })
        self.assertFalse(payload["router"]["ok"])
        self.assertEqual(payload["lanes"], [])
        self.assertFalse(payload["origins"]["ok"])
        self.assertEqual(payload["origins"]["entries"], [])
        self.assertIn("router", payload)

    def test_inspect_metadata_is_sanitized_and_never_emits_prompts(self):
        entries = [{
            "timestamp": "2026-01-02T03:04:05Z",
            "ts": 1767323045.0,
            "request_id": "req-1",
            "client_ip": "192.0.2.77",
            "path": "/v1/chat/completions",
            "model": "demo-model",
            "messages": 3,
            "tools": ["read_file", "terminal"],
            "upstream": "demo-lane",
            "status": 200,
            "duration_ms": 1234.5,
            "user_preview": "SECRET USER PROMPT",
            "body_preview": "SECRET BODY PAYLOAD",
            "authorization": "Bearer SECRET TOKEN",
        }]
        fake_transport(self.mod, self.calls, inspect_entries=entries)
        payload = self.mod.collect_ai_fleet({
            "routerUrls": ["http://router.test:8088"],
            "namespaces": [], "modelDirs": [], "hosts": {},
            "sourceNamespaces": [],
        })
        self.assertTrue(payload["router"]["inspect"]["ok"])
        origin = payload["origins"]
        self.assertTrue(origin["ok"])
        self.assertEqual(origin["requestCount"], 1)
        request = origin["requests"][0]
        self.assertEqual(request["sourceKind"], "ip")
        self.assertEqual(request["sourceLabel"], "192.0.2.77")
        self.assertEqual(request["model"], "demo-model")
        self.assertEqual(request["status"], 200)
        self.assertEqual(request["durationMs"], 1234.5)
        self.assertNotIn("user_preview", request)
        self.assertNotIn("body_preview", request)
        serialized = json.dumps(payload)
        self.assertNotIn("SECRET", serialized)
        self.assertNotIn("unit-test-token", serialized)

    def test_live_inflight_origins_resolve_and_stay_sanitized(self):
        active = [{
            "timestamp": "2026-01-02T03:04:05Z", "ts": 1767323045.0,
            "request_id": "live-1", "client_ip": "192.0.2.50",
            "path": "/v1/chat/completions", "model": "live-model", "messages": 4,
            "tools": ["terminal"], "upstream": "lane-a", "status": 200,
            "phase": "streaming", "in_progress": True, "elapsed_ms": 12345.6,
            "user_preview": "SECRET USER PROMPT",
            "body_preview": "SECRET BODY PAYLOAD",
            "authorization": "Bearer SECRET TOKEN",
        }]
        fake_transport(self.mod, self.calls, inspect_active=active)
        with mock.patch.object(self.mod, "collect_origin_pods", return_value={
                "ok": True, "error": "", "pods": [{
                    "name": "worker-1", "namespace": "agents", "node": "alpha",
                    "ip": "192.0.2.50", "hostNetwork": False}]}):
            payload = self.mod.collect_ai_fleet({
                "routerUrls": ["http://router.test:8088"],
                "namespaces": [], "modelDirs": [], "hosts": {},
                "sourceNamespaces": ["agents"],
            })
        self.assertTrue(payload["router"]["inspect"]["ok"])
        self.assertEqual(payload["router"]["inspect"]["activeCount"], 1)
        origin = payload["origins"]
        self.assertEqual(origin["requestCount"], 0)
        self.assertEqual(origin["activeRequestCount"], 1)
        self.assertEqual(len(origin["active"]), 1)
        live = origin["active"][0]
        self.assertEqual(live["kind"], "pod")
        self.assertEqual(live["label"], "agents/worker-1")
        self.assertEqual(live["activeCount"], 1)
        self.assertTrue(live["inProgress"])
        self.assertEqual(live["phase"], "streaming")
        self.assertEqual(live["elapsedMs"], 12345.6)
        self.assertEqual(live["lastModel"], "live-model")
        self.assertEqual(live["lastUpstream"], "lane-a")
        self.assertEqual(live["tools"], ["terminal"])
        live_req = origin["activeRequests"][0]
        self.assertEqual(live_req["sourceKind"], "pod")
        self.assertTrue(live_req["inProgress"])
        self.assertEqual(live_req["phase"], "streaming")
        self.assertNotIn("user_preview", live_req)
        self.assertNotIn("body_preview", live_req)
        serialized = json.dumps(payload)
        self.assertNotIn("SECRET", serialized)
        self.assertNotIn("unit-test-token", serialized)

        completed = self.mod.collect_origins(
            {"hosts": {}},
            {"pods": []},
            {"pods": []},
            {"inspect": {"ok": True, "error": "", "entries": [], "active": active}},
        )
        self.assertEqual(completed["activeRequestCount"], 1)
        self.assertEqual(completed["entries"], [])
        self.assertEqual(completed["requests"], [])
        self.assertEqual(completed["active"][0]["lastStatus"], 200)

    def test_origins_resolve_pod_node_host_local_and_raw_ip(self):
        entries = [
            {"timestamp": "2026-01-02T03:04:05Z", "ts": 1767323045.0,
             "client_ip": "192.0.2.50", "model": "m1", "upstream": "lane-a",
             "status": 200, "duration_ms": 500, "tools": ["write_file", "terminal"]},
            {"timestamp": "2026-01-02T03:04:06Z", "ts": 1767323046.0,
             "client_ip": "192.0.2.50", "model": "m2", "upstream": "lane-a",
             "status": 503, "duration_ms": 10, "tools": ["terminal"]},
            {"timestamp": "2026-01-02T03:04:07Z", "ts": 1767323047.0,
             "client_ip": "192.0.2.10", "model": "m1", "upstream": "lane-a",
             "status": 200, "duration_ms": 100, "tools": ["read_file"]},
            {"timestamp": "2026-01-02T03:04:08Z", "ts": 1767323048.0,
             "client_ip": "192.0.2.20", "model": "m1", "upstream": "lane-a",
             "status": 200, "duration_ms": 100},
            {"timestamp": "2026-01-02T03:04:09Z", "ts": 1767323049.0,
             "client_ip": "127.0.0.1", "model": "m1", "upstream": "lane-a",
             "status": 200, "duration_ms": 100},
            {"timestamp": "2026-01-02T03:04:10Z", "ts": 1767323050.0,
             "client_ip": "198.51.100.99", "model": "m1", "upstream": "lane-a",
             "status": None, "duration_ms": None},
        ]
        origins = self.mod.collect_origins(
            {"hosts": {"alpha": {"local": True, "ip": "127.0.0.1"},
                       "beta": {"local": False, "ip": "192.0.2.20"}}},
            {"pods": [{"name": "hostnet-agent", "namespace": "kube-system",
                       "node": "alpha", "ip": "192.0.2.10", "hostNetwork": True}],
             "nodes": [{"name": "alpha", "hostname": "alpha",
                        "internalIP": "192.0.2.10"}]},
            {"pods": [{"name": "worker-1", "namespace": "agents", "node": "alpha",
                       "ip": "192.0.2.50", "hostNetwork": False}]},
            {"inspect": {"ok": True, "error": "", "entries": entries}},
        )
        by_kind = {row["kind"]: row for row in origins["entries"]}
        self.assertEqual(by_kind["pod"]["label"], "agents/worker-1")
        self.assertEqual(by_kind["pod"]["node"], "alpha")
        self.assertEqual(by_kind["pod"]["requests"], 2)
        self.assertEqual((by_kind["pod"]["successes"], by_kind["pod"]["failures"]),
                         (1, 1))
        self.assertEqual(by_kind["pod"]["models"], ["m1", "m2"])
        self.assertEqual(by_kind["pod"]["tools"], ["terminal", "write_file"])
        # The host-network pod shares the node IP; it must not mask node attribution.
        self.assertEqual(by_kind["node"]["label"], "alpha")
        self.assertEqual(by_kind["node"]["clientIp"], "192.0.2.10")
        self.assertEqual(by_kind["host"]["label"], "beta")
        self.assertEqual(by_kind["local"]["label"], "alpha")
        self.assertEqual(by_kind["ip"]["label"], "198.51.100.99")
        self.assertEqual(origins["requestCount"], 6)

    def test_collect_origin_pods_wildcard_and_failure(self):
        calls = []

        def fake_run(argv, timeout):
            calls.append(argv)
            return (0, json.dumps({"items": [{
                "metadata": {"name": "agent-1", "namespace": "agents"},
                "spec": {"nodeName": "alpha", "hostNetwork": False},
                "status": {"podIP": "192.0.2.50", "phase": "Running"},
            }]}), "")

        with mock.patch.object(self.mod, "_run", side_effect=fake_run):
            result = self.mod.collect_origin_pods(["*"])
        self.assertTrue(result["ok"])
        self.assertIn("-A", calls[0])
        self.assertEqual(result["pods"][0]["name"], "agent-1")
        self.assertFalse(result["pods"][0]["hostNetwork"])
        with mock.patch.object(self.mod, "_run", return_value=(1, "", "boom")):
            failed = self.mod.collect_origin_pods(["agents"])
        self.assertFalse(failed["ok"])
        self.assertIn("boom", failed["error"])


class RouterTokenConfig(unittest.TestCase):
    def test_config_reads_router_token_file(self):
        mod = load_ai_fleet()
        self.assertEqual(mod._router_token({"routerTokenFile": ""}), "")
        self.assertEqual(mod._router_token({"routerTokenFile": "/nonexistent/token"}), "")
        self.assertEqual(mod._client_token({"clientTokenFile": ""}), "")
        self.assertEqual(mod._client_token({"clientTokenFile": "/nonexistent/token"}), "")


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
        self.assertIn("origins", result)


class OriginUiWiring(unittest.TestCase):
    def test_panel_surfaces_inference_sources_and_origin_tooltip(self):
        panel = (ROOT / "Panel.qml").read_text(encoding="utf-8")
        main = (ROOT / "Main.qml").read_text(encoding="utf-8")
        desktop = (ROOT / "DesktopCard.qml").read_text(encoding="utf-8")
        bar = (ROOT / "BarWidget.qml").read_text(encoding="utf-8")
        row = (ROOT / "components" / "WorkloadRow.qml").read_text(encoding="utf-8")
        self.assertIn('label: "Inference sources"', panel)
        self.assertIn("root.inferenceOriginHost(modelData)", panel)
        self.assertIn("root.inferenceActiveOrigins", panel)
        self.assertIn("In flight", panel)
        self.assertIn("aiOrigins", main)
        self.assertIn("aiActiveOrigins", main)
        self.assertIn("f.origins", desktop)
        self.assertIn("Inference sources", bar)
        self.assertIn("In flight", bar)
        self.assertIn("tooltipText", row)


if __name__ == "__main__":
    unittest.main()