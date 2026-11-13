"""OpenShift Admin Toolkit: catalog, resolve, build page detail and files."""

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field

from layersmith.api.common import (
    _archive_name, _attachment, _category_build, _check_file, _toolkit_detail, _toolkit_resolve, get_state,
)
from layersmith.models import Build
from layersmith.openshift import catalog as openshift_catalog
from layersmith.openshift import checks as openshift_checks
from layersmith.openshift import docs as openshift_docs
from layersmith.openshift import host as openshift_host
from layersmith.openshift import recipes as openshift_recipes
from layersmith.services.builds import openshift_recipe

router = APIRouter(prefix="/api")


class OpenShiftResolveIn(BaseModel):
    openshift: dict = Field(default_factory=dict)

def _openshift_detail(build: Build, backend: str = "podman") -> dict | None:
    """Recipe, check results, installed versions, commands and downloads of an OpenShift Admin Toolkit build."""
    detail, image, archive = _toolkit_detail(
        build, backend, openshift_recipe, openshift_catalog.OpenShiftError, openshift_checks.summarise, "openshift",
        [openshift_host.INSTALLER, f"{openshift_docs.CONTAINER}.ini", "README.md"])
    if detail is None or "error" in detail:
        return detail
    recipe = detail["recipe"]
    return {**detail, "commands": openshift_docs.commands(recipe, image, archive),
            "distrobox_ini": openshift_docs.distrobox_ini(recipe, image)}

OPENSHIFT_FILES = {"README.md": "text/markdown", f"{openshift_docs.CONTAINER}.ini": "text/plain",
                   openshift_host.INSTALLER: "text/x-shellscript",
                   "versions.json": "application/json", "checks.json": "application/json"}

@router.get("/openshift/catalog")
def openshift_catalog_view():
    tools = {key: {k: v for k, v in tool.items() if k not in ("versions", "check")}
             | {"versions": list(tool["versions"])} for key, tool in openshift_catalog.TOOLS.items()}
    return {"profile": openshift_catalog.PROFILE, "category": openshift_catalog.CATEGORY,
            "bases": openshift_catalog.BASES, "default_base": openshift_catalog.DEFAULT_BASE,
            "ocp_releases": openshift_catalog.OCP_RELEASES, "default_ocp": openshift_catalog.DEFAULT_OCP,
            "tools": tools, "package_groups": {k: {kk: vv for kk, vv in v.items() if kk != "check"}
                                               for k, v in openshift_catalog.PACKAGE_GROUPS.items()},
            "optional": openshift_catalog.OPTIONAL, "helpers": openshift_catalog.HELPERS,
            "aliases": openshift_catalog.ALIASES, "defaults": openshift_catalog.DEFAULTS,
            "tests": openshift_checks.TESTS, "sources": openshift_catalog.SOURCES,
            "verified": openshift_catalog.VERIFIED}

@router.post("/openshift/resolve")
def openshift_resolve(payload: OpenShiftResolveIn):
    """Validate a toolkit request. An invalid choice is an answer here, not an error."""
    return _toolkit_resolve(payload.openshift, openshift_recipes, openshift_catalog.OpenShiftError, openshift_docs,
                            "openshift-admin-1.0.0.tar")

@router.get("/builds/{build_id}/openshift/files/{name}")
def openshift_file(build_id: str, name: str, state=Depends(get_state)):
    if name not in OPENSHIFT_FILES:
        raise HTTPException(404, "Unknown file")
    with state["session_factory"]() as session:
        build, recipe = _category_build(session, build_id, openshift_recipe, openshift_catalog.OpenShiftError,
                                        (404, "Not an OpenShift Admin Toolkit build"))
        image = build.image_ref or "IMAGE"
        if name == "README.md":
            body = openshift_docs.markdown(recipe, image, _archive_name(build))
        elif name in ("versions.json", "checks.json"):
            body = _check_file(build, name)
        elif name == openshift_host.INSTALLER:
            body = openshift_host.installer(image, _archive_name(build))
        else:
            body = openshift_docs.distrobox_ini(recipe, image)
        return Response(body, media_type=OPENSHIFT_FILES[name],
                        headers=_attachment(name))
