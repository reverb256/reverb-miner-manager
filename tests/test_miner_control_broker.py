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
    os.environ["REVERB_MINER_MANAGER_CONFIG"] = str(ROOT / "tests" / "fixtures" / "config.json")
    os.environ.pop("OMARCHY_MINERS_HOSTS", None)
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

    def test_gpu_id_derives_from_configured_prefix(self):
        self.assertEqual(
            self.mc.broker_gpu_id({"deploy": "peakminer-1000"}),
            "1000",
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
                cache = Path(tmp) / "reverb-miner-broker-url"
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
                {"deploy": "peakminer-1000"}, "pause"
            )
        self.assertTrue(ok)
        self.assertEqual(state, "paused")
        self.assertEqual(error, "")
        self.assertEqual([c[2] for c in calls], ["/hold"])
        self.assertEqual(calls[0][3]["gpu"], "1000")
        self.assertEqual(calls[0][3]["actor"], "test-panel")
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
                {"deploy": "peakminer-1000"}, "evict"
            )
        self.assertTrue(ok)
        self.assertEqual(state, "evicted")
        self.assertEqual(error, "")
        self.assertEqual(calls[0][2], "/hold")
        self.assertEqual(calls[0][3]["mode"], "evict")
        self.assertEqual(calls[0][3]["reason"], "panel-evict")
        self.assertEqual(calls[0][3]["actor"], "test-panel")

    @staticmethod
    def _entry(**overrides):
        entry = {
            "gpu": "1000",
            "miner": "peakminer-1000",
            "resident": "strata-1000",
            "resident_evicted": False,
            "paused": False,
            "hold": {"held": False, "mode": "hold"},
        }
        entry.update(overrides)
        return entry

    def _run_llm(self, action, entry, post=None):
        calls = []

        def fake_call(base, method, path, body=None, timeout=60):
            calls.append((method, path, body))
            if path == "/status":
                return 200, {"gpus": [entry]}
            if post is not None:
                return post(path, body)
            return 200, {"ok": True, "state": "done"}

        with mock.patch.object(self.mc, "broker_url", lambda force=False: "http://broker"), \
                mock.patch.object(self.mc, "broker_call", fake_call):
            ok, state, error = self.mc.broker_llm(
                {"deploy": "peakminer-1000"}, action
            )
        return ok, state, error, calls

    def test_llm_unload_running_uses_resident_only_preempt(self):
        ok, state, error, calls = self._run_llm(
            "llm-unload", self._entry(paused=False)
        )
        self.assertTrue(ok, error)
        self.assertEqual(state, "unloaded")
        self.assertEqual([c[1] for c in calls], ["/status", "/preempt"])
        body = calls[1][2]
        self.assertEqual(body["gpu"], "1000")
        self.assertEqual(body["owner"], "test-panel:llm")
        self.assertTrue(body["residentOnly"])
        self.assertGreater(body["ttlSeconds"], 0)

    def test_llm_unload_while_hold_switches_hold_to_evict(self):
        entry = self._entry(
            paused=True, hold={"held": True, "mode": "hold"}
        )
        ok, state, error, calls = self._run_llm("llm-unload", entry)
        self.assertTrue(ok, error)
        self.assertEqual(state, "unloaded")
        self.assertEqual([c[1] for c in calls], ["/status", "/hold"])
        body = calls[1][2]
        self.assertEqual(body["mode"], "evict")
        self.assertEqual(body["actor"], "test-panel")
        self.assertEqual(body["reason"], "panel-llm-unload")

    def test_llm_load_running_releases_resident_owner(self):
        entry = self._entry(resident_evicted=True, paused=False)
        ok, state, error, calls = self._run_llm("llm-load", entry)
        self.assertTrue(ok, error)
        self.assertEqual(state, "loaded")
        self.assertEqual([c[1] for c in calls], ["/status", "/release"])
        self.assertEqual(calls[1][2], {"gpu": "1000", "owner": "test-panel:llm"})

    def test_llm_load_409_when_broker_no_longer_holds_rechecks_status(self):
        entries = [
            self._entry(resident_evicted=True, paused=False),
            self._entry(resident_evicted=False, paused=False),
        ]
        calls = []

        def fake_call(base, method, path, body=None, timeout=60):
            calls.append((method, path, body))
            if path == "/status":
                return 200, {"gpus": [entries.pop(0)]}
            if path == "/release":
                return 409, {
                    "error": "no broker-owned pause or hold to release",
                    "retryable": False,
                }
            return 500, {"error": "unexpected"}

        with mock.patch.object(self.mc, "broker_url", lambda force=False: "http://broker"), \
                mock.patch.object(self.mc, "broker_call", fake_call):
            ok, state, error = self.mc.broker_llm(
                {"deploy": "peakminer-1000"}, "llm-load"
            )
        self.assertTrue(ok, error)
        self.assertEqual(state, "loaded")
        self.assertEqual([c[1] for c in calls], ["/status", "/release", "/status"])

    def test_llm_load_while_hold_restores_then_reholds(self):
        entry = self._entry(
            resident_evicted=True, paused=True,
            hold={"held": True, "mode": "evict"},
        )

        def fake_post(path, body):
            if path == "/start":
                return 200, {"state": "resuming"}
            if path == "/hold":
                return 200, {"resident_evicted": False}
            return 500, {"error": "unexpected"}

        ok, state, error, calls = self._run_llm("llm-load", entry, post=fake_post)
        self.assertTrue(ok, error)
        self.assertEqual(state, "loaded")
        self.assertEqual([c[1] for c in calls], ["/status", "/start", "/hold"])
        self.assertEqual(calls[1][2], {"gpu": "1000", "actor": "test-panel"})
        self.assertEqual(calls[2][2]["mode"], "hold")
        self.assertEqual(calls[2][2]["reason"], "panel-llm-load")

    def test_llm_actions_require_a_resident_lane(self):
        ok, state, error, calls = self._run_llm(
            "llm-unload", self._entry(resident="")
        )
        self.assertFalse(ok)
        self.assertEqual(state, "unknown")
        self.assertIn("no resident LLM lane", error)
        self.assertEqual([c[1] for c in calls], ["/status"])

    def test_llm_unload_does_not_claim_an_already_free_card(self):
        def fake_post(path, body):
            return 202, {"status": "card-already-free"}

        ok, state, error, calls = self._run_llm(
            "llm-unload", self._entry(paused=False), post=fake_post
        )
        self.assertFalse(ok)
        self.assertEqual(state, "unknown")
        self.assertIn("paused for inference", error)

    def test_resume_posts_start_directly(self):
        calls = []

        def fake_call(base, method, path, body=None, timeout=60):
            calls.append((path, body))
            return 200, {"ok": True}

        with mock.patch.object(self.mc, "broker_url", lambda force=False: "http://broker"), \
                mock.patch.object(self.mc, "broker_call", fake_call):
            ok, state, error = self.mc.broker_control(
                {"deploy": "peakminer-1000"}, "resume"
            )
        self.assertTrue(ok)
        self.assertEqual(state, "resuming")
        self.assertEqual(calls[0][0], "/start")
        self.assertEqual(calls[0][1], {"gpu": "1000", "actor": "test-panel"})

    def test_deferred_start_is_a_pending_state_not_a_panel_error(self):
        def fake_call(base, method, path, body=None, timeout=60):
            return 409, {"state": "deferred", "deferred": True,
                         "detail": "renderer queue unknown",
                         "error": "renderer queue unknown"}

        with mock.patch.object(self.mc, "broker_url", lambda force=False: "http://broker"), \
                mock.patch.object(self.mc, "broker_call", fake_call):
            ok, state, error = self.mc.broker_control(
                {"deploy": "peakminer-1000"}, "resume"
            )
        self.assertTrue(ok)
        self.assertEqual(state, "deferred")
        self.assertEqual(error, "")

    def test_refused_start_surfaces_the_broker_error_detail(self):
        def fake_call(base, method, path, body=None, timeout=60):
            return 409, {"state": "blocked",
                         "error": "GPU 1000 is manual-pause-only"}

        with mock.patch.object(self.mc, "broker_url", lambda force=False: "http://broker"), \
                mock.patch.object(self.mc, "broker_call", fake_call):
            ok, state, error = self.mc.broker_control(
                {"deploy": "peakminer-1000"}, "resume"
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
                    {"gpu": "renamed-1000", "miner": "peakminer-1000"},
                ]}
            if path == "/hold" and gpu == "renamed-1000":
                return 200, {"ok": True}
            return 404, {"error": "unknown gpu"}

        with mock.patch.object(self.mc, "broker_url", lambda force=False: "http://broker"), \
                mock.patch.object(self.mc, "broker_call", fake_call):
            ok, state, _error = self.mc.broker_control(
                {"deploy": "peakminer-1000"}, "pause"
            )
        self.assertTrue(ok)
        self.assertEqual(state, "paused")
        self.assertEqual(calls, [
            ("POST", "/hold", "1000"),
            ("GET", "/status", None),
            ("POST", "/hold", "renamed-1000"),
        ])

    def test_find_miner_resolves_the_requested_k3s_row(self):
        """Each configured host resolves its own control target."""
        _config, miner = self.mc.find_miner("alpha", "peakminer-1000.service")
        self.assertEqual(miner["k8s"]["deploy"], "peakminer-1000")
        _config, miner = self.mc.find_miner("alpha", "peakminer-1000")
        self.assertEqual(miner["k8s"]["deploy"], "peakminer-1000")
        _config, miner = self.mc.find_miner("beta", "peakminer-beta-2000.service")
        self.assertEqual(miner["k8s"]["deploy"], "peakminer-beta-2000")

    def test_find_miner_rejects_an_empty_target(self):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            with self.assertRaises(SystemExit) as raised:
                self.mc.find_miner("alpha", "")
        self.assertEqual(raised.exception.code, 1)
        self.assertIn("Unknown unit for alpha", output.getvalue())

    def test_nssm_pause_mode_is_per_miner_override(self):
        self.assertTrue(self.mc._pause_via_stop({}, {"pauseMode": "stop"}))
        self.assertFalse(self.mc._pause_via_stop({"pauseMode": "pause"}, {"pauseMode": "stop"}))
        self.assertTrue(self.mc._pause_via_stop({"pauseMode": "stop"}, {"pauseMode": "pause"}))

        base = self.mc.FLEET["winbox"]["miners"][0]
        default_miner = dict(base)
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with mock.patch.object(self.mc.subprocess, "run", side_effect=fake_run), \
                mock.patch.object(self.mc, "nssm_status", return_value=(True, "stopped", "")):
            ok, state, error = self.mc.nssm_control(default_miner, "pause")
        self.assertTrue(ok, error)
        self.assertEqual(state, "stopped")
        self.assertIn("nssm.exe stop miner-svc", calls[0][-1])

        calls.clear()
        override_miner = dict(base, pauseMode="pause")
        with mock.patch.object(self.mc.subprocess, "run", side_effect=fake_run), \
                mock.patch.object(self.mc, "nssm_status", return_value=(True, "paused", "")):
            ok, state, error = self.mc.nssm_control(override_miner, "pause")
        self.assertTrue(ok, error)
        self.assertEqual(state, "paused")
        self.assertIn("nssm.exe pause miner-svc", calls[0][-1])

    def test_k3s_pause_maps_to_the_requested_broker_gpu(self):
        _config, miner = self.mc.find_miner("alpha", "peakminer-1000.service")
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
        self.assertEqual(calls[0][2]["gpu"], "1000")
        self.assertEqual(calls[0][2]["actor"], "test-panel")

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
                    {"deploy": "peakminer-1000"}, "resume"
                )
        self.assertTrue(ok, error)
        self.assertEqual(state, "resuming")
        self.assertEqual(bases, ["http://old:21570", "http://new:21570"])
        self.assertEqual(url_calls, [False, True])


class BrokerModes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mc = load_miner_control()

    @staticmethod
    def _entry(**overrides):
        entry = {
            "gpu": "1000",
            "miner": "peakminer-1000",
            "resident": "strata-1000",
            "resident_evicted": False,
            "paused": False,
            "hold": {"held": False, "mode": "hold"},
        }
        entry.update(overrides)
        return entry

    def _run_mode(self, target, entries, posts=None):
        calls = []
        queue = [dict(e) for e in entries]

        def fake_call(base, method, path, body=None, timeout=60):
            calls.append((method, path, body))
            if path == "/status":
                row = queue.pop(0) if len(queue) > 1 else queue[0]
                return 200, {"gpus": [row]}
            if posts and path in posts:
                return posts[path](body)
            return 200, {"ok": True}

        with mock.patch.object(self.mc, "broker_url", lambda force=False: "http://broker"), \
                mock.patch.object(self.mc, "broker_call", fake_call):
            ok, state, error = self.mc.broker_mode(
                {"deploy": "peakminer-1000"}, target
            )
        return ok, state, error, calls

    def test_mining_unloads_the_resident_and_keeps_the_miner_running(self):
        ok, state, error, calls = self._run_mode("mining", [self._entry()])
        self.assertTrue(ok, error)
        self.assertEqual(state, "mining")
        self.assertEqual([c[1] for c in calls],
                         ["/status", "/status", "/preempt", "/status"])
        self.assertTrue(calls[2][2]["residentOnly"])
        self.assertEqual(calls[2][2]["owner"], "test-panel:llm")

    def test_model_loads_the_resident_and_holds_the_miner(self):
        ok, state, error, calls = self._run_mode("model", [self._entry()])
        self.assertTrue(ok, error)
        self.assertEqual(state, "model")
        self.assertEqual([c[1] for c in calls], ["/status", "/status", "/hold"])
        self.assertEqual(calls[2][2]["mode"], "hold")

    def test_co_mining_starts_the_miner_with_the_model_kept(self):
        entry = self._entry(paused=True, hold={"held": True, "mode": "hold"})
        ok, state, error, calls = self._run_mode("co-mining", [entry])
        self.assertTrue(ok, error)
        self.assertEqual(state, "co-mining")
        self.assertEqual([c[1] for c in calls], ["/status", "/status", "/start"])

    def test_co_mining_restores_an_evicted_resident(self):
        entry = self._entry(resident_evicted=True)
        ok, state, error, calls = self._run_mode("co-mining", [entry])
        self.assertTrue(ok, error)
        self.assertEqual(state, "co-mining")
        self.assertEqual([c[1] for c in calls],
                         ["/status", "/status", "/release", "/status"])
        self.assertEqual(calls[2][2]["owner"], "test-panel:llm")

    def test_mining_from_a_hold_evicts_the_resident_then_resumes_the_miner(self):
        entry = self._entry(paused=True, hold={"held": True, "mode": "hold"})
        held = self._entry(paused=True, hold={"held": True, "mode": "evict"})
        ok, state, error, calls = self._run_mode(
            "mining", [entry, entry, held],
            posts={"/hold": lambda body: (200, {"ok": True})},
        )
        self.assertTrue(ok, error)
        self.assertEqual(state, "mining")
        self.assertEqual([c[1] for c in calls],
                         ["/status", "/status", "/hold", "/status", "/start"])
        self.assertEqual(calls[2][2]["mode"], "evict")

    def test_mode_requires_a_resident_lane(self):
        ok, state, error, calls = self._run_mode(
            "co-mining", [self._entry(resident="")]
        )
        self.assertFalse(ok)
        self.assertEqual(state, "unknown")
        self.assertIn("no resident LLM lane", error)
        self.assertEqual([c[1] for c in calls], ["/status"])

    def test_unknown_mode_is_rejected_before_any_broker_call(self):
        ok, state, error, calls = self._run_mode("turbo", [self._entry()])
        self.assertFalse(ok)
        self.assertEqual(state, "unknown")
        self.assertIn("unsupported mode", error)
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
