"""Check the existing Minikube NGINX workload without changing cluster state."""

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path


class CheckError(Exception):
    """A failed read or an unmet readiness condition."""


def require(condition, message):
    if not condition:
        raise CheckError(message)


def read(flags, resource, *filters):
    cmd = ["kubectl", *flags, "get", resource, *filters, "-o", "json"]
    try:
        result = subprocess.run(cmd, capture_output=True, check=True, timeout=15)
        return json.loads(result.stdout)
    except FileNotFoundError:
        raise CheckError("kubectl was not found on PATH") from None
    except OSError:
        raise CheckError("Unable to start kubectl") from None
    except subprocess.TimeoutExpired:
        raise CheckError(f"Timed out reading {resource}") from None
    except subprocess.CalledProcessError as exc:
        raise CheckError(f"Cannot read {resource} (kubectl exit {exc.returncode})") from None
    except ValueError:
        raise CheckError(f"Invalid JSON for {resource}") from None


def check(flags):
    deployment = read(flags, "deployment/nginx-deployment")
    status = deployment.get("status", {})
    spec = deployment["spec"]
    desired = spec["replicas"]
    require(type(desired) is int and desired > 0, "Deployment has no desired replicas")
    require(status.get("observedGeneration") == deployment["metadata"]["generation"],
            "Deployment controller has not observed the latest change")
    for key in ("replicas", "updatedReplicas", "readyReplicas", "availableReplicas"):
        require(status.get(key) == desired, f"Deployment {key} has not reached {desired}")

    template = spec["template"]
    nginx = [c for c in template["spec"]["containers"] if c["name"] == "nginx"]
    require(len(nginx) == 1, "Expected the nginx container")
    ports = {p["containerPort"] for p in nginx[0].get("ports", [])}

    service = read(flags, "service/nginx-service")
    svc = service["spec"]
    require(svc["type"] == "NodePort", "Expected a NodePort service")
    selector = svc.get("selector", {})
    labels = template["metadata"]["labels"]
    require(selector.get("app") == "nginx-deployment" and
            all(labels.get(k) == v for k, v in selector.items()),
            "Service selector does not match the NGINX pod template")
    require(len(svc["ports"]) == 1, "Expected one service port")
    port = svc["ports"][0]
    target = port["targetPort"]
    require(port.get("protocol", "TCP") == "TCP" and target in ports and
            0 < port["nodePort"] <= 65535 and 0 < port["port"] <= 65535,
            "Check the service port, NodePort and NGINX target port")

    slices = read(flags, "endpointslices.discovery.k8s.io",
                  "-l", "kubernetes.io/service-name=nginx-service")
    for group in slices["items"]:
        if not any(p.get("port") == target and p.get("protocol", "TCP") == "TCP"
                   for p in group.get("ports") or []):
            continue
        for endpoint in group["endpoints"]:
            conditions = endpoint.get("conditions", {})
            # publishNotReadyAddresses can force ready=true on a non-serving Pod.
            if (endpoint.get("addresses") and conditions.get("ready") is True
                    and conditions.get("serving") is not False
                    and not conditions.get("terminating")):
                return f"{desired} ready replica(s), NodePort {port['nodePort']} -> TCP {target}"
    raise CheckError("No ready, non-terminating endpoint on the NGINX target port")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--context", required=True, choices=["minikube"])
    parser.add_argument("--kubeconfig", required=True, type=Path,
                        help="Trusted local lab kubeconfig file")
    parser.add_argument("--namespace", default="nginx")
    args = parser.parse_args(argv)
    if not args.kubeconfig.is_file():
        parser.error("Supply a trusted local kubeconfig file")
    if not re.fullmatch(r"[a-z0-9](?:[-a-z0-9]{0,61}[a-z0-9])?", args.namespace):
        parser.error("Invalid namespace")
    flags = [f"--kubeconfig={args.kubeconfig}", f"--context={args.context}",
             f"--namespace={args.namespace}", "--request-timeout=5s"]
    try:
        summary = check(flags)
    except CheckError as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 1
    except (KeyError, TypeError, AttributeError):
        print("FAIL: Unexpected Kubernetes response structure", file=sys.stderr)
        return 1
    print(f"PASS: {args.context}/{args.namespace} - {summary}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
