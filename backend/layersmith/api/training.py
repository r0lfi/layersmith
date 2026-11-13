"""LLM Training & Fine-tuning: catalog, resolve and the build page detail."""

from pathlib import Path

from fastapi import APIRouter
from pydantic import BaseModel, Field

from layersmith.models import Build
from layersmith.services.builds import training_recipe
from layersmith.training import catalog as training_catalog
from layersmith.training import checks as training_checks
from layersmith.training import docs as training_docs
from layersmith.training import recipes as training_recipes

router = APIRouter(prefix="/api")


class TrainingResolveIn(BaseModel):
    training: dict = Field(default_factory=dict)
    architecture: str | None = None

def _training_detail(build: Build, scanned: bool = False) -> dict | None:
    """Recipe, check statuses, Getting started and export contents of a training build."""
    recipe = training_recipe(build.spec)
    if recipe is None:
        return None
    customized = training_recipes.is_customized(build.spec or {})
    image = build.image_ref or "IMAGE"
    archive = Path(build.export_path).name if build.export_path else None
    return {
        "recipe": recipe, "customized": customized,
        "checks": training_checks.summarise(build.status, recipe, build.checks, build.image_ref, customized),
        "getting_started": training_docs.getting_started(recipe, image, archive),
        "export_contents": training_docs.export_contents(recipe, scanned=scanned),
        "before_build": training_docs.before_build(recipe),
    }

@router.get("/training/catalog")
def training_catalog_view():
    """The LLM Training & Fine-tuning category: profiles, tools, concepts, targets."""
    return {
        "category": training_catalog.CATEGORY,
        "concepts": training_catalog.CONCEPTS,
        "intents": training_catalog.INTENTS,
        "targets": training_catalog.TARGETS,
        "stacks": {key: {**value, "versions": training_recipes.locked_versions(key, [])}
                   for key, value in training_catalog.STACKS.items()},
        "addons": training_catalog.ADDONS,
        "tools": training_catalog.TOOLS,
        "profiles": training_catalog.PROFILES,
        "directories": training_docs.DIRECTORIES,
    }

@router.post("/training/resolve")
def training_resolve(payload: TrainingResolveIn):
    """Validate a training request. A conflict is an answer here, not an error."""
    try:
        recipe = training_recipes.resolve(payload.training, payload.architecture)
    except training_recipes.TrainingConflict as exc:
        return {"ok": False, "error": str(exc), "alternative": exc.alternative, "label": exc.label}
    return {"ok": True, "recipe": recipe, "recommendation": training_recipes.recommend(payload.training.get("intent")),
            "export_contents": training_docs.export_contents(recipe, scanned=None),
            "before_build": training_docs.before_build(recipe),
            "getting_started": training_docs.getting_started(recipe, "IMAGE")}
