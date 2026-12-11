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
from layersmith.services import dashboard, storage

router = APIRouter(prefix="/api")


#: Optional API additions a client can check for instead of guessing from the
#: version. Additive only: a client must keep working without any of them.
API_FEATURES = ["log-offset", "limits", "split-archive", "delete-build", "llm-models", "gpu-kit", "aiml", "openshift",
                "opencode", "llm-stack", "dashboard-2"]

class StorageIn(BaseModel):
    paths: dict[str, str]


class ThresholdsIn(BaseModel):
    warn: int
    high: int
    critical: int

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
        "scanner": scanners.describe_cached(app_settings),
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

@router.get("/settings/storage-thresholds")
def get_thresholds(state=Depends(get_state)):
    with state["session_factory"]() as session:
        return dashboard.thresholds(session)


@router.put("/settings/storage-thresholds")
def update_thresholds(payload: ThresholdsIn, state=Depends(get_state)):
    """Disk use, in percent, at which the dashboard warns. Nothing is ever deleted when one is reached."""
    with state["session_factory"]() as session:
        try:
            return dashboard.save_thresholds(session, payload.model_dump())
        except dashboard.ThresholdError as exc:
            raise HTTPException(422, str(exc))


@router.get("/stats")
def stats(state=Depends(get_state)):
    """Everything the dashboard shows, from recorded data only: nothing here is estimated."""
    from layersmith.api.projects import latest_builds, latest_scans
    from layersmith.models import ACTIVE_STATES, LlmModel

    app_settings = config.settings()
    with state["session_factory"]() as session:
        live = {p.id: p for p in session.scalars(select(Project).where(Project.deleted_at.is_(None)))}
        owners = {p.id: p for p in session.scalars(select(Project)).all()}
        by_status = dict(session.execute(select(Build.status, func.count()).group_by(Build.status)).all())
        stored = session.scalar(select(func.sum(Build.export_size)).where(Build.export_size.isnot(None))) or 0
        airgap = session.scalar(select(func.sum(Build.airgap_size)).where(Build.airgap_size.isnot(None))) or 0
        recent = session.scalars(select(Build).order_by(Build.number.desc()).limit(8)).all()
        active = session.scalars(select(Build).where(Build.status.in_(ACTIVE_STATES))
                                 .order_by(Build.number)).all()
        failed = session.scalars(select(Build).where(Build.status == "failed")
                                 .order_by(Build.number.desc()).limit(5)).all()
        _, ready = latest_builds(session)
        in_use = {pid: build for pid, build in ready.items() if pid in live}
        scans = latest_scans(session, [b.id for b in in_use.values()])
        history = dashboard.ready_history(session, in_use.keys())
        security = dashboard.security(session, live, in_use, scans, history)
        log_path = state["build_service"].log_path
        updates = [{"project_id": p.id, "name": p.name, "base_image": p.base_image,
                    "checked_at": p.base_checked_at} for p in live.values() if p.base_update_available]
        checked = [p.base_checked_at for p in live.values() if p.base_checked_at]
        models = session.execute(select(func.count(), func.sum(LlmModel.total_bytes))
                                 .where(LlmModel.status == "ready")).one()
        releases = sorted(in_use.values(), key=lambda b: b.finished_at or b.created_at, reverse=True)[:6]
        store = dashboard.storage(session, app_settings, int(stored), int(airgap), int(models[1] or 0))
        events = dashboard.activity(session, owners, live)
        return {
            "projects": len(live), "builds": sum(by_status.values()), "images": by_status.get("ready", 0),
            "storage_bytes": int(stored), "airgap_bytes": int(airgap), "by_status": by_status,
            "queued": by_status.get("queued", 0), "running": len(active) - by_status.get("queued", 0),
            "active": [{**_build_json(b, owners.get(b.project_id)), "progress": dashboard.progress(b, log_path(b.id))}
                       for b in active],
            "failed": [_build_json(b, owners.get(b.project_id)) for b in failed],
            "recent": [_build_json(b, owners.get(b.project_id)) for b in recent],
            "releases": [_build_json(b, owners.get(b.project_id)) for b in releases],
            "security": security,
            "updates": {"available": updates, "checked_at": max(checked) if checked else None,
                        "checked": len(checked)},
            "models": {"count": models[0] or 0, "bytes": int(models[1] or 0)},
            "disk": store["disk"],
            "storage": store,
            "activity": events,
        }
