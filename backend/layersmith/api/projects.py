"""Projects: create, import, edit, clone, delete, start a build; uploads and the Containerfile preview."""

import hashlib
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from layersmith import config
from layersmith.aiml import catalog as aiml_catalog
from layersmith.aiml import lint as aiml_lint
from layersmith.aiml import recipes as aiml_recipes
from layersmith.api.builds import _build_json
from layersmith.api.common import _load_project, get_state
from layersmith.core import catalog
from layersmith.core import containerfile as cf
from layersmith.core.spec import (
    NAME_RE, REPOSITORY_RE, VERSION_RE, InvalidSpec, check, image_ref, next_patch, parse_reference, validate_spec,
    version_key,
)
from layersmith.models import ACTIVE_STATES, Blob, Build, Project, Scan, next_build_number, utcnow
from layersmith.opencode import catalog as opencode_catalog
from layersmith.opencode import recipes as opencode_recipes
from layersmith.openshift import catalog as openshift_catalog
from layersmith.openshift import recipes as openshift_recipes
from layersmith.services.builds import BuildService
from layersmith.training import recipes as training_recipes

router = APIRouter(prefix="/api")


class ProjectIn(BaseModel):
    name: str
    description: str = ""
    repository: str | None = None
    template: str = "Custom"
    mode: str = "gui"
    spec: dict = Field(default_factory=dict)
    containerfile: str = ""

class BuildIn(BaseModel):
    version: str | None = None
    reason: str = "build"

class ImportIn(BaseModel):
    name: str
    description: str = ""
    containerfile: str

class CloneIn(BaseModel):
    name: str

def _project_json(project: Project, builds: list[Build] | None = None) -> dict:
    data = {
        "id": project.id, "name": project.name, "description": project.description,
        "repository": project.repository, "template": project.template, "mode": project.mode,
        "spec": project.spec, "containerfile": project.containerfile, "next_version": project.next_version,
        "base_image": project.base_image, "base_digest": project.base_digest,
        "base_upstream_digest": project.base_upstream_digest,
        "base_update_available": project.base_update_available,
        "base_checked_at": project.base_checked_at,
        "created_at": project.created_at, "updated_at": project.updated_at,
    }
    if builds is not None:
        data["builds"] = [_build_json(b) for b in builds]
    return data

def _free_name(session, name: str) -> None:
    """Give up a deleted project's claim on a name.

    Deleting keeps the row so its builds stay listed, but projects.name is
    unique in the database: without this, re-creating a deleted project's
    name failed on the constraint with a 500. The deleted row is renamed to
    name~<id>, which no new project can be called (NAME_RE has no "~").
    """
    for project in session.scalars(select(Project).where(Project.name == name, Project.deleted_at.isnot(None))):
        project.name = f"{name[:54]}~{project.id[:8]}"
    session.flush()

def _prepare_spec(payload_spec: dict, template: str) -> dict:
    """Merge a template's fragment under the user's own choices, then validate."""
    fragment = catalog.TEMPLATES_BY_NAME.get(template, {}).get("spec", {})
    merged = {**fragment, **payload_spec}
    for key in ("presets", "packages", "tests"):
        if key in fragment and key in payload_spec:
            merged[key] = list(dict.fromkeys([*fragment[key], *payload_spec[key]]))
    return validate_spec(merged)

def _lint_ai_containerfile(payload: "ProjectIn") -> None:
    """A hand-written Containerfile of an AI/ML project must not carry credentials or disable isolation."""
    if payload.template in aiml_catalog.TEMPLATE_NAMES.values():
        errors = aiml_lint.lint(payload.containerfile)["errors"]
        if errors:
            raise InvalidSpec("; ".join(errors[:5]))

def _brief(build: Build | None) -> dict | None:
    if build is None:
        return None
    return {"id": build.id, "number": build.number, "version": build.version, "status": build.status,
            "architecture": build.architecture, "image_size": build.image_size, "image_digest": build.image_digest,
            "base_digest": build.base_digest, "finished_at": build.finished_at, "created_at": build.created_at}

def latest_builds(session) -> tuple[dict, dict]:
    """Per project: its newest build, and its newest ready build (the image in use)."""
    latest, ready = {}, {}
    for build in session.scalars(select(Build).order_by(Build.number.desc())):
        latest.setdefault(build.project_id, build)
        if build.status == "ready":
            ready.setdefault(build.project_id, build)
    return latest, ready

def latest_scans(session, build_ids) -> dict:
    """Per build: its newest scan, as a short summary (state, severity counts, SBOM)."""
    out = {}
    if not build_ids:
        return out
    for scan in session.scalars(select(Scan).where(Scan.build_id.in_(list(build_ids)))
                                .order_by(Scan.created_at.desc())):
        if scan.build_id in out:
            continue
        vulns = (scan.counts or {}).get("vulnerability", {})
        out[scan.build_id] = {"id": scan.id, "state": scan.state, "total": scan.total,
                              "severity": {level: vulns.get(level, 0)
                                           for level in ("critical", "high", "medium", "low", "unknown")},
                              "sbom": bool(scan.sbom_format), "finished_at": scan.finished_at}
    return out

@router.get("/projects")
def list_projects(state=Depends(get_state)):
    with state["session_factory"]() as session:
        projects = session.scalars(
            select(Project).where(Project.deleted_at.is_(None)).order_by(Project.name)).all()
        counts = dict(session.execute(select(Build.project_id, func.count()).group_by(Build.project_id)).all())
        latest, ready = latest_builds(session)
        scans = latest_scans(session, [b.id for b in ready.values()])
        return [{**_project_json(p), "build_count": counts.get(p.id, 0),
                 "latest_build": _brief(latest.get(p.id)), "image": _brief(ready.get(p.id)),
                 "scan": scans.get(ready[p.id].id) if p.id in ready else None}
                for p in projects]

@router.post("/projects", status_code=201)
def create_project(payload: ProjectIn, state=Depends(get_state)):
    try:
        name = check(NAME_RE, payload.name, "project name")
        repository = check(REPOSITORY_RE,
                           payload.repository or f"{config.settings().default_namespace}/{name}", "repository")
        if payload.mode == "gui":
            spec = _prepare_spec(payload.spec, payload.template)
            containerfile_text = ""
            base_image = spec["base"]["source"]
        else:
            _lint_ai_containerfile(payload)
            bases = cf.bases(payload.containerfile)
            if not bases:
                raise InvalidSpec("The Containerfile has no FROM line to build from")
            spec, containerfile_text = {}, payload.containerfile
            base_image = parse_reference(bases[0])["source"]
    except InvalidSpec as exc:
        raise HTTPException(422, str(exc))

    with state["session_factory"]() as session:
        if session.scalar(select(Project).where(Project.name == name, Project.deleted_at.is_(None))):
            raise HTTPException(409, f"A project named {name} already exists")
        _free_name(session, name)
        project = Project(name=name, description=payload.description[:2000], repository=repository,
                          template=payload.template, mode=payload.mode, spec=spec,
                          containerfile=containerfile_text, base_image=base_image)
        session.add(project)
        session.commit()
        return _project_json(project)

@router.post("/projects/import", status_code=201)
def import_containerfile(payload: ImportIn, state=Depends(get_state)):
    """Advanced mode from a pasted or uploaded Dockerfile/Containerfile."""
    return create_project(ProjectIn(name=payload.name, description=payload.description, mode="advanced",
                                    template="Custom", containerfile=payload.containerfile), state)

@router.get("/projects/{project_id}")
def get_project(project_id: str, state=Depends(get_state)):
    with state["session_factory"]() as session:
        project = _load_project(session, project_id)
        builds = session.scalars(
            select(Build).where(Build.project_id == project_id).order_by(Build.number.desc())).all()
        data = _project_json(project, builds)
        if project.mode == "gui" and project.spec:
            try:
                text, packages, warnings = cf.generate({"name": project.name, "description": project.description},
                                                       project.spec, base_digest=project.base_digest)
            except InvalidSpec as exc:  # a saved recipe this version no longer offers
                text, packages, warnings = "", [], [str(exc)]
            data["containerfile"] = text
            data["packages"] = packages
            data["warnings"] = warnings
            if project.spec.get("aiml"):
                try:
                    data["aiml"] = aiml_recipes.resolve(project.spec["aiml"])
                except aiml_catalog.AimlError:
                    data["aiml"] = None
            if project.spec.get("openshift"):
                try:
                    data["openshift"] = openshift_recipes.resolve(project.spec["openshift"])
                except openshift_catalog.OpenShiftError:
                    data["openshift"] = None
            if project.spec.get("opencode"):
                try:
                    data["opencode"] = opencode_recipes.resolve(project.spec["opencode"])
                except opencode_catalog.OpencodeError:
                    data["opencode"] = None
            if project.spec.get("training"):
                try:
                    data["training"] = training_recipes.resolve(project.spec["training"],
                                                                project.spec.get("architecture"))
                except InvalidSpec:
                    data["training"] = None
        return data

@router.put("/projects/{project_id}")
def update_project(project_id: str, payload: ProjectIn, state=Depends(get_state)):
    with state["session_factory"]() as session:
        project = _load_project(session, project_id)
        try:
            project.description = payload.description[:2000]
            project.mode = payload.mode
            if payload.mode == "gui":
                project.spec = _prepare_spec(payload.spec, payload.template)
                project.base_image = project.spec["base"]["source"]
            else:
                _lint_ai_containerfile(payload)
                bases = cf.bases(payload.containerfile)
                if not bases:
                    raise InvalidSpec("The Containerfile has no FROM line to build from")
                project.containerfile = payload.containerfile
                project.base_image = parse_reference(bases[0])["source"]
            if payload.repository:
                project.repository = check(REPOSITORY_RE, payload.repository, "repository")
        except InvalidSpec as exc:
            raise HTTPException(422, str(exc))
        session.commit()
        return _project_json(project)

@router.post("/projects/{project_id}/clone", status_code=201)
def clone_project(project_id: str, payload: CloneIn, state=Depends(get_state)):
    with state["session_factory"]() as session:
        source = _load_project(session, project_id)
        try:
            name = check(NAME_RE, payload.name, "project name")
        except InvalidSpec as exc:
            raise HTTPException(422, str(exc))
        if session.scalar(select(Project).where(Project.name == name, Project.deleted_at.is_(None))):
            raise HTTPException(409, f"A project named {name} already exists")
        _free_name(session, name)
        clone = Project(name=name, description=source.description, template=source.template, mode=source.mode,
                        spec=dict(source.spec or {}), containerfile=source.containerfile,
                        repository=f"{source.repository.rsplit('/', 1)[0]}/{name}"
                        if "/" in source.repository else name,
                        base_image=source.base_image)
        session.add(clone)
        session.commit()
        return _project_json(clone)

@router.delete("/projects/{project_id}", status_code=204)
def delete_project(project_id: str, state=Depends(get_state)):
    with state["session_factory"]() as session:
        project = _load_project(session, project_id)
        project.deleted_at = utcnow()
        session.commit()

def queue_build(session, project: Project, version: str | None, reason: str) -> Build:
    """Create a queued build of the project's current definition; raises HTTPException when it cannot."""
    try:
        version = check(VERSION_RE, version or project.next_version, "version")
        reference = image_ref(project.repository, version)
    except InvalidSpec as exc:
        raise HTTPException(422, str(exc))
    if session.scalar(select(Build).where(Build.project_id == project.id, Build.version == version)):
        raise HTTPException(409, f"Version {version} has already been built. Versions are never overwritten.")
    if session.scalar(select(func.count()).select_from(Build)
                      .where(Build.project_id == project.id, Build.status.in_(ACTIVE_STATES))):
        raise HTTPException(409, "A build for this project is already running")

    build = Build(project_id=project.id, number=next_build_number(session), version=version,
                  reason=reason, mode=project.mode, spec=dict(project.spec or {}),
                  containerfile=project.containerfile, base_image=project.base_image,
                  architecture=(project.spec or {}).get("architecture",
                                                        config.settings().default_architecture),
                  image_ref=reference, files=(project.spec or {}).get("files", []))
    session.add(build)
    # Only move the suggestion forward: building an older version
    # explicitly must not rewind it.
    if version_key(next_patch(version)) > version_key(project.next_version):
        project.next_version = next_patch(version)
    try:
        session.commit()
    except IntegrityError:
        # Two requests raced past the checks above; the unique constraints
        # on (project, version) and build number are the real guard.
        session.rollback()
        raise HTTPException(409, f"Version {version} is already being built")
    return build

@router.post("/projects/{project_id}/builds", status_code=202)
def start_build(project_id: str, payload: BuildIn, state=Depends(get_state)):
    service: BuildService = state["build_service"]
    with state["session_factory"]() as session:
        project = _load_project(session, project_id)
        build = queue_build(session, project, payload.version, payload.reason)
        build_id, payload_out = build.id, _build_json(build, project)

    service.enqueue(build_id)
    return payload_out

@router.post("/uploads", status_code=201)
async def upload(file: UploadFile = File(...), state=Depends(get_state)):
    """Content-addressed upload: the checksum is the identity used in specs."""
    settings = config.settings()
    digest = hashlib.sha256()
    size = 0
    # uuid, not a timestamp: two uploads in the same microsecond would share a
    # name. The file is removed on any failure, including a dropped request.
    temporary = Path(settings.tmp_dir) / f"upload-{uuid.uuid4()}"
    try:
        with open(temporary, "wb") as handle:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > settings.max_upload_bytes:
                    raise HTTPException(413,
                                        f"File is larger than {settings.max_upload_bytes // (1024 * 1024)} MiB")
                digest.update(chunk)
                handle.write(chunk)
        checksum = digest.hexdigest()
        temporary.replace(Path(settings.upload_dir) / checksum)
    finally:
        temporary.unlink(missing_ok=True)

    with state["session_factory"]() as session:
        if session.get(Blob, checksum) is None:
            session.add(Blob(sha256=checksum, filename=Path(file.filename or "file").name[:255], size=size))
            session.commit()
    return {"sha256": checksum, "filename": Path(file.filename or "file").name, "size": size}

@router.post("/preview")
def preview(payload: ProjectIn):
    """Containerfile preview for the wizard's review step; nothing is stored."""
    try:
        spec = _prepare_spec(payload.spec, payload.template)
        text, packages, warnings = cf.generate({"name": payload.name or "image", "description": payload.description},
                                               spec)
    except InvalidSpec as exc:
        raise HTTPException(422, str(exc))
    return {"containerfile": text, "packages": packages, "warnings": warnings, "spec": spec}
