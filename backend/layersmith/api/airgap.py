"""Strict Air-Gap Mode: settings, firewall and network policy files, self-check and validation reports."""

import re

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel

from layersmith import config
from layersmith.aiml import catalog as aiml_catalog
from layersmith.airgap import components as airgap_components
from layersmith.airgap import firewall as airgap_firewall
from layersmith.airgap import k8s as airgap_k8s
from layersmith.airgap import policy as airgap_policy
from layersmith.airgap import stack as airgap_stack
from layersmith.airgap import validation as airgap_validation
from layersmith.airgap.assets_path import PROBE as AIRGAP_PROBE
from layersmith.airgap.assets_path import VALIDATE as AIRGAP_VALIDATE
from layersmith.api.common import _attachment, _load_build, get_state
from layersmith.models import utcnow
from layersmith.services.builds import aiml_recipe

router = APIRouter(prefix="/api")


class AirgapIn(BaseModel):
    #: Air-gap settings by field name (see airgap/policy.py ENVIRONMENT); fields pinned by the environment
    #: are refused.
    settings: dict

def _airgap_view(policy) -> dict:
    errors, warnings = policy.problems()
    return {
        "policy": policy.as_dict(),
        "environment": {name: list(variables) for name, variables in airgap_policy.ENVIRONMENT.items()},
        "known_repositories": {name: {"kind": kind, "upstreams": list(upstreams)}
                               for name, (kind, upstreams) in airgap_policy.KNOWN_REPOSITORIES.items()},
        "errors": errors, "warnings": warnings,
        "allowed": airgap_firewall.describe_allowed(policy),
        "components": airgap_components.describe(policy.strict),
        "not_fully_offline": airgap_components.not_fully_offline(),
        "enforcement": ([
            {"what": "Builds", "detail": "base images from the internal registry or local storage; pip/uv/npm/"
                                         "Hugging Face and apt/dnf/apk through internal mirrors; any other "
                                         "external URL stops the build before it starts"},
            {"what": "LayerSmith itself", "detail": "model downloads and upstream lookups only to internal hosts; "
                                                    "the scanner runs offline with --network none"},
        ] if policy.strict else []) + [
            {"what": "LLM stack kit (always)", "detail": "offline settings for every component; setup.sh loads "
                                                         "the host firewall (networks from .env on the GPU "
                                                         "server, --no-firewall skips it); NetworkPolicy; "
                                                         "Air-Gap Validation"},
        ],
    }

@router.get("/airgap")
def airgap_settings():
    """Network & Air-Gap Configuration: the policy, what it allows, and each component's offline support."""
    return _airgap_view(airgap_policy.current())

@router.put("/airgap")
def update_airgap(payload: AirgapIn, state=Depends(get_state)):
    with state["session_factory"]() as session:
        try:
            policy = airgap_policy.save(session, payload.settings)
        except airgap_policy.PolicyError as exc:
            raise HTTPException(422, str(exc))
    return _airgap_view(policy)

@router.get("/airgap/firewall")
def airgap_firewall_file(host_egress: str | None = None, ports: str = ""):
    """nftables ruleset for a container host as a whole (LayerSmith's own host, or any Docker/Podman host)."""
    policy = airgap_policy.current()
    if host_egress not in (None, "containers", "host"):
        raise HTTPException(422, "host_egress is containers or host")
    try:
        tcp = [int(p) for p in ports.replace(",", " ").split()] or list(policy.published_ports)
        text = airgap_firewall.render(policy, interfaces=airgap_firewall.HOST_BRIDGES, tcp_ports=tcp,
                                      host_egress=host_egress, title="LayerSmith Strict Air-Gap host firewall")
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    return Response(text, media_type="text/plain",
                    headers=_attachment("layersmith-airgap.nft"))

@router.get("/airgap/networkpolicy")
def airgap_networkpolicy(namespace: str = "default"):
    if not re.match(r"^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$", namespace):
        raise HTTPException(422, "namespace must be a Kubernetes name")
    return Response(airgap_k8s.yaml(airgap_policy.current(), namespace, {}), media_type="text/yaml",
                    headers=_attachment(f"airgap-networkpolicy-{namespace}.yaml"))

@router.get("/airgap/files/{name}")
def airgap_script(name: str):
    files = {"airgap-validate": AIRGAP_VALIDATE, "airgap-probe.py": AIRGAP_PROBE}
    if name not in files:
        raise HTTPException(404, "Unknown file")
    return Response(files[name].read_text(encoding="utf-8"), media_type="text/plain",
                    headers=_attachment(name))

@router.post("/airgap/selfcheck")
def airgap_selfcheck(state=Depends(get_state)):
    """What LayerSmith can check about itself: its policy, its own egress, its downloads and scanner."""
    from layersmith.airgap import selfcheck

    return selfcheck.run(airgap_policy.current(), config.settings(), state.get("model_service"))

def _stack_meta_for(build) -> tuple[str | None, list[str]]:
    try:
        recipe = (aiml_recipe(build.spec) or {}).get("stack")
    except aiml_catalog.AimlError:
        recipe = None
    if not recipe:
        return None, []
    meta = airgap_stack.validate_meta(recipe, build.image_ref, airgap_policy.current(), build.id)
    return recipe["name"], meta["required"]

@router.post("/builds/{build_id}/airgap-report")
def record_airgap_report(build_id: str, report: dict, state=Depends(get_state)):
    """Store the Air-Gap Validation report the target host produced (bin/airgap-validate --upload)."""
    with state["session_factory"]() as session:
        build = _load_build(session, build_id)
        stack_name, required = _stack_meta_for(build)
        try:
            checked = airgap_validation.validate(report, expected_stack=stack_name, required=required)
        except airgap_validation.InvalidReport as exc:
            raise HTTPException(422, str(exc))
        checked["uploaded_at"] = utcnow().isoformat()
        build.airgap_report = checked
        session.commit()
        return checked

@router.delete("/builds/{build_id}/airgap-report")
def delete_airgap_report(build_id: str, state=Depends(get_state)):
    with state["session_factory"]() as session:
        build = _load_build(session, build_id)
        build.airgap_report = None
        session.commit()
    return {"deleted": True}
