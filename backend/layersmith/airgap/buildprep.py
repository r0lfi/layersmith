"""Strict Air-Gap builds: point every download at an internal mirror, and stop on anything external.

Runs on the final Containerfile and the build context of every build,
whatever template produced them, before the runtime sees them:

  * FROM / COPY --from images are replaced by the internal registry's copy (or
    kept when the image is already in local storage; see images.py);
  * URLs with an internal mirror are rewritten (INTERNAL_REPOSITORIES:
    known repositories or any upstream URL prefix), in RUN/ADD lines and in
    requirement, constraint and lock files;
  * each stage that uses a package manager gets its mirror: ARG lines for
    pip/uv/npm/Hugging Face (ARG values reach RUN commands but are not kept in
    the image's environment), and before the first apt/dnf/apk command a
    helper, /usr/local/sbin/layersmith-airgap-repos, that rewrites the image's
    repository files to the internal mirrors and refuses any repository left
    pointing outside;
  * whatever still points outside - a URL, a package manager without a
    mirror, a download from a URL built at run time - is an error. The build
    stops before it starts and the message lists every one, with its line.

Nothing falls back to the internet: there is no "try the mirror, then the
original" anywhere.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from layersmith.airgap.policy import Policy

URL_RE = re.compile(r"""(?:https?|git|ssh)://[^\s"'`<>)\]|;\\]+""")
GIT_SSH_RE = re.compile(r"\bgit@([A-Za-z0-9.-]+):")
VAR_RE = re.compile(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?")
INSTRUCTION_RE = re.compile(r"^\s*([A-Za-z]+)\b(.*)$", re.S)
FROM_RE = re.compile(r"^(\s*FROM\s+)((?:--\S+\s+)*)(\S+)(.*)$", re.I | re.S)
COPY_FROM_RE = re.compile(r"(--from=)(\S+)", re.I)
HELPER = "/usr/local/sbin/layersmith-airgap-repos"
MARK = "# ---- LayerSmith Strict Air-Gap"

#: package manager -> (kind of mirror it needs, pattern on a RUN command)
PACKAGE_MANAGERS = {
    "apt": ("deb", re.compile(r"\bapt(?:-get)?\s+(?:-\S+\s+)*(?:install|update|upgrade|dist-upgrade|full-upgrade)\b")),
    "dnf": ("rpm", re.compile(r"\b(?:dnf|yum|microdnf|dnf5)\s+(?:-\S+\s+|--\S+=\S+\s+)*"
                              r"(?:install|update|upgrade|makecache|groupinstall|reinstall|distro-sync)\b")),
    "apk": ("apk", re.compile(r"\bapk\s+(?:-\S+\s+|--\S+\s+)*(?:add|update|upgrade|fix)\b")),
    "pip": ("pypi", re.compile(r"\b(?:pip3?(?:\.\d+)?|python3?(?:\.\d+)?\s+-m\s+pip|uv\s+pip)\s+install\b"
                               r"|\buv\s+(?:sync|add|lock|tool\s+install|run\s+--with)\b|\bpipx\s+install\b")),
    "npm": ("npm", re.compile(r"\b(?:npm|pnpm)\s+(?:install|ci|i|add|update)\b|\byarn(?:\s+(?:install|add))?\s*(?:$|&&|;)"
                              r"|\bnpx\s")),
    "hf": ("hf", re.compile(r"\b(?:huggingface-cli|hf)\s+download\b|snapshot_download\(")),
}
#: package managers LayerSmith has no automatic mirror for: their dependencies must come with the context.
UNSUPPORTED = {
    "go": re.compile(r"\bgo\s+(?:get|install|mod\s+download|build)\b"),
    "cargo": re.compile(r"\bcargo\s+(?:install|fetch|build)\b"),
    "gem": re.compile(r"\b(?:gem\s+install|bundle\s+install)\b"),
    "conda": re.compile(r"\b(?:conda|mamba|micromamba)\s+(?:install|create|update)\b"),
    "composer": re.compile(r"\bcomposer\s+(?:install|require|update)\b"),
}
#: Files in the context that package managers read URLs from.
CONTEXT_FILES = re.compile(r"(?:requirements[^/]*\.txt|constraints[^/]*\.txt|[^/]*\.lock|pylock[^/]*\.toml|"
                           r"package-lock\.json|npm-shrinkwrap\.json|[^/]*\.in|pip\.conf|\.npmrc|"
                           r"source-builds\.txt)$")
#: CentOS Stream repositories list only metalinks; their baseurl on the mirror, by repository id.
CENTOS_STREAM_REPOS = {
    "baseos": "$stream/BaseOS/$basearch/os/", "appstream": "$stream/AppStream/$basearch/os/",
    "crb": "$stream/CRB/$basearch/os/", "highavailability": "$stream/HighAvailability/$basearch/os/",
    "nfv": "$stream/NFV/$basearch/os/", "rt": "$stream/RT/$basearch/os/",
    "resilientstorage": "$stream/ResilientStorage/$basearch/os/",
    "extras-sig-extras-common": "SIGs/$stream/extras/$basearch/extras-common/",
}


class AirgapBuildError(ValueError):
    def __init__(self, problems: list[str]):
        self.problems = problems
        super().__init__("Strict Air-Gap Mode stopped the build before it started:\n  - " + "\n  - ".join(problems))


@dataclass
class Result:
    text: str
    notes: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    kinds: set[str] = field(default_factory=set)


@dataclass
class _Instruction:
    line: int           # 1-based first physical line
    raw: list[str]      # physical lines including continuations
    keyword: str = ""

    @property
    def text(self) -> str:
        return "\n".join(self.raw)


def _instructions(text: str) -> list[_Instruction]:
    out, current = [], None
    for number, line in enumerate(text.split("\n"), 1):
        if current is None:
            current = _Instruction(number, [line])
        else:
            current.raw.append(line)
        stripped = line.rstrip()
        continued = stripped.endswith("\\") and not stripped.lstrip().startswith("#")
        if current.raw and len(current.raw) > 1 and line.lstrip().startswith("#"):
            continued = True  # a comment inside a continued instruction does not end it
        if not continued:
            first = current.raw[0].lstrip()
            match = INSTRUCTION_RE.match(first) if first and not first.startswith("#") else None
            current.keyword = match.group(1).upper() if match else ""
            out.append(current)
            current = None
    if current is not None:
        out.append(current)
    return out


def _substitute(text: str, variables: dict[str, str]) -> str:
    return VAR_RE.sub(lambda m: variables.get(m.group(1), m.group(0)), text)


def _hostname(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def _sed_escape(text: str) -> str:
    return re.sub(r"([\\|&.*^$\[\]])", r"\\\1", text)


def repo_helper(policy: Policy) -> str:
    """POSIX sh that points apt/dnf/apk repository files at the internal mirrors, then refuses leftovers."""
    expressions = []
    for kind, upstream, internal in policy.mirrors():
        if kind in ("deb", "rpm", "apk", "url"):
            expressions.append(f"s|{_sed_escape(upstream)}|{_sed_escape(internal)}|g")
    centos = next((internal for kind, upstream, internal in policy.mirrors()
                   if upstream == "https://mirror.stream.centos.org"), None)
    rpm_expr = ["s/^#[[:space:]]*baseurl=/baseurl=/"]
    if centos:
        for repo, path in CENTOS_STREAM_REPOS.items():
            rpm_expr.append(f"s|^metalink=https://mirrors\\.centos\\.org/metalink\\?repo=centos-{repo}-\\$stream&arch=\\$basearch.*$|"
                            f"baseurl={_sed_escape(centos)}/{_sed_escape(path)}|")
    rpm_expr.append("s/^(mirrorlist|metalink)=/#&/")
    domains = set(policy.internal_domains)
    # Hosts inside an internal domain are already covered by its *.domain pattern.
    allowed = sorted(domains | {h for h in policy.listed_hosts()
                                if not any(h == d or h.endswith("." + d) for d in domains)})
    quoted = lambda items: " ".join("-e '" + e.replace("'", "'\\''") + "'" for e in items)  # noqa: E731
    lines = [
        "#!/bin/sh",
        "# Written by LayerSmith Strict Air-Gap Mode: package repositories -> internal mirrors only.",
        "set -e",
        "files=''",
        "bad=''",
        "for f in /etc/apt/sources.list /etc/apt/sources.list.d/*.list /etc/apt/sources.list.d/*.sources "
        "/etc/apk/repositories /etc/yum.repos.d/*.repo; do [ -f \"$f\" ] && files=\"$files $f\"; done",
        "[ -n \"$files\" ] || exit 0",
        "for f in $files; do",
        "  case $f in *.repo) sed -i -E " + quoted(rpm_expr) + " \"$f\" ;; esac",
        *(["  sed -i " + quoted(expressions) + " \"$f\""] if expressions else []),
        "done",
        # Active lines that still name a host: every host must be internal. For dnf only enabled repositories
        # count (a repository is enabled unless it says enabled=0), and an enabled one left without any
        # source is reported by name.
        "left=''",
        "for f in $files; do",
        "  case $f in",
        "  *.repo) out=$(awk '/^\\[/{if(s!=\"\"&&en){if(u==\"\")print \"NOSOURCE:\" s; else print u} s=$0; u=\"\"; en=1} "
        "/^[[:space:]]*enabled[[:space:]]*=[[:space:]]*0/{en=0} /^[[:space:]]*(baseurl|mirrorlist|metalink)[[:space:]]*=/{u=u \" \" $0} "
        "END{if(s!=\"\"&&en){if(u==\"\")print \"NOSOURCE:\" s; else print u}}' \"$f\")",
        "    off=$(printf '%s\\n' \"$out\" | grep -o 'NOSOURCE:[^ ]*' | sed 's/^NOSOURCE://' | tr '\\n' ' ' || true)",
        # An enabled repository left without an internal source is switched off (and named): a package that
        # needed it then makes dnf stop with "no match", instead of a download from outside.
        "    if [ -n \"${off% }\" ]; then",
        "      awk -v sec=\"$off\" 'BEGIN{n=split(sec,a,\" \"); for(i=1;i<=n;i++) d[a[i]]=1} "
        "/^\\[/{c=$0; print; if(c in d) print \"enabled=0\"; next} (c in d) && /^[[:space:]]*enabled[[:space:]]*=/{next} "
        "{print}' \"$f\" > \"$f.ls-airgap\" && cat \"$f.ls-airgap\" > \"$f\" && rm -f \"$f.ls-airgap\"",
        "      echo \"LayerSmith Strict Air-Gap: disabled (no internal mirror): $off\"",
        "    fi",
        "    left=\"$left $(printf '%s\\n' \"$out\" | grep -oE '[a-z]+://[^/ ]+' || true)\" ;;",
        "  *) left=\"$left $(grep -hE '^[[:space:]]*deb(-src)?[[:space:]]|^[[:space:]]*URIs:|^[[:space:]]*https?://' \"$f\" "
        "| grep -oE '[a-z]+://[^/ ]+' || true)\" ;;",
        "  esac",
        "done",
        "left=$(printf '%s\\n' $left | sed -E 's|^[a-z]+://||; s|^[^@]*@||; s|:[0-9]+$||' | sort -u)",
        "for h in $left; do",
        "  case $h in",
        *[f"    {h}|*.{h}) ;;" for h in allowed if h],
        "    *) bad=\"$bad $h\" ;;",
        "  esac",
        "done",
        "if [ -n \"$bad\" ]; then",
        "  echo \"LayerSmith Strict Air-Gap: no internal mirror for:$bad\" >&2",
        "  echo 'Add it under Internal Package Repositories (e.g. debian=, ubuntu=, almalinux=, alpine=).' >&2",
        "  exit 1",
        "fi",
        "echo 'LayerSmith Strict Air-Gap: package repositories point at internal mirrors only'",
    ]
    return "\n".join(lines) + "\n"


def _helper_run(policy: Policy) -> str:
    """RUN line that writes the helper and runs it (no heredoc: Docker's classic builder has none)."""
    body = repo_helper(policy)
    printf_args = " ".join("'" + line.replace("'", "'\\''") + "'" for line in body.rstrip("\n").split("\n"))
    return (f"RUN printf '%s\\n' {printf_args} > {HELPER} \\\n"
            f"    && chmod 0755 {HELPER} && {HELPER}")


def _arg_lines(kinds: set[str], policy: Policy) -> list[str]:
    lines = []
    if "pypi" in kinds and policy.mirror_of("pypi"):
        index = policy.mirror_of("pypi")
        lines += [f'ARG PIP_INDEX_URL="{index}"', f'ARG UV_INDEX_URL="{index}"',
                  'ARG PIP_DISABLE_PIP_VERSION_CHECK="1"']
        if index.startswith("http://"):
            lines.append(f'ARG PIP_TRUSTED_HOST="{_hostname(index)}"')
    if "npm" in kinds and policy.mirror_of("npm"):
        lines += [f'ARG npm_config_registry="{policy.mirror_of("npm")}"', 'ARG npm_config_update_notifier="false"']
    if "hf" in kinds and policy.mirror_of("hf"):
        lines += [f'ARG HF_ENDPOINT="{policy.mirror_of("hf")}"', 'ARG HF_HUB_DISABLE_TELEMETRY="1"']
    return lines


def check_url(url: str, policy: Policy) -> str | None:
    """None when the URL is internal, else why not."""
    if "$" in url:
        return "is built from a variable at run time, so LayerSmith cannot check where it points"
    host = _hostname(url)
    if not host:
        return "has no host"
    if policy.is_internal_host(host, resolve=False):
        return None
    return f"points at {host}, which is not internal"


def prepare(text: str, policy: Policy, reference_for=None) -> Result:
    """Rewrite one Containerfile for Strict Air-Gap Mode. `reference_for(ref)` maps an image reference."""
    reference_for = reference_for or (lambda ref: ref)
    result = Result(text)
    instructions = _instructions(text)
    aliases: set[str] = set()
    global_args: dict[str, str] = {}
    stages: list[dict] = []
    variables: dict[str, str] = {}

    for ins in instructions:
        kw = ins.keyword
        if kw == "FROM":
            match = FROM_RE.match(ins.text)
            if not match:
                continue
            ref = match.group(3)
            rest = match.group(4)
            alias = re.search(r"\bAS\s+(\S+)", rest, re.I)
            resolved_ref = _substitute(ref, global_args)
            if resolved_ref.lower() == "scratch" or resolved_ref in aliases:
                new_ref = resolved_ref
            elif "$" in resolved_ref:
                result.errors.append(f"line {ins.line}: FROM {ref} is built from a build argument; LayerSmith "
                                     "cannot check it. Name the image directly.")
                new_ref = ref
            else:
                try:
                    new_ref = reference_for(resolved_ref)
                except Exception as exc:  # BuildError from the guarded backend: a message for the user
                    result.errors.append(f"line {ins.line}: FROM {resolved_ref}: {exc}")
                    new_ref = resolved_ref
            if new_ref != ref:
                ins.raw = (match.group(1) + match.group(2) + new_ref + rest).split("\n")
                if new_ref != resolved_ref:
                    result.notes.append(f"FROM {resolved_ref} -> {new_ref}")
            if alias:
                aliases.add(alias.group(1))
            variables = dict(global_args)
            stages.append({"from": ins, "kinds": set(), "first_os_run": None, "epel": []})
            continue
        if kw in ("ARG", "ENV"):
            # Defaults feed downloads ($URL in a RUN line): they get the internal mirror too.
            ins.raw = [URL_RE.sub(lambda m: policy.rewrite_url(m.group(0)), line) for line in ins.raw]
        if kw == "ARG":
            for name, value in re.findall(r"([A-Za-z_][A-Za-z0-9_]*)=(\"[^\"]*\"|'[^']*'|\S+)", ins.text):
                (variables if stages else global_args)[name] = value.strip("\"'")
            continue
        if kw == "ENV":
            for name, value in re.findall(r"([A-Za-z_][A-Za-z0-9_]*)=(\"[^\"]*\"|'[^']*'|\S+)", ins.text):
                variables[name] = _substitute(value.strip("\"'"), variables)
            continue
        if kw in ("COPY", "ADD", "RUN"):
            # Images named in --from=... are pulled like base images.
            if kw in ("COPY", "ADD"):
                def _copy_from(m):
                    ref = m.group(2)
                    if ref in aliases or ref.isdigit() or ("/" not in ref and ":" not in ref):
                        return m.group(0)
                    try:
                        new = reference_for(ref)
                    except Exception as exc:
                        result.errors.append(f"line {ins.line}: COPY --from={ref}: {exc}")
                        return m.group(0)
                    if new != ref:
                        result.notes.append(f"COPY --from={ref} -> {new}")
                    return m.group(1) + new
                ins.raw = [COPY_FROM_RE.sub(_copy_from, line) for line in ins.raw]
            if kw == "COPY":
                continue
            ins.raw = [URL_RE.sub(lambda m: policy.rewrite_url(m.group(0)), line) for line in ins.raw]
            body = "\n".join(line for line in ins.raw if not line.lstrip().startswith("#"))
            seen = _substitute(body, variables)
            for url in sorted(set(URL_RE.findall(seen))):
                reason = check_url(url, policy)
                if reason:
                    result.errors.append(f"line {ins.line}: {kw} downloads {url}: it {reason}")
            for host in sorted(set(GIT_SSH_RE.findall(seen))):
                if not policy.is_internal_host(host, resolve=False):
                    result.errors.append(f"line {ins.line}: git over SSH to {host}, which is not internal")
            if kw == "RUN":
                for manager, (kind, pattern) in PACKAGE_MANAGERS.items():
                    if pattern.search(seen):
                        if manager == "pip" and "--no-index" in seen:
                            continue
                        if stages:
                            stages[-1]["kinds"].add(kind)
                            if kind in ("deb", "rpm", "apk") and stages[-1]["first_os_run"] is None:
                                stages[-1]["first_os_run"] = ins
                        result.kinds.add(kind)
                for manager, pattern in UNSUPPORTED.items():
                    if pattern.search(seen):
                        result.errors.append(f"line {ins.line}: {manager} downloads dependencies and LayerSmith has no "
                                             f"internal mirror for it: vendor them into the build context or a base "
                                             "image from the internal registry")
                if re.search(r"\b(?:dnf|yum|microdnf)\s+install\b[^&;|]*\bepel-release\b", seen) and stages:
                    stages[-1]["epel"].append(ins)
                # One logical command line: continuation lines (package lists) are not commands.
                flat = re.sub(r"\\[ \t]*\n", " ", seen)
                for segment in re.split(r"&&|\|\||[;|\n]", flat):
                    words = segment.replace("\\", " ").split()
                    while words and (words[0] in ("RUN", "sudo", "env", "exec", "then", "do", "else") or "=" in words[0]
                                     or words[0].startswith("-")):
                        words.pop(0)
                    if words and words[0] in ("curl", "wget") and not URL_RE.search(segment):
                        result.errors.append(f"line {ins.line}: {words[0]} is called without a URL LayerSmith can "
                                             "read; write the internal URL out in full")
                        break

    # Package managers without a mirror.
    for kind in sorted(result.kinds):
        if kind in ("pypi", "npm", "hf") and not policy.mirror_of(kind):
            label = {"pypi": "pip/uv (PyPI)", "npm": "npm", "hf": "Hugging Face downloads"}[kind]
            name = {"pypi": "pypi", "npm": "npm", "hf": "huggingface"}[kind]
            result.errors.append(f"{label} is used but no internal mirror is configured "
                                 f"(Internal Package Repositories: {name}=<internal URL>)")
        if kind in ("deb", "rpm", "apk") and kind not in policy.mirror_kinds():
            examples = {"deb": "debian=, debian-security=, ubuntu=, ubuntu-security=",
                        "rpm": "almalinux=, rocky=, centos-stream=, fedora=, epel=", "apk": "alpine="}[kind]
            result.errors.append(f"{ {'deb': 'apt', 'rpm': 'dnf', 'apk': 'apk'}[kind]} installs packages but no internal "
                                 f"{kind} mirror is configured (Internal Package Repositories: {examples})")

    # Insert the mirrors into each stage.
    for stage in stages:
        args = _arg_lines(stage["kinds"], policy)
        if args:
            stage["from"].raw = stage["from"].raw + [f"{MARK}: internal package indexes (ARG: not kept in the image) ----",
                                                     *args]
        first = stage["first_os_run"]
        if first is not None:
            first.raw = [f"{MARK}: package repositories -> internal mirrors ----", *_helper_run(policy).split("\n"),
                         *first.raw]
        for ins in stage["epel"]:
            ins.raw = [re.sub(r"(\bepel-release\b)(\s*)", rf"\1 && {HELPER}\2", line, count=1) for line in ins.raw]
    result.text = "\n".join("\n".join(i.raw) for i in instructions)
    return result


def check_context(context: Path, policy: Policy, max_bytes: int = 20 * 1024 * 1024) -> Result:
    """Rewrite and check the files in a build context that package managers read URLs from."""
    result = Result("")
    for path in sorted(Path(context).rglob("*")):
        relative = path.relative_to(context).as_posix()
        if not path.is_file() or path.name == "Containerfile" or not CONTEXT_FILES.search(relative):
            continue
        if path.stat().st_size > max_bytes:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        rewritten = URL_RE.sub(lambda m: policy.rewrite_url(m.group(0)), text)
        if rewritten != text:
            path.write_text(rewritten, encoding="utf-8")
            result.notes.append(f"{relative}: URLs pointed at the internal mirrors")
        for number, line in enumerate(rewritten.split("\n"), 1):
            if line.lstrip().startswith("#"):
                continue
            for url in URL_RE.findall(line):
                reason = check_url(url, policy)
                if reason:
                    result.errors.append(f"{relative}:{number}: {url} {reason}")
    return result
