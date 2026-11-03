"""LayerSmith's air-gap policy: what is internal, what is allowed, and whether it is enforced.

Settings come from the environment first and from the Settings page second.
A value set in the environment is pinned and shown read-only, like the storage
paths. Every variable has a LAYERSMITH_ name; the bare names from the
air-gap specification (STRICT_AIRGAP_MODE, ALLOWED_INTERNAL_CIDRS, ...) are
accepted too, so an existing environment file works unchanged.

"Internal" is never guessed from RFC 1918: an address is internal only when it
is inside ALLOWED_INTERNAL_CIDRS (or is one of the listed DNS/NTP servers),
and a host name is internal when it is listed (registry, repositories, API
endpoints), ends in one of INTERNAL_DOMAINS, or resolves only to internal
addresses.
"""

from __future__ import annotations

import ipaddress
import os
import re
import socket
import threading
from dataclasses import dataclass, field, fields
from urllib.parse import urlsplit

KEY = "airgap"

#: Known repository names -> (kind, upstream URL prefixes the internal mirror stands in for).
#: The mirror must serve the same tree as the upstream (a proxy/remote repository in Nexus,
#: Artifactory, Pulp or a plain rsync mirror); LayerSmith swaps the prefix and nothing else.
#: Upstreams were read from the repository files of each base image in core.catalog.
KNOWN_REPOSITORIES: dict[str, tuple[str, tuple[str, ...]]] = {
    "pypi": ("pypi", ("https://pypi.org/simple", "https://files.pythonhosted.org")),
    "npm": ("npm", ("https://registry.npmjs.org",)),
    "huggingface": ("hf", ("https://huggingface.co",)),
    "debian": ("deb", ("http://deb.debian.org/debian", "https://deb.debian.org/debian")),
    "debian-security": ("deb", ("http://deb.debian.org/debian-security", "https://deb.debian.org/debian-security",
                                "http://security.debian.org/debian-security")),
    "ubuntu": ("deb", ("http://archive.ubuntu.com/ubuntu", "https://archive.ubuntu.com/ubuntu")),
    "ubuntu-security": ("deb", ("http://security.ubuntu.com/ubuntu", "https://security.ubuntu.com/ubuntu")),
    "ubuntu-ports": ("deb", ("http://ports.ubuntu.com/ubuntu-ports", "https://ports.ubuntu.com/ubuntu-ports")),
    "alpine": ("apk", ("https://dl-cdn.alpinelinux.org/alpine", "http://dl-cdn.alpinelinux.org/alpine")),
    "almalinux": ("rpm", ("https://repo.almalinux.org/almalinux",)),
    "rocky": ("rpm", ("http://dl.rockylinux.org/$contentdir", "https://dl.rockylinux.org/$contentdir")),
    "centos-stream": ("rpm", ("https://mirror.stream.centos.org",)),
    "fedora": ("rpm", ("http://download.example/pub/fedora/linux", "https://download.example/pub/fedora/linux")),
    "epel": ("rpm", ("https://download.example/pub/epel", "http://download.example/pub/epel")),
    "nvidia-cuda": ("deb", ("https://developer.download.nvidia.com/compute/cuda/repos",)),
}

#: Settings field -> environment variables (first wins) and how the value is parsed.
ENVIRONMENT = {
    "strict": ("LAYERSMITH_STRICT_AIRGAP_MODE", "STRICT_AIRGAP_MODE"),
    "allow_internal": ("LAYERSMITH_ALLOW_INTERNAL_NETWORK_ACCESS", "ALLOW_INTERNAL_NETWORK_ACCESS"),
    "internal_cidrs": ("LAYERSMITH_ALLOWED_INTERNAL_CIDRS", "ALLOWED_INTERNAL_CIDRS"),
    "client_cidrs": ("LAYERSMITH_ALLOWED_LAN_CIDRS", "ALLOWED_LAN_CIDRS"),
    "dns_servers": ("LAYERSMITH_INTERNAL_DNS_SERVERS", "INTERNAL_DNS_SERVERS"),
    "ntp_servers": ("LAYERSMITH_INTERNAL_NTP_SERVERS", "INTERNAL_NTP_SERVERS"),
    "registry": ("LAYERSMITH_INTERNAL_REGISTRY", "INTERNAL_REGISTRY"),
    "registry_layout": ("LAYERSMITH_INTERNAL_REGISTRY_LAYOUT",),
    "repositories": ("LAYERSMITH_INTERNAL_REPOSITORIES", "INTERNAL_REPOSITORIES"),
    "api_endpoints": ("LAYERSMITH_INTERNAL_API_ENDPOINTS", "INTERNAL_API_ENDPOINTS"),
    "internal_domains": ("LAYERSMITH_INTERNAL_DOMAINS", "INTERNAL_DOMAINS"),
    "publish_address": ("LAYERSMITH_PUBLISH_ADDRESS", "PUBLISH_ADDRESS"),
    "published_ports": ("LAYERSMITH_PUBLISHED_PORTS", "PUBLISHED_PORTS"),
    "host_egress": ("LAYERSMITH_AIRGAP_HOST_EGRESS",),
    "internal_ca": ("LAYERSMITH_INTERNAL_CA_FILE", "INTERNAL_CA_FILE"),
    "validation": ("LAYERSMITH_AIRGAP_VALIDATION", "ENABLE_AIRGAP_VALIDATION"),
    "observe_seconds": ("LAYERSMITH_AIRGAP_OBSERVE_SECONDS",),
}

TRUE = ("1", "true", "yes", "on")
FALSE = ("0", "false", "no", "off", "")
LAYOUTS = ("host-path", "path")
HOST_EGRESS = ("containers", "host")
SPLIT = re.compile(r"[\s,;]+")
HOSTNAME = re.compile(r"^(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
                      r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*\.?$")
REGISTRY = re.compile(r"^[A-Za-z0-9.-]+(?::\d{1,5})?(?:/[a-z0-9._/-]+)?$")
ANY_NETWORK = (ipaddress.ip_network("0.0.0.0/0"), ipaddress.ip_network("::/0"))
#: Always local, never "the internet": loopback and IPv6 link-local / multicast for neighbour discovery.
LOCAL_NETWORKS = tuple(ipaddress.ip_network(n) for n in ("127.0.0.0/8", "::1/128", "fe80::/10", "ff02::/16"))


class PolicyError(ValueError):
    """A setting that cannot be accepted, with a message for the administrator."""


@dataclass
class Policy:
    strict: bool = False
    allow_internal: bool = True
    internal_cidrs: list[str] = field(default_factory=list)
    client_cidrs: list[str] = field(default_factory=list)
    dns_servers: list[str] = field(default_factory=list)
    ntp_servers: list[str] = field(default_factory=list)
    registry: str = ""
    registry_layout: str = "host-path"
    #: name (KNOWN_REPOSITORIES) or upstream URL prefix -> internal URL
    repositories: dict[str, str] = field(default_factory=dict)
    api_endpoints: list[str] = field(default_factory=list)
    internal_domains: list[str] = field(default_factory=list)
    publish_address: str = ""
    published_ports: list[int] = field(default_factory=list)
    host_egress: str = "containers"
    internal_ca: str = ""
    validation: bool = True
    observe_seconds: int = 600
    #: Fields set by the environment (read-only in the UI).
    pinned: set[str] = field(default_factory=set)

    # ------------------------------------------------------------ networks

    def networks(self, which: str = "internal") -> list:
        values = {"internal": self.internal_cidrs, "clients": self.client_cidrs,
                  "dns": self.dns_servers, "ntp": self.ntp_servers}[which]
        return [ipaddress.ip_network(v, strict=False) for v in values]

    def allowed_destinations(self) -> list:
        """Every network a managed container may open a connection to."""
        if not self.allow_internal:
            return self.networks("dns") + self.networks("ntp")
        seen, out = set(), []
        for net in self.networks("internal") + self.networks("dns") + self.networks("ntp"):
            if net not in seen:
                seen.add(net)
                out.append(net)
        return out

    def client_networks(self) -> list:
        """Who may reach published ports: the client networks, or every internal network if none are set."""
        return self.networks("clients") or self.networks("internal")

    def is_internal_ip(self, address: str) -> bool:
        try:
            ip = ipaddress.ip_address(address.strip("[]"))
        except ValueError:
            return False
        if any(ip in net for net in LOCAL_NETWORKS):
            return True
        return any(ip.version == net.version and ip in net for net in self.allowed_destinations())

    def listed_hosts(self) -> set[str]:
        hosts = set()
        if self.registry:
            hosts.add(self.registry.split("/", 1)[0].rsplit(":", 1)[0].lower())
        for url in [*self.repositories.values(), *self.api_endpoints]:
            host = (urlsplit(url).hostname or "").lower()
            if host:
                hosts.add(host)
        return hosts

    def is_internal_host(self, host: str, resolve: bool = True) -> bool:
        host = (host or "").strip().strip("[]").rstrip(".").lower()
        if not host:
            return False
        if self.is_internal_ip(host):
            return True
        try:
            ipaddress.ip_address(host)
            return False  # an address outside every internal network
        except ValueError:
            pass
        if host == "localhost" or host in self.listed_hosts():
            return True
        if any(host == d or host.endswith("." + d) for d in self.internal_domains):
            return True
        if "." not in host:
            # A single-label name is a container/service name on an internal network (router, vllm-...).
            return True
        if not resolve:
            return False
        try:
            infos = socket.getaddrinfo(host, None)
        except OSError:
            return False
        addresses = {info[4][0] for info in infos}
        return bool(addresses) and all(self.is_internal_ip(a) for a in addresses)

    def is_internal_url(self, url: str, resolve: bool = True) -> bool:
        parts = urlsplit(url)
        return bool(parts.hostname) and self.is_internal_host(parts.hostname, resolve)

    # -------------------------------------------------------- repositories

    def mirrors(self) -> list[tuple[str, str, str]]:
        """(kind, upstream prefix, internal prefix), longest upstream first; an explicit URL prefix wins a tie.

        PyPI is given as its index (…/simple). Direct file links on files.pythonhosted.org map to the same
        repository without /simple (the Nexus, Artifactory and Pulp layout); a different layout is one
        explicit entry away: https://files.pythonhosted.org=<URL>.
        """
        out = []
        for name, internal in self.repositories.items():
            internal = internal.rstrip("/")
            if name == "pypi":
                root = internal[:-len("/simple")] if internal.endswith("/simple") else internal
                out += [("pypi", "https://pypi.org/simple", internal), ("pypi", "https://files.pythonhosted.org", root)]
            elif name in KNOWN_REPOSITORIES:
                kind, upstreams = KNOWN_REPOSITORIES[name]
                out += [(kind, upstream.rstrip("/"), internal) for upstream in upstreams]
            else:
                out.append(("url", name.rstrip("/"), internal))
        return sorted(out, key=lambda row: (-len(row[1]), row[0] != "url"))

    def mirror_of(self, kind: str) -> str | None:
        """Internal URL of a known repository kind with one index (pypi, npm, hf)."""
        for name, internal in self.repositories.items():
            if KNOWN_REPOSITORIES.get(name, ("",))[0] == kind:
                return internal.rstrip("/")
        return None

    def mirror_kinds(self) -> set[str]:
        return {KNOWN_REPOSITORIES[name][0] for name in self.repositories if name in KNOWN_REPOSITORIES}

    def rewrite_url(self, url: str) -> str:
        for _kind, upstream, internal in self.mirrors():
            if url == upstream or url.startswith(upstream + "/") or url.startswith(upstream + "?"):
                return internal + url[len(upstream):]
        return url

    # ------------------------------------------------------------- output

    def as_dict(self) -> dict:
        data = {f.name: getattr(self, f.name) for f in fields(self) if f.name != "pinned"}
        data["pinned"] = sorted(self.pinned)
        return data

    def problems(self) -> tuple[list[str], list[str]]:
        """(errors, warnings) about the policy as a whole. Errors block enforcement."""
        errors, warnings = [], []
        if self.strict:
            if self.allow_internal and not self.internal_cidrs:
                errors.append("Strict Air-Gap Mode needs at least one internal network (Allowed Internal CIDRs): "
                              "without it nothing but loopback would be reachable.")
            if not self.dns_servers:
                warnings.append("No internal DNS servers: containers can resolve only each other's names, and "
                                "every DNS query to another server is blocked.")
            if not self.registry:
                warnings.append("No internal container registry: base images must already be in local storage.")
            if not self.client_cidrs:
                warnings.append("No client networks: published ports are open to every internal network.")
            if not self.publish_address:
                warnings.append("No publish address: published ports listen on every interface of the host "
                                "(the host firewall still limits them to the client networks).")
        for net in self.networks("internal") + self.networks("clients"):
            if not (net.is_private or net.is_link_local):
                warnings.append(f"{net} is not a private range. That is allowed (internal networks need not be "
                                "RFC 1918), but check that it really is internal.")
        return errors, warnings


# ------------------------------------------------------------------ parsing

def _list(value) -> list[str]:
    if isinstance(value, (list, tuple)):
        items = [str(v).strip() for v in value]
    else:
        items = SPLIT.split(str(value or "").strip())
    return [i for i in items if i]


def _bool(name: str, value) -> bool:
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in TRUE:
        return True
    if text in FALSE:
        return False
    raise PolicyError(f"{name} must be on or off, not {value!r}")


def _cidrs(name: str, value, single: bool = False) -> list[str]:
    out = []
    for item in _list(value):
        try:
            net = ipaddress.ip_network(item, strict=False)
        except ValueError:
            raise PolicyError(f"{name}: {item!r} is not an IPv4/IPv6 address or CIDR")
        if net in ANY_NETWORK:
            raise PolicyError(f"{name}: {item} is the whole internet; list the internal networks instead")
        if single and net.num_addresses != 1:
            raise PolicyError(f"{name}: {item} must be a single address, not a network")
        text = str(net.network_address) if single else str(net)
        if text not in out:
            out.append(text)
    return out


def _repositories(value) -> dict[str, str]:
    if isinstance(value, dict):
        pairs = list(value.items())
    else:
        pairs = []
        for item in _list(value):
            if "=" not in item:
                raise PolicyError(f"Internal repositories: {item!r} must be name=URL, e.g. pypi=https://nexus.example.internal/repository/pypi/simple")
            name, url = item.split("=", 1)
            pairs.append((name, url))
    out = {}
    for name, url in pairs:
        name, url = str(name).strip(), str(url).strip()
        if name not in KNOWN_REPOSITORIES and not re.match(r"^https?://[^/\s]+", name):
            known = ", ".join(sorted(KNOWN_REPOSITORIES))
            raise PolicyError(f"Internal repositories: {name!r} is neither a known repository ({known}) "
                              "nor an upstream URL prefix such as https://github.com")
        if not re.match(r"^https?://[^/\s]+", url):
            raise PolicyError(f"Internal repositories: {name}={url!r} needs an http(s) URL")
        out[name] = url
    return out


def _urls(name: str, value) -> list[str]:
    out = []
    for item in _list(value):
        if not re.match(r"^https?://[^/\s]+", item):
            raise PolicyError(f"{name}: {item!r} is not an http(s) URL")
        out.append(item)
    return out


def _domains(value) -> list[str]:
    out = []
    for item in _list(value):
        item = item.strip(".").lower()
        if not HOSTNAME.match(item):
            raise PolicyError(f"Internal domains: {item!r} is not a domain name")
        if item not in out:
            out.append(item)
    return out


def _ports(value) -> list[int]:
    out = []
    for item in _list(value):
        if not item.isdigit() or not 0 < int(item) < 65536:
            raise PolicyError(f"Published ports: {item!r} is not a port number")
        if int(item) not in out:
            out.append(int(item))
    return out


def parse(name: str, value):
    """Parse one field from text (environment) or JSON (Settings page)."""
    if name in ("strict", "allow_internal", "validation"):
        return _bool(name, value)
    if name in ("internal_cidrs", "client_cidrs"):
        return _cidrs(name, value)
    if name in ("dns_servers", "ntp_servers"):
        return _cidrs(name, value, single=True)
    if name == "registry":
        text = str(value or "").strip().rstrip("/")
        text = re.sub(r"^https?://", "", text)
        if text and not REGISTRY.match(text):
            raise PolicyError(f"Internal registry: {value!r} must look like registry.example.internal:5000[/prefix]")
        return text
    if name == "registry_layout":
        text = str(value or "host-path").strip()
        if text not in LAYOUTS:
            raise PolicyError(f"Registry layout must be one of {', '.join(LAYOUTS)}")
        return text
    if name == "repositories":
        return _repositories(value)
    if name == "api_endpoints":
        return _urls("Internal API endpoints", value)
    if name == "internal_domains":
        return _domains(value)
    if name == "publish_address":
        text = str(value or "").strip()
        if text:
            try:
                ip = ipaddress.ip_address(text)
            except ValueError:
                raise PolicyError(f"Publish address: {text!r} is not an IP address of this host")
            if ip.is_unspecified:
                raise PolicyError("Publish address: 0.0.0.0/:: is every interface; leave it empty for that")
        return text
    if name == "published_ports":
        return _ports(value)
    if name == "host_egress":
        text = str(value or "containers").strip()
        if text not in HOST_EGRESS:
            raise PolicyError("Host egress must be 'containers' (only managed containers are blocked) or 'host' "
                              "(the whole host is air-gapped)")
        return text
    if name == "internal_ca":
        text = str(value or "").strip()
        if text and (not text.startswith("/") or ".." in text):
            raise PolicyError("Internal CA file must be an absolute path on the target host")
        return text
    if name == "observe_seconds":
        try:
            seconds = int(value)
        except (TypeError, ValueError):
            raise PolicyError("Observation period must be a number of seconds")
        if not 0 <= seconds <= 86400:
            raise PolicyError("Observation period must be between 0 and 86400 seconds")
        return seconds
    raise PolicyError(f"Unknown air-gap setting {name!r}")


def from_environment(environ=None) -> Policy:
    environ = os.environ if environ is None else environ
    policy = Policy()
    for name, variables in ENVIRONMENT.items():
        for variable in variables:
            if variable in environ:
                setattr(policy, name, parse(name, environ[variable]))
                policy.pinned.add(name)
                break
    return policy


def merged(overrides: dict | None, environ=None) -> Policy:
    """The environment's policy with the Settings page's values for every field it does not pin."""
    policy = from_environment(environ)
    for name, value in (overrides or {}).items():
        if name in ENVIRONMENT and name not in policy.pinned:
            try:
                setattr(policy, name, parse(name, value))
            except PolicyError:
                continue  # a stored value that no longer parses is ignored, not fatal at startup
    return policy


# ------------------------------------------------------------ process state

_lock = threading.Lock()
_current: Policy | None = None


def current() -> Policy:
    global _current
    with _lock:
        if _current is None:
            _current = from_environment()
        return _current


def set_current(policy: Policy) -> Policy:
    global _current
    with _lock:
        _current = policy
    return policy


def load_stored(session) -> dict:
    from layersmith.models import Setting

    row = session.get(Setting, KEY)
    return dict(row.value or {}) if row else {}


def reload(session, environ=None) -> Policy:
    return set_current(merged(load_stored(session), environ))


def save(session, requested: dict, environ=None) -> Policy:
    """Validate and store the Settings page's values; pinned fields are refused."""
    from layersmith.models import Setting

    base = from_environment(environ)
    stored = load_stored(session)
    for name, value in (requested or {}).items():
        if name not in ENVIRONMENT:
            raise PolicyError(f"Unknown air-gap setting {name!r}")
        if name in base.pinned:
            raise PolicyError(f"{name} is set by the environment ({ENVIRONMENT[name][0]}) and cannot be changed here")
        parsed = parse(name, value)
        stored[name] = parsed
    candidate = merged(stored, environ)
    errors, _ = candidate.problems()
    if errors:
        raise PolicyError(" ".join(errors))
    row = session.get(Setting, KEY)
    if row is None:
        session.add(Setting(key=KEY, value=stored))
    else:
        row.value = stored
    session.commit()
    return set_current(candidate)
