"""Strict Air-Gap files of an AI POC deployment, from the recipe and the air-gap policy.

  firewall/airgap.nft         the host firewall for this stack (llmstack firewall apply)
  k8s/networkpolicy.yaml      the same model as NetworkPolicy, for a Kubernetes/OpenShift namespace
  airgap/validate.conf        what airgap-validate tests on this host (bash, sourced)
  airgap/validate-meta.json   the static part of the report: stack, networks, required tests
  airgap/airgap-probe.py      the probe run inside each container's network namespace
  airgap/components.json      every component's offline settings and what remains external
  airgap/policy.json          the policy this kit was generated with
  bin/airgap-validate         Air-Gap Validation
  network-security/           the AIRGAP-STRICT profile: Ansible role, policy, documents, test (optional)
"""

from __future__ import annotations

import json
import shlex

from layersmith import config as ls_config
from layersmith.airgap import components, firewall, k8s, profile
from layersmith.airgap.assets_path import PROBE, VALIDATE
from layersmith.airgap.policy import Policy
from layersmith.llmstack import catalog

P = catalog.PORTS
#: Public targets that must NOT be reachable (TCP connect only) - well-known anycast resolvers.
EXTERNAL_V4 = ("1.1.1.1:443", "8.8.8.8:53", "9.9.9.9:443")
EXTERNAL_V6 = ("[2606:4700:4700::1111]:443", "[2001:4860:4860::8888]:53")
EXTERNAL_DNS = ("1.1.1.1:53", "8.8.8.8:53", "[2606:4700:4700::1111]:53")
#: Names the stack's components would contact if they were not configured offline.
EXTERNAL_NAMES = ("huggingface.co", "stats.vllm.ai", "api.github.com", "pypi.org")
UID_PLACEHOLDER = "@ROOTLESS_UIDS@"
#: The kit's firewall covers the whole GPU server by default: no model, tool or host process gets out.
HOST_EGRESS = "host"


def _services(recipe: dict) -> list[str]:
    services = ["router", "envoy", "sync", "open-webui"]
    services += [c for c in ("prometheus", "grafana", "dcgm-exporter") if c in recipe["components"]]
    return services


def component_ids(recipe: dict) -> list[str]:
    return ["vllm", *[components.STACK_SERVICES[s] for s in _services(recipe)]]


def published_ports(recipe: dict) -> list[int]:
    """Ports reachable from clients (admin ports are bound to 127.0.0.1 and not listed)."""
    return [int(recipe["webui_port"])]


#: Placeholder networks the template is rendered with; llmstack replaces each set's elements from .env.
_TEMPLATE_POLICY = Policy(strict=False, internal_cidrs=["192.0.2.0/24", "2001:db8::/32"],
                          client_cidrs=["198.51.100.0/24", "2001:db8:1::/48"],
                          dns_servers=["203.0.113.53", "2001:db8::53"])
SET_PLACEHOLDERS = {"allowed4": "@ALLOWED4@", "allowed6": "@ALLOWED6@", "clients4": "@CLIENTS4@",
                    "clients6": "@CLIENTS6@", "dns4": "@DNS4@", "dns6": "@DNS6@",
                    "admin4": "@ADMIN4@", "admin6": "@ADMIN6@"}


def admin_ports(recipe: dict) -> list[int]:
    """Host ports of the admin services this stack has (published only with ADMIN_PORTS=yes in .env)."""
    ports = [P["router_api"]]
    ports += [P[c] for c in ("prometheus", "grafana") if c in recipe["components"]]
    return ports


def nft_template(recipe: dict) -> str:
    """The stack's ruleset as a template, completed on the GPU server from .env by `llmstack firewall`.

    The networks are only known there, so the kit always carries the firewall and the server fills in
    AIRGAP_INTERNAL_CIDRS, AIRGAP_CLIENT_CIDRS, AIRGAP_DNS_SERVERS, AIRGAP_NTP_SERVERS, the web UI port, the
    rootless owner's uid and the host egress mode. A placeholder whose value is empty removes its line.
    """
    ifaces = firewall.stack_interfaces(recipe["name"])
    text = firewall.render(_TEMPLATE_POLICY, table=firewall.table_name(recipe["name"]),
                           interfaces=[ifaces["pattern"]], uids=[0], tcp_ports=[int(recipe["webui_port"])],
                           title=f"Strict Air-Gap firewall for the LLM stack '{recipe['name']}'",
                           admin_ports=admin_ports(recipe), admin_networks=["192.0.2.1/32", "2001:db8::1/128"])
    out, current = [], None
    for line in text.split("\n"):
        stripped = line.strip()
        if stripped.startswith("set ") and stripped.endswith("{"):
            current = stripped.split()[1]
        if current and stripped.startswith("elements = "):
            line = f"        elements = {{ {SET_PLACEHOLDERS[current]} }}"
        if stripped == "}":
            current = None
        if stripped.startswith(("# Allowed destinations:", "# Client networks", "# DNS only to:", "# Managed bridges:")):
            continue
        out.append(line)
    text = "\n".join(out)
    text = text.replace("# Internal networks: allowed.",
                        "# Networks from .env (AIRGAP_*), filled in by llmstack firewall.\n# Internal networks: allowed.", 1)
    text = text.replace(f"tcp dport {{ {int(recipe['webui_port'])} }}", "tcp dport { @WEBUI_PORT@ }")
    text = text.replace(f"proto-dst {{ {int(recipe['webui_port'])} }}", "proto-dst { @WEBUI_PORT@ }")
    return text.replace("meta skuid { 0 } jump host_egress", f"meta skuid {{ {UID_PLACEHOLDER} }} jump host_egress")


def env_lines(policy: Policy) -> list[str]:
    """.env defaults; empty values are proposed on the server by `llmstack firewall apply`."""
    comma = lambda values: ",".join(str(v) for v in values)  # noqa: E731 - .env values never contain spaces
    return [
        "# Air gap: the local firewall (firewall/airgap.nft.in) setup.sh loads unless --no-firewall. Plain words:",
        "# firewall/POLICY.md. This server may reach these networks and nothing else; Open WebUI accepts clients from AIRGAP_CLIENT_CIDRS",
        "# (empty: every internal network). Comma-separated CIDRs, IPv4 and IPv6. Left empty, `llmstack firewall",
        "# apply` proposes RFC 1918 + ULA + this server's own subnets and the resolvers in /etc/resolv.conf.",
        f"AIRGAP_INTERNAL_CIDRS={comma(policy.internal_cidrs)}",
        f"AIRGAP_CLIENT_CIDRS={comma(policy.client_cidrs)}",
        "# Who may reach the admin ports directly when ADMIN_BIND is not 127.0.0.1 (empty: nobody, only an SSH tunnel).",
        "AIRGAP_ADMIN_CIDRS=",
        f"AIRGAP_DNS_SERVERS={comma(policy.dns_servers)}",
        f"AIRGAP_NTP_SERVERS={comma(policy.ntp_servers)}",
        "# host: this whole server and its containers are blocked from the internet; containers: only the stack.",
        f"AIRGAP_HOST_EGRESS={HOST_EGRESS}",
    ]


def validate_conf(recipe: dict, image: str, policy: Policy, upload_url: str = "") -> str:
    name = recipe["name"]
    ifaces = firewall.stack_interfaces(name)
    containers, optional = [], []
    for service in _services(recipe):
        containers.append(f"{name}-{service}")
    for model in recipe["models"]:
        (containers if model["autostart"] else optional).append(f"{name}-{model['service']}")
    checks = [
        f"{name}-open-webui|internal.webui_backend|http://envoy:{P['listener']}/v1/models|200|"
        "Open WebUI reaches the router (Envoy) and the model list",
        f"{name}-open-webui|internal.webui_local|http://127.0.0.1:8080/health|200|Open WebUI answers inside its container",
        f"{name}-envoy|internal.router_health|http://router:{P['router_api']}/health|200|Semantic Router answers",
    ]
    # A model that starts on demand is not running most of the time, and that is not a fault.
    for model in (m for m in recipe["models"] if m["autostart"]):
        checks.append(f"{name}-envoy|internal.model.{model['alias']}|http://{model['service']}:{P['vllm']}/v1/models|"
                      f"{model['alias']}|vLLM '{model['alias']}' serves its local model")
    if "prometheus" in recipe["components"]:
        checks.append(f"{name}-envoy|internal.prometheus|http://prometheus:9090/-/ready|200|Prometheus is ready")
    if "grafana" in recipe["components"]:
        checks.append(f"{name}-envoy|internal.grafana|http://grafana:3000/api/health|200|Grafana answers")
    service_names = ["router", "envoy", "open-webui", *[m["service"] for m in recipe["models"] if m["autostart"]]]
    allowed = [str(n) for n in policy.allowed_destinations()] + ["127.0.0.0/8", "::1/128"]
    q = shlex.quote
    lines = [
        f"# Air-Gap Validation settings for '{name}' (generated by LayerSmith {ls_config.VERSION}). Sourced by",
        "# bin/airgap-validate; edit AG_INTERNAL_NAMES to the DNS names clients use for this server.",
        f"AG_NAME={q(name)}",
        f"AG_TABLE={q(firewall.table_name(name))}",
        f"AG_BRIDGES={q(ifaces['internal'] + ' ' + ifaces['public'])}",
        f"AG_PROBE_IMAGE={q(image)}",
        f"AG_CONTAINERS={q(' '.join(containers))}",
        f"AG_OPTIONAL_CONTAINERS={q(' '.join(optional))}",
        f"AG_PUBLISH_ADDRESS={q(policy.publish_address)}",
        f"AG_PUBLISHED_PORTS={q(' '.join(map(str, published_ports(recipe))))}",
        f"AG_WEBUI_PORT={q(str(recipe['webui_port']))}",
        "AG_WEBUI_EXPECT='Open WebUI'",
        f"AG_INTERNAL_NAMES={q(' '.join(sorted(policy.listed_hosts())))}",
        f"AG_SERVICE_NAMES={q(' '.join(service_names))}",
        f"AG_ALLOWED={q(' '.join(allowed))}",
        f"AG_EXTERNAL_V4={q(' '.join(EXTERNAL_V4))}",
        f"AG_EXTERNAL_V6={q(' '.join(EXTERNAL_V6))}",
        f"AG_EXTERNAL_DNS={q(' '.join(EXTERNAL_DNS))}",
        f"AG_EXTERNAL_NAMES={q(' '.join(EXTERNAL_NAMES))}",
        f"AG_HOST_EGRESS={q(HOST_EGRESS)}",
        f"AG_OBSERVE_SECONDS={q(str(policy.observe_seconds))}",
        "# --upload <LayerSmith URL> posts the report here (LayerSmith's address is not known to the kit).",
        f"AG_UPLOAD_PATH={q(upload_url)}",
        "# The external interface is found from the route to 1.1.1.1; set it when there is no such route.",
        "AG_EXTERNAL_IFACE=",
        # Podman relabels the probe's read-only mount for SELinux; Docker on SELinux hosts accepts :z too.
        "AG_VOLUME_SUFFIX=,z",
        f"AG_PAGES={q('webui|http://127.0.0.1:8080/')}",
        f"AG_PAGES_FROM={q(name + '-open-webui')}",
        "AG_HTTP_CHECKS=(",
        *[f"  {q(c)}" for c in checks],
        ")",
    ]
    return "\n".join(lines) + "\n"


def validate_meta(recipe: dict, image: str, policy: Policy, build_id: str | None = None) -> dict:
    name = recipe["name"]
    containers = [f"{name}-{s}" for s in _services(recipe)]
    containers += [f"{name}-{m['service']}" for m in recipe["models"] if m["autostart"]]
    optional = [f"{name}-{m['service']}" for m in recipe["models"] if not m["autostart"]]
    required = ["host.firewall", "host.admin", "internal.dns_host", "internal.webui_host", "internal.webui_client",
                "internal.webui_backend", "internal.router_health", f"external.webui_resources.webui",
                "observe.blocked_attempts", "observe.leaks", "observe.telemetry", "observe.update-check",
                "observe.model-repository", "observe.external-api"]
    required += [f"internal.model.{m['alias']}" for m in recipe["models"] if m["autostart"]]
    for c in containers:
        required += [f"external.tcp4.{c}", f"external.tcp6.{c}", f"external.dns_direct.{c}", f"host.isolation.{c}"]
    if "prometheus" in recipe["components"]:
        required.append("internal.prometheus")
    if "grafana" in recipe["components"]:
        required.append("internal.grafana")
    return {
        "stack": name, "build_id": build_id, "image": image,
        "generated_by": f"LayerSmith {ls_config.VERSION}",
        "host_egress": HOST_EGRESS,
        "allowed": [str(n) for n in policy.allowed_destinations()],
        "clients": [str(n) for n in policy.client_networks()],
        "dns_servers": list(policy.dns_servers),
        "containers": containers + optional, "optional_containers": optional,
        "service_names": ["router", "envoy", "sync", "open-webui", "prometheus", "grafana", "dcgm-exporter",
                          *[m["service"] for m in recipe["models"]]],
        "internal_suffixes": list(policy.internal_domains),
        "required": sorted(set(required)),
        "not_fully_offline": components.not_fully_offline(component_ids(recipe)),
    }


def network_policy(recipe: dict, policy: Policy) -> tuple[dict, list[str]]:
    """(AIRGAP-STRICT policy of this stack, what must be completed on the server).

    Only the server knows the admin networks and the subnets the runtime gave the stack's networks. Those
    stay empty, so the role refuses the policy and names them, rather than guess at a firewall rule.
    The internal network has no route out, so it is declared but not probed: the test checks that it has none.
    """
    name = recipe["name"]
    runtime = recipe["runtime"]
    podman = runtime == "podman"
    public = f"{name}-public" if podman else f"{name}_public"
    internal = f"{name}-internal" if podman else f"{name}_internal"
    inspect = ("podman network inspect {} --format '{{{{range .Subnets}}}}{{{{.Subnet}}}} {{{{end}}}}'" if podman
               else "docker network inspect {} --format '{{{{range .IPAM.Config}}}}{{{{.Subnet}}}} {{{{end}}}}'")
    notes = [
        "admin_networks: the networks SSH comes from. The firewall keeps them open when it is loaded.",
        f"container_networks subnet and I-WEBUI destination: after llmstack up, {inspect.format(public)}",
    ]
    clients = [str(net) for net in policy.client_networks()]
    if not clients:
        notes.append("I-WEBUI sources: the networks that may open Open WebUI.")
    if podman:
        notes.append(f"I-STACK-DNS sources: the subnet of {internal}: {inspect.format(internal)}")
    else:
        notes.append("The test runs its container checks with Podman: containers on Docker are not tested.")
    ingress = [{"id": "I-WEBUI", "purpose": "Open WebUI from the client networks", "to": "containers",
                "sources": clients, "destination": [], "protocol": "tcp", "ports": [8080]}]
    if podman:
        # Netavark trusts a normal network's subnet in firewalld, not an internal one's: without this,
        # firewalld rejects the containers' lookups of each other's names (router, envoy) on the gateway.
        ingress += [{"id": f"I-STACK-DNS{suffix}", "purpose": f"container names on {internal}", "to": "host",
                     "sources": [], "protocol": proto, "ports": [53]} for suffix, proto in (("", "udp"), ("-TCP", "tcp"))]
    tests = {"startup_containers": [f"{name}-open-webui", f"{name}-router"] if podman else []}
    built = profile.from_settings(policy, deployment=name, ingress=ingress, tests=tests, notes=notes,
                                  container_networks=[{"name": public, "mode": "rootful", "subnet": ""},
                                                      {"name": internal, "mode": "internal"}])
    return built, notes


def files(recipe: dict, image: str, policy: Policy, build_id: str | None = None,
          upload_url: str = "") -> dict[str, tuple[str, int]]:
    out: dict[str, tuple[str, int]] = {}
    # Always: the containers must not reach the internet once the kit is on the GPU server, whatever
    # LayerSmith's own Strict Air-Gap setting (LayerSmith itself usually builds where the internet is open).
    out["firewall/airgap.nft.in"] = (nft_template(recipe), 0o644)
    published = {"open-webui": [8080]}
    out["k8s/networkpolicy.yaml"] = (k8s.yaml(policy, recipe["name"], published), 0o644)
    out["airgap/validate.conf"] = (validate_conf(recipe, image, policy, upload_url), 0o644)
    out["airgap/validate-meta.json"] = (json.dumps(validate_meta(recipe, image, policy, build_id), indent=2) + "\n",
                                        0o644)
    out["airgap/airgap-probe.py"] = (PROBE.read_text(encoding="utf-8"), 0o644)
    out["airgap/components.json"] = (json.dumps([c for c in components.describe(policy.strict)
                                                 if c["id"] in component_ids(recipe)], indent=2) + "\n", 0o644)
    out["airgap/policy.json"] = (json.dumps(policy.as_dict(), indent=2, default=list) + "\n", 0o644)
    out["bin/airgap-validate"] = (VALIDATE.read_text(encoding="utf-8"), 0o755)
    for path, (data, mode) in network_security_files(recipe, policy).items():
        out[f"network-security/{path}"] = (data.decode("utf-8"), mode)
    return out


def network_security_files(recipe: dict, policy: Policy) -> dict[str, tuple[bytes, int]]:
    return profile.bundle_files(*network_policy(recipe, policy))
