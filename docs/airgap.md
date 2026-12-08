# Strict Air-Gap Mode

**Internal access: allowed. Container-to-container traffic: allowed. Internet: denied.**

Strict Air-Gap Mode makes LayerSmith build, configure and export environments
that run in a fully air-gapped network, and keeps LayerSmith itself from
reaching the internet. It is a normal internal IT system: users open the web
UI from their workstations, services talk to each other by name, admins use
SSH, monitoring and internal DNS. The only thing missing is the internet.

This is enforced twice:

- **application level:** every component is configured offline (telemetry,
  update checks, downloads, external APIs off), with the settings each
  program actually reads;
- **network level:** nftables on the host, default deny for everything that is
  not internal, IPv4 and IPv6, and NetworkPolicy on Kubernetes.

Nothing falls back to the internet anywhere. A missing image, package or
model stops with a message that says what is missing and how to provide it.

## Configuration

**Settings → Network & Air-Gap Configuration**, or the environment. A value
set in the environment wins and is shown read-only. Each setting has a
`LAYERSMITH_` name; the bare names on the right are accepted too.

| Setting | Variables | |
|---|---|---|
| Strict Air-Gap Mode | `LAYERSMITH_STRICT_AIRGAP_MODE`, `STRICT_AIRGAP_MODE` | on/off |
| Allow internal network access | `LAYERSMITH_ALLOW_INTERNAL_NETWORK_ACCESS`, `ALLOW_INTERNAL_NETWORK_ACCESS` | off: only DNS/NTP besides the containers themselves |
| Allowed internal CIDRs | `LAYERSMITH_ALLOWED_INTERNAL_CIDRS`, `ALLOWED_INTERNAL_CIDRS` | IPv4 and IPv6; **not** assumed to be RFC 1918; `0.0.0.0/0` and `::/0` are refused |
| Allowed client networks | `LAYERSMITH_ALLOWED_LAN_CIDRS`, `ALLOWED_LAN_CIDRS` | who may open published services (empty: every internal network) |
| Internal DNS servers | `LAYERSMITH_INTERNAL_DNS_SERVERS`, `INTERNAL_DNS_SERVERS` | the only servers port 53 may go to |
| Internal NTP servers | `LAYERSMITH_INTERNAL_NTP_SERVERS`, `INTERNAL_NTP_SERVERS` | |
| Internal container registry | `LAYERSMITH_INTERNAL_REGISTRY`, `INTERNAL_REGISTRY` | `registry.example.internal:5000[/prefix]` |
| Registry layout | `LAYERSMITH_INTERNAL_REGISTRY_LAYOUT` | `host-path` (`<registry>/docker.io/library/alpine`) or `path` |
| Internal package repositories | `LAYERSMITH_INTERNAL_REPOSITORIES`, `INTERNAL_REPOSITORIES` | `name=URL`, see below |
| Internal API endpoints | `LAYERSMITH_INTERNAL_API_ENDPOINTS`, `INTERNAL_API_ENDPOINTS` | URLs |
| Internal domains | `LAYERSMITH_INTERNAL_DOMAINS`, `INTERNAL_DOMAINS` | names ending in these are internal |
| Publish address | `LAYERSMITH_PUBLISH_ADDRESS`, `PUBLISH_ADDRESS` | the host's internal address published ports bind to |
| Published service ports | `LAYERSMITH_PUBLISHED_PORTS`, `PUBLISHED_PORTS` | for the host firewall of the LayerSmith host |
| Host egress | `LAYERSMITH_AIRGAP_HOST_EGRESS` | `containers` (default) or `host` (dedicated host) |
| Internal CA file | `LAYERSMITH_INTERNAL_CA_FILE`, `INTERNAL_CA_FILE` | path on the target host, mounted into the stack |
| Enable Air-Gap Validation | `LAYERSMITH_AIRGAP_VALIDATION`, `ENABLE_AIRGAP_VALIDATION` | |
| Observation period | `LAYERSMITH_AIRGAP_OBSERVE_SECONDS` | default 600 |

"Internal" means: inside the internal CIDRs (or one of the DNS/NTP servers),
a listed host (registry, repositories, API endpoints), a name under an
internal domain, or a single-label service name (`router`, `vllm-general`).
Anything else is external.

### Internal package repositories

One `name=URL` per entry. The mirror must serve the same tree as the upstream
(a proxy/remote repository in Nexus, Artifactory or Pulp, or a plain mirror);
LayerSmith swaps the prefix and nothing else.

| Name | Stands in for |
|---|---|
| `pypi` | the index, e.g. `https://nexus.example.internal/repository/pypi/simple`; direct links on `files.pythonhosted.org` map to the same repository without `/simple` |
| `npm` | `registry.npmjs.org` |
| `huggingface` | `huggingface.co` (LayerSmith's own model downloads use it too) |
| `debian`, `debian-security`, `ubuntu`, `ubuntu-security`, `ubuntu-ports` | `deb.debian.org/debian`, `…/debian-security`, `archive.ubuntu.com/ubuntu`, `security.ubuntu.com/ubuntu`, `ports.ubuntu.com/ubuntu-ports` |
| `alpine` | `dl-cdn.alpinelinux.org/alpine` |
| `almalinux`, `rocky`, `centos-stream`, `fedora`, `epel` | each distribution's repository tree |
| `nvidia-cuda` | `developer.download.nvidia.com/compute/cuda/repos` |
| any upstream URL prefix | e.g. `https://github.com=https://nexus.example.internal/repository/github` |

The upstreams were read from the repository files of every base image in
LayerSmith's catalogue (AlmaLinux 10, Rocky 9, CentOS Stream 10, Fedora 44,
Ubuntu 24.04/22.04, Debian 13/12, Alpine 3.22).

## What Strict Air-Gap Mode does

### LayerSmith itself

- **Base images** come from the internal registry by digest, or are used from
  local storage when already loaded (from an export package, for instance).
  A public registry is never contacted; with neither, the build stops.
- **Model downloads** go only to an internal host: the `huggingface=` mirror,
  or `LAYERSMITH_HF_ENDPOINT`.
- **Upstream tag lookups** (AI/ML templates) are refused.
- **The scanner** runs with `--skip-db-update --skip-java-db-update
  --offline-scan --skip-version-check --disable-telemetry` and `--network
  none`. Its vulnerability database has to be carried in.
- **The web UI** loads no external fonts, scripts, styles or images (checked by
  the self-check).
- **Run self-check** on the Settings page tests LayerSmith's own egress (IPv4,
  IPv6), its resolver, its model download source, the scanner, the registry
  and every mirror.

### Builds (every template)

Before the runtime sees anything, LayerSmith rewrites the final Containerfile
and the build context:

- `FROM` and `COPY --from` images → the internal registry's copy (or kept
  when local);
- URLs with a mirror → rewritten, in `RUN`, `ADD`, `ARG`, `ENV` and in
  requirement, constraint and lock files (hashes stay valid);
- each stage that uses a package manager gets its mirror: `ARG PIP_INDEX_URL`,
  `UV_INDEX_URL`, `npm_config_registry`, `HF_ENDPOINT` (ARG: reaches RUN, not
  kept in the image), and before the first apt/dnf/apk command
  `/usr/local/sbin/layersmith-airgap-repos`, which points the image's
  repository files at the internal mirrors. An enabled dnf repository with no
  internal source is switched off and named; a repository that would still
  point outside stops the build. The helper stays in the image, so the
  internal mirrors keep working there;
- **anything still external is an error, with its line**: a URL, `git clone`
  from outside, apt/dnf/apk/pip/npm/Hugging Face without a mirror, `go`,
  `cargo`, `gem`, `conda` or `composer` (no automatic mirror: vendor the
  dependencies), or `curl`/`wget` whose URL is built at run time.

The build record keeps the exact Containerfile that was built.

### The AI POC

The kit is for air-gapped GPU servers, so **its restrictions do not depend on
LayerSmith's own strict mode** (LayerSmith usually builds where the internet
is open, and the kit is carried in afterwards):

- every component is configured offline;
- `setup.sh` loads the **host firewall by default** (`--no-firewall` skips
  it): the containers may reach the internal networks and nothing else, IPv4
  and IPv6; Open WebUI stays reachable from the internal clients. The networks
  are set **on the GPU server** in `.env`:

  ```
  AIRGAP_INTERNAL_CIDRS=10.20.0.0/16,fd00:20::/48   # empty: proposed (RFC 1918, ULA, own subnets)
  AIRGAP_CLIENT_CIDRS=                               # who may open Open WebUI; empty: every internal network
  AIRGAP_DNS_SERVERS=10.20.0.53                      # empty: proposed from /etc/resolv.conf
  AIRGAP_NTP_SERVERS=
  AIRGAP_HOST_EGRESS=host                            # the whole server; containers: only the stack
  ```

  `llmstack firewall apply` fills them into `firewall/airgap.nft.in`, shows
  them, lets nft check the result, loads it and installs
  `<name>-airgap-firewall.service`, which loads it again at boot. Without
  values it proposes RFC 1918 + ULA + the server's own subnets (container
  bridges excluded) and the server's private resolvers, and writes them to
  `.env`. A public resolver in `/etc/resolv.conf` is left out with a warning.
  DNS servers get port 53 only. It also writes `firewall/POLICY.md`, the policy
  in plain words (`llmstack firewall explain`). A rootless install asks `sudo`
  for this step, and `setup.sh` starts nothing if the firewall did not load.
  With host egress `host`, set `AIRGAP_NTP_SERVERS`: public time servers are
  blocked too.
  With Strict Air-Gap Mode on in LayerSmith, its networks are the defaults in
  `.env.example`.

Also:

- Open WebUI, Semantic Router, vLLM and Grafana get the offline settings of
  the table below. The router's built-in default turns **OTLP tracing on**
  (to `vllm-sr-jaeger:4317`) and merges the configuration onto it, so the
  stack switches it off explicitly.
- vLLM: usage statistics off, Hugging Face Hub and ModelScope never contacted,
  models from `/models/<folder>` read-only; a missing model stops the
  container with a message instead of a download.
- Open WebUI is published on all interfaces by default (the firewall limits
  it to the client networks); with a publish address set in LayerSmith, on that
  address only.
- Each network gets a **named bridge** (`lsag<id>i`, `lsag<id>p`) so the
  firewall can tell the stack's traffic apart.
- With firewalld, the internal bridge gets its own zone (`lsag<id>`) that allows
  DNS to the host and nothing else. firewalld rejects what no zone allows, and
  Podman trusts only a normal network's subnet, so container names would
  otherwise fail on the internal network.
- With an internal CA file, it is mounted into Open WebUI, the router and
  Grafana (`SSL_CERT_FILE`, `REQUESTS_CA_BUNDLE`). TLS for the web UI itself is
  terminated by the internal reverse proxy, as before.
- New in the kit: `firewall/airgap.nft.in`, `k8s/networkpolicy.yaml`,
  `bin/airgap-validate`, `airgap/` (validation settings, components table,
  the policy the kit was made with).

```bash
sudo bash setup.sh                   # install, load the firewall, start (--no-firewall skips the firewall)
sudo llmstack firewall status        # counters of blocked traffic
sudo llmstack airgap-validate        # the validation report
llmstack mirror-images registry.example.internal:5000   # push the loaded images to the internal registry
```

## The host firewall

`firewall/airgap.nft.in` + `.env` (per stack) or **Settings → Host firewall** (the
LayerSmith host or any container host). One `inet` table of its own,
replaced atomically on every load:

| Chain | Hook | What |
|---|---|---|
| `forward` → `from_containers` | forward | from a managed bridge: other managed bridges, DNS only to the internal DNS servers, the allowed internal networks; everything else counted, logged (`ls-airgap egress:`) and dropped |
| `forward` → `to_containers` | forward | replies, other containers, published ports (DNAT) only from the client networks |
| `input` | input | published ports on a host socket (rootless Podman, docker-proxy): client networks only |
| `output` → `host_egress` | output | `host` mode: the whole host; rootless Podman: the stack owner's uid |

Docker's and Podman's own rules cannot open a hole: a packet must be accepted
by every base chain on its hook, and this table drops it. NAT cannot bypass it
either: DNAT happens before forward sees the real container address,
masquerading after forward has dropped the packet. The live test proves both
with a runtime-style accept-everything table loaded next to it.

DNS-over-TLS (853) and DNS-over-HTTPS to external resolvers fall under the
general drop. The default route is never removed: internal networks routed
through the same gateway keep working.

For a stack, `llmstack firewall apply` makes it permanent with a systemd
unit. For the LayerSmith host's own ruleset: save it to
`/etc/nftables/<table>.nft`, include it from the nftables service
configuration and enable the service.

**Not covered by any host firewall:** macvlan/ipvlan networks and host
networking skip the host's forward path. The stack uses neither, never runs
privileged and has no extra interfaces; Air-Gap Validation fails when a
container does.

## Network Security Profile AIRGAP-STRICT

An optional, reviewable alternative to the stack's own firewall: **default deny
egress, an explicit allowlist, firewall logging and a test report**. LayerSmith
changes no firewall here. It generates the files, you apply them with Ansible:

| File | |
|---|---|
| `airgap-policy.yml` | the policy, the only file to edit; keep it in Git |
| `airgap-apply.yml`, `roles/layersmith_airgap` | playbook and role, firewalld or nftables |
| `SECURITY.md`, `NETWORK-POLICY.md`, `FIREWALL-RULES.md` | documents rendered from the policy |
| `AIRGAP-TEST-REPORT.txt` | `NOT RUN` until the test has run on the host |
| `preview/` | the firewall files as the role will write them |

It is in every stack kit (`/opt/llmstack/network-security/`), on the build page
(**Network security profile**) and at `GET /api/builds/{id}/network-policy`
(`.../network-security.tar` for the files). DNS, NTP, the registry, mirrors and
internal APIs come from LayerSmith's air-gap settings; a name that does not
resolve to an internal address gets no rule and a `# TODO` line.

Only the server knows its admin networks and the subnets the runtime gave the
stack's networks. Those stay empty, so **the role refuses the policy until they
are filled in** rather than guess at a rule. `0.0.0.0/0`, `::/0`, ranges wider
than /8 (IPv4) or /32 (IPv6), host names, rules without a purpose and exceptions
without an approver are refused the same way, by one validator that LayerSmith
and the role share. `setup.sh` keeps an edited policy when run again.

```bash
cd /opt/llmstack/network-security
vi airgap-policy.yml
cp inventory.ini.example inventory.ini
ansible-playbook -i inventory.ini airgap-apply.yml --check --diff

# Together: until the second has loaded its rules the containers have no host firewall.
sudo llmstack firewall remove
ansible-playbook -i inventory.ini airgap-apply.yml -e layersmith_airgap_test_after_reboot=true
```

The stack's own firewall has to go first: if it drops a packet before this one
sees it, the test finds no evidence in this firewall's counters and reports the
block as unproven. Afterwards, update with `setup.sh --no-firewall`.

The playbook validates on the controller, backs up the firewall, arms a rollback
timer (5 minutes), loads the rules, and confirms only when a **new** SSH
connection works. Then it tests, again after a reload and (with the option above)
after a reboot. A blocked connection passes only when its own packets were counted
before this host's firewall and not after it (a temporary table `lsag_evidence`,
counters only). The deny rule's counter is no proof, because it also counts other
processes' traffic. No route is a warning. Packets that get past this firewall are a
failure, whatever stopped them later. Reports are fetched to `./reports/<host>/`.

With firewalld, published container ports are handled by a table of their own,
`layersmith_airgap_inbound` (`layersmith-airgap-inbound.service`): firewalld accepts
every DNAT connection before its policies, so the `ingress` rules for containers
would have no effect there. Without a matching rule a published port is closed. The
test checks that the table is loaded, but it cannot test inbound from another machine:
try `curl` from a listed and an unlisted client yourself.

Netavark trusts a normal network's subnet in firewalld but not an internal one's, so
containers on an internal network cannot look up each other's names while firewalld
runs. The stack's policy has `I-STACK-DNS` for this. Without the profile, a Podman
stack on a firewalld host needs the same opening.

Limits: the test's container checks use Podman, so containers on Docker are not
tested. The stack's internal network is declared with `mode: internal` and not probed, because it
has no route out (the test checks that). The startup test restarts Open WebUI and the router, so
run it outside working hours.

Run for real on an AlmaLinux 10 VM with firewalld and rootful and rootless Podman, at first load, after a
reload and after a reboot: every IPv4 block proven, published ports open only to listed clients, container
names on normal and internal networks. **Not** run: IPv6 to the internet (that VM has no IPv6 default route,
so these are warnings; the IPv6 deny itself was proven against one internal address), the nftables backend
on a real host, the rollback firing, and a real stack on a GPU server.

## Kubernetes / OpenShift

`k8s/networkpolicy.yaml` (or **Settings → NetworkPolicy**): default-deny for
ingress and egress, then DNS (cluster DNS and the internal servers), the
namespace itself, the internal networks, and ingress from the client networks
and the ingress controller to published pods. It only works where the network
plugin enforces NetworkPolicy (OVN-Kubernetes, Calico, Cilium), and it does not
cover hostNetwork pods or node traffic: keep the node firewall (or an
OpenShift EgressFirewall) as well. LayerSmith does not generate Kubernetes
deployments of the stack.

## Air-Gap Validation

`llmstack airgap-validate` on the target host, with the stack running:

| Group | Tests |
|---|---|
| internal | web UI on the publish address (from the host), web UI from a **separate workstation** (`airgap-validate client http://<server>:3000/ > client.json`, then `--client-report client.json`), internal DNS names, Open WebUI → router, the router, every running model, Prometheus, Grafana, service names in every container |
| external | from **each container's own network namespace**: TCP to public IPv4 and IPv6, direct DNS (UDP/TCP 53) and DoT to public resolvers, external names through the configured resolver; the web UI's HTML/CSS/manifest for external resources |
| observation (root) | for `AG_OBSERVE_SECONDS` after the tests: nftables counters and log (blocked attempts by container), DNS names the containers ask for (classified as telemetry, model repository, update check, package repository, external API), and a packet capture on the external interface for traffic that **really left** |
| host | firewall loaded, no host network / privileged / macvlan / ipvlan, published ports and their bind address, SSH and the runtime answer, (host mode) the host's own egress |
| components | every component without full offline support |

The probe runs in the stack's own vLLM image, joined to each container's
network namespace, with no capabilities. Blocked attempts are told apart from
traffic that got out. The report (`airgap/reports/<time>/report.json` and
`.txt`) is uploaded with `--upload http://<LayerSmith>` or on the build page.

**Result:** PASS, PASS_WITH_WARNINGS, FAIL or **INCOMPLETE**. A test that did
not run (no root, no workstation report, `--no-observe`) makes it
INCOMPLETE: the environment is never reported as approved without every test.
LayerSmith recomputes the result from the tests; the file's own verdict is
shown next to it but not trusted.

An internal DNS that resolves internet names is reported as a warning, not a
failure: direct external DNS is blocked and connections to the answers are
blocked too, but if names must not resolve either, configure the internal DNS
accordingly.

## Export and import

The stack kit is the export package: every image (split, with sha256 per part
and the image ID after loading, digests in `images.tsv`), every model and the
router models (checked against Hugging Face's checksums), the deployment
files, scripts, documentation, firewall, NetworkPolicy and validation. The
air-gap bundle of the build adds the image's SBOM when it was scanned.
`setup.sh` imports it without a network; `llmstack mirror-images` pushes the
images into the internal registry.

## Components and their offline support

Checked against the source of each pinned version on 2026-11-03
(`backend/layersmith/airgap/components.py`; the same table is in the Settings
page and in each kit as `airgap/components.json`).

| Component | Offline | Settings | What remains external |
|---|---|---|---|
| vLLM v0.32.0 | full | `VLLM_NO_USAGE_STATS=1`, `VLLM_DO_NOT_TRACK=1`, `DO_NOT_TRACK=1`, `VLLM_USE_MODELSCOPE=False`, `HF_HUB_OFFLINE=1`, `TRANSFORMERS_OFFLINE=1`, `HF_DATASETS_OFFLINE=1`, `HF_HUB_DISABLE_TELEMETRY=1` | nothing |
| Open WebUI v0.12.5 | **partial** | `OFFLINE_MODE`, `ENABLE_VERSION_UPDATE_CHECK=false`, model auto-updates off, community sharing, web search, image generation/editing, direct connections, Google Drive/OneDrive, runtime pip installs of tools, OAuth sign-up, webhooks, OpenTelemetry, Ollama off; strict mode also turns off the code interpreter and code execution (Pyodide can fetch packages) | `WEBUI_FAVICON_URL` is the constant `https://openwebui.com/favicon.png` (branding protected by its licence); connections an admin adds later are limited only by the firewall; `CUSTOM_NAME` must stay unset (it fetches api.openwebui.com) |
| vLLM Semantic Router v0.4.0 | full | `HF_HUB_OFFLINE=1`, tracing off in its configuration, pinned pre-installed models | nothing |
| Envoy v1.35.3, Prometheus v3.15.1, DCGM exporter | full | none needed | nothing |
| Grafana 13.2.5 | full | reporting, update and plugin-update checks, feedback links, news, Gravatar, external snapshots, plugin preinstall/catalogue/key retrieval, cloud migration off | nothing |
| Trivy 0.77.0 (LayerSmith's scanner) | **partial** | offline flags and `--network none` | the vulnerability database must be carried in |
| Qdrant, PostgreSQL, Redis, MCP servers | n/a | Qdrant: `QDRANT__TELEMETRY_DISABLED=true` | not part of a LayerSmith stack yet; MCP servers must be reviewed one by one |

No component LayerSmith ships has mandatory external licence validation.

## Limitations

- Nothing here was run on the GPU server or on a Docker production host yet:
  the firewall, the stack files and the validation were tested as described
  below. Run `llmstack airgap-validate` on the real host before calling it
  approved.
- The observation needs root (tcpdump, nft, journalctl). Without root the
  report is INCOMPLETE.
- Rootless Podman: container traffic leaves through the host as the stack
  owner's processes; the firewall matches that uid, and DNS names are captured
  on every interface.
- Docker cannot find a locally loaded image by digest unless it came from a
  registry: on Docker, mirror the images into the internal registry.
- The web UI check reads HTML, CSS and the manifest; URLs inside scripts are
  listed as links, not proof of a load. A browser-level check remains manual.

## Tests

| Test | Where | What |
|---|---|---|
| `tests/test_airgap.py` | CI, no runtime or root | policy parsing and refusals, rulesets (checked by `nft -c` in a user namespace), Containerfile rewrite and every external-download error, the repository helper against real repository files, guarded pulls, component settings, stack files, NetworkPolicy, report assembly and verdicts, `airgap-validate` end to end with a fake runtime, API |
| `tests/test_airgap_live.py` | opt-in, Podman | one privileged throwaway container: simulated internet (IPv4 and IPv6), LAN with DNS and clients, a NAT'd runtime bridge with a published port and an accept-everything runtime table; before/after the ruleset, containers and host mode (21 checks) |

```bash
LAYERSMITH_AIRGAP_LIVE=1 .venv/bin/pytest tests/test_airgap_live.py -v -s
```

The repository helper was also run inside the real AlmaLinux 10, Rocky 9,
CentOS Stream 10, Fedora 44, Ubuntu 24.04/22.04, Debian 13/12 and Alpine 3.22
images.
