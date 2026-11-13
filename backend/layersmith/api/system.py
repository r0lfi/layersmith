"""Health, the package catalog, settings, storage locations, the scanner and dashboard statistics."""

import shutil

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import func, select

from layersmith import config, scanners
from layersmith.api.builds import _build_json
from layersmith.api.common import get_state
from layersmith.backends import make_backend, probe_all
from layersmith.core import catalog
from layersmith.models import Build, Project
from layersmith.services import storage

router = APIRouter(prefix="/api")


#: Optional API additions a client can check for instead of guessing from the
#: version. Additive only: a client must keep working without any of them.
API_FEATURES = ["log-offset", "limits", "split-archive", "delete-build", "llm-models", "gpu-kit", "aiml", "openshift",
                "opencode", "llm-stack"]

class StorageIn(BaseModel):
    paths: dict[str, str]

@router.get("/health")
def health():
    """Liveness for the container healthcheck and for upgrade checks."""
    return {"status": "ok", "app": config.APP_NAME, "version": config.VERSION,
            "revision": config.REVISION, "api_features": API_FEATURES}

@router.get("/catalog")
def get_catalog():
    """Everything the wizard needs to render its choices."""
    return {
        "distributions": [
            {"name": name, "family": entry["family"], "el": bool(entry.get("el")),
             "versions": list(entry["versions"]), "sources": entry["versions"]}
            for name, entry in catalog.DISTROS.items()
        ],
        "families": catalog.FAMILIES,
        "architectures": list(catalog.ARCHITECTURES),
        "templates": catalog.TEMPLATES,
        "presets": catalog.PRESETS,
        "categories": catalog.CATEGORIES,
        "tools": catalog.TOOL_CATALOG,
    }

@router.get("/settings")
def get_settings(state=Depends(get_state)):
    app_settings = config.settings()
    usage = shutil.disk_usage(app_settings.data_dir)
    with state["session_factory"]() as session:
        path_rows = storage.describe(session, app_settings)
    backend = make_backend(app_settings)
    available, detail = backend.available()
    return {
        "app_name": config.APP_NAME, "version": config.VERSION, "revision": config.REVISION,
        "tagline": config.TAGLINE, "source_url": config.SOURCE_URL, "license": config.LICENSE,
        "default_architecture": app_settings.default_architecture,
        "default_namespace": app_settings.default_namespace,
        "build_backend": {"name": backend.name, "selection": app_settings.build_backend,
                          "available": available, "detail": detail,
                          "archive_format": backend.archive_format,
                          "runtimes": probe_all(app_settings)},
        "scanner": scanners.describe(app_settings),
        "paths": path_rows,
        "storage": {"total": usage.total, "used": usage.used, "free": usage.free},
        # What the server refuses, so a remote client can say so before it
        # uploads half a gigabyte. The server still enforces every one.
        "limits": {"max_upload_bytes": app_settings.max_upload_bytes,
                   "max_files_per_image": app_settings.max_files_per_image,
                   "max_context_bytes": app_settings.max_context_bytes},
    }

@router.get("/scanner")
def scanner_status(state=Depends(get_state)):
    """Scanner status, including what it would actually be asked to look for."""
    app_settings = config.settings()
    status = scanners.describe(app_settings)
    scanner = scanners.make_scanner(app_settings)
    status["health"] = scanner.health()
    status["scan_kinds"] = [kind for kind in app_settings.scan_kinds if kind in scanner.supported_kinds]
    status["generate_sbom"] = app_settings.generate_sbom and scanner.supports_sbom
    return status

@router.put("/settings/storage")
def update_storage(payload: StorageIn, state=Depends(get_state)):
    """Change where new data is written. Existing files are left where they are."""
    app_settings = config.settings()
    with state["session_factory"]() as session:
        try:
            storage.save(session, app_settings, payload.paths)
        except storage.StorageError as exc:
            raise HTTPException(422, str(exc))
        except RuntimeError as exc:  # prepare() refused a directory
            raise HTTPException(422, str(exc))
        return {"paths": storage.describe(session, app_settings)}

@router.get("/stats")
def stats(state=Depends(get_state)):
    with state["session_factory"]() as session:
        projects = session.scalar(select(func.count()).select_from(Project).where(Project.deleted_at.is_(None)))
        builds = session.scalar(select(func.count()).select_from(Build))
        images = session.scalar(select(func.count()).select_from(Build).where(Build.status == "ready"))
        stored = session.scalar(select(func.sum(Build.export_size)).where(Build.export_size.isnot(None))) or 0
        recent = session.scalars(select(Build).order_by(Build.number.desc()).limit(5)).all()
        owners = {p.id: p for p in session.scalars(select(Project)).all()}
        return {
            "projects": projects, "builds": builds, "images": images, "storage_bytes": int(stored),
            "recent": [_build_json(b, owners.get(b.project_id)) for b in recent],
        }
