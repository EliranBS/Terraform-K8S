# Terraform-K8S

This project provisions a basic Kubernetes setup on Minikube using Terraform and deploys a simple NGINX application exposed via a NodePort service.

## What the project does

- Connects to a Kubernetes cluster (default: `minikube`).
- Creates a dedicated namespace for the application.
- Creates an NGINX deployment.
- Creates a NodePort service to expose the application externally.
- Provides a helper script to run Minikube + Terraform + a connectivity check.

## File structure

- `provider.tf` – Kubernetes provider configuration and cluster connection settings.
- `variables.tf` – Configuration variables (image, namespace, replicas, ports, context, host, kubeconfig).
- `namespace.tf` – Namespace resource definition.
- `deployment.tf` – NGINX deployment resource definition.
- `service.tf` – NodePort service resource definition.
- `outputs.tf` – Useful outputs (namespace, service name, NodePort, sample URL).
- `tf-script.sh` – Local helper script for end-to-end setup.

## Requirements

- Terraform (recent version)
- Minikube
- kubectl
- (Optional) ngrok

## Check an existing deployment without provisioning

Run the offline tests from the repository root with Python 3.10+ and the
standard library. They mock every kubectl call and need no cluster or credentials.

```bash
python3 -B -m unittest discover -s tests -v
```

For a live readiness check, first verify that a trusted, dedicated kubeconfig
maps the context named `minikube` to your isolated local lab. A context name by
itself cannot prove where it points. The script requires the file and context
explicitly. Use a kubectl client with permission to read the Deployment and
Service and list EndpointSlices in the intended namespace.

```bash
python3 scripts/check_nginx.py --context minikube \
  --kubeconfig "$HOME/.kube/minikube-lab.yaml" --namespace nginx
```

Replace the sample file path with your lab config and match `--namespace` to
`namespace_name` (default `nginx`). The check makes three scoped reads.

### Read the result

With the [default settings](variables.tf), a healthy snapshot prints

```text
PASS: minikube/nginx - 1 ready replica(s), NodePort 31211 -> TCP 80
```

`PASS` means the Deployment has observed the latest generation and reached
its desired replica counts, the [Service](service.tf) selector matches the
pod template, and at least one ready, non-terminating endpoint advertises
the target port. The check skips endpoints with `serving: false` even if
`ready: true`. A Service with `publishNotReadyAddresses: true` can publish
unready Pods that way. If `serving` is absent or null, the check still
requires explicit `ready: true` and excludes terminating endpoints.
See [EndpointSlice conditions](https://kubernetes.io/docs/concepts/services-networking/endpoint-slices/#conditions).

| Default port | Where it is used |
| --- | --- |
| `31211` | A client connects to this NodePort on a reachable node IP. |
| `8080` | An in-cluster client connects to the Service on this port. |
| `80` | Both routes target this port on the selected NGINX pods. |

The summary uses the live NodePort and target port, so overrides may change
the numbers. It does not compare Terraform state. Test HTTP separately
from the intended client network.

Exit code 0 means the snapshot passed, 1 indicates a failed check or read, and
2 indicates invalid arguments. Allow up to 15 seconds per kubectl command.
If a rollout is still in progress, wait for it to finish and repeat the check.

**Keep the existing setup helper separate.** `tf-script.sh` binds a proxy on
all interfaces, accepts any host, automatically applies Terraform changes and
can open an ngrok tunnel. None of those actions is needed for this check.

## Check the Terraform connection before planning

The provider in `provider.tf` defaults to `http://localhost:34343` through
`var.kube_host`. The setup helper stops its own proxy when the script exits.
A successful readiness check uses a separate kubectl connection and does
not establish that Terraform can still reach the intended cluster.

Before a later plan or cleanup, confirm the original working directory,
state, workspace, variable values and cluster. If you used the default
proxy endpoint, verify the trusted Minikube context and restore a local
connection to the same lab. Stop if the target or state is uncertain.
Rerunning `tf-script.sh` also applies changes.

## Quick start

```bash
terraform init
terraform plan
terraform apply -auto-approve
```

After apply, test the service:

```bash
curl "$(minikube ip):$(terraform output -raw nginx_node_port)"
```

## Example customization via variables

```bash
terraform apply -auto-approve \
  -var='image=nginx:1.27' \
  -var='replicas=2' \
  -var='service_node_port=31212' \
  -var='service_port=8081'
```

In this example, the client connects to port `31212` on the Minikube IP.
Port `8081` is the Service port inside the cluster. The `nginx_node_port`
output reads `var.service_node_port`, so it reports the configured value
from Terraform state. Use the readiness check to inspect the live Service.

## Notes

- The default `kube_host` assumes a local proxy setup and may need adjustment in other environments.
- Exposing `kubectl proxy` on `0.0.0.0` is intended for local testing only.
