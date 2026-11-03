"""Strict Air-Gap firewall, live: the generated nftables ruleset against real packets (opt-in).

    LAYERSMITH_AIRGAP_LIVE=1 .venv/bin/pytest tests/test_airgap_live.py -v -s

Runs in ONE throwaway privileged Podman container, whose network namespace
plays the container host; the machine running the test is not touched. Inside:

  internet   netns "inet", 203.0.113.10 and 2001:db8:ffff::10 (any address not internal is "the internet")
  LAN        netns "lan", 10.92.0.0/24 + fd92::/64: internal web server .80, DNS .53, clients .20 (allowed)
             and .99 (not in the client networks)
  container  netns "ctr" on bridge lsagtest01p (10.93.0.0/24, fd93::/64), NAT'd out and published on
             port 3000 -> 8080, like Docker or rootful Podman do it - including a catch-all accept table
             standing in for the runtime's own rules, which must not open a hole.

The test asserts traffic that must work and traffic that must not, before
and after loading LayerSmith's ruleset, for IPv4 and IPv6, then the host mode.
"""

import os
import shutil
import subprocess

import pytest

import re

from layersmith.airgap import firewall
from layersmith.airgap import policy as ap
from layersmith.llmstack import recipes, render

pytestmark = pytest.mark.skipif(os.environ.get("LAYERSMITH_AIRGAP_LIVE") != "1" or not shutil.which("podman"),
                                reason="opt-in: LAYERSMITH_AIRGAP_LIVE=1 and Podman")
IMAGE = os.environ.get("LAYERSMITH_AIRGAP_LIVE_IMAGE", "docker.io/library/alpine:3.22")


SCENARIO = r'''
set -eu
apk add --no-cache -q nftables iproute2 python3 util-linux coreutils sed gawk >/dev/null
ok=0; bad=0
check() {  # name expect(ok|blocked) command...
  local name=$1 expect=$2; shift 2
  if "$@" >/dev/null 2>&1; then got=ok; else got=blocked; fi
  if [ "$got" = "$expect" ]; then echo "PASS $name ($got)"; ok=$((ok+1)); else echo "FAIL $name: expected $expect, got $got"; bad=$((bad+1)); fi
}
tcp() { ns_run "$1" python3 -c "import socket,sys; s=socket.create_connection((sys.argv[1], int(sys.argv[2])), 2); s.close()" "$2" "$3"; }
udpdns() { ns_run "$1" python3 -c "
import socket,sys; s=socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.settimeout(2)
s.sendto(b'\x12\x34\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00\x07example\x03com\x00\x00\x01\x00\x01', (sys.argv[1], 53))
s.recvfrom(512)" "$2"; }
tcpfrom() { ns_run "$1" python3 -c "
import socket,sys; fam = socket.AF_INET6 if ':' in sys.argv[2] else socket.AF_INET
s=socket.socket(fam); s.bind((sys.argv[1], 0)); s.settimeout(2); s.connect((sys.argv[2], int(sys.argv[3]))); s.close()" "$2" "$3" "$4"; }
hosttcp() { python3 -c "import socket,sys; s=socket.create_connection((sys.argv[1], int(sys.argv[2])), 2); s.close()" "$1" "$2"; }

sysctl -qw net.ipv4.ip_forward=1 net.ipv6.conf.all.forwarding=1
# Network namespaces held open by a sleeping process each; nsenter only enters them (ip netns would
# remount /sys, which a rootless privileged container may not do).
declare -A PID=()
for ns in inet lan ctr; do unshare -n sleep infinity & PID[$ns]=$!; done
sleep 0.5
ns_run() { local ns=$1; shift; nsenter -t "${PID[$ns]}" -n "$@"; }
# internet
ip link add ext0 type veth peer name i0; ip link set i0 netns "${PID[inet]}"
ip addr add 203.0.113.1/24 dev ext0; ip -6 addr add 2001:db8:ffff::1/64 dev ext0 nodad; ip link set ext0 up
ns_run inet ip addr add 203.0.113.10/24 dev i0; ns_run inet ip -6 addr add 2001:db8:ffff::10/64 dev i0 nodad
ns_run inet ip link set i0 up; ns_run inet ip link set lo up
ns_run inet ip route add default via 203.0.113.1; ns_run inet ip -6 route add default via 2001:db8:ffff::1
ip route replace default via 203.0.113.10; ip -6 route replace default via 2001:db8:ffff::10
# LAN
ip link add lan0 type veth peer name l0; ip link set l0 netns "${PID[lan]}"
ip addr add 10.92.0.1/24 dev lan0; ip -6 addr add fd92::1/64 dev lan0 nodad; ip link set lan0 up
for a in 10.92.0.80 10.92.0.53 10.92.0.20 10.92.0.99; do ns_run lan ip addr add $a/24 dev l0; done
ns_run lan ip -6 addr add fd92::80/64 dev l0 nodad; ns_run lan ip -6 addr add fd92::20/64 dev l0 nodad
ns_run lan ip link set l0 up; ns_run lan ip link set lo up
ns_run lan ip route add default via 10.92.0.1; ns_run lan ip -6 route add default via fd92::1
# container on a runtime-style bridge
ip link add lsagtest01p type bridge; ip addr add 10.93.0.1/24 dev lsagtest01p; ip -6 addr add fd93::1/64 dev lsagtest01p nodad
ip link set lsagtest01p up
ip link add vc0 type veth peer name c0; ip link set vc0 master lsagtest01p up; ip link set c0 netns "${PID[ctr]}"
ns_run ctr ip addr add 10.93.0.2/24 dev c0; ns_run ctr ip -6 addr add fd93::2/64 dev c0 nodad
ns_run ctr ip link set c0 up; ns_run ctr ip link set lo up
ns_run ctr ip route add default via 10.93.0.1; ns_run ctr ip -6 route add default via fd93::1
# servers: internet 443/53, LAN web 80 and DNS 53, the container's web UI 8080
serve() { ns_run "$1" python3 -c "
import socket,sys,threading
fam = socket.AF_INET6 if ':' in sys.argv[1] else socket.AF_INET
t = socket.socket(fam, socket.SOCK_STREAM); t.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
t.bind((sys.argv[1], int(sys.argv[2]))); t.listen(50)
if sys.argv[3] == 'dns':
    u = socket.socket(fam, socket.SOCK_DGRAM); u.bind((sys.argv[1], int(sys.argv[2])))
    def answer():
        while True:
            d, a = u.recvfrom(512); u.sendto(d[:2] + b'\x81\x80' + d[4:], a)
    threading.Thread(target=answer, daemon=True).start()
while True:
    c, _ = t.accept(); c.close()" "$2" "$3" "$4" & }
serve inet 203.0.113.10 443 tcp; serve inet 203.0.113.10 53 dns; serve inet 2001:db8:ffff::10 443 tcp
serve lan 10.92.0.80 80 tcp; serve lan 10.92.0.53 53 dns; serve lan fd92::80 80 tcp
serve ctr :: 8080 tcp   # dual-stack: IPv4 and IPv6
sleep 1
# what a container runtime does: NAT out, publish 3000 -> 8080, and accept everything in its own forward chain
nft -f - <<'NFT'
table inet fake_runtime {
  chain prerouting {
    type nat hook prerouting priority dstnat; policy accept;
    ip daddr 10.92.0.1 tcp dport 3000 dnat ip to 10.93.0.2:8080
    ip6 daddr fd92::1 tcp dport 3000 dnat ip6 to [fd93::2]:8080
  }
  chain postrouting {
    type nat hook postrouting priority srcnat; policy accept;
    ip saddr 10.93.0.0/24 oifname != "lsagtest01p" masquerade
    ip6 saddr fd93::/64 oifname != "lsagtest01p" masquerade
  }
  chain forward {
    type filter hook forward priority filter; policy accept;
    accept
  }
}
NFT

echo "== before the air-gap firewall: the setup itself leaks, as a plain runtime does"
check "before: container -> internet IPv4" ok tcp ctr 203.0.113.10 443
check "before: container -> internet IPv6" ok tcp ctr 2001:db8:ffff::10 443

echo "== containers mode"
TABLE=$(sed -n 's/^table inet \([a-z0-9_]*\) {$/\1/p' /work/kit/firewall/airgap.nft.in | head -1)
# As on a GPU server: the kit's template, filled from .env by llmstack, loaded as root.
cp -r /work/kit /opt/llmstack
llm() { PATH=/work/fakebin:$PATH bash /opt/llmstack/bin/llmstack "$@"; }
llm firewall apply --yes
check "container -> internet IPv4 tcp/443" blocked tcp ctr 203.0.113.10 443
check "container -> internet IPv6 tcp/443" blocked tcp ctr 2001:db8:ffff::10 443
check "container -> external DNS udp/53" blocked udpdns ctr 203.0.113.10
check "container -> external DNS tcp/53" blocked tcp ctr 203.0.113.10 53
check "container -> internal web IPv4" ok tcp ctr 10.92.0.80 80
check "container -> internal web IPv6" ok tcp ctr fd92::80 80
check "container -> internal DNS" ok udpdns ctr 10.92.0.53
check "allowed client -> published port (IPv4)" ok tcpfrom lan 10.92.0.20 10.92.0.1 3000
check "allowed client -> published port (IPv6)" ok tcpfrom lan fd92::20 fd92::1 3000
check "other LAN host -> published port" blocked tcpfrom lan 10.92.0.99 10.92.0.1 3000
check "host itself -> internet (containers mode leaves the host alone)" ok hosttcp 203.0.113.10 443
blocked=$(nft list counter inet "$TABLE" egress_blocked | grep -o 'packets [0-9]*' | awk '{print $2}')
dns=$(nft list counter inet "$TABLE" dns_blocked | grep -o 'packets [0-9]*' | awk '{print $2}')
check "egress counter counted the blocked attempts" ok test "${blocked:-0}" -gt 0
check "llmstack firewall status reports it loaded" ok llm firewall status
check "dns counter counted the blocked queries" ok test "${dns:-0}" -gt 0

check "re-loading the ruleset is atomic and idempotent" ok llm firewall apply --yes
echo "== host mode"
sed -i 's/^AIRGAP_HOST_EGRESS=.*/AIRGAP_HOST_EGRESS=host/' /opt/llmstack/.env
llm firewall apply --yes
check "host mode: host -> internet" blocked hosttcp 203.0.113.10 443
check "host mode: host -> internal" ok hosttcp 10.92.0.80 80
check "host mode: container -> internet" blocked tcp ctr 203.0.113.10 443
check "host mode: allowed client -> published port" ok tcpfrom lan 10.92.0.20 10.92.0.1 3000
check "host mode: other LAN host -> published port" blocked tcpfrom lan 10.92.0.99 10.92.0.1 3000
echo "RESULT ok=$ok bad=$bad"
[ "$bad" = 0 ]
'''


def make_kit(tmp_path):
    """A real stack kit with the test networks in .env; its bridges renamed to the scenario's bridge."""
    recipe = render.with_folders(recipes.resolve(recipes.default_request("lightweight")), {})
    kit = tmp_path / "kit"
    render.write_tree(kit, render.files(recipe, "localhost/llmstack-vllm:test", None, readme="", policy=ap.Policy()))
    env = (kit / ".env.example").read_text()
    for key, value in {"LLMSTACK_RUNTIME": "docker", "AIRGAP_INTERNAL_CIDRS": "10.92.0.0/24,fd92::/64",
                       "AIRGAP_CLIENT_CIDRS": "10.92.0.16/28,fd92::20/128", "AIRGAP_DNS_SERVERS": "10.92.0.53",
                       "AIRGAP_HOST_EGRESS": "containers"}.items():
        env = re.sub(rf"(?m)^{key}=.*$", f"{key}={value}", env)
    (kit / ".env").write_text(env)
    template = kit / "firewall/airgap.nft.in"
    template.write_text(template.read_text().replace(firewall.stack_interfaces(recipe["name"])["pattern"], "lsagtest01*"))
    fake = tmp_path / "fakebin"
    fake.mkdir()
    (fake / "docker").write_text("#!/bin/sh\nexit 0\n")
    (fake / "docker").chmod(0o755)
    for path in tmp_path.rglob("*"):
        path.chmod(path.stat().st_mode | 0o044 | (0o011 if path.is_dir() else 0))


def test_generated_ruleset_blocks_the_internet_and_keeps_the_internal_network(tmp_path):
    make_kit(tmp_path)
    (tmp_path / "scenario.sh").write_text(SCENARIO)
    run = subprocess.run(["podman", "run", "--rm", "--privileged", "-v", f"{tmp_path}:/work:ro,z", IMAGE,
                          "sh", "-c", "apk add --no-cache -q bash >/dev/null && bash /work/scenario.sh"],
                         capture_output=True, text=True, timeout=600)
    print(run.stdout[-6000:], run.stderr[-3000:])
    assert run.returncode == 0, run.stdout[-4000:] + run.stderr[-2000:]
    assert "RESULT ok=" in run.stdout and "bad=0" in run.stdout
