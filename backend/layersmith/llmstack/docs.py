"""README of an LLM Inference Stack: in the stack directory, the air-gap bundle and on the build page."""

from __future__ import annotations

from layersmith.llmstack import catalog, render


def _observe() -> int:
    from layersmith.airgap import policy as airgap_policy

    return airgap_policy.current().observe_seconds


def markdown(recipe: dict, image: str) -> str:
    models = "\n".join(
        f"| `{m['alias']}` | {', '.join(catalog.ROLES[r]['label'] for r in m['roles'])} | "
        f"{m['repo_id'] or m['local_path']} | {', '.join(str(g) for g in m['gpus'])} | {m['gpu_memory_gib']} GiB "
        f"({m['fraction']:.3f}) | {m['max_model_len']} | {'yes' if m['autostart'] else 'on demand'} |"
        for m in recipe["models"])
    routes = "\n".join(f"| {r['route']} | {r['priority']} | {catalog.ROLES[r['role']]['label']} | "
                       f"{' → '.join(r['models']) or '(skipped)'} |" for r in recipe["routes"])
    images = "\n".join(f"| {i['label']} | `{render.image_ref_of(i)}` | `{i['digest'][:19]}…` | {i['licence']} |"
                       for i in recipe["images"])
    gpus = "\n".join(f"| {g['index']} | {g['memory_gib']} GiB | {', '.join(g['configured']) or '-'} | "
                     f"{', '.join(g['autostart']) or '-'} | {g['autostart_gib']} GiB ({int(g['autostart_fraction'] * 100)}%) |"
                     for g in recipe["plan"]["per_gpu"])
    warnings = "\n".join(f"- {w}" for w in recipe["warnings"]) or "- none"
    admin = ("Router API `127.0.0.1:8080`, Prometheus `127.0.0.1:9090` and Grafana `127.0.0.1:3001` are "
             "published on the host for administrators (SSH tunnel: `ssh -L 3001:127.0.0.1:3001 <server>`)."
             if recipe["admin_ports"] else
             "Only Open WebUI is published. Router API, Prometheus and Grafana stay on the internal network; "
             "rebuild with *admin ports* to publish them on 127.0.0.1.")
    return f"""# {catalog.PROFILE['name']}: {recipe['name']}

{catalog.PROFILE['description']}

Built by LayerSmith (profile {recipe['profile']} v{recipe['profile_version']}, {recipe['runtime_label']}).
vLLM image: `{image}`. Versions verified {recipe['verified']}.

## How a request travels

```text
 browser ──> Open WebUI :{recipe['webui_port']} ──> envoy:8899 (OpenAI API) ──ExtProc──> router:50051
                                          │            vLLM Semantic Router v0.4.0 picks the model:
                                          │            domain classifier, example similarity, complexity,
                                          │            keywords, context length -> decision -> model
                                          └──> vllm-<alias>:8000   (the chosen model, streaming back)
 llmstack-sync ── /health of every model ──> writes the router configuration with ready models only
```

* Open WebUI shows **`{recipe['policy']['auto_model']}`** (automatic selection, the default) and every model
  by its alias for direct use. **Multi-model chat**: pick several models at the top of a chat (the `+` next to
  the model name) to compare answers side by side.
* A model that is stopped or still loading is not in the router's configuration: it is neither chosen
  automatically nor selectable directly. Each route falls back to the next ready model in its list; with no
  model ready, the answer says so at once.
* All APIs are on an internal container network with no route out. {admin}
* Prompts are not logged: vLLM runs without request logging, Envoy logs method, path, status, model and time only.

## Models

| Alias | Roles | Model | GPUs | Budget (share) | Context | Starts |
|---|---|---|---|---|---|---|
{models}

{recipe['plan']['summary']}

| GPU | Memory | Configured | Starts automatically | Reserved at start |
|---|---|---|---|---|
{gpus}

The budgets are estimates from each model's published facts (weights + {catalog.OVERHEAD_GIB} GiB overhead +
KV cache); the real numbers are in each model's log when it starts (`llmstack logs vllm-<alias>`).

## Routing

| Route | Priority | Role | Models now (in fallback order) |
|---|---|---|---|
{routes}

Edit `routing-policy.yaml` (examples in Norwegian and English, domains, keywords, priorities, fallback),
then `llmstack apply`. `llmstack route "your question"` shows the decision, the model and the matched
signals; `llmstack test-routing` runs the test questions in `tests/routing-suite.json`.

## Images

| Component | Image (loaded under this tag) | Digest | Licence |
|---|---|---|---|
| vLLM (built by LayerSmith) | `{image}` | see images.tsv | Apache-2.0 |
{images}

## Start, stop, check

```bash
sudo bash setup.sh            # from the kit: load images, install models, install and start
llmstack status               # containers, ready models, where each route goes
llmstack health               # router, Envoy, models, Open WebUI -> router
llmstack test                 # /v1/models + /v1/chat/completions per model and through the router
llmstack model switch general coding   # small GPU: stop one model, start another
llmstack down / llmstack up
```

First login: open `http://<server>:{recipe['webui_port']}` and sign in with the admin account setup.sh generated
(`secrets/webui.env`); change its password. Sign-ups are off until the admin enables them (new users then
wait for approval). Optional: Admin Panel → Settings →
Models → `{recipe['policy']['auto_model']}` → name it "Auto – Intelligent Model Selection".

Podman: the units in `quadlet/` are installed by `llmstack install` and start after a reboot (rootless:
`loginctl enable-linger <user>`). Docker: containers that were running come back after a reboot.

## Air gap: internal allowed, internet denied

Every component runs offline (no telemetry, update checks or downloads; `airgap/components.json` lists the
settings and what remains external). On top of that, setup.sh loads a host firewall before the stack starts:
the containers may reach the internal networks in `.env` (AIRGAP_INTERNAL_CIDRS, AIRGAP_DNS_SERVERS) and
nothing else, IPv4 and IPv6; Open WebUI stays open to the internal clients (AIRGAP_CLIENT_CIDRS, empty =
every internal network). Left empty, the networks are proposed from RFC 1918, ULA, this server's own subnets
and its resolvers, and written to `.env`. A systemd unit loads the firewall again at boot.

```bash
sudo bash setup.sh                      # ... and the firewall (sudo bash setup.sh --no-firewall skips it)
sudo llmstack firewall apply            # after editing AIRGAP_* in .env
sudo llmstack firewall status           # is it loaded; blocked-traffic counters
sudo llmstack airgap-validate           # Air-Gap Validation: internal tests, external tests per container,
                                        # then {_observe()}s of observed traffic; report in airgap/reports/
bash bin/airgap-validate client http://<server>:{recipe['webui_port']}/ > client.json   # on a workstation, then --client-report
```

The result is PASS, PASS_WITH_WARNINGS, FAIL or INCOMPLETE; a test that did not run is never a pass.
`k8s/networkpolicy.yaml` is the same model for a Kubernetes/OpenShift namespace. See LayerSmith's
docs/airgap.md.

## Warnings at build time

{warnings}

## Host memory for the router

The router runs its classifiers on CPU: about 3 GB of RAM in steady state, more for a minute while it
reloads after a model starts or stops (the previous configuration stays in effect meanwhile). Keep at least
8 GB of RAM free for it.

## What was tested where

LayerSmith tested the image on the build server without a GPU (stack self-test: `vllm serve` arguments
accepted by this vLLM, router configuration, programs). Router, Envoy and Open WebUI were tested together
against mock model servers on CPU when this LayerSmith version was released. The models themselves can only
be tested on the GPU server: `llmstack test` does that.
"""
