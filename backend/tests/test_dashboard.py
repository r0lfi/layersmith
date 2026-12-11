"""The dashboard: security split by fix, build progress, one activity list, storage by category and thresholds."""

from datetime import datetime, timedelta, timezone

from layersmith.models import Build, Project, Scan, ScanFinding
from layersmith.services import dashboard
from tests.test_api import client, run_pending_build  # noqa: F401  (fixture)


def _project(client, name="net"):
    return client.post("/api/projects", json={
        "name": name, "template": "Minimal", "spec": {"base": {"distribution": "Debian", "version": "13"}}}).json()


def _ready(client, project):
    build = client.post(f"/api/projects/{project['id']}/builds", json={}).json()
    run_pending_build(client, build["id"])
    return build


def _scan(client, build_id, critical=0, high=0, fixable=None, when=None):
    """A completed scan with `critical`/`high` findings; `fixable` says how many of each have a fixed version."""
    fixable = dict(fixable or {})
    with client.state["session_factory"]() as session:
        scan = Scan(build_id=build_id, state="completed", scanner="trivy", total=critical + high,
                    counts={"vulnerability": {"critical": critical, "high": high}},
                    finished_at=when or datetime.now(timezone.utc))
        session.add(scan)
        session.flush()
        for index, severity in enumerate(["critical"] * critical + ["high"] * high):
            has_fix = fixable.get(severity, 0) > 0
            fixable[severity] = fixable.get(severity, 0) - 1
            session.add(ScanFinding(scan_id=scan.id, kind="vulnerability", severity=severity,
                                    identifier=f"CVE-2026-{index:04d}", package_name="pkg",
                                    fixed_version="2.0" if has_fix else None))
        session.commit()
        return scan.id


def test_security_splits_fixable_findings_and_lists_unscanned_images(client):  # noqa: F811
    scanned = _ready(client, _project(client, "scanned"))
    _ready(client, _project(client, "waiting"))
    when = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
    _scan(client, scanned["id"], critical=2, high=3, fixable={"critical": 1, "high": 2}, when=when)

    security = client.get("/api/stats").json()["security"]
    assert security["in_use"] == 2 and security["scanned"] == 1 and security["unscanned"] == 1
    assert (security["critical"], security["high"]) == (2, 3)
    assert security["fixable"] == {"critical": 1, "high": 2}
    assert security["last_scan_at"].startswith("2026-12-01T12:00")
    image = security["images"][0]
    assert (image["name"], image["fixable_critical"], image["fixable_high"]) == ("scanned", 1, 2)
    assert image["previous"] is None
    # An image without a scan is never shown as healthy: it waits, by name.
    assert [row["name"] for row in security["awaiting"]] == ["waiting"]


def test_security_trend_compares_with_the_previous_scanned_release(client):  # noqa: F811
    project = _project(client)
    first = _ready(client, project)
    _scan(client, first["id"], critical=1, high=4)
    second = _ready(client, project)
    _scan(client, second["id"], high=2)

    image = client.get("/api/stats").json()["security"]["images"][0]
    assert image["build_id"] == second["id"]
    assert image["previous"] == {"version": first["version"], "severe": 5}


def test_running_build_reports_stage_and_containerfile_step(client):  # noqa: F811
    project = _project(client)
    build = client.post(f"/api/projects/{project['id']}/builds", json={}).json()
    with client.state["session_factory"]() as session:
        row = session.get(Build, build["id"])
        row.status = "building"
        session.commit()
        log = client.state["build_service"].log_path(build["id"])
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text("STEP 1/6: FROM debian\nSTEP 3/6: RUN apt-get install\nSetting up curl ...\n")
        progress = dashboard.progress(session.get(Build, build["id"]), log)
    assert progress == {"stage": "Building", "step": 3, "steps": 6, "last_line": "Setting up curl ..."}

    active = client.get("/api/stats").json()["active"][0]
    assert active["progress"]["step"] == 3


def test_progress_without_a_log_still_names_the_stage(tmp_path):
    progress = dashboard.progress(Build(status="pulling"), tmp_path / "missing.log")
    assert progress == {"stage": "Pulling the base image", "step": None, "steps": None, "last_line": None}


def test_activity_merges_releases_failures_scans_and_update_checks(client):  # noqa: F811
    project = _project(client)
    build = _ready(client, project)
    _scan(client, build["id"], critical=1)
    with client.state["session_factory"]() as session:
        row = session.get(Project, project["id"])
        row.base_checked_at = datetime.now(timezone.utc) + timedelta(seconds=5)
        row.base_digest, row.base_upstream_digest = "sha256:" + "a" * 64, "sha256:" + "b" * 64
        session.commit()

    events = client.get("/api/stats").json()["activity"]
    kinds = [event["kind"] for event in events]
    assert kinds[0] == "update" and events[0]["status"] == "update"
    assert {"release", "security"} <= set(kinds)
    release = next(event for event in events if event["kind"] == "release")
    assert release["link"] == f"/builds/{build['id']}" and release["number"] == build["number"]
    scan = next(event for event in events if event["kind"] == "security")
    assert scan["critical"] == 1 and scan["link"].endswith("#security")


def test_storage_reports_categories_level_and_thresholds(client):  # noqa: F811
    _ready(client, _project(client))
    storage = client.get("/api/stats").json()["storage"]
    assert storage["thresholds"] == dashboard.DEFAULT_THRESHOLDS
    ids = [category["id"] for category in storage["categories"]]
    assert ids == ["archives", "airgap", "models", "cache"]
    assert storage["categories"][0]["bytes"] > 0
    assert 0 <= storage["percent"] <= 100 and storage["level"] in ("ok", "warn", "high", "critical")
    assert storage["other"] is None or storage["other"] >= 0


def test_thresholds_are_validated_and_kept(client):  # noqa: F811
    assert client.put("/api/settings/storage-thresholds", json={"warn": 90, "high": 80, "critical": 95}).status_code == 422
    assert client.put("/api/settings/storage-thresholds", json={"warn": 0, "high": 80, "critical": 95}).status_code == 422
    saved = client.put("/api/settings/storage-thresholds", json={"warn": 70, "high": 85, "critical": 97})
    assert saved.status_code == 200 and saved.json() == {"warn": 70, "high": 85, "critical": 97}
    assert client.get("/api/settings/storage-thresholds").json() == {"warn": 70, "high": 85, "critical": 97}
    assert client.get("/api/stats").json()["storage"]["thresholds"]["warn"] == 70


def test_level_follows_the_thresholds():
    limits = {"warn": 80, "high": 90, "critical": 95}
    assert [dashboard.level(value, limits) for value in (None, 10, 80, 92, 99)] == [None, "ok", "warn", "high", "critical"]


def test_security_rebuild_is_recorded_as_such(client):  # noqa: F811
    project = _project(client)
    _ready(client, project)
    queued = client.post("/api/updates/rebuild", json={"project_ids": [project["id"]], "reason": "security"}).json()
    assert queued["queued"][0]["reason"] == "security"
    assert client.post("/api/updates/rebuild", json={"project_ids": [project["id"]], "reason": "other"}).status_code == 422


def test_stored_builds_lists_only_builds_with_files(client):  # noqa: F811
    project = _project(client)
    kept = _ready(client, project)
    client.post(f"/api/projects/{project['id']}/builds", json={})  # queued: nothing stored yet
    ids = [b["id"] for b in client.get("/api/builds?stored=true&limit=2000").json()]
    assert ids == [kept["id"]]
