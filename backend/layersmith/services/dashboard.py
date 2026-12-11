"""The dashboard's summaries, from recorded data only.

Nothing here is estimated or simulated: a figure the server cannot measure is
None, and the UI shows it as not known rather than as zero or healthy.
"""

import os
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import func, select

from layersmith.models import Build, Scan, ScanFinding, Setting

THRESHOLD_KEY = "storage_thresholds"
DEFAULT_THRESHOLDS = {"warn": 80, "high": 90, "critical": 95}

_STEP = re.compile(r"\bSTEP (\d+)/(\d+)", re.I)
_STAGE_LABELS = {
    "queued": "Waiting in the queue", "preparing": "Preparing the build context", "pulling": "Pulling the base image",
    "building": "Building", "testing": "Running checks in the image", "exporting": "Exporting the archive",
}


# ------------------------------------------------------------------ thresholds

class ThresholdError(ValueError):
    """A threshold set the administrator should correct."""


def thresholds(session) -> dict:
    row = session.get(Setting, THRESHOLD_KEY)
    stored = dict(row.value or {}) if row else {}
    return {key: int(stored.get(key, default)) for key, default in DEFAULT_THRESHOLDS.items()}


def save_thresholds(session, values: dict) -> dict:
    try:
        warn, high, critical = (int(values[key]) for key in ("warn", "high", "critical"))
    except (KeyError, TypeError, ValueError):
        raise ThresholdError("warn, high and critical must be whole percentages")
    if not 1 <= warn < high < critical <= 99:
        raise ThresholdError("Thresholds must rise: 1 <= warn < high < critical <= 99")
    stored = {"warn": warn, "high": high, "critical": critical}
    row = session.get(Setting, THRESHOLD_KEY)
    if row is None:
        session.add(Setting(key=THRESHOLD_KEY, value=stored))
    else:
        row.value = stored
    session.commit()
    return stored


def level(percent: float | None, limits: dict) -> str | None:
    """ok, warn, high or critical for a used-percentage; None when it is not known."""
    if percent is None:
        return None
    for name in ("critical", "high", "warn"):
        if percent >= limits[name]:
            return name
    return "ok"


# ------------------------------------------------------------------ security

def security(session, live: dict, in_use: dict, scans: dict, ready_history: dict) -> dict:
    """Coverage, severity totals split by whether a fix exists, and the images that need attention.

    `ready_history` maps a project to its ready builds, newest first; the
    previous one gives the trend for an image when it was scanned too.
    """
    from layersmith.api.projects import latest_scans

    out = {"scanned": 0, "unscanned": 0, "in_use": len(in_use), "critical": 0, "high": 0,
           "fixable": {"critical": 0, "high": 0}, "last_scan_at": None, "images": [], "awaiting": [], "clean": []}
    completed = {}
    for pid, build in in_use.items():
        scan = scans.get(build.id)
        if not scan or scan["state"] != "completed":
            out["unscanned"] += 1
            out["awaiting"].append({"project_id": pid, "name": live[pid].name, "build_id": build.id,
                                    "version": build.version, "state": scan["state"] if scan else "not scanned"})
            continue
        completed[pid] = (build, scan)
        out["scanned"] += 1
        out["critical"] += scan["severity"]["critical"]
        out["high"] += scan["severity"]["high"]
        finished = scan.get("finished_at")
        if finished and (out["last_scan_at"] is None or finished > out["last_scan_at"]):
            out["last_scan_at"] = finished

    fixable = {}
    scan_ids = [scan["id"] for _, scan in completed.values()]
    if scan_ids:
        rows = session.execute(
            select(ScanFinding.scan_id, ScanFinding.severity, func.count())
            .where(ScanFinding.scan_id.in_(scan_ids), ScanFinding.kind == "vulnerability",
                   ScanFinding.severity.in_(("critical", "high")),
                   ScanFinding.fixed_version.isnot(None), ScanFinding.fixed_version != "")
            .group_by(ScanFinding.scan_id, ScanFinding.severity)).all()
        for scan_id, severity, count in rows:
            fixable.setdefault(scan_id, {})[severity] = count

    # The previous ready build of each image, for a trend when both were scanned.
    previous_builds = {pid: history[1] for pid, history in ready_history.items()
                       if pid in completed and len(history) > 1}
    previous_scans = latest_scans(session, [b.id for b in previous_builds.values()])

    for pid, (build, scan) in completed.items():
        fix = fixable.get(scan["id"], {})
        out["fixable"]["critical"] += fix.get("critical", 0)
        out["fixable"]["high"] += fix.get("high", 0)
        severe = scan["severity"]["critical"] + scan["severity"]["high"]
        if not severe:
            out["clean"].append({"project_id": pid, "name": live[pid].name, "build_id": build.id,
                                 "version": build.version, "finished_at": scan.get("finished_at"),
                                 **scan["severity"]})
            continue
        before = previous_scans.get(previous_builds[pid].id) if pid in previous_builds else None
        trend = None
        if before and before["state"] == "completed":
            trend = {"version": previous_builds[pid].version,
                     "severe": before["severity"]["critical"] + before["severity"]["high"]}
        out["images"].append({
            "project_id": pid, "name": live[pid].name, "build_id": build.id, "version": build.version,
            "scan_id": scan["id"], "finished_at": scan.get("finished_at"), **scan["severity"],
            "fixable_critical": fix.get("critical", 0), "fixable_high": fix.get("high", 0), "previous": trend,
        })
    out["images"].sort(key=lambda row: (-row["critical"], -row["high"], row["name"]))
    out["awaiting"].sort(key=lambda row: row["name"])
    out["clean"].sort(key=lambda row: row["name"])
    return out


# ------------------------------------------------------------------ builds

def progress(build: Build, log_path: Path) -> dict:
    """Stage and, when the log shows Containerfile steps, how far the build is.

    Only the end of the log is read, so a long build costs the same as a short one.
    """
    out = {"stage": _STAGE_LABELS.get(build.status, build.status), "step": None, "steps": None, "last_line": None}
    try:
        with open(log_path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - 16384))
            tail = handle.read().decode("utf-8", "replace")
    except OSError:
        return out
    lines = [line.strip() for line in tail.splitlines() if line.strip()]
    if lines:
        out["last_line"] = lines[-1][:200]
    for line in reversed(lines):
        match = _STEP.search(line)
        if match:
            out["step"], out["steps"] = int(match.group(1)), int(match.group(2))
            break
    return out


# ------------------------------------------------------------------ activity

def activity(session, owners: dict, live: dict, limit: int = 20) -> list[dict]:
    """Builds, releases, failures, scans and base image checks as one time-ordered list."""
    events = []
    for build in session.scalars(select(Build).order_by(Build.number.desc()).limit(limit)):
        project = owners.get(build.project_id)
        name = project.name.split("~", 1)[0] if project else "-"
        when = build.finished_at or build.started_at or build.created_at
        kind = {"ready": "release", "failed": "failed", "cancelled": "failed"}.get(build.status, "build")
        events.append({"kind": kind, "at": when, "title": f"{name} {build.version}", "status": build.status,
                       "number": build.number, "image_size": build.image_size if kind == "release" else None,
                       "reason": build.reason, "error": build.error if kind == "failed" else None,
                       "duration_seconds": _duration(build), "link": f"/builds/{build.id}", "build_id": build.id})
    for scan, build in session.execute(
            select(Scan, Build).join(Build, Scan.build_id == Build.id)
            .where(Scan.state.in_(("completed", "failed")))
            .order_by(Scan.finished_at.desc()).limit(limit)).all():
        project = owners.get(build.project_id)
        name = project.name.split("~", 1)[0] if project else "-"
        vulns = (scan.counts or {}).get("vulnerability", {})
        events.append({"kind": "security", "at": scan.finished_at or scan.created_at,
                       "title": f"{name} {build.version}", "status": scan.state,
                       "critical": vulns.get("critical", 0), "high": vulns.get("high", 0),
                       "error": scan.error if scan.state == "failed" else None,
                       "link": f"/builds/{build.id}#security", "build_id": build.id})
    for project in live.values():
        if project.base_checked_at:
            events.append({"kind": "update", "at": project.base_checked_at, "title": project.name,
                           "status": "update" if project.base_update_available else "current",
                           "base_image": project.base_image, "link": f"/projects/{project.id}"})
    events.sort(key=lambda event: _aware(event["at"]), reverse=True)
    return events[:limit * 2]


def _duration(build: Build) -> int | None:
    if build.started_at and build.finished_at:
        return int((_aware(build.finished_at) - _aware(build.started_at)).total_seconds())
    return None


def _aware(value) -> datetime:
    if value is None:
        return datetime.min.replace(tzinfo=timezone.utc)
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


# ------------------------------------------------------------------ storage

def _tree_size(path: Path, budget: int = 20000) -> int | None:
    """Bytes under `path`; None when it has more than `budget` entries (too slow to count on every poll)."""
    total, seen = 0, 0
    stack = [path]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    seen += 1
                    if seen > budget:
                        return None
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except FileNotFoundError:
            continue
        except OSError:
            return None
    return total


def _device(path) -> int | None:
    try:
        return os.stat(path).st_dev
    except OSError:
        return None


def storage(session, settings, archives: int, airgap: int, models: int) -> dict:
    """Usage by category on the data volume, and whether the categories are exclusive parts of it.

    A segmented bar is only honest when every category lives on the volume
    that is measured; models on another mount are listed but not drawn in it.
    """
    limits = thresholds(session)
    disk = None
    try:
        usage = shutil.disk_usage(settings.data_dir)
        disk = {"path": str(settings.data_dir), "total": usage.total, "used": usage.used, "free": usage.free}
    except OSError:
        pass
    volume = _device(settings.data_dir)
    categories = [
        {"id": "archives", "label": "Image archives", "bytes": archives, "path": str(settings.image_dir),
         "link": "/storage#archives"},
        {"id": "airgap", "label": "Air-gap bundles", "bytes": airgap, "path": str(settings.image_dir),
         "link": "/storage#archives"},
        {"id": "models", "label": "AI models", "bytes": models, "path": str(settings.model_dir), "link": "/models"},
        {"id": "cache", "label": "Build workspace", "bytes": _tree_size(Path(settings.build_dir)),
         "path": str(settings.build_dir), "link": None},
    ]
    for category in categories:
        category["on_volume"] = volume is not None and _device(category["path"]) == volume
    other = None
    if disk:
        counted = [c["bytes"] for c in categories if c["on_volume"]]
        if all(value is not None for value in counted):
            other = max(0, disk["used"] - sum(counted))
    percent = round(disk["used"] / disk["total"] * 100, 1) if disk and disk["total"] else None
    return {"disk": disk, "categories": categories, "other": other, "percent": percent,
            "thresholds": limits, "level": level(percent, limits)}


def ready_history(session, project_ids) -> dict:
    """Ready builds per project, newest first (two are enough for a trend)."""
    out = {}
    if not project_ids:
        return out
    for build in session.scalars(select(Build).where(Build.project_id.in_(list(project_ids)),
                                                     Build.status == "ready").order_by(Build.number.desc())):
        history = out.setdefault(build.project_id, [])
        if len(history) < 2:
            history.append(build)
    return out

