"""vLLM Semantic Router configuration for an LLM Inference Stack.

One module, two homes: LayerSmith imports it to write the first router
configuration into the deployment bundle, and the same file is copied into
the stack's vLLM image as `llmstack_routerconfig.py`, where `llmstack-sync`
uses it to rewrite the configuration whenever a model becomes ready or goes
away. So it uses the standard library only and never imports LayerSmith.

The output is canonical v0.3 YAML, the schema Semantic Router v0.4 reads
(`version: v0.3`; checked with `vllm-sr config validate` from vllm-sr 0.4.0).
Routing itself is Semantic Router's: signals (the Vela domain classifier,
embedding similarity to example requests, the complexity signal, keywords
and context length) feed decisions whose `modelRefs` name the backends.

What this module adds is availability. Semantic Router's `static` selector
takes the first model of a decision and does not fail over, and a provider
model is reachable whenever it is configured. So only models that are ready
right now are written into the configuration: a stopped model is neither
routable nor directly selectable, each decision lists its ready models in
fallback order, a decision with no ready model is left out (the request falls
through to the next matching decision), and with no model ready at all the
catch-all decision answers with Semantic Router's `fast_response` plugin.
"""

from __future__ import annotations

import json
import re

ROLES = ("general", "coding", "reasoning", "math", "fast")

#: MMLU categories the Vela 1.0 Domain classifier reports (Vela-1.0-Encoder-307M-Domain,
#: category_mapping.json). A domain condition can only name one of these.
DOMAINS = ("biology", "business", "chemistry", "computer science", "economics", "engineering", "health",
           "history", "law", "math", "other", "philosophy", "physics", "psychology")

ALIAS_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
ROUTE_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
AUTO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,63}$")
MAX_PHRASES = 60
MAX_PHRASE = 200


class PolicyError(ValueError):
    """A routing policy or stack description that cannot become a router configuration."""


# ------------------------------------------------------------------ YAML out

_PLAIN = re.compile(r"^[A-Za-z_][A-Za-z0-9_./-]*$")
_RESERVED = {"y", "n", "yes", "no", "on", "off", "true", "false", "null", "~"}


def _scalar(value) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return json.dumps(value)
    text = str(value)
    if _PLAIN.match(text) and text.lower() not in _RESERVED:
        return text
    # A JSON string is a valid YAML double-quoted scalar.
    return json.dumps(text, ensure_ascii=False)


def dump_yaml(value, indent: int = 0) -> str:
    """Block-style YAML for dicts, lists and scalars; strings quoted whenever plain style is unsafe."""
    pad = " " * indent
    if isinstance(value, dict):
        if not value:
            return pad + "{}\n"
        out = []
        for key, item in value.items():
            if isinstance(item, (dict, list)) and item:
                out.append(f"{pad}{_scalar(key)}:\n{dump_yaml(item, indent + 2)}")
            else:
                out.append(f"{pad}{_scalar(key)}: {_inline(item)}\n")
        return "".join(out)
    if isinstance(value, list):
        if not value:
            return pad + "[]\n"
        out = []
        for item in value:
            if isinstance(item, dict) and item:
                text = dump_yaml(item, indent + 2)
                out.append(f"{pad}- {text[indent + 2:]}")
            elif isinstance(item, list) and item:
                out.append(f"{pad}-\n{dump_yaml(item, indent + 2)}")
            else:
                out.append(f"{pad}- {_inline(item)}\n")
        return "".join(out)
    return pad + _scalar(value) + "\n"


def _inline(value) -> str:
    if isinstance(value, dict):
        return "{}"
    if isinstance(value, list):
        return "[]"
    return _scalar(value)


# ------------------------------------------------------------- validation

def _phrases(value, what: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise PolicyError(f"{what} must be a list of texts")
    cleaned = [" ".join(v.split()) for v in value if v.strip()]
    if len(cleaned) > MAX_PHRASES:
        raise PolicyError(f"{what}: at most {MAX_PHRASES} entries")
    for phrase in cleaned:
        if len(phrase) > MAX_PHRASE:
            raise PolicyError(f"{what}: '{phrase[:40]}…' is longer than {MAX_PHRASE} characters")
    return list(dict.fromkeys(cleaned))


def _threshold(value, default: float, what: str) -> float:
    if value is None:
        return default
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise PolicyError(f"{what} must be a number between 0 and 1") from None
    if not 0 < number < 1:
        raise PolicyError(f"{what} must be between 0 and 1")
    return number


def _roles(value, what: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise PolicyError(f"{what} must be a list of roles")
    bad = [str(v) for v in value if v not in ROLES]
    if bad:
        raise PolicyError(f"{what}: unknown role {', '.join(bad)} (roles: {', '.join(ROLES)})")
    return list(dict.fromkeys(value))


def normalise_policy(policy: dict) -> dict:
    """Check a routing policy and return it with defaults filled in. Raises PolicyError."""
    if not isinstance(policy, dict):
        raise PolicyError("The routing policy must be a mapping")
    unknown = set(policy) - {"version", "auto_model", "default_role", "fallback_roles", "no_model_message",
                             "routes"}
    if unknown:
        raise PolicyError("Unknown routing policy setting: " + ", ".join(sorted(unknown)))
    auto = str(policy.get("auto_model") or "vllm-sr/auto")
    if not AUTO_RE.match(auto):
        raise PolicyError(f"auto_model {auto!r} is not a valid model name")
    default_role = policy.get("default_role") or "general"
    if default_role not in ROLES:
        raise PolicyError(f"default_role must be one of {', '.join(ROLES)}")
    fallback = _roles(policy.get("fallback_roles"), "fallback_roles") or list(ROLES)
    message = str(policy.get("no_model_message") or
                  "No language model is ready right now. An administrator can check `llmstack status` "
                  "on the GPU server.")[:500]
    routes, seen = [], set()
    for index, route in enumerate(policy.get("routes") or []):
        if not isinstance(route, dict):
            raise PolicyError(f"Route {index + 1} must be a mapping")
        unknown = set(route) - {"name", "role", "priority", "description", "enabled", "domains", "keywords",
                                "examples", "example_threshold", "complexity", "require_complexity",
                                "max_input_tokens", "fallback_roles", "use_reasoning"}
        if unknown:
            raise PolicyError(f"Route {route.get('name', index + 1)}: unknown setting " + ", ".join(sorted(unknown)))
        name = str(route.get("name") or "")
        if not ROUTE_RE.match(name) or name in seen or name == "default":
            raise PolicyError(f"Route name {name!r} must be unique, lower case (a-z, 0-9, _) and not 'default'")
        seen.add(name)
        role = route.get("role")
        if role not in ROLES:
            raise PolicyError(f"Route {name}: role must be one of {', '.join(ROLES)}")
        try:
            priority = int(route.get("priority", 100))
        except (TypeError, ValueError):
            raise PolicyError(f"Route {name}: priority must be a whole number") from None
        if not 1 <= priority <= 1000:
            raise PolicyError(f"Route {name}: priority must be between 1 and 1000 (0 is the catch-all)")
        domains = route.get("domains") or []
        if not isinstance(domains, list) or any(d not in DOMAINS for d in domains):
            raise PolicyError(f"Route {name}: domains must be among {', '.join(DOMAINS)}")
        complexity = route.get("complexity")
        if complexity is not None:
            if not isinstance(complexity, dict) or set(complexity) - {"hard", "easy", "threshold"}:
                raise PolicyError(f"Route {name}: complexity takes hard, easy and threshold")
            complexity = {"hard": _phrases(complexity.get("hard"), f"Route {name} complexity.hard"),
                          "easy": _phrases(complexity.get("easy"), f"Route {name} complexity.easy"),
                          "threshold": _threshold(complexity.get("threshold"), 0.12,
                                                  f"Route {name} complexity.threshold")}
            if not complexity["hard"] or not complexity["easy"]:
                raise PolicyError(f"Route {name}: complexity needs both hard and easy examples")
        max_input = route.get("max_input_tokens")
        if max_input is not None:
            try:
                max_input = int(max_input)
            except (TypeError, ValueError):
                raise PolicyError(f"Route {name}: max_input_tokens must be a whole number") from None
            if not 16 <= max_input <= 1_000_000:
                raise PolicyError(f"Route {name}: max_input_tokens must be between 16 and 1000000")
        normalised = {
            "name": name, "role": role, "priority": priority,
            "description": str(route.get("description") or f"{role} requests")[:300],
            "enabled": route.get("enabled", True) is not False,
            "domains": list(dict.fromkeys(domains)),
            "keywords": _phrases(route.get("keywords"), f"Route {name} keywords"),
            "examples": _phrases(route.get("examples"), f"Route {name} examples"),
            "example_threshold": _threshold(route.get("example_threshold"), 0.6, f"Route {name} example_threshold"),
            "complexity": complexity,
            "max_input_tokens": max_input,
            "fallback_roles": _roles(route.get("fallback_roles"), f"Route {name} fallback_roles"),
            "use_reasoning": bool(route.get("use_reasoning", False)),
            # The route needs the complexity signal *and* one of its other signals.
            "require_complexity": bool(route.get("require_complexity", False)),
        }
        if normalised["require_complexity"] and not complexity:
            raise PolicyError(f"Route {name}: require_complexity needs complexity examples")
        if normalised["require_complexity"] and not (normalised["domains"] or normalised["keywords"]
                                                      or normalised["examples"]):
            raise PolicyError(f"Route {name}: require_complexity needs domains, keywords or examples as well")
        if not (normalised["domains"] or normalised["keywords"] or normalised["examples"] or complexity):
            raise PolicyError(f"Route {name} matches nothing: give it domains, keywords, examples or complexity")
        routes.append(normalised)
    return {"version": 1, "auto_model": auto, "default_role": default_role, "fallback_roles": fallback,
            "no_model_message": message, "routes": sorted(routes, key=lambda r: -r["priority"])}


def normalise_stack(stack: dict) -> dict:
    """The part of stack.yaml the router configuration needs, checked."""
    if not isinstance(stack, dict):
        raise PolicyError("The stack description must be a mapping")
    router = stack.get("router") or {}
    models = []
    for model in stack.get("models") or []:
        alias = str(model.get("alias") or "")
        if not ALIAS_RE.match(alias):
            raise PolicyError(f"Model alias {alias!r}: lower case letters, digits and '-', at most 40")
        roles = _roles(model.get("roles"), f"Model {alias} roles")
        endpoint = str(model.get("endpoint") or "")
        if not re.match(r"^[a-z0-9][a-z0-9.-]{0,62}:\d{2,5}$", endpoint):
            raise PolicyError(f"Model {alias}: endpoint must be host:port, got {endpoint!r}")
        models.append({"alias": alias, "roles": roles, "endpoint": endpoint,
                       "max_model_len": int(model.get("max_model_len") or 4096),
                       "description": str(model.get("description") or alias)[:200],
                       "reasoning": bool(model.get("reasoning"))})
    if len({m["alias"] for m in models}) != len(models):
        raise PolicyError("Model aliases must be unique")
    return {"listener_port": int(router.get("listener_port") or 8899),
            "domain_model": str(router.get("domain_model") or "models/Vela-1.0-Encoder-307M-Domain"),
            "embedding_model": str(router.get("embedding_model") or "models/Vela-1.0-Encoder-307M-Embedding"),
            "models": models}


# ------------------------------------------------------------------ build

def candidates(route: dict, policy: dict, models: list[dict], ready: set[str]) -> list[str]:
    """Ready model aliases for a route: its role first, then its fallback roles, in model order."""
    order = [route["role"], *route["fallback_roles"]]
    aliases = []
    for role in order:
        aliases += [m["alias"] for m in models if role in m["roles"] and m["alias"] in ready]
    return list(dict.fromkeys(aliases))


def default_chain(policy: dict, models: list[dict], ready: set[str]) -> list[str]:
    order = [policy["default_role"], *policy["fallback_roles"]]
    aliases = []
    for role in order:
        aliases += [m["alias"] for m in models if role in m["roles"] and m["alias"] in ready]
    # A ready model without any role in the fallback list is still better than refusing.
    aliases += [m["alias"] for m in models if m["alias"] in ready]
    return list(dict.fromkeys(aliases))


def build(stack: dict, policy: dict, ready) -> dict:
    """The canonical router configuration for the models in `ready` (aliases)."""
    stack = normalise_stack(stack)
    policy = normalise_policy(policy)
    ready = set(ready) & {m["alias"] for m in stack["models"]}
    models = stack["models"]
    live = [m for m in models if m["alias"] in ready]
    by_alias = {m["alias"]: m for m in models}

    signals = {"domains": [], "keywords": [], "embeddings": [], "complexity": [], "context": []}
    decisions = []
    uses_domain = uses_embedding = False
    for route in policy["routes"]:
        if not route["enabled"]:
            continue
        targets = candidates(route, policy, models, ready)
        if not targets:
            continue
        conditions = []
        for domain in route["domains"]:
            if domain not in [d["name"] for d in signals["domains"]]:
                signals["domains"].append({"name": domain, "description": f"Vela domain classifier: {domain}",
                                           "mmlu_categories": [domain]})
            conditions.append({"type": "domain", "name": domain})
            uses_domain = True
        if route["keywords"]:
            name = f"{route['name']}_keywords"
            signals["keywords"].append({"name": name, "operator": "OR", "case_sensitive": False,
                                        "keywords": route["keywords"]})
            conditions.append({"type": "keyword", "name": name})
        if route["examples"]:
            name = f"{route['name']}_examples"
            signals["embeddings"].append({"name": name, "threshold": route["example_threshold"],
                                          "aggregation_method": "max", "candidates": route["examples"]})
            conditions.append({"type": "embedding", "name": name})
            uses_embedding = True
        hard = None
        if route["complexity"]:
            name = f"{route['name']}_complexity"
            signals["complexity"].append({"name": name, "threshold": route["complexity"]["threshold"],
                                          "description": f"Difficulty boundary for {route['name']}",
                                          "hard": {"candidates": route["complexity"]["hard"]},
                                          "easy": {"candidates": route["complexity"]["easy"]}})
            hard = {"type": "complexity", "name": f"{name}:hard"}
            uses_embedding = True
        if hard and route["require_complexity"]:
            rules = {"operator": "AND", "conditions": [hard, {"operator": "OR", "conditions": conditions}]}
        else:
            rules = {"operator": "OR", "conditions": conditions + ([hard] if hard else [])}
        if route["max_input_tokens"]:
            name = f"{route['name']}_too_long"
            # Open-ended (no max_tokens), as the router recommends for the last band.
            signals["context"].append({"name": name, "min_tokens": route["max_input_tokens"] + 1,
                                       "description": f"Longer than {route['name']} handles"})
            rules = {"operator": "AND", "conditions": [rules, {"operator": "NOT", "conditions": [
                {"type": "context", "name": name}]}]}
        decisions.append({
            "name": route["name"],
            "description": route["description"],
            "priority": route["priority"],
            "rules": rules,
            "modelRefs": [{"model": alias, "use_reasoning": bool(route["use_reasoning"]
                                                                 and by_alias[alias]["reasoning"])}
                          for alias in targets],
            "algorithm": {"type": "static"},
        })

    chain = default_chain(policy, models, ready)
    if chain:
        decisions.append({"name": "default", "description": "Everything no other route took, on the default model "
                                                           "and then the fallback order",
                          "priority": 0, "rules": {"operator": "AND", "conditions": []},
                          "modelRefs": [{"model": alias, "use_reasoning": False} for alias in chain],
                          "algorithm": {"type": "static"}})
    else:
        decisions.append({"name": "no_model_ready", "description": "No backend is ready: answer at once, clearly",
                          "priority": 0, "rules": {"operator": "AND", "conditions": []},
                          "plugins": [{"type": "fast_response",
                                       "configuration": {"message": policy["no_model_message"]}}]})

    config = {
        "version": "v0.3",
        "listeners": [{"name": f"http-{stack['listener_port']}", "address": "0.0.0.0",
                       "port": stack["listener_port"], "timeout": "1200s"}],
        "providers": {
            **({"defaults": {"model": chain[0]}} if chain else {}),
            "models": [{"name": m["alias"], "provider_model_id": m["alias"], "api_format": "openai",
                        "backend_refs": [{"name": m["alias"], "provider": "vllm", "endpoint": m["endpoint"],
                                          "protocol": "http", "weight": 1}]} for m in live],
        },
        "routing": {
            "modelCards": [{"name": m["alias"], "description": m["description"],
                            "context_window_size": m["max_model_len"]} for m in live],
            "signals": {key: value for key, value in signals.items() if value},
            "decisions": decisions,
        },
        "global": {
            # Ready models are listed next to the automatic one, so Open WebUI can offer each directly (and
            # compare them in multi-model chat); without it /v1/models lists only virtual models.
            "router": {"auto_model_names": [policy["auto_model"]], "include_config_models_in_list": True},
            # Reachable from the stack's other containers (llmstack-route, health checks) but only on the
            # internal network; everything except health and readiness needs the token in VSR_MGMT_TOKEN.
            "services": {"management_api": {"bind_address": "0.0.0.0", "port": 8080, "remote_exposure": False,
                                             "auth": {"mode": "bearer", "tokens": [
                                                 {"env": "VSR_MGMT_TOKEN", "role": "operator"}]}},
                         # The router's built-in default (v0.4.0) has OTLP tracing ON, to vllm-sr-jaeger:4317,
                         # and this file is merged onto it: tracing is switched off explicitly, so nothing in
                         # the stack tries to send traces anywhere.
                         "observability": {"tracing": {"enabled": False}}},
            "model_catalog": _model_catalog(stack, uses_domain, uses_embedding),
        },
    }
    if not config["routing"]["modelCards"]:
        del config["routing"]["modelCards"]
    if not config["global"]["model_catalog"]:
        del config["global"]["model_catalog"]
    return config


def _model_catalog(stack: dict, uses_domain: bool, uses_embedding: bool) -> dict:
    """Router-side models, pre-installed: nothing may be downloaded on the air-gapped host."""
    catalog = {}
    if uses_domain:
        catalog["system"] = {"domain_classifier": stack["domain_model"]}
    if uses_embedding:
        catalog["embeddings"] = {"semantic": {"mmbert_model_path": stack["embedding_model"], "use_cpu": True,
                                              "embedding_config": {"backend": "candle", "model_type": "mmbert"}}}
    return catalog


def render(stack: dict, policy: dict, ready) -> str:
    ready = sorted(set(ready))
    header = ("# vLLM Semantic Router configuration, written by llmstack-sync (LayerSmith LLM Inference Stack).\n"
              "# Do not edit: it is regenerated whenever a model becomes ready or stops. Change routing in\n"
              "# routing-policy.yaml and models in stack.yaml instead.\n"
              f"# Ready models: {', '.join(ready) if ready else 'none'}\n")
    return header + dump_yaml(build(stack, policy, ready))


def route_summary(stack: dict, policy: dict, ready) -> list[dict]:
    """Which models each route would use with this set of ready models (for status output and the wizard)."""
    stack, policy = normalise_stack(stack), normalise_policy(policy)
    ready = set(ready)
    rows = [{"route": r["name"], "role": r["role"], "priority": r["priority"], "enabled": r["enabled"],
             "models": candidates(r, policy, stack["models"], ready) if r["enabled"] else []}
            for r in policy["routes"]]
    rows.append({"route": "default", "role": policy["default_role"], "priority": 0, "enabled": True,
                 "models": default_chain(policy, stack["models"], ready)})
    return rows
