"""opencode Shared Terminal: catalog, resolve, build page detail and files."""

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field

from layersmith.api.common import (
    _archive_name, _attachment, _category_build, _check_file, _toolkit_detail, _toolkit_resolve, get_state,
)
from layersmith.models import Build
from layersmith.opencode import catalog as opencode_catalog
from layersmith.opencode import checks as opencode_checks
from layersmith.opencode import docs as opencode_docs
from layersmith.opencode import recipes as opencode_recipes
from layersmith.opencode import render as opencode_render
from layersmith.services.builds import opencode_recipe

router = APIRouter(prefix="/api")


class OpencodeResolveIn(BaseModel):
    opencode: dict = Field(default_factory=dict)

def _opencode_detail(build: Build, backend: str = "podman") -> dict | None:
    """Recipe, check results, installed versions, host commands and downloads of an opencode build."""
    detail, image, archive = _toolkit_detail(
        build, backend, opencode_recipe, opencode_catalog.OpencodeError, opencode_checks.summarise, "opencode",
        [opencode_docs.INSTALLER, "README.md", "opencode.json"])
    if detail is None or "error" in detail:
        return detail
    return {**detail, "commands": opencode_docs.commands(detail["recipe"], image, archive),
            "site_config": OPENCODE_SITE_CONFIG.read_text(encoding="utf-8")}

OPENCODE_SITE_CONFIG = opencode_render.ASSET_DIR / "etc" / "opencode.json"

OPENCODE_FILES = {"README.md": "text/markdown", opencode_docs.INSTALLER: "text/x-shellscript",
                  "opencode.json": "application/json", "versions.json": "application/json",
                  "checks.json": "application/json"}

@router.get("/opencode/catalog")
def opencode_catalog_view():
    """What the opencode wizard offers. Versions only; the pins stay on the server."""
    return {"profile": opencode_catalog.PROFILE, "category": opencode_catalog.CATEGORY,
            "bases": opencode_catalog.BASES, "default_base": opencode_catalog.DEFAULT_BASE,
            "versions": list(opencode_catalog.OPENCODE_VERSIONS), "default_version": opencode_catalog.DEFAULT_OPENCODE,
            "cpu_variants": opencode_catalog.CPU_VARIANTS, "default_cpu": opencode_catalog.DEFAULT_CPU,
            "ripgrep": opencode_catalog.RIPGREP["version"],
            "package_groups": {k: {key: v[key] for key in ("label", "purpose", "packages")}
                               for k, v in opencode_catalog.PACKAGE_GROUPS.items()},
            "optional": opencode_catalog.OPTIONAL, "default_optional": opencode_catalog.DEFAULT_OPTIONAL,
            "environment": opencode_catalog.ENVIRONMENT, "host": opencode_catalog.HOST_DEFAULTS,
            "tests": opencode_checks.TESTS, "sources": opencode_catalog.SOURCES,
            "verified": opencode_catalog.VERIFIED}

@router.post("/opencode/resolve")
def opencode_resolve(payload: OpencodeResolveIn):
    """Validate an opencode request. An invalid choice is an answer here, not an error."""
    return _toolkit_resolve(payload.opencode, opencode_recipes, opencode_catalog.OpencodeError, opencode_docs,
                            "opencode-1.0.0.tar")

@router.get("/builds/{build_id}/opencode/files/{name}")
def opencode_file(build_id: str, name: str, state=Depends(get_state)):
    if name not in OPENCODE_FILES:
        raise HTTPException(404, "Unknown file")
    with state["session_factory"]() as session:
        build, recipe = _category_build(session, build_id, opencode_recipe, opencode_catalog.OpencodeError,
                                        (404, "Not an opencode Shared Terminal build"))
        image = build.image_ref or "IMAGE"
        archive = _archive_name(build)
        if name == "README.md":
            body = opencode_docs.markdown(recipe, image, archive)
        elif name == opencode_docs.INSTALLER:
            body = opencode_render.install_script(image, archive)
        elif name == "opencode.json":
            body = OPENCODE_SITE_CONFIG.read_text(encoding="utf-8")
        else:
            body = _check_file(build, name)
        return Response(body, media_type=OPENCODE_FILES[name],
                        headers=_attachment(name))
