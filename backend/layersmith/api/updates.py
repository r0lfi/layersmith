"""Base image updates: check upstream digests, then rebuild the images whose base moved."""

from fastapi import APIRouter, Depends, HTTPException
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import select

from layersmith.api.builds import _build_json
from layersmith.api.common import get_state
from layersmith.api.projects import latest_builds, queue_build
from layersmith.models import Project
from layersmith.services import updates

router = APIRouter(prefix="/api")

#: One request checks or rebuilds at most this many images, so a click cannot
#: queue an unbounded amount of work.
MAX_PROJECTS = 100


class SelectionIn(BaseModel):
    #: Projects to act on; empty means every project (check only).
    project_ids: list[str] = Field(default_factory=list, max_length=MAX_PROJECTS)
    #: Recorded on each build: a newer base image, or fixes for scanner findings.
    reason: Literal["base_update", "security"] = "base_update"


@router.post("/updates/check")
def check_updates(payload: SelectionIn, state=Depends(get_state)):
    """Ask each base image's registry for its current digest; record and return the answers."""
    with state["session_factory"]() as session:
        query = select(Project).where(Project.deleted_at.is_(None)).order_by(Project.name)
        if payload.project_ids:
            query = query.where(Project.id.in_(payload.project_ids))
        projects = session.scalars(query.limit(MAX_PROJECTS)).all()
        _, ready = latest_builds(session)
        results = [updates.check(p, ready[p.id].base_digest if p.id in ready else None) for p in projects]
        session.commit()
    return {"results": results, "updates": sum(1 for r in results if r["update_available"])}


@router.post("/updates/rebuild", status_code=202)
def rebuild(payload: SelectionIn, state=Depends(get_state)):
    """Queue a new version of each selected image; each build pulls the current base and is scanned as usual.

    Every build is a new immutable version: nothing that exists is overwritten.
    One image that cannot be queued (already building, invalid) does not stop the others.
    """
    if not payload.project_ids:
        raise HTTPException(422, "Select the images to rebuild")
    service = state["build_service"]
    queued, refused = [], []
    with state["session_factory"]() as session:
        for project_id in payload.project_ids:
            project = session.get(Project, project_id)
            if project is None or project.deleted_at:
                refused.append({"project_id": project_id, "error": "Project not found"})
                continue
            try:
                build = queue_build(session, project, None, payload.reason)
            except HTTPException as exc:
                refused.append({"project_id": project_id, "name": project.name, "error": exc.detail})
                continue
            queued.append(_build_json(build, project))
    for build in queued:
        service.enqueue(build["id"])
    return {"queued": queued, "refused": refused}
