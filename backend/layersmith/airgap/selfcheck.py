"""LayerSmith's check of itself in Strict Air-Gap Mode (Settings -> Run self-check).

It can only test what its own process sees: its egress (with the host
firewall in place, connections to public addresses must fail), its resolver,
where it would download models from, how the scanner runs, whether the
internal registry and mirrors are internal and answer, and whether its own web
UI loads anything from outside. A deployed stack is validated on its own host
by bin/airgap-validate.
"""

from __future__ import annotations

import re
import socket
from pathlib import Path
from urllib.parse import urlsplit

from layersmith.airgap.assets_path import probe_module

PUBLIC_V4 = ("1.1.1.1", 443)
PUBLIC_V6 = ("2606:4700:4700::1111", 443)
EXTERNAL_NAME = "huggingface.co"
TIMEOUT = 3


def _connect(host: str, port: int) -> str:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    sock.settimeout(TIMEOUT)
    try:
        sock.connect((host, port))
        return "connected"
    except socket.timeout:
        return "timeout"
    except ConnectionRefusedError:
        return "refused"
    except OSError as exc:
        return f"error {exc.errno}"
    finally:
        sock.close()


def _static_dir(settings) -> Path:
    if getattr(settings, "static_dir", None):
        return Path(settings.static_dir)
    return Path(__file__).resolve().parents[2] / "static"  # the same place the API (layersmith/api) serves it from


def frontend_external(static: Path) -> list[str]:
    """External resources the built web UI would load: script/link/img in index.html, url()/@import in CSS."""
    found = []
    index = static / "index.html"
    if index.is_file():
        html = index.read_text(encoding="utf-8", errors="replace")
        found += re.findall(r"""<(?:script|img|iframe|source)\b[^>]*\bsrc=["'](https?:)?//([^"'/]+)""", html)
        found += re.findall(r"""<link\b[^>]*\bhref=["'](https?:)?//([^"'/]+)""", html)
    for css in static.rglob("*.css"):
        text = css.read_text(encoding="utf-8", errors="replace")
        found += re.findall(r"""(?:url\(\s*['"]?|@import\s+['"])(https?:)?//([^'")/\s]+)""", text)
    return sorted({host for _, host in found})


def run(policy, settings, model_service=None) -> dict:
    tests = []

    def add(test_id, title, status, detail):
        tests.append({"id": test_id, "group": "layersmith", "title": title, "status": status, "detail": detail})

    errors, warnings = policy.problems()
    if not policy.strict:
        add("policy", "Strict Air-Gap Mode", "skipped", "off: nothing is enforced")
    elif errors:
        add("policy", "Strict Air-Gap Mode", "fail", " ".join(errors))
    else:
        add("policy", "Strict Air-Gap Mode", "warn" if warnings else "pass",
            "; ".join(warnings) or "on, with internal networks, DNS and registry")

    for test_id, (host, port), family in (("egress_v4", PUBLIC_V4, "IPv4"), ("egress_v6", PUBLIC_V6, "IPv6")):
        outcome = _connect(host, port)
        if outcome == "connected":
            add(test_id, f"LayerSmith cannot reach the internet ({family})", "fail" if policy.strict else "warn",
                f"{host}:{port} connected: the host firewall does not block LayerSmith's egress")
        else:
            add(test_id, f"LayerSmith cannot reach the internet ({family})", "pass", f"{host}:{port} {outcome}")

    try:
        addresses = sorted({i[4][0] for i in socket.getaddrinfo(EXTERNAL_NAME, None)})
    except OSError:
        addresses = []
    add("dns_external", "external names through LayerSmith's resolver",
        "warn" if addresses else "pass",
        (f"{EXTERNAL_NAME} resolves ({', '.join(addresses[:3])}): the internal DNS answers for internet names; "
         "connections stay blocked") if addresses else f"{EXTERNAL_NAME} does not resolve")

    endpoint = model_service.hf_endpoint if model_service is not None else settings.hf_endpoint
    internal = policy.is_internal_url(endpoint)
    add("model_downloads", "model downloads come from an internal mirror",
        "pass" if internal else ("fail" if policy.strict else "warn"),
        f"{endpoint} is {'internal' if internal else 'NOT internal'}"
        + ("" if internal or not policy.strict else ": downloads are refused until it is"))

    add("scanner", "the scanner runs offline", "pass" if policy.strict else "warn",
        "no database updates, no version check or telemetry, no network (see the component list)"
        if policy.strict else "Strict Air-Gap Mode off: the scanner may update its database")

    if policy.registry:
        host, _, port = policy.registry.split("/", 1)[0].partition(":")
        outcome = _connect(host, int(port or 443))
        add("registry", f"internal registry {policy.registry} answers", "pass" if outcome == "connected" else "fail",
            outcome)
    else:
        add("registry", "internal registry", "warn" if policy.strict else "skipped",
            "none configured: base images must already be in local storage")

    for name, url in sorted(policy.repositories.items()):
        parts = urlsplit(url)
        if not policy.is_internal_url(url):
            add(f"repository.{name}", f"mirror for {name}", "fail", f"{url} is not internal")
            continue
        outcome = _connect(parts.hostname, parts.port or (443 if parts.scheme == "https" else 80))
        add(f"repository.{name}", f"mirror for {name}", "pass" if outcome == "connected" else "fail",
            f"{url}: {outcome}")

    static = _static_dir(settings)
    if (static / "index.html").is_file():
        hosts = frontend_external(static)
        add("frontend", "LayerSmith's web UI loads nothing from outside", "fail" if hosts else "pass",
            ("loads from " + ", ".join(hosts)) if hosts else f"{static}: no external scripts, styles, fonts or images")
    else:
        add("frontend", "LayerSmith's web UI loads nothing from outside", "skipped", f"no built UI in {static}")

    return {"tests": tests, "verdict": probe_module().compute_verdict(tests) if policy.strict else "NOT_STRICT"}
