"""Regression guards for the inference indicator's data.

The bar has to count work in flight — busy llama.cpp slots and ComfyUI queue
runs — never loaded models or active deployments. A loaded server with every
slot idle is the normal state of the fleet (gamma's two gamma-4060 servers sit
exactly there between jobs), and it must read as no inference at all. The live
`/slots` shape that prompted these tests:

    is_processing: false, n_prompt_tokens: 74,
    n_prompt_tokens_processed: 0, next_token[].n_decoded: 0

Token counters only advance while a slot is processing, so an idle slot that
still carries its last job's numbers must contribute nothing.

Hermetic: no cluster, no ssh, no third-party packages, no real host overrides.

Run by `.github/workflows/ci.yml` via `python3 -m unittest discover`.
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]


def load_gpu():
    # Always load the tracked generic fixture config for deterministic tests.
    os.environ["REVERB_MINER_MANAGER_CONFIG"] = str(ROOT / "tests" / "fixtures" / "config.json")
    os.environ.pop("OMARCHY_MINERS_HOSTS", None)
    loader = importlib.machinery.SourceFileLoader("gpu_inference", str(ROOT / "gpu.py"))
    spec = importlib.util.spec_from_loader("gpu_inference", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def llama_section(props=None, slots=None, health='{"status":"ok"}'):
    """One probe section: `#MARKER`-delimited, exactly as _sub expects."""
    lines = ["#HEALTH", health, "#PROPS"]
    if props is not None:
        lines += json.dumps(props).split("\n")
    lines += ["#SLOTS"]
    if slots is not None:
        lines += json.dumps(slots).split("\n")
    return lines


def busy_slot(prompt=74, decoded=12):
    return {
        "id": 0,
        "is_processing": True,
        "n_prompt_tokens_processed": prompt,
        "next_token": {"n_decoded": decoded},
    }


def idle_slot(prompt=74, decoded=500):
    # Idle slots keep their last job's counters; they must be ignored.
    return {
        "id": 1,
        "is_processing": False,
        "n_prompt_tokens_processed": prompt,
        "next_token": {"n_decoded": decoded},
    }


class SlotTokens(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.gpu = load_gpu()

    def test_idle_slot_contributes_nothing(self):
        self.assertEqual(self.gpu._slot_tokens(idle_slot()), (0, 0))

    def test_busy_slot_reports_prompt_and_decoded(self):
        self.assertEqual(self.gpu._slot_tokens(busy_slot()), (74, 12))

    def test_next_token_accepts_old_list_shape(self):
        slot = busy_slot(decoded=7)
        slot["next_token"] = [{"n_decoded": 7}]
        self.assertEqual(self.gpu._slot_tokens(slot), (74, 7))

    def test_missing_or_non_dict_slot_is_safe(self):
        self.assertEqual(self.gpu._slot_tokens(None), (0, 0))
        self.assertEqual(self.gpu._slot_tokens({"is_processing": True}), (0, 0))


class LlamaServer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.gpu = load_gpu()

    def parse(self, slots):
        probe = {"name": "llama-gamma", "port": 21582, "kind": "llm"}
        props = {
            "model_path": "/models/Llama-3.1-8B-Instruct-Q4_K_M.gguf",
            "default_generation_settings": {"n_ctx": 8192},
        }
        return self.gpu.parse_llama_server("gamma", probe, llama_section(props, slots))

    def test_loaded_but_idle_reports_no_processing(self):
        workload = self.parse([idle_slot()])
        self.assertEqual(workload["loadedCount"], 1)
        self.assertEqual(workload["state"], "loaded")
        self.assertEqual(workload["processing"], 0)
        self.assertEqual(workload["slotsTotal"], 1)
        self.assertEqual((workload["tokensIn"], workload["tokensOut"]), (0, 0))

    def test_counts_only_the_busy_slot(self):
        workload = self.parse([busy_slot(decoded=12), idle_slot(), idle_slot()])
        self.assertEqual(workload["processing"], 1)
        self.assertEqual(workload["slotsTotal"], 3)
        self.assertEqual(workload["tokensIn"], 74)
        self.assertEqual(workload["tokensOut"], 12)

    def test_model_row_carries_the_same_token_copy(self):
        workload = self.parse([busy_slot(decoded=12), idle_slot()])
        model = workload["models"][0]
        self.assertEqual(model["slotsProcessing"], 1)
        self.assertEqual((model["tokensIn"], model["tokensOut"]), (74, 12))


def swap_section(running, catalog=None, slots=None):
    """A llama-swap section; `slots` maps model id -> its /slots payload."""
    lines = ["#RUNNING", json.dumps(running), "#MODELS"]
    if catalog is not None:
        lines.append(json.dumps(catalog))
    for model_id, payload in (slots or {}).items():
        lines.append(f"#SLOT:{model_id}")
        lines += json.dumps(payload).split("\n")
    return lines


def swap_running(*model_ids):
    return {"running": [
        {"model": model_id, "cmd": f"llama-server -m /models/{model_id}.gguf --port 21560"}
        for model_id in model_ids
    ]}


def vllm_section(health="200", model_id="qwen4", max_model_len=131072,
                 running=1, waiting=0, kv=0.6875, queries=1000, hits=250,
                 prompt=44438889, generation=1142549):
    """A vLLM/vLLM probe section in the exact wire shape."""
    models = {"object": "list", "data": [{
        "id": model_id, "object": "model", "max_model_len": max_model_len,
    }]}
    labels = f'{{engine="0",model_name="{model_id}"}}'
    metrics = [
        f"vllm:num_requests_running{labels} {float(running)}",
        f"vllm:num_requests_waiting{labels} {float(waiting)}",
        f"vllm:kv_cache_usage_perc{labels} {float(kv)}",
        f"vllm:prefix_cache_queries_total{labels} {float(queries)}",
        f"vllm:prefix_cache_hits_total{labels} {float(hits)}",
        f"vllm:prompt_tokens_total{labels} {float(prompt)}",
        f"vllm:generation_tokens_total{labels} {float(generation)}",
        f"vllm:request_success_total{labels} 99.0",
    ]
    return ["#HEALTH", health, "#MODELS", json.dumps(models), "#METRICS"] + metrics


class LlamaSwap(unittest.TestCase):
    """The 3090 lane: llama-swap answers /slots only under /upstream/<model>/."""

    @classmethod
    def setUpClass(cls):
        cls.gpu = load_gpu()

    def parse(self, slots=None, running=None):
        probe = {"name": "llama-alpha-3090", "port": 21590, "kind": "llm"}
        section = swap_section(running or swap_running("bonsai"), None, slots)
        return self.gpu.parse_llama_swap("alpha", probe, section)

    def test_running_ids_come_from_the_model_field(self):
        running = {"running": [{"model": "bonsai", "name": "Bonsai (display)"}]}
        self.assertEqual(self.gpu._llama_swap_running(running), [("bonsai", "")])

    def test_no_slot_block_reads_as_idle_not_as_an_error(self):
        # The pre-fix state: model loaded, no slot data anywhere. Under-count.
        workload = self.parse()
        self.assertEqual(workload["loadedCount"], 1)
        self.assertEqual(workload["state"], "loaded")
        self.assertEqual(workload["processing"], 0)
        self.assertEqual(workload["slotsTotal"], 0)
        self.assertEqual((workload["tokensIn"], workload["tokensOut"]), (0, 0))
        self.assertEqual(workload["models"][0]["slots"], 0)

    def test_upstream_slots_count_as_processing(self):
        workload = self.parse({"bonsai": [busy_slot(prompt=40, decoded=5)]})
        self.assertEqual(workload["processing"], 1)
        self.assertEqual(workload["slotsTotal"], 1)
        self.assertEqual((workload["tokensIn"], workload["tokensOut"]), (40, 5))
        model = workload["models"][0]
        self.assertEqual(model["slotsProcessing"], 1)
        self.assertEqual((model["tokensIn"], model["tokensOut"]), (40, 5))

    def test_idle_upstream_slot_is_not_inference(self):
        workload = self.parse({"bonsai": [idle_slot()]})
        self.assertEqual(workload["processing"], 0)
        self.assertEqual(workload["slotsTotal"], 1)
        self.assertEqual((workload["tokensIn"], workload["tokensOut"]), (0, 0))

    def test_two_running_models_sum_their_slots(self):
        running = swap_running("a", "b")
        workload = self.parse(
            {"a": [busy_slot(prompt=10, decoded=2)], "b": [idle_slot(), busy_slot(prompt=3, decoded=1)]},
            running=running,
        )
        self.assertEqual(workload["loadedCount"], 2)
        self.assertEqual(workload["processing"], 2)
        self.assertEqual(workload["slotsTotal"], 3)
        self.assertEqual((workload["tokensIn"], workload["tokensOut"]), (13, 3))

    def test_slot_block_for_a_model_that_is_not_running_is_ignored(self):
        workload = self.parse({"other": [busy_slot()]})
        self.assertEqual(workload["processing"], 0)
        self.assertEqual(workload["slotsTotal"], 0)


class LlamaSwapSecondPass(unittest.TestCase):
    """The wiring that makes the slot blocks exist at all."""

    @classmethod
    def setUpClass(cls):
        cls.gpu = load_gpu()

    def test_second_pass_requests_each_running_models_upstream_slots(self):
        gpu = self.gpu
        sections = {"WL0": ["#NAME", "llama-alpha-3090", "#RUNNING", json.dumps(swap_running("peer/bonsai"))]}
        seen = {}

        def fake_probe(name, config, script):
            seen["script"] = script
            return name, {"SSLOT0": [json.dumps([busy_slot(prompt=8, decoded=4)])]}, True

        config = {"workloads": [{"type": "llama_swap", "port": 21590}]}
        with mock.patch.object(gpu, "_probe_command", fake_probe):
            gpu._add_llama_swap_slots("alpha", config, sections)

        # A peer id contains a slash, so it must be URL-quoted.
        self.assertIn("/upstream/peer%2Fbonsai/slots", seen["script"])
        self.assertIn("#SLOT:peer/bonsai", sections["WL0"])

    def test_a_dead_host_leaves_the_section_untouched(self):
        gpu = self.gpu
        sections = {"WL0": ["#RUNNING", json.dumps(swap_running("bonsai"))]}
        before = list(sections["WL0"])
        config = {"workloads": [{"type": "llama_swap", "port": 21590}]}
        with mock.patch.object(gpu, "_probe_command", lambda name, cfg, script: (name, None, False)):
            gpu._add_llama_swap_slots("alpha", config, sections)
        self.assertEqual(sections["WL0"], before)

    def test_idle_swap_never_asks_for_slots(self):
        gpu = self.gpu
        sections = {"WL0": ["#RUNNING", json.dumps({"running": []})]}
        config = {"workloads": [{"type": "llama_swap", "port": 21590}]}
        calls = []
        with mock.patch.object(
            gpu, "_probe_command", lambda name, cfg, script: (calls.append(script), (name, {}, True))[1]
        ):
            gpu._add_llama_swap_slots("alpha", config, sections)
        self.assertEqual(calls, [])


class VllmProbe(unittest.TestCase):
    """vLLM on the 3090: vLLM /health + /v1/models + /metrics."""

    @classmethod
    def setUpClass(cls):
        cls.gpu = load_gpu()

    def parse(self, **kwargs):
        probe = {"name": "vLLM", "port": 8000, "kind": "llm"}
        return self.gpu.parse_vllm("alpha", probe, vllm_section(**kwargs))

    def test_busy_vllm_carries_model_requests_cache_and_tokens(self):
        workload = self.parse(running=1, waiting=2, kv=0.6875,
                              queries=1000, hits=250,
                              prompt=44438889, generation=1142549)
        self.assertTrue(workload["health"])
        self.assertEqual(workload["type"], "vllm")
        self.assertEqual(workload["state"], "loaded")
        self.assertEqual(workload["models"][0]["id"], "qwen4")
        self.assertEqual(workload["models"][0]["context"], 131072)
        self.assertEqual(workload["loadedCount"], 1)
        self.assertEqual(workload["catalogCount"], 1)
        self.assertEqual(workload["requestsRunning"], 1)
        self.assertEqual(workload["requestsWaiting"], 2)
        self.assertAlmostEqual(workload["kvCacheUsage"], 0.6875)
        self.assertAlmostEqual(workload["prefixCacheHitRate"], 0.25)
        self.assertEqual((workload["tokensInTotal"], workload["tokensOutTotal"]),
                         (44438889, 1142549))
        # A running request is live inference; cumulative totals are not
        # active-job tokens, so the old per-job fields stay zero.
        self.assertEqual(workload["processing"], 1)
        self.assertEqual((workload["tokensIn"], workload["tokensOut"]), (0, 0))

    def test_busy_vllm_marks_the_bar_inference_busy(self):
        workload = self.parse(running=1, waiting=0)
        bundle = {"gpus": [], "workloads": {
            "llm": [workload], "image": [], "audio": [], "transcode": [],
        }}
        inference = self.gpu._compose(bundle, [])["totals"]["inference"]
        self.assertTrue(inference["busy"])
        self.assertEqual(inference["active"], 1)
        self.assertEqual(inference["processingSlots"], 1)
        self.assertEqual(inference["workloads"], ["vLLM"])

    def test_idle_vllm_is_loaded_but_not_inference(self):
        workload = self.parse(running=0, waiting=0, kv=0.0,
                              queries=0, hits=0, prompt=0, generation=0)
        self.assertTrue(workload["health"])
        self.assertEqual(workload["loadedCount"], 1)
        self.assertEqual(workload["processing"], 0)
        self.assertEqual(workload["requestsRunning"], 0)
        bundle = {"gpus": [], "workloads": {
            "llm": [workload], "image": [], "audio": [], "transcode": [],
        }}
        inference = self.gpu._compose(bundle, [])["totals"]["inference"]
        self.assertFalse(inference["busy"])
        self.assertEqual(inference["active"], 0)

    def test_down_vllm_clears_live_counts(self):
        workload = self.parse(health="000", running=3)
        self.assertFalse(workload["health"])
        self.assertEqual(workload["state"], "down")
        self.assertEqual(workload["loadedCount"], 0)
        self.assertEqual(workload["processing"], 0)
        self.assertEqual(workload["requestsRunning"], 0)
        self.assertEqual(workload["error"], "no health response")

    def test_script_probes_health_models_and_metrics(self):
        config = {"workloads": [{"type": "vllm", "name": "vLLM", "port": 8000}]}
        script = self.gpu._linux_script(config, False)
        self.assertIn("http://127.0.0.1:8000/health", script)
        self.assertIn("http://127.0.0.1:8000/v1/models", script)
        self.assertIn("http://127.0.0.1:8000/metrics", script)
        self.assertIn("num_requests_running", script)
        self.assertNotIn("# HELP", script)


class InferenceTotals(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.gpu = load_gpu()

    def compose(self, llm=(), image=(), audio=()):
        bundle = {
            "gpus": [],
            "workloads": {"llm": list(llm), "image": list(image), "audio": list(audio), "transcode": []},
        }
        return self.gpu._compose(bundle, [])

    def llm(self, name="llama-gamma", loaded=1, slots=2, processing=0, tin=0, tout=0):
        return {
            "name": name, "loadedCount": loaded, "slotsTotal": slots,
            "processing": processing, "tokensIn": tin, "tokensOut": tout,
        }

    def test_two_loaded_idle_servers_are_not_inference(self):
        totals = self.compose(llm=[self.llm("a"), self.llm("b")])
        inference = totals["totals"]["inference"]
        self.assertEqual(totals["totals"]["modelsLoaded"], 2)
        self.assertFalse(inference["busy"])
        self.assertEqual(inference["active"], 0)
        self.assertEqual(inference["processingSlots"], 0)
        self.assertEqual(inference["totalSlots"], 4)

    def test_busy_slot_marks_the_workload_active(self):
        totals = self.compose(llm=[self.llm("a", processing=1, tin=74, tout=12), self.llm("b")])
        inference = totals["totals"]["inference"]
        self.assertTrue(inference["busy"])
        self.assertEqual(inference["active"], 1)
        self.assertEqual(inference["processingSlots"], 1)
        self.assertEqual(inference["workloads"], ["a"])
        self.assertEqual((inference["tokensIn"], inference["tokensOut"]), (74, 12))

    def test_comfyui_queue_counts_as_work_not_as_slots(self):
        image = [{"name": "ComfyUI alpha", "queueRunning": 2, "queuePending": 3}]
        inference = self.compose(image=image)["totals"]["inference"]
        self.assertTrue(inference["busy"])
        self.assertEqual(inference["queueRunning"], 2)
        self.assertEqual(inference["queuePending"], 3)
        self.assertEqual(inference["processingSlots"], 0)
        self.assertEqual(inference["active"], 1)

    def test_idle_comfyui_is_not_busy(self):
        image = [{"name": "ComfyUI alpha", "queueRunning": 0, "queuePending": 0}]
        inference = self.compose(image=image)["totals"]["inference"]
        self.assertFalse(inference["busy"])
        self.assertEqual(inference["active"], 0)

    def test_empty_fleet_still_has_the_key(self):
        inference = self.compose()["totals"]["inference"]
        self.assertFalse(inference["busy"])
        self.assertEqual(inference["active"], 0)
        self.assertEqual(inference["workloads"], [])


if __name__ == "__main__":
    unittest.main()
