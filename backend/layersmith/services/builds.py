"""Build orchestration: context preparation, queue, live logs, export, air-gap.

One worker thread runs builds one at a time; podman itself is the expensive
part and parallel builds on one host mostly fight over IO. Each build writes
its log to a file and to any live subscribers, so the browser sees output as
it happens and a reload still shows everything from the start.

A build record is immutable once it finishes: the Containerfile, resolved
packages, base digest and file checksums are stored on the row, not looked up
again from the project.
"""

import hashlib
import json
import queue
import shutil
import tarfile
import threading
from datetime import timezone
from pathlib import Path

from layersmith import config
from layersmith.backends.base import BuildError
from layersmith.airgap import buildprep as airgap_buildprep
from layersmith.airgap import policy as airgap_policy
from layersmith.core import containerfile as cf
from layersmith.core.spec import export_filename, image_ref
from sqlalchemy import select

from layersmith.models import ACTIVE_STATES, Build, Project, utcnow

MAX_LOG_BYTES = 32 * 1024 * 1024

INSTALL_TEXT = """LayerSmith air-gap bundle
=========================

  {image_ref}

Verify, then load the image on the offline host:

  sha256sum -c SHA256SUMS
  {load_command}

The archive is a {archive_format}; both podman and docker can load it, so the
offline host does not have to run the same runtime that built it.

The bundle also contains:

  metadata/manifest.json   what was built, from which base digest
  source/Containerfile     the exact file this image was built from
{extra}
No network access is required to load this image.
"""


#: Mode for the artifacts LayerSmith produces: image archives and bundles.
#: They are already served over HTTP without authentication, so the data
#: directory is the access boundary, not the file mode - and a scanner
#: running with every capability dropped cannot read a file it does not own
#: unless the mode says it may. Without this, scanning silently fails on any
#: host where the process umask is 077.
ARTIFACT_MODE = 0o644


def readable_artifact(path: Path) -> Path:
    """Give an artifact the mode everything downstream expects."""
    try:
        path.chmod(ARTIFACT_MODE)
    except OSError:
        pass  # a read-only or unusual filesystem must not fail the build
    return path


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def training_recipe(spec: dict | None) -> dict | None:
    """The resolved recipe of a training build, or None for any other build."""
    if not (spec or {}).get("training"):
        return None
    from layersmith.training import recipes

    return recipes.resolve(spec["training"], spec.get("architecture"))


def aiml_recipe(spec: dict | None) -> dict | None:
    """The resolved recipe of an AI/ML/GPU build, or None for any other build."""
    if not (spec or {}).get("aiml"):
        return None
    from layersmith.aiml import recipes

    return recipes.resolve(spec["aiml"])


def openshift_recipe(spec: dict | None) -> dict | None:
    """The resolved recipe of an OpenShift Admin Toolkit build, or None for any other build."""
    if not (spec or {}).get("openshift"):
        return None
    from layersmith.openshift import recipes

    return recipes.resolve(spec["openshift"])


def opencode_recipe(spec: dict | None) -> dict | None:
    """The resolved recipe of an opencode Shared Terminal build, or None for any other build."""
    if not (spec or {}).get("opencode"):
        return None
    from layersmith.opencode import recipes

    return recipes.resolve(spec["opencode"])


def gpu_benchmark_storage(recipe: dict | None = None) -> dict:
    """Free space where images are exported, against what a GPU benchmark (or AI/ML) build needs.

    The image itself (layers in the runtime's store) and its uncompressed
    export both need room, plus temporary space while the layers are written,
    so the requirement is about 2.5x the image size.
    """
    import os

    settings = config.settings()
    if recipe is None:
        from layersmith.gpu_benchmark import catalog

        recipe = catalog.resolve()
    estimate = recipe["estimated_size_gb"]
    required = float(os.environ.get("LAYERSMITH_GPU_MIN_FREE_GB") or round(estimate * 2.5, 1))
    try:
        free = shutil.disk_usage(settings.image_dir).free
    except OSError:
        free = None
    return {"estimated_image_gb": estimate, "required_free_gb": required,
            "free_gb": round(free / 1e9, 1) if free is not None else None,
            "path": str(settings.image_dir),
            "enough": None if free is None else free / 1e9 >= required}


def gpu_benchmark_recipe(spec: dict | None) -> dict | None:
    if not (spec or {}).get("gpu_benchmark"):
        return None
    from layersmith.gpu_benchmark import catalog

    return catalog.resolve(spec["gpu_benchmark"])


def manifest_for(project: Project, build: Build, export_sha: str | None = None) -> dict:
    recipe = training_recipe(build.spec)
    gpu_recipe = gpu_benchmark_recipe(build.spec)
    ai_recipe = aiml_recipe(build.spec)
    os_recipe = openshift_recipe(build.spec)
    oc_recipe = opencode_recipe(build.spec)
    training = None
    if recipe:
        training = {"profile": recipe["profile"], "profile_version": recipe["profile_version"],
                    "stack": recipe["stack"], "addons": recipe["addons"], "target": recipe["target"],
                    "python": recipe["python"], "torch": recipe["versions"].get("torch"), "cuda": recipe["cuda"],
                    "lock_digest": recipe["lock_digest"], "base_tag": recipe["base"]["display"],
                    "pinned_base_digest": recipe["base"]["digest"],
                    "checks": {k: v.get("status") for k, v in ((build.checks or {}).get("results") or {}).items()}}
    return {
        "project": project.name,
        "repository": project.repository,
        "version": build.version,
        "build": build.number,
        "image": build.image_ref,
        "mode": build.mode,
        "base_image": build.base_image,
        "base_digest": build.base_digest,
        "architecture": build.architecture,
        "packages": build.packages or [],
        "files": build.files or [],
        "image_id": build.image_id,
        "image_digest": build.image_digest,
        "image_size": build.image_size,
        "created": build.finished_at.astimezone(timezone.utc).isoformat() if build.finished_at else None,
        "export_sha256": export_sha,
        "layersmith_version": config.VERSION,
        "layersmith_revision": config.REVISION,
        **({"training": training} if training else {}),
        **({"gpu_benchmark": {"cuda_version": gpu_recipe["cuda_version"],
                               "python_version": gpu_recipe["python_full_version"],
                               "tools": gpu_recipe["tools"], "torch": gpu_recipe["torch"],
                               "vllm": gpu_recipe["vllm"], "nccl_tests": gpu_recipe["nccl_tests"]}}
           if gpu_recipe else {}),
        **({"aiml": {"template": ai_recipe["template"], "template_version": ai_recipe["template_version"],
                     "version": ai_recipe["version"], "mode": ai_recipe["mode"], "cuda": ai_recipe["cuda"],
                     "framework_version": ai_recipe["framework_version"], "requested": ai_recipe["install"],
                     "verified_base": ai_recipe["base"]["verified"],
                     "basic_test": (((build.checks or {}).get("results") or {}).get("basic") or {}).get("status"),
                     **({"llm_stack": {**_stack_summary(ai_recipe["stack"]),
                                       "self_test": (((build.checks or {}).get("results") or {}).get("stack")
                                                     or {}).get("status")}}
                        if ai_recipe.get("stack") else {})}}
           if ai_recipe else {}),
        **({"openshift": {**_openshift_summary(os_recipe),
                          "checks": {k: v.get("status") for k, v in ((build.checks or {}).get("results") or {}).items()},
                          "tools_installed": {t.get("binary"): t.get("version") for t in
                                              ((((build.checks or {}).get("results") or {}).get("user") or {})
                                               .get("info") or {}).get("tools") or []}}}
           if os_recipe else {}),
        **({"opencode": {**_opencode_summary(oc_recipe),
                         "checks": {k: v.get("status") for k, v in ((build.checks or {}).get("results") or {}).items()},
                         "tools_installed": {t.get("binary"): t.get("version") for t in
                                             ((((build.checks or {}).get("results") or {}).get("user") or {})
                                              .get("info") or {}).get("tools") or []}}}
           if oc_recipe else {}),
    }


def _stack_summary(recipe: dict) -> dict:
    from layersmith.llmstack import recipes

    return recipes.summary(recipe)


def _openshift_summary(recipe: dict) -> dict:
    from layersmith.openshift import recipes

    return recipes.summary(recipe)


def _opencode_summary(recipe: dict) -> dict:
    from layersmith.opencode import recipes

    return recipes.summary(recipe)


def extra_export_paths(build: Build) -> list[str]:
    """Archives an AI/ML build made on request, besides its main export."""
    return [entry["path"] for entry in ((build.aiml or {}).get("exports") or {}).values()
            if isinstance(entry, dict) and entry.get("path")]


class LogBus:
    """Fan-out of build log lines to live subscribers."""

    def __init__(self):
        self._subscribers: dict[str, list[queue.Queue]] = {}
        self._lock = threading.Lock()

    def subscribe(self, build_id: str) -> queue.Queue:
        channel: queue.Queue = queue.Queue(maxsize=10000)
        with self._lock:
            self._subscribers.setdefault(build_id, []).append(channel)
        return channel

    def unsubscribe(self, build_id: str, channel: queue.Queue) -> None:
        with self._lock:
            channels = self._subscribers.get(build_id, [])
            if channel in channels:
                channels.remove(channel)
            if not channels:
                self._subscribers.pop(build_id, None)

    def publish(self, build_id: str, message: dict) -> None:
        with self._lock:
            channels = list(self._subscribers.get(build_id, []))
        for channel in channels:
            try:
                channel.put_nowait(message)
            except queue.Full:
                pass  # a stalled reader must never slow the build down


class BuildService:
    def __init__(self, session_factory, backend, settings=None, log_bus: LogBus | None = None):
        self.session_factory = session_factory
        self.backend = backend
        self.settings = settings or config.settings()
        self.logs = log_bus or LogBus()
        self._queue: queue.Queue[str] = queue.Queue()
        self._worker: threading.Thread | None = None
        #: Called with a build id once an image is ready. The application
        #: wires scanning in here; the build pipeline knows nothing about it.
        self.on_built = None
        #: Called with (build, directory) while bundling, to add whatever
        #: security artifacts exist. Same arrangement: no scanner knowledge
        #: here, and a bundle is still produced when nothing is wired in.
        self.security_artifacts = None

    # ------------------------------------------------------------- queue

    def start(self) -> None:
        if self._worker is None or not self._worker.is_alive():
            self._worker = threading.Thread(target=self._loop, name="layersmith-builder", daemon=True)
            self._worker.start()

    def enqueue(self, build_id: str) -> None:
        self._queue.put(build_id)
        self.start()

    def _loop(self) -> None:
        while True:
            build_id = self._queue.get()
            try:
                self.run(build_id)
            except Exception as exc:  # a crash here must not kill the worker
                self._fail(build_id, f"Build worker error: {exc}")
            finally:
                self._queue.task_done()

    # ------------------------------------------------------------ helpers

    def log_path(self, build_id: str) -> Path:
        return Path(self.settings.log_dir) / f"{build_id}.log"

    def context_dir(self, build_id: str) -> Path:
        return Path(self.settings.build_dir) / build_id

    def _emit(self, build_id: str, line: str) -> None:
        # A build that prints endlessly must not fill the log volume. Past the
        # cap the log stops growing on disk; live subscribers still see the
        # output, and the failure reason is usually in the last lines anyway.
        path = self.log_path(build_id)
        try:
            truncated = path.stat().st_size > MAX_LOG_BYTES
        except FileNotFoundError:
            truncated = False
        if not truncated:
            with open(path, "a", encoding="utf-8") as handle:
                handle.write(line + "\n")
                handle.flush()  # stat() below must see this write, not the buffer
                if path.stat().st_size > MAX_LOG_BYTES:
                    handle.write(f"[log truncated at {MAX_LOG_BYTES // (1024 * 1024)} MiB]\n")
        self.logs.publish(build_id, {"type": "log", "line": line})

    def _set_status(self, build_id: str, status: str, **fields) -> None:
        with self.session_factory() as session:
            build = session.get(Build, build_id)
            if build is None:
                return
            build.status = status
            for key, value in fields.items():
                setattr(build, key, value)
            session.commit()
        self.logs.publish(build_id, {"type": "status", "status": status})

    def _fail(self, build_id: str, message: str) -> None:
        self._emit(build_id, f"ERROR: {message}")
        self._set_status(build_id, "failed", error=message[:4000], finished_at=utcnow())
        self.logs.publish(build_id, {"type": "done", "status": "failed"})

    # ------------------------------------------------------- context prep

    def prepare_context(self, build: Build) -> Path:
        """Write the Containerfile, scripts and blobs a build needs."""
        context = self.context_dir(build.id)
        if context.exists():
            shutil.rmtree(context)
        (context / "files").mkdir(parents=True, exist_ok=True)
        (context / "tools").mkdir(parents=True, exist_ok=True)
        (context / "scripts").mkdir(parents=True, exist_ok=True)
        (context / "Containerfile").write_text(build.containerfile, encoding="utf-8")
        total = 0

        for path, kind, source in cf.context_plan(build.spec or {}):
            target = context / path
            if kind == "script":
                target.write_text(cf.script_body((build.spec.get("scripts") or {}).get(source, "")), encoding="utf-8")
                target.chmod(0o755)
            else:
                blob = Path(self.settings.upload_dir) / source
                # is_symlink before is_file: a symlink pointing at a host file
                # would otherwise be copied into the build context. The
                # checksum check below would catch it too, but refusing the
                # link outright is the boundary we actually mean.
                if blob.is_symlink():
                    raise BuildError(f"Uploaded file {source[:12]}… is a link, which is not accepted")
                if not blob.is_file():
                    raise BuildError(f"Uploaded file {source[:12]}… is missing from storage")
                if sha256_file(blob) != source:
                    raise BuildError(f"Uploaded file {source[:12]}… failed its checksum check")
                total += blob.stat().st_size
                if total > self.settings.max_context_bytes:
                    raise BuildError(
                        f"Build context is larger than "
                        f"{self.settings.max_context_bytes // (1024 * 1024)} MiB"
                    )
                shutil.copy2(blob, target, follow_symlinks=False)

        recipe = training_recipe(build.spec)
        if recipe:
            from layersmith.training import docs, render

            render.write_context(context, recipe, docs.markdown(recipe, build.image_ref or "IMAGE"))
        gpu_recipe = gpu_benchmark_recipe(build.spec)
        if gpu_recipe:
            from layersmith.gpu_benchmark import render

            render.write_context(context, gpu_recipe, build.image_ref or "IMAGE")
        ai_recipe = aiml_recipe(build.spec)
        if ai_recipe and ai_recipe["mode"] == "custom":
            from layersmith.aiml import render as aiml_render

            aiml_render.write_context(context, ai_recipe)
        os_recipe = openshift_recipe(build.spec)
        if os_recipe:
            from layersmith.openshift import docs, render as os_render

            os_render.write_context(context, os_recipe, docs.markdown(os_recipe, build.image_ref or "IMAGE"))
        oc_recipe = opencode_recipe(build.spec)
        if oc_recipe:
            from layersmith.opencode import docs as oc_docs, render as oc_render

            image = build.image_ref or "IMAGE"
            archive = export_filename(image.rsplit(":", 1)[0], build.version)
            oc_render.write_context(context, oc_recipe, oc_docs.markdown(oc_recipe, image, archive), image, archive)
        return context

    # --------------------------------------------------------------- run

    def run(self, build_id: str) -> None:
        with self.session_factory() as session:
            build = session.get(Build, build_id)
            if build is None or build.status not in ("queued",):
                return
            project = session.get(Project, build.project_id)
            if project is None:
                self._fail(build_id, "The project this build belongs to no longer exists")
                return
            build.started_at = utcnow()
            build.status = "preparing"
            session.commit()
            project_snapshot = {"name": project.name, "repository": project.repository}

        self.log_path(build_id).parent.mkdir(parents=True, exist_ok=True)
        self._emit(build_id, f"LayerSmith {config.VERSION} - build #{build.number} "
                             f"{project_snapshot['name']} {build.version}")
        try:
            with self.session_factory() as session:
                build = session.get(Build, build_id)

                gpu_recipe = gpu_benchmark_recipe(build.spec)
                if gpu_recipe:
                    space = gpu_benchmark_storage(gpu_recipe)
                    self._emit(build_id, f"GPU benchmark image: about {space['estimated_image_gb']} GB; "
                                         f"{space['free_gb']} GB free at {space['path']}, "
                                         f"{space['required_free_gb']} GB needed")
                    if space["enough"] is False:
                        raise BuildError(
                            f"Not enough disk space for the GPU benchmark image: {space['free_gb']} GB free at "
                            f"{space['path']}, about {space['required_free_gb']} GB needed (image layers plus the "
                            "exported archive). Free space or move LAYERSMITH_DATA_DIR to a larger volume; "
                            "LAYERSMITH_GPU_MIN_FREE_GB overrides the check.")
                ai_recipe = aiml_recipe(build.spec)
                if ai_recipe:
                    self._aiml_preflight(build_id, ai_recipe)

                self._set_status(build_id, "pulling")
                digest = self.backend.resolve_base(build.base_image, build.architecture,
                                                   lambda line: self._emit(build_id, line))
                build.base_digest = digest
                if build.mode == "gui":
                    text, packages, warnings = cf.generate(project_snapshot, build.spec, base_digest=digest,
                                                           image_ref=build.image_ref)
                    build.containerfile, build.packages = text, packages
                    for warning in warnings:
                        self._emit(build_id, f"WARNING: {warning}")
                policy = airgap_policy.current()
                if policy.strict:
                    self._airgap_prepare(build_id, build, policy)
                session.commit()

                reference = build.image_ref
                context = self.prepare_context(build)
                if policy.strict:
                    checked = airgap_buildprep.check_context(context, policy)
                    for note in checked.notes:
                        self._emit(build_id, f"Strict Air-Gap: {note}")
                    if checked.errors:
                        raise BuildError(str(airgap_buildprep.AirgapBuildError(checked.errors)))
                self._set_status(build_id, "building")
                info = self.backend.build(context, reference, build.architecture,
                                          lambda line: self._emit(build_id, line))

                if training_recipe(build.spec):
                    build.checks = self.run_checks(build_id, reference)
                if ai_recipe:
                    build.checks = self.run_aiml_checks(build_id, reference, ai_recipe)
                if openshift_recipe(build.spec):
                    build.checks = self.run_openshift_checks(build_id, reference)
                if opencode_recipe(build.spec):
                    from layersmith.opencode import render as oc_render

                    build.checks = self.run_openshift_checks(build_id, reference, oc_render.check_runs())

                self._set_status(build_id, "exporting")
                export = Path(self.settings.image_dir) / export_filename(project_snapshot["repository"],
                                                                         build.version)
                size = self.backend.export(reference, export, lambda line: self._emit(build_id, line))
                readable_artifact(export)
                checksum = sha256_file(export)

                build.image_id, build.image_digest, build.image_size = info.image_id, info.digest, info.size
                build.export_path, build.export_size, build.export_sha256 = str(export), size, checksum
                build.status, build.finished_at = "ready", utcnow()
                build.log = self.log_path(build_id).read_text(encoding="utf-8")[-500000:]
                session.commit()

            self._emit(build_id, f"Image ready: {reference} ({size / 1e6:.1f} MB archive, sha256:{checksum[:12]}…)")
            self.logs.publish(build_id, {"type": "done", "status": "ready"})
            if self.on_built is not None:
                try:
                    self.on_built(build_id)
                except Exception as exc:  # a post-build step never fails a build
                    self._emit(build_id, f"NOTE: post-build step did not run: {exc}")
        except BuildError as exc:
            self._fail(build_id, str(exc))
        except Exception as exc:
            self._fail(build_id, f"Unexpected error: {exc}")
        finally:
            # A failed build left its context behind before this; contexts hold
            # uploaded files and can be large.
            if not self.settings.keep_build_contexts:
                shutil.rmtree(self.context_dir(build_id), ignore_errors=True)

    def _airgap_prepare(self, build_id: str, build: Build, policy) -> None:
        """Strict Air-Gap Mode: internal mirrors in, everything external out - or no build at all."""
        errors, _ = policy.problems()
        if errors:
            raise BuildError("Strict Air-Gap Mode is on but not usable: " + " ".join(errors))
        reference_for = getattr(self.backend, "reference_for", None) or (lambda ref: ref)
        prepared = airgap_buildprep.prepare(build.containerfile or "", policy, reference_for)
        for note in prepared.notes:
            self._emit(build_id, f"Strict Air-Gap: {note}")
        if prepared.errors:
            raise BuildError(str(airgap_buildprep.AirgapBuildError(prepared.errors)))
        if prepared.text != build.containerfile:
            self._emit(build_id, "Strict Air-Gap: the Containerfile now uses internal mirrors only "
                                 "(source/Containerfile is the exact file built)")
        build.containerfile = prepared.text

    # ------------------------------------------------------------ removal

    def recover_interrupted(self) -> int:
        """Fail builds a stop or restart left active; nothing will ever finish them.

        Called once at startup, before the worker exists, so every active row
        is an orphan. Without this a build interrupted by an upgrade showed
        "building" forever and could never be deleted.
        """
        with self.session_factory() as session:
            stale = session.scalars(select(Build).where(Build.status.in_(ACTIVE_STATES))).all()
            for build in stale:
                build.status, build.finished_at = "failed", utcnow()
                build.error = "Interrupted: LayerSmith stopped while this build was running. Start the build again."
            session.commit()
            return len(stale)

    def delete(self, build_id: str, allowed_dirs: list[Path], remove_image: bool = True) -> dict:
        """Remove a finished build: its row, log, archives and (optionally) its image.

        A file or image another remaining build still points at is kept: two
        builds of the same name and version share both (a project deleted and
        created again builds the same reference and archive name).
        """
        with self.session_factory() as session:
            build = session.get(Build, build_id)
            if build is None:
                raise LookupError("Build not found")
            if build.status in ACTIVE_STATES:
                raise BuildError("This build is still running; wait for it to finish before deleting it")
            others = session.scalars(select(Build).where(Build.id != build_id)).all()
            shared_paths = {path for other in others for path in (other.export_path, other.airgap_path,
                                                                    *extra_export_paths(other)) if path}
            shared_refs = {other.image_ref for other in others if other.image_ref}
            roots = [Path(directory).resolve() for directory in allowed_dirs]
            freed, notes = 0, []
            for value in dict.fromkeys(path for path in (build.export_path, build.airgap_path,
                                                         *extra_export_paths(build)) if path):
                path = Path(value)
                if value in shared_paths:
                    notes.append(f"Kept {path.name}: another build uses the same file")
                    continue
                if not any(path.resolve().is_relative_to(root) for root in roots):
                    notes.append(f"Kept {path.name}: it is outside the image directory")
                    continue
                try:
                    size = path.stat().st_size
                    path.unlink()
                    freed += size
                except FileNotFoundError:
                    pass
                except OSError as exc:
                    notes.append(f"Could not remove {path.name}: {exc.strerror or exc}")
            self.log_path(build_id).unlink(missing_ok=True)
            shutil.rmtree(self.context_dir(build_id), ignore_errors=True)

            image_removed = False
            if remove_image and build.image_ref:
                if build.image_ref in shared_refs:
                    notes.append(f"Kept the image {build.image_ref}: another build has the same name and version")
                else:
                    self.backend.remove(build.image_ref)
                    image_removed = True
            number = build.number
            session.delete(build)
            session.commit()
        return {"deleted": build_id, "number": number, "freed_bytes": freed, "image_removed": image_removed,
                "notes": notes}

    # --------------------------------------------------------- checks

    def run_checks(self, build_id: str, reference: str) -> dict:
        """Run the automatic checks of a training image; never fails the build.

        A failed check is a result: the image exists and is exported either
        way, and the dashboard shows exactly which check failed and why.
        """
        from layersmith.training import checks

        results = {}
        runner = getattr(self.backend, "run_container", None)
        if runner is None:
            self._emit(build_id, f"NOTE: the {self.backend.name} backend cannot run containers; checks not run")
            return {"results": results}
        self._set_status(build_id, "testing")
        for check in checks.AUTOMATIC:
            self._emit(build_id, f"--> Check: {check['id']} (inside the image, networking disabled)")
            try:
                code, output = runner(reference, check["argv"], lambda line: self._emit(build_id, line),
                                      timeout=check["timeout"])
            except Exception as exc:  # the runtime itself failed; record it like a failed check
                code, output = 1, str(exc)
            result = checks.parse_output(output)
            if result is None:
                result = {"check": check["id"], "status": "failed", "info": {},
                          "steps": [{"name": "run", "status": "failed",
                                     "detail": f"no result line (exit status {code}): {output[-300:]}"}]}
            results[check["id"]] = result
            self._emit(build_id, f"Check {check['id']}: {result['status'].upper()}")
            with self.session_factory() as session:  # visible while the next check runs
                row = session.get(Build, build_id)
                row.checks = {"results": dict(results)}
                session.commit()
        return {"results": results}

    def _aiml_preflight(self, build_id: str, recipe: dict) -> None:
        base = recipe["base"]
        self._emit(build_id, f"AI/ML template {recipe['template_name']} {recipe['version']} "
                             f"(template v{recipe['template_version']}, {recipe['mode']})")
        if base["verified"]:
            self._emit(build_id, f"Base pinned by digest, verified by LayerSmith on {recipe['verified']}: "
                                 f"{base['display']}@{base['digest']}")
        else:
            self._emit(build_id, f"WARNING: unverified base {base['display']}; its digest is pinned at pull, its "
                                 "contents are read by the basic test after the build")
        if recipe.get("estimated_size_gb"):
            space = gpu_benchmark_storage(recipe)
            self._emit(build_id, f"AI/ML image: about {space['estimated_image_gb']} GB unpacked; "
                                 f"{space['free_gb']} GB free at {space['path']}, {space['required_free_gb']} GB needed")
            if space["enough"] is False:
                raise BuildError(
                    f"Not enough disk space for this image: {space['free_gb']} GB free at {space['path']}, about "
                    f"{space['required_free_gb']} GB needed (image layers plus the exported archive). Free space "
                    "or move LAYERSMITH_DATA_DIR to a larger volume; LAYERSMITH_GPU_MIN_FREE_GB overrides the check.")

    def run_aiml_checks(self, build_id: str, reference: str, recipe: dict) -> dict:
        """The basic test inside the new image: networking off, capabilities dropped, no GPU.

        Never fails the build: a failed test is a result the build page shows.
        The script is passed inline, so an unchanged upstream image is tested
        exactly like a customised one.
        """
        from layersmith.aiml import checks, render as aiml_render

        runner = getattr(self.backend, "run_container", None)
        if runner is None:
            self._emit(build_id, f"NOTE: the {self.backend.name} backend cannot run containers; basic test not run")
            return {"results": {}}
        self._set_status(build_id, "testing")
        results = {}
        entrypoint, argv = aiml_render.inline_check(recipe, reference, "basic")
        self._emit(build_id, "--> Basic test (inside the image, networking disabled, no GPU)")
        try:
            code, output = runner(reference, argv, lambda line: self._emit(build_id, line),
                                  timeout=checks.AUTOMATIC[0]["timeout"], entrypoint=entrypoint)
        except Exception as exc:  # the runtime itself failed; record it like a failed test
            code, output = 1, str(exc)
        result = checks.parse_output(output)
        if result is None:
            result = {"check": "basic", "status": "failed", "info": {},
                      "steps": [{"name": "run", "status": "failed",
                                 "detail": f"no result line (exit status {code}): {output[-300:]}"}]}
        result["source"] = "layersmith"
        results["basic"] = result
        self._emit(build_id, f"Basic test: {result['status'].upper()}")
        if recipe.get("stack"):
            results["stack"] = self._stack_selftest(build_id, reference, runner)
        return {"results": results}

    def _stack_selftest(self, build_id: str, reference: str, runner) -> dict:
        """The LLM Inference Stack's own check in the new image: serve arguments, flags, router config."""
        from layersmith.aiml import checks

        self._emit(build_id, "--> Stack self-test (vllm serve arguments, router configuration; no GPU, no network)")
        try:
            code, output = runner(reference, [], lambda line: self._emit(build_id, line), timeout=15 * 60,
                                  entrypoint="/usr/local/bin/llmstack-selftest")
        except Exception as exc:
            code, output = 1, str(exc)
        result = checks.parse_output(output) or {
            "check": "stack", "status": "failed", "info": {},
            "steps": [{"name": "run", "status": "failed", "detail": f"no result line (exit status {code}): "
                                                                      f"{output[-300:]}"}]}
        result["source"] = "layersmith"
        self._emit(build_id, f"Stack self-test: {result['status'].upper()}")
        return result

    def run_openshift_checks(self, build_id: str, reference: str, runs: list[dict] | None = None) -> dict:
        """The image check as root and the user check as an unprivileged uid; never fails the build.

        Also runs the opencode Shared Terminal's checks (`runs`), which use the same result format.
        """
        from layersmith.openshift import checks, render as os_render

        runner = getattr(self.backend, "run_container", None)
        if runner is None:
            self._emit(build_id, f"NOTE: the {self.backend.name} backend cannot run containers; checks not run")
            return {"results": {}}
        self._set_status(build_id, "testing")
        results = {}
        for run in runs or os_render.check_runs():
            who = f"as {run['user']}" if run["user"] else "as root"
            self._emit(build_id, f"--> Check: {run['id']} ({who}, networking disabled, capabilities dropped)")
            try:
                code, output = runner(reference, run["argv"], lambda line: self._emit(build_id, line),
                                      timeout=run["timeout"], user=run["user"])
            except Exception as exc:  # the runtime itself failed; record it like a failed check
                code, output = 1, str(exc)
            result = checks.parse_output(output)
            if result is None:
                result = {"check": run["id"], "status": "failed", "info": {},
                          "steps": [{"name": "run", "status": "failed",
                                     "detail": f"no result line (exit status {code}): {output[-300:]}"}]}
            result["source"] = "layersmith"
            results[run["id"]] = result
            self._emit(build_id, f"Check {run['id']}: {result['status'].upper()}")
            with self.session_factory() as session:  # visible while the next check runs
                row = session.get(Build, build_id)
                row.checks = {"results": dict(results)}
                session.commit()
        return {"results": results}

    def _openshift_bundle(self, build: Build, recipe: dict, staging: Path, archive: str) -> None:
        """openshift/: README, install-host.sh, Distrobox Assemble manifest and check results."""
        from layersmith.openshift import docs, host

        target = staging / "openshift"
        target.mkdir()
        image = build.image_ref or "IMAGE"
        (target / "README.md").write_text(docs.markdown(recipe, image, archive), encoding="utf-8")
        (target / f"{docs.CONTAINER}.ini").write_text(docs.distrobox_ini(recipe, image), encoding="utf-8")
        installer = target / host.INSTALLER
        installer.write_text(host.installer(image, archive), encoding="utf-8")
        installer.chmod(0o755)
        (target / "checks.json").write_text(json.dumps((build.checks or {}).get("results") or {}, indent=2) + "\n",
                                            encoding="utf-8")

    def _opencode_bundle(self, build: Build, recipe: dict, staging: Path, archive: str) -> None:
        """opencode/: README, install-host.sh, the site settings template and check results."""
        from layersmith.opencode import docs, render as oc_render

        target = staging / "opencode"
        target.mkdir()
        image = build.image_ref or "IMAGE"
        name = Path(archive).name
        (target / "README.md").write_text(docs.markdown(recipe, image, name), encoding="utf-8")
        installer = target / docs.INSTALLER
        installer.write_text(oc_render.install_script(image, name), encoding="utf-8")
        installer.chmod(0o755)
        (target / "opencode.json").write_text((oc_render.ASSET_DIR / "etc" / "opencode.json").read_text(),
                                              encoding="utf-8")
        (target / "checks.json").write_text(json.dumps((build.checks or {}).get("results") or {}, indent=2) + "\n",
                                            encoding="utf-8")

    def export_format(self, build_id: str, archive_format: str) -> Path:
        """Write the image once more in another archive format (e.g. docker-archive) next to the export."""
        if archive_format not in getattr(self.backend, "archive_formats", ()):
            raise BuildError(f"The {self.backend.name} backend cannot write a {archive_format}")
        with self.session_factory() as session:
            build = session.get(Build, build_id)
            if build is None or build.status != "ready" or not build.image_ref:
                raise BuildError("Only a finished build can be exported")
            if archive_format == (getattr(self.backend, "archive_format", None)):
                raise BuildError(f"The build's archive already is a {archive_format}")
            project = session.get(Project, build.project_id)
            name = export_filename(project.repository, build.version)
            suffix = {"docker-archive": ".docker.tar", "oci-archive": ".oci.tar"}[archive_format]
            target = Path(self.settings.image_dir) / (name[:-len(".tar")] + suffix)
            exports = dict((build.aiml or {}).get("exports") or {})
            exports[archive_format] = {"status": "exporting", "path": str(target)}
            build.aiml = {**(build.aiml or {}), "exports": exports}
            session.commit()
            reference = build.image_ref
        log = lambda line: self._emit(build_id, line)  # noqa: E731
        try:
            size = self.backend.export(reference, target, log, archive_format=archive_format)
            readable_artifact(target)
            entry = {"status": "ready", "path": str(target), "size": size, "sha256": sha256_file(target),
                     "format": archive_format}
        except Exception as exc:
            entry = {"status": "failed", "path": str(target), "error": str(exc)[:2000], "format": archive_format}
        with self.session_factory() as session:
            build = session.get(Build, build_id)
            exports = dict((build.aiml or {}).get("exports") or {})
            exports[archive_format] = entry
            build.aiml = {**(build.aiml or {}), "exports": exports}
            session.commit()
        if entry["status"] != "ready":
            raise BuildError(entry["error"])
        return target

    def _aiml_bundle(self, build: Build, recipe: dict, staging: Path, archive: str) -> None:
        """aiml/: offline README, packages and lock, a CycloneDX SBOM and the test script."""
        from layersmith.aiml import export, render as aiml_render

        target = staging / "aiml"
        target.mkdir()
        (target / "README.md").write_text(export.readme(build, recipe, archive, build.export_sha256),
                                          encoding="utf-8")
        (target / "packages.json").write_text(json.dumps(export.packages(build, recipe), indent=2) + "\n",
                                              encoding="utf-8")
        (target / "requirements.lock").write_text(export.lock(build), encoding="utf-8")
        (target / "sbom.cdx.json").write_text(json.dumps(export.sbom(build, recipe), indent=2) + "\n",
                                              encoding="utf-8")
        (target / "checks.json").write_text(json.dumps(build.checks or {}, indent=2, default=str) + "\n",
                                            encoding="utf-8")
        shutil.copy2(aiml_render.CHECK_SCRIPT, target / "layersmith-aiml-check")
        (target / "layersmith-aiml-check").chmod(0o755)
        if recipe.get("stack"):
            from layersmith.llmstack import docs as stack_docs, render as stack_render

            stack = stack_render.with_folders(recipe["stack"], {})
            image = build.image_ref or "IMAGE"
            stack_render.write_tree(staging / "llm-stack", stack_render.files(
                stack, image, build.image_id, readme=stack_docs.markdown(stack, image)))

    # -------------------------------------------------------- air-gap

    def _training_bundle(self, build: Build, recipe: dict, staging: Path, archive: str, scanned: bool) -> None:
        """training/: README with Getting started, recipe, locks, examples and check results."""
        from layersmith.training import checks, docs, recipes, render

        target = staging / "training"
        target.mkdir()
        rows = checks.summarise(build.status, recipe, build.checks, build.image_ref,
                                recipes.is_customized(build.spec or {}))
        contents = docs.export_contents(recipe, scanned=scanned)
        (target / "README.md").write_text(
            docs.markdown(recipe, build.image_ref, archive=archive, checks=rows, contents=contents),
            encoding="utf-8")
        (target / "recipe.json").write_text(json.dumps(render.recipe_file(recipe), indent=2) + "\n")
        (target / "checks.json").write_text(json.dumps(
            {"image": build.image_ref, "image_digest": build.image_digest, "checks": rows}, indent=2) + "\n")
        for source in (False, True):
            text = recipes.lock_text(recipe["stack"], recipe["addons"], source=source)
            if text:
                (target / ("requirements-source.lock" if source else "requirements.lock")).write_text(text)
        if recipe["extra_python"]:
            (target / "requirements-extra.txt").write_text("\n".join(recipe["extra_python"]) + "\n")
        examples = target / "examples"
        for group in render.ASSET_GROUPS[recipe["examples"]]:
            source_dir = recipes.ASSET_DIR / group / "examples"
            if source_dir.is_dir():
                shutil.copytree(source_dir, examples, dirs_exist_ok=True,
                                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        (target / "EXTERNAL-FILES.md").write_text(
            "# Not in this package\n\n" + contents["summary"] + "\n\n"
            + "".join(f"- {item}\n" for item in contents["external"]), encoding="utf-8")

    def airgap_bundle(self, build_id: str) -> Path:
        """Build a self-contained tar.gz that can be loaded without a network."""
        with self.session_factory() as session:
            build = session.get(Build, build_id)
            if build is None or build.status != "ready":
                raise BuildError("Only a finished build can be bundled")
            project = session.get(Project, build.project_id)
            export = Path(build.export_path or "")
            if not export.is_file():
                raise BuildError("The exported archive is missing; rebuild or re-export first")

            stem = f"{project.repository.replace('/', '-')}-{build.version}"
            staging = Path(self.settings.tmp_dir) / f"airgap-{build.id}"
            if staging.exists():
                shutil.rmtree(staging)
            (staging / "image").mkdir(parents=True)
            (staging / "metadata").mkdir()
            (staging / "source").mkdir()

            shutil.copy2(export, staging / "image" / export.name)
            if build.export_sha256:
                # For `sha256sum -c` right next to the archive, the way the download offers it.
                (staging / "image" / f"{export.name}.sha256").write_text(
                    f"{build.export_sha256}  {export.name}\n", encoding="utf-8")
            (staging / "metadata" / "manifest.json").write_text(
                json.dumps(manifest_for(project, build, build.export_sha256), indent=2) + "\n", encoding="utf-8")
            (staging / "source" / "Containerfile").write_text(build.containerfile, encoding="utf-8")
            load_command = self.backend.load_command(f"image/{export.name}")
            (staging / "INSTALL.txt").write_text(
                INSTALL_TEXT.format(image_ref=build.image_ref, load_command=load_command,
                                    archive_format=getattr(self.backend, "archive_format", "OCI archive"),
                                    extra=("  training/README.md       Getting started, examples, what to bring\n"
                                           "                           separately (models, data), check results\n"
                                           if training_recipe(build.spec) else "")
                                    + ("  gpu-benchmark/README.md Getting started and runtime requirements\n"
                                       if gpu_benchmark_recipe(build.spec) else "")
                                    + ("  aiml/README.md          Load, run and test on the GPU host; Slurm\n"
                                       "  aiml/sbom.cdx.json       CycloneDX SBOM; packages.json, requirements.lock\n"
                                       if aiml_recipe(build.spec) else "")
                                    + ("  llm-stack/README.md     The LLM Inference Stack: compose.yaml, Quadlet units,\n"
                                       "                           router and Envoy configuration, bin/llmstack. The other\n"
                                       "                           images and the models come with the Stack kit.\n"
                                       if (aiml_recipe(build.spec) or {}).get("stack") else "")
                                    + ("  openshift/README.md     The openshift-admin command, Distrobox, clusters, versions\n"
                                       "  openshift/install-host.sh  bash openshift/install-host.sh --archive image/...\n"
                                       "  openshift/openshift-admin.ini  distrobox assemble create --file ...\n"
                                       if openshift_recipe(build.spec) else "")
                                    + ("  opencode/README.md      Install on the host, LLM endpoint, users, operation\n"
                                       "  opencode/install-host.sh  sudo bash opencode/install-host.sh --archive image/...\n"
                                       if opencode_recipe(build.spec) else "")),
                encoding="utf-8")

            # What was known about this image when it was bundled. Absent
            # when it was never scanned - and then the bundle says so rather
            # than staying silent about it.
            if self.security_artifacts is not None:
                self.security_artifacts(build, staging / "security")

            recipe = training_recipe(build.spec)
            if recipe:
                security = staging / "security"
                scanned = security.is_dir() and any(p.name != "NOT-SCANNED.txt" for p in security.iterdir())
                self._training_bundle(build, recipe, staging, f"image/{export.name}", scanned)
            gpu_recipe = gpu_benchmark_recipe(build.spec)
            if gpu_recipe:
                from layersmith.gpu_benchmark import render

                target = staging / "gpu-benchmark"
                target.mkdir()
                (target / "README.md").write_text(
                    render.markdown(gpu_recipe, build.image_ref or "IMAGE"), encoding="utf-8")
                (target / "recipe.json").write_text(json.dumps(
                    {key: gpu_recipe.get(key) for key in ("cuda_version", "python_full_version", "tools",
                                                          "torch", "vllm", "transformers", "tokenizers",
                                                          "nccl_tests")}, indent=2) + "\n", encoding="utf-8")

            ai_recipe = aiml_recipe(build.spec)
            if ai_recipe:
                self._aiml_bundle(build, ai_recipe, staging, f"image/{export.name}")
            os_recipe = openshift_recipe(build.spec)
            if os_recipe:
                self._openshift_bundle(build, os_recipe, staging, f"image/{export.name}")
            oc_recipe = opencode_recipe(build.spec)
            if oc_recipe:
                self._opencode_bundle(build, oc_recipe, staging, f"image/{export.name}")

            sums = []
            for path in sorted(staging.rglob("*")):
                if path.is_file() and path.name != "SHA256SUMS":
                    sums.append(f"{sha256_file(path)}  {path.relative_to(staging)}")
            (staging / "SHA256SUMS").write_text("\n".join(sums) + "\n", encoding="utf-8")

            bundle = Path(self.settings.image_dir) / f"{stem}-airgap.tar.gz"
            with tarfile.open(bundle, "w:gz") as archive:
                for path in sorted(staging.rglob("*")):
                    # recursive=False: rglob already yields every entry, and
                    # letting tarfile recurse into directories would add each
                    # file a second time (and double the bundle size).
                    archive.add(path, arcname=str(Path(stem) / path.relative_to(staging)), recursive=False)
            shutil.rmtree(staging, ignore_errors=True)

            readable_artifact(bundle)
            build.airgap_path = str(bundle)
            build.airgap_size = bundle.stat().st_size
            build.airgap_sha256 = sha256_file(bundle)
            session.commit()
            return bundle
