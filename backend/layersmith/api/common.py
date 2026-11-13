"""Helpers every area shares: request state, loading builds and projects, archive names, downloads."""

import json
import re
from pathlib import Path

from fastapi import HTTPException, Request
from fastapi.responses import Response, StreamingResponse

from layersmith.models import Build, Project


def get_state(request: Request) -> dict:
    """Shared session factory and build service, set up in create_app()."""
    return request.app.state.layersmith

def _toolkit_detail(build: Build, backend: str, recipe_of, error: type[Exception], summarise, kind: str,
                    files: list[str]) -> tuple[dict | None, str, str]:
    """What the OpenShift and opencode build pages share: checks, installed tools, archive and downloads.

    Returns the detail (None when this is not such a build), the image and the archive."""
    try:
        recipe = recipe_of(build.spec)
    except error as exc:  # a saved request this version no longer offers
        return {"error": str(exc)}, "", ""
    if recipe is None:
        return None, "", ""
    archive = _archive_name(build)
    tests = summarise(build.status, build.checks)
    downloads = []
    if build.status == "ready" and _downloadable(build.export_path):
        downloads = [*_export_downloads(build, archive),
                     *({"name": name, "kind": "script", "url": f"/api/builds/{build.id}/{kind}/files/{name}"}
                       for name in files)]
    return {"recipe": recipe, "tests": tests["rows"], "tools_installed": tests["tools"], "archive": archive,
            "archive_format": _archive_format(backend), "downloads": downloads}, build.image_ref or "IMAGE", archive

def _archive_name(build: Build) -> str:
    """The export's file name, or the name it will get once exported."""
    if build.export_path:
        return Path(build.export_path).name
    from layersmith.core.spec import export_filename

    return export_filename((build.image_ref or "image:1.0.0").rsplit(":", 1)[0], build.version)

def _archive_format(backend: str) -> str:
    return "OCI archive (podman save --format oci-archive)" if backend == "podman" else "Docker archive (docker save)"

def _export_downloads(build: Build, archive: str) -> list[dict]:
    base = f"/api/builds/{build.id}/download"
    return [{"name": archive, "kind": "part", "size": build.export_size, "sha256": build.export_sha256,
             "url": f"{base}/export"},
            {"name": f"{archive}.sha256", "kind": "checksum", "url": f"{base}/export.sha256"}]

def _check_file(build: Build, name: str) -> str:
    """versions.json (tools the user check recorded) or checks.json (all check results)."""
    results = (build.checks or {}).get("results") or {}
    if name == "checks.json":
        return json.dumps(results, indent=2) + "\n"
    tools = ((results.get("user") or {}).get("info") or {}).get("tools")
    if not tools:
        raise HTTPException(404, "No versions recorded: the user check did not run for this build")
    return json.dumps(tools, indent=2) + "\n"

def _attachment(filename: str) -> dict:
    return {"Content-Disposition": f'attachment; filename="{filename}"'}

def _downloadable(path_value: str | None) -> bool:
    if not path_value:
        return False
    try:
        return Path(path_value).is_file()
    except OSError:
        return False

def _load_build(session, build_id: str) -> Build:
    build = session.get(Build, build_id)
    if build is None:
        raise HTTPException(404, "Build not found")
    return build

def _load_project(session, project_id: str) -> Project:
    project = session.get(Project, project_id)
    if project is None or project.deleted_at:
        raise HTTPException(404, "Project not found")
    return project

def _safe_download(path_value: str | None, allowed_dirs: list[Path]) -> Path:
    """Serve a recorded archive, and only from a directory LayerSmith writes to.

    More than one directory is allowed because the image path is editable: an
    archive written before a change still lives in the previous directory.
    """
    if not path_value:
        raise HTTPException(404, "Nothing to download")
    path = Path(path_value).resolve()
    if not path.is_file() or not any(path.is_relative_to(Path(d).resolve()) for d in allowed_dirs):
        raise HTTPException(404, "File is no longer available")
    return path

def _category_build(session, build_id: str, recipe_of, error: type[Exception], missing: tuple[int, str]
                    ) -> tuple[Build, dict]:
    """The build and its recipe; 409 when the saved request no longer resolves, `missing` when it has none."""
    build = _load_build(session, build_id)
    try:
        recipe = recipe_of(build.spec)
    except error as exc:
        raise HTTPException(409, str(exc))
    if recipe is None:
        raise HTTPException(*missing)
    return build, recipe

def _toolkit_resolve(request: dict, recipes, error: type[Exception], docs, archive: str) -> dict:
    """Resolve answer of the OpenShift and opencode wizards: the recipe, default names and commands."""
    try:
        recipe = recipes.resolve(request)
    except error as exc:
        return {"ok": False, "error": str(exc)}
    names = recipes.default_names(recipe)
    return {"ok": True, "recipe": recipe, "names": names,
            "commands": docs.commands(recipe, f"{names['repository']}:{names['tag']}", archive)}

_RANGE = re.compile(r"bytes=(\d*)-(\d*)")

def _ranged(request: Request, size: int, read, headers: dict) -> Response:
    """Stream size bytes from read(start, length), honouring one Range header.

    Parts are cut from a larger file on the fly, so FileResponse cannot serve
    them; without this, `wget -c` and `curl -C -` could not resume a part.
    """
    headers = {**headers, "Accept-Ranges": "bytes"}
    match = _RANGE.fullmatch((request.headers.get("range") or "").strip())
    if match and (match[1] or match[2]):
        if match[1]:
            start = int(match[1])
            end = min(int(match[2]), size - 1) if match[2] else size - 1
        else:  # bytes=-N: the last N bytes
            start, end = max(size - int(match[2]), 0), size - 1
        if start >= size or start > end:
            return Response(status_code=416, headers={**headers, "Content-Range": f"bytes */{size}"})
        length = end - start + 1
        return StreamingResponse(read(start, length), status_code=206, media_type="application/octet-stream",
                                 headers={**headers, "Content-Range": f"bytes {start}-{end}/{size}",
                                          "Content-Length": str(length)})
    return StreamingResponse(read(0, size), media_type="application/octet-stream",
                             headers={**headers, "Content-Length": str(size)})
