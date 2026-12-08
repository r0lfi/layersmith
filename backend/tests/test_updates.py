"""Base image update check, bulk rebuild and the dashboard's figures."""

import io
import urllib.error

import pytest

from layersmith.airgap import guard
from layersmith.services import updates
from tests.test_api import client, run_pending_build  # noqa: F401  (fixture)
from tests.test_builds import DIGEST

NEW = "sha256:" + "f" * 64


@pytest.mark.parametrize("reference, expected", [
    ("docker.io/library/debian:13", ("registry-1.docker.io", "library/debian", "13")),
    ("debian:13", ("registry-1.docker.io", "library/debian", "13")),
    ("rockylinux/rockylinux", ("registry-1.docker.io", "rockylinux/rockylinux", "latest")),
    ("quay.io/fedora/fedora:43", ("quay.io", "fedora/fedora", "43")),
    ("registry.local:5000/team/app", ("registry.local:5000", "team/app", "latest")),
    ("registry.local:5000/team/app:2.1", ("registry.local:5000", "team/app", "2.1")),
])
def test_split_reference(reference, expected):
    assert updates.split_reference(reference) == expected


class FakeResponse(io.BytesIO):
    def __init__(self, body=b"{}", headers=None):
        super().__init__(body)
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_upstream_digest_follows_the_anonymous_token_challenge(monkeypatch):
    seen = []

    def fake_urlopen(request, timeout):
        seen.append((request.get_method(), request.full_url, request.headers.get("Authorization")))
        if request.full_url.startswith("https://auth.example/token"):
            assert "scope=repository:library/debian:pull" in request.full_url
            return FakeResponse(b'{"token": "abc"}')
        if request.headers.get("Authorization") != "Bearer abc":
            raise urllib.error.HTTPError(request.full_url, 401, "unauthorized",
                                         {"WWW-Authenticate": 'Bearer realm="https://auth.example/token",'
                                                              'service="registry.docker.io"'}, None)
        return FakeResponse(headers={"Docker-Content-Digest": NEW})

    monkeypatch.setattr(updates, "_urlopen", fake_urlopen)
    assert updates.upstream_digest("debian:13") == NEW
    assert seen[0][0] == "HEAD" and seen[-1] == ("HEAD", "https://registry-1.docker.io/v2/library/debian/manifests/13",
                                                 "Bearer abc")


def test_update_check_respects_strict_airgap(monkeypatch):
    def refuse(url, purpose, policy=None):
        raise guard.ExternalAccessRefused("Strict Air-Gap Mode: no")

    monkeypatch.setattr(updates.guard, "check_outbound", refuse)

    class P:
        id, name, base_image = "p", "p", "debian:13"
        base_upstream_digest = base_digest = base_checked_at = None

    result = updates.check(P(), DIGEST)
    assert result["status"] == "error" and "Strict Air-Gap" in result["detail"]
    assert P.base_checked_at is None  # nothing recorded from a check that did not happen


def _project(client, name="net"):
    return client.post("/api/projects", json={
        "name": name, "template": "Minimal", "spec": {"base": {"distribution": "Debian", "version": "13"}}}).json()


def test_check_then_rebuild_selected_images(client, monkeypatch):
    project = _project(client)
    started = client.post(f"/api/projects/{project['id']}/builds", json={}).json()
    run_pending_build(client, started["id"])
    never_built = _project(client, "fresh")

    monkeypatch.setattr(updates, "upstream_digest", lambda reference: NEW)
    checked = client.post("/api/updates/check", json={}).json()
    rows = {row["name"]: row for row in checked["results"]}
    assert checked["updates"] == 1
    assert rows["net"]["status"] == "update" and rows["net"]["built_digest"] == DIGEST
    assert rows["fresh"]["update_available"] is False

    listed = {p["name"]: p for p in client.get("/api/projects").json()}
    assert listed["net"]["base_update_available"] and listed["net"]["base_checked_at"]
    assert listed["net"]["image"]["version"] == "1.0.0" and listed["fresh"]["image"] is None

    stats = client.get("/api/stats").json()
    assert [u["name"] for u in stats["updates"]["available"]] == ["net"]

    rebuilt = client.post("/api/updates/rebuild",
                          json={"project_ids": [project["id"], never_built["id"], "missing"]}).json()
    assert [b["version"] for b in rebuilt["queued"]] == ["1.0.1", "1.0.0"]
    assert all(b["reason"] == "base_update" for b in rebuilt["queued"])
    assert rebuilt["refused"] == [{"project_id": "missing", "error": "Project not found"}]
    # A second request while those are queued is refused per image, never duplicated.
    again = client.post("/api/updates/rebuild", json={"project_ids": [project["id"]]}).json()
    assert again["queued"] == [] and "already running" in again["refused"][0]["error"]


def test_rebuild_needs_a_selection(client):
    assert client.post("/api/updates/rebuild", json={}).status_code == 422


def test_stats_reports_queue_failures_and_disk(client):
    project = _project(client)
    started = client.post(f"/api/projects/{project['id']}/builds", json={}).json()
    run_pending_build(client, started["id"])
    queued = client.post(f"/api/projects/{project['id']}/builds", json={}).json()

    stats = client.get("/api/stats").json()
    assert stats["queued"] == 1 and stats["running"] == 0
    assert [b["id"] for b in stats["active"]] == [queued["id"]]
    assert [b["id"] for b in stats["releases"]] == [started["id"]]
    assert stats["security"]["unscanned"] == 1 and stats["security"]["scanned"] == 0
    assert stats["disk"]["total"] > 0 and stats["models"] == {"count": 0, "bytes": 0}


def test_redirects_pass_the_outbound_guard(monkeypatch):
    """A registry or mirror cannot hand a request on to a host the guard refuses."""
    import urllib.request

    from layersmith.airgap import guard

    checked = []
    monkeypatch.setattr(guard, "check_outbound", lambda url, purpose, policy=None: checked.append(url) or (
        (_ for _ in ()).throw(guard.ExternalAccessRefused("refused")) if "internet" in url else None))
    handler = next(h for h in guard.opener("test").handlers if isinstance(h, urllib.request.HTTPRedirectHandler))
    request = urllib.request.Request("https://mirror.internal/v2/x")
    assert handler.redirect_request(request, None, 302, "Found", {}, "https://mirror.internal/other") is not None
    with pytest.raises(guard.ExternalAccessRefused):
        handler.redirect_request(request, None, 302, "Found", {}, "https://internet.example/blob")
    assert checked == ["https://mirror.internal/other", "https://internet.example/blob"]
