"""AI POC (llm-stack): catalog, resolve, model facts, the deployment kit and network policies."""

import json

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import select

from layersmith.aiml import catalog as aiml_catalog
from layersmith.airgap import policy as airgap_policy
from layersmith.airgap import profile as airgap_profile
from layersmith.airgap import stack as airgap_stack
from layersmith.api.common import _attachment, _load_build, _ranged, get_state
from layersmith.api.llm import _model_files, _model_json, _public, _server_url
from layersmith.llm import catalog as llm_catalog
from layersmith.llm import scripts as llm_scripts
from layersmith.llmstack import catalog as stack_catalog
from layersmith.llmstack import docs as stack_docs
from layersmith.llmstack import kit as stack_kit
from layersmith.llmstack import recipes as stack_recipes
from layersmith.llmstack import render as stack_render
from layersmith.llmstack import routerconfig as stack_routerconfig
from layersmith.models import Build, LlmModel
from layersmith.services import llm_models, splitting
from layersmith.services.builds import aiml_recipe

router = APIRouter(prefix="/api")


class StackResolveIn(BaseModel):
    stack: dict = Field(default_factory=dict)

def _stack_recipe_of(build: Build) -> dict:
    try:
        recipe = aiml_recipe(build.spec)
    except aiml_catalog.AimlError as exc:
        raise HTTPException(409, f"This build's stack can no longer be resolved: {exc}")
    if not recipe or not recipe.get("stack"):
        raise HTTPException(404, "Not an AI POC build")
    return recipe["stack"]

def _stack_model_rows(session, recipe: dict) -> list[dict]:
    """Every model the kit ships (the stack's own and the router's), with its download, if any."""
    wanted = [{"alias": m["alias"], "repo_id": m["repo_id"], "revision": None, "kind": "llm"}
              for m in recipe["models"] if m["source"] != "local"]
    wanted += [{"alias": f"router-{key}", "repo_id": entry["repo_id"], "revision": entry["revision"],
                "kind": "router", "folder": entry["folder"]} for key, entry in stack_catalog.ROUTER_MODELS.items()]
    rows = []
    for item in wanted:
        query = select(LlmModel).where(LlmModel.repo_id == item["repo_id"])
        if item["revision"]:
            query = query.where(LlmModel.revision == item["revision"])
        candidates = session.scalars(query.order_by(LlmModel.created_at.desc())).all()
        model = next((m for m in candidates if m.status == "ready"), None) or (candidates[0] if candidates else None)
        rows.append({**item, "model": model})
    return rows

def _stack_kit(build_id: str, state) -> dict:
    service = state["model_service"]
    images_service = state["stack_images"]
    with state["session_factory"]() as session:
        build = _load_build(session, build_id)
        recipe = _stack_recipe_of(build)
        base = f"/api/builds/{build.id}/stack"
        image_ref = build.image_ref or f"localhost/{recipe['name']}-vllm:1.0.0"
        split = state["split_service"].status(build)
        manifest = splitting.current_manifest(build)
        files: list[dict] = []
        if manifest:
            files += [{**f, "url": f"/api/builds/{build.id}/split/{f['name']}"} for f in splitting.downloads(manifest)]
        image_ids = [i["id"] for i in recipe["images"]]
        images = images_service.status(image_ids)
        resolved = {}
        for row in images:
            record = images_service.record(row["id"])
            if record:
                files += stack_kit.image_files(record, base)
                resolved[row["id"]] = {"image_id": record["image_id"], "archive": record["archive"],
                                       "reference": row["reference"]}
        models, folders, installs, routers, metadata = [], {}, [], [], []
        for row in _stack_model_rows(session, recipe):
            model = row["model"]
            parts = service.current_parts(model) if model is not None else None
            status = (model.status if model is not None else "not downloaded")
            models.append({"alias": row["alias"], "repo_id": row["repo_id"], "kind": row["kind"],
                           "status": "ready" if parts else status, "model_id": model.id if model else None,
                           "name": model.name if model else None,
                           "progress": service.progress(model) if model is not None and model.status != "ready" else None,
                           "bytes": sum(int(f["size"]) for f in model.files) if model is not None else None})
            if not parts:
                continue
            session.expunge(model)
            files += _model_files(model, parts)
            entry = {"name": model.name, "install": llm_models.install_script_name(model.name),
                     "size": sum(int(f["size"]) for f in model.files)}
            if row["kind"] == "router":
                if model.name != row["folder"]:
                    raise HTTPException(409, f"The router model is stored as {model.name}, but the router expects the "
                                             f"folder {row['folder']}; rename the other model of that name first")
                routers.append(entry)
                metadata += stack_kit.hf_metadata_lines(model, row["revision"])
            else:
                installs.append(entry)
                folders[row["alias"]] = model.name
        recipe = stack_render.with_folders(recipe, folders)
        tree = stack_render.files(recipe, image_ref, build.image_id, resolved,
                                  readme=stack_docs.markdown(recipe, image_ref), build_id=build.id,
                                  upload_url=f"/api/builds/{build.id}/airgap-report")
        tar_bytes = stack_kit.files_tar(tree, "llmstack")
        files.append({"name": stack_kit.FILES_TAR, "kind": "archive", "size": len(tar_bytes),
                      "url": f"{base}/{stack_kit.FILES_TAR}", "_bytes": tar_bytes})
        vllm = ({"archive": manifest["archive"], "reference": image_ref, "image_id": build.image_id}
                if manifest else None)
        setup = stack_kit.setup_script(
            stack_name=recipe["name"], runtime=recipe["runtime"], vllm=vllm,
            images=[{**resolved[i], "id": i} for i in image_ids if i in resolved], models=installs,
            router_models=routers, metadata=metadata, webui_port=recipe["webui_port"])
        files.append({"name": stack_kit.SETUP, "kind": "script", "size": len(setup.encode()),
                      "url": f"{base}/{stack_kit.SETUP}", "_text": setup})
        for name, text in stack_kit.helper_scripts().items():
            files.append({"name": name, "kind": "script", "size": len(text.encode()), "url": f"{base}/{name}",
                          "_text": text})
        guide = stack_kit.install_guide(
            stack_name=recipe["name"], runtime=recipe["runtime"], webui_port=recipe["webui_port"],
            models=[m["alias"] for m in recipe["models"]], components=recipe["components"],
            total_gb=sum(int(f.get("size") or 0) for f in files) / 1e9,
            largest_gb=max((int(f.get("size") or 0) for f in files), default=0) / 1e9)
        # First in the list: the one file to read before anything else.
        files.insert(0, {"name": stack_kit.INSTALL, "kind": "script", "size": len(guide.encode()),
                         "url": f"{base}/{stack_kit.INSTALL}", "_text": guide})
        ready = bool(manifest) and all(r["state"] == "ready" for r in images) and all(
            m["status"] == "ready" for m in models)
        return {"build_id": build.id, "image": image_ref, "image_split": split["state"],
                "image_split_progress": split.get("progress"), "images": images, "models": models,
                "files": files, "ready": ready, "total_bytes": sum(int(f.get("size") or 0) for f in files),
                "largest_bytes": max((int(f.get("size") or 0) for f in files), default=0),
                "build_ready": build.status == "ready",
                "next_step": "sudo bash setup.sh"}

def _prepare_stack(build_id: str, state) -> None:
    """Split the vLLM image, export the companion images and download the models; all idempotent."""
    with state["session_factory"]() as session:
        build = _load_build(session, build_id)
        recipe = _stack_recipe_of(build)
        ready_build = build.status == "ready"
        rows = _stack_model_rows(session, recipe)
    if ready_build:
        try:
            state["split_service"].start(build_id)
        except splitting.SplitError:
            pass
    state["stack_images"].prepare([i["id"] for i in recipe["images"]])
    for row in rows:
        if row["model"] is None or row["model"].status == "failed":
            try:
                state["model_service"].request(row["repo_id"], row["revision"] or "main")
            except llm_models.ModelError:
                pass  # shown as "not downloaded"; the Models page says why

@router.get("/llm-stack/catalog")
def stack_catalog_view(state=Depends(get_state)):
    with state["session_factory"]() as session:
        local = {m.repo_id: m for m in session.scalars(select(LlmModel)).all()}
        service = state["model_service"]
        models = {key: {**entry, "local": _model_json(local[entry["repo_id"]], service)
                        if entry["repo_id"] in local else None} for key, entry in stack_catalog.MODELS.items()}
    return {"profile": stack_catalog.PROFILE, "profiles": stack_catalog.PROFILES, "roles": stack_catalog.ROLES,
            "models": models, "images": stack_catalog.IMAGES, "router_models": stack_catalog.ROUTER_MODELS,
            "components": stack_catalog.COMPONENTS, "default_components": stack_catalog.DEFAULT_COMPONENTS,
            "runtimes": stack_catalog.RUNTIMES, "domains": stack_routerconfig.DOMAINS,
            "dtypes": stack_catalog.DTYPES, "quantizations": [q for q in stack_catalog.QUANTIZATIONS if q],
            "tool_parsers": stack_catalog.TOOL_PARSERS, "reasoning_parsers": stack_catalog.REASONING_PARSERS,
            "defaults": {key: stack_recipes.default_request(key) for key in stack_catalog.PROFILES},
            "llm_catalog": [{"key": e["key"], "repo_id": e["repo_id"], "params": e["params"],
                             "precision": e["precision"], "size_gb": e["size_gb"], "license": e["license"]}
                            for e in llm_catalog.CATALOG],
            "aiml": {"template": "vllm", "version": aiml_catalog.TEMPLATES["vllm"]["default_version"]},
            "sources": stack_catalog.SOURCES, "verified": stack_catalog.VERIFIED}

@router.post("/llm-stack/resolve")
def stack_resolve(payload: StackResolveIn):
    """Validate a stack request and show its memory plan. A conflict is an answer here, not an error."""
    try:
        recipe = stack_recipes.resolve(payload.stack, strict=False)
    except stack_catalog.LlmStackError as exc:
        return {"ok": False, "error": str(exc)}
    preview = stack_routerconfig.render(recipe["stack"], recipe["policy"], recipe["autostart"])
    return {"ok": not recipe["errors"], "recipe": recipe, "errors": recipe["errors"], "router_config": preview,
            "names": {"name": recipe["name"], "repository": f"localhost/{recipe['name']}-vllm", "tag": "1.0.0"}}

@router.get("/llm-stack/model-facts")
def stack_model_facts(repo_id: str, revision: str = "main", state=Depends(get_state)):
    """Size, architecture and licence of any open Hugging Face model, for the memory estimate."""
    service = state["model_service"]
    try:
        data = service.metadata(repo_id, revision)
    except llm_models.ModelError as exc:
        return {"ok": False, "error": str(exc)}
    files = llm_catalog.select_files(data.get("siblings") or [])
    weights = sum(f["size"] for f in files if f["name"].endswith(".safetensors"))
    facts = {"weights_gb": round(weights / 1e9, 2) if weights else None,
             "licence": (data.get("cardData") or {}).get("license")}
    try:
        with service._get(f"{service.settings.hf_endpoint}/{repo_id}/resolve/{data.get('sha') or revision}"
                          "/config.json") as response:
            cfg = json.load(response)
        text_cfg = cfg.get("text_config") or cfg
        heads = text_cfg.get("num_attention_heads")
        facts.update({"layers": text_cfg.get("num_hidden_layers"),
                      "kv_heads": text_cfg.get("num_key_value_heads") or heads,
                      "head_dim": text_cfg.get("head_dim") or (text_cfg["hidden_size"] // heads
                                                               if heads and text_cfg.get("hidden_size") else None),
                      "context": text_cfg.get("max_position_embeddings"),
                      "dtype": str(text_cfg.get("torch_dtype") or text_cfg.get("dtype") or "") or None,
                      "quant": (cfg.get("quantization_config") or {}).get("quant_method")})
    except Exception as exc:  # the size alone still gives part of the estimate
        facts["note"] = f"config.json not readable: {exc}"
    if not llm_catalog.has_weights(files):
        return {"ok": False, "error": f"{repo_id} has no config.json with .safetensors weights at the top level"}
    return {"ok": True, "repo_id": repo_id, "revision": data.get("sha"), "facts": facts}

@router.get("/builds/{build_id}/stack")
def stack_kit_view(build_id: str, state=Depends(get_state)):
    kit = _stack_kit(build_id, state)
    files = _public(kit["files"])
    files.append({"name": "download-all.sh", "kind": "script", "url": f"/api/builds/{build_id}/stack/download-all.sh"})
    return {**kit, "files": files}

@router.post("/builds/{build_id}/stack/prepare")
def stack_kit_prepare(build_id: str, state=Depends(get_state)):
    _prepare_stack(build_id, state)
    return stack_kit_view(build_id, state)

@router.get("/builds/{build_id}/stack/{filename}")
def stack_kit_file(build_id: str, filename: str, request: Request, state=Depends(get_state)):
    kit = _stack_kit(build_id, state)
    attachment = _attachment(filename)
    if filename == "download-all.sh":
        if not kit["ready"]:
            raise HTTPException(409, "The kit is not complete yet: wait for the image parts, the images and the models")
        text = llm_scripts.download_all(f"AI POC kit for {kit['image']}", _server_url(request),
                                        _public(kit["files"]), "sudo bash setup.sh")
        return Response(text, media_type="text/plain", headers=attachment)
    item = next((f for f in kit["files"] if f["name"] == filename), None)
    if item is None or not item["url"].startswith(f"/api/builds/{build_id}/stack/"):
        raise HTTPException(404, "No such kit file")
    if "_text" in item:
        return Response(item["_text"], media_type="text/plain", headers=attachment)
    if "_bytes" in item:
        return Response(item["_bytes"], media_type="application/x-tar", headers=attachment)
    record, part = item["_record"], item["_part"]
    return _ranged(request, part["size"], lambda start, length: state["stack_images"].read_part(
        record, part, start, length), attachment)

@router.get("/builds/{build_id}/network-policy")
def stack_network_policy(build_id: str, state=Depends(get_state)):
    """The stack's AIRGAP-STRICT profile: what it allows, and what must be completed on the server."""
    with state["session_factory"]() as session:
        build = _load_build(session, build_id)
        recipe = _stack_recipe_of(build)
    policy, notes = airgap_stack.network_policy(recipe, airgap_policy.current())
    return {**airgap_profile.summary(policy, notes), "policy_yaml": airgap_profile.policy_yaml(policy, notes)}

@router.get("/builds/{build_id}/network-policy/network-security.tar")
def stack_network_policy_tar(build_id: str, state=Depends(get_state)):
    with state["session_factory"]() as session:
        build = _load_build(session, build_id)
        recipe = _stack_recipe_of(build)
    files = airgap_stack.network_security_files(recipe, airgap_policy.current())
    tree = {path: (data.decode("utf-8"), mode) for path, (data, mode) in files.items()}
    return Response(stack_kit.files_tar(tree, "network-security"), media_type="application/x-tar",
                    headers=_attachment("network-security.tar"))
