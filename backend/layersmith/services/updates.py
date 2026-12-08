"""Is there a newer base image upstream? Compare a registry's current digest with the one last built on.

Read-only and anonymous: one HEAD request per image to the registry's v2 API
(plus the public pull token most registries hand out), through
airgap.guard.check_outbound like every other outbound request. Nothing is
pulled; the rebuild itself pulls the new base as any build does.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from datetime import datetime, timezone

from layersmith.airgap import guard

TIMEOUT = 8
#: Index and manifest types, so the digest is the one a pull by tag records
#: (Docker's RepoDigests, Podman's Digest): the index for a multi-arch image.
ACCEPT = ", ".join([
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
])
_CHALLENGE = re.compile(r'(\w+)="([^"]*)"')


class UpdateCheckError(RuntimeError):
    """The registry could not answer; the message is for the user."""


def split_reference(reference: str) -> tuple[str, str, str]:
    """registry, repository, tag of an image reference; docker.io names get their implied parts."""
    name, _, tag = reference.rpartition(":") if ":" in reference.rsplit("/", 1)[-1] else (reference, "", "latest")
    first, _, rest = name.partition("/")
    if not rest or ("." not in first and ":" not in first and first != "localhost"):
        first, rest = "docker.io", name
    if first == "docker.io":
        first = "registry-1.docker.io"
        if "/" not in rest:
            rest = f"library/{rest}"
    return first, rest, tag or "latest"


def _request(url: str, method: str = "GET", token: str | None = None):
    guard.check_outbound(url, "the base image update check")
    headers = {"Accept": ACCEPT, "User-Agent": "LayerSmith"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return _urlopen(urllib.request.Request(url, headers=headers, method=method), timeout=TIMEOUT)


def _urlopen(request, timeout):
    """urlopen whose redirects pass the outbound guard too."""
    return guard.opener("the base image update check").open(request, timeout=timeout)


def _token(challenge: str, repository: str) -> str:
    """The anonymous pull token a Bearer challenge points at."""
    if not challenge.lower().startswith("bearer "):
        raise UpdateCheckError("the registry wants credentials; only anonymous checks are supported")
    params = dict(_CHALLENGE.findall(challenge))
    if "realm" not in params:
        raise UpdateCheckError("the registry's login challenge names no token service")
    query = f"service={params.get('service', '')}&scope={params.get('scope') or f'repository:{repository}:pull'}"
    with _request(f"{params['realm']}?{query}") as response:
        body = json.loads(response.read(1024 * 1024))
    token = body.get("token") or body.get("access_token")
    if not token:
        raise UpdateCheckError("the registry returned no pull token")
    return token


def upstream_digest(reference: str) -> str:
    """The digest the registry serves for this tag right now."""
    registry, repository, tag = split_reference(reference)
    url = f"https://{registry}/v2/{repository}/manifests/{tag}"
    token = None
    for _ in range(2):
        try:
            with _request(url, "HEAD", token) as response:
                digest = response.headers.get("Docker-Content-Digest")
            if not digest:
                raise UpdateCheckError(f"{registry} did not report a digest for {repository}:{tag}")
            return digest
        except urllib.error.HTTPError as exc:
            if exc.code == 401 and token is None:
                token = _token(exc.headers.get("WWW-Authenticate", ""), repository)
                continue
            if exc.code == 404:
                raise UpdateCheckError(f"{repository}:{tag} no longer exists on {registry}")
            raise UpdateCheckError(f"{registry} answered HTTP {exc.code}")
    raise UpdateCheckError(f"{registry} refused the anonymous pull token")


def check(project, built_digest: str | None) -> dict:
    """Check one project's base image and record the answer on the project.

    `built_digest` is the base digest of the project's newest successful build:
    that is what the image in use was built on.
    """
    reference = project.base_image or ""
    result = {"project_id": project.id, "name": project.name, "base_image": reference,
              "built_digest": built_digest, "upstream_digest": None, "update_available": False,
              "status": "unknown", "detail": ""}
    if not reference:
        result["detail"] = "No base image recorded"
        return result
    if "@" in reference:
        result.update(status="pinned", detail="Pinned by digest: it changes only when the recipe does")
        return result
    if not built_digest:
        result["detail"] = "Not built yet, so there is nothing to compare"
        return result
    try:
        digest = upstream_digest(reference)
    except (UpdateCheckError, guard.ExternalAccessRefused) as exc:
        result.update(status="error", detail=str(exc))
        return result
    except (urllib.error.URLError, OSError, ValueError) as exc:
        result.update(status="error", detail=f"Could not reach the registry: {getattr(exc, 'reason', exc)}")
        return result
    project.base_upstream_digest = digest
    project.base_digest = built_digest
    project.base_checked_at = datetime.now(timezone.utc)
    result["upstream_digest"] = digest
    if built_digest:
        result["update_available"] = digest != built_digest
        result["status"] = "update" if result["update_available"] else "current"
        result["detail"] = "A newer base image is available" if result["update_available"] else "Up to date"
    return result
