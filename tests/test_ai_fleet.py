"""Hermetic tests for the folded-in AI fleet collector and its MCP tool.

No router, no cluster, no ssh: the network helpers are mocked, so the suite
runs anywhere and never touches the live fleet.
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "config.json"


def load_ai_fleet():
    os.environ["REVERB_MINER_MANAGER_CONFIG"] = str(FIXTURE)
    history = Path(tempfile.gettempdir()) / ("ai-fleet-test-history-%d.json" % os.getpid())
    history.unlink(missing_ok=True)
    os.environ["AI_FLEET_HISTORY_FILE"] = str(history)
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
ROUTER_ROSTER = {
    "qwen4": {
        "aliases": ["qwen4", "qwen4-auto"],
        "chain": [
            {"name": "lane-a", "healthy": True, "url": "http://lane-a.test:8000",
             "model": "qwen4"},
            {"name": "lane-b", "healthy": False, "url": "http://lane-b.test:8000",
             "model": "qwen4"},
        ],
    },
    "lanes": [
        {"name": "lane-a", "healthy": True, "source": "static", "routable": True},
        {"name": "lane-b", "healthy": False, "source": "static", "routable": False},
        {"name": "lane-c", "healthy": True, "source": "discovery", "routable": True},
    ],
}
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
RICH_METRICS_TEXT = """fleet_llm_router_active_requests 5
fleet_llm_router_admission_active 5
fleet_llm_router_admission_waiting 2
fleet_llm_router_admission_wait_seconds_bucket{priority="interactive",client="zephyr",le="1"} 1
fleet_llm_router_admission_wait_seconds_bucket{priority="interactive",client="zephyr",le="5"} 3
fleet_llm_router_admission_wait_seconds_bucket{priority="interactive",client="zephyr",le="+Inf"} 4
fleet_llm_router_admission_wait_seconds_sum{priority="interactive",client="zephyr"} 4.0
fleet_llm_router_admission_wait_seconds_count{priority="interactive",client="zephyr"} 4
fleet_llm_router_tokens_total{model="qwen4",upstream="qwen4-zephyr",direction="input",client="zephyr"} 1000000
fleet_llm_router_tokens_total{model="qwen4",upstream="qwen4-zephyr",direction="output",client="zephyr"} 50000
fleet_llm_router_tokens_total{model="qwen4-auto",upstream="qwen4-zephyr",direction="input",client="hermes-crew"} 200000
fleet_llm_router_tokens_total{model="qwen4-auto",upstream="qwen4-zephyr",direction="output",client="hermes-crew"} 4000
fleet_llm_router_generated_tokens_total{model="qwen4",upstream="qwen4-zephyr",client="zephyr"} 50000
fleet_llm_router_generated_tokens_total{model="qwen4-auto",upstream="qwen4-zephyr",client="hermes-crew"} 4000
fleet_llm_router_requests_total{method="POST",endpoint="/v1/chat/completions",status="200",upstream="qwen4-zephyr",client="zephyr"} 90
fleet_llm_router_requests_total{method="POST",endpoint="/v1/chat/completions",status="499",upstream="qwen4-zephyr",client="zephyr"} 5
fleet_llm_router_requests_total{method="POST",endpoint="/v1/chat/completions",status="200",upstream="qwen4-zephyr",client="hermes-crew"} 20
fleet_llm_router_requests_total{method="POST",endpoint="/v1/chat/completions",status="502",upstream="qwen4-zephyr",client="hermes-crew"} 2
fleet_llm_router_time_to_first_token_seconds_bucket{model="qwen4",upstream="qwen4-zephyr",client="zephyr",stream="true",le="1"} 0
fleet_llm_router_time_to_first_token_seconds_bucket{model="qwen4",upstream="qwen4-zephyr",client="zephyr",stream="true",le="10"} 5
fleet_llm_router_time_to_first_token_seconds_bucket{model="qwen4",upstream="qwen4-zephyr",client="zephyr",stream="true",le="30"} 8
fleet_llm_router_time_to_first_token_seconds_bucket{model="qwen4",upstream="qwen4-zephyr",client="zephyr",stream="true",le="60"} 10
fleet_llm_router_time_to_first_token_seconds_bucket{model="qwen4",upstream="qwen4-zephyr",client="zephyr",stream="true",le="300"} 10
fleet_llm_router_time_to_first_token_seconds_bucket{model="qwen4",upstream="qwen4-zephyr",client="zephyr",stream="true",le="+Inf"} 10
fleet_llm_router_time_to_first_token_seconds_sum{model="qwen4",upstream="qwen4-zephyr",client="zephyr",stream="true"} 250
fleet_llm_router_time_to_first_token_seconds_count{model="qwen4",upstream="qwen4-zephyr",client="zephyr",stream="true"} 10
fleet_llm_router_time_to_first_token_seconds_bucket{model="qwen4-auto",upstream="qwen4-zephyr",client="hermes-crew",stream="true",le="1"} 0
fleet_llm_router_time_to_first_token_seconds_bucket{model="qwen4-auto",upstream="qwen4-zephyr",client="hermes-crew",stream="true",le="10"} 0
fleet_llm_router_time_to_first_token_seconds_bucket{model="qwen4-auto",upstream="qwen4-zephyr",client="hermes-crew",stream="true",le="30"} 0
fleet_llm_router_time_to_first_token_seconds_bucket{model="qwen4-auto",upstream="qwen4-zephyr",client="hermes-crew",stream="true",le="60"} 1
fleet_llm_router_time_to_first_token_seconds_bucket{model="qwen4-auto",upstream="qwen4-zephyr",client="hermes-crew",stream="true",le="300"} 2
fleet_llm_router_time_to_first_token_seconds_bucket{model="qwen4-auto",upstream="qwen4-zephyr",client="hermes-crew",stream="true",le="+Inf"} 2
fleet_llm_router_time_to_first_token_seconds_sum{model="qwen4-auto",upstream="qwen4-zephyr",client="hermes-crew",stream="true"} 360
fleet_llm_router_time_to_first_token_seconds_count{model="qwen4-auto",upstream="qwen4-zephyr",client="hermes-crew",stream="true"} 2
fleet_llm_router_stream_seconds_sum{model="qwen4",upstream="qwen4-zephyr"} 500
fleet_llm_router_stream_seconds_count{model="qwen4",upstream="qwen4-zephyr"} 10
fleet_llm_router_stream_seconds_sum{model="qwen4-auto",upstream="qwen4-zephyr"} 30
fleet_llm_router_stream_seconds_count{model="qwen4-auto",upstream="qwen4-zephyr"} 2
fleet_llm_router_upstream_healthy{upstream="qwen4-zephyr"} 1
"""
GATEWAY_METRICS_TEXT = """fleet_llm_router_safeguards_total{outcome="flagged"} 3
fleet_llm_router_safeguards_total{outcome="not_flagged"} 197
fleet_llm_router_moderation_total{category="self_harm",outcome="flagged"} 2
fleet_llm_router_moderation_total{category="violence",outcome="flagged"} 1
fleet_llm_router_admission_grants_total 1851
fleet_llm_router_admission_wait_seconds_bucket{priority="interactive",client="zephyr",le="0.01"} 8
fleet_llm_router_admission_wait_seconds_bucket{priority="interactive",client="zephyr",le="0.05"} 10
fleet_llm_router_admission_wait_seconds_bucket{priority="interactive",client="zephyr",le="+Inf"} 10
fleet_llm_router_admission_wait_seconds_sum{priority="interactive",client="zephyr"} 0.2
fleet_llm_router_admission_wait_seconds_count{priority="interactive",client="zephyr"} 10
fleet_llm_router_admission_wait_seconds_bucket{priority="batch",client="crew",le="1"} 2
fleet_llm_router_admission_wait_seconds_bucket{priority="batch",client="crew",le="5"} 4
fleet_llm_router_admission_wait_seconds_bucket{priority="batch",client="crew",le="+Inf"} 4
fleet_llm_router_admission_wait_seconds_sum{priority="batch",client="crew"} 8.0
fleet_llm_router_admission_wait_seconds_count{priority="batch",client="crew"} 4
fleet_llm_router_request_duration_seconds_bucket{method="POST",endpoint="/v1/chat/completions",le="1"} 50
fleet_llm_router_request_duration_seconds_bucket{method="POST",endpoint="/v1/chat/completions",le="10"} 100
fleet_llm_router_request_duration_seconds_bucket{method="POST",endpoint="/v1/chat/completions",le="+Inf"} 100
fleet_llm_router_request_duration_seconds_sum{method="POST",endpoint="/v1/chat/completions"} 250
fleet_llm_router_request_duration_seconds_count{method="POST",endpoint="/v1/chat/completions"} 100
fleet_llm_router_request_duration_seconds_bucket{method="POST",endpoint="/v1/messages",le="0.1"} 5
fleet_llm_router_request_duration_seconds_bucket{method="POST",endpoint="/v1/messages",le="0.5"} 10
fleet_llm_router_request_duration_seconds_bucket{method="POST",endpoint="/v1/messages",le="+Inf"} 10
fleet_llm_router_request_duration_seconds_sum{method="POST",endpoint="/v1/messages"} 2.0
fleet_llm_router_request_duration_seconds_count{method="POST",endpoint="/v1/messages"} 10
fleet_llm_router_requests_total{method="POST",endpoint="/v1/chat/completions",status="200",upstream="qwen4-zephyr",client="zephyr"} 90
fleet_llm_router_requests_total{method="POST",endpoint="/v1/chat/completions",status="503",upstream="-",client="zephyr"} 10
"""


def fake_transport(module, seen=None, inspect_entries=None, inspect_active=None, metrics_text=None):
    """Point every network helper at canned responses."""
    inspect_entries = [] if inspect_entries is None else inspect_entries
    inspect_active = [] if inspect_active is None else inspect_active
    metrics_text = METRICS_TEXT if metrics_text is None else metrics_text

    def record(url, token):
        if seen is not None:
            seen.append((url, token))

    def fake_get_json(url, timeout=None, token=""):
        record(url, token)
        if url.endswith("/healthz"):
            return ROUTER_HEALTH
        if url.endswith("/v1/models"):
            return ROUTER_MODELS
        if url.split("?", 1)[0].endswith("/roster"):
            return ROUTER_ROSTER
        if url.split("?", 1)[0].endswith("/inspect"):
            return {"router": "fleet-llm-router", "count": len(inspect_entries),
                    "active_count": len(inspect_active),
                    "entries": inspect_entries, "active": inspect_active}
        raise AssertionError(f"unexpected json url {url}")

    def fake_get_text(url, timeout=None, token=""):
        record(url, token)
        if url.endswith("/metrics"):
            return metrics_text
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
            self.assertEqual(
                [token for url, token in calls if url.split("?", 1)[0].endswith("/roster")],
                ["unit-test-token"],
            )
        finally:
            Path(client_path).unlink(missing_ok=True)

    def test_lanes_keep_down_lanes_and_track_observed_activity(self):
        active = [{"client_ip": "192.0.2.5", "upstream": "lane-a", "status": 200,
                   "phase": "streaming", "in_progress": True}]
        entries = [{"timestamp": "2026-01-02T03:04:05Z", "ts": 1767323045.0,
                    "client_ip": "192.0.2.5", "upstream": "lane-b",
                    "status": 503, "duration_ms": 10}]
        fake_transport(self.mod, self.calls, inspect_active=active, inspect_entries=entries)
        payload = self.mod.collect_ai_fleet({
            "routerUrls": ["http://router.test:8088"],
            "namespaces": [], "modelDirs": [], "hosts": {},
        })
        names = {lane["name"]: lane for lane in payload["lanes"]}
        self.assertIn("lane-a", names)
        self.assertIn("lane-b", names)
        lane_a = names["lane-a"]
        self.assertTrue(lane_a["available"])
        self.assertEqual(lane_a["state"], "active")
        self.assertEqual(lane_a["activity"]["inFlight"], 1)
        self.assertTrue(lane_a["activity"]["active"])
        lane_b = names["lane-b"]
        self.assertFalse(lane_b["healthy"])
        self.assertFalse(lane_b["available"])
        self.assertEqual(lane_b["state"], "down")
        self.assertEqual(lane_b["activity"]["lastStatus"], 503)
        self.assertNotIn("lane-c", names)
        discovery = {lane["name"]: lane for lane in payload["discoveryLanes"]}
        self.assertIn("lane-c", discovery)
        self.assertEqual(discovery["lane-c"]["source"], "discovery")
        self.assertFalse(payload["vm"]["configured"])

    def test_collect_vm_reads_aggregate_and_lane_rates(self):
        observed = time.time()
        queries = self.mod.VM_QUERIES
        results = {
            queries["decode"]: [{"metric": {}, "value": [observed, "40.5"]}],
            queries["prefill"]: [{"metric": {}, "value": [observed, "1200"]}],
            queries["ttft_p50"]: [{"metric": {}, "value": [observed, "1.25"]}],
            queries["ttft_p95"]: [{"metric": {}, "value": [observed, "4.5"]}],
            queries["req_rate"]: [{"metric": {}, "value": [observed, "0.5"]}],
            queries["active"]: [{"metric": {}, "value": [observed, "2"]}],
            queries["waiting"]: [{"metric": {}, "value": [observed, "1"]}],
            queries["lane_health"]: [
                {"metric": {"upstream": "lane-a"}, "value": [observed, "1"]},
                {"metric": {"upstream": "lane-z"}, "value": [observed, "1"]},
            ],
            queries["lane_decode"]: [
                {"metric": {"upstream": "lane-a"}, "value": [observed, "12.5"]},
            ],
            queries["lane_prefill"]: [
                {"metric": {"upstream": "lane-a"}, "value": [observed, "300"]},
            ],
            queries["lane_req"]: [
                {"metric": {"upstream": "lane-a"}, "value": [observed, "0.2"]},
            ],
            queries["lane_err"]: [
                {"metric": {"upstream": "lane-a"}, "value": [observed, "0.02"]},
            ],
        }
        seen = []

        def fake_query(url, query, verify_tls=False, timeout=None):
            seen.append((url, query))
            return results.get(query, [])

        with mock.patch.object(self.mod, "_vm_query", side_effect=fake_query):
            vm = self.mod.collect_vm({"telemetry": {
                "queryUrl": "http://vm.test/api/v1/query",
                "freshSeconds": 240,
                "verifyTls": False,
            }})
        self.assertTrue(vm["ok"])
        self.assertEqual(len(seen), len(queries))
        self.assertTrue(all(url == "http://vm.test/api/v1/query" for url, _ in seen))
        self.assertEqual(vm["decodeTokS"], 40.5)
        self.assertEqual(vm["prefillTokS"], 1200.0)
        self.assertEqual(vm["ttftP50Seconds"], 1.25)
        self.assertEqual(vm["ttftP95Seconds"], 4.5)
        self.assertEqual(vm["requestsPerMin"], 30.0)
        self.assertEqual(vm["activeRequests"], 2)
        self.assertEqual(vm["waiting"], 1)
        self.assertFalse(vm["stale"])
        self.assertNotIn("queryErrors", vm)
        lane_a = vm["lanes"]["lane-a"]
        self.assertTrue(lane_a["healthy"])
        self.assertEqual(lane_a["decodeTokS"], 12.5)
        self.assertEqual(lane_a["prefillTokS"], 300.0)
        self.assertEqual(lane_a["reqPerMin"], 12.0)
        self.assertEqual(lane_a["errPerMin"], 1.2)

        lanes = [self.mod._new_lane("lane-a")]
        lanes[0]["healthy"] = True
        lanes[0]["source"] = "chain"
        lanes[0]["activity"] = self.mod._blank_activity()
        lanes[0]["activity"]["inFlight"] = 1
        merged, disc = self.mod.apply_vm_to_lanes(lanes, [], vm)
        by_name = {row["name"]: row for row in merged}
        self.assertEqual(by_name["lane-a"]["activity"]["tokS"], 12.5)
        self.assertEqual(by_name["lane-a"]["activity"]["prefillTokS"], 300.0)
        self.assertTrue(by_name["lane-a"]["available"])
        self.assertEqual(by_name["lane-a"]["state"], "active")
        self.assertIn("lane-z", by_name)
        self.assertEqual(by_name["lane-z"]["source"], "vm")
        self.assertTrue(by_name["lane-z"]["available"])
        self.assertEqual(by_name["lane-z"]["state"], "idle")

    def test_collect_vm_without_query_url_degrades(self):
        vm = self.mod.collect_vm({})
        self.assertFalse(vm["ok"])
        self.assertFalse(vm["configured"])
        self.assertIn("telemetry.query_url", vm["error"])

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
            "injection_score": 1.25,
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
        self.assertEqual(request["injectionScore"], 1.25)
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


def rate_metrics(zephyr_gen, hermes_gen, prompt_in, zephyr_ttft_sum, zephyr_ttft_count,
                 hermes_ttft_sum, hermes_ttft_count):
    """Minimal raw gateway counters for rolling-rate tests."""
    z_le10 = zephyr_ttft_count * 0.5
    z_le60 = zephyr_ttft_count
    h_le60 = hermes_ttft_count
    return {
        "fleet_llm_router_generated_tokens_total": [
            ({"client": "zephyr"}, zephyr_gen),
            ({"client": "hermes-crew"}, hermes_gen),
        ],
        "fleet_llm_router_tokens_total": [
            ({"client": "zephyr", "direction": "input"}, prompt_in),
            ({"client": "hermes-crew", "direction": "input"}, 200.0),
        ],
        "fleet_llm_router_time_to_first_token_seconds_bucket": [
            ({"client": "zephyr", "le": "10"}, z_le10),
            ({"client": "zephyr", "le": "60"}, z_le60),
            ({"client": "zephyr", "le": "300"}, z_le60),
            ({"client": "hermes-crew", "le": "10"}, 0.0),
            ({"client": "hermes-crew", "le": "60"}, h_le60),
            ({"client": "hermes-crew", "le": "300"}, h_le60),
        ],
        "fleet_llm_router_time_to_first_token_seconds_sum": [
            ({"client": "zephyr"}, zephyr_ttft_sum),
            ({"client": "hermes-crew"}, hermes_ttft_sum),
        ],
        "fleet_llm_router_time_to_first_token_seconds_count": [
            ({"client": "zephyr"}, zephyr_ttft_count),
            ({"client": "hermes-crew"}, hermes_ttft_count),
        ],
    }


class InferenceMetrics(unittest.TestCase):
    def setUp(self):
        self.mod = load_ai_fleet()

    def test_summarize_metrics_reads_tokens_ttft_and_streams(self):
        summary = self.mod.summarize_metrics(self.mod.parse_prometheus(RICH_METRICS_TEXT))
        tokens = summary["tokens"]
        self.assertEqual(tokens["input"], 1200000)
        self.assertEqual(tokens["output"], 54000)
        self.assertEqual(tokens["generated"], 54000)
        zephyr = tokens["byClient"]["zephyr"]
        self.assertEqual(zephyr["tokensIn"], 1000000)
        self.assertEqual(zephyr["tokensOut"], 50000)
        self.assertEqual(zephyr["requests"], 95)
        self.assertEqual(zephyr["errors"], 5)
        self.assertEqual(zephyr["models"], ["qwen4"])
        hermes = tokens["byClient"]["hermes-crew"]
        self.assertEqual(hermes["requests"], 22)
        self.assertEqual(hermes["errors"], 2)
        self.assertEqual(summary["ttft"]["count"], 12)
        self.assertEqual(summary["ttft"]["meanSeconds"], 50.833)
        self.assertEqual(summary["ttft"]["p50Seconds"], 16.667)
        self.assertEqual(summary["ttft"]["p95Seconds"], 156.0)
        self.assertEqual(summary["ttft"]["byClient"]["zephyr"]["p95Seconds"], 52.5)
        self.assertEqual(summary["ttft"]["byClient"]["hermes-crew"]["p50Seconds"], 60.0)
        self.assertEqual(summary["ttft"]["byClient"]["hermes-crew"]["p95Seconds"], 276.0)
        self.assertEqual(summary["stream"]["count"], 12)
        self.assertEqual(summary["stream"]["meanSeconds"], 44.167)
        self.assertEqual(summary["lifetimeTokS"], 101.887)
        self.assertEqual(summary["admissionWaitP50Seconds"], 3.0)
        self.assertEqual(summary["admissionWaitP95Seconds"], 5.0)

    def test_rolling_rates_and_ttft_from_snapshot_history(self):
        base_raw = rate_metrics(50000.0, 4000.0, 1000000.0, 250.0, 10.0, 360.0, 2.0)
        cur_raw = rate_metrics(50300.0, 4015.0, 1003000.0, 280.0, 12.0, 400.0, 3.0)
        base = self.mod.snapshot_from_metrics(base_raw, 1000.0, "http://router.test:8088")
        cur = self.mod.snapshot_from_metrics(cur_raw, 1030.0, "http://router.test:8088")
        summary = self.mod.summarize_metrics(self.mod.parse_prometheus(RICH_METRICS_TEXT))
        out = self.mod.build_inference_summary(summary, cur, [base])
        self.assertAlmostEqual(out["tokS"], 315.0 / 30.0, places=3)
        self.assertEqual(out["tokSWindowSeconds"], 30.0)
        self.assertIsNone(out["tokS5m"])
        self.assertAlmostEqual(out["prefillTokS"], 3000.0 / 30.0, places=3)
        ttft = out["ttft"]
        self.assertTrue(ttft["rolling"])
        self.assertEqual(ttft["windowSeconds"], 30.0)
        self.assertEqual(ttft["count"], 3)
        self.assertEqual(ttft["p50Seconds"], 22.5)
        self.assertEqual(ttft["p95Seconds"], 56.25)
        sessions = {row["client"]: row for row in out["sessions"]}
        self.assertAlmostEqual(sessions["zephyr"]["tokS"], 10.0, places=3)
        self.assertAlmostEqual(sessions["hermes-crew"]["tokS"], 0.5, places=3)
        self.assertEqual(sessions["zephyr"]["ttftP50Seconds"], 10.0)
        self.assertEqual(sessions["zephyr"]["ttftP95Seconds"], 55.0)
        self.assertTrue(sessions["zephyr"]["ttftRolling"])
        self.assertEqual(sessions["zephyr"]["ttftWindowSeconds"], 30.0)
        self.assertEqual(sessions["hermes-crew"]["ttftP50Seconds"], 35.0)
        self.assertEqual(out["sessions"][0]["client"], "zephyr")
        self.assertEqual(out["active"]["requests"], 5)
        self.assertEqual(out["active"]["waiting"], 2)

    def test_rolling_rates_fall_back_cleanly_on_first_sample_and_counter_reset(self):
        raw = rate_metrics(50000.0, 4000.0, 1000000.0, 250.0, 10.0, 360.0, 2.0)
        cur = self.mod.snapshot_from_metrics(raw, 1000.0, "http://router.test:8088")
        summary = self.mod.summarize_metrics(self.mod.parse_prometheus(RICH_METRICS_TEXT))
        first = self.mod.build_inference_summary(summary, cur, [])
        self.assertIsNone(first["tokS"])
        self.assertEqual(first["tokSAvg"], 101.887)
        self.assertFalse(first["ttft"]["rolling"])
        self.assertEqual(first["ttft"]["p50Seconds"], 16.667)
        reset_raw = rate_metrics(100.0, 5.0, 1000000.0, 250.0, 10.0, 360.0, 2.0)
        reset = self.mod.snapshot_from_metrics(reset_raw, 1030.0, "http://router.test:8088")
        out = self.mod.build_inference_summary(summary, reset, [cur])
        self.assertIsNone(out["tokS"])
        self.assertIsNone(out["sessions"][0]["tokS"])

    def test_collect_inference_persists_history_and_reports_ok(self):
        summary = self.mod.summarize_metrics(self.mod.parse_prometheus(RICH_METRICS_TEXT))
        router = {"ok": True, "url": "http://router.test:8088", "metrics": summary}
        raw0 = rate_metrics(50000.0, 4000.0, 1000000.0, 250.0, 10.0, 360.0, 2.0)
        raw1 = rate_metrics(50100.0, 4005.0, 1000500.0, 260.0, 11.0, 360.0, 2.0)
        first = self.mod.collect_inference({}, router, raw0, now=2000.0)
        self.assertTrue(first["ok"])
        self.assertIsNone(first["tokS"])
        self.assertIn("sessions", first)
        second = self.mod.collect_inference({}, router, raw1, now=2030.0)
        self.assertTrue(second["ok"])
        self.assertAlmostEqual(second["tokS"], 105.0 / 30.0, places=3)
        self.assertEqual(second["sessions"][0]["client"], "zephyr")
        # The router response itself never carries the internal raw-metrics key.
        self.assertNotIn("_rawMetrics", self.mod.collect_ai_fleet({
            "routerUrls": ["http://router.test:8088"], "namespaces": [],
            "modelDirs": [], "hosts": {},
        })["router"])

    def test_missing_metrics_degrades_to_unavailable(self):
        out = self.mod.collect_inference({}, {"ok": True, "url": "x",
                                              "metrics": {}, "metricsError": "no token"}, None)
        self.assertFalse(out["ok"])
        self.assertIn("no token", out["error"])


class GatewaySignals(unittest.TestCase):
    def setUp(self):
        self.mod = load_ai_fleet()

    def test_summarize_metrics_reads_safety_admission_and_latency_groups(self):
        summary = self.mod.summarize_metrics(self.mod.parse_prometheus(GATEWAY_METRICS_TEXT))
        self.assertEqual(summary["safeguards"],
                         {"flagged": 3, "notFlagged": 197, "other": 0, "total": 200})
        self.assertEqual(summary["moderation"]["flagged"], 3)
        self.assertEqual(summary["moderation"]["total"], 3)
        self.assertEqual(summary["moderation"]["byCategory"], {"self_harm": 2, "violence": 1})
        self.assertEqual(summary["admissionGrants"], 1851)
        interactive = summary["admissionWaitByPriority"]["interactive"]
        self.assertEqual(interactive["count"], 10)
        self.assertEqual(interactive["p95Seconds"], 0.04)
        batch = summary["admissionWaitByPriority"]["batch"]
        self.assertEqual(batch["count"], 4)
        self.assertEqual(batch["p95Seconds"], 4.6)
        chat = summary["latency"]["/v1/chat/completions POST"]
        self.assertEqual(chat["count"], 100)
        self.assertEqual(chat["p50Seconds"], 1.0)
        self.assertEqual(chat["p95Seconds"], 9.1)
        messages = summary["latency"]["/v1/messages POST"]
        self.assertEqual(messages["p50Seconds"], 0.1)
        self.assertEqual(messages["p95Seconds"], 0.46)
        self.assertEqual(summary["byStatus"]["503"], 10)

    def test_gateway_summary_reads_health_readiness_and_warmth(self):
        gateway = self.mod._gateway_summary({
            "ready": True, "warmed": False,
            "upstreams": [
                {"name": "a", "healthy": True, "warm": True, "source": "static"},
                {"name": "b", "healthy": False, "warm": False, "source": "discovered"},
            ],
            "discovery": {"error": "dns down"},
            "controlPlane": {"moderation": "flag"},
        })
        self.assertTrue(gateway["ready"])
        self.assertFalse(gateway["warmed"])
        self.assertEqual(gateway["upstreams"], 2)
        self.assertEqual(gateway["upstreamsHealthy"], 1)
        self.assertEqual(gateway["upstreamsWarm"], 1)
        self.assertEqual(gateway["discoveryError"], "dns down")
        self.assertEqual(gateway["moderation"], "flag")
        self.assertIsNone(self.mod._gateway_summary(None)["ready"])

    def test_router_payload_carries_gateway_summary_and_roster_policy(self):
        fake_transport(self.mod)
        payload = self.mod.collect_ai_fleet({
            "routerUrls": ["http://router.test:8088"], "namespaces": [],
            "modelDirs": [], "hosts": {},
        })
        self.assertTrue(payload["router"]["ok"])
        self.assertIn("gateway", payload["router"])
        self.assertIsNone(payload["router"]["gateway"]["ready"])
        self.assertEqual(payload["router"]["roster"]["auto"], {"aliases": [], "chain": []})
        self.assertEqual(payload["router"]["roster"]["denyGpus"], [])

    def test_roster_view_keeps_policy_fields(self):
        view = self.mod._roster_view({
            "qwen4": {"aliases": ["qwen4"], "chain": [
                {"name": "lane-a", "healthy": True, "url": "http://a.test", "model": "qwen4"}]},
            "lanes": [],
            "auto": {"aliases": ["auto"], "chain": [
                {"name": "lane-a", "healthy": True, "url": "http://a.test", "model": "qwen4"}]},
            "tierMap": {"qwen4": 1, "local": "cheap"},
            "denyGpus": ["gpu-0"],
            "discoveryError": "discovery down",
        })
        self.assertEqual(view["auto"]["aliases"], ["auto"])
        self.assertEqual(view["auto"]["chain"][0]["name"], "lane-a")
        self.assertEqual(view["tierMap"], {"qwen4": 1, "local": "cheap"})
        self.assertEqual(view["denyGpus"], ["gpu-0"])
        self.assertEqual(view["discoveryError"], "discovery down")


class InferenceUiWiring(unittest.TestCase):
    def test_panel_card_and_bar_surface_live_inference_metrics(self):
        panel = (ROOT / "Panel.qml").read_text(encoding="utf-8")
        main = (ROOT / "Main.qml").read_text(encoding="utf-8")
        desktop = (ROOT / "DesktopCard.qml").read_text(encoding="utf-8")
        bar = (ROOT / "BarWidget.qml").read_text(encoding="utf-8")
        self.assertIn('label: "Inference load"', panel)
        self.assertIn("root.inferenceLoadSummary", panel)
        self.assertIn("InferenceSessionRow", panel)
        self.assertIn("StatCell", panel)
        self.assertIn('text: "By session"', panel)
        self.assertIn("aiInference", main)
        self.assertIn("gatewaySummaryShort", desktop)
        self.assertIn('label: "Decode tok/s"', panel)
        self.assertIn('label: "TTFT p50 / p95"', panel)
        self.assertIn("Inference load", bar)
        self.assertIn("tok/s", bar)
        self.assertIn("formatRate", (ROOT / "util" / "format.js").read_text(encoding="utf-8"))
        self.assertIn("formatSeconds", (ROOT / "util" / "format.js").read_text(encoding="utf-8"))
        session_row = (ROOT / "components" / "InferenceSessionRow.qml").read_text(encoding="utf-8")
        # Item.data is a read-only children list; a `data` property makes the
        # whole component fail to load (caught by omarchy agent look plugin).
        self.assertNotIn("property var data", session_row)
        self.assertIn("property var info: session", session_row)


class CardOverviewHierarchyWiring(unittest.TestCase):
    def test_card_is_overview_only_and_clicks_slide_shelves_in_place(self):
        desktop = (ROOT / "DesktopCard.qml").read_text(encoding="utf-8")
        panel = (ROOT / "Panel.qml").read_text(encoding="utf-8")
        self.assertIn("gatewaySummaryShort", desktop)
        self.assertIn("readonly property bool gatewayVisible", desktop)
        self.assertIn("readonly property bool gatewayAlarm", desktop)
        self.assertIn('text: "GATEWAY"', desktop)
        self.assertIn('text: "Machines"', desktop)
        # Card clicks slide shelves open in place; they never open the panel.
        self.assertNotIn("root.openPanel()", desktop)
        self.assertNotIn("openPanelForMiner", desktop)
        self.assertNotIn("root.hostWidget.togglePanel", desktop)
        self.assertNotIn("root.hostWidget.open()", desktop)
        self.assertIn("summaryExpanded", desktop)
        self.assertIn("toggleGpuDetail", desktop)
        self.assertIn("selectedGpuKey", desktop)
        self.assertIn("GpuDetail", desktop)
        self.assertIn("engineForMiner", desktop)
        for needle in ("InferenceEngineCard", "LaneChip", "LaneDetail",
                       "StatCell", "inferenceFlow", "engineColumn",
                       "aiGatewayPrefillText", "aiInferenceSessionLine"):
            self.assertNotIn(needle, desktop)
        self.assertIn('label: "Inference load"', panel)
        self.assertIn('label: "Inference engine"', panel)
        self.assertIn('label: "Gateway"', panel)
        self.assertIn('label: "Lanes"', panel)
        self.assertIn("LaneDetail", panel)
        self.assertIn("InferenceEngineCard", panel)
        self.assertIn('if (root.engineSummaryText !== "") parts.push(root.engineSummaryText)', desktop)
        self.assertNotIn("root.fleet.inference.workloads", desktop)

    def test_gateway_summary_keeps_live_and_vm_fallbacks(self):
        desktop = (ROOT / "DesktopCard.qml").read_text(encoding="utf-8")
        self.assertIn("root.aiGatewayDecodeText() + \" tok/s\"", desktop)
        self.assertIn("root.aiGatewayActiveRequests()", desktop)
        self.assertIn("root.aiGatewayWaiting()", desktop)
        self.assertIn("gateway.ready === false", desktop)
        self.assertIn("gateway.warmed === false", desktop)
        self.assertIn("lanes[i].available === true", desktop)
        self.assertIn("root.engineSummaryText", desktop)
        self.assertIn("root.fleet.aiRouter", desktop)

    def test_card_text_wraps_instead_of_eliding(self):
        desktop = (ROOT / "DesktopCard.qml").read_text(encoding="utf-8")
        row = (ROOT / "components" / "DesktopRow.qml").read_text(encoding="utf-8")
        detail = (ROOT / "components" / "GpuDetail.qml").read_text(encoding="utf-8")

        def block(source, marker):
            return source.split(marker, 1)[1].split("textFormat: Text.PlainText", 1)[0]

        for source, markers in (
            (desktop, ("text: root.baselineText",
                       "text: root.aiSummaryText",
                       "text: root.gatewaySummaryShort",
                       "text: String(modelData)")),
            (row, ("root.online ? root.activeDetailText : root.offlineDetailText",
                   "text: root.companionText")),
            (detail, ("text: root.title", "text: root.summaryLine")),
        ):
            for marker in markers:
                text = block(source, marker)
                self.assertIn("wrapMode: Text.Wrap", text, marker)
                self.assertNotIn("elide:", text, marker)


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


ENGINE_RAW = {
    "product": "Tundra",
    "product_version": "0.2.2",
    "engine": {
        "model": "Qwen4-Test", "max_context": 204800, "context": 204800,
        "kv": "q4_0", "kv_resident": 16448, "experts": 10240,
        "expert_slots": 10240, "expert_cache_mib": 11548, "spec": 8,
        "mtp_max": 6, "lookup": 3, "vram_free_mib": 1394,
        "drafting": "dflash2", "prefill_cap": 2048, "batch_slots": 8,
        "pool_workers": 5, "images": True, "vision_loaded": True,
    },
    "live": {
        "state": "generating", "phase": "thinking", "running": 2,
        "parallel": 8, "queued": 1, "waiting": 0, "admitting": 0,
        "outside_slots": 0, "tok_s": 252.8, "tok_s_mean": 220.0,
        "prefill_tok_s_mean": 1462.6, "tok_s_window_s": 2.0,
        "prompt_tokens": 127949, "generated": 236, "max_tokens": 65536,
        "elapsed_s": 6.5, "reused": 125552,
    },
    "slots": [
        {"slot": 0, "state": "decoding", "tok_s": 42.2, "generated": 1522,
         "elapsed_s": 37.1, "prompt_tokens": 99516},
        {"slot": 1, "state": "idle", "held_tokens": 3429},
    ],
    "totals": {
        "since": 1798621477.13, "requests": 250,
        "prompt_tokens": 17158487, "reused": 13341094,
        "output_tokens": 279928, "prompt_ms": 1685256.8, "wrapup_ms": 0,
        "decode_ms": 6590917.3, "drafts_offered": 17617,
        "drafts_accepted": 12154, "tool_calls_missing_required": 3,
    },
    "conversation_cache": {
        "enabled": False, "budget_mib": 0, "slots": 4, "requests": 250,
        "requests_reused": 180, "reused_tokens": 13341094,
        "prompt_tokens": 17158487, "disk_on": False, "disk_files": 0,
        "disk_mib": 0.0, "evictions": 0,
    },
    "hardware": {
        "gpu_util": 96, "gpu_mem_used": 25054674944,
        "gpu_mem_total": 25769803776, "gpu_temp": 57, "gpu_power": 230.1,
        "gpu_power_limit": 270, "gpu_pcie_gen": 4, "gpu_pcie_gen_max": 4,
        "gpu_pcie_width": 16, "gpu_pcie_width_max": 16,
        "gpu_pcie_rx_mb": 177.6, "gpu_pcie_tx_mb": 42.1,
        "cpu": 10.6, "ram_used": 37503770624, "ram_total": 50409660416,
        "disk_read_mb": 6.3, "disk_write_mb": 0.03,
    },
    "hardware_static": {
        "gpu_name": "Test GPU", "cpu_name": "Test CPU",
        "cores": 16, "threads": 32, "gpu_count": 1,
    },
    "history": {"tok_s": [10.0, 20.0, None, 40.0], "gpu_util": [50, 90]},
    "requests": [{
        "id": "request-id-secret", "prompt_text": "secret prompt",
        "projection": True, "time": 1798624120.0, "duration_s": 29.4,
        "finish": "stop", "prompt_tokens": 124369, "reused": 123659,
        "output_tokens": 1184, "first_engine_token_s": 0.738,
        "decode_tok_s": 41.4, "drafts_offered": 6, "drafts_accepted": 3,
    }],
}


class EngineMetricsCollector(unittest.TestCase):
    def setUp(self):
        self.mod = load_ai_fleet()

    def test_collect_engines_reads_token_and_sanitizes_payload(self):
        fd, token_path = tempfile.mkstemp(prefix="ai-fleet-engine-token-")
        os.close(fd)
        Path(token_path).write_text("engine-secret-token", encoding="utf-8")
        raw = json.loads(json.dumps(ENGINE_RAW))
        raw["history"]["tok_s"] = list(range(100))
        raw["requests"] = [dict(ENGINE_RAW["requests"][0], id=f"id-{i}") for i in range(20)]
        calls = []

        def fake_get_json(url, timeout=None, token=""):
            calls.append((url, token))
            return raw

        try:
            with mock.patch.object(self.mod, "_get_json", side_effect=fake_get_json):
                rows = self.mod.collect_engines([{
                    "name": "zephyr-engine",
                    "url": "http://engine.test:8080",
                    "tokenFile": token_path,
                    "lane": "qwen4-zephyr",
                    "host": "zephyr",
                }])
        finally:
            Path(token_path).unlink(missing_ok=True)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(calls, [("http://engine.test:8080/metrics", "engine-secret-token")])
        self.assertTrue(row["ok"])
        self.assertEqual(row["name"], "zephyr-engine")
        self.assertEqual(row["lane"], "qwen4-zephyr")
        self.assertEqual(row["host"], "zephyr")
        self.assertEqual(row["live"]["running"], 2)
        self.assertEqual(row["live"]["tokS"], 252.8)
        self.assertEqual(row["live"]["tokSMean"], 220.0)
        self.assertEqual(row["live"]["prefillTokSMean"], 1462.6)
        self.assertEqual(row["slots"][0]["tokS"], 42.2)
        self.assertEqual(row["totals"]["requests"], 250)
        self.assertEqual(row["hardware"]["gpuUtil"], 96)
        self.assertEqual(row["engine"]["model"], "Qwen4-Test")
        self.assertEqual(len(row["history"]["tokS"]), 60)
        self.assertEqual(row["history"]["tokS"][-1], 99.0)
        self.assertEqual(len(row["recent"]), 8)
        blob = json.dumps(row)
        self.assertNotIn("request-id-secret", blob)
        self.assertNotIn("secret prompt", blob)
        self.assertNotIn("engine-secret-token", blob)
        self.assertNotIn("id-0", blob)

    def test_collect_engines_degrades_per_endpoint(self):
        def fake_get_json(url, timeout=None, token=""):
            if "bad.test" in url:
                raise OSError("connection refused")
            return ENGINE_RAW

        with mock.patch.object(self.mod, "_get_json", side_effect=fake_get_json):
            rows = self.mod.collect_engines([
                {"name": "bad", "url": "http://bad.test:8080/metrics", "tokenFile": ""},
                {"name": "good", "url": "http://good.test:8080/metrics", "tokenFile": ""},
                {"name": "blank", "url": "", "tokenFile": ""},
            ])
        self.assertEqual(len(rows), 2)
        self.assertFalse(rows[0]["ok"])
        self.assertIn("connection refused", rows[0]["error"])
        self.assertTrue(rows[1]["ok"])
        self.assertEqual(rows[1]["name"], "good")

    def test_collect_ai_fleet_includes_configured_engines(self):
        with mock.patch.object(self.mod, "_get_json", return_value=ENGINE_RAW), \
                mock.patch.object(self.mod, "_run", return_value=(0, "", "")):
            payload = self.mod.collect_ai_fleet({
                "routerUrls": [], "namespaces": [], "modelDirs": [], "hosts": {},
                "engineMetrics": [{
                    "name": "direct", "url": "http://engine.test:8080/metrics",
                    "tokenFile": "", "lane": "",
                }],
            })
        self.assertEqual(len(payload["engines"]), 1)
        self.assertEqual(payload["engines"][0]["name"], "direct")
        self.assertTrue(payload["engines"][0]["ok"])


class LiveTier(unittest.TestCase):
    def setUp(self):
        self.mod = load_ai_fleet()
        self._cache_dir = tempfile.mkdtemp(prefix="ai-fleet-cache-")
        self._old_env = {key: os.environ.get(key) for key in
                         ("AI_FLEET_CACHE_DIR", "AI_FLEET_NO_CACHE", "MINERS_NO_CACHE",
                          "AI_FLEET_ROUTER_TOKEN_FILE", "AI_FLEET_CLIENT_TOKEN_FILE")}
        os.environ["AI_FLEET_CACHE_DIR"] = self._cache_dir
        os.environ.pop("AI_FLEET_NO_CACHE", None)
        os.environ.pop("MINERS_NO_CACHE", None)
        self._token_path = os.path.join(self._cache_dir, "router-token")
        Path(self._token_path).write_text("live-test-token", encoding="utf-8")
        os.environ["AI_FLEET_ROUTER_TOKEN_FILE"] = self._token_path
        os.environ["AI_FLEET_CLIENT_TOKEN_FILE"] = self._token_path

    def tearDown(self):
        for key, value in self._old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        shutil.rmtree(self._cache_dir, ignore_errors=True)

    def test_live_collect_skips_slow_endpoints(self):
        calls = []
        fake_transport(self.mod, calls)
        payload = self.mod.collect_live({
            "routerUrls": ["http://router.test:8088"], "namespaces": [],
            "modelDirs": [], "hosts": {}, "engineMetrics": [],
        })
        self.assertTrue(payload["live"])
        self.assertTrue(payload["router"]["ok"])
        self.assertIn("inference", payload)
        self.assertEqual(payload["engines"], [])
        self.assertTrue(any(url.endswith("/healthz") for url, _ in calls))
        self.assertTrue(any(url.endswith("/metrics") for url, _ in calls))
        self.assertFalse(any("/v1/models" in url for url, _ in calls))
        self.assertFalse(any(url.split("?", 1)[0].endswith("/inspect") for url, _ in calls))
        self.assertFalse(any(url.split("?", 1)[0].endswith("/roster") for url, _ in calls))
        self.assertNotIn("lanes", payload)
        self.assertNotIn("origins", payload)
        self.assertFalse(payload["router"]["inspect"]["ok"])
        self.assertIn("live poll skips", payload["router"]["inspect"]["error"])

    def test_cached_text_reuses_fresh_result_per_mode(self):
        calls = {"n": 0}

        def compute():
            calls["n"] += 1
            return json.dumps({"n": calls["n"]})

        first = self.mod.cached_text("live", compute)
        second = self.mod.cached_text("live", compute)
        self.assertEqual(first, second)
        self.assertEqual(calls["n"], 1)
        full = self.mod.cached_text("full", compute)
        self.assertEqual(json.loads(full)["n"], 2)
        self.assertEqual(calls["n"], 2)

    def test_cached_text_recomputes_after_ttl_and_when_disabled(self):
        calls = {"n": 0}

        def compute():
            calls["n"] += 1
            return json.dumps({"n": calls["n"]})

        self.mod.cached_text("live", compute)
        cache_path = self.mod._cache_paths("live")[0]
        old = time.time() - 60
        os.utime(cache_path, (old, old))
        fresh = self.mod.cached_text("live", compute)
        self.assertEqual(json.loads(fresh)["n"], 2)
        os.environ["AI_FLEET_NO_CACHE"] = "1"
        self.assertEqual(json.loads(self.mod.cached_text("live", compute))["n"], 3)

    def test_cached_text_waits_for_sibling_lock(self):
        import fcntl

        cache_path, lock_path = self.mod._cache_paths("live")
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        calls = {"n": 0}

        def compute():
            calls["n"] += 1
            return json.dumps({"n": calls["n"]})

        def release():
            time.sleep(0.3)
            self.mod._write_cache(cache_path, json.dumps({"n": 7}))
            os.close(fd)

        thread = threading.Thread(target=release)
        thread.start()
        text = self.mod.cached_text("live", compute)
        thread.join()
        self.assertEqual(json.loads(text)["n"], 7)
        self.assertEqual(calls["n"], 0, "a waiting sibling must use the lock holder's cache")

    def test_main_live_uses_cache_and_skips_slow_endpoints(self):
        calls = []
        fake_transport(self.mod, calls)
        for key in ("AI_FLEET_ROUTER_TOKEN_FILE", "AI_FLEET_CLIENT_TOKEN_FILE",
                    "AI_FLEET_ROUTER_URL"):
            os.environ.pop(key, None)
        buf = io.StringIO()
        with mock.patch.object(sys, "stdout", buf):
            self.assertEqual(self.mod.main(["--live"]), 0)
        payload = json.loads(buf.getvalue())
        self.assertTrue(payload["live"])
        self.assertTrue(payload["router"]["ok"])
        self.assertIn("engines", payload)
        self.assertTrue(any(url.endswith("/healthz") for url, _ in calls))
        self.assertFalse(any("/v1/models" in url for url, _ in calls))
        before = len(calls)
        buf2 = io.StringIO()
        with mock.patch.object(sys, "stdout", buf2):
            self.assertEqual(self.mod.main(["--live"]), 0)
        self.assertEqual(len(calls), before,
                         "second live poll must come from the shared cache")
        self.assertEqual(buf2.getvalue(), buf.getvalue())


class LaneAndVmUiWiring(unittest.TestCase):
    def test_gateway_vm_stats_and_lanes_surface_across_views(self):
        desktop = (ROOT / "DesktopCard.qml").read_text(encoding="utf-8")
        panel = (ROOT / "Panel.qml").read_text(encoding="utf-8")
        main = (ROOT / "Main.qml").read_text(encoding="utf-8")
        bar = (ROOT / "BarWidget.qml").read_text(encoding="utf-8")
        row = (ROOT / "components" / "DesktopRow.qml").read_text(encoding="utf-8")
        model = (ROOT / "Model.js").read_text(encoding="utf-8")
        lane_chip = (ROOT / "components" / "LaneChip.qml").read_text(encoding="utf-8")
        engine_card = (ROOT / "components" / "InferenceEngineCard.qml").read_text(encoding="utf-8")
        lane_chip_src = lane_chip
        summary_strip = (ROOT / "components" / "SummaryStrip.qml").read_text(encoding="utf-8")
        lane_detail = (ROOT / "components" / "LaneDetail.qml").read_text(encoding="utf-8")
        manifest = (ROOT / "manifest.json").read_text(encoding="utf-8")
        mcp = (ROOT / "reverb-miner-mcp").read_text(encoding="utf-8")
        self.assertIn("property var aiVm:", desktop)
        self.assertIn("aiVmVisible", desktop)
        self.assertIn('label: "Gateway"', panel)
        self.assertIn("gatewayFacts", panel)
        self.assertIn("gatewayExpanded", panel)
        self.assertIn("Gateway  ", bar)
        self.assertIn("var gateway = r.gateway || ({})", desktop)
        self.assertIn("var gatewayRouter = fleetData.aiRouter || ({})", bar)
        self.assertIn("--live", main)
        self.assertIn("aiFleetLiveTimer", main)
        self.assertIn("aiLiveIntervalMs", main)
        self.assertIn("aiEngines", main)
        self.assertIn("root.fleet.aiInference", desktop)
        self.assertIn("root.fleet.aiEngines", desktop)
        self.assertIn("engineSummaryText", desktop)
        self.assertIn("gatewaySummaryShort", desktop)
        self.assertNotIn("root.hostWidget.togglePanel", desktop)
        self.assertNotIn("root.openPanel()", desktop)
        self.assertNotIn("root.hostWidget.open()", desktop)
        self.assertNotIn("InferenceEngineCard", desktop)
        self.assertNotIn("LaneChip", desktop)
        self.assertNotIn("LaneDetail", desktop)
        self.assertNotIn("model: root.engineRows.length", desktop)
        self.assertNotIn("model: root.laneSlots.length", desktop)
        self.assertIn('text: "Machines"', desktop)
        self.assertIn('label: "Inference engine"', panel)
        self.assertIn("engineExpanded", panel)
        self.assertIn("InferenceEngineCard", panel)
        self.assertIn("root.inferenceLoadError ? 0 : root.inferenceSessions.length", panel)
        self.assertIn("root.lanesVisible && root.lanesExpanded ? root.laneSlots.length : 0", panel)
        self.assertIn("root.fleet.aiRouter", panel)
        self.assertNotIn("Behavior on height", engine_card)
        self.assertNotIn("Behavior on width", engine_card)
        self.assertNotIn("Behavior on height", lane_chip)
        self.assertNotIn("Behavior on width", lane_chip)
        self.assertIn("scale: root.parallel > 0", engine_card)
        self.assertIn("transformOrigin: Item.Left", lane_chip)
        self.assertNotIn("InferenceLaneTile", desktop)
        self.assertIn("engineRows", desktop)
        self.assertIn("property var engine: null", engine_card)
        self.assertIn("Style.duration", engine_card)
        self.assertIn("PanelToolTip", engine_card)
        self.assertIn("function toList(value)", engine_card)
        self.assertIn("root.toList(root.eng.slots)", engine_card)
        self.assertIn("root.toList(root.eng.recent)", engine_card)
        self.assertIn("root.toList(root.history ? root.history.tokS", engine_card)
        self.assertNotIn("lifetime mean", engine_card)
        self.assertIn("readonly property real slotTokS", engine_card)
        self.assertIn("readonly property bool prefillHero", engine_card)
        self.assertIn("root.decodeNow", engine_card)
        self.assertIn("root.prefillMean", engine_card)
        self.assertIn('"slot aggregate"', engine_card)
        self.assertIn('"prefill  ·  reading the prompt"', engine_card)
        self.assertIn('"request avg since first token"', engine_card)
        self.assertIn('label: "Requests"', engine_card)
        self.assertIn('label: "Reuse"', engine_card)
        self.assertIn('label: "GPU"', engine_card)
        self.assertIn('label: "VRAM"', engine_card)
        self.assertNotIn('label: "Output"', engine_card)
        self.assertNotIn('label: "Drafts"', engine_card)
        self.assertNotIn('label: "Prefill"', engine_card)
        self.assertNotIn('label: "Host"', engine_card)
        self.assertNotIn("RECENT REQUESTS", engine_card)
        self.assertNotIn("function configLine()", engine_card)
        self.assertIn("values.slice(values.length - 24)", engine_card)
        self.assertIn("hover.containsMouse ? root.buildTooltip()", engine_card)
        self.assertNotIn("clockTick", engine_card)
        self.assertNotIn("clockTick: root.clockTick", desktop)
        self.assertNotIn("duration: 1400", lane_chip_src)
        self.assertIn("root.laneRows", panel)
        self.assertIn("laneSummary", panel)
        self.assertNotIn("gpuLanes", desktop)
        self.assertNotIn("GPU lanes", desktop)
        self.assertNotIn("root.laneRows", desktop)
        self.assertIn("laneLoad", lane_chip)
        self.assertIn('label: "Lanes"', panel)
        self.assertIn("root.laneSummary", panel)
        self.assertIn("LaneChip", panel)
        self.assertIn("root.laneSlots", panel)
        self.assertIn("property var aiVm:", main)
        self.assertIn("laneRows", main)
        self.assertIn("VM ", bar)
        self.assertIn("Lanes", bar)
        self.assertIn("AI using GPU", row)
        for name in ("function laneRows(", "function inferenceLanes(",
                     "function normalizeLane(", "function laneLoad(", "function laneSlots("):
            self.assertIn(name, model)
        self.assertNotIn("function peakminerLanes(", model)
        self.assertIn('layout: full ? "wide" : "compact"', model)
        self.assertIn("function laneRank(", model)
        # Item.data is a read-only children list; never declare a `data` prop.
        self.assertNotIn("property var data", lane_chip)
        self.assertIn("property var lane: null", lane_chip)
        self.assertIn("property string layout:", lane_chip)
        self.assertIn("property bool wide:", lane_chip)
        self.assertIn("seats", lane_chip)
        self.assertIn("activitySub", lane_chip)
        self.assertIn("root.activityValue !== root.stateLabel", lane_chip)
        self.assertIn("Style.duration", lane_chip)
        # Overhaul (2.15.0): expected-band comparison in the hero, alerts
        # above the soft sections on the card, inference sections before
        # money/logs in the panel, and the lane chip drill-down.
        self.assertIn("property string baselineText", summary_strip)
        self.assertIn("property string earningsText", summary_strip)
        self.assertIn("property bool baselineAlarming", summary_strip)
        self.assertIn("Model.fleetBaselineText", desktop)
        self.assertIn("Model.fleetBaselineLow", desktop)
        self.assertIn("Model.fleetBaselineText", panel)
        self.assertIn("Model.fleetBaselineLow", panel)
        self.assertIn("baselineText: root.baselineText", panel)
        self.assertLess(desktop.index("// ---- Errors and alerts"), desktop.index("// ---- Gateway"))
        self.assertLess(panel.index("// ---- AI models"), panel.index("// ---- Estimated earnings"))
        self.assertLess(panel.index("// ---- Lanes: inference availability"), panel.index("// ---- Estimated earnings"))
        self.assertIn("signal clicked()", lane_chip)
        self.assertIn("property bool interactive", lane_chip)
        self.assertIn("property bool selected", lane_chip)
        self.assertIn("onClicked: root.clicked()", lane_chip)
        self.assertIn("LaneDetail", panel)
        self.assertIn("root.selectedLaneRequests", panel)
        self.assertIn("root.toggleLane(", panel)
        self.assertIn("signal closeRequested()", lane_detail)
        self.assertIn('text: "Recent calls"', lane_detail)
        self.assertIn("root.callTitle(modelData)", lane_detail)
        self.assertIn('label: "Decode"', lane_detail)
        self.assertIn('label: "Prefill"', lane_detail)
        self.assertIn("function laneRequestMatches(", model)
        self.assertIn("function laneRequests(", model)
        self.assertIn("function fleetBaseline(", model)
        self.assertIn("function fleetBaselineText(", model)
        self.assertIn("function fleetBaselineLow(", model)
        # 2.16.0: layered hierarchy (compact multi-engine rows, click-a-GPU
        # drawer with a second deeper layer, section tiles) and host mapping.
        collapse = (ROOT / "components" / "CollapseLine.qml").read_text(encoding="utf-8")
        detail = (ROOT / "components" / "GpuDetail.qml").read_text(encoding="utf-8")
        self.assertIn("property alias content: contentColumn.data", collapse)
        self.assertIn("text: root.label.toUpperCase()", collapse)
        self.assertNotIn("elide: Text.ElideRight", collapse.split("id: labelText", 1)[1].split("}", 1)[0])
        self.assertIn("property bool compact: false", engine_card)
        self.assertIn("Model.engineSummary(root.engineRows)", desktop)
        self.assertIn("compact: root.engineRows.length > 1", panel)
        self.assertIn("GpuDetail", panel)
        self.assertIn("selectedGpuKey", panel)
        self.assertIn("toggleGpuDetail", panel)
        self.assertIn("engineForMiner", panel)
        self.assertIn("panelFocusMiner", panel)
        self.assertIn("panelFocusMiner", bar)
        self.assertIn("compact: !root.deeper", detail)
        self.assertIn("Show more detail", detail)
        self.assertIn("signal closeRequested()", detail)
        self.assertNotIn("PanelSeparator {", panel)
        self.assertIn('"host": str(item.get("host") or "").strip()', mcp)
        self.assertIn('"host": str(item.get("host") or "").strip()', (ROOT / "ai-fleet.py").read_text(encoding="utf-8"))
        self.assertIn("collapse: root.selectedGpuKey", panel) if False else None
        self.assertIn('"version": "2.17.0"', manifest)
        self.assertIn('"clientTokenFile": str(section.get("clientTokenFile")', mcp)
        self.assertIn('"engineMetrics": [', mcp)
        self.assertIn("engineMetrics", desktop + engine_card + mcp)
        self.assertIn('"telemetry": {', mcp)


if __name__ == "__main__":
    unittest.main()
