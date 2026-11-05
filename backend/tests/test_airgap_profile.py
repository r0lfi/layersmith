"""Network Security Profile AIRGAP-STRICT: policy validation, generated files, and the parts of the
role's scripts that can run without root. The role itself is tested on a real host (see docs/airgap.md).
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import xml.etree.ElementTree as ET

import pytest
import yaml

from layersmith.airgap import firewall as nft_firewall
from layersmith.airgap import policy as ap
from layersmith.airgap import profile

ROLE = profile.ROLE
TEST_SCRIPT = ROLE / "files" / "airgap-test.sh"


def policy(**override) -> dict:
    base = {
        "deployment": "demo",
        "admin_networks": ["10.0.0.5/32"],
        "dns_servers": ["10.0.0.53"],
        "egress": [{"id": "E-MODELS", "purpose": "internal model server", "from": ["host", "containers"],
                    "destination": ["10.0.0.10"], "protocol": "tcp", "ports": [443]}],
        "container_networks": [{"name": "lsnet1", "mode": "rootful", "subnet": "10.89.0.0/24"},
                               {"name": "pasta", "mode": "rootless", "user": "lsuser"}],
    }
    return {**base, **override}


# ------------------------------------------------------------------ validation

def test_a_complete_policy_is_accepted():
    assert profile.check(policy()) == ([], [])


@pytest.mark.parametrize("change, expected", [
    ({"admin_networks": []}, "admin_networks is empty"),
    ({"admin_networks": ["0.0.0.0/0"]}, "means 'everything'"),
    ({"dns_servers": ["10.0.0.0/24"]}, "must be a single address"),
    ({"rollback_minutes": 0}, "rollback_minutes"),
    ({"backend": "iptables"}, "backend must be"),
    ({"egress": [{"id": "E", "purpose": "p", "from": ["host"], "destination": ["0.0.0.0/0"],
                  "protocol": "tcp", "ports": [443]}]}, "means 'everything'"),
    ({"egress": [{"id": "E", "purpose": "p", "from": ["host"], "destination": ["::/0"],
                  "protocol": "tcp", "ports": [443]}]}, "means 'everything'"),
    ({"egress": [{"id": "E", "purpose": "p", "from": ["host"], "destination": ["10.0.0.0/4"],
                  "protocol": "tcp", "ports": [443]}]}, "is wider than"),
    ({"egress": [{"id": "E", "purpose": "p", "from": ["host"], "destination": ["models.internal"],
                  "protocol": "tcp", "ports": [443]}]}, "is not an IP address"),
    ({"egress": [{"id": "E", "purpose": "p", "from": ["host"], "destination": ["10.0.0.10"],
                  "protocol": "tcp", "ports": []}]}, "needs at least one port"),
    ({"egress": [{"id": "E", "purpose": "", "from": ["host"], "destination": ["10.0.0.10"],
                  "protocol": "tcp", "ports": [443]}]}, "needs a purpose"),
    ({"egress": [{"id": "E", "purpose": "x\" drop", "from": ["host"], "destination": ["10.0.0.10"],
                  "protocol": "tcp", "ports": [443]}]}, "may not contain"),
    ({"container_networks": [{"name": "n", "mode": "rootful"}]}, "needs its subnet"),
    ({"exceptions": [{"id": "X", "what": "w", "reason": "r", "approved_by": ""}]}, "approved_by is required"),
])
def test_unsafe_or_incomplete_policies_are_refused(change, expected):
    errors, _ = profile.check(policy(**change))
    assert any(expected in e for e in errors), errors


def test_an_endpoint_that_is_not_internal_gives_no_destination_and_a_refused_policy():
    notes: list[str] = []
    entry = profile.endpoint_entry("E-API", "api", "https://8.8.8.8/v1", notes=notes)
    assert entry["destination"] == []
    assert entry["ports"] == [443]
    assert "did not resolve to an internal address" in notes[0]
    entry.pop("_host")
    errors, _ = profile.check(policy(egress=[entry]))
    assert any("destination is empty" in e for e in errors)


def test_merge_is_recursive_for_dictionaries_and_replaces_lists():
    merged = profile.merge(profile.defaults(), {"tests": {"external_v4": ["9.9.9.9"]}})
    assert merged["tests"]["external_v4"] == ["9.9.9.9"]
    assert merged["tests"]["startup_seconds"] == 60


def test_from_settings_uses_the_air_gap_settings_and_refuses_what_it_cannot_resolve():
    settings = ap.Policy(strict=True, internal_cidrs=["10.0.0.0/8"], dns_servers=["10.0.0.53"],
                         ntp_servers=["10.0.0.123"], registry="10.0.0.20:5000/mirror",
                         repositories={"pypi": "https://not-a-real-name.invalid/simple"})
    notes: list[str] = []
    built = profile.from_settings(settings, deployment="demo", admin_networks=["10.0.0.5/32"], notes=notes)
    by_id = {e["id"]: e for e in built["egress"]}
    assert built["dns_servers"] == ["10.0.0.53"] and built["ntp_servers"] == ["10.0.0.123"]
    assert by_id["E-REGISTRY"]["destination"] == ["10.0.0.20"] and by_id["E-REGISTRY"]["ports"] == [5000]
    assert by_id["E-MIRROR-1"]["destination"] == []
    assert any(n.startswith("E-MIRROR-1") for n in notes)
    assert any("E-MIRROR-1" in e for e in profile.check(built)[0])


# ---------------------------------------------------------------- generated files

@pytest.mark.parametrize("name", ["layersmith-airgap-admin", "layersmith-airgap-host-egress",
                                  "layersmith-airgap-forward"])
def test_firewalld_policies_are_well_formed(name):
    text = profile.firewall_files(policy())[f"firewalld/policies/{name}.xml"]
    assert text.startswith("<?xml")
    assert ET.fromstring(text).tag == "policy"


def _all_rule_addresses(root) -> set[str]:
    return {a for el in root.iter() for key, a in el.attrib.items() if key == "address"}


def test_no_firewalld_rule_opens_everything():
    files = profile.firewall_files(policy())
    for text in files.values():
        addresses = _all_rule_addresses(ET.fromstring(text))
        assert not addresses & {"0.0.0.0/0", "::/0"}


def test_admin_policy_accepts_ssh_only_from_the_admin_networks():
    root = ET.fromstring(profile.firewall_files(policy())["firewalld/policies/layersmith-airgap-admin.xml"])
    assert _all_rule_addresses(root) == {"10.0.0.5/32"}
    assert [(p.get("port"), p.get("protocol")) for p in root.iter("port")] == [("22", "tcp")]


def test_every_egress_rule_appears_in_the_host_egress_policy():
    text = profile.firewall_files(policy())["firewalld/policies/layersmith-airgap-host-egress.xml"]
    assert "10.0.0.10" in text and "E-MODELS" in text


def test_nftables_backend_is_accepted_by_nft():
    if not (shutil.which("nft") and shutil.which("unshare")):
        pytest.skip("nft/unshare not installed")
    text = profile.firewall_files(policy(backend="nftables"))["nftables/layersmith-airgap.nft"]
    ok, message = nft_firewall.check(text)
    if "Operation not permitted" in message:
        pytest.skip("user namespaces are not available here")
    assert ok, message + "\n" + text


@pytest.mark.parametrize("backend, path", [("firewalld", "preview/firewalld/policies/layersmith-airgap-admin.xml"),
                                           ("nftables", "preview/nftables/layersmith-airgap.nft")])
def test_the_bundle_holds_what_the_role_needs(backend, path):
    files = profile.bundle_files(policy(backend=backend))
    for name in ("airgap-policy.yml", "airgap-apply.yml", "ansible.cfg", "inventory.ini.example", "README.md",
                 "SECURITY.md", "NETWORK-POLICY.md", "FIREWALL-RULES.md", "AIRGAP-TEST-REPORT.txt",
                 "preview/airgap-test.conf", "roles/layersmith_airgap/tasks/main.yml", path):
        assert name in files, name
    assert files["roles/layersmith_airgap/files/airgap-test.sh"][1] == 0o755
    assert b"RESULT: NOT RUN" in files["AIRGAP-TEST-REPORT.txt"][0]
    assert not [n for n in files if "__pycache__" in n]


def test_the_policy_file_survives_a_yaml_round_trip():
    original = policy(ingress=[{"id": "I-UI", "purpose": "web UI", "to": "host", "sources": ["10.0.0.0/24"],
                                "protocol": "tcp", "ports": [3000]}], exceptions=[])
    loaded = yaml.safe_load(profile.policy_yaml(original, ["E-X: resolve this"]))["layersmith_airgap"]
    assert loaded == original


def test_the_policy_file_carries_open_questions_as_comments():
    assert "# TODO E-X: resolve this" in profile.policy_yaml(policy(), ["E-X: resolve this"])


def test_summary_reports_the_allowlist_and_refusals():
    good = profile.summary(policy())
    assert good["errors"] == []
    assert {"LS-DNS-UDP", "E-MODELS"} <= {e["id"] for e in good["egress"]}
    bad = profile.summary(policy(admin_networks=[]))
    assert any("admin_networks" in e for e in bad["errors"])


# ------------------------------------------------------------------- role scripts

@pytest.mark.parametrize("name", ["airgap-test.sh", "layersmith-airgap-rollback"])
def test_scripts_parse(name):
    assert subprocess.run(["bash", "-n", str(ROLE / "files" / name)]).returncode == 0


def _shell_function(name: str) -> str:
    lines = TEST_SCRIPT.read_text(encoding="utf-8").splitlines()
    start = lines.index(f"{name}() {{")
    return "\n".join(lines[start:lines.index("}", start) + 1])


FIREWALL_CMD = """#!/usr/bin/env bash
# firewall-cmd prints the attributes on the first line, for the running configuration only.
if [ "$1" = --permanent ]; then
    printf 'p\\n  priority: -1000\\n  rich rules:\\n\\t%s\\n' "$PERMANENT_RULE"
else
    printf 'p%s\\n  priority: -1000\\n  rich rules:\\n\\t%s\\n' "$RUNNING_ATTRS" "$RUNNING_RULE"
fi
"""


def _policy_check(tmp_path, function: str, **environ) -> int:
    fake = tmp_path / "firewall-cmd"
    fake.write_text(FIREWALL_CMD, encoding="utf-8")
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    defaults = {"PERMANENT_RULE": "a", "RUNNING_RULE": "a", "RUNNING_ATTRS": " (active)"}
    script = f"{_shell_function('policy_in_sync')}\n{_shell_function('policy_active')}\n{function} p"
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", **defaults, **environ}
    return subprocess.run(["bash", "-c", script], env=env).returncode


def test_an_active_policy_matches_its_permanent_configuration(tmp_path):
    """firewalld 2.4.3 prints "NAME (active)" only without --permanent: 2026-11-05 this failed on every host."""
    assert _policy_check(tmp_path, "policy_in_sync") == 0


def test_different_rules_are_a_difference(tmp_path):
    assert _policy_check(tmp_path, "policy_in_sync", RUNNING_RULE="b") == 1


@pytest.mark.parametrize("attributes, active", [(" (active)", True), (" (active, disabled)", True),
                                                (" (disabled)", False), ("", False)])
def test_policy_active_reads_the_attributes(tmp_path, attributes, active):
    assert (_policy_check(tmp_path, "policy_active", RUNNING_ATTRS=attributes) == 0) is active


def test_a_stopped_rollback_timer_is_not_taken_for_a_pending_one():
    """`grep active` also matches "inactive"."""
    assert "systemctl is-active -q layersmith-airgap-rollback.timer" in TEST_SCRIPT.read_text(encoding="utf-8")
