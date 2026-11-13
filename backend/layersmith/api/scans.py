"""Security scans of a build: start, list, findings and the SBOM."""

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy import func, select

from layersmith import config, scanners
from layersmith.api.common import _load_build, _safe_download, get_state
from layersmith.models import Scan, ScanFinding
from layersmith.services.scanning import ScanError, finding_row, summarise

router = APIRouter(prefix="/api")


class ScanIn(BaseModel):
    kinds: list[str] | None = None

@router.post("/builds/{build_id}/scan", status_code=202)
def start_scan(build_id: str, payload: ScanIn | None = None, state=Depends(get_state)):
    """Scan, or rescan, the image this build produced."""
    service = state["scan_service"]
    with state["session_factory"]() as session:
        _load_build(session, build_id)
    try:
        # A rescan is just a later scan; the history keeps them apart by time.
        scan_id = service.create(build_id, reason="manual", kinds=(payload.kinds if payload else None))
    except ScanError as exc:
        raise HTTPException(422, str(exc))
    service.enqueue(scan_id)
    with state["session_factory"]() as session:
        return summarise(session.get(Scan, scan_id))

@router.get("/builds/{build_id}/scans")
def build_scans(build_id: str, state=Depends(get_state)):
    """Every scan of this build, newest first: the image's scan history."""
    with state["session_factory"]() as session:
        scans = session.scalars(
            select(Scan).where(Scan.build_id == build_id).order_by(Scan.created_at.desc())
        ).all()
        return [summarise(scan) for scan in scans]

#: A base image can carry thousands of findings, which is a table no one
#: reads and a page that struggles to render. The worst are returned first
#: and the response says how many were left out.
FINDING_LIMIT = 500

@router.get("/scans/{scan_id}")
def get_scan(scan_id: str, kind: str | None = None, severity: str | None = None,
             limit: int = FINDING_LIMIT, state=Depends(get_state)):
    limit = max(1, min(limit, 5000))
    with state["session_factory"]() as session:
        scan = session.get(Scan, scan_id)
        if scan is None:
            raise HTTPException(404, "Scan not found")
        query = select(ScanFinding).where(ScanFinding.scan_id == scan_id)
        if kind:
            query = query.where(ScanFinding.kind == kind)
        if severity:
            query = query.where(ScanFinding.severity == severity.lower())
        findings = list(session.scalars(query).all())
        order = {level: index for index, level in enumerate(scanners.SEVERITIES)}
        findings.sort(key=lambda row: (order.get(row.severity, 99), row.package_name or "", row.identifier))
        return {**summarise(scan), "finding_total": len(findings), "finding_limit": limit,
                "findings": [finding_row(row) for row in findings[:limit]]}

@router.get("/scans/{scan_id}/sbom")
def get_sbom(scan_id: str, state=Depends(get_state)):
    """The SBOM as a file, in the format the scanner produced."""
    with state["session_factory"]() as session:
        scan = session.get(Scan, scan_id)
        if scan is None or not scan.sbom_path:
            raise HTTPException(404, "This scan has no SBOM")
        path = _safe_download(scan.sbom_path, [Path(config.settings().scan_dir)])
        return FileResponse(path, media_type="application/json",
                            filename=f"sbom-{scan.id}.{scan.sbom_format or 'json'}.json")

def _has_completed_scan(session, build_id: str) -> bool:
    return session.scalar(select(func.count()).select_from(Scan)
                          .where(Scan.build_id == build_id, Scan.state == "completed")) > 0
