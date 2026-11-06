"""Network Security Profile AIRGAP-STRICT: default deny egress, explicit internal allowlist,
firewall logging, verifiable security tests - for any build or deployment.

LayerSmith does not touch a firewall here. It generates, for one deployment:

  airgap-policy.yml        the source of everything below (Ansible variables, kept in Git)
  airgap-apply.yml         playbook: validate, back up, load, rollback timer, confirm, test
  roles/layersmith_airgap  the role (templates, test script, rollback, validator)
  SECURITY.md, NETWORK-POLICY.md, FIREWALL-RULES.md   rendered from the same templates
  AIRGAP-TEST-REPORT.txt   placeholder until the test has run on the target host
  preview/                 the firewall files and test configuration the role will write

The role's Jinja templates are the single definition of the rules. Ansible renders them on the
target host; LayerSmith renders the same files with jinja2 for the bundle and the preview, from the
same normalized policy (files/validate_policy.py, which both use).
"""

from __future__ import annotations

import copy
import importlib.util
import ipaddress
import json
import socket
import time
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

PROFILE = "AIRGAP-STRICT"
ANSIBLE = Path(__file__).with_name("ansible")
ROLE = ANSIBLE / "roles" / "layersmith_airgap"
DOC_FILES = ("SECURITY.md", "NETWORK-POLICY.md", "FIREWALL-RULES.md")
STATE_DIR = "/var/lib/layersmith-airgap"
ETC_DIR = "/etc/layersmith-airgap"


@lru_cache(maxsize=1)
def validator():
    """files/validate_policy.py as a module: the role's own validator, so both refuse the same policies."""
    spec = importlib.util.spec_from_file_location("layersmith_airgap_validate", ROLE / "files" / "validate_policy.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def defaults() -> dict:
    return json.loads((ROLE / "files" / "policy-defaults.json").read_text(encoding="utf-8"))


def merge(base: dict, override: dict) -> dict:
    """Ansible's combine(recursive=True): dictionaries merge, everything else (lists too) replaces."""
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def check(policy: dict) -> tuple[list[str], list[str]]:
    """(errors, warnings) of a policy merged with the defaults."""
    report = validator().validate(merge(defaults(), policy))
    return report.errors, report.warnings


def normalized(policy: dict) -> dict:
    return validator().normalize(merge(defaults(), policy))


# ------------------------------------------------------------ building a policy

#: host -> (time, addresses). The stack's kit view is polled, and a name that does not resolve can take seconds.
_LOOKUPS: dict[str, tuple[float, list[str]]] = {}
LOOKUP_SECONDS = 60


def _lookup(host: str) -> list[str]:
    cached = _LOOKUPS.get(host)
    if cached and time.monotonic() - cached[0] < LOOKUP_SECONDS:
        return cached[1]
    try:
        addresses = sorted({info[4][0] for info in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)})
    except OSError:
        addresses = []
    _LOOKUPS[host] = (time.monotonic(), addresses)
    return addresses


def _resolve_internal(host: str, is_internal) -> list[str]:
    """Internal addresses of HOST (a name or an address). Public answers are dropped, never allowed."""
    host = host.strip("[]")
    try:
        return [str(ipaddress.ip_address(host))] if is_internal(host) else []
    except ValueError:
        pass
    return [address for address in _lookup(host) if is_internal(address)]


def endpoint_entry(rule_id: str, purpose: str, url_or_hostport: str, *, sources=("host", "containers"),
                   is_internal=None, notes: list | None = None) -> dict:
    """An egress entry for an internal URL or host:port. The name is resolved here; the firewall needs
    addresses. An unresolvable or non-internal name gives an entry with no destination, which the
    validator refuses with its ID - the deployment fails visibly instead of opening anything."""
    text = url_or_hostport if "://" in url_or_hostport else f"tcp://{url_or_hostport}"
    parts = urlsplit(text)
    host = parts.hostname or ""
    port = parts.port or {"https": 443, "http": 80}.get(parts.scheme, 0)
    internal = is_internal or (lambda a: ipaddress.ip_address(a).is_private)
    addresses = _resolve_internal(host, internal) if host else []
    entry = {"id": rule_id, "purpose": purpose, "from": list(sources), "destination": addresses,
             "protocol": "tcp", "ports": [port] if port else []}
    if notes is not None and not addresses:
        notes.append(f"{rule_id}: {host or url_or_hostport} did not resolve to an internal address from LayerSmith; "
                     "set its address in airgap-policy.yml (destination) before applying.")
    entry["_host"] = host
    return entry


def from_settings(airgap_policy, *, deployment: str, admin_networks=(), backend: str = "firewalld",
                  egress=(), ingress=(), container_networks=(), tests=None, exceptions=(),
                  egress_action: str = "drop", syslog_target: str = "", notes: list | None = None) -> dict:
    """An AIRGAP-STRICT policy for one deployment: LayerSmith's air-gap settings (DNS, NTP, registry,
    mirrors, internal APIs) plus what the deployment itself needs."""
    notes = notes if notes is not None else []
    is_internal = airgap_policy.is_internal_ip
    entries = []
    if airgap_policy.registry:
        entries.append(endpoint_entry("E-REGISTRY", "internal container registry (image pulls by the host)",
                                      f"https://{airgap_policy.registry.split('/', 1)[0]}", sources=("host",),
                                      is_internal=is_internal, notes=notes))
    for n, (name, url) in enumerate(sorted(airgap_policy.repositories.items()), 1):
        label = name if "://" not in name else urlsplit(name).hostname
        entries.append(endpoint_entry(f"E-MIRROR-{n}", f"internal package mirror for {label}", url,
                                      sources=("host",), is_internal=is_internal, notes=notes))
    for n, url in enumerate(airgap_policy.api_endpoints, 1):
        entries.append(endpoint_entry(f"E-API-{n}", f"internal API {urlsplit(url).hostname}", url,
                                      is_internal=is_internal, notes=notes))
    entries += [dict(e) for e in egress]
    # One entry per destination host:port pair is enough: merge entries with identical targets.
    seen, merged = {}, []
    for e in entries:
        key = (tuple(e["destination"]), e["protocol"], tuple(map(str, e.get("ports", []))), tuple(e["from"]))
        if e["destination"] and key in seen:
            seen[key]["purpose"] += f"; {e['purpose']}"
            continue
        seen[key] = e
        merged.append(e)
    for e in merged:
        e.pop("_host", None)
    policy = {
        "profile": PROFILE,
        "deployment": deployment,
        "backend": backend,
        "egress_action": egress_action,
        "admin_networks": list(admin_networks),
        "dns_servers": [str(ipaddress.ip_network(s, strict=False).network_address) for s in airgap_policy.dns_servers],
        "ntp_servers": [str(ipaddress.ip_network(s, strict=False).network_address) for s in airgap_policy.ntp_servers],
        "egress": merged,
        "ingress": list(ingress),
        "container_networks": list(container_networks),
        "exceptions": list(exceptions),
        "syslog_target": syslog_target,
    }
    if tests:
        policy["tests"] = tests
    return policy


# ------------------------------------------------------------------- rendering

def _environment():
    import jinja2

    # The same settings as Ansible's template module: trim_blocks on, trailing newline kept.
    return jinja2.Environment(loader=jinja2.FileSystemLoader(str(ROLE / "templates")), trim_blocks=True,
                              keep_trailing_newline=True, undefined=jinja2.StrictUndefined, autoescape=False)


def render_template(name: str, policy: dict) -> str:
    return _environment().get_template(name).render(lsag=normalized(policy), lsag_state_dir=STATE_DIR,
                                                    lsag_etc_dir=ETC_DIR)


def firewall_files(policy: dict) -> dict[str, str]:
    """The firewall files the role installs, as they will be on the target."""
    p = normalized(policy)
    if p["backend"] == "firewalld":
        files = {f"firewalld/policies/{name}.xml": render_template(f"firewalld/{name}.xml.j2", policy)
                 for name in ("layersmith-airgap-admin", "layersmith-airgap-host-egress", "layersmith-airgap-forward")}
        files["firewalld/layersmith-airgap-inbound.nft"] = render_template(
            "firewalld/layersmith-airgap-inbound.nft.j2", policy)
        return files
    return {"nftables/layersmith-airgap.nft": render_template("nftables/layersmith-airgap.nft.j2", policy)}


def _yaml_scalar(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return json.dumps(str(value))  # a JSON string is a valid YAML scalar


def to_yaml(value, indent: int = 0) -> str:
    """YAML for the policy's shapes (dicts, lists, scalars); no PyYAML in LayerSmith."""
    pad = " " * indent
    if isinstance(value, dict):
        if not value:
            return "{}"
        lines = []
        for key, item in value.items():
            if isinstance(item, (dict, list)) and item:
                lines.append(f"{pad}{key}:\n{to_yaml(item, indent + 2)}")
            else:
                lines.append(f"{pad}{key}: {to_yaml(item) if isinstance(item, (dict, list)) else _yaml_scalar(item)}")
        return "\n".join(lines)
    if isinstance(value, list):
        if not value:
            return "[]"
        if all(not isinstance(v, (dict, list)) for v in value):
            return pad + "- " + f"\n{pad}- ".join(_yaml_scalar(v) for v in value)
        lines = []
        for item in value:
            text = to_yaml(item, indent + 2)
            lines.append(f"{pad}- {text.lstrip()}")
        return "\n".join(lines)
    return _yaml_scalar(value)


POLICY_HEADER = """\
# LayerSmith {profile} network policy for {deployment}
#
# The single source of the host firewall, its logging, the documentation and the tests of this
# deployment. Keep it in Git. Change it here, then apply with Ansible:
#
#   ansible-playbook -i inventory.ini airgap-apply.yml --check --diff   # what would change
#   ansible-playbook -i inventory.ini airgap-apply.yml                  # validate, apply, confirm, test
#
# Every field and its default: roles/layersmith_airgap/files/policy-defaults.json and NETWORK-POLICY.md.
# Destinations are addresses or CIDRs (the firewall cannot use names); 0.0.0.0/0, ::/0 and ranges
# wider than /8 (IPv4) or /32 (IPv6) are refused. Every rule needs an id and a purpose.
#
{notes}layersmith_airgap:
"""


def policy_yaml(policy: dict, notes: list[str] = ()) -> str:
    note_text = "".join(f"# TODO {n}\n" for n in notes)
    if note_text:
        note_text += "#\n"
    return (POLICY_HEADER.format(profile=PROFILE, deployment=policy.get("deployment", ""), notes=note_text)
            + to_yaml(policy, 2) + "\n")


def not_run_report(policy: dict) -> str:
    p = normalized(policy)
    return (
        "LayerSmith AIRGAP-STRICT network test report\n"
        "============================================\n\n"
        f"Deployment:        {p['deployment']}\n"
        "Host:              (not tested yet)\n\n"
        "RESULT: NOT RUN\n\n"
        "This deployment is not approved until the test has run on the target host:\n\n"
        "  ansible-playbook -i inventory.ini airgap-apply.yml -e layersmith_airgap_test_after_reboot=true\n\n"
        "or, on the host after the role has been applied:\n\n"
        "  sudo layersmith-airgap-test --phase initial\n"
        "  sudo firewall-cmd --reload && sudo layersmith-airgap-test --phase after-reload\n"
        "  sudo reboot   # then: sudo layersmith-airgap-test --phase after-reboot\n\n"
        f"Each run writes AIRGAP-TEST-REPORT.txt to {STATE_DIR}/reports/<time>-<phase>/ (latest: .../latest/);\n"
        "the playbook fetches the reports to ./reports/<host>/. Replace this file with them.\n")


README = """\
# Network security: {deployment} ({profile})

**Default deny egress + explicit internal allowlist + firewall logging + verifiable tests.**

LayerSmith generated this directory; it has not changed any firewall. Apply it on the target
host(s) in a controlled way:

1. Review and complete `airgap-policy.yml` (admin networks, internal endpoints, container networks).
   Lines starting with `# TODO` must be resolved: the playbook refuses an incomplete policy.
2. Put this directory in Git.
3. Add the hosts to `inventory.ini` (copy `inventory.ini.example`).
4. `ansible-playbook airgap-apply.yml --check --diff`, then `ansible-playbook airgap-apply.yml`.
   The playbook validates the policy, backs up the firewall, loads the rules with a
   {minutes}-minute automatic rollback, confirms only when a new SSH connection works, and runs the
   test (also after a reload; add `-e layersmith_airgap_test_after_reboot=true` for the reboot test).
5. Hand `SECURITY.md`, `NETWORK-POLICY.md`, `FIREWALL-RULES.md` and the fetched
   `reports/<host>/*.txt` (AIRGAP-TEST-REPORT) to the security team.

Without Ansible on the controller: copy the directory to the host and run
`ansible-playbook -i localhost, -c local airgap-apply.yml` there (ansible-core from the
distribution's AppStream / internal mirror).

| File | |
|---|---|
| `airgap-policy.yml` | the policy: the only file to edit |
| `airgap-apply.yml`, `ansible.cfg`, `roles/` | the playbook and role |
| `SECURITY.md`, `NETWORK-POLICY.md`, `FIREWALL-RULES.md` | documentation, rendered from the policy (the role writes them again to `/etc/layersmith-airgap/docs/` on each host) |
| `AIRGAP-TEST-REPORT.txt` | NOT RUN until the test has run on the host |
| `preview/` | the firewall files and test configuration as the role will write them |
"""


def bundle_files(policy: dict, notes: list[str] = ()) -> dict[str, tuple[bytes, int]]:
    """Every file of the network-security directory: relative path -> (content, mode)."""
    files: dict[str, tuple[bytes, int]] = {}
    for path in sorted(ANSIBLE.rglob("*")):
        if path.is_file() and "__pycache__" not in path.parts:
            mode = 0o755 if path.name in ("airgap-test.sh", "layersmith-airgap-rollback", "validate_policy.py") else 0o644
            files[str(path.relative_to(ANSIBLE))] = (path.read_bytes(), mode)
    files["inventory.ini.example"] = (
        b"# Hosts the policy is applied to (one deployment per policy file).\n[airgap]\n"
        b"gpu-node-01.example.internal ansible_user=admin\n", 0o644)
    files["airgap-policy.yml"] = (policy_yaml(policy, notes).encode(), 0o644)
    p = normalized(policy)
    for name in DOC_FILES:
        files[name] = (render_template(f"docs/{name}.j2", policy).encode(), 0o644)
    files["AIRGAP-TEST-REPORT.txt"] = (not_run_report(policy).encode(), 0o644)
    for path, text in firewall_files(policy).items():
        files[f"preview/{path}"] = (text.encode(), 0o644)
    files["preview/airgap-test.conf"] = (render_template("airgap-test.conf.j2", policy).encode(), 0o644)
    files["README.md"] = (README.format(deployment=p["deployment"], profile=PROFILE,
                                        minutes=p["rollback_minutes"]).encode(), 0o644)
    return files


def summary(policy: dict, notes: list[str] = ()) -> dict:
    """For the API and the build page: the policy, its problems, the allowlist and the rendered files."""
    errors, warnings = check(policy)
    p = normalized(policy)
    return {
        "profile": PROFILE,
        "deployment": p["deployment"],
        "backend": p["backend"],
        "errors": errors,
        "warnings": warnings,
        "notes": list(notes),
        "egress": [{k: e[k] for k in ("id", "from", "destination", "protocol", "ports", "purpose")}
                   for e in p["_egress_rules"]],
        "ingress": p["ingress"],
        "container_networks": p["container_networks"],
        "exceptions": p["exceptions"],
        "files": sorted(bundle_files(policy, notes)),
    }
