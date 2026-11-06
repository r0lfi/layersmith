#!/usr/bin/env python3
"""Validate an AIRGAP-STRICT network policy before any firewall rule is generated or loaded.

Standard library only: Ansible runs it on the controller (`validate_policy.py policy.json`)
and LayerSmith imports it, so both refuse exactly the same policies.

Exit 0 with warnings on stderr, or exit 2 with every error. The checks are about safety:
nothing may open egress to "anything" (0.0.0.0/0, ::/0, a whole public range), every rule
has a unique ID and a purpose, and administration access must stay reachable.
"""

from __future__ import annotations

import ipaddress
import json
import re
import sys

PROFILE = "AIRGAP-STRICT"
BACKENDS = ("firewalld", "nftables")
ACTIONS = ("drop", "reject")
PROTOCOLS = ("tcp", "udp", "sctp", "icmp", "ipv6-icmp", "any")
EGRESS_FROM = ("host", "containers")
INGRESS_TO = ("host", "containers")
ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,23}$")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$")
RATE_RE = re.compile(r"^[1-9][0-9]{0,4}/[smhd]$")
HOSTPORT_RE = re.compile(r"^[A-Za-z0-9.-]+:[0-9]{1,5}$")
USER_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")
#: Free text that ends up in generated shell configuration and XML: no quotes, $, backslash, | or <>.
TEXT_RE = re.compile(r"^[^'\"$`\\|<>&\n]{0,200}$")
CONTAINER_RE = re.compile(r"^(?:[a-z_][a-z0-9_-]{0,31}@)?[A-Za-z0-9*][A-Za-z0-9_.-]{0,127}$")
EXCEPTION_ALLOWS = re.compile(r"^(privileged|network:host|cap:[A-Z_]{2,32}|mount:/[A-Za-z0-9_./-]{1,200})$")
RESERVED_IDS = ("LS-H-DENY", "LS-F-DENY", "LS-H-BASE", "LS-F-BASE", "LS-I-ADMIN")
#: Prefixes larger than this are not "explicit internal destinations" any more.
MAX_PREFIX = {4: 8, 6: 32}


class Report:
    def __init__(self):
        self.errors: list[str] = []
        self.warnings: list[str] = []

    def error(self, msg: str) -> None:
        self.errors.append(msg)

    def warn(self, msg: str) -> None:
        self.warnings.append(msg)


def _net(value, where: str, rep: Report, *, allow_public: bool = False):
    try:
        net = ipaddress.ip_network(str(value).strip(), strict=False)
    except ValueError:
        rep.error(f"{where}: {value!r} is not an IP address or CIDR. Firewall rules need addresses; "
                  "resolve the host name to its internal address(es) and list those.")
        return None
    if net.prefixlen == 0:
        rep.error(f"{where}: {net} means 'everything' and is never allowed in {PROFILE}.")
        return None
    if net.prefixlen < MAX_PREFIX[net.version]:
        rep.error(f"{where}: {net} is wider than /{MAX_PREFIX[net.version]}. List the internal networks "
                  "or hosts that are really needed.")
        return None
    if not allow_public and not (net.is_private or net.is_link_local):
        rep.warn(f"{where}: {net} is not a private range. Allowed (internal networks need not be RFC 1918), "
                 "but confirm that it is internal and not on the internet.")
    return net


def _ports(entry: dict, where: str, rep: Report) -> list[str]:
    proto = entry.get("protocol", "tcp")
    ports = entry.get("ports", [])
    if proto in ("icmp", "ipv6-icmp", "any"):
        if ports:
            rep.error(f"{where}: protocol {proto} takes no ports.")
        return []
    if not ports:
        rep.error(f"{where}: protocol {proto} needs at least one port (no 'all ports' allowlists).")
        return []
    out = []
    for port in ports:
        text = str(port)
        parts = text.split("-")
        try:
            numbers = [int(p) for p in parts]
        except ValueError:
            rep.error(f"{where}: port {text!r} is not a number or range.")
            continue
        if len(numbers) > 2 or not all(1 <= n <= 65535 for n in numbers) or numbers != sorted(numbers):
            rep.error(f"{where}: port {text!r} is not valid (1-65535, or a range like 8000-8010).")
            continue
        if len(numbers) == 2 and numbers[1] - numbers[0] > 1000:
            rep.error(f"{where}: port range {text} spans more than 1000 ports.")
            continue
        out.append(text)
    return out


def _common(entry: dict, where: str, rep: Report, ids: set) -> None:
    rid = str(entry.get("id", ""))
    if not ID_RE.match(rid):
        rep.error(f"{where}: id {rid!r} is missing or not valid (letter first, up to 24 of A-Z a-z 0-9 _ . -).")
    elif rid in ids or rid in RESERVED_IDS:
        rep.error(f"{where}: id {rid} is used twice (or reserved).")
    ids.add(rid)
    if not str(entry.get("purpose", "")).strip():
        rep.error(f"{where}: every rule needs a purpose (why it is allowed); it goes into NETWORK-POLICY.md.")
    elif not TEXT_RE.match(str(entry["purpose"])):
        rep.error(f"{where}: purpose may not contain quotes, $, `, backslash, |, <, > or &.")
    if entry.get("protocol", "tcp") not in PROTOCOLS:
        rep.error(f"{where}: protocol {entry.get('protocol')!r} is not one of {', '.join(PROTOCOLS)}.")


def validate(policy: dict) -> Report:
    rep = Report()
    if policy.get("profile") != PROFILE:
        rep.error(f"profile must be {PROFILE}.")
    if not NAME_RE.match(str(policy.get("deployment", ""))):
        rep.error("deployment must be a short name (letters, digits, _ . -).")
    if policy.get("backend") not in BACKENDS:
        rep.error(f"backend must be one of {', '.join(BACKENDS)}.")
    if policy.get("egress_action") not in ACTIONS:
        rep.error(f"egress_action must be one of {', '.join(ACTIONS)}.")
    if not RATE_RE.match(str(policy.get("log_rate", ""))):
        rep.error("log_rate must look like 30/m (count per s, m, h or d).")
    try:
        minutes = int(policy.get("rollback_minutes", 0))
        if not 2 <= minutes <= 60:
            raise ValueError
    except (TypeError, ValueError):
        rep.error("rollback_minutes must be between 2 and 60.")

    admin = [n for i, v in enumerate(policy.get("admin_networks") or [])
             if (n := _net(v, f"admin_networks[{i}]", rep))]
    if not admin:
        rep.error("admin_networks is empty: the administration network must be listed so SSH keeps working "
                  "when the policy is loaded.")
    for i, entry in enumerate(policy.get("admin_ports") or []):
        where = f"admin_ports[{i}]"
        if entry.get("protocol", "tcp") not in ("tcp", "udp"):
            rep.error(f"{where}: protocol must be tcp or udp.")
        _ports({"protocol": entry.get("protocol", "tcp"), "ports": [entry.get("port")]}, where, rep)
    if not policy.get("admin_ports"):
        rep.error("admin_ports is empty (normally 22/tcp).")

    for key in ("dns_servers", "ntp_servers"):
        for i, value in enumerate(policy.get(key) or []):
            net = _net(value, f"{key}[{i}]", rep)
            if net and net.num_addresses != 1:
                rep.error(f"{key}[{i}]: {net} must be a single address.")
    if not policy.get("dns_servers"):
        rep.warn("No internal DNS servers: the host and its containers cannot resolve names outside /etc/hosts "
                 "and the container networks, and every DNS query is blocked.")

    ids: set[str] = set()
    for i, entry in enumerate(policy.get("egress") or []):
        where = f"egress[{i}] ({entry.get('id', '?')})"
        _common(entry, where, rep, ids)
        sources = entry.get("from") or []
        if not sources or any(s not in EGRESS_FROM for s in sources):
            rep.error(f"{where}: from must list host and/or containers.")
        dests = entry.get("destination") or []
        if not dests:
            rep.error(f"{where}: destination is empty.")
        for j, value in enumerate(dests):
            _net(value, f"{where}.destination[{j}]", rep)
        for j, value in enumerate(entry.get("source") or []):
            _net(value, f"{where}.source[{j}]", rep)
        _ports(entry, where, rep)
        if entry.get("protocol") == "any":
            rep.warn(f"{where}: protocol any opens every port to {', '.join(map(str, dests))}. Prefer ports.")

    for i, entry in enumerate(policy.get("ingress") or []):
        where = f"ingress[{i}] ({entry.get('id', '?')})"
        _common(entry, where, rep, ids)
        if entry.get("to") not in INGRESS_TO:
            rep.error(f"{where}: to must be host or containers.")
        if not entry.get("sources"):
            rep.error(f"{where}: sources is empty (who may connect).")
        for j, value in enumerate(entry.get("sources") or []):
            _net(value, f"{where}.sources[{j}]", rep)
        if entry.get("to") == "containers" and not entry.get("destination"):
            rep.error(f"{where}: ingress to containers needs destination (the container network or address).")
        for j, value in enumerate(entry.get("destination") or []):
            _net(value, f"{where}.destination[{j}]", rep)
        _ports(entry, where, rep)

    names: set[str] = set()
    for i, net in enumerate(policy.get("container_networks") or []):
        where = f"container_networks[{i}]"
        if not NAME_RE.match(str(net.get("name", ""))) or net.get("name") in names:
            rep.error(f"{where}: name missing, not valid or used twice.")
        names.add(net.get("name"))
        if net.get("mode", "rootful") not in ("rootful", "rootless", "internal"):
            rep.error(f"{where}: mode must be rootful, rootless or internal (no route out: declared, not probed).")
        if net.get("mode") == "rootless" and not USER_RE.match(str(net.get("user", ""))):
            rep.error(f"{where}: a rootless network needs the user that owns it.")
        for key in ("subnet", "subnet6"):
            if net.get(key):
                _net(net[key], f"{where}.{key}", rep)
        if net.get("mode", "rootful") == "rootful" and not net.get("subnet"):
            rep.error(f"{where}: a rootful network needs its subnet (fixed, so the firewall can name it).")

    for i, exc in enumerate(policy.get("exceptions") or []):
        where = f"exceptions[{i}]"
        for key in ("id", "what", "reason", "approved_by"):
            if not str(exc.get(key, "")).strip():
                rep.error(f"{where}: {key} is required - an exception without a reason and an approver is not one.")
            elif not TEXT_RE.match(str(exc[key])):
                rep.error(f"{where}: {key} may not contain quotes, $, `, backslash, |, <, > or &.")
        for c in exc.get("containers") or []:
            if not CONTAINER_RE.match(str(c)):
                rep.error(f"{where}: container {c!r} is not a container name (user@name for rootless).")
        for a in exc.get("allows") or []:
            if not EXCEPTION_ALLOWS.match(str(a)):
                rep.error(f"{where}: allows {a!r} must be privileged, network:host, cap:NAME or mount:/path.")

    for i, test in enumerate((policy.get("tests") or {}).get("allowed") or []):
        where = f"tests.allowed[{i}]"
        if not HOSTPORT_RE.match(str(test.get("target", ""))) and not str(test.get("target", "")).startswith("["):
            rep.error(f"{where}: target must be host:port or [ipv6]:port.")
        if test.get("protocol", "tcp") not in ("tcp", "udp", "http", "https", "dns"):
            rep.error(f"{where}: protocol must be tcp, udp, http, https or dns.")
        if not ID_RE.match(str(test.get("id", ""))):
            rep.error(f"{where}: id is missing or not valid.")
        for key in ("name", "path", "name_to_resolve"):
            if not TEXT_RE.match(str(test.get(key, ""))):
                rep.error(f"{where}: {key} may not contain quotes, $, `, backslash, |, <, > or &.")
        ctx = str(test.get("context", "host"))
        nets = {n.get("name") for n in policy.get("container_networks") or []}
        users = {f"{n.get('user')}:{n.get('name')}" for n in policy.get("container_networks") or []}
        if ctx != "host" and ctx.removeprefix("container:") not in nets | users:
            rep.error(f"{where}: context {ctx!r} must be host or container:<a container_networks name>.")
    for i, target in enumerate((policy.get("tests") or {}).get("blocked_internal") or []):
        text = str(target)
        host, _, port = text.rpartition(":")
        host = host.strip("[]")
        try:
            ipaddress.ip_address(host)
            if not 1 <= int(port) <= 65535:
                raise ValueError
        except ValueError:
            rep.error(f"tests.blocked_internal[{i}]: {text!r} must be address:port ([ipv6]:port), e.g. 10.0.0.1:443.")
    for i, c in enumerate((policy.get("tests") or {}).get("startup_containers") or []):
        if not CONTAINER_RE.match(str(c)):
            rep.error(f"tests.startup_containers[{i}]: {c!r} is not a container name (user@name for rootless).")
    if policy.get("syslog_target") and not HOSTPORT_RE.match(str(policy["syslog_target"])):
        rep.error("syslog_target must be host:port (TCP).")
    return rep


def _entry(entry: dict, **defaults) -> dict:
    out = {**defaults, **entry}
    out["protocol"] = str(out.get("protocol") or "tcp")
    out["ports"] = [str(p) for p in out.get("ports") or []]
    for key in ("destination", "source", "sources", "from"):
        if key in out or key in defaults:
            out[key] = [str(v) for v in out.get(key) or []]
    return out


def normalize(policy: dict) -> dict:
    """The policy as the templates read it: every field present, DNS/NTP rules added, subnets collected.

    Derived fields start with an underscore and are never written back to airgap-policy.yml.
    """
    p = dict(policy)
    egress = [_entry(e, source=[], destination=[], **{"from": []}) for e in p.get("egress") or []]
    auto = []
    if p.get("dns_servers"):
        for proto in ("udp", "tcp"):
            auto.append(_entry({"id": f"LS-DNS-{proto.upper()}", "from": ["host", "containers"],
                                "destination": p["dns_servers"], "protocol": proto, "ports": [53],
                                "purpose": "Internal DNS servers (the only servers port 53 may go to)"}, source=[]))
    if p.get("ntp_servers"):
        auto.append(_entry({"id": "LS-NTP", "from": ["host"], "destination": p["ntp_servers"],
                            "protocol": "udp", "ports": [123], "purpose": "Internal NTP servers"}, source=[]))
    p["egress"] = egress
    p["ingress"] = [_entry(e, sources=[], destination=[]) for e in p.get("ingress") or []]
    p["admin_ports"] = [{"port": str(a.get("port")), "protocol": a.get("protocol", "tcp")}
                        for a in p.get("admin_ports") or []]
    p["container_networks"] = [{"mode": "rootful", "subnet": "", "subnet6": "", "user": "", **n}
                               for n in p.get("container_networks") or []]
    p["_egress_rules"] = auto + egress
    p["_container_subnets"] = [n[k] for n in p["container_networks"] if n["mode"] == "rootful"
                               for k in ("subnet", "subnet6") if n[k]]
    p["_action"] = str(p.get("egress_action", "drop")).upper()
    return p


def source_is_admin(policy: dict, address: str) -> bool:
    """True when ADDRESS (the controller's SSH source) is inside one of the admin networks."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    for value in policy.get("admin_networks") or []:
        try:
            net = ipaddress.ip_network(str(value), strict=False)
        except ValueError:
            continue
        if ip.version == net.version and ip in net:
            return True
    return False


def main(argv: list[str]) -> int:
    emit = "--emit" in argv
    source = ""
    args = []
    rest = iter(argv[1:])
    for a in rest:
        if a == "--emit":
            continue
        if a == "--admin-source":
            source = next(rest, "")
            continue
        args.append(a)
    if len(args) != 1:
        print(f"usage: {argv[0]} [--emit] [--admin-source IP] policy.json\n"
              "  --emit          print the normalized policy as JSON\n"
              "  --admin-source  fail unless IP (the controller's SSH source) is in admin_networks", file=sys.stderr)
        return 64
    with open(args[0], encoding="utf-8") as handle:
        policy = json.load(handle)
    rep = validate(policy)
    if source and not source_is_admin(policy, source):
        rep.error(f"this controller connects from {source}, which is not in admin_networks: loading the policy "
                  "could lock it out. Add the address (or its network) to admin_networks, or set "
                  "layersmith_airgap_skip_admin_check: true if another path is guaranteed.")
    for msg in rep.warnings:
        print(f"WARNING: {msg}", file=sys.stderr)
    for msg in rep.errors:
        print(f"ERROR: {msg}", file=sys.stderr)
    if rep.errors:
        print(f"{len(rep.errors)} error(s): the policy was not applied.", file=sys.stderr)
        return 2
    if emit:
        print(json.dumps(normalize(policy), indent=1, sort_keys=True))
    else:
        print(f"policy {policy.get('deployment')}: OK ({len(rep.warnings)} warning(s))")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
