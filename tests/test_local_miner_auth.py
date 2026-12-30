"""Hermetic guards for the local k3s miner API key lookup.

Pods can mount the miner API key from the Kubernetes Secret configured under
k8s.miner_api_key. A request without it returns HTTP 401, so the poller reads
that Secret read-only and never logs or returns the key.

Run by `.github/workflows/ci.yml` via `python3 -m unittest discover`.
"""

from __future__ import annotations

import base64
import importlib.machinery
import importlib.util
import json
import os
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]


def load_poll():
    os.environ["REVERB_MINER_MANAGER_CONFIG"] = str(ROOT / "tests" / "fixtures" / "config.json")
    os.environ.pop("OMARCHY_MINERS_HOSTS", None)
    loader = importlib.machinery.SourceFileLoader("poll_local_auth", str(ROOT / "poll.py"))
    spec = importlib.util.spec_from_loader("poll_local_auth", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class LocalMinerAuth(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.poll = load_poll()

    def setUp(self):
        self.poll.MINER_API_KEY = ""
        self.poll._MINER_API_KEY_FROM_K8S = None
        endpoints = mock.patch.object(self.poll, "_load_k8s_endpoints", return_value=())
        endpoints.start()
        self.addCleanup(endpoints.stop)

    def test_k8s_secret_supplies_and_caches_api_key(self):
        payload = base64.b64encode(b"secret-key").decode("ascii")
        completed = mock.Mock(returncode=0, stdout=json.dumps({"data": {"api-key": payload}}))
        with mock.patch.object(self.poll, "kubectl_bin", return_value="/usr/bin/kubectl"), \
                mock.patch.object(self.poll.subprocess, "run", return_value=completed) as run:
            self.assertEqual(self.poll._k8s_miner_api_key(), "secret-key")
            self.assertEqual(self.poll._k8s_miner_api_key(), "secret-key")
        self.assertEqual(run.call_count, 1)
        args = run.call_args[0][0]
        self.assertEqual(args[:8], ["/usr/bin/kubectl", "-n", "mining", "get", "secret",
                                    "miner-api-key", "-o", "json"])

    def test_endpoints_alive_probe_uses_http_client(self):
        response = mock.Mock(status=401)
        connection = mock.Mock()
        connection.getresponse.return_value = response
        with mock.patch.object(self.poll.http.client, "HTTPSConnection",
                               return_value=connection):
            self.assertTrue(self.poll._k8s_endpoints_alive("10.0.0.2:6443"))

    def test_k8s_secret_lookup_fails_over_to_peer_apiserver(self):
        payload = base64.b64encode(b"secret-key").decode("ascii")
        failed = mock.Mock(returncode=1, stdout="")
        completed = mock.Mock(returncode=0, stdout=json.dumps({"data": {"api-key": payload}}))
        with mock.patch.object(self.poll, "kubectl_bin", return_value="/usr/bin/kubectl"), \
                mock.patch.object(self.poll, "_load_k8s_endpoints",
                                  return_value=("10.0.0.2:6443",)), \
                mock.patch.object(self.poll, "_k8s_endpoints_alive", return_value=True), \
                mock.patch.object(self.poll.subprocess, "run",
                                  side_effect=[failed, completed]) as run:
            self.assertEqual(self.poll._k8s_miner_api_key(), "secret-key")
        self.assertEqual(run.call_count, 2)
        self.assertEqual(run.call_args[0][0][:7], [
            "/usr/bin/kubectl", "--server", "https://10.0.0.2:6443",
            "-n", "mining", "get", "secret",
        ])

    def test_concurrent_lookup_fetches_key_once(self):
        payload = base64.b64encode(b"secret-key").decode("ascii")
        completed = mock.Mock(returncode=0, stdout=json.dumps({"data": {"api-key": payload}}))
        started = threading.Event()
        release = threading.Event()

        def fake_run(*_args, **_kwargs):
            started.set()
            release.wait(2)
            return completed

        with mock.patch.object(self.poll, "kubectl_bin", return_value="/usr/bin/kubectl"):
            with mock.patch.object(self.poll.subprocess, "run", side_effect=fake_run) as run:
                with ThreadPoolExecutor(max_workers=2) as pool:
                    first = pool.submit(self.poll._k8s_miner_api_key)
                    self.assertTrue(started.wait(2), "first lookup did not start")
                    second = pool.submit(self.poll._k8s_miner_api_key)
                    time.sleep(0.05)
                    release.set()
                    self.assertEqual(first.result(2), "secret-key")
                    self.assertEqual(second.result(2), "secret-key")
        self.assertEqual(run.call_count, 1)

    def test_missing_kubectl_or_secret_is_empty_not_fatal(self):
        with mock.patch.object(self.poll, "kubectl_bin", return_value=None):
            self.assertEqual(self.poll._k8s_miner_api_key(), "")
        self.poll._MINER_API_KEY_FROM_K8S = None
        failed = mock.Mock(returncode=1, stdout="")
        with mock.patch.object(self.poll, "kubectl_bin", return_value="/usr/bin/kubectl"), \
                mock.patch.object(self.poll.subprocess, "run", return_value=failed):
            self.assertEqual(self.poll._k8s_miner_api_key(), "")
        self.poll._MINER_API_KEY_FROM_K8S = None
        broken = mock.Mock(returncode=0, stdout="{not json")
        with mock.patch.object(self.poll, "kubectl_bin", return_value="/usr/bin/kubectl"), \
                mock.patch.object(self.poll.subprocess, "run", return_value=broken):
            self.assertEqual(self.poll._k8s_miner_api_key(), "")

    def test_query_miner_sends_k8s_key(self):
        seen = []

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *_exc):
                return False

            def read(self):
                return b'{"gpus": []}'

        def fake_urlopen(request, timeout=3):
            seen.append({k.lower(): v for k, v in dict(request.header_items()).items()})
            return Response()

        with mock.patch.object(self.poll, "_k8s_miner_api_key", return_value="from-secret"), \
                mock.patch.object(self.poll.urllib.request, "urlopen", side_effect=fake_urlopen):
            self.assertEqual(self.poll.query_miner("127.0.0.1", 21554), {"gpus": []})
        self.assertEqual(seen[0].get("x-api-key"), "from-secret")

    def test_linux_ssh_probe_sends_api_key_over_stdin(self):
        completed = mock.Mock(
            returncode=0,
            stdout='MINER 21551 {"hashrate": 5e13, "gpus": [{"id": 0, "hashrate": 5e13}]}\n',
        )
        config = {"ssh": "nexus", "user": "operator", "miners": [{"port": 21551}]}
        with mock.patch.object(self.poll.shutil, "which", return_value="/usr/bin/ssh"), \
                mock.patch.object(self.poll, "_k8s_miner_api_key", return_value="from-secret"), \
                mock.patch.object(self.poll.subprocess, "run", return_value=completed) as run:
            result = self.poll.query_host_over_ssh(config)
        self.assertEqual(result[21551]["hashrate"], 5e13)
        argv = run.call_args.args[0]
        self.assertEqual(argv[-1], "sh -s")
        self.assertNotIn("from-secret", " ".join(argv))
        script = run.call_args.kwargs["input"]
        self.assertIn("X-API-Key: from-secret", script)
        self.assertIn("http://127.0.0.1:21551/summary", script)

    def test_linux_ssh_probe_without_key_omits_header(self):
        completed = mock.Mock(
            returncode=0,
            stdout='MINER 21551 {"hashrate": 1, "gpus": []}\n',
        )
        config = {"ssh": "nexus", "user": "operator", "miners": [{"port": 21551}]}
        with mock.patch.object(self.poll.shutil, "which", return_value="/usr/bin/ssh"), \
                mock.patch.object(self.poll, "_k8s_miner_api_key", return_value=""), \
                mock.patch.object(self.poll.subprocess, "run", return_value=completed) as run:
            self.assertEqual(self.poll.query_host_over_ssh(config)[21551]["hashrate"], 1)
        self.assertNotIn("X-API-Key", run.call_args.kwargs["input"])

    def test_query_miner_falls_back_to_unauthenticated(self):
        seen = []

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *_exc):
                return False

            def read(self):
                return b'{"gpus": []}'

        def fake_urlopen(request, timeout=3):
            seen.append({k.lower(): v for k, v in dict(request.header_items()).items()})
            return Response()

        with mock.patch.object(self.poll, "_k8s_miner_api_key", return_value=""), \
                mock.patch.object(self.poll.urllib.request, "urlopen", side_effect=fake_urlopen):
            self.assertEqual(self.poll.query_miner("127.0.0.1", 21551), {"gpus": []})
        self.assertEqual(len(seen), 1)
        self.assertNotIn("x-api-key", seen[0])


if __name__ == "__main__":
    unittest.main()
