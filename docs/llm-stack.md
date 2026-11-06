# AI POC

(The commands and files keep the name `llmstack`.)

A self-hosted chat stack for NVIDIA GPU servers, built in LayerSmith and run
with Podman or Docker on an air-gapped host:

- **Open WebUI** (v0.12.5): chat, history, model choice and multi-model
  comparison;
- **vLLM Semantic Router** (v0.4.0, with Envoy v1.35.3 as its data plane):
  picks the model for each request;
- **one vLLM container per model**, from the AI/ML template's verified
  `vllm/vllm-openai:v0.32.0` image (CUDA 13.0.2), with an entrypoint that
  starts the chosen model;
- optional **Prometheus**, **Grafana** and the **NVIDIA DCGM exporter**.

**Dashboard → Quick build → AI POC**, or **Create image →
AI POC** (also linked from AI / ML / GPU). The result is an
ordinary LayerSmith build of the vLLM image, with the same versions, log,
export and scanning, plus the **Air-gap package** at the top of the build page.

## The wizard

1. **Hardware and runtime.** *Lightweight* (one smaller GPU, e.g. 16 GB) or
   *H200 / multi-model* (H200 NVL, 140.4 GiB as nvidia-smi reports it); the
   number of GPUs and memory per GPU; Podman (Quadlet) or Docker (Compose).
2. **Models.** Any number, each with an alias (its name in Open WebUI), one or
   more roles, its source (LayerSmith's list, any open Hugging Face model, or
   a folder already on the GPU server), GPUs, a GPU memory budget, context
   length, concurrency, dtype, quantisation, KV-cache dtype, batching, tool
   and reasoning parsers, an optional port on 127.0.0.1, and whether it starts
   automatically. `--trust-remote-code` is off unless ticked, with a warning.
3. **Roles and routing.** One route per role with Norwegian and English
   example requests, domains, keywords, priority and fallback roles.
4. **Optional components** and admin ports.
5. **Review.** The memory plan per model and per GPU, warnings and licences,
   every image with its digest, download sizes, the router configuration and
   the Containerfile.
6. **Build.** After the build the kit is prepared by itself.

The five starting models (H200 profile):

| Role | Model | Weights | Context | Notes |
|---|---|---|---|---|
| General | `Qwen/Qwen3-8B` | 16.4 GB BF16 | 40960 | reasoning parser `qwen3`, tools `hermes` |
| Coding | `Qwen/Qwen2.5-Coder-7B-Instruct` | 15.2 GB | 32768 | tools `hermes` |
| Reasoning | `deepseek-ai/DeepSeek-R1-Distill-Qwen-7B` | 15.2 GB | 131072 | reasoning parser `deepseek_r1`, MIT |
| Mathematics | `Qwen/Qwen2.5-Math-7B-Instruct` | 15.2 GB | **4096** | longer requests never go to it |
| Fast | `Qwen/Qwen2.5-0.5B-Instruct` | 1.0 GB | 32768 | |

All are open (Apache-2.0 or MIT) and carry a chat template in
`tokenizer_config.json`. Facts were read from each model's `config.json` and
the Hugging Face API on 2026-11-03; parser names from vLLM v0.32.0's source.
The Lightweight profile starts with the 0.5B model and Qwen's own AWQ
quantisations (`Qwen3-8B-AWQ` for general, reasoning and maths;
`Qwen2.5-Coder-7B-Instruct-AWQ` for coding, on demand).

## Configured and running are different things

Every model in the stack is *configured*; only those marked *starts
automatically* take GPU memory when the stack starts. The plan checks:

- each model fits its own budget: weights ÷ tensor parallelism + 1.6 GiB
  runtime overhead (+0.5 with tensor parallelism) + a KV cache that holds at
  least one sequence of the full context. Otherwise vLLM would refuse to start,
  and the wizard says so first;
- the models that start automatically fit together on every GPU (at most 94%
  of it; a warning above 90%).

Each budget becomes `--gpu-memory-utilization` = budget ÷ GPU memory: vLLM
treats it as a per-process share of the whole GPU, so models sharing a GPU get
explicit shares instead of the default 0.92 each. They also start one after
another (Quadlet `Notify=healthy`, Compose `service_healthy`), because two
vLLM processes measuring free memory at once can both believe it is theirs.

On a small GPU, switch models: `llmstack model switch general coding` takes
`general` out of routing, stops it, then checks with nvidia-smi that the
memory is free before it starts `coding`.

These are estimates from published facts. The exact numbers are in each
model's log on the GPU server.

## Automatic model selection

Open WebUI's default model is **`vllm-sr/auto`**, a virtual model of Semantic
Router (`global.router.auto_model_names`). For each request the router
evaluates its signals, then decisions in priority order:

| Signal | What it is |
|---|---|
| domain | the Vela 1.0 Domain classifier (multilingual mmBERT encoder, 14 MMLU domains), e.g. *computer science*, *math* |
| embedding | semantic similarity to the route's example requests, with the Vela 1.0 Embedding model; examples in Norwegian and English |
| complexity | closer to the *hard* than to the *easy* examples (reasoning) |
| keyword | names a classifier cannot know: Ansible, Dockerfile, … |
| context | input length (keeps long requests away from the 4096-token maths model) |

| Route | Priority | Matches when any of | Goes to |
|---|---|---|---|
| reasoning | 450 | complexity *hard* **and** (analysis examples or keywords) | reasoning → general |
| coding | 400 | domain *computer science*, coding examples, code keywords | coding → general → reasoning |
| math | 350 | domain *math*, maths examples (inputs ≤ 3000 tokens) | math → reasoning → general |
| simple | 100 | short-question examples (inputs ≤ 400 tokens) | fast → general |
| default | 0 | everything else | general → fallback order |

Edit the routes in the wizard, or later in `routing-policy.yaml` on the server
followed by `llmstack apply`. `llmstack route "…"` shows the decision, the
model, the matched signals and their scores (the router's own
`/api/v1/routing/preview`), and `llmstack test-routing` runs the test
questions in `tests/routing-suite.json`.

### Only ready models are routed to

Semantic Router's `static` selection takes the first model of a decision and
does not fail over, so availability is handled before the router sees it:
**llmstack-sync**, a small container with no socket and no GPU, asks every
vLLM server for `/health` and `/v1/models` every few seconds and writes the
router configuration with the ready models only. The router reloads that file
by itself. As a result:

- a stopped or still-loading model is neither chosen by `vllm-sr/auto` nor
  selectable directly;
- each route lists its ready models in fallback order, and a route with none
  is skipped, so its requests fall through to the next route;
- with no model ready, Semantic Router's `fast_response` plugin answers at
  once that no model is available;
- `llmstack model stop` first puts the model on a drain list, waits until the
  router no longer has it, and only then stops it;
- Envoy also health-checks every model, so a model that dies between two sync
  rounds answers 503 rather than hanging.

## The deployment

Inside `/opt/llmstack` on the GPU server (see the README in the kit):

```
compose.yaml  quadlet/*      Docker Compose / Podman Quadlet units (systemd, autostart, Restart=always)
compose/<service>.yaml       one compose file per container (own project, shared networks/volumes by name)
.env.example  secrets/       settings; WEBUI_SECRET_KEY, router token, Grafana password
stack.yaml    routing-policy.yaml   models and routing
config/models/<alias>.env    the vllm serve settings of each model
config/router/config.yaml    the router configuration (written by llmstack-sync)
config/envoy/envoy.yaml      Envoy: router as ExtProc, one health-checked upstream per model
config/prometheus, grafana, dcgm   monitoring, when chosen
bin/llmstack                 install, up, down, status, health, verify, model ..., route, test
```

- All APIs are on an internal container network (`internal: true`, Podman
  `Internal=true`) with no route out; services find each other by DNS name
  (`router`, `envoy`, `vllm-<alias>`). Only Open WebUI is also on a network
  that publishes a port. Admin ports (router API, Prometheus, Grafana) are
  published on 127.0.0.1 only, and only when chosen.
- No container is privileged, uses the host network or gets a container
  socket. Every container drops all capabilities and sets no-new-privileges.
  GPUs are given per model: CDI `nvidia.com/gpu=<index>` with Podman, device
  IDs through the NVIDIA Container Toolkit with Docker. Models are mounted
  read-only.
- The router's management API (needed for routing preview) requires a bearer
  token, generated by `setup.sh` into `secrets/router.env`.
- Prompts are not logged: vLLM runs without request logging, and Envoy logs
  method, path, status, chosen model and timing only.
- Model weights live on the server's disk (`LLMSTACK_MODELS_DIR`), never in an
  image. Chats and users live in the `<name>-webui-data` volume.

### Open WebUI

Configured through its environment (names checked in Open WebUI v0.12.5's
`config.py` and `env.py`): `OPENAI_API_BASE_URLS=http://envoy:8899/v1`,
`ENABLE_OLLAMA_API=false`, `DEFAULT_MODELS=vllm-sr/auto`,
`BYPASS_MODEL_ACCESS_CONTROL=true` (every user sees every local model),
`OFFLINE_MODE=true` (no Hugging Face downloads or update checks; the image
already contains its embedding models), `ENABLE_SIGNUP=false` and an admin
account created at first start from `WEBUI_ADMIN_EMAIL`/`WEBUI_ADMIN_PASSWORD`
(generated by `setup.sh` into `secrets/webui.env`), so nobody can claim admin
by signing up first. These seed its configuration on the first start.
Later changes in Admin Settings are kept in its database.

First start: open `http://<server>:3000` and sign in with the generated admin
account; change its password. Optionally rename
`vllm-sr/auto` in Admin Panel → Settings → Models to "Auto – Intelligent
Model Selection". Use **multi-model chat** with the `+` next to the model name
to compare models side by side.

### Monitoring

| What | Metric |
|---|---|
| model per request, requests per model | `llm_model_requests_total{model}` (router) |
| routing decision | `llm_decision_match_total{decision_name}` |
| input / output tokens, tokens per second | `vllm:prompt_tokens_total`, `vllm:generation_tokens_total` |
| TTFT, latency P50/P95/P99 | `vllm:time_to_first_token_seconds`, `vllm:e2e_request_latency_seconds` |
| queue, KV cache | `vllm:num_requests_running/waiting`, `vllm:kv_cache_usage_perc` |
| failures and fallbacks | `llm_request_errors_total`, `llm_model_routing_modifications_total`, `up{job="vllm"}` |
| GPU memory and utilisation | `DCGM_FI_DEV_FB_USED`, `DCGM_FI_DEV_GPU_UTIL` (DCGM exporter, device fields only, no extra capabilities) |

Grafana gets the Prometheus data source and the *AI POC*
dashboard provisioned; its admin password is in `secrets/grafana.env`.

## Air-gapped installation

The **Air-gap package** at the top of the build page is everything the
air-gapped server needs, in files of at most 900 MB (under a 1 GB upload
limit), each with its sha256:

- the vLLM image (the build's own export, split);
- the router, Envoy and Open WebUI images (and Prometheus, Grafana, DCGM),
  pulled by digest, tagged, exported once into `<image dir>/llm-stack` and
  split. Each kit records the image ID it must have after loading;
- every model and the router's two Vela models, from the Models page's
  downloads (checked against Hugging Face's checksums), with their
  `install-<model>.sh`;
- `llmstack-files.tar` (the deployment directory), `setup.sh`, `INSTALL.md`,
  `join-all.sh` (puts every part back together: `setup.sh --join-only`) and
  `load-images.sh` (loads every image: `setup.sh --load-only`).

**Download all** (or `download-all.sh` where LayerSmith is reachable), carry
the folder over, then `sudo bash setup.sh`. In order, it checks the runtime
(Podman 5 or Docker Compose), the driver, CDI (and generates the CDI spec
when run as root) and free space; restores and loads each image and checks its
ID; installs the models; writes the Hugging Face download metadata that router
v0.4 checks before it accepts a pre-installed pinned model offline; unpacks
the stack while keeping an existing `.env`, the secrets and an edited routing
policy; generates the secrets; then runs `llmstack install`, `llmstack verify`
and `llmstack up`. Running it again updates an installed stack. Nothing is
downloaded at any point.

Every container's settings are plain files in `/opt/llmstack` (`config/`,
`.env`, `quadlet/`, `compose/`); `llmstack restart <service>` applies an edit
(reinstalling the Quadlet units first on Podman). The Quadlet units are what
`llmstack up` uses; the per-container compose files are for `podman compose` /
`docker compose` (`cd compose && podman compose -f prometheus.yaml up -d`),
with SELinux relabelling and CDI GPU names on Podman. Use one or the other
for a container, not both.

The build's own image archive and air-gap bundle are not shown for a stack
build: the vLLM image is in the package. (The bundle is still available from
the API and carries `llm-stack/` next to the vLLM image.)

## Strict Air-Gap Mode

Every kit is configured offline (vLLM usage statistics, Hugging Face, Open
WebUI's update check and external features, Grafana's reporting, and the
router's tracing, which v0.4.0 turns on by default, are all off), and
`setup.sh` loads the local firewall by default and starts nothing without it:
the server and its containers reach the internal networks set in `.env`
(`AIRGAP_*`, proposed when empty) and nothing else, so a model or tool that
tries to reach the internet is blocked and logged by the host. Open WebUI stays
open to internal clients. `firewall/POLICY.md` says what is allowed and blocked
in plain words (`llmstack firewall explain`). `--no-firewall` skips it. Also:
`llmstack firewall`, a NetworkPolicy and `llmstack airgap-validate`. See
[airgap.md](airgap.md).

On a host with firewalld, the same step adds a small zone that lets the stack's
internal network look up container names (DNS to the host) and nothing else.

### Who can reach what

All of it is in `.env`; after a change, run
`sudo llmstack install && sudo llmstack firewall apply && sudo llmstack restart all`.

| Setting | Meaning | Default |
|---|---|---|
| `WEBUI_BIND`, `WEBUI_PORT` | where Open WebUI is published | every interface, the port you chose |
| `AIRGAP_CLIENT_CIDRS` | who may open Open WebUI | every internal network |
| `ADMIN_PORTS` | publish router API 8080, Prometheus 9090, Grafana 3001 | `no`, or `yes` if ticked when building |
| `ADMIN_BIND` | the address they are published on | `127.0.0.1`: SSH tunnel only |
| `AIRGAP_ADMIN_CIDRS` | who may open them directly | empty: nobody |

The two client lists are separate, and each applies only to its own ports. The
rules match the published port, because Open WebUI and the router API both use
port 8080 inside their containers. `ADMIN_BIND` must be an address of this server.

Routing between networks is yours to arrange. With `AIRGAP_INTERNAL_CIDRS` you limit
what the server may start connections to; replies to a client are always allowed.
SSH is not governed by this firewall: on firewalld it follows your zone settings.

**Rootless Podman on firewalld:** firewalld refuses these ports too, also from
listed clients, and a rootless install does not open them. Open the ones you use,
and the stack's firewall still limits them to the lists above:

```bash
sudo firewall-cmd --permanent --add-port=3000/tcp --add-port=3001/tcp --add-port=8080/tcp --add-port=9090/tcp
sudo firewall-cmd --reload
```

A rootful install, `sudo bash setup.sh`, needs none of this.

With Docker, `ADMIN_PORTS` does not change which ports are published: that is the
choice made when building. The optional AIRGAP-STRICT profile has its own rules, and
does not read these settings.

For a security review, each kit also carries the optional **AIRGAP-STRICT**
profile in `network-security/` (Ansible role with automatic rollback, rule
documents, test report), shown on the build page. It replaces the firewall
above. See [Network Security Profile](airgap.md#network-security-profile-airgap-strict).

## Model access with API keys

The stack above is plain Podman, with no Kubernetes. To try model access by
subscription and API key with llm-d and Models-as-a-Service, see
[ai-poc-maas.md](ai-poc-maas.md). That is a separate test on Kubernetes; its
files are in the kit's `maas-poc/` folder and `setup.sh` does not touch them.

## Tests

| Test | Where | What |
|---|---|---|
| `tests/test_llm_stack.py` | CI, no runtime | request validation, memory plan, router configuration (only ready models, fallback, no model), YAML, compose/Quadlet/Envoy/Prometheus/Grafana files, `llmstack-serve` arguments, `llmstack-sync` against mock servers (health, drain, broken policy), kit, setup.sh, API |
| same, `LAYERSMITH_VLLM_SR=…/vllm-sr` | with `pip install vllm-sr==0.4.0` | every generated configuration passes `vllm-sr config validate` |
| same, with Podman's `quadlet` | a Podman host | Quadlet accepts the units |
| stack self-test | after every build, in the image | `vllm serve` arguments, every flag accepted by this vLLM (`--help=all`), router configuration, programs |
| `tests/test_llm_stack_live.py` | opt-in, Podman, CPU | the real router v0.4.0, Envoy, llmstack-sync and Open WebUI v0.12.5 with the generated configuration, mock vLLM servers, on an internal network with no internet: `/v1/models`, the routing suite (Norwegian and English), real requests and streaming through Envoy, Open WebUI login and model list, a stopped model, draining, no model ready |
| `llmstack test` | the GPU server | `/v1/models` and `/v1/chat/completions` on every model and through the router, Open WebUI → router, routing suite |

Run the live test with:

```bash
pip install vllm-sr==0.4.0        # optional, for the schema test
LAYERSMITH_STACK_LIVE=1 LAYERSMITH_STACK_ROUTER_MODELS=<model dir with both Vela folders> \
  .venv/bin/pytest tests/test_llm_stack_live.py -v -s
```

## Limitations

- Nothing here was run on a GPU by LayerSmith: the models' memory use is
  estimated, and real inference is tested by `llmstack test` on the server.
- The router's classifiers run on CPU and need memory: measured 3.1 GB for the
  router container with the Domain and Embedding models loaded. Each change of
  ready models makes it reload and re-initialise them: about a minute on a
  small CPU, during which the previous configuration stays in effect, and
  memory briefly rises above that. Give the host at least 8 GB of free RAM for
  the router, and more for Open WebUI and the rest. `llmstack model start/stop`
  waits until the router itself lists or drops the model.
- The router's quality on Norwegian is that of the multilingual Vela models;
  check the routing suite on your own traffic and adjust the examples and
  thresholds in `routing-policy.yaml`.
- The Semantic Router Dashboard is not part of the stack: it edits the
  router configuration itself, which would conflict with llmstack-sync.
  Routing is edited in the wizard and in `routing-policy.yaml`.
- Adding or removing a model means building a new stack in LayerSmith; its
  `setup.sh` updates the installed one.
- Docker Compose is the Docker path; for Podman the Quadlet units are the
  supported path (podman-compose is not used).
