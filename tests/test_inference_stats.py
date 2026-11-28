"""Regression guards for the inference indicator's data.

The bar has to count work in flight — busy llama.cpp slots and ComfyUI queue
runs — never loaded models or active deployments. A loaded server with every
slot idle is the normal state of the fleet (forge's two forge-4060 servers sit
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

ROOT = Path(__file__).resolve().parents[1]


def load_gpu():
    # Never let a local overrides file skew the counts.
    os.environ["OMARCHY_MINERS_HOSTS"] = str(ROOT / "tests" / "no-host-overrides.json")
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
        probe = {"name": "llama-forge", "port": 21582, "kind": "llm"}
        props = {
            "model_path": "/models/Llama-3.1-8B-Instruct-Q4_K_M.gguf",
            "default_generation_settings": {"n_ctx": 8192},
        }
        return self.gpu.parse_llama_server("forge", probe, llama_section(props, slots))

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

    def llm(self, name="llama-forge", loaded=1, slots=2, processing=0, tin=0, tout=0):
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
        image = [{"name": "ComfyUI zephyr", "queueRunning": 2, "queuePending": 3}]
        inference = self.compose(image=image)["totals"]["inference"]
        self.assertTrue(inference["busy"])
        self.assertEqual(inference["queueRunning"], 2)
        self.assertEqual(inference["queuePending"], 3)
        self.assertEqual(inference["processingSlots"], 0)
        self.assertEqual(inference["active"], 1)

    def test_idle_comfyui_is_not_busy(self):
        image = [{"name": "ComfyUI zephyr", "queueRunning": 0, "queuePending": 0}]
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
