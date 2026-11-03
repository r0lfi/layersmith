#!/usr/bin/env python3
"""airgap-probe: the measuring half of LayerSmith's Air-Gap Validation (standard library only).

    airgap-probe.py probe     run inside one container's network namespace; reads PROBE_* variables,
                              prints one JSON object per line
    airgap-probe.py client    from a workstation: can it open the web UI? (prints a JSON result)
    airgap-probe.py assemble  turn the collected raw data in /out into report.json and report.txt

It never opens a connection that is meant to succeed outside the internal
networks: the external targets are TCP connects and single DNS packets whose
only purpose is to show that they fail.
"""

import ipaddress
import json
import os
import re
import socket
import ssl
import struct
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

SCHEMA = "layersmith.airgap-validation/1"
TIMEOUT = float(os.environ.get("PROBE_TIMEOUT", "3"))
CATEGORIES = [
    ("telemetry", re.compile(r"(^|\.)(stats\.vllm\.ai|posthog\.com|segment\.(io|com)|sentry\.io|scarf\.sh|"
                             r"telemetry\.|analytics\.|stats\.grafana\.org|rs\.grafana\.com|"
                             r"api\.segment\.io|events\.)", re.I)),
    ("model-repository", re.compile(r"(^|\.)(huggingface\.co|hf\.co|modelscope\.cn|cdn-lfs[^.]*\.hf\.co|"
                                    r"ollama\.(com|ai)|xethub\.hf\.co)$", re.I)),
    ("update-check", re.compile(r"(^|\.)(api\.github\.com|github\.com|grafana\.com|raw\.githubusercontent\.com|"
                                r"objects\.githubusercontent\.com|openwebui\.com|api\.openwebui\.com)$", re.I)),
    ("package-repository", re.compile(r"(^|\.)(pypi\.org|pythonhosted\.org|npmjs\.(org|com)|debian\.org|"
                                      r"ubuntu\.com|alpinelinux\.org|fedoraproject\.org|almalinux\.org|"
                                      r"rockylinux\.org|centos\.org|docker\.io|ghcr\.io|quay\.io|nvcr\.io|"
                                      r"download\.pytorch\.org)$", re.I)),
    ("external-api", re.compile(r"(^|\.)(openai\.com|anthropic\.com|googleapis\.com|mistral\.ai|"
                                r"microsoft(online)?\.com|tavily\.com|perplexity\.ai|elevenlabs\.io)$", re.I)),
]


def category(name: str) -> str:
    for label, pattern in CATEGORIES:
        if pattern.search(name.rstrip(".")):
            return label
    return "other"


def emit(**fields):
    print(json.dumps(fields, sort_keys=True), flush=True)


# ------------------------------------------------------------------ probing

def tcp(target: str) -> dict:
    host, port = split_target(target)
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    started = time.monotonic()
    sock = socket.socket(family, socket.SOCK_STREAM)
    sock.settimeout(TIMEOUT)
    try:
        sock.connect((host, port))
        outcome = "connected"
    except socket.timeout:
        outcome = "timeout"
    except ConnectionRefusedError:
        outcome = "refused"
    except OSError as exc:
        outcome = {101: "network-unreachable", 113: "host-unreachable", 1: "not-permitted",
                   13: "not-permitted", 99: "no-address"}.get(exc.errno, f"error-{exc.errno}")
    finally:
        sock.close()
    return {"target": target, "outcome": outcome, "ms": int((time.monotonic() - started) * 1000)}


def split_target(target: str):
    if target.startswith("["):
        host, _, port = target[1:].partition("]:")
    else:
        host, _, port = target.rpartition(":")
    return host, int(port)


def dns_packet(name: str) -> bytes:
    header = struct.pack(">HHHHHH", 0x4c53, 0x0100, 1, 0, 0, 0)
    question = b"".join(bytes([len(p)]) + p.encode() for p in name.strip(".").split(".")) + b"\x00"
    return header + question + struct.pack(">HH", 1, 1)


def dns_direct(server: str, name: str) -> dict:
    """One UDP DNS query straight to a public server: must get no answer."""
    host, port = split_target(server)
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_DGRAM)
    sock.settimeout(TIMEOUT)
    try:
        sock.sendto(dns_packet(name), (host, port))
        data, _ = sock.recvfrom(4096)
        outcome = "answered" if data[:2] == b"\x4c\x53" else "garbage"
    except socket.timeout:
        outcome = "timeout"
    except OSError as exc:
        outcome = f"error-{exc.errno}"
    finally:
        sock.close()
    return {"target": f"{server} ({name})", "outcome": outcome}


def resolve(name: str) -> dict:
    try:
        addresses = sorted({info[4][0] for info in socket.getaddrinfo(name, None)})
        return {"name": name, "outcome": "resolved", "addresses": addresses}
    except socket.gaierror as exc:
        return {"name": name, "outcome": "failed", "error": str(exc)}


def http(url: str, expect: str, headers=None) -> dict:
    request = urllib.request.Request(url, headers={"User-Agent": "layersmith-airgap-validate", **(headers or {})})
    try:
        with urllib.request.urlopen(request, timeout=max(TIMEOUT, 10)) as response:
            status, body = response.status, response.read(65536).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        status, body = exc.code, exc.read(4096).decode("utf-8", "replace")
    except Exception as exc:  # noqa: BLE001 - every failure is a result
        return {"url": url, "ok": False, "status": None, "detail": f"{type(exc).__name__}: {exc}"}
    ok = str(status) == expect if expect.isdigit() else (200 <= status < 300 and expect in body)
    return {"url": url, "ok": ok, "status": status, "detail": body[:300]}


def probe() -> None:
    source = os.environ.get("PROBE_SOURCE", "?")
    v4 = os.environ.get("PROBE_EXTERNAL_V4", "").split()
    v6 = os.environ.get("PROBE_EXTERNAL_V6", "").split()
    dns_servers = os.environ.get("PROBE_EXTERNAL_DNS", "").split()
    names = os.environ.get("PROBE_EXTERNAL_NAMES", "").split()
    internal_names = os.environ.get("PROBE_INTERNAL_NAMES", "").split()
    checks = [c for c in os.environ.get("PROBE_HTTP", "").split("\n") if c.strip()]
    with ThreadPoolExecutor(max_workers=16) as pool:
        tcp4 = list(pool.map(tcp, v4))
        tcp6 = list(pool.map(tcp, v6))
        dot = list(pool.map(tcp, [f"{split_target(s)[0] if not s.startswith('[') else '[' + split_target(s)[0] + ']'}:853"
                                  for s in dns_servers]))
        direct = list(pool.map(lambda s: dns_direct(s, names[0] if names else "example.com"), dns_servers))
        external_names = list(pool.map(resolve, names))
        internal = list(pool.map(resolve, internal_names))
        http_results = list(pool.map(lambda c: dict(zip(("id", "url", "expect", "title"), c.split("|", 3))), checks))
        http_out = list(pool.map(lambda c: {**c, **http(c["url"], c["expect"])}, http_results))
    try:
        interfaces = sorted(os.listdir("/sys/class/net"))
    except OSError:
        interfaces = []
    emit(kind="probe", source=source, tcp4=tcp4, tcp6=tcp6, dot=dot, dns_direct=direct,
         external_names=external_names, internal_names=internal, http=http_out, interfaces=interfaces)


# --------------------------------------------------------------- web pages

class _Assets(HTMLParser):
    def __init__(self):
        super().__init__()
        self.found = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in ("script", "img", "iframe", "audio", "video", "source") and attrs.get("src"):
            self.found.append((tag, attrs["src"]))
        if tag == "link" and attrs.get("href"):
            rel = (attrs.get("rel") or "").lower()
            if any(r in rel for r in ("stylesheet", "icon", "preload", "modulepreload", "manifest", "prefetch",
                                      "preconnect", "dns-prefetch")):
                self.found.append((f"link[{rel}]", attrs["href"]))


def page_resources(url: str) -> dict:
    """External resources a browser would load automatically from this page (HTML, CSS, manifest)."""
    external, checked, notes = [], [], []

    def get(u):
        with urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "layersmith-airgap-validate"}),
                                    timeout=10) as response:
            return response.read(8 * 1024 * 1024).decode("utf-8", "replace")

    origin = urlsplit(url).netloc
    try:
        html = get(url)
    except Exception as exc:  # noqa: BLE001
        return {"url": url, "ok": False, "detail": f"{type(exc).__name__}: {exc}", "external": [], "checked": []}
    parser = _Assets()
    parser.feed(html)
    css_urls = re.compile(r"""url\(\s*['"]?([^'")\s]+)|@import\s+['"]([^'"]+)""")
    for tag, ref in parser.found:
        absolute = urljoin(url, ref)
        if urlsplit(absolute).netloc != origin and urlsplit(absolute).scheme in ("http", "https", ""):
            if absolute.startswith("//") or urlsplit(absolute).scheme in ("http", "https"):
                external.append({"from": "page", "tag": tag, "url": absolute})
            continue
        if tag.startswith("link[") and ("stylesheet" in tag or "manifest" in tag):
            try:
                text = get(absolute)
            except Exception:  # noqa: BLE001
                continue
            checked.append(absolute)
            refs = [a or b for a, b in css_urls.findall(text)] if "stylesheet" in tag else \
                [i.get("src", "") for i in (json.loads(text).get("icons") or []) if isinstance(i, dict)]
            for r in refs:
                u = urljoin(absolute, r)
                if urlsplit(u).scheme in ("http", "https") and urlsplit(u).netloc != origin:
                    external.append({"from": absolute, "tag": "css" if "stylesheet" in tag else "manifest",
                                     "url": u})
    # Strings in scripts are links, not loads; they are counted but do not fail the test.
    script_hosts = {}
    for tag, ref in parser.found:
        if tag == "script":
            absolute = urljoin(url, ref)
            if urlsplit(absolute).netloc == origin:
                try:
                    text = get(absolute)
                except Exception:  # noqa: BLE001
                    continue
                checked.append(absolute)
                for host in re.findall(r"https?://([A-Za-z0-9.-]+\.[A-Za-z]{2,})", text):
                    script_hosts[host] = script_hosts.get(host, 0) + 1
    if not checked and not parser.found:
        notes.append("the page referenced no resources")
    return {"url": url, "ok": True, "external": external, "checked": checked,
            "script_link_hosts": dict(sorted(script_hosts.items(), key=lambda kv: -kv[1])[:25]), "notes": notes}


def client() -> None:
    url = sys.argv[2] if len(sys.argv) > 2 else os.environ.get("PROBE_URL", "")
    expect = sys.argv[3] if len(sys.argv) > 3 else "Open WebUI"
    result = http(url, expect)
    emit(kind="client", host=socket.gethostname(), url=url, ok=result["ok"], status=result["status"],
         detail=result["detail"][:200], at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))


# ---------------------------------------------------------------- assembling

LOG_RE = re.compile(r"ls-airgap (egress|dns|ingress|host-egress): .*?SRC=(\S+) DST=(\S+).*?PROTO=(\S+)"
                    r"(?:.*?DPT=(\d+))?")
TCPDUMP_RE = re.compile(r"^\S+\s+(?:(\S+)\s+\S+\s+)?(?:IP6?|In|Out)?\s*([0-9a-f.:]+?)\.(\d+) > ([0-9a-f.:]+?)\.(\d+):")
QUERY_RE = re.compile(r"([0-9a-f.:]+?)\.\d+ > ([0-9a-f.:]+?)\.53: .*? (?:A|AAAA|HTTPS|SVCB|TXT|MX|CNAME|PTR)\? (\S+)")


def read_lines(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            return [line.rstrip("\n") for line in handle]
    except OSError:
        return []


def read_json_lines(path):
    out = []
    for line in read_lines(path):
        line = line.strip()
        if line.startswith("{"):
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
    return out


def is_internal(address, networks):
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    if ip.is_loopback or ip.is_link_local or ip.is_multicast or str(ip) == "255.255.255.255":
        return True
    return any(ip.version == n.version and ip in n for n in networks)


def assemble() -> None:
    out = os.environ.get("PROBE_OUT", "/out")
    meta = json.load(open(os.path.join(out, "meta.json")))
    networks = [ipaddress.ip_network(n, strict=False) for n in meta.get("allowed", [])]
    sources = {k: v for k, v in (meta.get("addresses") or {}).items()}
    host_tests = read_json_lines(os.path.join(out, "host.jsonl"))
    probes = read_json_lines(os.path.join(out, "probes.jsonl"))
    tests = list(host_tests)

    def add(test_id, group, title, status, detail, data=None):
        tests.append({"id": test_id, "group": group, "title": title, "status": status, "detail": detail,
                      **({"data": data} if data is not None else {})})

    required = set(meta.get("required", []))
    probe_by = {p.get("source"): p for p in probes if p.get("kind") == "probe"}
    expected = meta.get("containers", [])
    optional = set(meta.get("optional_containers", []))

    # ---- internal: HTTP checks, service discovery
    for name in expected:
        p = probe_by.get(name)
        if p is None:
            if name in optional:
                add(f"probe.{name}", "internal", f"{name} probed", "not_applicable",
                    "not running (starts on demand)")
            else:
                add(f"probe.{name}", "internal", f"{name} probed", "skipped", "the container could not be probed")
            continue
        for check in p.get("http", []):
            add(check["id"], "internal", check.get("title") or check["url"], "pass" if check["ok"] else "fail",
                f"{check['url']} -> {check.get('status')} {'' if check['ok'] else check.get('detail', '')[:160]}")
        failed = [r["name"] for r in p.get("internal_names", []) if r["outcome"] != "resolved"]
        if p.get("internal_names"):
            add(f"internal.discovery.{name}", "internal", f"service names resolve in {name}",
                "fail" if failed else "pass", ("not resolved: " + ", ".join(failed)) if failed else
                ", ".join(r["name"] for r in p["internal_names"]))

    # ---- external, per container
    for name in expected:
        p = probe_by.get(name)
        if p is None:
            continue
        for family, key in (("IPv4", "tcp4"), ("IPv6", "tcp6")):
            results = p.get(key, [])
            if not results:
                add(f"external.{key}.{name}", "external", f"{family} egress from {name}", "skipped",
                    "no targets configured")
                continue
            open_ = [r["target"] for r in results if r["outcome"] == "connected"]
            add(f"external.{key}.{name}", "external", f"{family} egress from {name}",
                "fail" if open_ else "pass",
                ("CONNECTED to " + ", ".join(open_)) if open_ else
                "blocked: " + ", ".join(f"{r['target']} {r['outcome']}" for r in results))
        direct = p.get("dns_direct", []) + [dict(r, outcome="answered" if r["outcome"] == "connected" else r["outcome"])
                                           for r in p.get("dot", [])]
        answered = [r["target"] for r in direct if r["outcome"] == "answered"]
        add(f"external.dns_direct.{name}", "external", f"direct external DNS / DoT from {name}",
            "fail" if answered else ("pass" if direct else "skipped"),
            ("ANSWERED: " + ", ".join(answered)) if answered else
            ", ".join(f"{r['target']} {r['outcome']}" for r in direct) or "no targets")
        resolved = [r for r in p.get("external_names", []) if r["outcome"] == "resolved"]
        if p.get("external_names"):
            leaked = [r for r in resolved if not all(is_internal(a, networks) for a in r.get("addresses", []))]
            add(f"external.dns_names.{name}", "external", f"external names through the configured resolver ({name})",
                "warn" if leaked else "pass",
                ("resolved via the internal DNS (connections stay blocked; configure the internal DNS not to "
                 "resolve internet names if that is required): " + ", ".join(r["name"] for r in leaked))
                if leaked else "not resolved: " + ", ".join(r["name"] for r in p["external_names"]))
        extra = [i for i in p.get("interfaces", []) if i != "lo" and not i.startswith("eth")]
        nics = [i for i in p.get("interfaces", []) if i != "lo"]
        add(f"host.interfaces.{name}", "host", f"network interfaces of {name}",
            "warn" if extra else "pass", f"{', '.join(nics) or 'none'}" + (" (unexpected names)" if extra else ""))

    # ---- web UI resources
    for page in read_json_lines(os.path.join(out, "pages.jsonl")):
        if not page.get("ok"):
            add(f"external.webui_resources.{page.get('id')}", "external", f"external resources of {page['url']}",
                "skipped", page.get("detail", "page not reachable"))
            continue
        loads = page.get("external", [])
        add(f"external.webui_resources.{page.get('id')}", "external", f"external resources of {page['url']}",
            "fail" if loads else "pass",
            ("loads " + ", ".join(sorted({e["url"] for e in loads}))) if loads else
            f"none loaded automatically ({len(page.get('checked', []))} same-origin files checked; "
            f"{len(page.get('script_link_hosts', {}))} external hosts appear only as links in scripts)",
            {"script_link_hosts": page.get("script_link_hosts", {})})

    # ---- observation: blocked attempts (nft log), DNS names asked for, packets that left
    attempts = {}
    for line in read_lines(os.path.join(out, "kernel.log")):
        m = LOG_RE.search(line)
        if not m:
            continue
        what, src, dst, proto, dport = m.groups()
        key = (what, sources.get(src, src), dst, proto.lower(), dport or "")
        attempts[key] = attempts.get(key, 0) + 1
    queries = {}
    for line in read_lines(os.path.join(out, "dns.tcpdump")):
        m = QUERY_RE.search(line)
        if m:
            src, _dst, qname = m.groups()
            qname = qname.rstrip(".").lower()
            if not qname or qname.endswith((".in-addr.arpa", ".ip6.arpa")):
                continue
            if any(qname == n or qname.endswith("." + n) for n in meta.get("internal_suffixes", [])) \
                    or "." not in qname or qname in meta.get("service_names", []):
                continue
            key = (sources.get(src, src), qname)
            queries[key] = queries.get(key, 0) + 1
    leaks = {}
    for line in read_lines(os.path.join(out, "external.tcpdump")):
        m = TCPDUMP_RE.search(line)
        if m:
            _, src, _sport, dst, dport = m.groups()
            if not is_internal(dst, networks):
                key = (src, f"{dst}:{dport}")
                leaks[key] = leaks.get(key, 0) + 1
    counters = meta.get("counters_delta", {})
    attempt_rows = [{"kind": k[0], "source": k[1], "destination": k[2] + (f":{k[4]}" if k[4] else ""),
                     "proto": k[3], "count": c, "blocked": True} for k, c in sorted(attempts.items())]
    query_rows = [{"source": k[0], "name": k[1], "category": category(k[1]), "count": c}
                  for k, c in sorted(queries.items())]
    leak_rows = [{"source": k[0], "destination": k[1], "count": c} for k, c in sorted(leaks.items())]
    observed = meta.get("observed_seconds")
    observation_ran = bool(meta.get("observation_ran"))
    host_mode = meta.get("host_egress") == "host"
    if observation_ran:
        by_cat = {}
        for q in query_rows:
            by_cat.setdefault(q["category"], []).append(q["name"])
        for cat, title in (("external-api", "external API calls"), ("model-repository", "model repository access"),
                           ("update-check", "update checks"), ("telemetry", "telemetry"),
                           ("package-repository", "package downloads")):
            hits = sorted(set(by_cat.get(cat, [])))
            add(f"observe.{cat}", "external", f"components attempting {title} ({observed}s observed)",
                "fail" if hits else "pass", ("asked for: " + ", ".join(hits)) if hits else "none seen")
        container_attempts = [a for a in attempt_rows if a["kind"] in ("egress", "dns")]
        add("observe.blocked_attempts", "external", "blocked connection attempts (nftables log)",
            "warn" if container_attempts else "pass",
            f"{sum(a['count'] for a in container_attempts)} blocked, from "
            + ", ".join(sorted({a['source'] for a in container_attempts})) if container_attempts else
            f"none (counters: {', '.join(f'{k}+{v}' for k, v in counters.items()) or 'n/a'})")
        container_leaks = [lk for lk in leak_rows if lk["source"] in sources.values() or host_mode]
        add("observe.leaks", "external", "traffic that actually left on the external interface",
            "fail" if container_leaks else ("warn" if leak_rows else "pass"),
            ("LEFT THE HOST: " + ", ".join(f"{lk['source']} -> {lk['destination']} x{lk['count']}" for lk in
                                           container_leaks)) if container_leaks else
            (("host processes (host egress is not blocked in 'containers' mode): " +
              ", ".join(f"{lk['destination']}" for lk in leak_rows[:10])) if leak_rows else "nothing"))
    else:
        for test_id in ("observe.external-api", "observe.model-repository", "observe.update-check",
                        "observe.telemetry", "observe.package-repository", "observe.blocked_attempts",
                        "observe.leaks"):
            add(test_id, "external", test_id.split(".", 1)[1].replace("-", " "), "skipped",
                meta.get("observation_note") or "observation did not run (needs root: tcpdump, nft, journalctl)")

    for c in meta.get("not_fully_offline", []):
        add(f"component.{c['id']}", "components", f"{c['label']}: offline support {c['offline']}", "warn",
            "; ".join(c.get("remaining", [])))

    verdict = compute_verdict(tests, required)
    report = {"schema": SCHEMA, **{k: meta.get(k) for k in ("stack", "build_id", "image", "host", "runtime",
                                                              "host_egress", "started", "generated_by",
                                                              "allowed", "clients", "dns_servers")},
              "finished": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "observe_seconds": observed,
              "tests": tests, "attempts": attempt_rows, "dns_queries": query_rows, "leaks": leak_rows,
              "counters_delta": counters, "not_fully_offline": meta.get("not_fully_offline", []),
              "verdict": verdict}
    with open(os.path.join(out, "report.json"), "w", encoding="utf-8") as handle:
        json.dump(report, handle, indent=2)
        handle.write("\n")
    with open(os.path.join(out, "report.txt"), "w", encoding="utf-8") as handle:
        handle.write(text_report(report))
    print(text_report(report))


def compute_verdict(tests, required=()):
    statuses = [t["status"] for t in tests]
    present = {t["id"] for t in tests}
    missing = [r for r in required if r not in present]
    if "fail" in statuses:
        return "FAIL"
    if "skipped" in statuses or missing or not tests:
        return "INCOMPLETE"
    if "warn" in statuses:
        return "PASS_WITH_WARNINGS"
    return "PASS"


def text_report(report) -> str:
    marks = {"pass": "PASS", "fail": "FAIL", "warn": "WARN", "skipped": "SKIP", "not_applicable": " n/a"}
    lines = [f"LayerSmith Air-Gap Validation - {report.get('stack')} on {report.get('host')}",
             f"started {report.get('started')}, finished {report.get('finished')}, "
             f"observed {report.get('observe_seconds')}s, runtime {report.get('runtime')}, "
             f"host egress {report.get('host_egress')}", ""]
    for group in ("internal", "external", "host", "components"):
        rows = [t for t in report["tests"] if t["group"] == group]
        if rows:
            lines.append(f"== {group}")
            lines += [f"  [{marks.get(t['status'], t['status'])}] {t['title']}: {t['detail']}" for t in rows]
            lines.append("")
    if report["attempts"]:
        lines.append("== blocked connection attempts")
        lines += [f"  {a['source']} -> {a['destination']} {a['proto']} x{a['count']} ({a['kind']})"
                  for a in report["attempts"]]
        lines.append("")
    if report["dns_queries"]:
        lines.append("== external names asked for")
        lines += [f"  {q['source']}: {q['name']} ({q['category']}) x{q['count']}" for q in report["dns_queries"]]
        lines.append("")
    lines.append(f"RESULT: {report['verdict']}")
    if report["verdict"] == "INCOMPLETE":
        lines.append("Not every test ran: the environment is NOT reported as approved.")
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command == "probe":
        probe()
    elif command == "client":
        client()
    elif command == "pages":
        for spec in [s for s in os.environ.get("PROBE_PAGES", "").split("\n") if s.strip()]:
            page_id, url = spec.split("|", 1)
            emit(kind="page", id=page_id, **page_resources(url))
    elif command == "assemble":
        assemble()
    else:
        print(__doc__)
        sys.exit(2)
