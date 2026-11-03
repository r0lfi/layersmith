"""Turn an LLM Inference Stack request into everything a build, the wizard and the bundle need.

A project stores only the request (spec.aiml.stack): profile, runtime,
models, routing policy and optional components. It is resolved again by
whichever LayerSmith builds it, like the other templates.

The memory plan is an estimate from published model facts, not a
measurement: per vLLM process, weights (divided by tensor parallelism) plus a
fixed overhead plus the KV cache that is left in the process's share of the
GPU. vLLM pre-allocates that share (`--gpu-memory-utilization` is a fraction
of the whole GPU, per process), so the plan checks two different things:

  * every *configured* model can start on its GPUs on its own, and holds at
    least one sequence of `max_model_len` tokens in its KV cache;
  * the models that *start automatically* fit together, GPU by GPU.

A model that is configured but not started costs no GPU memory; starting it
later is checked by `llmstack model start` against the running ones.
"""

from __future__ import annotations

import copy
import re

from layersmith.llmstack import catalog, routerconfig
from layersmith.llmstack.catalog import LlmStackError

REQUEST_KEYS = {"profile", "runtime", "name", "gpu_count", "gpu_memory_gib", "models", "policy", "components",
                "admin_ports", "webui_port"}
MODEL_KEYS = {"alias", "roles", "source", "catalog_key", "repo_id", "revision", "local_path", "facts", "autostart",
              "gpus", "gpu_memory_gib", "dtype", "quantization", "kv_cache_dtype", "max_model_len", "max_num_seqs",
              "max_num_batched_tokens", "tensor_parallel_size", "publish_port", "tool_parser",
              "reasoning_parser", "trust_remote_code", "enable_prefix_caching"}
FACT_KEYS = {"weights_gb", "layers", "kv_heads", "head_dim", "context", "licence", "dtype", "quant", "params"}
SOURCES = ("catalog", "hf", "local")
NAME_RE = re.compile(r"^[a-z][a-z0-9-]{1,23}$")
LOCAL_PATH_RE = re.compile(r"^/[A-Za-z0-9._/-]{1,250}$")
REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,95}/[A-Za-z0-9][A-Za-z0-9._-]{0,95}$")
REVISION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,99}$")
GIB = 1024 ** 3


def default_request(profile: str = catalog.DEFAULT_PROFILE, runtime: str = catalog.DEFAULT_RUNTIME) -> dict:
    """A complete request for a profile: what the wizard starts from."""
    if profile not in catalog.PROFILES:
        raise LlmStackError(f"Unknown profile: {profile}. Choose one of {', '.join(catalog.PROFILES)}.")
    entry = catalog.PROFILES[profile]
    models = []
    for model in entry["models"]:
        facts = catalog.MODELS[model["key"]]
        models.append({"alias": model["alias"], "roles": list(model["roles"]), "source": "catalog",
                       "catalog_key": model["key"], "autostart": model["autostart"], "gpus": [0],
                       "gpu_memory_gib": model["gpu_memory_gib"], "max_model_len": model["max_model_len"],
                       "max_num_seqs": model["max_num_seqs"], "tool_parser": facts["tool_parser"],
                       "reasoning_parser": facts["reasoning_parser"]})
    return {"profile": profile, "runtime": runtime, "name": "llmstack", "gpu_count": entry["gpu_count"],
            "gpu_memory_gib": entry["memory_gib"], "models": models, "policy": copy.deepcopy(catalog.DEFAULT_POLICY),
            "components": list(catalog.DEFAULT_COMPONENTS), "admin_ports": False,
            "webui_port": catalog.PORTS["webui"]}


def _int(value, what: str, low: int, high: int, default: int | None = None) -> int | None:
    if value in (None, ""):
        return default
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise LlmStackError(f"{what} must be a whole number") from None
    if not low <= number <= high:
        raise LlmStackError(f"{what} must be between {low} and {high}")
    return number


def _float(value, what: str, low: float, high: float, default: float | None = None) -> float | None:
    if value in (None, ""):
        return default
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise LlmStackError(f"{what} must be a number") from None
    if not low <= number <= high:
        raise LlmStackError(f"{what} must be between {low} and {high}")
    return round(number, 2)


def _facts(model: dict, alias: str) -> tuple[dict, str]:
    """Model facts and where they came from."""
    source = model.get("source") or "catalog"
    if source == "catalog":
        key = model.get("catalog_key")
        if key not in catalog.MODELS:
            raise LlmStackError(f"Model {alias}: unknown catalog model {key!r}")
        entry = catalog.MODELS[key]
        return ({k: entry[k] for k in FACT_KEYS if k in entry}
                | {"repo_id": entry["repo_id"], "note": entry["note"]}), f"LayerSmith catalog, verified {catalog.VERIFIED}"
    facts = model.get("facts") or {}
    if not isinstance(facts, dict) or set(facts) - FACT_KEYS:
        raise LlmStackError(f"Model {alias}: facts take {', '.join(sorted(FACT_KEYS))}")
    clean = {"weights_gb": _float(facts.get("weights_gb"), f"Model {alias}: weights_gb", 0.01, 2000),
             "layers": _int(facts.get("layers"), f"Model {alias}: layers", 1, 512),
             "kv_heads": _int(facts.get("kv_heads"), f"Model {alias}: kv_heads", 1, 1024),
             "head_dim": _int(facts.get("head_dim"), f"Model {alias}: head_dim", 8, 1024),
             "context": _int(facts.get("context"), f"Model {alias}: context", 256, 10_000_000),
             "licence": str(facts.get("licence") or "")[:64] or None,
             "dtype": str(facts.get("dtype") or "")[:16] or None,
             "quant": str(facts.get("quant") or "")[:32] or None,
             "params": str(facts.get("params") or "")[:16] or None}
    origin = "Hugging Face config.json, read by the wizard" if source == "hf" else "entered by hand"
    return clean, origin


def estimate(facts: dict, model: dict, gpu_memory_gib: float) -> dict:
    """GiB per GPU for one vLLM process; None fields when a fact is missing."""
    tp = model["tensor_parallel_size"]
    weights = (facts["weights_gb"] * 1e9 / GIB / tp) if facts.get("weights_gb") else None
    overhead = catalog.OVERHEAD_GIB + (catalog.TP_OVERHEAD_GIB if tp > 1 else 0)
    kv_bytes = 1 if model["kv_cache_dtype"] == "fp8" else 2
    per_token = None
    if facts.get("layers") and facts.get("kv_heads") and facts.get("head_dim"):
        # K and V, every layer; KV heads are split across tensor-parallel ranks (at least one each).
        heads = max(1, facts["kv_heads"] // tp)
        per_token = 2 * facts["layers"] * heads * facts["head_dim"] * kv_bytes
    budget = model["gpu_memory_gib"]
    result = {"weights_gib": round(weights, 2) if weights is not None else None, "overhead_gib": overhead,
              "budget_gib": budget, "fraction": round(budget / gpu_memory_gib, 3),
              "kv_gib": None, "kv_per_token_kib": round(per_token / 1024, 1) if per_token else None,
              "sequence_gib": None, "full_sequences": None, "kv_tokens": None, "status": "unknown"}
    if weights is None:
        return result
    kv = budget - weights - overhead
    result["kv_gib"] = round(kv, 2)
    if kv <= 0:
        result["status"] = "no_room"
        return result
    if per_token:
        sequence = per_token * model["max_model_len"] / GIB
        result["sequence_gib"] = round(sequence, 3)
        result["kv_tokens"] = int(kv * GIB / per_token)
        result["full_sequences"] = round(kv / sequence, 1)
        result["status"] = "ok" if kv >= sequence else "too_small"
    else:
        result["status"] = "ok"
    return result


def _model(raw: dict, index: int, request: dict, warnings: list[str]) -> dict:
    if not isinstance(raw, dict):
        raise LlmStackError(f"Model {index + 1} must be an object")
    unknown = sorted(set(raw) - MODEL_KEYS)
    if unknown:
        raise LlmStackError(f"Model {raw.get('alias', index + 1)}: unknown setting " + ", ".join(unknown))
    alias = str(raw.get("alias") or "")
    if not routerconfig.ALIAS_RE.match(alias) or alias.startswith("vllm-sr"):
        raise LlmStackError(f"Model alias {alias!r}: lower case letters, digits and '-' (at most 40), "
                            "for example 'coding'. It is the model name users see in Open WebUI.")
    roles = raw.get("roles") or []
    if not isinstance(roles, list) or not roles or any(r not in catalog.ROLES for r in roles):
        raise LlmStackError(f"Model {alias}: give it one or more roles of {', '.join(catalog.ROLES)}")
    source = raw.get("source") or "catalog"
    if source not in SOURCES:
        raise LlmStackError(f"Model {alias}: source is catalog, hf or local")
    facts, facts_origin = _facts(raw, alias)
    repo_id, revision, local_path = None, None, None
    if source == "catalog":
        repo_id, revision = facts.pop("repo_id"), "main"
    elif source == "hf":
        repo_id = str(raw.get("repo_id") or "")
        if not REPO_RE.match(repo_id):
            raise LlmStackError(f"Model {alias}: {repo_id!r} is not a Hugging Face id like Qwen/Qwen3-8B")
        revision = str(raw.get("revision") or "main")
        if not REVISION_RE.match(revision) or ".." in revision:
            raise LlmStackError(f"Model {alias}: invalid revision {revision!r}")
    else:
        local_path = str(raw.get("local_path") or "")
        if not LOCAL_PATH_RE.match(local_path) or ".." in local_path:
            raise LlmStackError(f"Model {alias}: local_path must be an absolute path on the GPU server, for example "
                                "/data/models/my-model")
    gpu_count = request["gpu_count"]
    gpus = raw.get("gpus") if raw.get("gpus") is not None else [0]
    if not isinstance(gpus, list) or not gpus or len(set(gpus)) != len(gpus):
        raise LlmStackError(f"Model {alias}: gpus is a list of distinct GPU indices, for example [0]")
    try:
        gpus = [int(g) for g in gpus]
    except (TypeError, ValueError):
        raise LlmStackError(f"Model {alias}: GPU indices are whole numbers") from None
    if any(not 0 <= g < gpu_count for g in gpus):
        raise LlmStackError(f"Model {alias}: GPUs {gpus} do not exist on a server with {gpu_count} GPU(s) "
                            f"(indices 0-{gpu_count - 1})")
    tp = _int(raw.get("tensor_parallel_size"), f"Model {alias}: tensor_parallel_size", 1, catalog.MAX_GPUS, len(gpus))
    if tp != len(gpus):
        raise LlmStackError(f"Model {alias}: tensor parallelism {tp} needs exactly {tp} GPUs; it has {len(gpus)}. "
                            "Assign one GPU per tensor-parallel rank.")
    memory = _float(raw.get("gpu_memory_gib"), f"Model {alias}: GPU memory budget", 1, request["gpu_memory_gib"])
    if memory is None:
        raise LlmStackError(f"Model {alias}: set its GPU memory budget (GiB per GPU)")
    dtype = raw.get("dtype") or "auto"
    if dtype not in catalog.DTYPES:
        raise LlmStackError(f"Model {alias}: dtype is one of {', '.join(catalog.DTYPES)}")
    quant = raw.get("quantization") or None
    if quant not in catalog.QUANTIZATIONS:
        raise LlmStackError(f"Model {alias}: quantization is one of "
                            f"{', '.join(q for q in catalog.QUANTIZATIONS if q)} (or none: read from the model)")
    kv_dtype = raw.get("kv_cache_dtype") or "auto"
    if kv_dtype not in catalog.KV_CACHE_DTYPES:
        raise LlmStackError(f"Model {alias}: kv_cache_dtype is auto or fp8")
    context = facts.get("context")
    max_len = _int(raw.get("max_model_len"), f"Model {alias}: max_model_len", 256, 10_000_000,
                   min(context or 8192, 32768))
    if context and max_len > context:
        raise LlmStackError(f"Model {alias}: max_model_len {max_len} is more than the model supports ({context}). "
                            f"vLLM would refuse to start.")
    seqs = _int(raw.get("max_num_seqs"), f"Model {alias}: max_num_seqs", 1, 4096, 64)
    batched = _int(raw.get("max_num_batched_tokens"), f"Model {alias}: max_num_batched_tokens", 256, 1_048_576)
    tool = raw.get("tool_parser") or None
    if tool is not None and tool not in catalog.TOOL_PARSERS:
        raise LlmStackError(f"Model {alias}: {tool} is not a tool parser vLLM 0.32 has")
    reasoning = raw.get("reasoning_parser") or None
    if reasoning is not None and reasoning not in catalog.REASONING_PARSERS:
        raise LlmStackError(f"Model {alias}: {reasoning} is not a reasoning parser vLLM 0.32 has")
    publish = _int(raw.get("publish_port"), f"Model {alias}: publish_port", 1024, 65535)
    trust = raw.get("trust_remote_code") is True
    if trust:
        warnings.append(f"{alias}: --trust-remote-code runs Python code from the model folder inside the "
                        "container. Only enable it for a model whose code you have reviewed.")
    model = {"alias": alias, "roles": list(dict.fromkeys(roles)), "source": source, "catalog_key": raw.get("catalog_key")
             if source == "catalog" else None, "repo_id": repo_id, "revision": revision, "local_path": local_path,
             "facts": facts, "facts_origin": facts_origin, "autostart": raw.get("autostart", True) is not False,
             "gpus": gpus, "tensor_parallel_size": tp, "gpu_memory_gib": memory, "dtype": dtype,
             "quantization": quant, "kv_cache_dtype": kv_dtype, "max_model_len": max_len, "max_num_seqs": seqs,
             "max_num_batched_tokens": batched, "tool_parser": tool, "reasoning_parser": reasoning,
             "publish_port": publish, "trust_remote_code": trust,
             "enable_prefix_caching": raw.get("enable_prefix_caching", True) is not False,
             "service": f"vllm-{alias}", "endpoint": f"vllm-{alias}:{catalog.PORTS['vllm']}",
             "folder": None}
    model["estimate"] = estimate(facts, model, request["gpu_memory_gib"])
    model["fraction"] = round(memory / request["gpu_memory_gib"], 3)
    return model


def _plan(models: list[dict], request: dict, errors: list[str], warnings: list[str]) -> dict:
    total = request["gpu_memory_gib"]
    for model in models:
        est = model["estimate"]
        name = model["alias"]
        if est["status"] == "no_room":
            errors.append(f"{name}: a budget of {model['gpu_memory_gib']} GiB per GPU does not even hold its weights "
                          f"({est['weights_gib']} GiB) and runtime overhead ({est['overhead_gib']} GiB). Raise the "
                          "budget, use more GPUs (tensor parallelism) or a quantised model.")
        elif est["status"] == "too_small":
            errors.append(f"{name}: after weights and overhead {est['kv_gib']} GiB is left for the KV cache, but one "
                          f"{model['max_model_len']}-token sequence needs {est['sequence_gib']} GiB. vLLM would refuse "
                          "to start: lower max_model_len or raise the budget.")
        elif est["status"] == "unknown":
            warnings.append(f"{name}: memory cannot be estimated (missing "
                            f"{'weight size' if est['weights_gib'] is None else 'layer/KV-head facts'}); "
                            "check the first start with `llmstack model start` and its log.")
        elif est["full_sequences"] is not None and est["full_sequences"] < 2:
            warnings.append(f"{name}: the KV cache holds about {est['full_sequences']} sequence(s) of "
                            f"{model['max_model_len']} tokens; concurrent long requests will queue.")
        if model["fraction"] > catalog.MAX_GPU_FRACTION:
            errors.append(f"{name}: {model['gpu_memory_gib']} GiB is more than {int(catalog.MAX_GPU_FRACTION * 100)}% "
                          f"of a {total} GiB GPU; leave room for the driver.")
    per_gpu = []
    for index in range(request["gpu_count"]):
        on_gpu = [m for m in models if index in m["gpus"]]
        running = [m for m in on_gpu if m["autostart"]]
        used = round(sum(m["gpu_memory_gib"] for m in running), 2)
        fraction = round(used / total, 3)
        per_gpu.append({"index": index, "memory_gib": total, "autostart_gib": used, "autostart_fraction": fraction,
                        "configured": [m["alias"] for m in on_gpu], "autostart": [m["alias"] for m in running],
                        "free_gib": round(total - used, 2)})
        if fraction > catalog.MAX_GPU_FRACTION:
            errors.append(f"GPU {index}: the models that start automatically ({', '.join(m['alias'] for m in running)}) "
                          f"reserve {used} of {total} GiB ({int(fraction * 100)}%). They would run out of GPU memory: "
                          "lower their budgets or start some of them only on demand.")
        elif fraction > catalog.WARN_GPU_FRACTION:
            warnings.append(f"GPU {index}: {int(fraction * 100)}% reserved by models that start automatically; "
                            "little headroom is left.")
    configured, running = len(models), sum(1 for m in models if m["autostart"])
    return {"per_gpu": per_gpu, "configured": configured, "autostart": running,
            "summary": (f"{configured} model(s) configured, {running} start automatically. Configured models cost no "
                        "GPU memory until started; switching between them is a stop and a start.")}


def resolve(request: dict | None, *, strict: bool = True) -> dict:
    """Validate a stack request and expand it. Raises LlmStackError.

    With strict=False an over-committed memory plan is reported in `errors`
    instead of raised, so the wizard can show the plan it is complaining about.
    """
    request = request or {}
    if not isinstance(request, dict):
        raise LlmStackError("stack must be an object")
    unknown = sorted(set(request) - REQUEST_KEYS)
    if unknown:
        raise LlmStackError("Unknown LLM stack setting: " + ", ".join(unknown))
    profile = request.get("profile") or catalog.DEFAULT_PROFILE
    if profile not in catalog.PROFILES:
        raise LlmStackError(f"Unknown profile: {profile}. Choose one of {', '.join(catalog.PROFILES)}.")
    defaults = catalog.PROFILES[profile]
    runtime = request.get("runtime") or catalog.DEFAULT_RUNTIME
    if runtime not in catalog.RUNTIMES:
        raise LlmStackError("runtime is podman or docker")
    name = str(request.get("name") or "llmstack")
    if not NAME_RE.match(name):
        raise LlmStackError("The stack name is 2-24 lower case letters, digits or '-', starting with a letter; it "
                            "prefixes container names")
    expanded = {"gpu_count": _int(request.get("gpu_count"), "Number of GPUs", 1, catalog.MAX_GPUS,
                                  defaults["gpu_count"]),
                "gpu_memory_gib": _float(request.get("gpu_memory_gib"), "GPU memory", 4, 512, defaults["memory_gib"])}
    raw_models = request.get("models")
    if raw_models is None:
        raw_models = default_request(profile, runtime)["models"]
    if not isinstance(raw_models, list) or not raw_models:
        raise LlmStackError("Add at least one model")
    if len(raw_models) > catalog.MAX_MODELS:
        raise LlmStackError(f"At most {catalog.MAX_MODELS} models")
    warnings: list[str] = []
    errors: list[str] = []
    models = [_model(raw, i, expanded, warnings) for i, raw in enumerate(raw_models)]
    aliases = [m["alias"] for m in models]
    if len(set(aliases)) != len(aliases):
        raise LlmStackError("Model aliases must be unique")
    ports = [m["publish_port"] for m in models if m["publish_port"]]
    if len(set(ports)) != len(ports):
        raise LlmStackError("Two models publish the same host port")
    if not any(m["autostart"] for m in models):
        warnings.append("No model starts automatically: Open WebUI answers that no model is ready until you run "
                        "`llmstack model start <alias>`.")

    policy_in = request.get("policy")
    if policy_in is None:
        policy_in = copy.deepcopy(catalog.DEFAULT_POLICY)
    try:
        policy = routerconfig.normalise_policy(policy_in)
    except routerconfig.PolicyError as exc:
        raise LlmStackError(f"Routing policy: {exc}") from exc
    covered = {role for m in models for role in m["roles"]}
    for route in policy["routes"]:
        if route["enabled"] and route["role"] not in covered:
            fallback = [r for r in route["fallback_roles"] if r in covered]
            warnings.append(f"Route {route['name']}: no model has the role {route['role']}; "
                            + (f"it falls back to {', '.join(fallback)}." if fallback else
                               "it is skipped and its requests take the default route."))
    if policy["default_role"] not in covered:
        warnings.append(f"No model has the default role {policy['default_role']}; the default route uses the "
                        "fallback order.")

    components = request.get("components")
    if components is None:
        components = list(catalog.DEFAULT_COMPONENTS)
    if not isinstance(components, list) or any(c not in catalog.COMPONENTS for c in components):
        raise LlmStackError(f"components are among {', '.join(catalog.COMPONENTS)}")
    components = [c for c in catalog.COMPONENTS if c in components]
    if ("grafana" in components or "dcgm-exporter" in components) and "prometheus" not in components:
        raise LlmStackError("Grafana and the GPU exporter read from Prometheus: add Prometheus too")
    webui_port = _int(request.get("webui_port"), "Open WebUI port", 1, 65535, catalog.PORTS["webui"])
    if webui_port in ports:
        raise LlmStackError("Open WebUI and a model publish the same host port")

    plan = _plan(models, expanded, errors, warnings)
    if errors and strict:
        raise LlmStackError(" ".join(errors))

    stack_doc = stack_document(name, models)
    autostart = [m["alias"] for m in models if m["autostart"]]
    images = [{"id": key, **entry} for key, entry in catalog.IMAGES.items()
              if entry["required"] or key in components]
    shipped = [m for m in models if m["source"] != "local"]
    weights_gb = round(sum(m["facts"].get("weights_gb") or 0 for m in shipped), 1)
    router_gb = round(sum(r["size_gb"] for r in catalog.ROUTER_MODELS.values()), 1)
    for model in models:
        if model["source"] == "local":
            warnings.append(f"{model['alias']}: {model['local_path']} is expected on the GPU server; it is not part "
                            "of the bundle.")
        licence = model["facts"].get("licence")
        if licence and licence not in ("apache-2.0", "mit"):
            warnings.append(f"{model['alias']}: licence {licence}; read its terms before use.")
    return {
        "profile": profile, "profile_label": defaults["label"], "profile_version": catalog.PROFILE["version"],
        "runtime": runtime, "runtime_label": catalog.RUNTIMES[runtime], "name": name,
        "gpu_count": expanded["gpu_count"], "gpu_memory_gib": expanded["gpu_memory_gib"],
        "models": models, "autostart": autostart, "plan": plan, "policy": policy,
        "routes": routerconfig.route_summary(stack_doc, policy, autostart),
        "components": components, "admin_ports": request.get("admin_ports") is True, "webui_port": webui_port,
        "images": images, "router_models": [{"id": k, **v} for k, v in catalog.ROUTER_MODELS.items()],
        "download_gb": {"models": weights_gb, "router_models": router_gb,
                        "images": round(sum(i["compressed_gb"] for i in images), 1)},
        "warnings": list(dict.fromkeys(warnings)), "errors": errors, "verified": catalog.VERIFIED,
        "stack": stack_doc,
    }


def stack_document(name: str, models: list[dict]) -> dict:
    """What routerconfig and llmstack-sync read (stack.yaml on the GPU server)."""
    return {
        "version": 1, "name": name,
        "router": {"listener_port": catalog.PORTS["listener"],
                   "domain_model": f"models/{catalog.ROUTER_MODELS['domain']['folder']}",
                   "embedding_model": f"models/{catalog.ROUTER_MODELS['embedding']['folder']}"},
        "models": [{"alias": m["alias"], "roles": m["roles"], "endpoint": m["endpoint"],
                    "max_model_len": m["max_model_len"], "reasoning": bool(m["reasoning_parser"]),
                    "description": _describe(m)} for m in models],
    }


def _describe(model: dict) -> str:
    what = model["repo_id"] or model["local_path"]
    return f"{what} ({', '.join(catalog.ROLES[r]['label'] for r in model['roles'])})"


def summary(recipe: dict) -> dict:
    """The small, stable part a build record and its manifest carry."""
    return {"profile": recipe["profile"], "runtime": recipe["runtime"], "name": recipe["name"],
            "gpus": recipe["gpu_count"], "gpu_memory_gib": recipe["gpu_memory_gib"],
            "models": [{"alias": m["alias"], "roles": m["roles"], "model": m["repo_id"] or m["local_path"],
                        "autostart": m["autostart"], "gpus": m["gpus"], "gpu_memory_gib": m["gpu_memory_gib"]}
                       for m in recipe["models"]],
            "components": recipe["components"],
            "images": {i["id"]: f"{i['image']}:{i['tag']}@{i['digest']}" for i in recipe["images"]}}
