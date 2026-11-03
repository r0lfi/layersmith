"""Base images in Strict Air-Gap Mode: from the internal registry or local storage, never a public registry.

GuardedBackend wraps the configured build backend. Off strict mode it changes
nothing. In strict mode every pull (base images, the LLM stack's companion
images, AI/ML preflights) goes through `resolve_base`, which:

  1. pulls as asked when the reference already names an internal registry;
  2. uses the image as it is when it is already in local storage (loaded from
     an export package, for instance) - nothing is pulled;
  3. otherwise pulls the internal registry's copy: <registry>/<host>/<path>
     ("host-path" layout, what `skopeo sync`/registry mirrors usually keep) or
     <registry>/<path> ("path" layout), with the same tag and digest;
  4. with no internal registry and no local copy, stops with a message that
     says how to provide the image.

Containerfiles are rewritten the same way (`reference_for`), so FROM and
COPY --from name exactly what was resolved.
"""

from __future__ import annotations

from layersmith.airgap import policy as airgap_policy
from layersmith.backends.base import BuildError

DOCKER_HUB = "docker.io"


def split_reference(reference: str) -> tuple[str, str, str, str]:
    """(registry host, repository path, tag, digest) with Docker Hub's defaults filled in."""
    name, _, digest = reference.partition("@")
    head, _, last = name.rpartition("/")
    tag = ""
    if ":" in last:
        last, tag = last.split(":", 1)
    name = f"{head}/{last}" if head else last
    first = name.split("/", 1)[0]
    if "/" in name and ("." in first or ":" in first or first == "localhost"):
        host, path = name.split("/", 1)
    else:
        host, path = DOCKER_HUB, name if "/" in name else f"library/{name}"
    if host in ("index.docker.io", "registry-1.docker.io"):
        host = DOCKER_HUB
    return host, path, tag, digest


def join_reference(host: str, path: str, tag: str, digest: str) -> str:
    return f"{host}/{path}" + (f":{tag}" if tag else "") + (f"@{digest}" if digest else "")


def mirror_reference(reference: str, policy) -> str:
    if not policy.registry:
        raise BuildError(f"Strict Air-Gap Mode: {reference} would be pulled from {split_reference(reference)[0]}, "
                         "and no internal registry is configured. Load the image into local storage "
                         "(podman load / docker load from the export package) or set the internal container registry.")
    host, path, tag, digest = split_reference(reference)
    registry = policy.registry.rstrip("/")
    mirrored_path = f"{host}/{path}" if policy.registry_layout == "host-path" else path
    return f"{registry}/{mirrored_path}" + (f":{tag}" if tag else "") + (f"@{digest}" if digest else "")


def is_internal_reference(reference: str, policy) -> bool:
    host = split_reference(reference)[0].lower()
    if policy.registry and reference.startswith(policy.registry.rstrip("/") + "/"):
        return True
    if host == "localhost" or host.startswith("localhost:"):
        return True
    return policy.is_internal_host(host.rsplit(":", 1)[0], resolve=False)


class GuardedBackend:
    """The build backend, with every pull held to the air-gap policy."""

    def __init__(self, backend, policy_getter=None):
        self._backend = backend
        self._policy = policy_getter or airgap_policy.current

    def __getattr__(self, name):
        return getattr(self._backend, name)

    @property
    def wrapped(self):
        return self._backend

    def _local_digest(self, reference: str) -> str | None:
        inspect = getattr(self._backend, "inspect", None)
        if inspect is None:
            return None
        by_digest = getattr(self._backend, "_by_digest", lambda r: r)
        candidates = [by_digest(reference)]
        name, _, digest = reference.partition("@")
        if digest and name not in candidates:
            candidates.append(name)  # loaded under its tag; the digest is compared below
        for candidate in candidates:
            try:
                info = inspect(candidate)
            except Exception:
                continue
            found = info.digest
            if digest and found and found != digest and candidate == name:
                raise BuildError(f"Strict Air-Gap Mode: the local image {name} has digest {found}, but {digest} "
                                 "is required. Load the exact image from the export package.")
            return found or digest or None
        return None

    def reference_for(self, reference: str) -> str:
        """What a Containerfile must name for this image under the current policy."""
        policy = self._policy()
        if not policy.strict or is_internal_reference(reference, policy):
            return reference
        if self._local_digest(reference):
            return reference
        return mirror_reference(reference, policy)

    def resolve_base(self, reference: str, architecture: str, on_log):
        policy = self._policy()
        if not policy.strict or is_internal_reference(reference, policy):
            return self._backend.resolve_base(reference, architecture, on_log)
        local = self._local_digest(reference)
        if local:
            on_log(f"Strict Air-Gap Mode: {reference} is in local storage ({local}); nothing is pulled")
            return local
        mirrored = mirror_reference(reference, policy)
        on_log(f"Strict Air-Gap Mode: pulling {reference} from the internal registry as {mirrored}")
        try:
            digest = self._backend.resolve_base(mirrored, architecture, on_log)
        except BuildError as exc:
            raise BuildError(f"Strict Air-Gap Mode: {mirrored} could not be pulled from the internal registry "
                             f"({exc}). Mirror {reference} there (see images.tsv / mirror-images.sh in the export "
                             "package); LayerSmith never falls back to the public registry.")
        _, _, _, wanted = split_reference(reference)
        if wanted and digest and digest != wanted:
            raise BuildError(f"Strict Air-Gap Mode: the internal registry's {mirrored} has digest {digest}, "
                             f"not {wanted}. The mirror holds a different image.")
        tag = getattr(self._backend, "tag", None)
        if tag is not None:
            host, path, image_tag, _ = split_reference(reference)
            try:
                # Under its usual name too, so a later export or tag by the original name finds it.
                tag(mirrored, join_reference(host, path, image_tag or "airgap-mirror", ""))
            except Exception:
                pass
        return digest
