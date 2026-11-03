"""LLM Inference Stack: pinned images, model facts, GPU profiles and the default routing policy.

Verified on the date in VERIFIED:

  * every image reference below against its registry (the digest is the
    multi-architecture index the tag pointed to);
  * vLLM Semantic Router v0.4.0 (2026-09-27, the latest stable release): the
    router image runs `/app/start-router.sh` -> `router -config=... -port=50051
    -enable-api=true` (ExtProc gRPC on 50051, management API on 8080, metrics
    on 9190). Its CLI, `vllm-sr serve`, puts Envoy v1.35.3 in front of it in
    the "split" topology and generates Envoy routes on the `x-selected-model`
    header the router sets; LayerSmith generates the same shape. The config
    schema is canonical v0.3 (`vllm-sr config validate`, vllm-sr 0.4.0);
  * the router's Vela models are pinned to the revisions in its own model
    registry (src/semantic-router/pkg/config/registry.go at v0.4.0);
  * Open WebUI v0.12.5 environment variables against its backend source
    (open_webui/config.py and env.py at that tag);
  * model facts (layers, KV heads, head size, context length, weight size,
    licence, chat template) from each model's config.json, tokenizer_config.json
    and the Hugging Face API;
  * vLLM v0.32.0 engine arguments and parser names (vllm/engine/arg_utils.py,
    vllm/reasoning, vllm/tool_parsers at that tag).

The vLLM image itself is not listed here: the stack builds it from the AI/ML
template's verified vLLM base (aiml.catalog, v0.32.0, CUDA 13.0.2).
"""

VERIFIED = "2026-11-03"

PROFILE = {
    "id": "llm-stack",
    "name": "LLM Inference Stack",
    "version": 1,
    "description": "Open WebUI, vLLM Semantic Router and several vLLM model servers as one self-hosted stack "
                   "for Podman or Docker on NVIDIA GPUs: pick models, press Build, carry it to an air-gapped "
                   "GPU server and chat with automatic model selection.",
}

SOURCES = {
    "semantic-router": "https://github.com/vllm-project/semantic-router/releases/tag/v0.4.0",
    "semantic-router-docs": "https://vllm-sr.ai/docs/",
    "open-webui": "https://github.com/open-webui/open-webui/releases/tag/v0.12.5",
    "open-webui-env": "https://docs.openwebui.com/getting-started/env-configuration",
    "vllm-serve": "https://docs.vllm.ai/en/latest/cli/serve.html",
    "vllm-metrics": "https://docs.vllm.ai/en/latest/design/metrics.html",
    "envoy": "https://www.envoyproxy.io/docs/envoy/v1.35.3/",
    "dcgm-exporter": "https://github.com/NVIDIA/dcgm-exporter",
}

#: Images the stack runs besides the vLLM image LayerSmith builds. `required`
#: ones are always part of the stack; the others only when chosen.
IMAGES = {
    "router": {
        "label": "vLLM Semantic Router", "version": "v0.4.0", "required": True,
        "image": "ghcr.io/vllm-project/semantic-router/vllm-sr", "tag": "v0.4.0",
        "digest": "sha256:f6037c06796d6b6f678b2289b4fd618c6fa22b1487b276241f9382f9557ac690",
        "compressed_gb": 1.01, "licence": "Apache-2.0",
        "purpose": "Chooses the model for each request (ExtProc service behind Envoy)",
    },
    "envoy": {
        "label": "Envoy proxy", "version": "v1.35.3", "required": True,
        "image": "docker.io/envoyproxy/envoy", "tag": "v1.35.3",
        "digest": "sha256:4d496918618a7ebd6c71ae8285e31ebff092f3a0a5ad642d50decf4a54eb2456",
        "compressed_gb": 0.06, "licence": "Apache-2.0",
        "purpose": "The router's data plane: OpenAI-compatible listener, one upstream per model",
    },
    "open-webui": {
        "label": "Open WebUI", "version": "v0.12.5", "required": True,
        "image": "ghcr.io/open-webui/open-webui", "tag": "v0.12.5",
        "digest": "sha256:03443b8de6b617da9d900edd09b4bf1cb0ddbfdcba6afb42c548336a0b821ded",
        "compressed_gb": 1.64, "licence": "Open WebUI License (BSD-3-Clause based, branding clause)",
        "purpose": "Chat interface: model choice, history, multi-model comparison",
    },
    "prometheus": {
        "label": "Prometheus", "version": "v3.15.1", "required": False,
        "image": "docker.io/prom/prometheus", "tag": "v3.15.1",
        "digest": "sha256:fa3302279710be2f21a8301ec17a8b4f2301fd829bd113839b3b6b02b6f191a2",
        "compressed_gb": 0.11, "licence": "Apache-2.0",
        "purpose": "Scrapes vLLM, router and GPU metrics",
    },
    "grafana": {
        "label": "Grafana", "version": "13.2.5", "required": False,
        "image": "docker.io/grafana/grafana", "tag": "13.2.5",
        "digest": "sha256:9f7aa1e1e3246aade5792d35a738049f7f32f89cd51d1956cf426a4e86268a84",
        "compressed_gb": 0.49, "licence": "AGPL-3.0",
        "purpose": "Dashboard for routing, model use, latency and GPUs",
    },
    "dcgm-exporter": {
        "label": "NVIDIA DCGM exporter", "version": "4.6.1-4.8.4", "required": False,
        "image": "nvcr.io/nvidia/k8s/dcgm-exporter", "tag": "4.6.1-4.8.4",
        "digest": "sha256:148b0c025e5f2850256816fa33754fbf4733b7a086697a95613fc0ba3db5b003",
        "compressed_gb": 0.06, "licence": "Apache-2.0",
        "purpose": "GPU memory, utilisation, temperature and power for Prometheus",
    },
}

#: Router-side models (Vela 1.0, Apache-2.0), at the revisions router v0.4.0
#: pins. Only the safetensors weights and top-level files are needed: the
#: router runs them with Candle on CPU.
ROUTER_MODELS = {
    "domain": {"repo_id": "llm-semantic-router/Vela-1.0-Encoder-307M-Domain",
               "revision": "f6354f54adcf38770f635ad903be2b00577f6c11",
               "folder": "Vela-1.0-Encoder-307M-Domain", "size_gb": 1.27, "licence": "apache-2.0",
               "purpose": "Domain classifier (14 MMLU domains, multilingual mmBERT encoder)"},
    "embedding": {"repo_id": "llm-semantic-router/Vela-1.0-Encoder-307M-Embedding",
                  "revision": "1e57cebf5a7b7fec6e6973f05bbca97c5cca4436",
                  "folder": "Vela-1.0-Encoder-307M-Embedding", "size_gb": 1.26, "licence": "apache-2.0",
                  "purpose": "Multilingual embeddings for example and complexity matching"},
}

ROLES = {
    "general": {"label": "General", "purpose": "Everyday questions and conversation"},
    "coding": {"label": "Coding", "purpose": "Python, Bash, Ansible and other programming"},
    "reasoning": {"label": "Reasoning", "purpose": "Complex technical problems and logic"},
    "math": {"label": "Mathematics", "purpose": "Calculation, algebra, proofs"},
    "fast": {"label": "Fast / Lightweight", "purpose": "Short, simple questions"},
}

#: Models the wizard offers by name. Facts from config.json at the revision
#: noted; `weights_gb` is the safetensors total in GB (10^9). Any other open
#: model can be entered by id; its facts are then read from Hugging Face.
MODELS = {
    "qwen3-8b": {"repo_id": "Qwen/Qwen3-8B", "role": "general", "params": "8B", "dtype": "bfloat16",
                 "quant": None, "weights_gb": 16.38, "layers": 36, "kv_heads": 8, "head_dim": 128,
                 "context": 40960, "licence": "apache-2.0", "reasoning_parser": "qwen3", "tool_parser": "hermes",
                 "note": "Hybrid thinking model; the qwen3 reasoning parser separates its <think> part."},
    "qwen2.5-coder-7b-instruct": {"repo_id": "Qwen/Qwen2.5-Coder-7B-Instruct", "role": "coding", "params": "7B",
                                  "dtype": "bfloat16", "quant": None, "weights_gb": 15.23, "layers": 28,
                                  "kv_heads": 4, "head_dim": 128, "context": 32768, "licence": "apache-2.0",
                                  "reasoning_parser": None, "tool_parser": "hermes", "note": ""},
    "deepseek-r1-distill-qwen-7b": {"repo_id": "deepseek-ai/DeepSeek-R1-Distill-Qwen-7B", "role": "reasoning",
                                    "params": "7B", "dtype": "bfloat16", "quant": None, "weights_gb": 15.23,
                                    "layers": 28, "kv_heads": 4, "head_dim": 128, "context": 131072,
                                    "licence": "mit", "reasoning_parser": "deepseek_r1", "tool_parser": None,
                                    "note": "Always reasons first; slower but stronger on multi-step problems."},
    "qwen2.5-math-7b-instruct": {"repo_id": "Qwen/Qwen2.5-Math-7B-Instruct", "role": "math", "params": "7B",
                                 "dtype": "bfloat16", "quant": None, "weights_gb": 15.23, "layers": 28,
                                 "kv_heads": 4, "head_dim": 128, "context": 4096, "licence": "apache-2.0",
                                 "reasoning_parser": None, "tool_parser": None,
                                 "note": "Context is 4096 tokens: longer requests are never routed to it."},
    "qwen2.5-0.5b-instruct": {"repo_id": "Qwen/Qwen2.5-0.5B-Instruct", "role": "fast", "params": "0.5B",
                              "dtype": "bfloat16", "quant": None, "weights_gb": 0.99, "layers": 24, "kv_heads": 2,
                              "head_dim": 64, "context": 32768, "licence": "apache-2.0", "reasoning_parser": None,
                              "tool_parser": "hermes", "note": ""},
    # Quantised alternatives for small GPUs (Qwen's own AWQ releases; vLLM picks the AWQ kernels itself).
    "qwen3-8b-awq": {"repo_id": "Qwen/Qwen3-8B-AWQ", "role": "general", "params": "8B", "dtype": "float16",
                     "quant": "awq", "weights_gb": 6.10, "layers": 36, "kv_heads": 8, "head_dim": 128,
                     "context": 40960, "licence": "apache-2.0", "reasoning_parser": "qwen3", "tool_parser": "hermes",
                     "note": "4-bit AWQ of Qwen3-8B: fits next to a small model on a 16 GB GPU."},
    "qwen2.5-coder-7b-instruct-awq": {"repo_id": "Qwen/Qwen2.5-Coder-7B-Instruct-AWQ", "role": "coding",
                                      "params": "7B", "dtype": "float16", "quant": "awq", "weights_gb": 5.57,
                                      "layers": 28, "kv_heads": 4, "head_dim": 128, "context": 32768,
                                      "licence": "apache-2.0", "reasoning_parser": None, "tool_parser": "hermes",
                                      "note": "4-bit AWQ of the coder model for 16 GB GPUs."},
}
BY_REPO = {entry["repo_id"]: key for key, entry in MODELS.items()}

#: Parser names vLLM v0.32.0 registers (vllm/reasoning/__init__.py, vllm/tool_parsers/__init__.py).
REASONING_PARSERS = (
    "cohere_command3", "cohere_command4", "deepseek_r1", "deepseek_v3", "deepseek_v4", "deepseek_v41", "ernie45",
    "gemma4", "glm45", "glm47", "granite", "granite_thinking_parser", "hf", "holo2", "hunyuan_a13b", "hy_v3", "hy_v4",
    "inkling", "k2_horizon", "kimi_k2", "kimi_k3", "ling3", "mimo", "minicpmv", "minimax_m2",
    "minimax_m2_append_think", "minimax_m3", "mistral", "muse_glimmer", "nemotron_v3", "olmo3", "openai_gptoss",
    "plamo3", "poolside_v1", "qwen3", "seed_oss", "step3", "step3p5")
TOOL_PARSERS = (
    "apertus", "cohere_command3", "cohere_command4", "deepseek_v3", "deepseek_v31", "deepseek_v32", "deepseek_v4",
    "deepseek_v41", "dots", "ernie45", "functiongemma", "gemma4", "gigachat3", "glm45", "glm47", "granite",
    "granite4", "hermes", "hf", "hunyuan_a13b", "hy_v3", "hy_v4", "inkling", "internlm", "jamba", "k2_horizon",
    "kimi_k2", "kimi_k3", "lfm2", "ling3", "llama3_json", "llama4_json", "llama4_pythonic", "longcat", "mimo",
    "minicpm5", "minimax_m2", "minimax_m3", "mistral", "muse_glimmer", "olmo3", "openai", "phi4_mini_json", "plamo3",
    "poolside_v1", "pythonic", "qwen3_coder", "qwen3_json", "qwen3_xml", "seed_oss", "step3", "step3p5", "xlam")
DTYPES = ("auto", "bfloat16", "float16")
QUANTIZATIONS = (None, "awq", "awq_marlin", "gptq", "gptq_marlin", "fp8", "compressed-tensors", "bitsandbytes")
KV_CACHE_DTYPES = ("auto", "fp8")

#: Estimates, not measurements: what one vLLM process needs besides weights
#: and KV cache (CUDA context, activations at the profiling batch, CUDA graphs).
OVERHEAD_GIB = 1.6
TP_OVERHEAD_GIB = 0.5
#: Leave this much of every GPU to the driver and anything else on it.
MAX_GPU_FRACTION = 0.94
WARN_GPU_FRACTION = 0.90

#: GPU profiles: what the wizard starts from. `memory_gib` is per GPU as
#: nvidia-smi reports it (H200 NVL: 143771 MiB).
PROFILES = {
    "lightweight": {
        "label": "Lightweight (one smaller GPU, e.g. 16 GB)",
        "gpu": "NVIDIA GPU with 16 GB", "gpu_count": 1, "memory_gib": 15.6,
        "description": "Start with a small model. Configure all five roles, but run only what fits: switch a model "
                       "on by stopping another. Quantised models stand in for the larger ones.",
        "models": [
            {"key": "qwen2.5-0.5b-instruct", "alias": "fast", "roles": ["fast"], "autostart": True,
             "gpu_memory_gib": 4.0, "max_model_len": 16384, "max_num_seqs": 32},
            {"key": "qwen3-8b-awq", "alias": "general", "roles": ["general", "reasoning", "math"],
             "autostart": True, "gpu_memory_gib": 9.5, "max_model_len": 8192, "max_num_seqs": 16},
            {"key": "qwen2.5-coder-7b-instruct-awq", "alias": "coding", "roles": ["coding"], "autostart": False,
             "gpu_memory_gib": 9.5, "max_model_len": 8192, "max_num_seqs": 16},
        ],
    },
    "h200": {
        "label": "H200 / multi-model (NVIDIA H200 NVL, about 141 GB)",
        "gpu": "NVIDIA H200 NVL", "gpu_count": 1, "memory_gib": 140.4,
        "description": "Every role on its own model, all running at once, each with an explicit share of GPU "
                       "memory. Add GPUs for more models or tensor parallelism.",
        "models": [
            {"key": "qwen3-8b", "alias": "general", "roles": ["general"], "autostart": True,
             "gpu_memory_gib": 30.0, "max_model_len": 32768, "max_num_seqs": 64},
            {"key": "qwen2.5-coder-7b-instruct", "alias": "coding", "roles": ["coding"], "autostart": True,
             "gpu_memory_gib": 28.0, "max_model_len": 32768, "max_num_seqs": 64},
            {"key": "deepseek-r1-distill-qwen-7b", "alias": "reasoning", "roles": ["reasoning"], "autostart": True,
             "gpu_memory_gib": 32.0, "max_model_len": 32768, "max_num_seqs": 48},
            {"key": "qwen2.5-math-7b-instruct", "alias": "math", "roles": ["math"], "autostart": True,
             "gpu_memory_gib": 18.0, "max_model_len": 4096, "max_num_seqs": 64},
            {"key": "qwen2.5-0.5b-instruct", "alias": "fast", "roles": ["fast"], "autostart": True,
             "gpu_memory_gib": 6.0, "max_model_len": 32768, "max_num_seqs": 128},
        ],
    },
}
DEFAULT_PROFILE = "h200"
RUNTIMES = {"podman": "Podman with Quadlet (systemd) and NVIDIA CDI", "docker": "Docker Compose with the NVIDIA "
                                                                             "Container Toolkit"}
DEFAULT_RUNTIME = "podman"
COMPONENTS = {"prometheus": "Prometheus (metrics)", "grafana": "Grafana dashboard (needs Prometheus)",
              "dcgm-exporter": "GPU metrics exporter (DCGM, needs Prometheus)"}
DEFAULT_COMPONENTS = ["prometheus", "grafana"]
MAX_MODELS = 12
MAX_GPUS = 8

#: Ports inside the stack network; only Open WebUI is published by default.
PORTS = {"webui": 3000, "router_api": 8080, "router_metrics": 9190, "listener": 8899, "vllm": 8000,
         "prometheus": 9090, "grafana": 3001, "dcgm": 9400}

#: The routing policy a new stack starts with. Examples are in Norwegian and
#: English: the embedding model is multilingual, and matching is semantic
#: similarity to these, not keyword lookup. Keywords only add certainty for
#: names a classifier cannot know (tools, file formats).
DEFAULT_POLICY = {
    "version": 1,
    "auto_model": "vllm-sr/auto",
    "default_role": "general",
    "fallback_roles": ["general", "reasoning", "coding", "fast", "math"],
    "routes": [
        {"name": "coding", "role": "coding", "priority": 400,
         "description": "Programming, scripts, configuration and debugging",
         "domains": ["computer science"],
         "keywords": ["python", "bash", "ansible", "playbook", "shell script", "dockerfile", "containerfile",
                      "kubernetes", "terraform", "regex", "stack trace", "traceback", "sql", "javascript",
                      "typescript", "golang", "rust", "kodefeil", "skript", "funksjon"],
         "examples": ["Write a Python function that parses a CSV file",
                      "Fix this bash script, it fails with permission denied",
                      "Lag en Ansible-playbook som installerer nginx",
                      "Skriv et Python-skript som leser en JSON-fil",
                      "Hvorfor gir denne koden en feilmelding?",
                      "Refactor this class and add unit tests",
                      "Explain what this regular expression does"],
         "example_threshold": 0.62, "fallback_roles": ["general", "reasoning"]},
        {"name": "math", "role": "math", "priority": 350,
         "description": "Calculation, algebra, equations and proofs",
         "domains": ["math"],
         "keywords": ["integral", "derivative", "derivert", "likning", "ligning", "equation"],
         "examples": ["Solve the equation 3x + 7 = 22",
                      "Løs likningen x^2 - 5x + 6 = 0",
                      "Regn ut integralet av x*sin(x)",
                      "Prove that the square root of 2 is irrational",
                      "Hva er sannsynligheten for å få to seksere med to terninger?"],
         "example_threshold": 0.62, "max_input_tokens": 3000, "fallback_roles": ["reasoning", "general"]},
        # Above coding, but only when the request is hard as well: "analyse why this service times out" is a
        # reasoning task even though its domain is computer science; "write a function" is not.
        {"name": "reasoning", "role": "reasoning", "priority": 450, "require_complexity": True,
         "description": "Multi-step technical problems, analysis and logic",
         "keywords": ["step by step", "steg for steg", "root cause", "rotårsak", "trade-off", "avveining"],
         "examples": ["Analyse the root cause of this intermittent failure and propose a fix",
                      "Compare these three architectures and justify the trade-offs",
                      "Resonner deg fram til svaret steg for steg",
                      "Finn feilen i dette logiske argumentet",
                      "Design a migration plan with rollback for a production database"],
         "example_threshold": 0.6,
         "complexity": {"hard": ["build a rigorous step-by-step argument", "root-cause analysis of a complex failure",
                                 "compare several approaches and justify the trade-offs",
                                 "lag en grundig plan med risikovurdering",
                                 "analyser problemet og begrunn hvert steg"],
                        "easy": ["short direct answer", "quick definition", "simple rewrite",
                                 "kort svar", "enkel forklaring"],
                        "threshold": 0.12},
         "use_reasoning": True, "fallback_roles": ["general"]},
        {"name": "simple", "role": "fast", "priority": 100,
         "description": "Short, simple questions and small talk",
         "examples": ["Hi, how are you?", "Hei, hvordan går det?", "What is the capital of France?",
                      "Hva er hovedstaden i Norge?", "Translate 'thank you' to German",
                      "Hvor mange dager er det i en uke?", "Give me a synonym for happy"],
         "example_threshold": 0.66, "max_input_tokens": 400, "fallback_roles": ["general"]},
    ],
}

#: Questions the stack's routing test sends, with the route each should take
#: (`llmstack test-routing` and the integration test).
ROUTING_SUITE = [
    {"prompt": "Write a Python function that returns the n-th Fibonacci number.", "expect": "coding", "lang": "en"},
    {"prompt": "Lag en Ansible-playbook som oppretter en bruker og legger til SSH-nøkkelen.", "expect": "coding",
     "lang": "no"},
    {"prompt": "My bash script exits with 'unbound variable' on line 12. How do I fix it?", "expect": "coding",
     "lang": "en"},
    {"prompt": "Løs likningen 2x^2 - 8x + 6 = 0 og vis utregningen.", "expect": "math", "lang": "no"},
    {"prompt": "What is the derivative of x^3 * ln(x)?", "expect": "math", "lang": "en"},
    {"prompt": "Compare event sourcing and CRUD for an order system, analyse the trade-offs step by step and "
               "recommend one.", "expect": "reasoning", "lang": "en"},
    {"prompt": "Analyser steg for steg hvorfor en tjeneste kan få sporadiske tidsavbrudd under last, og foreslå "
               "en plan for å finne rotårsaken.", "expect": "reasoning", "lang": "no"},
    {"prompt": "Hei! Hvordan går det?", "expect": "simple", "lang": "no"},
    {"prompt": "What is the capital of Japan?", "expect": "simple", "lang": "en"},
    {"prompt": "Kan du skrive et kort dikt om høsten i Bergen?", "expect": "default", "lang": "no"},
    {"prompt": "Give me some ideas for a team-building day in the autumn.", "expect": "default", "lang": "en"},
]


class LlmStackError(ValueError):
    """A stack request that cannot be built, with a message for the user."""
