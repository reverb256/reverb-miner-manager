"""Hermetic tests for the miner-control broker hot path.

The panel click path must not spend a kubectl call plus GET /status before
POST /hold or /start on every toggle. These tests pin the URL cache, the
deploy-to-gpu derivation, the /status fallback, and stale-IP rediscovery.
"""

from __future__ import annotations

import contextlib
import importlib.machinery
import importlib.util
import io
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]


def load_miner_control():
    loader = importlib.machinery.SourceFileLoader(
        "miner_control_broker", str(ROOT / "miner-control")
    )
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class BrokerHotPath(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mc = load_miner_control()

    def test_gpu_id_derives_from_peakminer_deploy_name(self):
        self.assertEqual(
            self.mc.broker_gpu_id({"deploy": "peakminer-zephyr-3090"}),
            "zephyr-3090",
        )
        self.assertEqual(
            self.mc.broker_gpu_id({"deploy": "custom-miner"}), "custom-miner"
        )

    def test_broker_url_cache_avoids_kubectl_per_click(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": tmp}, clear=False):
                os.environ.pop("MINER_BROKER_URL", None)
                calls = []

                def fake_run(cmd, env):
                    calls.append(cmd)
                    return subprocess.CompletedProcess(cmd, 0, "10.0.0.5\n", "")

                with mock.patch.object(self.mc, "run_k8s", fake_run), \
                        mock.patch.object(self.mc, "kubectl_bin", lambda: "kubectl"):
                    self.assertEqual(self.mc.broker_url(), "http://10.0.0.5:21570")
                    self.assertEqual(self.mc.broker_url(), "http://10.0.0.5:21570")
                self.assertEqual(len(calls), 1)
                cache = Path(tmp) / "miner-broker-url"
                self.assertTrue(cache.is_file())
                self.assertEqual(cache.read_text(encoding="utf-8").strip(),
                                 "http://10.0.0.5:21570")
                self.assertEqual(cache.stat().st_mode & 0o777, 0o600)

    def test_broker_url_env_override_skips_kubectl(self):
        with mock.patch.dict(os.environ, {"MINER_BROKER_URL": "http://broker:21570/"}, clear=False):
            with mock.patch.object(self.mc, "run_k8s",
                                   side_effect=AssertionError("kubectl called")):
                self.assertEqual(self.mc.broker_url(), "http://broker:21570")

    def test_pause_posts_directly_without_status_lookup(self):
        calls = []

        def fake_call(base, method, path, body=None, timeout=60):
            calls.append((base, method, path, body))
            return 200, {"ok": True}

        with mock.patch.object(self.mc, "broker_url", lambda force=False: "http://broker"), \
                mock.patch.object(self.mc, "broker_call", fake_call):
            ok, state, error = self.mc.broker_control(
                {"deploy": "peakminer-zephyr-3090"}, "pause"
            )
        self.assertTrue(ok)
        self.assertEqual(state, "paused")
        self.assertEqual(error, "")
        self.assertEqual([c[2] for c in calls], ["/hold"])
        self.assertEqual(calls[0][3]["gpu"], "zephyr-3090")
        self.assertEqual(calls[0][3]["actor"], "omarchy-panel")
        self.assertEqual(calls[0][3]["mode"], "hold")
        self.assertEqual(calls[0][3]["reason"], "panel-pause")

    def test_evict_posts_hold_in_evict_mode(self):
        calls = []

        def fake_call(base, method, path, body=None, timeout=60):
            calls.append((base, method, path, body))
            return 200, {"ok": True}

        with mock.patch.object(self.mc, "broker_url", lambda force=False: "http://broker"), \
                mock.patch.object(self.mc, "broker_call", fake_call):
            ok, state, error = self.mc.broker_control(
                {"deploy": "peakminer-zephyr-3090"}, "evict"
            )
        self.assertTrue(ok)
        self.assertEqual(state, "evicted")
        self.assertEqual(error, "")
        self.assertEqual(calls[0][2], "/hold")
        self.assertEqual(calls[0][3]["mode"], "evict")
        self.assertEqual(calls[0][3]["reason"], "panel-evict")
        self.assertEqual(calls[0][3]["actor"], "omarchy-panel")

    def test_resume_posts_start_directly(self):
        calls = []

        def fake_call(base, method, path, body=None, timeout=60):
            calls.append((path, body))
            return 200, {"ok": True}

        with mock.patch.object(self.mc, "broker_url", lambda force=False: "http://broker"), \
                mock.patch.object(self.mc, "broker_call", fake_call):
            ok, state, error = self.mc.broker_control(
                {"deploy": "peakminer-zephyr-3090"}, "resume"
            )
        self.assertTrue(ok)
        self.assertEqual(state, "resuming")
        self.assertEqual(calls[0][0], "/start")
        self.assertEqual(calls[0][1], {"gpu": "zephyr-3090", "actor": "omarchy-panel"})

    def test_deferred_start_is_a_pending_state_not_a_panel_error(self):
        def fake_call(base, method, path, body=None, timeout=60):
            return 409, {"state": "deferred", "deferred": True,
                         "detail": "renderer queue unknown",
                         "error": "renderer queue unknown"}

        with mock.patch.object(self.mc, "broker_url", lambda force=False: "http://broker"), \
                mock.patch.object(self.mc, "broker_call", fake_call):
            ok, state, error = self.mc.broker_control(
                {"deploy": "peakminer-zephyr-3090"}, "resume"
            )
        self.assertTrue(ok)
        self.assertEqual(state, "deferred")
        self.assertEqual(error, "")

    def test_refused_start_surfaces_the_broker_error_detail(self):
        def fake_call(base, method, path, body=None, timeout=60):
            return 409, {"state": "blocked",
                         "error": "GPU zephyr-3090 is manual-pause-only"}

        with mock.patch.object(self.mc, "broker_url", lambda force=False: "http://broker"), \
                mock.patch.object(self.mc, "broker_call", fake_call):
            ok, state, error = self.mc.broker_control(
                {"deploy": "peakminer-zephyr-3090"}, "resume"
            )
        self.assertFalse(ok)
        self.assertEqual(state, "unknown")
        self.assertIn("HTTP 409", error)
        self.assertIn("manual-pause-only", error)

    def test_unknown_gpu_falls_back_to_status_and_retries(self):
        calls = []

        def fake_call(base, method, path, body=None, timeout=60):
            gpu = (body or {}).get("gpu")
            calls.append((method, path, gpu))
            if path == "/status":
                return 200, {"gpus": [
                    {"gpu": "renamed-3090", "miner": "peakminer-zephyr-3090"},
                ]}
            if path == "/hold" and gpu == "renamed-3090":
                return 200, {"ok": True}
            return 404, {"error": "unknown gpu"}

        with mock.patch.object(self.mc, "broker_url", lambda force=False: "http://broker"), \
                mock.patch.object(self.mc, "broker_call", fake_call):
            ok, state, _error = self.mc.broker_control(
                {"deploy": "peakminer-zephyr-3090"}, "pause"
            )
        self.assertTrue(ok)
        self.assertEqual(state, "paused")
        self.assertEqual(calls, [
            ("POST", "/hold", "zephyr-3090"),
            ("GET", "/status", None),
            ("POST", "/hold", "renamed-3090"),
        ])

    def test_find_miner_resolves_the_requested_k3s_row(self):
        """A multi-card host must never resolve both rows to the first slot."""
        _config, miner = self.mc.find_miner("zephyr", "peakminer-3090.service")
        self.assertEqual(miner["k8s"]["deploy"], "peakminer-zephyr-3090")
        _config, miner = self.mc.find_miner("zephyr", "peakminer-zephyr-3090")
        self.assertEqual(miner["k8s"]["deploy"], "peakminer-zephyr-3090")
        _config, miner = self.mc.find_miner("zephyr", "peakminer-3060ti.service")
        self.assertEqual(miner["k8s"]["deploy"], "peakminer-zephyr-3060ti")
        _config, miner = self.mc.find_miner("forge", "peakminer-forge-4060-1.service")
        self.assertEqual(miner["k8s"]["deploy"], "peakminer-forge-4060-1")

    def test_find_miner_rejects_an_empty_target(self):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            with self.assertRaises(SystemExit) as raised:
                self.mc.find_miner("zephyr", "")
        self.assertEqual(raised.exception.code, 1)
        self.assertIn("Unknown unit for zephyr", output.getvalue())

    def test_k3s_pause_maps_to_the_requested_broker_gpu(self):
        _config, miner = self.mc.find_miner("zephyr", "peakminer-3090.service")
        calls = []

        def fake_call(base, method, path, body=None, timeout=60):
            calls.append((method, path, body))
            return 200, {"ok": True}

        with mock.patch.object(self.mc, "broker_url", lambda force=False: "http://broker"), \
                mock.patch.object(self.mc, "broker_call", fake_call):
            ok, state, error = self.mc.broker_control(miner["k8s"], "pause")
        self.assertTrue(ok, error)
        self.assertEqual(state, "paused")
        self.assertEqual(calls[0][1], "/hold")
        self.assertEqual(calls[0][2]["gpu"], "zephyr-3090")
        self.assertEqual(calls[0][2]["actor"], "omarchy-panel")

    def test_connection_failure_rediscovers_once(self):
        bases = []
        url_calls = []

        def fake_url(force=False):
            url_calls.append(force)
            return "http://new:21570" if force else "http://old:21570"

        def fake_call(base, method, path, body=None, timeout=60):
            bases.append(base)
            if len(bases) == 1:
                return 0, {"error": "connection refused"}
            return 200, {"ok": True}

        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MINER_BROKER_URL", None)
            with mock.patch.object(self.mc, "broker_url", fake_url), \
                    mock.patch.object(self.mc, "broker_call", fake_call):
                ok, state, error = self.mc.broker_control(
                    {"deploy": "peakminer-zephyr-3090"}, "resume"
                )
        self.assertTrue(ok, error)
        self.assertEqual(state, "resuming")
        self.assertEqual(bases, ["http://old:21570", "http://new:21570"])
        self.assertEqual(url_calls, [False, True])


if __name__ == "__main__":
    unittest.main()
