"""The LLM Inference Stack kit: everything an air-gapped GPU server needs, in parts under 1 GB.

Built from what LayerSmith already has:

  * the stack's vLLM image  - the build's own export, split by SplitService;
  * the companion images     - router, Envoy, Open WebUI (and Prometheus,
                               Grafana, the DCGM exporter when chosen): pulled
                               by digest through the build backend, tagged,
                               exported once into <image dir>/llm-stack and
                               split the same way (shared by every stack build);
  * the models               - downloaded and split by the Models page's
                               ModelService, with its install-<model>.sh;
  * the stack's files        - one small tar, generated on request;
  * setup.sh                 - checks, restores, loads, installs and starts.

Nothing on the GPU server needs LayerSmith, Python or a network.
"""

from __future__ import annotations

import io
import json
import shlex
import tarfile
import threading
from pathlib import Path

from layersmith import config
from layersmith.llmstack import catalog, render
from layersmith.models import utcnow
from layersmith.services import splitting

SUBDIR = "llm-stack"
FILES_TAR = "llmstack-files.tar"
SETUP = "setup.sh"


def archive_name(entry: dict) -> str:
    return f"{entry['image'].rsplit('/', 1)[-1]}-{entry['tag']}.tar"


class StackImages:
    """Pull, tag, export and split the companion images, one at a time, in the background."""

    def __init__(self, backend, settings=None):
        self.backend = backend
        self.settings = settings or config.settings()
        self._lock = threading.Lock()
        self._jobs: dict[str, dict] = {}
        self._queue: list[str] = []
        self._worker: threading.Thread | None = None

    @property
    def directory(self) -> Path:
        return Path(self.settings.image_dir) / SUBDIR

    def _record_path(self, image_id: str) -> Path:
        return self.directory / f"{archive_name(catalog.IMAGES[image_id])[:-4]}.json"

    def record(self, image_id: str) -> dict | None:
        """The stored description of an exported image, if it still matches the archive on disk."""
        path = self._record_path(image_id)
        try:
            data = json.loads(path.read_text())
            archive = self.directory / data["archive"]
            stat = archive.stat()
        except (OSError, ValueError, KeyError):
            return None
        entry = catalog.IMAGES[image_id]
        if (data.get("digest") != entry["digest"] or data.get("archive_size") != stat.st_size
                or data.get("archive_mtime_ns") != stat.st_mtime_ns):
            return None
        return {**data, "path": str(archive)}

    def status(self, ids: list[str]) -> list[dict]:
        rows = []
        with self._lock:
            jobs = {k: dict(v) for k, v in self._jobs.items()}
        for image_id in ids:
            entry = catalog.IMAGES[image_id]
            record = self.record(image_id)
            job = jobs.get(image_id) or {}
            state = "ready" if record else job.get("state", "none")
            rows.append({"id": image_id, "label": entry["label"], "reference": render.image_ref_of(entry),
                         "digest": entry["digest"], "state": state, "step": job.get("step"),
                         "error": job.get("error") if state == "failed" else None,
                         "archive": archive_name(entry), "compressed_gb": entry["compressed_gb"],
                         "size": record["archive_size"] if record else None,
                         "image_id": record["image_id"] if record else None})
        return rows

    def prepare(self, ids: list[str]) -> None:
        with self._lock:
            for image_id in ids:
                if image_id in self._queue or (self._jobs.get(image_id) or {}).get("state") == "running":
                    continue
                if self.record(image_id):
                    continue
                self._jobs[image_id] = {"state": "queued", "step": "waiting"}
                self._queue.append(image_id)
            if self._queue and (self._worker is None or not self._worker.is_alive()):
                self._worker = threading.Thread(target=self._loop, name="layersmith-llmstack-images", daemon=True)
                self._worker.start()

    def wait(self, timeout: float | None = None) -> None:
        """For tests: block until the queue is empty."""
        worker = self._worker
        if worker is not None:
            worker.join(timeout)

    def _loop(self) -> None:
        while True:
            with self._lock:
                if not self._queue:
                    return
                image_id = self._queue.pop(0)
                self._jobs[image_id] = {"state": "running", "step": "pulling"}
            try:
                self._prepare_one(image_id)
                with self._lock:
                    self._jobs.pop(image_id, None)
            except Exception as exc:  # reported through status()
                with self._lock:
                    self._jobs[image_id] = {"state": "failed", "step": None, "error": str(exc)[:1000]}

    def _step(self, image_id: str, step: str) -> None:
        with self._lock:
            if image_id in self._jobs:
                self._jobs[image_id]["step"] = step

    def _prepare_one(self, image_id: str) -> None:
        entry = catalog.IMAGES[image_id]
        log = lambda line: None  # noqa: E731 - pull/save output is not kept
        pinned = f"{entry['image']}@{entry['digest']}"
        reference = render.image_ref_of(entry)
        self.backend.resolve_base(pinned, "amd64", log)
        tag = getattr(self.backend, "tag", None)
        if tag is not None:
            # Saved under its tag: an archive made from a digest reference has no name to load under.
            tag(pinned, reference)
        else:
            reference = pinned
        info = self.backend.inspect(reference)
        self._step(image_id, "exporting")
        self.directory.mkdir(parents=True, exist_ok=True)
        archive = archive_name(entry)
        path = self.directory / archive
        self.backend.export(reference, path, log)
        path.chmod(0o644)
        self._step(image_id, "checksumming")
        manifest = splitting.SplitService.compute(path, archive, None, splitting.part_size(self.settings))
        manifest["image_ref"] = render.image_ref_of(entry)
        record = {**manifest, "id": image_id, "digest": entry["digest"], "image_id": info.image_id,
                  "prepared_at": utcnow().isoformat()}
        target = self._record_path(image_id)
        target.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")

    def read_part(self, record: dict, part: dict, start: int = 0, length: int | None = None):
        length = part["size"] - start if length is None else length
        return splitting.read_range(Path(record["path"]), part["offset"] + start, length)


def image_files(record: dict, base_url: str) -> list[dict]:
    """Parts, assemble script and checksums of one companion image."""
    manifest = {**record, "host_install": None}
    stem = splitting.stem(record["archive"])
    tar_sums, part_sums = splitting.checksum_file_names(record["archive"])
    files = [{"name": p["name"], "kind": "part", "size": p["size"], "sha256": p["sha256"],
              "url": f"{base_url}/{p['name']}", "_part": p, "_record": record} for p in record["parts"]]
    for name, text in ((f"assemble-{stem}.sh", splitting.assemble_script(manifest)),
                       (tar_sums, splitting.archive_checksum(manifest)),
                       (part_sums, splitting.parts_checksums(manifest))):
        files.append({"name": name, "kind": "script" if name.endswith(".sh") else "checksum",
                      "size": len(text.encode()), "url": f"{base_url}/{name}", "_text": text})
    return files


def files_tar(tree: dict[str, tuple[str, int]], name: str) -> bytes:
    """The stack directory as a deterministic tar (fixed owner and time), rooted at `name`/."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.PAX_FORMAT) as archive:
        dirs = sorted({str(Path(path).parent) for path in tree} - {"."})
        for directory in sorted({p for d in dirs for p in [*(str(x) for x in Path(d).parents if str(x) != "."), d]}):
            info = tarfile.TarInfo(f"{name}/{directory}")
            info.type, info.mode, info.mtime = tarfile.DIRTYPE, 0o755, 0
            archive.addfile(info)
        for path in sorted(tree):
            text, mode = tree[path]
            data = text.encode("utf-8")
            info = tarfile.TarInfo(f"{name}/{path}")
            info.size, info.mode, info.mtime = len(data), mode, 0
            archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def hf_metadata_lines(model, revision: str) -> list[str]:
    """name|revision|sha256 for every file of a router model: setup.sh writes the Hugging Face download
    metadata the router v0.4 checks before it accepts a pre-installed, pinned model offline."""
    return [f"{model.name}|{revision}|{f['name']}|{f['sha256']}" for f in model.files]


def setup_script(*, stack_name: str, runtime: str, vllm: dict | None, images: list[dict], models: list[dict],
                 router_models: list[dict], metadata: list[str], webui_port: int) -> str:
    """setup.sh for the GPU server. All names, sizes and IDs are written into it."""
    q = shlex.quote

    def array(values) -> str:
        return "\n".join(f"  {q(str(v))}" for v in values)

    image_rows = []
    if vllm:
        image_rows.append(f"assemble-image.sh|{vllm['archive']}|{vllm['reference']}|{vllm.get('image_id') or '-'}")
    image_rows += [f"assemble-{splitting.stem(i['archive'])}.sh|{i['archive']}|{i['reference']}|{i['image_id'] or '-'}"
                   for i in images]
    model_rows = [f"{m['name']}|{m['install']}|llm|{m['size']}" for m in models]
    model_rows += [f"{m['name']}|{m['install']}|router|{m['size']}" for m in router_models]
    text = SETUP_TEMPLATE
    for key, value in {
        "@@VERSION@@": config.VERSION, "@@NAME@@": q(stack_name), "@@RUNTIME@@": q(runtime),
        "@@WEBUI_PORT@@": str(int(webui_port)), "@@FILES_TAR@@": q(FILES_TAR),
        "@@IMAGES@@": array(image_rows), "@@MODELS@@": array(model_rows), "@@METADATA@@": array(metadata),
    }.items():
        text = text.replace(key, value)
    return text


SETUP_TEMPLATE = r"""#!/usr/bin/env bash
# setup.sh - LLM Inference Stack, generated by LayerSmith @@VERSION@@
#
# Run on the GPU server, in the folder with every file of the kit:
#
#   sudo bash setup.sh                       install into /opt/llmstack and start
#   sudo bash setup.sh --dir /srv/llmstack --models-dir /data/models
#   bash setup.sh --dir ~/llmstack           rootless Podman (as your own user)
#   bash setup.sh --no-start                 prepare only; start later with llmstack up
#   sudo bash setup.sh --no-firewall         do not load the air-gap firewall (it is loaded by default)
#
# In order, skipping what is already done (safe to run again, also for an update):
#   1. checks the host: container runtime, NVIDIA driver and CDI, free space
#   2. restores every image from its parts (sha256 per part and per archive) and loads it,
#      then checks it has the image ID LayerSmith recorded
#   3. installs every model from its parts (sha256 per part and per file)
#   4. unpacks the stack's files, keeps an existing .env, secrets and edited routing policy,
#      generates the secrets on first install
#   5. llmstack install (Quadlet units or Docker Compose), the air-gap firewall (containers reach the
#      internal networks only; networks from .env AIRGAP_*, proposed when empty), and llmstack up.
#      Afterwards: llmstack airgap-validate
#
# Nothing is downloaded: no network is needed or used.
# Exit codes: 0 ok, 1 usage or host problem, 2 a part is missing or corrupt, 3 load or install failed.

set -u -o pipefail

NAME=@@NAME@@
RUNTIME=@@RUNTIME@@
WEBUI_PORT=@@WEBUI_PORT@@
FILES_TAR=@@FILES_TAR@@
# assemble script | archive | image reference | expected image ID
IMAGES=(
@@IMAGES@@
)
# folder name | install script | llm or router | bytes
MODELS=(
@@MODELS@@
)
# router model folder | pinned revision | file | sha256
METADATA=(
@@METADATA@@
)

if [ "$(id -u)" = 0 ]; then dir=/opt/llmstack; else dir=$HOME/llmstack; fi
models_dir="" start=1 remove_parts=0 firewall=1
kit=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
while [ $# -gt 0 ]; do
  case "$1" in
    --dir) dir=$2; shift ;;
    --models-dir) models_dir=$2; shift ;;
    --runtime) RUNTIME=$2; shift ;;
    --no-start) start=0 ;;
    --firewall) firewall=1 ;;
    --no-firewall) firewall=0 ;;
    --remove-parts) remove_parts=1 ;;
    -h|--help) sed -n '2,/^$/s/^# \{0,1\}//p' "${BASH_SOURCE[0]}"; exit 0 ;;
    *) echo "Unknown option: $1 (try --help)" >&2; exit 1 ;;
  esac
  shift
done
models_dir=${models_dir:-$dir/models}
case "$RUNTIME" in podman|docker) ;; *) echo "--runtime is podman or docker" >&2; exit 1 ;; esac
cd "$kit" || exit 1

step() { echo; echo "==> $*"; }
fail() { echo "ERROR: $*" >&2; exit "${2:-1}"; }

# ------------------------------------------------------------------ 1. host
step "Checking the host"
command -v "$RUNTIME" >/dev/null 2>&1 || fail "$RUNTIME is not installed (choose another with --runtime)"
if [ "$RUNTIME" = podman ]; then
  version=$(podman version --format '{{.Client.Version}}' 2>/dev/null)
  [ "${version%%.*}" -ge 5 ] 2>/dev/null || fail "Podman ${version:-?} found; the stack's Quadlet units need Podman 5 or newer"
  echo "Podman $version"
else
  docker compose version >/dev/null 2>&1 || fail "the Docker Compose plugin is missing"
  docker info 2>/dev/null | grep -qi 'nvidia' || echo "WARNING: Docker does not list the nvidia runtime; install the NVIDIA Container Toolkit (nvidia-ctk runtime configure --runtime=docker)"
fi
if command -v nvidia-smi >/dev/null 2>&1; then
  nvidia-smi --query-gpu=index,name,memory.total,driver_version --format=csv,noheader | sed 's/^/  GPU /'
else
  echo "WARNING: nvidia-smi not found: the NVIDIA driver is needed to run the models"
fi
if [ "$RUNTIME" = podman ]; then
  if ! nvidia-ctk cdi list 2>/dev/null | grep -q 'nvidia.com/gpu='; then
    if [ "$(id -u)" = 0 ] && command -v nvidia-ctk >/dev/null 2>&1; then
      echo "Generating the NVIDIA CDI specification (/etc/cdi/nvidia.yaml)"
      nvidia-ctk cdi generate --output=/etc/cdi/nvidia.yaml >/dev/null || fail "nvidia-ctk cdi generate failed"
    else
      echo "WARNING: no NVIDIA CDI devices. As root: nvidia-ctk cdi generate --output=/etc/cdi/nvidia.yaml"
    fi
  fi
fi
need=0
for row in "${MODELS[@]}"; do IFS='|' read -r _ _ _ bytes <<<"$row"; need=$((need + bytes)); done
mkdir -p "$models_dir" 2>/dev/null || fail "cannot create $models_dir (run as root, or use --dir/--models-dir)"
free=$(( $(df -Pk "$models_dir" | awk 'NR==2 {print $4}') * 1024 ))
[ "$free" -gt "$need" ] || fail "$models_dir has $((free / 1000000000)) GB free; the models need $((need / 1000000000)) GB"

# ---------------------------------------------------------------- 2. images
step "Restoring and loading images"
for row in "${IMAGES[@]}"; do
  IFS='|' read -r script archive ref expected <<<"$row"
  have=$($RUNTIME image inspect --format '{{.Id}}' "$ref" 2>/dev/null)
  if [ -n "$have" ] && { [ "$expected" = - ] || [ "${have#sha256:}" = "${expected#sha256:}" ]; }; then
    echo "  $ref is already loaded"; continue
  fi
  [ -f "$script" ] || fail "$script is missing from the kit" 2
  args=(--load); [ "$remove_parts" = 1 ] && args+=(--remove-parts)
  if [ "$RUNTIME" = docker ] && command -v podman >/dev/null 2>&1; then
    bash "$script" || fail "$archive could not be restored" 2
    docker load -i "$archive" || fail "docker load $archive failed" 3
  else
    bash "$script" "${args[@]}" || fail "$archive could not be restored or loaded" 3
  fi
  have=$($RUNTIME image inspect --format '{{.Id}}' "$ref" 2>/dev/null)
  [ -n "$have" ] || fail "$ref is not there after loading $archive" 3
  if [ "$expected" != - ] && [ "${have#sha256:}" != "${expected#sha256:}" ]; then
    fail "$ref has image ID $have, LayerSmith recorded $expected" 3
  fi
  rm -f "$archive"
  echo "  $ref loaded and verified"
done

# ---------------------------------------------------------------- 3. models
step "Installing models into $models_dir"
for row in "${MODELS[@]}"; do
  IFS='|' read -r folder script kind _ <<<"$row"
  target=$models_dir; [ "$kind" = router ] && target=$models_dir/router
  mkdir -p "$target"
  args=(--dir "$target"); [ "$remove_parts" = 1 ] && args+=(--remove-parts)
  bash "$script" "${args[@]}" || fail "model $folder could not be installed" 3
done
# The router (v0.4) accepts a pinned model offline only with Hugging Face download metadata next to it.
for row in "${METADATA[@]}"; do
  IFS='|' read -r folder revision file sum <<<"$row"
  meta=$models_dir/router/$folder/.cache/huggingface/download/$file.metadata
  mkdir -p "$(dirname "$meta")"
  printf '%s\n%s\n%s\n' "$revision" "$sum" "$(date +%s).0" > "$meta"
done

# ----------------------------------------------------------------- 4. files
step "Stack files in $dir"
mkdir -p "$dir" || fail "cannot create $dir"
staging=$(mktemp -d "$dir/.setup.XXXXXX") || fail "cannot write to $dir"
trap 'rm -rf "$staging"' EXIT
tar -xf "$FILES_TAR" -C "$staging" || fail "$FILES_TAR is damaged" 2
src=$staging/llmstack
if [ -f "$dir/routing-policy.yaml" ] && ! cmp -s "$dir/routing-policy.yaml" "$src/routing-policy.yaml"; then
  cp "$src/routing-policy.yaml" "$dir/routing-policy.yaml.new"
  rm "$src/routing-policy.yaml"
  echo "  kept your routing-policy.yaml; LayerSmith's is routing-policy.yaml.new"
fi
cp -a "$src/." "$dir/"
cd "$dir" || exit 1
if [ ! -f .env ]; then
  sed -e "s|^LLMSTACK_DIR=.*|LLMSTACK_DIR=$dir|" -e "s|^LLMSTACK_MODELS_DIR=.*|LLMSTACK_MODELS_DIR=$models_dir|" \
      -e "s|^LLMSTACK_CACHE_DIR=.*|LLMSTACK_CACHE_DIR=$dir/cache|" -e "s|^LLMSTACK_RUNTIME=.*|LLMSTACK_RUNTIME=$RUNTIME|" \
      .env.example > .env
  echo "  .env written"
fi
( umask 077; mkdir -p secrets
  random() { head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n'; }
  [ -f secrets/webui.env ] || printf 'WEBUI_SECRET_KEY=%s\nWEBUI_ADMIN_EMAIL=admin@llmstack.local\nWEBUI_ADMIN_PASSWORD=%s\n' \
    "$(random)" "$(random | cut -c1-20)" > secrets/webui.env
  [ -f secrets/grafana.env ] || printf 'GF_SECURITY_ADMIN_PASSWORD=%s\n' "$(random | cut -c1-24)" > secrets/grafana.env
  [ -f secrets/router.env ] || printf 'VSR_MGMT_TOKEN=%s\n' "$(random)" > secrets/router.env )
chmod 0755 bin/llmstack
[ -f bin/airgap-validate ] && chmod 0755 bin/airgap-validate
ln -sf "$dir/bin/llmstack" /usr/local/bin/llmstack 2>/dev/null || true

# ------------------------------------------------------------------ 5. start
step "Installing the stack ($RUNTIME)"
bin/llmstack install || fail "llmstack install failed" 3
bin/llmstack verify || fail "something is missing; see above" 3
if [ "$firewall" = 1 ] && [ -f firewall/airgap.nft.in ]; then
  step "Air-gap firewall: internal networks allowed, internet denied"
  if [ "$(id -u)" = 0 ]; then
    command -v nft >/dev/null 2>&1 || fail "nft is not installed: install nftables, or run setup.sh --no-firewall" 1
    bin/llmstack firewall apply || fail "the firewall was not loaded, so nothing was started (setup.sh --no-firewall skips it)" 3
  else
    echo "WARNING: rootless install: the firewall needs root. Load it with: sudo $dir/bin/llmstack firewall apply"
  fi
elif [ -f firewall/airgap.nft.in ]; then
  echo "NOTE: --no-firewall: the containers' traffic is not restricted. Load it later: sudo llmstack firewall apply"
fi
if [ "$start" = 1 ]; then
  step "Starting"
  bin/llmstack up
else
  echo; echo "Prepared. Start with: $dir/bin/llmstack up"
fi
echo
echo "Open WebUI: http://$(hostname -f 2>/dev/null || hostname):$WEBUI_PORT  - admin login in $dir/secrets/webui.env (change the password after the first login)."
echo "Grafana password (if installed): $dir/secrets/grafana.env"
[ -f bin/airgap-validate ] && echo "Air-Gap Validation: sudo llmstack airgap-validate   (report in $dir/airgap/reports/)"
[ -f "$kit/INSTALL.md" ] && cp -f "$kit/INSTALL.md" "$dir/INSTALL.md" 2>/dev/null
echo "Guide: $dir/INSTALL.md"
"""


INSTALL = "INSTALL.md"


def install_guide(*, stack_name: str, runtime: str, webui_port: int, models: list[str], total_gb: float) -> str:
    """INSTALL.md: the short guide that travels next to setup.sh into the air-gapped network."""
    runtime_line = ("Podman 5 or newer (rootful: run setup.sh with sudo)" if runtime == "podman"
                    else "Docker with the Compose plugin")
    model_list = ", ".join(models) if models else "none"
    return f"""# Installing the LLM stack `{stack_name}` on an air-gapped server

Everything needed is in this folder: no internet is needed or used.
Models: {model_list}. Size of the kit: about {total_gb:.0f} GB.

## 1. Before you start

On the GPU server you need:

- {runtime_line}
- the NVIDIA driver and the NVIDIA Container Toolkit
- `nftables` (the `nft` command), for the firewall
- free disk space: about twice the size of this folder

## 2. Copy and install

Copy this whole folder to the server (USB disk, scp from the transfer host, ...), then:

```bash
cd <this folder>
sudo bash setup.sh
```

That is all. setup.sh checks every file, loads the images, installs the models into `/opt/llmstack`,
loads the firewall and starts the stack. It is safe to run again (also for an update).

## 3. Check the firewall settings it chose

The stack may talk to your internal network but **never to the internet**. During setup you are shown
which networks count as internal. If nothing was set, setup.sh proposes them (the private ranges
10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, fd00::/8, this server's own subnets, and its DNS servers)
and writes them to `/opt/llmstack/.env`:

```
AIRGAP_INTERNAL_CIDRS=...   internal networks the stack may reach
AIRGAP_CLIENT_CIDRS=        who may open the web UI (empty: every internal network)
AIRGAP_DNS_SERVERS=...      your internal DNS servers
```

If your internal network uses other addresses, edit those lines and run `sudo llmstack firewall apply`.

## 4. Open the web UI

From any internal machine, open `http://<server>:{webui_port}` in a browser.

Log in with the admin account in `/opt/llmstack/secrets/webui.env` and change its password.

## 5. Check that nothing gets out (optional, recommended)

```bash
sudo llmstack airgap-validate
```

It tests the internal access, tries the internet from every container (must fail) and then watches the
traffic for 10 minutes. The result is in `/opt/llmstack/airgap/reports/`. PASS means everything was tested
and nothing got out; INCOMPLETE means a test could not run. To test the web UI from a workstation
as well, see `/opt/llmstack/README.md`.

## If something is wrong

| Problem | What to do |
|---|---|
| A model does not start | `llmstack status`, then `llmstack logs vllm-<model>` |
| The web UI is not reachable from a workstation | add its network to `AIRGAP_CLIENT_CIDRS` in `.env`, then `sudo llmstack firewall apply` |
| An internal service is blocked | add its network to `AIRGAP_INTERNAL_CIDRS`, then `sudo llmstack firewall apply` |
| `nft` is not installed | install `nftables`, or run `sudo bash setup.sh --no-firewall` (no network restriction) |
| Remove the firewall | `sudo llmstack firewall remove` |

More: `llmstack help` and `/opt/llmstack/README.md`.
"""
