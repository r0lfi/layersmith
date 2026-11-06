"""Every file of an AI POC deployment, generated from a resolved recipe.

The deployment directory (default /opt/llmstack on the GPU server):

  README.md                  how it fits together, start, stop, test, update
  .env.example               settings the scripts and compose.yaml read
  stack.yaml                 models and router settings llmstack-sync reads
  routing-policy.yaml        the routing policy (edit, then `llmstack apply`)
  models.tsv                 the same models in a form bash can read
  images.tsv                 every image with the ID it must have after loading
  compose.yaml               Docker Compose
  quadlet/*                  Podman Quadlet units (systemd; start after reboot)
  config/models/<alias>.env  the `vllm serve` settings of each model
  config/router/config.yaml  the router configuration (rewritten by llmstack-sync)
  config/envoy/envoy.yaml    Envoy: one upstream per model, the router as ExtProc
  config/prometheus/, config/grafana/, config/dcgm/   when monitoring is chosen
  bin/llmstack               start, stop, status, models, routing test
  tests/routing-suite.json   prompts and the route each should take

Inside the stack every API is on an internal container network, by DNS name
(router, envoy, vllm-<alias>, prometheus ...). That network has no route out,
so nothing in the stack can reach the internet even by accident; only Open
WebUI (and, when asked, the admin ports on 127.0.0.1) is also on a second
network that can publish ports.
"""

from __future__ import annotations

import json
import shlex
from pathlib import Path

from layersmith import config as ls_config
from layersmith.airgap import components as ag_components
from layersmith.airgap import firewall as ag_firewall
from layersmith.airgap import policy as ag_policy
from layersmith.airgap import stack as ag_stack
from layersmith.llmstack import catalog, routerconfig

ASSET_DIR = Path(__file__).with_name("assets")
IMAGE_ASSETS = ASSET_DIR / "image"
STACK_ASSETS = ASSET_DIR / "stack"
MAAS_POC_ASSETS = ASSET_DIR / "maas-poc"
#: Where the image keeps the stack's programs (llmstack-serve is the entrypoint).
IMAGE_LIBEXEC = "/opt/layersmith/llmstack"
IMAGE_PROGRAMS = ("llmstack-serve", "llmstack-sync", "llmstack-modeltest", "llmstack-route", "llmstack-selftest")
ROUTERCONFIG = Path(__file__).with_name("routerconfig.py")
P = catalog.PORTS
DUMP = routerconfig.dump_yaml
#: Where an internal CA bundle is mounted (Strict Air-Gap Mode with an internal CA file).
CA_PATH = "/etc/layersmith/internal-ca.pem"


def _policy(policy=None):
    return policy if policy is not None else ag_policy.current()


def _ca_env(policy) -> dict:
    # Python (requests, ssl/aiohttp) and Go (router, Grafana, Prometheus) read these: only the internal CA is
    # trusted, which is what an air-gapped environment has.
    return {"SSL_CERT_FILE": CA_PATH, "REQUESTS_CA_BUNDLE": CA_PATH} if policy.internal_ca else {}


def image_ref_of(entry: dict) -> str:
    """Tag the companion images are loaded under (LayerSmith pulls by digest, then tags)."""
    return f"{entry['image']}:{entry['tag']}"


# ------------------------------------------------------------- image side

def image_labels(recipe: dict) -> dict:
    return {"io.layersmith.llmstack.profile": recipe["profile"],
            "io.layersmith.llmstack.version": str(recipe["profile_version"]),
            "io.layersmith.llmstack.models": " ".join(m["alias"] for m in recipe["models"])[:500],
            "io.layersmith.llmstack.router": catalog.IMAGES["router"]["version"]}


def image_lines(recipe: dict) -> list[str]:
    """Containerfile lines after the AI/ML template's own: the stack's programs and entrypoint."""
    links = " && ".join(f"ln -sf {IMAGE_LIBEXEC}/{name} /usr/local/bin/{name}" for name in IMAGE_PROGRAMS)
    return ["",
            f"# ---- LayerSmith {catalog.PROFILE['name']} (profile v{recipe['profile_version']}): "
            "entrypoint, model test, router sync ----",
            "# Nothing is installed: the programs use the Python and vLLM the verified base already has.",
            f"COPY --chmod=0755 llmstack/image/ {IMAGE_LIBEXEC}/",
            f"RUN {links} \\\n    && python3 -m py_compile {IMAGE_LIBEXEC}/llmstack_routerconfig.py",
            'ENV VLLM_CACHE_ROOT="/cache/vllm" TRITON_CACHE_DIR="/cache/triton" XDG_CACHE_HOME="/cache/xdg" \\',
            '    HF_HOME="/cache/hf" FLASHINFER_WORKSPACE_BASE="/cache/flashinfer"',
            "# Offline: no usage statistics, no Hugging Face Hub or ModelScope (airgap.components, vLLM v0.32.0).",
            "ENV " + " ".join(f'{k}="{v}"' for k, v in ag_components.env("vllm").items()),
            'ENTRYPOINT ["/usr/local/bin/llmstack-serve"]']


def write_image_context(context: Path) -> list[str]:
    """llmstack/image/ in the build context: the programs plus the shared router-config module."""
    root = context / "llmstack" / "image"
    root.mkdir(parents=True, exist_ok=True)
    for name in IMAGE_PROGRAMS:
        target = root / name
        target.write_text((IMAGE_ASSETS / name).read_text(encoding="utf-8"), encoding="utf-8")
        target.chmod(0o755)
    module = root / "llmstack_routerconfig.py"
    module.write_text(ROUTERCONFIG.read_text(encoding="utf-8"), encoding="utf-8")
    module.chmod(0o755)
    root.parent.chmod(0o755)
    root.chmod(0o755)
    return sorted(str(p.relative_to(context)) for p in root.iterdir())


# --------------------------------------------------------- per-model env

def model_env(model: dict) -> dict:
    """LLMSTACK_* settings llmstack-serve turns into `vllm serve` arguments."""
    path = f"/models/{model['folder'] or model['alias']}"
    env = {
        "LLMSTACK_MODEL": path,
        "LLMSTACK_SERVED_MODEL_NAME": model["alias"],
        "LLMSTACK_PORT": str(P["vllm"]),
        "LLMSTACK_MAX_MODEL_LEN": str(model["max_model_len"]),
        "LLMSTACK_GPU_MEMORY_UTILIZATION": f"{model['fraction']:.3f}",
        "LLMSTACK_TENSOR_PARALLEL_SIZE": str(model["tensor_parallel_size"]),
        "LLMSTACK_MAX_NUM_SEQS": str(model["max_num_seqs"]),
        "LLMSTACK_MAX_NUM_BATCHED_TOKENS": str(model["max_num_batched_tokens"] or ""),
        "LLMSTACK_DTYPE": model["dtype"],
        "LLMSTACK_QUANTIZATION": model["quantization"] or "",
        "LLMSTACK_KV_CACHE_DTYPE": model["kv_cache_dtype"],
        "LLMSTACK_TOOL_CALL_PARSER": model["tool_parser"] or "",
        "LLMSTACK_REASONING_PARSER": model["reasoning_parser"] or "",
        "LLMSTACK_ENABLE_PREFIX_CACHING": "1" if model["enable_prefix_caching"] else "0",
        "LLMSTACK_TRUST_REMOTE_CODE": "1" if model["trust_remote_code"] else "0",
    }
    return env


def model_env_file(model: dict, recipe: dict) -> str:
    est = model["estimate"]
    lines = [f"# vllm serve settings for '{model['alias']}' ({model['repo_id'] or model['local_path']}).",
             "# Read by llmstack-serve inside the container. Change a value, then `llmstack model restart "
             f"{model['alias']}`.",
             f"# GPU memory: {model['gpu_memory_gib']} GiB of {recipe['gpu_memory_gib']} GiB per GPU "
             f"(gpu-memory-utilization {model['fraction']:.3f}); estimated weights {est['weights_gib']} GiB, "
             f"KV cache {est['kv_gib']} GiB.",
             f"# GPUs: {', '.join(str(g) for g in model['gpus'])}"]
    lines += [f"{key}={value}" for key, value in model_env(model).items()]
    lines += ["# Offline (also set in the image): vLLM usage statistics off, Hugging Face Hub never contacted."]
    lines += [f"{key}={value}" for key, value in ag_components.env("vllm").items()]
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------- documents

def stack_yaml(recipe: dict, image: str) -> str:
    doc = dict(recipe["stack"])
    doc["vllm_image"] = image
    doc["models"] = [{**entry, "service": m["service"], "gpus": m["gpus"], "gpu_memory_gib": m["gpu_memory_gib"],
                      "autostart": m["autostart"], "source": m["repo_id"] or m["local_path"]}
                     for entry, m in zip(recipe["stack"]["models"], recipe["models"])]
    return ("# AI POC: models and router settings (generated by LayerSmith "
            f"{ls_config.VERSION}).\n# llmstack-sync reads it; models are added and removed by building a new "
            "stack in LayerSmith.\n" + DUMP(doc))


def policy_yaml(recipe: dict) -> str:
    policy = recipe["policy"]
    return ("# Routing policy of the AI POC.\n"
            "#\n"
            "# Routes are tried from the highest priority down; the first whose conditions match wins and goes\n"
            "# to the first READY model with the route's role, then its fallback roles. A route matches when ANY\n"
            "# of its signals does:\n"
            "#   domains   Vela domain classifier (multilingual): " + ", ".join(routerconfig.DOMAINS) + "\n"
            "#   examples  semantic similarity to these requests (multilingual embeddings, not keywords);\n"
            "#             example_threshold is the cosine similarity needed (0-1)\n"
            "#   complexity  closer to the 'hard' than to the 'easy' examples, by at least threshold;\n"
            "#             with require_complexity: true it must match AND one of the other signals\n"
            "#   keywords  plain words, case-insensitive: for names a classifier cannot know\n"
            "# max_input_tokens keeps longer requests away from a route (small-context models).\n"
            "# Everything else takes the default route: default_role, then fallback_roles.\n"
            "#\n"
            "# After editing: `llmstack apply` checks this file and the router reloads it; `llmstack test-routing`\n"
            "# shows where the test questions go.\n" + DUMP(policy))


def models_tsv(recipe: dict) -> str:
    lines = ["# alias\tservice\tautostart\tgpus\tgpu_memory_gib\tfolder\tlocal_path"]
    for m in recipe["models"]:
        lines.append("\t".join([m["alias"], m["service"], "1" if m["autostart"] else "0",
                                ",".join(str(g) for g in m["gpus"]), str(m["gpu_memory_gib"]),
                                m["folder"] or "-", m["local_path"] or "-"]))
    return "\n".join(lines) + "\n"


def images_tsv(recipe: dict, image: str, image_id: str | None, resolved: dict | None = None) -> str:
    """Images the stack needs: reference, archive name in the kit, expected image ID."""
    resolved = resolved or {}
    lines = ["# id\treference\timage_id\tarchive"]
    lines.append("\t".join(["vllm", image, image_id or "-", "-"]))
    for entry in recipe["images"]:
        info = resolved.get(entry["id"]) or {}
        lines.append("\t".join([entry["id"], image_ref_of(entry), info.get("image_id") or "-",
                                info.get("archive") or "-"]))
    return "\n".join(lines) + "\n"


def env_example(recipe: dict, policy=None) -> str:
    policy = _policy(policy)
    bind = policy.publish_address or "0.0.0.0"
    return "\n".join([
        "# AI POC settings. setup.sh copies this to .env and fills in the secrets.",
        f"LLMSTACK_NAME={recipe['name']}",
        f"LLMSTACK_RUNTIME={recipe['runtime']}",
        "# Where this directory and the models live on the GPU server.",
        "LLMSTACK_DIR=/opt/llmstack",
        "LLMSTACK_MODELS_DIR=/opt/llmstack/models",
        "# Compiled kernels (vLLM, Triton, FlashInfer) are kept here between starts.",
        "LLMSTACK_CACHE_DIR=/opt/llmstack/cache",
        "# Open WebUI is the only service published by default. Bind address and port on the host: the",
        "# server's internal address (Strict Air-Gap Mode: Publish Address), so it is not on every interface.",
        f"WEBUI_BIND={bind}",
        f"WEBUI_PORT={recipe['webui_port']}",
        "# Admin ports: router API 8080, Prometheus 9090, Grafana 3001. yes publishes them on ADMIN_BIND (Podman; with",
        "# Docker, the choice made when building). 127.0.0.1 means an SSH tunnel only. To open them from other machines,",
        "# set ADMIN_BIND to this server's address and list those machines in AIRGAP_ADMIN_CIDRS. Then run:",
        "# sudo llmstack install && sudo llmstack firewall apply && sudo llmstack restart all",
        f"ADMIN_PORTS={'yes' if recipe['admin_ports'] else 'no'}",
        "ADMIN_BIND=127.0.0.1",
        "# Secrets are not kept here: setup.sh writes secrets/webui.env (WEBUI_SECRET_KEY) and",
        "# secrets/grafana.env (GF_SECURITY_ADMIN_PASSWORD), readable by root only.",
        *ag_stack.env_lines(policy),
        "# Seconds a model may take to load before its health check counts failures.",
        "LLMSTACK_MODEL_START_SECONDS=900",
        "",
    ])


# --------------------------------------------------------------- envoy

def envoy_config(recipe: dict) -> dict:
    """Envoy in front of the router, as `vllm-sr serve` (v0.4) builds it: the router's ExtProc decision
    arrives as the x-selected-model header, and each model has its own upstream cluster."""
    models = recipe["models"]
    routes = []
    for m in models:
        routes.append({"match": {"prefix": "/", "headers": [{"name": "x-selected-model",
                                                              "string_match": {"exact": m["alias"]}}]},
                       "route": {"cluster": f"model_{m['alias'].replace('-', '_')}", "timeout": "1200s",
                                 "host_rewrite_literal": m["service"]}})
    first = models[0]
    routes.append({"match": {"prefix": "/"},
                   "route": {"cluster": f"model_{first['alias'].replace('-', '_')}", "timeout": "1200s",
                             "host_rewrite_literal": first["service"]}})
    clusters = [{
        "name": "extproc_service", "connect_timeout": "5s", "type": "LOGICAL_DNS", "dns_lookup_family": "V4_ONLY",
        "lb_policy": "ROUND_ROBIN",
        "typed_extension_protocol_options": {"envoy.extensions.upstreams.http.v3.HttpProtocolOptions": {
            "@type": "type.googleapis.com/envoy.extensions.upstreams.http.v3.HttpProtocolOptions",
            "explicit_http_config": {"http2_protocol_options": {}}}},
        "load_assignment": {"cluster_name": "extproc_service", "endpoints": [{"lb_endpoints": [{"endpoint": {
            "address": {"socket_address": {"address": "router", "port_value": 50051}}, "hostname": "router"}}]}]},
    }]
    for m in models:
        name = f"model_{m['alias'].replace('-', '_')}"
        clusters.append({
            "name": name, "connect_timeout": "5s", "type": "LOGICAL_DNS", "dns_lookup_family": "V4_ONLY",
            "lb_policy": "ROUND_ROBIN",
            # A stopped or loading model fails this check and gets no traffic (503 instead of a hang).
            "health_checks": [{"timeout": "2s", "interval": "5s", "no_traffic_interval": "5s",
                               "unhealthy_threshold": 2, "healthy_threshold": 1,
                               "http_health_check": {"path": "/health"}}],
            "load_assignment": {"cluster_name": name, "endpoints": [{"lb_endpoints": [{"endpoint": {
                "address": {"socket_address": {"address": m["service"], "port_value": P["vllm"]}},
                "hostname": m["service"]}}]}]},
        })
    listener = {
        "name": "llm_listener",
        "address": {"socket_address": {"address": "0.0.0.0", "port_value": P["listener"]}},
        "per_connection_buffer_limit_bytes": 52428800,
        "filter_chains": [{"filters": [{
            "name": "envoy.filters.network.http_connection_manager",
            "typed_config": {
                "@type": "type.googleapis.com/envoy.extensions.filters.network.http_connection_manager.v3"
                         ".HttpConnectionManager",
                "stat_prefix": "ingress_http", "codec_type": "AUTO", "stream_idle_timeout": "1200s",
                "route_config": {"name": "local_route", "virtual_hosts": [{
                    "name": "local_service", "domains": ["*"],
                    # As upstream: internal headers from clients are dropped.
                    "request_headers_to_remove": ["x-vsr-looper-request", "x-vsr-looper-secret",
                                                  "x-vsr-looper-decision", "x-vsr-looper-iteration",
                                                  "x-authz-user-id", "x-authz-user-groups"],
                    "routes": routes}]},
                "http_filters": [
                    {"name": "envoy.filters.http.ext_proc", "typed_config": {
                        "@type": "type.googleapis.com/envoy.extensions.filters.http.ext_proc.v3.ExternalProcessor",
                        "allow_mode_override": True,
                        "grpc_service": {"envoy_grpc": {"cluster_name": "extproc_service"}},
                        "processing_mode": {"request_header_mode": "SEND", "response_header_mode": "SEND",
                                            "request_body_mode": "BUFFERED", "response_body_mode": "BUFFERED"},
                        "message_timeout": "1200s"}},
                    {"name": "envoy.filters.http.router", "typed_config": {
                        "@type": "type.googleapis.com/envoy.extensions.filters.http.router.v3.Router"}}],
                # Method, path, status, model and timing only: never request or response bodies.
                "access_log": [{"name": "envoy.access_loggers.stdout", "typed_config": {
                    "@type": "type.googleapis.com/envoy.extensions.access_loggers.stream.v3.StdoutAccessLog",
                    "log_format": {"json_format": {
                        "time": "%START_TIME%", "method": "%REQ(:METHOD)%",
                        "path": "%REQ(X-ENVOY-ORIGINAL-PATH?:PATH)%", "status": "%RESPONSE_CODE%",
                        "flags": "%RESPONSE_FLAGS%", "model": "%REQ(X-SELECTED-MODEL)%",
                        "upstream": "%UPSTREAM_CLUSTER%", "duration_ms": "%DURATION%"}}}}],
            }}]}],
    }
    return {"admin": {"address": {"socket_address": {"address": "127.0.0.1", "port_value": 9901}}},
            "static_resources": {"listeners": [listener], "clusters": clusters},
            "layered_runtime": {"layers": [{"name": "static_layer", "static_layer": {
                "overload": {"global_downstream_max_connections": 50000}}}]}}


def envoy_yaml(recipe: dict) -> str:
    return ("# Envoy for the AI POC (generated by LayerSmith; same shape as vllm-sr v0.4's own).\n"
            + DUMP(envoy_config(recipe)))


# ---------------------------------------------------------- monitoring

def prometheus_yml(recipe: dict) -> str:
    jobs = [{"job_name": "semantic-router", "static_configs": [{"targets": [f"router:{P['router_metrics']}"]}]},
            {"job_name": "vllm", "static_configs": [{"targets": [f"{m['service']}:{P['vllm']}"],
                                                    "labels": {"alias": m["alias"]}} for m in recipe["models"]]}]
    if "dcgm-exporter" in recipe["components"]:
        jobs.append({"job_name": "dcgm", "static_configs": [{"targets": [f"dcgm-exporter:{P['dcgm']}"]}]})
    return ("# Prometheus for the AI POC. A stopped model is simply down here.\n"
            + DUMP({"global": {"scrape_interval": "15s", "evaluation_interval": "15s"}, "scrape_configs": jobs}))


DCGM_COUNTERS = """# DCGM fields exported for the AI POC (device fields only: no profiling
# counters, so the exporter needs no extra capabilities).
# Format: DCGM field, Prometheus type, help
DCGM_FI_DEV_GPU_UTIL, gauge, GPU utilization (in %).
DCGM_FI_DEV_MEM_COPY_UTIL, gauge, Memory utilization (in %).
DCGM_FI_DEV_FB_USED, gauge, Framebuffer memory used (in MiB).
DCGM_FI_DEV_FB_FREE, gauge, Framebuffer memory free (in MiB).
DCGM_FI_DEV_GPU_TEMP, gauge, GPU temperature (in C).
DCGM_FI_DEV_POWER_USAGE, gauge, Power draw (in W).
DCGM_FI_DEV_SM_CLOCK, gauge, SM clock frequency (in MHz).
"""


def _panel(pid: int, title: str, exprs: list[tuple[str, str]], x: int, y: int, unit: str = "short",
           w: int = 12, h: int = 8, kind: str = "timeseries") -> dict:
    return {"id": pid, "type": kind, "title": title, "gridPos": {"x": x, "y": y, "w": w, "h": h},
            "datasource": {"type": "prometheus", "uid": "llmstack-prometheus"},
            "fieldConfig": {"defaults": {"unit": unit}, "overrides": []},
            "targets": [{"refId": chr(65 + i), "expr": expr, "legendFormat": legend,
                         "datasource": {"type": "prometheus", "uid": "llmstack-prometheus"}}
                        for i, (expr, legend) in enumerate(exprs)]}


def grafana_dashboard(recipe: dict) -> dict:
    """Routing, model use, tokens, latency and GPUs, from documented vLLM and Semantic Router metrics."""
    q = lambda name, quantile: (  # noqa: E731 - small local helper
        f"histogram_quantile({quantile}, sum by (le, model_name) (rate({name}_bucket[5m])))")
    panels = [
        _panel(1, "Requests per model (router)", [("sum by (model) (rate(llm_model_requests_total[5m]))",
                                                    "{{model}}")], 0, 0, "reqps"),
        _panel(2, "Routing decisions", [("sum by (decision_name) (rate(llm_decision_match_total[5m]))",
                                         "{{decision_name}}")], 12, 0, "reqps"),
        _panel(3, "Output tokens per second", [("sum by (model_name) (rate(vllm:generation_tokens_total[1m]))",
                                                "{{model_name}}")], 0, 8, "short"),
        _panel(4, "Input tokens per second", [("sum by (model_name) (rate(vllm:prompt_tokens_total[1m]))",
                                               "{{model_name}}")], 12, 8, "short"),
        _panel(5, "Time to first token P50 / P95 / P99",
               [(q("vllm:time_to_first_token_seconds", 0.5), "p50 {{model_name}}"),
                (q("vllm:time_to_first_token_seconds", 0.95), "p95 {{model_name}}"),
                (q("vllm:time_to_first_token_seconds", 0.99), "p99 {{model_name}}")], 0, 16, "s"),
        _panel(6, "End-to-end latency P50 / P95 / P99",
               [(q("vllm:e2e_request_latency_seconds", 0.5), "p50 {{model_name}}"),
                (q("vllm:e2e_request_latency_seconds", 0.95), "p95 {{model_name}}"),
                (q("vllm:e2e_request_latency_seconds", 0.99), "p99 {{model_name}}")], 12, 16, "s"),
        _panel(7, "Running and waiting requests", [("sum by (model_name) (vllm:num_requests_running)",
                                                    "running {{model_name}}"),
                                                   ("sum by (model_name) (vllm:num_requests_waiting)",
                                                    "waiting {{model_name}}")], 0, 24),
        _panel(8, "KV cache usage", [("max by (model_name) (vllm:kv_cache_usage_perc)", "{{model_name}}")],
               12, 24, "percentunit"),
        _panel(9, "Failed requests and fallbacks (router)",
               [("sum by (model, reason) (rate(llm_request_errors_total[5m]))", "error {{model}} {{reason}}"),
                ("sum by (source_model, target_model) (rate(llm_model_routing_modifications_total[5m]))",
                 "{{source_model}} -> {{target_model}}")], 0, 32, "reqps"),
        _panel(10, "Models up (Prometheus scrape)", [("up{job=\"vllm\"}", "{{alias}}")], 12, 32, "short"),
    ]
    if "dcgm-exporter" in recipe["components"]:
        panels += [_panel(11, "GPU memory used", [("DCGM_FI_DEV_FB_USED", "GPU {{gpu}}")], 0, 40, "decmbytes"),
                   _panel(12, "GPU utilisation", [("DCGM_FI_DEV_GPU_UTIL", "GPU {{gpu}}")], 12, 40, "percent")]
    return {"uid": "llmstack-overview", "title": "AI POC", "schemaVersion": 39, "version": 1,
            "editable": True, "time": {"from": "now-1h", "to": "now"}, "refresh": "30s", "tags": ["llmstack"],
            "panels": panels}


GRAFANA_DATASOURCE = """apiVersion: 1
datasources:
  - name: Prometheus
    uid: llmstack-prometheus
    type: prometheus
    access: proxy
    url: http://prometheus:9090
    isDefault: true
"""

GRAFANA_DASHBOARDS = """apiVersion: 1
providers:
  - name: llmstack
    folder: AI POC
    type: file
    allowUiUpdates: true
    options:
      path: /var/lib/grafana/dashboards
"""


# ------------------------------------------------------------- compose

def _healthcheck(test: list[str], start: str = "60s") -> dict:
    return {"test": test, "interval": "15s", "timeout": "5s", "retries": 5, "start_period": start}


VLLM_HEALTH = ["CMD", "python3", "-c",
               "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen("
               "'http://127.0.0.1:8000/health', timeout=4).status == 200 else 1)"]
# /ready needs the management token (bearer mode); /health would only say the process is up.
ROUTER_HEALTH = ["CMD", "python3", "-c",
                 "import os,sys,urllib.request as u; sys.exit(0 if u.urlopen(u.Request('http://127.0.0.1:8080/ready',"
                 " headers={'Authorization': 'Bearer ' + os.environ['VSR_MGMT_TOKEN']}), timeout=4).status == 200"
                 " else 1)"]
WEBUI_HEALTH = ["CMD", "curl", "-fsS", "http://127.0.0.1:8080/health"]


def webui_env(recipe: dict, policy=None) -> dict:
    """Open WebUI v0.12.5 settings (names checked in its open_webui/config.py and env.py).

    They seed the configuration at first start; later changes in Admin
    Settings are stored in its database (ENABLE_PERSISTENT_CONFIG).
    """
    return {
        "OPENAI_API_BASE_URLS": f"http://envoy:{P['listener']}/v1",
        # The router listener needs no key inside the private network; Open WebUI wants one.
        "OPENAI_API_KEYS": "llmstack-internal",
        "ENABLE_OPENAI_API": "true",
        "ENABLE_OLLAMA_API": "false",
        "DEFAULT_MODELS": recipe["policy"]["auto_model"],
        # Every model of the stack is local and meant to be used: show them to every user.
        "BYPASS_MODEL_ACCESS_CONTROL": "true",
        # Air-gapped: every external feature off, as verified in airgap.components (Open WebUI v0.12.5).
        **ag_components.env("open-webui", _policy(policy).strict),
        **_ca_env(_policy(policy)),
        # No "first visitor becomes admin" window: setup.sh generates the admin account (WEBUI_ADMIN_EMAIL /
        # WEBUI_ADMIN_PASSWORD in secrets/webui.env, created at first start). Sign-ups stay off until the admin
        # enables them; then they wait for approval.
        "ENABLE_SIGNUP": "false",
        "DEFAULT_USER_ROLE": "pending",
        "WEBUI_NAME": "AI POC",
    }


def compose(recipe: dict, image: str, policy=None) -> dict:
    policy = _policy(policy)
    name = recipe["name"]
    admin = recipe["admin_ports"]
    bridges = ag_firewall.stack_interfaces(name)
    ca = [f"{policy.internal_ca}:{CA_PATH}:ro"] if policy.internal_ca else []
    common = {"restart": "unless-stopped", "pull_policy": "never", "security_opt": ["no-new-privileges:true"],
              "cap_drop": ["ALL"]}
    services: dict[str, dict] = {}
    images = {k: image_ref_of(v) for k, v in catalog.IMAGES.items()}
    services["router"] = {
        **common, "image": images["router"], "container_name": f"{name}-router",
        "command": ["/app/config/config.yaml"], "working_dir": "/app",
        "environment": {**ag_components.env("semantic-router"), **_ca_env(policy)},
        "env_file": ["./secrets/router.env"],
        "volumes": ["./config/router:/app/config:ro", "${LLMSTACK_MODELS_DIR}/router:/app/models:ro", *ca],
        "ulimits": {"nofile": {"soft": 65536, "hard": 65536}},
        "networks": ["internal", "public"] if admin else ["internal"],
        "healthcheck": _healthcheck(ROUTER_HEALTH, "300s"),
        **({"ports": [f"${{ADMIN_BIND}}:{P['router_api']}:{P['router_api']}"]} if admin else {}),
    }
    services["envoy"] = {
        **common, "image": images["envoy"], "container_name": f"{name}-envoy",
        # The image's entrypoint chowns /dev/stdout and switches user, which needs capabilities; envoy
        # itself needs none, so it runs directly as the image's own unprivileged user.
        "user": "101:101", "entrypoint": ["/usr/local/bin/envoy"],
        "command": ["-c", "/etc/envoy/envoy.yaml", "--log-level", "info"],
        "volumes": ["./config/envoy/envoy.yaml:/etc/envoy/envoy.yaml:ro"], "networks": ["internal"],
        "depends_on": {"router": {"condition": "service_started"}},
    }
    services["sync"] = {
        **common, "image": image, "container_name": f"{name}-sync", "entrypoint": ["/usr/local/bin/llmstack-sync"],
        "env_file": ["./secrets/router.env"],
        "environment": {"LLMSTACK_STACK": "/stack/stack.yaml", "LLMSTACK_POLICY": "/stack/routing-policy.yaml",
                        "LLMSTACK_OUT": "/out/config.yaml", "LLMSTACK_ROUTER": f"http://router:{P['router_api']}"},
        "volumes": ["./stack.yaml:/stack/stack.yaml:ro", "./routing-policy.yaml:/stack/routing-policy.yaml:ro",
                    "./tests:/stack/tests:ro", "./config/router:/out"],
        "networks": ["internal"],
    }
    services["open-webui"] = {
        **common, "image": images["open-webui"], "container_name": f"{name}-open-webui",
        "environment": webui_env(recipe, policy), "env_file": ["./secrets/webui.env"],
        "volumes": ["webui-data:/app/backend/data", *ca],
        "ports": [f"${{WEBUI_BIND:-{policy.publish_address or '0.0.0.0'}}}:${{WEBUI_PORT:-3000}}:8080"],
        "networks": ["internal", "public"], "healthcheck": _healthcheck(WEBUI_HEALTH, "120s"),
        "depends_on": {"envoy": {"condition": "service_started"}},
    }
    previous = None
    for model in recipe["models"]:
        service = {
            **common, "image": image, "container_name": f"{name}-{model['service']}",
            "env_file": [f"./config/models/{model['alias']}.env"],
            "volumes": [f"{_model_mount(model)}:/models/{model['folder'] or model['alias']}:ro",
                        f"${{LLMSTACK_CACHE_DIR}}/{model['alias']}:/cache"],
            "shm_size": "16gb" if model["tensor_parallel_size"] > 1 else "4gb",
            "networks": ["internal", "public"] if model["publish_port"] else ["internal"],
            "healthcheck": _healthcheck(VLLM_HEALTH, "${LLMSTACK_MODEL_START_SECONDS:-900}s"),
            "deploy": {"resources": {"reservations": {"devices": [{
                "driver": "nvidia", "device_ids": [str(g) for g in model["gpus"]], "capabilities": ["gpu"]}]}}},
            # Models start one after another: two vLLM processes measuring free memory at the same time on
            # one GPU can both believe it is theirs.
            **({"depends_on": {previous: {"condition": "service_healthy", "required": False}}} if previous else {}),
            **({"ports": [f"${{ADMIN_BIND}}:{model['publish_port']}:{P['vllm']}"]} if model["publish_port"] else {}),
        }
        if model["autostart"]:
            previous = model["service"]
        else:
            service["profiles"] = ["on-demand"]
        services[model["service"]] = service
    if "prometheus" in recipe["components"]:
        services["prometheus"] = {
            **common, "image": images["prometheus"], "container_name": f"{name}-prometheus",
            "command": ["--config.file=/etc/prometheus/prometheus.yml", "--storage.tsdb.path=/prometheus",
                        "--storage.tsdb.retention.time=15d"],
            "volumes": ["./config/prometheus/prometheus.yml:/etc/prometheus/prometheus.yml:ro",
                        "prometheus-data:/prometheus"],
            "networks": ["internal", "public"] if admin else ["internal"],
            **({"ports": [f"${{ADMIN_BIND}}:{P['prometheus']}:9090"]} if admin else {}),
        }
    if "grafana" in recipe["components"]:
        services["grafana"] = {
            **common, "image": images["grafana"], "container_name": f"{name}-grafana",
            "env_file": ["./secrets/grafana.env"],
            "environment": {**ag_components.env("grafana"), **_ca_env(policy)},
            "volumes": ["./config/grafana/provisioning:/etc/grafana/provisioning:ro",
                        "./config/grafana/dashboards:/var/lib/grafana/dashboards:ro", "grafana-data:/var/lib/grafana",
                        *ca],
            "networks": ["internal", "public"] if admin else ["internal"],
            **({"ports": [f"${{ADMIN_BIND}}:{P['grafana']}:3000"]} if admin else {}),
        }
    if "dcgm-exporter" in recipe["components"]:
        services["dcgm-exporter"] = {
            **common, "image": images["dcgm-exporter"], "container_name": f"{name}-dcgm-exporter",
            "environment": {"DCGM_EXPORTER_COLLECTORS": "/etc/dcgm-exporter/llmstack.csv"},
            "volumes": ["./config/dcgm/llmstack.csv:/etc/dcgm-exporter/llmstack.csv:ro"],
            "networks": ["internal"],
            "deploy": {"resources": {"reservations": {"devices": [{"driver": "nvidia", "count": "all",
                                                                   "capabilities": ["gpu"]}]}}},
        }
    volumes = {"webui-data": {}}
    if "prometheus" in recipe["components"]:
        volumes["prometheus-data"] = {}
    if "grafana" in recipe["components"]:
        volumes["grafana-data"] = {}
    return {"name": name, "services": services,
            # Named bridges: the host firewall (firewall/airgap.nft) recognises the stack's traffic by them.
            "networks": {"internal": {"internal": True,
                                      "driver_opts": {"com.docker.network.bridge.name": bridges["internal"]}},
                         "public": {"driver_opts": {"com.docker.network.bridge.name": bridges["public"]}}},
            "volumes": volumes}


def _model_mount(model: dict) -> str:
    if model["local_path"]:
        return model["local_path"]
    return f"${{LLMSTACK_MODELS_DIR}}/{model['folder'] or model['alias']}"


def compose_yaml(recipe: dict, image: str, policy=None) -> str:
    return ("# Docker Compose for the AI POC (generated by LayerSmith).\n"
            "# Use bin/llmstack rather than calling docker compose directly: it starts models one at a time\n"
            "# and keeps the router to ready models. Models marked on-demand start with `llmstack model start`.\n"
            "# Podman: use the Quadlet units in quadlet/ (bin/llmstack install).\n" + DUMP(compose(recipe, image, policy)))


# ------------------------------------------------- one compose file per service

def _parent_path(value: str) -> str:
    """./x -> ../x: the per-service files live one level down, in compose/."""
    return "../" + value[2:] if value.startswith("./") else value


def _relabel(volume: str, named: dict) -> str:
    source, _, rest = volume.partition(":")
    if source in named or not rest:
        return volume
    target, _, options = rest.partition(":")
    return f"{source}:{target}:{options + ',z' if options else 'z'}"


def service_compose(recipe: dict, image: str, policy=None) -> dict[str, dict]:
    """{service: compose document} - each container on its own, in the same project as compose.yaml.

    The same networks and volumes as compose.yaml, by name, so the containers find each other and keep
    their data whichever file started them. What only works inside one file is left out: depends_on
    (llmstack and start-all order them) and the on-demand profile (a file of its own is started on purpose).
    restart: always, so Podman's podman-restart.service brings them back after a reboot as well.
    """
    whole = compose(recipe, image, policy)
    out: dict[str, dict] = {}
    for svc, spec in whole["services"].items():
        spec = {key: value for key, value in spec.items() if key not in ("depends_on", "profiles")}
        spec["restart"] = "always"
        if "volumes" in spec:
            spec["volumes"] = [_parent_path(v) for v in spec["volumes"]]
        if "env_file" in spec:
            spec["env_file"] = [_parent_path(v) for v in spec["env_file"]]
        devices = (spec.get("deploy") or {}).get("resources", {}).get("reservations", {}).get("devices")
        if devices and recipe["runtime"] == "podman":
            # Podman hands GPUs over by CDI name; the Docker-style reservation is not portable to it.
            ids = devices[0].get("device_ids") or ["all"]
            spec.pop("deploy")
            spec["devices"] = [f"nvidia.com/gpu={i}" for i in ids]
            spec["security_opt"] = [*spec.get("security_opt", []), "label=disable"]
        if recipe["runtime"] == "podman" and "label=disable" not in spec.get("security_opt", []):
            # SELinux: let the container read the host files it mounts (the Quadlet units do the same).
            spec["volumes"] = [_relabel(v, whole["volumes"]) for v in spec.get("volumes", [])]
        nets = spec.get("networks") or []
        used_volumes = [v.split(":", 1)[0] for v in spec.get("volumes", []) if v.split(":", 1)[0] in whole["volumes"]]
        # A project of its own per file (compose tools treat one project as one whole: bringing one file up
        # stops the others), joined by networks and volumes with fixed names - the names compose.yaml gets.
        stack = whole["name"]
        out[svc] = {"name": f"{stack}-{svc}", "services": {svc: spec},
                    "networks": {n: {"name": f"{stack}_{n}", **whole["networks"][n]} for n in nets},
                    **({"volumes": {v: {"name": f"{stack}_{v}", **whole["volumes"][v]} for v in used_volumes}}
                       if used_volumes else {})}
    return out


def service_compose_files(recipe: dict, image: str, policy=None) -> dict[str, str]:
    runner = "podman compose" if recipe["runtime"] == "podman" else "docker compose"
    return {svc: (f"# {svc} on its own (generated by LayerSmith). Edit it, then, in this folder:\n"
                  f"#   {runner} -f {svc}.yaml up -d          start or apply changes\n"
                  f"#   {runner} -f {svc}.yaml stop           stop\n"
                  "# ../.env provides ${LLMSTACK_MODELS_DIR} and the other variables (compose/.env links to it).\n"
                  "# Use these files OR the Quadlet units (llmstack up), not both for the same container.\n"
                  "# A 'network is being used' message on up is harmless: the network is shared with the others.\n"
                  + DUMP(doc))
            for svc, doc in service_compose(recipe, image, policy).items()}


# -------------------------------------------------------------- quadlet

ADMIN_LINE = "@ADMIN@"


def _unit(sections: list[tuple[str, list[tuple[str, str]]]], header: str) -> str:
    out = [f"# {header}", "# Generated by LayerSmith; installed by `llmstack install` (@LLMSTACK_DIR@ is filled in).", ""]
    for section, pairs in sections:
        out.append(f"[{section}]")
        out += [f"{key}={value}" for key, value in pairs]
        out.append("")
    return "\n".join(out)


def _container(name: str, unit: str, description: str, image: str, alias: str, extra: list[tuple[str, str]],
               after: list[str], autostart: bool, public: str = "",
               service: list[tuple[str, str]] | None = None) -> str:
    container = [("ContainerName", f"{name}-{alias}"), ("Image", image), ("Pull", "never"),
                 ("Network", f"{name}-internal.network"), ("NetworkAlias", alias),
                 ("NoNewPrivileges", "true"), ("DropCapability", "ALL"), *extra]
    if public:
        # llmstack install keeps @ADMIN@ lines with ADMIN_PORTS=yes in .env, and removes them otherwise.
        container.insert(4, (f"{ADMIN_LINE if public == 'admin' else ''}Network", f"{name}-public.network"))
    requires = [f"{name}-internal-network.service", *after]
    sections = [("Unit", [("Description", description), ("Wants", " ".join(requires)),
                          ("After", " ".join(requires))]),
                ("Container", container),
                ("Service", [("Restart", "always"), ("TimeoutStartSec", "1200"), *(service or [])])]
    if autostart:
        sections.append(("Install", [("WantedBy", "default.target")]))
    return _unit(sections, f"{unit}: {description}")


def quadlet(recipe: dict, image: str, policy=None) -> dict[str, str]:
    """Podman Quadlet units (Podman 5: Notify=healthy makes models start one after another)."""
    policy = _policy(policy)
    name = recipe["name"]
    bridges = ag_firewall.stack_interfaces(name)
    ca = [("Volume", f"{policy.internal_ca}:{CA_PATH}:ro")] if policy.internal_ca else []
    ca_env = [("Environment", f"{k}={v}") for k, v in _ca_env(policy).items()]
    images = {k: image_ref_of(v) for k, v in catalog.IMAGES.items()}
    units = {
        f"{name}-internal.network": _unit([("Unit", [("Description", "LLM stack internal network (no route out)")]),
                                           ("Network", [("NetworkName", f"{name}-internal"), ("Internal", "true"),
                                                        ("InterfaceName", bridges["internal"])])],
                                          "internal network"),
        f"{name}-public.network": _unit([("Unit", [("Description", "LLM stack published ports")]),
                                         ("Network", [("NetworkName", f"{name}-public"),
                                                      ("InterfaceName", bridges["public"])])], "published network"),
        f"{name}-webui-data.volume": _unit([("Volume", [("VolumeName", f"{name}-webui-data")])],
                                           "Open WebUI data: users, chats, settings"),
    }
    units[f"{name}-router.container"] = _container(
        name, "router", "vLLM Semantic Router v0.4.0", images["router"], "router",
        [("Exec", "/app/config/config.yaml"), ("WorkingDir", "/app"),
         *[("Environment", f"{k}={v}") for k, v in ag_components.env("semantic-router").items()], *ca_env, *ca,
         ("EnvironmentFile", "@LLMSTACK_DIR@/secrets/router.env"),
         ("Volume", "@LLMSTACK_DIR@/config/router:/app/config:ro,z"),
         ("Volume", "@LLMSTACK_MODELS_DIR@/router:/app/models:ro"),
         # Read-only model files are used as they are, without relabelling them for SELinux.
         ("SecurityLabelDisable", "true"),
         ("Ulimit", "nofile=65536:65536"),
         ("HealthCmd", shlex.join(ROUTER_HEALTH[1:])), ("HealthInterval", "15s"), ("HealthStartPeriod", "300s"),
         (f"{ADMIN_LINE}PublishPort", f"@ADMIN_BIND@:{P['router_api']}:{P['router_api']}")],
        [], True, "admin")
    units[f"{name}-envoy.container"] = _container(
        name, "envoy", "Envoy for the router", images["envoy"], "envoy",
        [("User", "101:101"), ("Entrypoint", "/usr/local/bin/envoy"),
         ("Exec", "-c /etc/envoy/envoy.yaml --log-level info"),
         ("Volume", "@LLMSTACK_DIR@/config/envoy/envoy.yaml:/etc/envoy/envoy.yaml:ro,z")],
        [f"{name}-router.service"], True)
    units[f"{name}-sync.container"] = _container(
        name, "sync", "Keeps the router to ready models", image, "sync",
        [("Entrypoint", "/usr/local/bin/llmstack-sync"), ("EnvironmentFile", "@LLMSTACK_DIR@/secrets/router.env"),
         ("Environment", "LLMSTACK_STACK=/stack/stack.yaml LLMSTACK_POLICY=/stack/routing-policy.yaml "
                         f"LLMSTACK_OUT=/out/config.yaml LLMSTACK_ROUTER=http://router:{P['router_api']}"),
         ("Volume", "@LLMSTACK_DIR@/stack.yaml:/stack/stack.yaml:ro,z"),
         ("Volume", "@LLMSTACK_DIR@/routing-policy.yaml:/stack/routing-policy.yaml:ro,z"),
         ("Volume", "@LLMSTACK_DIR@/tests:/stack/tests:ro,z"),
         ("Volume", "@LLMSTACK_DIR@/config/router:/out:z")],
        [f"{name}-router.service"], True)
    units[f"{name}-open-webui.container"] = _container(
        name, "open-webui", "Open WebUI", images["open-webui"], "open-webui",
        [*[("Environment", f"{k}={v}") for k, v in webui_env(recipe, policy).items()], *ca,
         ("EnvironmentFile", "@LLMSTACK_DIR@/secrets/webui.env"),
         ("Volume", f"{name}-webui-data.volume:/app/backend/data"),
         ("PublishPort", "@WEBUI_BIND@:@WEBUI_PORT@:8080"),
         ("HealthCmd", shlex.join(WEBUI_HEALTH[1:])), ("HealthInterval", "15s"), ("HealthStartPeriod", "120s")],
        [f"{name}-envoy.service"], True, "always")
    previous = None
    for model in recipe["models"]:
        devices = [("AddDevice", f"nvidia.com/gpu={g}") for g in model["gpus"]]
        after = [f"{name}-sync.service"] + ([f"{name}-{previous}.service"] if previous else [])
        units[f"{name}-{model['service']}.container"] = _container(
            name, model["service"], f"vLLM: {model['alias']} ({model['repo_id'] or model['local_path']})", image,
            model["service"],
            [*devices, ("SecurityLabelDisable", "true"),
             ("EnvironmentFile", f"@LLMSTACK_DIR@/config/models/{model['alias']}.env"),
             ("Volume", f"{_quadlet_model_mount(model)}:/models/{model['folder'] or model['alias']}:ro"),
             ("Volume", f"@LLMSTACK_CACHE_DIR@/{model['alias']}:/cache"),
             ("ShmSize", "16g" if model["tensor_parallel_size"] > 1 else "4g"),
             ("HealthCmd", shlex.join(VLLM_HEALTH[1:])), ("HealthInterval", "15s"),
             ("HealthStartPeriod", "@LLMSTACK_MODEL_START_SECONDS@s"), ("HealthRetries", "5"),
             # The unit is "started" only when the model answers: the next model starts after it.
             ("Notify", "healthy"),
             *([("Network", f"{name}-public.network"), ("PublishPort", f"127.0.0.1:{model['publish_port']}:8000")]
               if model["publish_port"] else [])],
            after, model["autostart"], service=[("TimeoutStartSec", "@LLMSTACK_MODEL_START_SECONDS@")])
        if model["autostart"]:
            previous = model["service"]
    if "prometheus" in recipe["components"]:
        units[f"{name}-prometheus-data.volume"] = _unit([("Volume", [("VolumeName", f"{name}-prometheus-data")])],
                                                         "Prometheus data")
        units[f"{name}-prometheus.container"] = _container(
            name, "prometheus", "Prometheus", images["prometheus"], "prometheus",
            [("Exec", "--config.file=/etc/prometheus/prometheus.yml --storage.tsdb.path=/prometheus "
                      "--storage.tsdb.retention.time=15d"),
             ("Volume", "@LLMSTACK_DIR@/config/prometheus/prometheus.yml:/etc/prometheus/prometheus.yml:ro,z"),
             ("Volume", f"{name}-prometheus-data.volume:/prometheus"),
             (f"{ADMIN_LINE}PublishPort", f"@ADMIN_BIND@:{P['prometheus']}:9090")],
            [f"{name}-router.service"], True, "admin")
    if "grafana" in recipe["components"]:
        units[f"{name}-grafana-data.volume"] = _unit([("Volume", [("VolumeName", f"{name}-grafana-data")])],
                                                      "Grafana data")
        units[f"{name}-grafana.container"] = _container(
            name, "grafana", "Grafana", images["grafana"], "grafana",
            [("Environment", " ".join(f"{k}={v}" for k, v in ag_components.env("grafana").items())), *ca_env, *ca,
             ("EnvironmentFile", "@LLMSTACK_DIR@/secrets/grafana.env"),
             ("Volume", "@LLMSTACK_DIR@/config/grafana/provisioning:/etc/grafana/provisioning:ro,z"),
             ("Volume", "@LLMSTACK_DIR@/config/grafana/dashboards:/var/lib/grafana/dashboards:ro,z"),
             ("Volume", f"{name}-grafana-data.volume:/var/lib/grafana"),
             (f"{ADMIN_LINE}PublishPort", f"@ADMIN_BIND@:{P['grafana']}:3000")],
            [f"{name}-prometheus.service"], True, "admin")
    if "dcgm-exporter" in recipe["components"]:
        units[f"{name}-dcgm-exporter.container"] = _container(
            name, "dcgm-exporter", "NVIDIA DCGM exporter", images["dcgm-exporter"], "dcgm-exporter",
            [("AddDevice", "nvidia.com/gpu=all"), ("SecurityLabelDisable", "true"),
             ("Environment", "DCGM_EXPORTER_COLLECTORS=/etc/dcgm-exporter/llmstack.csv"),
             ("Volume", "@LLMSTACK_DIR@/config/dcgm/llmstack.csv:/etc/dcgm-exporter/llmstack.csv:ro,z")],
            [], True)
    return units


def _quadlet_model_mount(model: dict) -> str:
    if model["local_path"]:
        return model["local_path"]
    return f"@LLMSTACK_MODELS_DIR@/{model['folder'] or model['alias']}"


# ---------------------------------------------------------------- files

def files(recipe: dict, image: str, image_id: str | None = None, resolved_images: dict | None = None,
          readme: str = "", policy=None, build_id: str | None = None,
          upload_url: str = "") -> dict[str, tuple[str, int]]:
    """{relative path: (content, mode)} of the deployment directory."""
    policy = _policy(policy)
    out: dict[str, tuple[str, int]] = {}

    def add(path: str, text: str, mode: int = 0o644) -> None:
        out[path] = (text, mode)

    add("README.md", readme)
    add(".env.example", env_example(recipe, policy))
    add("stack.yaml", stack_yaml(recipe, image))
    add("routing-policy.yaml", policy_yaml(recipe))
    add("models.tsv", models_tsv(recipe))
    add("images.tsv", images_tsv(recipe, image, image_id, resolved_images))
    add("compose.yaml", compose_yaml(recipe, image, policy))
    for svc, text in service_compose_files(recipe, image, policy).items():
        add(f"compose/{svc}.yaml", text)
    for unit, text in quadlet(recipe, image, policy).items():
        add(f"quadlet/{unit}", text)
    for model in recipe["models"]:
        add(f"config/models/{model['alias']}.env", model_env_file(model, recipe))
    add("config/router/config.yaml", routerconfig.render(recipe["stack"], recipe["policy"], []))
    add("config/envoy/envoy.yaml", envoy_yaml(recipe))
    if "prometheus" in recipe["components"]:
        add("config/prometheus/prometheus.yml", prometheus_yml(recipe))
    if "grafana" in recipe["components"]:
        add("config/grafana/provisioning/datasources/prometheus.yaml", GRAFANA_DATASOURCE)
        add("config/grafana/provisioning/dashboards/llmstack.yaml", GRAFANA_DASHBOARDS)
        add("config/grafana/dashboards/llmstack.json", json.dumps(grafana_dashboard(recipe), indent=2) + "\n")
    if "dcgm-exporter" in recipe["components"]:
        add("config/dcgm/llmstack.csv", DCGM_COUNTERS)
    add("tests/routing-suite.json", json.dumps({"auto_model": recipe["policy"]["auto_model"],
                                                "cases": catalog.ROUTING_SUITE}, indent=2, ensure_ascii=False) + "\n")
    add("bin/llmstack", (STACK_ASSETS / "llmstack").read_text(encoding="utf-8"), 0o755)
    # Strict Air-Gap: host firewall, NetworkPolicy, Air-Gap Validation, offline support per component.
    out.update(ag_stack.files(recipe, image, policy, build_id, upload_url))
    # Separate from the stack: setup.sh does not run it, and it needs Kubernetes and a host with internet.
    for path in sorted(MAAS_POC_ASSETS.rglob("*")):
        if path.is_file() and "__pycache__" not in path.parts:
            add(f"maas-poc/{path.relative_to(MAAS_POC_ASSETS)}", path.read_text(encoding="utf-8"),
                0o755 if path.suffix == ".sh" else 0o644)
    return out


def with_folders(recipe: dict, folders: dict[str, str]) -> dict:
    """The recipe with each shipped model's folder name on the GPU server (LayerSmith's model folder)."""
    for model in recipe["models"]:
        if model["source"] != "local":
            model["folder"] = folders.get(model["alias"]) or _default_folder(model)
    return recipe


def _default_folder(model: dict) -> str:
    return (model["repo_id"] or model["alias"]).split("/")[-1]


def write_tree(target: Path, tree: dict[str, tuple[str, int]]) -> list[str]:
    for path, (text, mode) in tree.items():
        destination = target / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(text, encoding="utf-8")
        destination.chmod(mode)
    return sorted(tree)
