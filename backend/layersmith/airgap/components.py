"""Offline settings of every component LayerSmith builds or ships, and what remains external.

Each entry was checked against the source of the exact version LayerSmith pins
(VERIFIED). Only settings the program really reads are listed; where a
variable is read by a bundled library rather than the program itself, the
note says which. Nothing is guessed: a component with an external dependency
that cannot be turned off says so in `remaining`, and its `offline` level is
"partial", never "full".

offline levels:
  full     no external connection once these settings are applied
  partial  works offline, but something external remains (listed); the host
           firewall blocks it and Air-Gap Validation looks for it
  none     cannot run without an external service (none so far)
  n/a      not part of any LayerSmith stack yet; settings listed for when it is
"""

from __future__ import annotations

VERIFIED = "2026-11-03"

HF_OFFLINE = {
    # huggingface_hub / transformers / datasets: never contact the Hub, no telemetry.
    "HF_HUB_OFFLINE": "1",
    "TRANSFORMERS_OFFLINE": "1",
    "HF_DATASETS_OFFLINE": "1",
    "HF_HUB_DISABLE_TELEMETRY": "1",
}

COMPONENTS: dict[str, dict] = {
    "vllm": {
        "label": "vLLM", "version": "v0.32.0", "offline": "full",
        "source": "vllm/envs.py and vllm/usage/usage_lib.py at v0.32.0",
        "env": {
            # usage_lib.is_usage_stats_enabled(): any of the three turns off reporting to stats.vllm.ai
            "VLLM_NO_USAGE_STATS": "1",
            "VLLM_DO_NOT_TRACK": "1",
            "DO_NOT_TRACK": "1",
            # default already False; set so a changed image default cannot switch to modelscope.cn
            "VLLM_USE_MODELSCOPE": "False",
            **HF_OFFLINE,
        },
        "disabled": ["usage statistics (stats.vllm.ai)", "Hugging Face Hub downloads and lookups",
                     "ModelScope downloads"],
        "remaining": [],
        "notes": ["Models are served from a local path (/models/<folder>); llmstack-serve refuses to start when "
                  "config.json is missing instead of letting vLLM look the name up on the Hub."],
    },
    "open-webui": {
        "label": "Open WebUI", "version": "v0.12.5", "offline": "partial",
        "source": "backend/open_webui/env.py, config.py and main.py at v0.12.5",
        "env": {
            "OFFLINE_MODE": "true",                     # env.py: sets HF_HUB_OFFLINE, turns off the version check
            "ENABLE_VERSION_UPDATE_CHECK": "false",     # main.py /api/version/updates -> api.github.com
            "HF_HUB_OFFLINE": "1",
            "RAG_EMBEDDING_MODEL_AUTO_UPDATE": "false",
            "RAG_RERANKING_MODEL_AUTO_UPDATE": "false",
            "WHISPER_MODEL_AUTO_UPDATE": "false",
            "ENABLE_COMMUNITY_SHARING": "false",
            "ENABLE_OLLAMA_API": "false",
            "ENABLE_WEB_SEARCH": "false",
            "ENABLE_IMAGE_GENERATION": "false",
            "ENABLE_IMAGE_EDIT": "false",
            "ENABLE_DIRECT_CONNECTIONS": "false",       # browsers adding their own (external) API endpoints
            "ENABLE_GOOGLE_DRIVE_INTEGRATION": "false",
            "ENABLE_ONEDRIVE_INTEGRATION": "false",
            "ENABLE_PIP_INSTALL_FRONTMATTER_REQUIREMENTS": "false",  # tools/functions pip-installing at runtime
            "ENABLE_OAUTH_SIGNUP": "false",
            "ENABLE_USER_WEBHOOKS": "false",
            "ENABLE_OTEL": "false",
            # Read by bundled libraries, not Open WebUI itself: ChromaDB's telemetry and Scarf.
            "ANONYMIZED_TELEMETRY": "false",
            "SCARF_NO_ANALYTICS": "true",
            "DO_NOT_TRACK": "true",
        },
        "strict_env": {
            # Pyodide runs in the browser and can fetch packages that are not bundled.
            "ENABLE_CODE_INTERPRETER": "false",
            "ENABLE_CODE_EXECUTION": "false",
        },
        "disabled": ["version check (api.github.com)", "Hugging Face downloads", "community sharing",
                     "web search", "image generation", "direct connections", "Google Drive / OneDrive",
                     "runtime pip installs of tools", "OpenTelemetry", "Ollama", "code interpreter (strict)"],
        "remaining": [
            "WEBUI_FAVICON_URL is the constant https://openwebui.com/favicon.png (branding protected by its "
            "licence, not changeable). Air-Gap Validation checks whether the served pages reference it.",
            "Connections an administrator adds later in Admin Settings are not limited by configuration; "
            "the host firewall blocks any that point outside the internal networks.",
            "CUSTOM_NAME must stay unset: config.py then fetches api.openwebui.com at start.",
        ],
        "notes": ["These values seed the configuration at first start; later Admin Settings changes are kept "
                  "in its database (ENABLE_PERSISTENT_CONFIG)."],
    },
    "semantic-router": {
        "label": "vLLM Semantic Router", "version": "v0.4.0", "offline": "full",
        "source": "src/semantic-router/pkg/config/canonical_defaults.go, canonical_global.go, cmd/main.go at v0.4.0",
        "env": {"HF_HUB_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1"},
        "config": {
            # The default global config has OTLP tracing ON (to vllm-sr-jaeger:4317) and a sparse override
            # is unmarshalled onto it, so it must be switched off explicitly.
            "global.services.observability.tracing.enabled": False,
        },
        "disabled": ["OpenTelemetry tracing (on by default)", "model downloads (models pre-installed, pinned)"],
        "remaining": [],
        "notes": ["Router models are installed with Hugging Face download metadata, so the pinned revisions "
                  "are accepted offline (modeldownload: exact pinned snapshot reused offline)."],
    },
    "envoy": {
        "label": "Envoy", "version": "v1.35.3", "offline": "full", "source": "Envoy has no telemetry",
        "env": {}, "disabled": [], "remaining": [],
        "notes": ["Upstreams are DNS names on the internal network only."],
    },
    "prometheus": {
        "label": "Prometheus", "version": "v3.15.1", "offline": "full", "source": "Prometheus has no telemetry",
        "env": {}, "disabled": [], "remaining": [], "notes": ["Scrape targets are internal service names."],
    },
    "grafana": {
        "label": "Grafana", "version": "13.2.5", "offline": "full",
        "source": "conf/defaults.ini at v13.2.5 (GF_<SECTION>_<KEY> overrides)",
        "env": {
            "GF_ANALYTICS_REPORTING_ENABLED": "false",
            "GF_ANALYTICS_CHECK_FOR_UPDATES": "false",
            "GF_ANALYTICS_CHECK_FOR_PLUGIN_UPDATES": "false",
            "GF_ANALYTICS_FEEDBACK_LINKS_ENABLED": "false",
            "GF_NEWS_NEWS_FEED_ENABLED": "false",
            "GF_SECURITY_DISABLE_GRAVATAR": "true",
            "GF_SNAPSHOTS_EXTERNAL_ENABLED": "false",   # snapshots.raintank.io
            "GF_PLUGINS_PREINSTALL_DISABLED": "true",
            "GF_PLUGINS_PREINSTALL_AUTO_UPDATE": "false",
            "GF_PLUGINS_PUBLIC_KEY_RETRIEVAL_DISABLED": "true",
            "GF_PLUGINS_PLUGIN_ADMIN_ENABLED": "false",  # plugin catalogue on grafana.com
            "GF_CLOUD_MIGRATION_ENABLED": "false",
        },
        "disabled": ["usage reporting", "update checks", "news feed", "Gravatar", "external snapshots",
                     "plugin preinstall, catalogue and key retrieval", "cloud migration"],
        "remaining": [],
        "notes": [],
    },
    "dcgm-exporter": {
        "label": "NVIDIA DCGM exporter", "version": "4.6.1-4.8.4", "offline": "full",
        "source": "no external connections", "env": {}, "disabled": [], "remaining": [], "notes": [],
    },
    "llmstack-sync": {
        "label": "llmstack-sync / llmstack tools (LayerSmith)", "version": "LayerSmith", "offline": "full",
        "source": "LayerSmith source", "env": {**HF_OFFLINE, "DO_NOT_TRACK": "1"}, "disabled": [],
        "remaining": [], "notes": ["Talks only to the router and vLLM servers by service name."],
    },
    "layersmith": {
        "label": "LayerSmith itself", "version": "this build", "offline": "full",
        "source": "LayerSmith source",
        "env": {}, "disabled": ["public registry pulls (internal registry or local images only)",
                                "Hugging Face downloads unless LAYERSMITH_HF_ENDPOINT is internal",
                                "upstream tag lookups on Docker Hub / nvcr.io",
                                "external URLs in builds (stopped before the build starts)"],
        "remaining": [], "notes": ["The web UI loads no external fonts, scripts or styles."],
    },
    "python": {
        "label": "Python / pip (any image)", "version": "-", "offline": "full", "source": "pip documentation",
        "env": {"PIP_DISABLE_PIP_VERSION_CHECK": "1", "DO_NOT_TRACK": "1"}, "disabled": ["pip self-version check"],
        "remaining": [], "notes": ["pip installs at build time go to the internal index (PIP_INDEX_URL)."],
    },
    "node": {
        "label": "Node.js / npm (any image)", "version": "-", "offline": "full", "source": "npm config",
        "env": {"NPM_CONFIG_UPDATE_NOTIFIER": "false", "NO_UPDATE_NOTIFIER": "1", "DO_NOT_TRACK": "1"},
        "disabled": ["npm update notifier"], "remaining": [],
        "notes": ["npm installs at build time go to the internal registry (npm_config_registry)."],
    },
    "qdrant": {
        "label": "Qdrant", "version": "v1.20.0", "offline": "n/a",
        "source": "config/config.yaml (telemetry_disabled: false by default)",
        "env": {"QDRANT__TELEMETRY_DISABLED": "true"}, "disabled": ["usage telemetry"], "remaining": [],
        "notes": ["Not part of a LayerSmith stack yet; applied automatically once it is."],
    },
    "postgresql": {
        "label": "PostgreSQL", "version": "-", "offline": "n/a", "source": "no telemetry", "env": {},
        "disabled": [], "remaining": [], "notes": ["Not part of a LayerSmith stack yet."],
    },
    "redis": {
        "label": "Redis / Valkey", "version": "-", "offline": "n/a", "source": "no telemetry", "env": {},
        "disabled": [], "remaining": [], "notes": ["Not part of a LayerSmith stack yet."],
    },
    "mcp": {
        "label": "MCP servers", "version": "-", "offline": "n/a", "source": "-", "env": {"DO_NOT_TRACK": "1"},
        "disabled": [], "remaining": ["Each MCP server must be reviewed on its own: many exist only to call "
                                      "an external API."],
        "notes": ["Not part of a LayerSmith stack yet."],
    },
}

#: Which component each LLM stack service is.
STACK_SERVICES = {"router": "semantic-router", "envoy": "envoy", "sync": "llmstack-sync",
                  "open-webui": "open-webui", "prometheus": "prometheus", "grafana": "grafana",
                  "dcgm-exporter": "dcgm-exporter"}


def _all() -> dict[str, dict]:
    from layersmith import scanners

    return {**COMPONENTS, **scanners.airgap_components()}


def env(component: str, strict: bool = False) -> dict[str, str]:
    entry = _all()[component]
    out = dict(entry.get("env") or {})
    if strict:
        out.update(entry.get("strict_env") or {})
    return out


def describe(strict: bool = False) -> list[dict]:
    rows = []
    for key, entry in _all().items():
        rows.append({"id": key, "label": entry["label"], "version": entry["version"], "offline": entry["offline"],
                     "source": entry["source"], "env": env(key, strict), "flags": entry.get("flags", []),
                     "config": entry.get("config", {}), "disabled": entry["disabled"],
                     "remaining": entry["remaining"], "notes": entry.get("notes", [])})
    return rows


def not_fully_offline(ids=None) -> list[dict]:
    entries = _all()
    ids = list(ids) if ids is not None else list(entries)
    return [{"id": i, "label": entries[i]["label"], "offline": entries[i]["offline"],
             "remaining": entries[i]["remaining"]}
            for i in ids if entries[i]["offline"] in ("partial", "none")]
