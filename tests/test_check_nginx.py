"""Offline contract tests. Every process invocation is intercepted."""

import io
import json
import subprocess
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from scripts import check_nginx


class CheckNginx(unittest.TestCase):
    def setUp(self):
        # This existing file is only a path placeholder for the mocked subprocess.
        self.args = ["--kubeconfig", __file__, "--context", "minikube"]
        self.deployment = {
            "metadata": {"generation": 3},
            "spec": {"replicas": 2, "template": {
                "metadata": {"labels": {"app": "nginx-deployment"}},
                "spec": {"containers": [{"name": "nginx", "ports": [{"containerPort": 80}]}]},
            }},
            "status": {"observedGeneration": 3, "replicas": 2, "updatedReplicas": 2,
                       "readyReplicas": 2, "availableReplicas": 2},
        }
        self.service = {"spec": {
            "type": "NodePort", "selector": {"app": "nginx-deployment"},
            "ports": [{"port": 8080, "targetPort": 80, "nodePort": 31211}],
        }}
        self.endpoint = {"addresses": ["192.0.2.5"], "conditions": {"ready": True}}
        self.group = {"ports": [{"port": 80, "protocol": "TCP"}], "endpoints": [self.endpoint]}
        self.slices = {"items": [self.group]}

    def invoke(self, args=None, error=None, expected=1):
        data = (self.deployment, self.service, self.slices)
        replies = [subprocess.CompletedProcess([], 0, json.dumps(obj)) for obj in data]
        stream = io.StringIO()
        with patch.object(subprocess, "run", side_effect=error or replies) as run:
            with redirect_stderr(stream), redirect_stdout(stream):
                try:
                    code = check_nginx.main(self.args if args is None else args)
                except SystemExit as exc:
                    code = exc.code
        self.assertEqual(code, expected, stream.getvalue())
        if expected == 2:
            run.assert_not_called()
        return run, stream.getvalue()

    def test_only_scoped_gets(self):
        self.slices["items"].insert(0, {"ports": None, "endpoints": []})
        run, output = self.invoke(self.args + ["--namespace", "nginx-lab"], expected=0)
        self.assertIn("minikube/nginx-lab", output)
        self.assertIn("31211 -> TCP 80", output)
        prefix = ["kubectl", f"--kubeconfig={Path(__file__)}", "--context=minikube",
                  "--namespace=nginx-lab", "--request-timeout=5s", "get"]
        reads = [["deployment/nginx-deployment"], ["service/nginx-service"],
                 ["endpointslices.discovery.k8s.io", "-l", "kubernetes.io/service-name=nginx-service"]]
        self.assertEqual([c.args[0] for c in run.call_args_list],
                         [prefix + res + ["-o", "json"] for res in reads])
        for call in run.call_args_list:
            self.assertEqual(call.kwargs, {"timeout": 15, "check": True, "capture_output": True})

    def test_invalid_scope_never_calls_kubectl(self):
        for args in (self.args[:2], self.args[2:], self.args[:-1] + ["prod"],
                     self.args + ["--namespace", "bad/name"],
                     self.args + ["--kubeconfig", str(Path(__file__).parent)]):
            with self.subTest(args=args):
                self.invoke(args, expected=2)

    def test_default_namespace_and_custom_port(self):
        self.service["spec"]["ports"][0]["nodePort"] = 31212
        _, output = self.invoke(expected=0)
        self.assertIn("minikube/nginx ", output)
        self.assertIn("31212", output)

    def test_rollout_must_be_complete(self):
        for key in self.deployment["status"]:
            with self.subTest(key=key), patch.dict(self.deployment["status"], {key: 1}):
                run, _ = self.invoke()
                self.assertEqual(run.call_count, 1)

    def test_zero_replicas(self):
        self.deployment["spec"]["replicas"] = 0
        self.assertIn("no desired replicas", self.invoke()[1])

    def test_service_mismatch(self):
        for change in ({"selector": {"app": "wrong"}}, {"type": "ClusterIP"},
                       {"ports": [{"targetPort": 9999, "nodePort": 31211}]}):
            with self.subTest(change=change), patch.dict(self.service["spec"], change):
                self.assertEqual(self.invoke()[0].call_count, 2)

    def test_no_suitable_backend(self):
        for change in ({"endpoints": []}, {"ports": [{"port": 81}]},
                       {"ports": [{"port": 80, "protocol": "UDP"}]}):
            with self.subTest(change=change), patch.dict(self.group, change):
                self.assertIn("No ready", self.invoke()[1])

    def test_unready_or_terminating_backend(self):
        for state in ({}, {"ready": False}, {"ready": True, "terminating": True}):
            with self.subTest(state=state), patch.dict(self.endpoint, {"conditions": state}):
                self.assertIn("No ready", self.invoke()[1])

    def test_published_but_not_serving(self):
        self.service["spec"]["publishNotReadyAddresses"] = True
        self.endpoint["conditions"] = {"ready": True, "serving": False, "terminating": False}
        run, output = self.invoke()
        self.assertEqual(run.call_count, 3)
        self.assertIn("No ready", output)

    def test_mixed_backends_in_either_order(self):
        self.service["spec"]["publishNotReadyAddresses"] = True
        unavailable = dict(self.endpoint, conditions={"ready": True, "serving": False})
        available = {"addresses": ["192.0.2.6"], "conditions": {"ready": True, "serving": True}}
        for order in ([unavailable, available], [available, unavailable]):
            with self.subTest(first=order[0]["addresses"]):
                self.group["endpoints"] = order
                self.assertEqual(self.invoke(expected=0)[0].call_count, 3)

    def test_serving_does_not_replace_readiness_or_termination_checks(self):
        for state, expected in (({"ready": True}, 0),
                                ({"ready": True, "serving": None}, 0),
                                ({"ready": False, "serving": True}, 1),
                                ({"serving": True}, 1),
                                ({"ready": True, "serving": True, "terminating": True}, 1)):
            with self.subTest(state=state):
                self.endpoint["conditions"] = state
                self.assertEqual(self.invoke(expected=expected)[0].call_count, 3)

    def test_read_failure_never_prints_raw_response(self):
        for error in (FileNotFoundError(), subprocess.TimeoutExpired("kubectl", 15),
                      subprocess.CalledProcessError(1, "kubectl", stderr="private-data"),
                      [subprocess.CompletedProcess([], 0, "private-data")]):
            with self.subTest(error=error):
                run, output = self.invoke(error=error)
                self.assertEqual(run.call_count, 1)
                self.assertNotIn("private-data", output)

    def test_nondefault_target_port(self):
        self.deployment["spec"]["template"]["spec"]["containers"][0]["ports"][0]["containerPort"] = 8081
        self.service["spec"]["ports"][0]["targetPort"] = 8081
        self.group["ports"][0]["port"] = 8081
        self.assertIn("TCP 8081", self.invoke(expected=0)[1])

    def test_empty_slices(self):
        self.slices["items"] = []
        self.assertIn("No ready", self.invoke()[1])

    def test_unexpected_schema(self):
        self.service.clear()
        self.assertIn("response structure", self.invoke()[1])
