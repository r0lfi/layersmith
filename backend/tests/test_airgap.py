"""Strict Air-Gap Mode: policy, firewall, builds, LLM stack files, validation, API.

Everything here runs without a container runtime or root. nftables rulesets are
checked by nft itself (`nft -c` in a throwaway user/network namespace) where nft
is installed. The live end-to-end test with a real firewall, real containers
and a simulated internet is tests/test_airgap_live.py (opt-in).
"""

import copy
import json
import re
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from layersmith.airgap import buildprep, components, firewall, guard, images, k8s, validation
from layersmith.airgap import policy as ap
from layersmith.airgap.assets_path import PROBE, VALIDATE, probe_module
from layersmith.backends.base import BuildError, ImageInfo
from layersmith.llmstack import recipes, render
from layersmith.models import Build
from tests.test_api import client, run_pending_build  # noqa: F401 - fixture
from tests.test_builds import DIGEST, FakeBackend, env, make_build  # noqa: F401 - fixture

STRICT_ENV = {
    "STRICT_AIRGAP_MODE": "true",
    "ALLOWED_INTERNAL_CIDRS": "10.20.0.0/16 100.64.0.0/10 fd00:20::/48",
    "ALLOWED_LAN_CIDRS": "10.20.30.0/24",
    "INTERNAL_DNS_SERVERS": "10.20.0.53, fd00:20::53",
    "INTERNAL_NTP_SERVERS": "10.20.0.123",
    "INTERNAL_REGISTRY": "registry.example.internal:5000",
    "INTERNAL_DOMAINS": "example.internal",
    "INTERNAL_REPOSITORIES": ("pypi=https://nexus.example.internal/repository/pypi/simple "
                              "npm=https://nexus.example.internal/repository/npm "
                              "huggingface=https://hf.example.internal "
                              "debian=https://nexus.example.internal/repository/debian "
                              "debian-security=https://nexus.example.internal/repository/debian-security "
                              "almalinux=https://nexus.example.internal/repository/almalinux "
                              "https://github.com=https://nexus.example.internal/repository/github"),
    "LAYERSMITH_PUBLISH_ADDRESS": "10.20.30.5",
}
NFT = shutil.which("nft") and shutil.which("unshare")


def strict_policy(**changes) -> ap.Policy:
    environ = dict(STRICT_ENV)
    environ.update(changes)
    return ap.from_environment(environ)


@pytest.fixture(autouse=True)
def default_policy():
    """The policy is process state: every test starts and ends with Strict Air-Gap Mode off."""
    ap.set_current(ap.Policy())
    yield
    ap.set_current(ap.Policy())


def nft_ok(text: str):
    if not NFT:
        pytest.skip("nft/unshare not installed")
    ok, message = firewall.check(text)
    if "Operation not permitted" in message:
        pytest.skip("user namespaces are not available here")
    assert ok, message + "\n" + text


# ------------------------------------------------------------------ policy

def test_bare_and_prefixed_variables_are_accepted_and_pinned():
    policy = ap.from_environment({**STRICT_ENV, "LAYERSMITH_STRICT_AIRGAP_MODE": "off"})
    assert policy.strict is False                       # the LAYERSMITH_ name wins over the bare one
    policy = strict_policy()
    assert policy.strict and policy.internal_cidrs == ["10.20.0.0/16", "100.64.0.0/10", "fd00:20::/48"]
    assert policy.dns_servers == ["10.20.0.53", "fd00:20::53"]
    assert {"strict", "internal_cidrs", "registry", "repositories"} <= policy.pinned


@pytest.mark.parametrize("name,value,message", [
    ("ALLOWED_INTERNAL_CIDRS", "0.0.0.0/0", "whole internet"),
    ("ALLOWED_INTERNAL_CIDRS", "::/0", "whole internet"),
    ("ALLOWED_INTERNAL_CIDRS", "10.0.0.300/8", "not an IPv4/IPv6"),
    ("INTERNAL_DNS_SERVERS", "10.20.0.0/24", "single address"),
    ("INTERNAL_REPOSITORIES", "pypi", "name=URL"),
    ("INTERNAL_REPOSITORIES", "nonsense=https://x.example.internal", "neither a known repository"),
    ("INTERNAL_REPOSITORIES", "pypi=ftp://x", r"http\(s\) URL"),
    ("LAYERSMITH_PUBLISH_ADDRESS", "0.0.0.0", "every interface"),
    ("LAYERSMITH_AIRGAP_HOST_EGRESS", "everything", "Host egress"),
])
def test_unsafe_or_malformed_settings_are_refused(name, value, message):
    with pytest.raises(ap.PolicyError, match=message):
        strict_policy(**{name: value})


def test_internal_is_what_is_listed_not_what_looks_private():
    policy = strict_policy()
    assert policy.is_internal_ip("10.20.9.9") and policy.is_internal_ip("100.64.1.1")   # CGNAT range listed
    assert not policy.is_internal_ip("172.16.5.5")                                    # private, but not listed
    assert not policy.is_internal_ip("8.8.8.8") and not policy.is_internal_ip("2606:4700:4700::1111")
    assert policy.is_internal_ip("fd00:20::1") and policy.is_internal_ip("fe80::1")
    assert policy.is_internal_host("nexus.example.internal", resolve=False)
    assert policy.is_internal_host("vllm-general", resolve=False)                        # service name
    assert not policy.is_internal_host("huggingface.co", resolve=False)
    assert not policy.is_internal_url("https://8.8.8.8/x")


def test_strict_without_internal_networks_is_an_error_and_warnings_explain_gaps():
    errors, _ = ap.from_environment({"STRICT_AIRGAP_MODE": "1"}).problems()
    assert errors and "internal network" in errors[0]
    _, warnings = ap.from_environment({"STRICT_AIRGAP_MODE": "1", "ALLOWED_INTERNAL_CIDRS": "81.0.0.0/24"}).problems()
    assert any("not a private range" in w for w in warnings)


def test_mirror_rewrites_keep_the_path_and_prefer_explicit_prefixes():
    policy = strict_policy()
    assert policy.rewrite_url("https://files.pythonhosted.org/packages/aa/x.whl") == \
        "https://nexus.example.internal/repository/pypi/packages/aa/x.whl"
    assert policy.rewrite_url("http://deb.debian.org/debian/dists/bookworm") == \
        "https://nexus.example.internal/repository/debian/dists/bookworm"
    assert policy.rewrite_url("https://github.com/o/r/releases/download/v1/x.tgz") == \
        "https://nexus.example.internal/repository/github/o/r/releases/download/v1/x.tgz"
    assert policy.rewrite_url("https://example.com/x") == "https://example.com/x"
    assert policy.mirror_of("pypi").endswith("/pypi/simple") and policy.mirror_of("hf") == "https://hf.example.internal"


def test_settings_page_values_are_stored_but_never_override_the_environment(client):
    with client.state["session_factory"]() as session:
        saved = ap.save(session, {"strict": True, "internal_cidrs": "10.1.0.0/16", "dns_servers": ["10.1.0.53"]},
                        environ={})
        assert saved.strict and saved.internal_cidrs == ["10.1.0.0/16"]
        with pytest.raises(ap.PolicyError, match="set by the environment"):
            ap.save(session, {"strict": False}, environ={"STRICT_AIRGAP_MODE": "1"})
        with pytest.raises(ap.PolicyError, match="internal network"):
            ap.save(session, {"internal_cidrs": ""}, environ={})
        assert ap.reload(session, environ={}).internal_cidrs == ["10.1.0.0/16"]


# --------------------------------------------------------------- firewall

def test_firewall_is_default_deny_for_the_internet_and_open_inside():
    policy = strict_policy()
    text = firewall.render(policy, table="ls_airgap_test", interfaces=["lsagabc123*"], tcp_ports=[3000])
    assert "0.0.0.0/0" not in text and "::/0" not in text
    assert "elements = { 10.20.0.0/16, 100.64.0.0/10, 10.20.0.53/32, 10.20.0.123/32 }" in text
    assert "elements = { fd00:20::/48, fd00:20::53/128 }" in text            # IPv6 has its own allow-list
    assert 'oifname "lsagabc123*" accept' in text                            # container to container
    assert "th dport 53 ip daddr @dns4 accept" in text                        # DNS only to the internal servers
    assert "ct status dnat ip saddr @clients4 accept" in text                 # published ports: clients only
    assert text.count("counter name egress_blocked") == 1
    assert "chain output" not in text                                         # containers mode, rootful
    nft_ok(text)


def test_host_mode_air_gaps_the_host_but_keeps_neighbour_discovery_and_dhcp():
    text = firewall.render(strict_policy(), host_egress="host", tcp_ports=[8081])
    assert "jump host_egress" in text and "nd-neighbor-solicit" in text and "udp sport 68 udp dport 67 accept" in text
    for iface in firewall.HOST_BRIDGES:
        assert f'iifname "{iface}" jump from_containers' in text
    nft_ok(text)


def test_rootless_podman_is_covered_by_the_owner_uid():
    text = firewall.render(strict_policy(), interfaces=[], uids=[1000], tcp_ports=[3000])
    assert "meta skuid { 1000 } jump host_egress" in text and "chain forward" not in text
    nft_ok(text)


def test_firewall_refuses_a_strict_policy_that_cannot_work():
    with pytest.raises(ValueError, match="internal network"):
        firewall.render(ap.from_environment({"STRICT_AIRGAP_MODE": "1"}))


# ---------------------------------------------------------------- builds

CONTAINERFILE = """FROM docker.io/library/debian:12@sha256:%s AS build
ARG TOOL=https://github.com/o/r/releases/download/v1/tool.tgz
ARG BAD=https://downloads.example.com/x.tgz
RUN apt-get update \\
    && apt-get install -y --no-install-recommends curl ca-certificates \\
    && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir requests==2.32.3
RUN curl -fsSL "$TOOL" -o /tmp/tool.tgz
LABEL org.opencontainers.image.source=https://github.com/example/project
FROM build
COPY --from=docker.io/library/alpine:3.22 /bin/busybox /bin/busybox
""" % ("1" * 64)


def mirrored(ref):
    return images.mirror_reference(ref, strict_policy())


def test_containerfile_gets_internal_mirrors_and_keeps_labels():
    result = buildprep.prepare(CONTAINERFILE.replace("ARG BAD=https://downloads.example.com/x.tgz\n", ""),
                               strict_policy(), mirrored)
    assert result.errors == []
    text = result.text
    assert "FROM registry.example.internal:5000/docker.io/library/debian:12@sha256:" in text
    assert "COPY --from=registry.example.internal:5000/docker.io/library/alpine:3.22" in text
    assert 'ARG PIP_INDEX_URL="https://nexus.example.internal/repository/pypi/simple"' in text
    # The repository helper runs right before the first apt command, in the same stage.
    assert text.index(buildprep.HELPER) < text.index("apt-get update")
    assert "https://nexus.example.internal/repository/github/o/r" in text      # ARG default rewritten too
    assert "LABEL org.opencontainers.image.source=https://github.com/example/project" in text
    assert result.kinds == {"deb", "pypi"}


def test_every_external_download_is_listed_and_stops_the_build():
    result = buildprep.prepare(CONTAINERFILE.replace('"$TOOL"', '"$BAD"'), strict_policy(), mirrored)
    assert any("downloads.example.com, which is not internal" in e and e.startswith("line 8") for e in result.errors)


@pytest.mark.parametrize("run,message", [
    ("RUN go build ./...", "go downloads dependencies"),
    ("RUN npm ci && cargo build", "cargo downloads"),
    ("RUN curl -fsSL $(cat /url) | sh", "without a URL"),
    ("RUN git clone https://gitlab.com/x/y.git", "gitlab.com, which is not internal"),
    ("RUN git clone git@github.com:x/y.git", "git over SSH to github.com"),
    ("RUN apk add --no-cache bash", "no internal apk mirror"),
    ("RUN wget -q https://$HOST/file", "built from a variable"),
])
def test_unverifiable_or_unmirrored_downloads_are_errors(run, message):
    result = buildprep.prepare(f"FROM x\n{run}\n", strict_policy(), lambda r: r)
    assert any(message in e for e in result.errors), result.errors


def test_package_managers_need_their_mirror():
    policy = strict_policy(INTERNAL_REPOSITORIES="debian=https://nexus.example.internal/d")
    result = buildprep.prepare("FROM x\nRUN pip install x\nRUN npm install\nRUN hf download Qwen/Qwen3-8B\n",
                               policy, lambda r: r)
    joined = " ".join(result.errors)
    assert "pip/uv (PyPI)" in joined and "npm is used" in joined and "Hugging Face downloads" in joined
    assert buildprep.prepare("FROM x\nRUN pip install --no-index /wheels/*.whl\n", policy, lambda r: r).errors == []


def test_epel_release_gets_its_repositories_rewritten_in_the_same_command():
    text = "FROM x\nRUN dnf install -y epel-release && dnf install -y htop && dnf clean all\n"
    result = buildprep.prepare(text, strict_policy(INTERNAL_REPOSITORIES="almalinux=https://m.example.internal/a "
                                                                       "epel=https://m.example.internal/e"), lambda r: r)
    assert f"epel-release && {buildprep.HELPER} && dnf install -y htop" in result.text, result.text


def test_repository_helper_is_valid_sh_and_knows_every_mirror(tmp_path):
    helper = buildprep.repo_helper(strict_policy())
    script = tmp_path / "helper.sh"
    script.write_text(helper)
    assert subprocess.run(["sh", "-n", str(script)]).returncode == 0
    assert "deb\\.debian\\.org/debian|https://nexus\\.example\\.internal/repository/debian" in helper
    assert "example.internal|*.example.internal" in helper            # nexus.example.internal is inside it
    assert "nexus.example.internal|*.nexus.example.internal" not in helper


def test_repository_helper_rewrites_real_repository_files(tmp_path):
    """The helper against copies of the distributions' own files (Debian deb822, EL with mirrorlist)."""
    root = tmp_path / "root"
    (root / "etc/apt/sources.list.d").mkdir(parents=True)
    (root / "etc/yum.repos.d").mkdir(parents=True)
    (root / "etc/apt/sources.list.d/debian.sources").write_text(
        "Types: deb\nURIs: http://deb.debian.org/debian\nSuites: bookworm bookworm-updates\n\n"
        "Types: deb\nURIs: http://deb.debian.org/debian-security\nSuites: bookworm-security\n")
    (root / "etc/yum.repos.d/almalinux-baseos.repo").write_text(
        "[baseos]\nname=AlmaLinux $releasever - BaseOS\n"
        "mirrorlist=https://mirrors.almalinux.org/mirrorlist/$releasever/baseos\n"
        "# baseurl=https://repo.almalinux.org/almalinux/$releasever/BaseOS/$basearch/os/\nenabled=1\n"
        "[baseos-debuginfo]\nmirrorlist=https://mirrors.almalinux.org/mirrorlist/$releasever/baseos-debug\n"
        "# baseurl=https://vault.almalinux.org/$releasever/BaseOS/debug/$basearch/\nenabled=0\n"
        "[thirdparty]\nmetalink=https://mirrors.example.com/metalink?repo=x\nenabled=1\n")
    helper = buildprep.repo_helper(strict_policy()).replace("/etc/", f"{root}/etc/")
    run = subprocess.run(["sh", "-c", helper], capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    sources = (root / "etc/apt/sources.list.d/debian.sources").read_text()
    assert "URIs: https://nexus.example.internal/repository/debian\n" in sources
    assert "URIs: https://nexus.example.internal/repository/debian-security\n" in sources
    repo = (root / "etc/yum.repos.d/almalinux-baseos.repo").read_text()
    assert "baseurl=https://nexus.example.internal/repository/almalinux/$releasever/BaseOS/$basearch/os/" in repo
    assert "#mirrorlist=" in repo
    assert "[thirdparty]\nenabled=0" in repo and "disabled (no internal mirror): [thirdparty]" in run.stdout
    # A repository that stays enabled and points outside is refused.
    (root / "etc/apt/sources.list.d/extra.list").write_text("deb http://ppa.launchpadcontent.net/x/ubuntu noble main\n")
    run = subprocess.run(["sh", "-c", helper], capture_output=True, text=True)
    assert run.returncode == 1 and "no internal mirror for: ppa.launchpadcontent.net" in run.stderr


def test_context_lock_files_are_rewritten_and_checked(tmp_path):
    (tmp_path / "requirements.lock").write_text(
        "torch @ https://files.pythonhosted.org/packages/aa/torch.whl --hash=sha256:00\n"
        "--extra-index-url https://download.pytorch.org/whl/cu129\n")
    (tmp_path / "README.md").write_text("see https://example.com\n")
    result = buildprep.check_context(tmp_path, strict_policy())
    text = (tmp_path / "requirements.lock").read_text()
    assert "https://nexus.example.internal/repository/pypi/packages/aa/torch.whl --hash=sha256:00" in text
    assert result.errors == ["requirements.lock:2: https://download.pytorch.org/whl/cu129 points at "
                             "download.pytorch.org, which is not internal"]


class Local(FakeBackend):
    def __init__(self, present=(), digest=DIGEST):
        super().__init__()
        self.present, self.local_digest = set(present), digest

    def inspect(self, image_ref):
        if image_ref not in self.present:
            raise BuildError("no such image")
        return ImageInfo(reference=image_ref, image_id="sha256:" + "b" * 64, digest=self.local_digest)

    def tag(self, source, target):
        self.calls.append(("tag", source, target))


def test_strict_build_without_an_rpm_mirror_stops_before_building(env):
    ap.set_current(strict_policy(INTERNAL_REPOSITORIES="pypi=https://nexus.example.internal/p/simple"))
    env["service"].backend = images.GuardedBackend(env["backend"])
    build_id = make_build(env)                     # AlmaLinux with the Basic Linux preset: dnf install
    env["service"].run(build_id)
    with env["factory"]() as session:
        build = session.get(Build, build_id)
        assert build.status == "failed" and "no internal rpm mirror" in build.error
    assert not any(call[0] == "build" for call in env["backend"].calls)


def test_strict_build_runs_with_mirrors_and_records_the_file_it_built(env):
    ap.set_current(strict_policy())
    env["backend"] = Local()                        # nothing in local storage: everything from the registry
    env["service"].backend = images.GuardedBackend(env["backend"])
    build_id = make_build(env)
    env["service"].run(build_id)
    with env["factory"]() as session:
        build = session.get(Build, build_id)
        assert build.status == "ready", build.error
        assert "FROM registry.example.internal:5000/docker.io/library/almalinux@" in build.containerfile
        assert buildprep.HELPER in build.containerfile
    assert ("resolve_base", "registry.example.internal:5000/docker.io/library/almalinux:10", "amd64") in env["backend"].calls
    assert buildprep.HELPER in env["backend"].containerfile


def test_strict_build_stops_before_building_on_an_external_download(env):
    ap.set_current(strict_policy())
    env["service"].backend = images.GuardedBackend(env["backend"])
    build_id = make_build(env, mode="containerfile",
                          containerfile_text="FROM docker.io/library/alpine:3.22\nRUN wget https://example.com/x\n")
    env["service"].run(build_id)
    with env["factory"]() as session:
        build = session.get(Build, build_id)
        assert build.status == "failed" and "example.com, which is not internal" in build.error
    assert not any(call[0] == "build" for call in env["backend"].calls)


# ---------------------------------------------------------------- images

@pytest.mark.parametrize("ref,expected", [
    ("alpine:3.22", ("docker.io", "library/alpine", "3.22", "")),
    ("grafana/grafana:13.2.5", ("docker.io", "grafana/grafana", "13.2.5", "")),
    ("ghcr.io/open-webui/open-webui:v0.12.5@sha256:ab", ("ghcr.io", "open-webui/open-webui", "v0.12.5", "sha256:ab")),
    ("localhost:5000/x@sha256:cd", ("localhost:5000", "x", "", "sha256:cd")),
])
def test_references_are_split_like_a_registry_client(ref, expected):
    assert images.split_reference(ref) == expected


def test_mirror_layouts():
    assert mirrored("ghcr.io/a/b:1@sha256:x") == "registry.example.internal:5000/ghcr.io/a/b:1@sha256:x"
    assert images.mirror_reference("alpine:3", strict_policy(LAYERSMITH_INTERNAL_REGISTRY_LAYOUT="path")) == \
        "registry.example.internal:5000/library/alpine:3"


def test_guarded_backend_prefers_local_then_internal_registry_never_public():
    log = []
    ap.set_current(strict_policy())
    local = Local(present={"docker.io/library/alpine:3.22"})
    guarded = images.GuardedBackend(local)
    assert guarded.resolve_base("docker.io/library/alpine:3.22", "amd64", log.append) == DIGEST
    assert local.calls == [] and "nothing is pulled" in log[-1]
    guarded.resolve_base("quay.io/x/y:1", "amd64", log.append)
    assert local.calls[0] == ("resolve_base", "registry.example.internal:5000/quay.io/x/y:1", "amd64")
    assert local.calls[1] == ("tag", "registry.example.internal:5000/quay.io/x/y:1", "quay.io/x/y:1")
    guarded.resolve_base("registry.example.internal:5000/team/app:2", "amd64", log.append)
    assert local.calls[-1] == ("resolve_base", "registry.example.internal:5000/team/app:2", "amd64")


def test_guarded_backend_without_registry_or_local_copy_stops_with_instructions():
    ap.set_current(strict_policy(INTERNAL_REGISTRY=""))
    with pytest.raises(BuildError, match="no internal registry is configured"):
        images.GuardedBackend(Local()).resolve_base("docker.io/library/alpine:3.22", "amd64", print)


def test_guarded_backend_refuses_a_mirror_with_another_digest():
    ap.set_current(strict_policy())
    with pytest.raises(BuildError, match="holds a different image"):
        images.GuardedBackend(Local()).resolve_base("alpine@sha256:" + "f" * 64, "amd64", print)


def test_guarded_backend_changes_nothing_when_strict_mode_is_off():
    backend = Local()
    images.GuardedBackend(backend).resolve_base("alpine:3.22", "amd64", print)
    assert backend.calls == [("resolve_base", "alpine:3.22", "amd64")]


def test_layersmith_refuses_its_own_external_downloads():
    ap.set_current(strict_policy())
    with pytest.raises(guard.ExternalAccessRefused, match="huggingface.co"):
        guard.check_outbound("https://huggingface.co/api/models/x", "the model download")
    guard.check_outbound("https://hf.example.internal/api/models/x", "the model download")


def test_outbound_requests_are_http_only_even_without_strict_mode():
    for url in ("file:///etc/passwd", "ftp://mirror.example/x"):
        with pytest.raises(guard.ExternalAccessRefused, match="http"):
            guard.check_outbound(url, "the model download")
    guard.check_outbound("https://huggingface.co/api/models/x", "the model download")


# -------------------------------------------------------------- components

def test_component_settings_are_the_verified_names():
    assert components.env("vllm")["VLLM_NO_USAGE_STATS"] == "1"
    assert components.env("vllm")["HF_HUB_OFFLINE"] == "1"
    webui = components.env("open-webui", strict=True)
    assert webui["ENABLE_PIP_INSTALL_FRONTMATTER_REQUIREMENTS"] == "false"
    assert webui["ENABLE_CODE_INTERPRETER"] == "false" and "ENABLE_CODE_INTERPRETER" not in components.env("open-webui")
    assert components.env("grafana")["GF_PLUGINS_PLUGIN_ADMIN_ENABLED"] == "false"
    partial = {c["id"] for c in components.not_fully_offline()}
    assert "open-webui" in partial and "vllm" not in partial
    for row in components.describe():
        assert row["offline"] in ("full", "partial", "none", "n/a") and row["source"]
        if row["offline"] == "partial":
            assert row["remaining"], row["id"]           # partial always says what remains


# ------------------------------------------------------------ LLM stack

def stack_tree(policy, profile="lightweight", **changes):
    request = recipes.default_request(profile)
    request.update(changes)
    recipe = render.with_folders(recipes.resolve(request), {})
    return recipe, render.files(recipe, "localhost/llmstack-vllm:1.0.0", "sha256:" + "b" * 64, readme="# r",
                                policy=policy, build_id="b1", upload_url="/api/builds/b1/airgap-report")


def test_stack_components_are_configured_offline_without_strict_mode_too():
    _, files = stack_tree(ap.Policy())
    compose = yaml.safe_load(files["compose.yaml"][0])
    webui = compose["services"]["open-webui"]["environment"]
    assert webui["ENABLE_VERSION_UPDATE_CHECK"] == "false" and webui["ENABLE_WEB_SEARCH"] == "false"
    assert compose["services"]["router"]["environment"]["HF_HUB_OFFLINE"] == "1"
    assert compose["services"]["grafana"]["environment"]["GF_SNAPSHOTS_EXTERNAL_ENABLED"] == "false"
    router = yaml.safe_load(files["config/router/config.yaml"][0])
    assert router["global"]["services"]["observability"]["tracing"]["enabled"] is False
    model_env = next(text for path, (text, _) in files.items() if path.startswith("config/models/"))
    assert "VLLM_NO_USAGE_STATS=1" in model_env and "TRANSFORMERS_OFFLINE=1" in model_env
    # The firewall is always in the kit: LayerSmith's own strict mode is about the build server.
    assert "firewall/airgap.nft.in" in files and "AIRGAP_INTERNAL_CIDRS=" in files[".env.example"][0]


def test_strict_stack_publishes_on_the_internal_address_with_named_bridges():
    policy = strict_policy(LAYERSMITH_INTERNAL_CA_FILE="/etc/pki/ca-trust/source/anchors/internal.pem")
    recipe, files = stack_tree(policy)
    compose = yaml.safe_load(files["compose.yaml"][0])
    assert compose["services"]["open-webui"]["ports"] == ["${WEBUI_BIND:-10.20.30.5}:${WEBUI_PORT:-3000}:8080"]
    assert "WEBUI_BIND=10.20.30.5" in files[".env.example"][0]
    assert compose["services"]["open-webui"]["environment"]["ENABLE_CODE_INTERPRETER"] == "false"
    assert compose["services"]["open-webui"]["environment"]["SSL_CERT_FILE"] == render.CA_PATH
    assert f"/etc/pki/ca-trust/source/anchors/internal.pem:{render.CA_PATH}:ro" in compose["services"]["router"]["volumes"]
    bridges = firewall.stack_interfaces(recipe["name"])
    assert compose["networks"]["public"]["driver_opts"]["com.docker.network.bridge.name"] == bridges["public"]
    network_unit = files[f"quadlet/{recipe['name']}-internal.network"][0]
    assert f"InterfaceName={bridges['internal']}" in network_unit and "Internal=true" in network_unit
    for service in compose["services"].values():
        assert service.get("network_mode") != "host" and not service.get("privileged")
    template = files["firewall/airgap.nft.in"][0]
    assert f'iifname "{bridges["pattern"]}" jump from_containers' in template and "@WEBUI_PORT@" in template
    assert "AIRGAP_INTERNAL_CIDRS=10.20.0.0/16,100.64.0.0/10,fd00:20::/48" in files[".env.example"][0]


def llmstack_kit(tmp_path, env_changes, runtime="docker"):
    recipe, files = stack_tree(ap.Policy())
    kit = tmp_path / "kit"
    render.write_tree(kit, files)
    env = files[".env.example"][0]
    for key, value in {"LLMSTACK_RUNTIME": runtime, **env_changes}.items():
        env = re.sub(rf"(?m)^{key}=.*$", f"{key}={value}", env)
    (kit / ".env").write_text(env)
    fake = tmp_path / "fakebin"
    fake.mkdir(exist_ok=True)
    (fake / runtime).write_text("#!/bin/sh\nexit 0\n")
    (fake / runtime).chmod(0o755)
    return recipe, kit, {**os.environ, "PATH": f"{fake}:{os.environ['PATH']}"}


def test_llmstack_fills_the_firewall_from_env_on_the_server(tmp_path):
    recipe, kit, environ = llmstack_kit(tmp_path, {
        "AIRGAP_INTERNAL_CIDRS": "10.20.0.0/16,fd00:20::/48", "AIRGAP_CLIENT_CIDRS": "10.20.30.0/24",
        "AIRGAP_DNS_SERVERS": "10.20.0.53", "WEBUI_PORT": "3100"})
    run = subprocess.run(["bash", "bin/llmstack", "firewall", "show"], cwd=kit, env=environ,
                         capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    text = run.stdout
    assert "elements = { 10.20.0.0/16 }" in text and "elements = { fd00:20::/48 }" in text
    assert "elements = { 10.20.0.53 }" in text                          # the DNS server: its own set, port 53 only
    assert "elements = { 10.20.30.0/24 }" in text and "tcp dport { 3100 }" in text
    assert "@" not in text.replace("@dns4", "").replace("@dns6", "").replace("@allowed4", "").replace(
        "@allowed6", "").replace("@clients4", "").replace("@clients6", "")
    assert "        jump host_egress" in text                           # by default the whole server is covered
    assert "meta skuid" not in text
    nft_ok(text)
    (kit / ".env").write_text((kit / ".env").read_text().replace("AIRGAP_HOST_EGRESS=host",
                                                                 "AIRGAP_HOST_EGRESS=containers"))
    containers = subprocess.run(["bash", "bin/llmstack", "firewall", "show"], cwd=kit, env=environ,
                                capture_output=True, text=True, check=True).stdout
    assert "        jump host_egress" not in containers
    nft_ok(containers)


def test_policy_says_in_plain_words_what_is_allowed_and_blocked(tmp_path):
    _, kit, environ = llmstack_kit(tmp_path, {
        "AIRGAP_INTERNAL_CIDRS": "10.20.0.0/16", "AIRGAP_CLIENT_CIDRS": "10.20.30.0/24",
        "AIRGAP_DNS_SERVERS": "10.20.0.53", "WEBUI_PORT": "3100"})
    text = subprocess.run(["bash", "bin/llmstack", "firewall", "explain"], cwd=kit, env=environ,
                          capture_output=True, text=True, check=True).stdout
    assert "Nothing here may talk to the internet" in text and "this whole server and every container" in text
    assert "internal networks: 10.20.0.0/16" in text and "DNS servers: 10.20.0.53 | allowed, port 53 only" in text
    assert "Clients: 10.20.30.0/24 | Open WebUI, port 3100" in text and "journalctl -k --grep ls-airgap" in text


def _firewall_show(kit, environ):
    return subprocess.run(["bash", "bin/llmstack", "firewall", "show"], cwd=kit, env=environ,
                          capture_output=True, text=True, check=True).stdout


def test_admin_ports_have_their_own_client_list_and_are_gone_when_off(tmp_path):
    base = {"AIRGAP_INTERNAL_CIDRS": "10.10.0.0/24,10.20.0.0/24", "AIRGAP_CLIENT_CIDRS": "10.10.0.0/24",
            "WEBUI_PORT": "3100"}
    _, kit, environ = llmstack_kit(tmp_path, {**base, "ADMIN_PORTS": "yes", "AIRGAP_ADMIN_CIDRS": "10.20.0.20/32"})
    text = _firewall_show(kit, environ)
    assert "elements = { 10.20.0.20/32 }" in text
    # Open WebUI and the router API are both 8080 inside: the rules must use the published port.
    assert "ct original proto-dst { 3100 } ip saddr @clients4 accept" in text
    assert "ct original proto-dst { 3001, 8080, 9090 } ip saddr @admin4 accept" in text
    assert "ct status dnat ip saddr" not in text                         # no rule for every published port
    assert "tcp dport { 3001, 8080, 9090 } ip saddr @admin4 accept" in text
    nft_ok(text)
    (kit / ".env").write_text((kit / ".env").read_text().replace("ADMIN_PORTS=yes", "ADMIN_PORTS=no"))
    off = _firewall_show(kit, environ)
    assert "proto-dst { 3001" not in off and "tcp dport { 3001" not in off and "# admin port" not in off
    nft_ok(off)


def test_admin_list_refuses_the_whole_internet(tmp_path):
    _, kit, environ = llmstack_kit(tmp_path, {"AIRGAP_INTERNAL_CIDRS": "10.10.0.0/24", "ADMIN_PORTS": "yes",
                                              "AIRGAP_ADMIN_CIDRS": "0.0.0.0/0"})
    run = subprocess.run(["bash", "bin/llmstack", "firewall", "show"], cwd=kit, env=environ, capture_output=True, text=True)
    assert run.returncode != 0 and "whole internet" in run.stderr


def test_a_public_resolver_is_never_proposed(tmp_path):
    _, kit, environ = llmstack_kit(tmp_path, {})
    script = (kit / "bin/llmstack").read_text()
    body = script[script.index("fw_private() {"):].split("\n}\n", 1)[0] + "\n}\n"
    for address, private in (("10.1.1.1", True), ("172.16.0.1", True), ("172.32.0.1", False), ("192.168.1.1", True),
                             ("8.8.8.8", False), ("fd00:1::53", True), ("2606:4700:4700::1111", False)):
        done = subprocess.run(["bash", "-c", body + 'fw_private "$1"', "_", address])
        assert (done.returncode == 0) is private, address


def test_llmstack_proposes_networks_when_env_has_none_and_refuses_the_internet(tmp_path):
    _, kit, environ = llmstack_kit(tmp_path, {})
    run = subprocess.run(["bash", "bin/llmstack", "firewall", "show"], cwd=kit, env=environ,
                         capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    assert "proposing RFC 1918" in run.stderr and run.stdout.startswith("#!/usr/sbin/nft")
    env = (kit / ".env").read_text()
    assert "AIRGAP_INTERNAL_CIDRS=10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,fd00::/8" in env
    assert env.count("AIRGAP_INTERNAL_CIDRS=") == 1                    # set in place, not appended
    nft_ok(run.stdout)
    for bad in ("0.0.0.0/0", "::/0", "10.0.0.0/8,example.com"):
        (kit / ".env").write_text(re.sub(r"(?m)^AIRGAP_CLIENT_CIDRS=.*$", f"AIRGAP_CLIENT_CIDRS={bad}", env))
        refused = subprocess.run(["bash", "bin/llmstack", "firewall", "show"], cwd=kit, env=environ,
                                 capture_output=True, text=True)
        assert refused.returncode != 0 and "AIRGAP_" in refused.stderr, bad


def test_validation_mounts_every_volume_with_a_mode():
    # `-v dir:/out,z` is not an option: Podman takes "/out,z" as the path, and the report cannot be assembled.
    from layersmith.airgap.assets_path import VALIDATE

    mounts = re.findall(r'-v "[^"]*AG_VOLUME_SUFFIX[^"]*"', VALIDATE.read_text())
    assert len(mounts) >= 3 and all(re.search(r':(ro|rw)\$\{AG_VOLUME_SUFFIX:-\}"$', m) for m in mounts), mounts


def test_validation_does_not_expect_models_that_start_on_demand():
    recipe, files = stack_tree(strict_policy())
    conf = files["airgap/validate.conf"][0]
    for model in recipe["models"]:
        assert (f"internal.model.{model['alias']}|" in conf) is model["autostart"], model["alias"]


def test_a_status_that_cannot_be_read_does_not_fail_the_start():
    script = (Path(render.__file__).with_name("assets") / "stack" / "llmstack").read_text()
    assert "sleep 2; cmd_status || true" in script


def test_setup_fails_when_the_stack_does_not_start():
    from layersmith.llmstack import kit as stack_kit

    script = stack_kit.setup_script(stack_name="llmstack", runtime="podman", vllm=None, images=[], models=[],
                                    router_models=[], metadata=[], webui_port=3000)
    assert 'bin/llmstack up || fail "the stack did not start' in script


def test_setup_loads_the_firewall_by_default():
    from layersmith.llmstack import kit as stack_kit

    script = stack_kit.setup_script(stack_name="llmstack", runtime="podman", vllm=None, images=[], models=[],
                                    router_models=[], metadata=[], webui_port=3000)
    assert "firewall=1" in script and "--no-firewall) firewall=0" in script
    assert "bin/llmstack firewall apply --yes ||" in script
    # A rootless install asks sudo for the firewall and starts nothing when that fails.
    assert 'sudo "$dir/bin/llmstack" firewall apply --yes ||' in script and "WARNING: rootless install" not in script


def test_validation_configuration_is_valid_bash_and_lists_every_container(tmp_path):
    recipe, files = stack_tree(strict_policy())
    conf = tmp_path / "validate.conf"
    conf.write_text(files["airgap/validate.conf"][0])
    shown = subprocess.run(["bash", "-c", f'. "{conf}"; echo "$AG_CONTAINERS"; printf "%s\\n" "${{AG_HTTP_CHECKS[@]}}"'],
                           capture_output=True, text=True, check=True).stdout
    name = recipe["name"]
    assert f"{name}-router" in shown and f"{name}-open-webui|internal.webui_backend|http://envoy:" in shown
    meta = json.loads(files["airgap/validate-meta.json"][0])
    assert "internal.webui_client" in meta["required"] and f"external.tcp6.{name}-router" in meta["required"]
    assert any(c["id"] == "open-webui" for c in meta["not_fully_offline"])
    assert files["bin/airgap-validate"][1] == 0o755


def test_networkpolicy_is_default_deny_and_never_opens_the_internet():
    docs = list(yaml.safe_load_all(k8s.yaml(strict_policy(), "llm", {"open-webui": [8080]})))
    kinds = {d["metadata"]["name"]: d for d in docs if d}
    assert kinds["airgap-default-deny"]["spec"] == {"podSelector": {}, "policyTypes": ["Ingress", "Egress"]}
    text = json.dumps(docs)
    assert "0.0.0.0/0" not in text and "::/0" not in text
    clients = kinds["airgap-allow-clients-open-webui"]["spec"]["ingress"][0]["from"]
    assert {"ipBlock": {"cidr": "10.20.30.0/24"}} in clients


def test_scripts_are_valid_bash_and_python(tmp_path):
    for script in (VALIDATE, render.STACK_ASSETS / "llmstack"):
        assert subprocess.run(["bash", "-n", str(script)]).returncode == 0
    subprocess.run([sys.executable, "-m", "py_compile", str(PROBE)], check=True)
    if shutil.which("shellcheck"):
        run = subprocess.run(["shellcheck", "-S", "warning", str(VALIDATE)], capture_output=True, text=True)
        assert run.returncode == 0, run.stdout


# -------------------------------------------------------------- validation

def test_verdict_is_never_pass_with_a_skipped_or_missing_test():
    verdict = probe_module().compute_verdict
    assert verdict([{"id": "a", "status": "pass"}]) == "PASS"
    assert verdict([{"id": "a", "status": "pass"}, {"id": "b", "status": "warn"}]) == "PASS_WITH_WARNINGS"
    assert verdict([{"id": "a", "status": "pass"}, {"id": "b", "status": "skipped"}]) == "INCOMPLETE"
    assert verdict([{"id": "a", "status": "pass"}], required=["a", "b"]) == "INCOMPLETE"
    assert verdict([{"id": "a", "status": "skipped"}, {"id": "b", "status": "fail"}]) == "FAIL"
    assert verdict([]) == "INCOMPLETE"


def test_uploaded_report_verdict_is_recomputed():
    report = {"schema": validation.SCHEMA, "stack": "llmstack", "verdict": "PASS",
              "tests": [{"id": "x", "group": "internal", "title": "t", "status": "skipped", "detail": ""}]}
    checked = validation.validate(report, expected_stack="llmstack")
    assert checked["claimed_verdict"] == "PASS" and checked["verdict"] == "INCOMPLETE"
    with pytest.raises(validation.InvalidReport, match="not 'other'"):
        validation.validate(report, expected_stack="other")
    with pytest.raises(validation.InvalidReport, match="schema"):
        validation.validate({"tests": []})


def test_assemble_turns_raw_observations_into_a_report(tmp_path):
    out = tmp_path
    meta = {"stack": "llmstack", "allowed": ["10.20.0.0/16"], "containers": ["llmstack-open-webui"],
            "optional_containers": [], "required": [], "host_egress": "containers", "internal_suffixes": ["example.internal"],
            "service_names": ["router"], "not_fully_offline": [], "addresses": {"10.89.0.5": "llmstack-open-webui"},
            "observation_ran": True, "observed_seconds": 600, "counters_delta": {"egress_blocked": 3}}
    (out / "meta.json").write_text(json.dumps(meta))
    (out / "host.jsonl").write_text(json.dumps({"id": "host.firewall", "group": "host", "title": "fw",
                                                "status": "pass", "detail": ""}) + "\n")
    probe = {"kind": "probe", "source": "llmstack-open-webui",
             "tcp4": [{"target": "1.1.1.1:443", "outcome": "timeout"}],
             "tcp6": [{"target": "[2606:4700:4700::1111]:443", "outcome": "network-unreachable"}],
             "dot": [{"target": "1.1.1.1:853", "outcome": "timeout"}],
             "dns_direct": [{"target": "1.1.1.1:53 (huggingface.co)", "outcome": "timeout"}],
             "external_names": [{"name": "huggingface.co", "outcome": "failed"}],
             "internal_names": [{"name": "router", "outcome": "resolved", "addresses": ["10.89.0.2"]}],
             "http": [{"id": "internal.webui_backend", "url": "http://envoy:8899/v1/models", "ok": True, "status": 200,
                       "title": "backend"}], "interfaces": ["eth0", "lo"]}
    (out / "probes.jsonl").write_text(json.dumps(probe) + "\n")
    (out / "kernel.log").write_text("2026-11-03T10:00:00+0000 h kernel: ls-airgap egress: IN=lsagabcp OUT=eth0 "
                                    "SRC=10.89.0.5 DST=140.82.121.6 LEN=60 PROTO=TCP SPT=40000 DPT=443\n")
    (out / "dns.tcpdump").write_text("10:00:01.1 IP 10.89.0.5.45000 > 10.20.0.53.53: 1234+ A? api.github.com. (32)\n"
                                     "10:00:02.1 IP 10.89.0.5.45001 > 10.20.0.53.53: 99+ A? nexus.example.internal. (40)\n")
    (out / "external.tcpdump").write_text("")
    env = {**os.environ, "PROBE_OUT": str(out)}
    subprocess.run([sys.executable, str(PROBE), "assemble"], env=env, check=True, capture_output=True)
    report = json.loads((out / "report.json").read_text())
    by_id = {t["id"]: t for t in report["tests"]}
    assert by_id["external.tcp4.llmstack-open-webui"]["status"] == "pass"
    assert by_id["observe.update-check"]["status"] == "fail" and "api.github.com" in by_id["observe.update-check"]["detail"]
    assert by_id["observe.blocked_attempts"]["status"] == "warn"
    assert report["attempts"][0] == {"kind": "egress", "source": "llmstack-open-webui", "destination": "140.82.121.6:443",
                                     "proto": "tcp", "count": 1, "blocked": True}
    assert [q["name"] for q in report["dns_queries"]] == ["api.github.com"]   # internal names are not attempts
    assert report["verdict"] == "FAIL"
    assert "RESULT: FAIL" in (out / "report.txt").read_text()


FAKE_RUNTIME = r'''#!/usr/bin/env python3
"""A stand-in for podman/docker: enough for airgap-validate to run its probes locally."""
import json, os, subprocess, sys
args = sys.argv[1:]
state = json.load(open(os.environ["FAKE_STATE"]))
if args[:1] == ["inspect"]:
    fmt, name = args[args.index("-f") + 1], args[-1]
    c = state["containers"].get(name)
    if c is None:
        sys.exit(1)
    if "State.Status" in fmt: print("running")
    elif "NetworkMode" in fmt: print(c.get("mode", "bridge"))
    elif "Privileged" in fmt: print("false")
    elif "range $k" in fmt: print("llmstack_internal ")
    elif "IPAddress" in fmt: print(c["ip"] + " ")
    sys.exit(0)
if args[:2] == ["network", "inspect"]: print("bridge"); sys.exit(0)
if args[:2] == ["image", "inspect"]: sys.exit(0)
if args[:1] == ["run"]:
    env, mounts, i = dict(os.environ), {}, 1
    while i < len(args):
        if args[i] == "-e": k, _, v = args[i + 1].partition("="); env[k] = v; i += 2
        elif args[i] == "-v": src, dst = args[i + 1].split(":")[:2]; mounts[dst] = src; i += 2
        elif args[i] in ("--network", "--cap-drop", "--security-opt", "--user", "--entrypoint"): i += 2
        elif args[i] == "--rm": i += 1
        else: break
    script, rest = args[i + 1], args[i + 2:]
    if "PROBE_OUT" in env: env["PROBE_OUT"] = mounts.get(env["PROBE_OUT"], env["PROBE_OUT"])
    sys.exit(subprocess.call([sys.executable, mounts.get(script, script), *rest], env=env))
sys.exit(0)
'''


def test_airgap_validate_runs_end_to_end_without_root_and_reports_incomplete(tmp_path):
    """The whole orchestrator with a fake runtime: probes run locally against unroutable TEST-NET targets."""
    recipe, files = stack_tree(strict_policy())
    stack_dir = tmp_path / "llmstack"
    render.write_tree(stack_dir, files)
    name = recipe["name"]
    conf = (stack_dir / "airgap/validate.conf").read_text()
    conf += ("AG_EXTERNAL_V4='192.0.2.1:443'\nAG_EXTERNAL_V6=''\nAG_EXTERNAL_DNS='192.0.2.53:53'\n"
             "AG_EXTERNAL_NAMES='nonexistent.invalid'\nAG_SERVICE_NAMES='localhost'\nAG_HTTP_CHECKS=()\nAG_PAGES=''\n"
             "AG_VOLUME_SUFFIX=''\nAG_PUBLISHED_PORTS=''\nAG_PUBLISH_ADDRESS=127.0.0.1\nAG_WEBUI_PORT=9\n")
    (stack_dir / "airgap/validate.conf").write_text(conf)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "podman").write_text(FAKE_RUNTIME)
    (bindir / "podman").chmod(0o755)
    containers = {f"{name}-{s}": {"ip": f"10.89.0.{i + 2}"} for i, s in enumerate(["router", "envoy", "sync", "open-webui"])}
    (tmp_path / "state.json").write_text(json.dumps({"containers": containers}))
    env = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}", "FAKE_STATE": str(tmp_path / "state.json"),
           "PROBE_TIMEOUT": "0.5", "AG_RUNTIME": "podman"}
    run = subprocess.run(["bash", str(stack_dir / "bin/airgap-validate"), "--no-observe", "--out", str(tmp_path / "r")],
                         env=env, capture_output=True, text=True, timeout=300)
    report = json.loads((tmp_path / "r/report.json").read_text())
    by_id = {t["id"]: t for t in report["tests"]}
    assert run.returncode in (1, 2), run.stderr
    assert by_id[f"external.tcp4.{name}-router"]["status"] == "pass"           # 192.0.2.1 never connects
    assert by_id[f"host.isolation.{name}-router"]["status"] == "pass"
    assert by_id["observe.leaks"]["status"] == "skipped"
    assert by_id["internal.webui_client"]["status"] == "skipped"
    assert report["verdict"] in ("INCOMPLETE", "FAIL")                          # never PASS without every test


# --------------------------------------------------------------------- API

def test_api_settings_firewall_networkpolicy_and_selfcheck(client):
    view = client.get("/api/airgap").json()
    assert view["policy"]["strict"] is False and view["environment"]["strict"][1] == "STRICT_AIRGAP_MODE"
    assert any(c["id"] == "open-webui" and c["offline"] == "partial" for c in view["components"])
    bad = client.put("/api/airgap", json={"settings": {"internal_cidrs": "0.0.0.0/0"}})
    assert bad.status_code == 422 and "whole internet" in bad.json()["detail"]
    saved = client.put("/api/airgap", json={"settings": {
        "strict": True, "internal_cidrs": "10.20.0.0/16", "client_cidrs": "10.20.30.0/24",
        "dns_servers": "10.20.0.53", "repositories": "huggingface=https://hf.example.internal",
        "published_ports": "8081"}}).json()
    assert saved["policy"]["strict"] is True and saved["errors"] == []
    assert any(r["what"] == "Internal DNS" for r in saved["allowed"])
    nft = client.get("/api/airgap/firewall").text
    assert "tcp dport { 8081 }" in nft and 'iifname "docker0" jump from_containers' in nft
    nft_ok(nft)
    assert client.get("/api/airgap/firewall?host_egress=everything").status_code == 422
    assert "airgap-default-deny" in client.get("/api/airgap/networkpolicy?namespace=llm").text
    assert client.get("/api/airgap/networkpolicy?namespace=Bad_Name").status_code == 422
    assert client.get("/api/airgap/files/airgap-validate").text.startswith("#!/usr/bin/env bash")
    assert client.get("/api/airgap/files/..%2f..%2fetc%2fpasswd").status_code == 404
    check = client.post("/api/airgap/selfcheck").json()
    ids = {t["id"]: t for t in check["tests"]}
    assert ids["model_downloads"]["status"] == "pass"            # the huggingface= mirror is used in strict mode
    assert check["verdict"] in ("PASS", "PASS_WITH_WARNINGS", "FAIL", "INCOMPLETE")


def test_api_model_downloads_are_refused_from_external_hosts_in_strict_mode(client):
    client.put("/api/airgap", json={"settings": {"strict": True, "internal_cidrs": "10.20.0.0/16"}})
    service = client.state["model_service"]
    from layersmith.services.llm_models import ModelError
    with pytest.raises(ModelError, match="Strict Air-Gap Mode"):
        service.metadata("Qwen/Qwen3-8B")


def test_api_records_a_validation_report_for_a_stack_build(client, monkeypatch):
    monkeypatch.setenv("LAYERSMITH_GPU_MIN_FREE_GB", "0")
    request = client.get("/api/llm-stack/catalog").json()["defaults"]["lightweight"]
    created = client.post("/api/projects", json={"name": "llmstack", "template": "Custom", "spec": {
        "aiml": {"template": "vllm", "version": "v0.32.0", "mode": "custom", "stack": request}}}).json()
    started = client.post(f"/api/projects/{created['id']}/builds", json={}).json()
    client.state["stack_images"].prepare = lambda ids: None
    client.state["model_service"].request = lambda repo, revision="main", catalog_key=None: "queued"
    run_pending_build(client, started["id"])
    kit = client.get(f"/api/builds/{started['id']}/stack").json()
    assert kit["files"][0]["name"] == "INSTALL.md"                # the one file to read first
    guide = client.get(f"/api/builds/{started['id']}/stack/INSTALL.md")
    assert guide.status_code == 200 and "sudo bash setup.sh" in guide.text and "AIRGAP_INTERNAL_CIDRS" in guide.text
    report = {"schema": validation.SCHEMA, "stack": "llmstack", "verdict": "PASS",
              "tests": [{"id": "host.firewall", "group": "host", "title": "fw", "status": "pass", "detail": "ok"}]}
    recorded = client.post(f"/api/builds/{started['id']}/airgap-report", json=report).json()
    assert recorded["verdict"] == "INCOMPLETE"                    # the stack's required tests are missing
    assert client.get(f"/api/builds/{started['id']}").json()["airgap_validation"]["claimed_verdict"] == "PASS"
    wrong = copy.deepcopy(report)
    wrong["stack"] = "another"
    assert client.post(f"/api/builds/{started['id']}/airgap-report", json=wrong).status_code == 422
    assert client.delete(f"/api/builds/{started['id']}/airgap-report").json() == {"deleted": True}
    assert client.get(f"/api/builds/{started['id']}").json()["airgap_validation"] is None
