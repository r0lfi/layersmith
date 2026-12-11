"""Builds: list, detail, log, delete, downloads, split archives, the file list and the GPU check report."""

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel
from sqlalchemy import select

from layersmith import config
from layersmith.aiml import catalog as aiml_catalog
from layersmith.aiml import export as aiml_export
from layersmith.api.aiml import AIML_FILES, _aiml_detail
from layersmith.api.common import _attachment, _downloadable, _load_build, _ranged, _safe_download, get_state
from layersmith.api.gpu_benchmark import _gpu_benchmark_detail
from layersmith.api.llm import _server_url
from layersmith.api.opencode import OPENCODE_FILES, _opencode_detail
from layersmith.api.openshift import OPENSHIFT_FILES, _openshift_detail
from layersmith.api.scans import _has_completed_scan
from layersmith.api.training import _training_detail
from layersmith.backends.base import BuildError
from layersmith.llm import scripts as llm_scripts
from layersmith.models import ACTIVE_STATES, Build, Project, Scan
from layersmith.opencode import catalog as opencode_catalog
from layersmith.openshift import catalog as openshift_catalog
from layersmith.services import splitting, storage
from layersmith.services.builds import aiml_recipe, manifest_for, opencode_recipe, openshift_recipe, sha256_file
from layersmith.services.scanning import ScanError
from layersmith.training import checks as training_checks

router = APIRouter(prefix="/api")


#: Bounds on how much of a build log is handed to a client at once.
LOG_REPLY_CHARS = 500_000

LOG_REPLAY_LINES = 5_000

#: Default and largest slice of a log returned by one incremental read.
LOG_CHUNK_BYTES = 256 * 1024

LOG_CHUNK_MAX_BYTES = 1024 * 1024

class GpuReportIn(BaseModel):
    #: The JSON `layersmith-check gpu --json` printed, or its whole output.
    report: dict | str

def _build_json(build: Build, project: Project | None = None) -> dict:
    return {
        "id": build.id, "number": build.number, "project_id": build.project_id,
        # A deleted project's row keeps its builds but gave up its name
        # (name~<id>, see _free_name); show the name it had.
        "project_name": (project.name.split("~", 1)[0] if project else None),
        "project_deleted": bool(project and project.deleted_at),
        "version": build.version, "status": build.status, "reason": build.reason, "error": build.error,
        "mode": build.mode, "architecture": build.architecture,
        "base_image": build.base_image, "base_digest": build.base_digest,
        "packages": build.packages or [], "image_ref": build.image_ref, "image_id": build.image_id,
        "image_digest": build.image_digest, "image_size": build.image_size,
        "export_size": build.export_size, "export_sha256": build.export_sha256,
        # Whether the file is actually there, not just recorded: an archive
        # removed from disk would otherwise be offered as a download that
        # answers 404.
        "has_export": _downloadable(build.export_path), "has_airgap": _downloadable(build.airgap_path),
        "export_name": Path(build.export_path).name if build.export_path else None,
        "airgap_name": Path(build.airgap_path).name if build.airgap_path else None,
        "airgap_size": build.airgap_size, "airgap_sha256": build.airgap_sha256,
        "started_at": build.started_at, "finished_at": build.finished_at, "created_at": build.created_at,
        "duration_seconds": build.duration_seconds,
        "training_profile": ((build.spec or {}).get("training") or {}).get("profile"),
        "aiml_template": ((build.spec or {}).get("aiml") or {}).get("template"),
        "openshift_ocp": ((build.spec or {}).get("openshift") or {}).get("ocp_version"),
        "opencode_version": ((build.spec or {}).get("opencode") or {}).get("opencode_version"),
    }

@router.get("/builds")
def list_builds(limit: int = 50, stored: bool = False, state=Depends(get_state)):
    """Newest builds first; `stored` lists only builds that keep an archive or bundle (up to 2000, for Storage)."""
    with state["session_factory"]() as session:
        query = select(Build).order_by(Build.number.desc())
        if stored:
            query = query.where((Build.export_size.isnot(None)) | (Build.airgap_size.isnot(None)))
        builds = session.scalars(query.limit(min(limit, 2000 if stored else 200))).all()
        projects = {p.id: p for p in session.scalars(select(Project)).all()}
        return [_build_json(b, projects.get(b.project_id)) for b in builds]

@router.get("/builds/{build_id}")
def get_build(build_id: str, state=Depends(get_state)):
    with state["session_factory"]() as session:
        build = _load_build(session, build_id)
        project = session.get(Project, build.project_id)
        log = build.log
        if not log:
            log_file = state["build_service"].log_path(build_id)
            # Bounded: a running build's log can reach the truncation cap, and
            # this endpoint is polled. The live stream carries the rest.
            log = log_file.read_text(encoding="utf-8")[-LOG_REPLY_CHARS:] if log_file.is_file() else ""
        return {**_build_json(build, project), "containerfile": build.containerfile, "log": log,
                "manifest": manifest_for(project, build, build.export_sha256),
                "training": _training_detail(build, scanned=_has_completed_scan(session, build.id)),
                "gpu_benchmark": _gpu_benchmark_detail(build, state["build_service"].backend.name),
                "aiml": _aiml_detail(build, state["build_service"].backend.name),
                "openshift": _openshift_detail(build, state["build_service"].backend.name),
                "opencode": _opencode_detail(build, state["build_service"].backend.name),
                "airgap_validation": build.airgap_report}

@router.get("/builds/{build_id}/log")
def build_log(build_id: str, offset: int = 0, limit: int = LOG_CHUNK_BYTES, tail: int | None = None,
              state=Depends(get_state)):
    """A slice of the build log by byte offset, for clients that poll.

    The WebSocket suits a browser; a terminal client on a jumphost may lose
    its connection at any time and has to resume where it stopped without
    fetching the whole log again. `tail` starts that many bytes before the
    end instead, on a line boundary. Only whole lines are returned while the
    build runs, unless one line is larger than the slice.
    """
    limit = max(1, min(limit, LOG_CHUNK_MAX_BYTES))
    with state["session_factory"]() as session:
        build = _load_build(session, build_id)
        status, stored = build.status, build.log or ""
    finished = status in ("ready", "failed", "cancelled")

    log_file = state["build_service"].log_path(build_id)
    try:
        size = log_file.stat().st_size
    except FileNotFoundError:
        log_file, size = None, len(stored.encode("utf-8"))  # what the record kept
    if tail is not None:
        offset = size - max(0, tail)
    offset = max(0, min(offset, size))
    if log_file is not None:
        with open(log_file, "rb") as handle:
            handle.seek(offset)
            data = handle.read(limit + 1)
    else:
        data = stored.encode("utf-8")[offset:offset + limit + 1]

    if tail is not None and offset > 0:
        newline = data.find(b"\n")
        if newline >= 0:
            offset, data = offset + newline + 1, data[newline + 1:]
    more = len(data) > limit
    data = data[:limit]
    if more or not finished:
        last = data.rfind(b"\n")
        if last >= 0:
            data = data[:last + 1]
    next_offset = offset + len(data)
    return {"build_id": build_id, "status": status, "finished": finished, "offset": offset,
            "next_offset": next_offset, "size": size, "complete": finished and next_offset >= size,
            "text": data.decode("utf-8", errors="replace")}

@router.post("/builds/{build_id}/gpu-report")
def record_gpu_report(build_id: str, payload: GpuReportIn, state=Depends(get_state)):
    """Record the GPU check a user ran on the target machine, for this image only."""
    with state["session_factory"]() as session:
        build = _load_build(session, build_id)
        if not (build.spec or {}).get("training") or build.status != "ready":
            raise HTTPException(409, "GPU results can be recorded for finished training images only")
        try:
            result = training_checks.validate_gpu_report(payload.report, build.image_ref)
        except training_checks.InvalidReport as exc:
            raise HTTPException(422, str(exc))
        recorded = dict(build.checks or {})
        recorded["results"] = {**(recorded.get("results") or {}), "gpu": result}
        build.checks = recorded
        session.commit()
        return _training_detail(build, scanned=_has_completed_scan(session, build.id))

@router.delete("/builds/{build_id}")
def delete_build(build_id: str, remove_image: bool = True, state=Depends(get_state)):
    """Delete a finished build with its archives, log, scans and local image."""
    with state["session_factory"]() as session:
        build = _load_build(session, build_id)
        if build.status in ACTIVE_STATES:
            raise HTTPException(409, "This build is still running; wait for it to finish before deleting it")
        image_dirs = [config.settings().image_dir, *storage.previous_image_dirs(session)]
    try:
        state["scan_service"].delete_for_build(build_id)
        return state["build_service"].delete(build_id, image_dirs, remove_image=remove_image)
    except ScanError as exc:
        raise HTTPException(409, str(exc))
    except BuildError as exc:
        raise HTTPException(409, str(exc))
    except LookupError:
        raise HTTPException(404, "Build not found")

@router.post("/builds/{build_id}/airgap", status_code=201)
def create_airgap(build_id: str, state=Depends(get_state)):
    try:
        bundle = state["build_service"].airgap_bundle(build_id)
    except BuildError as exc:
        raise HTTPException(409, str(exc))
    return {"filename": bundle.name, "size": bundle.stat().st_size, "sha256": sha256_file(bundle)}

@router.get("/builds/{build_id}/download/{kind}")
def download(build_id: str, kind: str, state=Depends(get_state)):
    if kind not in ("export", "airgap", "export.sha256"):
        raise HTTPException(404, "Unknown download")
    with state["session_factory"]() as session:
        build = _load_build(session, build_id)
        settings = config.settings()
        path = _safe_download(build.airgap_path if kind == "airgap" else build.export_path,
                              [settings.image_dir, *storage.previous_image_dirs(session)])
        if kind == "export.sha256":
            # For `sha256sum -c` next to the downloaded archive.
            if not build.export_sha256:
                raise HTTPException(404, "No checksum recorded for this export")
            return Response(f"{build.export_sha256}  {path.name}\n", media_type="text/plain",
                            headers=_attachment(f"{path.name}.sha256"))
        return FileResponse(path, filename=path.name, media_type="application/octet-stream")

@router.get("/builds/{build_id}/split")
def split_status(build_id: str, state=Depends(get_state)):
    """Planned or finished split of the export into parts under 1 GB."""
    with state["session_factory"]() as session:
        return state["split_service"].status(_load_build(session, build_id))

@router.post("/builds/{build_id}/split", status_code=202)
def start_split(build_id: str, state=Depends(get_state)):
    """Compute part checksums in the background; poll GET for progress."""
    with state["session_factory"]() as session:
        _load_build(session, build_id)
    try:
        state["split_service"].start(build_id)
    except splitting.SplitError as exc:
        raise HTTPException(409, str(exc))
    with state["session_factory"]() as session:
        return state["split_service"].status(_load_build(session, build_id))

@router.get("/builds/{build_id}/split/{filename}")
def split_download(build_id: str, filename: str, request: Request, state=Depends(get_state)):
    """One file of a split download. Only names listed in the manifest exist."""
    with state["session_factory"]() as session:
        build = _load_build(session, build_id)
        settings = config.settings()
        manifest = splitting.current_manifest(build)
        if manifest is None:
            raise HTTPException(404, "This archive has not been split, or has changed since; split it again")
        path = _safe_download(build.export_path, [settings.image_dir, *storage.previous_image_dirs(session)])
    attachment = _attachment(filename)
    if filename == DOWNLOAD_ALL_SCRIPT:
        text = llm_scripts.download_all(f"split archive {manifest['archive']}", _server_url(request),
                                        _split_files(build_id, manifest), f"bash {splitting.SCRIPT_NAME} --load",
                                        host="receiving host")
        return Response(text, media_type="text/plain", headers=attachment)
    tar_sums, part_sums = splitting.checksum_file_names(manifest["archive"])
    text = {splitting.SCRIPT_NAME: splitting.assemble_script, tar_sums: splitting.archive_checksum,
            part_sums: splitting.parts_checksums}.get(filename)
    if text is not None:
        return Response(text(manifest), media_type="text/plain", headers=attachment)
    if filename in (manifest.get("kit") or {}):
        return Response(manifest["kit"][filename], media_type="text/plain", headers=attachment)
    part = next((part for part in manifest["parts"] if part["name"] == filename), None)
    if part is None:
        raise HTTPException(404, "No such file in this split archive")
    return _ranged(request, part["size"], lambda start, length: splitting.read_range(
        path, part["offset"] + start, length), attachment)

#: The script that fetches every file of a split archive with curl.
DOWNLOAD_ALL_SCRIPT = "download-all.sh"

def _split_files(build_id: str, manifest: dict) -> list[dict]:
    return [{**f, "url": f"/api/builds/{build_id}/split/{f['name']}"} for f in splitting.downloads(manifest)]

@router.get("/builds/{build_id}/files")
def build_files(build_id: str, state=Depends(get_state)):
    """Every file of a build that can be downloaded right now, each with its URL.

    The same URLs the buttons use: plain GETs, so wget and curl fetch them
    as well as a browser does.
    """
    with state["session_factory"]() as session:
        build = _load_build(session, build_id)
        files = _build_files(session, build)
    return {"build_id": build_id, "files": files}

def _build_files(session, build: Build) -> list[dict]:
    base = f"/api/builds/{build.id}"
    files: list[dict] = []

    def add(group: str, name: str, url: str, kind: str = "file", **extra):
        files.append({"group": group, "name": name, "kind": kind, "url": url,
                      **{k: v for k, v in extra.items() if v is not None}})

    exported = build.status == "ready" and _downloadable(build.export_path)
    if exported:
        archive = Path(build.export_path).name
        add("Image archive", archive, f"{base}/download/export", "part", size=build.export_size,
            sha256=build.export_sha256)
        if build.export_sha256:
            add("Image archive", f"{archive}.sha256", f"{base}/download/export.sha256", "checksum")
        manifest = splitting.current_manifest(build)
        if manifest:
            for f in _split_files(build.id, manifest):
                add("Split archive", f["name"], f["url"], f["kind"], size=f.get("size"), sha256=f.get("sha256"))
            add("Split archive", DOWNLOAD_ALL_SCRIPT, f"{base}/split/{DOWNLOAD_ALL_SCRIPT}", "script")
    if _downloadable(build.airgap_path):
        add("Air-gap bundle", Path(build.airgap_path).name, f"{base}/download/airgap", "part",
            size=build.airgap_size, sha256=build.airgap_sha256)

    ready = build.status == "ready"
    try:
        aiml = aiml_recipe(build.spec)
    except aiml_catalog.AimlError:
        aiml = None
    if aiml is not None:
        for fmt, entry in ((build.aiml or {}).get("exports") or {}).items():
            if entry.get("status") == "ready" and _downloadable(entry.get("path")):
                name = Path(entry["path"]).name
                add("AI / ML / GPU", name, f"{base}/aiml/files/{fmt}", "part", size=entry.get("size"),
                    sha256=entry.get("sha256"))
                add("AI / ML / GPU", f"{name}.sha256", f"{base}/aiml/files/{fmt}.sha256", "checksum")
        if ready:
            for name in AIML_FILES:
                if name == "requirements.lock" and not aiml_export.lock(build):
                    continue
                add("AI / ML / GPU", name, f"{base}/aiml/files/{name}")
    for group, recipe_of, error, names, path in (
            ("OpenShift Admin Toolkit", openshift_recipe, openshift_catalog.OpenShiftError, OPENSHIFT_FILES,
             "openshift"),
            ("opencode Shared Terminal", opencode_recipe, opencode_catalog.OpencodeError, OPENCODE_FILES,
             "opencode")):
        try:
            recipe = recipe_of(build.spec)
        except error:
            recipe = None
        if recipe is None or not ready:
            continue
        results = (build.checks or {}).get("results") or {}
        for name in names:
            if name == "versions.json" and not ((results.get("user") or {}).get("info") or {}).get("tools"):
                continue
            add(group, name, f"{base}/{path}/files/{name}")

    scan = session.scalars(select(Scan).where(Scan.build_id == build.id, Scan.sbom_path.is_not(None))
                           .order_by(Scan.created_at.desc())).first()
    if scan is not None and Path(scan.sbom_path).is_file():
        add("Security", f"sbom-{scan.id}.{scan.sbom_format or 'json'}.json", f"/api/scans/{scan.id}/sbom",
            sha256=scan.sbom_sha256)
    return files
