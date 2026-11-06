# Model access with API keys: llm-d and MaaS without OpenShift

This guide runs [llm-d](https://github.com/llm-d) and Open Data Hub
[Models-as-a-Service](https://github.com/opendatahub-io/models-as-a-service)
(MaaS) on plain Kubernetes, with no OpenShift and no web GUI. An administrator
decides who gets which model with YAML, and issues and blocks API keys from the
terminal.

It is a test of the access model, on CPU, with simulated model servers. Nothing
here is production ready: see [What is not proven](#what-is-not-proven).

**The AI POC stack itself does not use any of this.** That stack is plain Podman
containers on an air-gapped host ([llm-stack.md](llm-stack.md)). MaaS is a
separate test, which needs a test host with internet access. Do not run it on a
host where the stack's firewall is loaded: that firewall blocks the downloads.

## Why Kubernetes

MaaS cannot run as standalone containers. `MaaSModelRef`, `MaaSAuthPolicy` and
`MaaSSubscription` are Kubernetes custom resources, `maas-controller` turns them
into gateway policies, and callers are identified through Kubernetes
`TokenReview`. So this guide keeps Kubernetes as small as it gets: one Podman
container, made with [kind](https://kind.sigs.k8s.io/), removed with one command.

## The example

Two models and one test user who holds two keys. The subscription chosen when a
key is issued decides what that key reaches.

| API key | Subscription | Token limit | Model A | Model B |
|---|---|---|---|---|
| Basis key | `basis` | 100 per minute | Allowed | Refused |
| Utvidet key | `utvidet` | 5000 per minute | Allowed | Allowed |

## Versions

| Component | Version | Note |
|---|---|---|
| MaaS `maas-api` | v0.2.1 | published image |
| MaaS `maas-controller` | v0.2.1 | **built from the tag**: upstream publishes no image with this tag |
| `payload-processing` | `odh-stable` | **floating**: upstream publishes no v0.2.1 image, and the run used the build of 2026-11-05 |
| KServe `LLMInferenceService` | v0.21.0 | public charts, starts llm-d's scheduler |
| llm-d endpoint picker | v0.10.0 | chosen by KServe |
| llm-d inference simulator | v1.1.0 | stands in for vLLM |
| Kuadrant (Authorino, Limitador) | v1.5.4 | v1.4.7 was tried too, see [Known problems](#known-problems) |
| Istio | 1.30.7 | the gateway |
| Gateway API / Inference Extension | v1.6.3 / v1.5.0 | |
| cert-manager | v1.20.5 | stands in for OpenShift's service-ca |
| PostgreSQL | 16.13 | the key store, no persistent volume |
| Kubernetes (kind) | v1.35.8 (kind v0.33.0) | in rootful Podman 5.8 |

All are pinned in [`versions.env`](../backend/layersmith/llmstack/assets/maas-poc/versions.env).
MaaS v0.2.1's documentation lists only OpenShift, and says other Kubernetes
flavours are "being validated", so **this combination is our own, not one
upstream supports**.

## What each dependency needs without OpenShift

| MaaS expects | On OpenShift | Here |
|---|---|---|
| Gateway | OpenShift's gateway controller, namespace `openshift-ingress` | upstream Istio, namespace `maas-gateway` |
| Who is calling | OpenShift login tokens | `TokenReview` on ServiceAccount tokens, the same code path |
| Groups | OpenShift groups | ServiceAccount groups, such as `system:serviceaccounts:maas-poc-users` |
| Administrator | whoever may create `MaaSAuthPolicy` | the same, with a Role |
| Serving certificate for `maas-api` | service-ca | a cert-manager `Certificate` with the same secret name |
| CA in `openshift-service-ca.crt` | injected | a ConfigMap with that name, written by `install-maas.sh` |
| `PodMonitor` definition | Prometheus Operator | only the CRD, with no Prometheus |
| Database | RHEL PostgreSQL image, which needs a login | `docker.io/library/postgres` |
| Images from `registry.redhat.io` | a pull secret | public equivalents in `parameters.yaml` |

Nothing stopped the setup, but these will stop you if you build your own:

| What goes wrong | Why | What this POC does |
|---|---|---|
| Controller exits with code 1 and logs nothing | no `monitoring-namespace` key: the argument stays literal and fails validation before the logger is set up | sets the key, empty |
| `maas-api` exits: "gateway service not found" | it requires a gateway service with port 443 | HTTPS listener with a certificate |
| Upstream's xks overlay does not apply | it leaves `namespace: system` for its Helm chart | sets the namespace with kustomize |
| Gateway cannot reach `maas-api` or `payload-processing` | MaaS's NetworkPolicies name `openshift-ingress` | adds two NetworkPolicies |
| Every model call gets HTTP 500 | llm-d's endpoint picker serves TLS and Istio connects in clear text | a `DestinationRule` per model |
| `Gateway` never becomes Programmed | it waits for a load balancer | `ClusterIP`, reached with port-forward |
| One node is out of CPU | Istio and each scheduler ask for far more than a simulator needs | lower requests |

**Not for production:** the gateway does not verify the certificate of llm-d's
scheduler, because KServe generates a self-signed one
(`11-llm-d-scheduler-tls.yaml`). Upstream's `payload-processing` rules do the same.

Also on this path, and not tested: Keycloak or another OIDC provider
(`AITenant.spec.oidc`), Authorino's TLS listener (the tenant reports it as a
warning, and traffic to Authorino is in clear text), observability and usage
dashboards.

## Before you start

- A test VM with **4 CPUs, 8 GB memory and 25 GB free disk** (11 GB was used),
  internet access and root. Tested on AlmaLinux 10 with firewalld running.
- Podman 5, plus `curl`, `git`, `jq`, `tar`.
- On the path: `kind`, `kubectl`, `helm` and `kustomize`.
- No GPU, and no Red Hat login.

What LayerSmith delivers: the scripts and YAML in
[`maas-poc/`](../backend/layersmith/llmstack/assets/maas-poc), also found in
every AI POC kit. What the scripts install in the cluster: the table above.

You fill in nothing to follow this guide. Tokens come from `kubectl`, the database
password is random and stays in a Kubernetes Secret, and a key is printed once. To
adapt it, these are the values to change: model names and images in
`manifests/poc/10-models.yaml`, the group in `30-` and `40-`, and limits in `40-`.

## Step by step

All commands run as root, from the `maas-poc` folder.

### 1. Kubernetes and what MaaS needs (5 minutes)

```bash
./install-deps.sh
```

Success: it ends with `Dependencies are in place`, and these all show `Running`:

```bash
kubectl get pods -n kuadrant-system
kubectl get pods -n istio-system
kubectl get pods -n kserve
```

### 2. MaaS (3 minutes; 10 or more on the first build)

```bash
./install-maas.sh
```

Success: `maas-api` is rolled out and the tenant is ready:

```bash
kubectl get maastenantconfig -n models-as-a-service   # default-tenant  True
```

### 3. Models, access and subscriptions

Apply them in order, because each file builds on the one before it:

```bash
for file in manifests/poc/*.yaml; do kubectl apply -f "$file"; done
kubectl wait --for=condition=Ready llminferenceservice --all -n llm --timeout=300s
```

Success:

```bash
kubectl get maasmodelref -n llm                       # model-a, model-b  Ready
kubectl get maassubscription -n models-as-a-service   # basis, utvidet    Active
kubectl get maasauthpolicy -n models-as-a-service     # poc-users-access  Active
```

| File | What it does |
|---|---|
| `00-namespaces-and-users.yaml` | the test user and the administrator |
| `10-models.yaml` | the two models, with llm-d's scheduler |
| `11-llm-d-scheduler-tls.yaml` | TLS from the gateway to the scheduler |
| `20-maas-model-refs.yaml` | registers the models (`MaaSModelRef`) |
| `30-maas-auth-policy.yaml` | which groups may use them at all (`MaaSAuthPolicy`) |
| `40-maas-subscriptions.yaml` | which models and token limits each subscription gives (`MaaSSubscription`) |
| `50-only-the-gateway-reaches-the-models.yaml` | closes the way around the gateway |

### 4. Issue one key per subscription

Open the gateway in one terminal, and leave it running:

```bash
./keys.sh forward
```

In another terminal:

```bash
./keys.sh issue my-basis basis
./keys.sh issue my-utvidet utvidet
```

Success: each prints JSON with `"subscription"` and a `sk-oai-...` key. The key is
shown only this once. What happens underneath, with a login token from the test
user:

```bash
TOKEN=$(kubectl create token poc-user -n maas-poc-users --duration=15m \
  --audience=https://kubernetes.default.svc)
curl --cacert /run/maas-poc/ca.crt -X POST https://localhost:18443/maas-api/v1/api-keys \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"name":"my-basis","subscription":"basis","expiresIn":"24h"}'
```

### 5. Call the models

Read the key without leaving it in your shell history:

```bash
read -rs KEY     # paste the Basis key, then Enter
curl --cacert /run/maas-poc/ca.crt https://localhost:18443/v1/models \
  -H "Authorization: Bearer $KEY"
curl --cacert /run/maas-poc/ca.crt https://localhost:18443/llm/model-b/v1/chat/completions \
  -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' \
  -d '{"model":"model-b","messages":[{"role":"user","content":"Hello"}],"max_tokens":5}'
```

Success: the list shows only `model-a`, and the call answers
`subscription basis does not include model llm/model-b` with HTTP 403. If the list
call answers with an error, try again: see [Known problems](#known-problems).

### 6. Change which models a subscription gives

**The place is `spec.modelRefs` in `MaaSSubscription`**, in
`manifests/poc/40-maas-subscriptions.yaml`. To give Basis model B, add this under
`modelRefs` of `basis`:

```yaml
    - name: model-b
      namespace: llm
      tokenRateLimits:
        - {limit: 100, window: 1m}
```

```bash
kubectl apply -f manifests/poc/40-maas-subscriptions.yaml
```

Success: the same Basis key now gets HTTP 200 from model B. No new key is needed,
because a key is bound to the subscription's name, not to a list of models.

The model must also be listed in the `MaaSAuthPolicy`. Without that, callers get
403 even with a subscription. Here both models already are.

**Note:** right after a change, callers of that model can get a 403 saying
`subscription rate limiting policies are not ready`, including other subscriptions'
users. It lasted about 2 to 5 seconds here. Make such changes when a short refusal
is acceptable.

### 7. Find and block one key

```bash
./keys.sh list                # ID, name, subscription, status, user
./keys.sh find my-basis       # the ID of the active key with this name
./keys.sh revoke <ID>
```

This runs as the administrator. Success: `revoke` answers `"status":"revoked"`, and
the Basis key gets 403 while the Utvidet key still works. The test measured this
at under 5 seconds. Upstream says Authorino may cache briefly, so allow up to the
60-second cache time before relying on it.

### 8. Run the full test

```bash
./test.sh
```

Stop `keys.sh forward` first, since the test opens the gateway itself. It takes
about five minutes, issues its own keys and restores the subscription it changes.

### 9. Clean up

```bash
./cleanup.sh keys   # block all of the test user's active keys
./cleanup.sh poc    # remove the models, access rules and subscriptions
./cleanup.sh all    # delete the cluster container and everything in it
```

Success: `podman ps -a` no longer lists `maas-poc-control-plane`. `kind`, `kubectl`,
`helm` and `kustomize` stay on the host, and the `fs.inotify` limits return at reboot.

## Test results

From a clean install on a test VM with 4 CPUs and 8 GB, on 2026-11-06: **29 passed, 0
failed**. Calls went through the real gateway, Authorino, Limitador, llm-d's
scheduler and the simulator.

| Test | Basis key | Utvidet key |
|---|---|---|
| Models listed | `model-a` | `model-a`, `model-b` |
| Call to model A | 200 | 200 |
| Call to model B, address known | **403** | 200 |
| Over the token limit | **429** after 5 calls, 200 again a minute later | still 200 |
| After the Basis key is blocked | **403** | 200 on both models |

| Other tests | Result |
|---|---|
| No key | 401 |
| A made-up key | 403 |
| Issuing with a subscription that does not exist | refused, `invalid_subscription` |
| Basis shown model B, in 100 lists | 0 times |
| Utvidet to model A, 100 calls | 100 answered 200 |
| Model B added to Basis, same key | 200 at once; 403 again after the change was undone |
| A pod with no key, straight at model B's server, **without** the NetworkPolicy | **reached it, skipping MaaS entirely** |
| The same **with** the NetworkPolicy, also from the models' own namespace | blocked, and the gateway still works |

The last two rows matter: **MaaS alone does not protect the model server.** Any pod
in the cluster can reach it until `50-only-the-gateway-reaches-the-models.yaml` is
applied. The policy lets only the gateway's pods and llm-d's scheduler through.

## Known problems

**`/v1/models` often fails, with a valid key.** In the final run it gave the full
list in 61 of 100 calls with the Utvidet key, and 53 of 100 with the Basis key. The
rest answered with an empty list, `AUTH_FAILURE` (HTTP 500) or `API key has no
subscription bound` (HTTP 403).

- `maas-api` gets the request without some of its `X-MaaS-*` headers.
- The same happens with Kuadrant v1.4.7 and v1.5.4, and with the cache time at 1
  second. `payload-processing` is not involved: it receives no such calls.
- **The cause is not found.** It may come from this combination of versions.
- It never gave wrong access, and model calls were not affected. `test.sh` and step
  5 repeat the list call until one succeeds, so a PASS on a list does not mean the
  endpoint is steady; the test prints the real rate as `INFO`.

**Token limits are checked after the answer.** A call that starts under the limit
can pass it, so the limit can be exceeded by one answer.

## What is not proven

- **A real model.** The simulator answers with random text. Nothing here has run
  vLLM, a GPU or real load.
- **A real cluster.** One node in a container: no load balancer, no failover, and
  kindnet enforces the NetworkPolicy, not your cluster's network plugin.
- **OIDC and human users.** Only ServiceAccount tokens were used.
- **Support.** Upstream does not list this combination, and one image floats.
- **Lasting data.** PostgreSQL has no persistent volume: keys vanish with its pod.
- **The expired-key cleanup job**, which never ran during the test.
- **An air-gapped install.** Every image comes from the internet.

### To verify on a GPU cluster

1. Replace the simulator in `10-models.yaml`: a vLLM image, a real `uri`, a
   `nvidia.com/gpu` limit, and remove the small scheduler limits.
2. Check that the token counts match real usage and that streaming is counted.
3. Rerun `test.sh`, with a NetworkPolicy check under your own network plugin.
4. Expose the gateway properly, with a real certificate and a load balancer.
5. Check `/v1/models` again, with the same version of `payload-processing`.
6. Try OIDC for human users.
