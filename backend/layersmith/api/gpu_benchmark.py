"""GPU benchmark: catalog, resolve and the build page detail."""

from pathlib import Path

from fastapi import APIRouter
from pydantic import BaseModel, Field

from layersmith.api.common import _downloadable
from layersmith.gpu_benchmark import catalog as gpu_benchmark_catalog
from layersmith.gpu_benchmark import render as gpu_benchmark_render
from layersmith.models import Build
from layersmith.services.builds import gpu_benchmark_recipe

router = APIRouter(prefix="/api")


class GpuBenchmarkResolveIn(BaseModel):
    gpu_benchmark: dict = Field(default_factory=dict)

def _gpu_benchmark_detail(build: Build, backend: str = "podman") -> dict | None:
    recipe = gpu_benchmark_recipe(build.spec)
    if recipe is None:
        return None
    image = build.image_ref or "IMAGE"
    started = gpu_benchmark_render.getting_started(recipe, image)
    archive = Path(build.export_path).name if build.export_path else started["archive"]
    started["archive"] = archive
    started["load"] = f"podman load -i {archive}\npodman images | grep gpu-benchmark"
    started["verify"] = f"sha256sum -c {archive}.sha256"
    return {"recipe": recipe, "getting_started": started,
            "readme": gpu_benchmark_render.markdown(recipe, image),
            "export": {"archive": archive, "format": "OCI archive (podman save --format oci-archive)"
                       if backend == "podman" else "Docker archive with OCI layout (docker save); podman load reads it",
                       "built_with": backend, "size": build.export_size, "sha256": build.export_sha256,
                       "available": _downloadable(build.export_path),
                       "status": ("exported" if _downloadable(build.export_path) else
                                  "exporting" if build.status == "exporting" else
                                  "missing" if build.status == "ready" else build.status)}}

@router.get("/gpu-benchmark/catalog")
def gpu_benchmark_catalog_view():
    from layersmith.services.builds import gpu_benchmark_storage

    return {"category": gpu_benchmark_catalog.CATEGORY,
            "cuda_variants": gpu_benchmark_catalog.CUDA_VARIANTS,
            "python_versions": gpu_benchmark_catalog.PYTHON_VERSIONS,
            "tool_groups": gpu_benchmark_catalog.TOOL_GROUPS,
            "core_components": gpu_benchmark_catalog.CORE_COMPONENTS,
            "compatibility": gpu_benchmark_catalog.compatibility_matrix(),
            "pins": gpu_benchmark_catalog.PINS,
            "storage": gpu_benchmark_storage(),
            "defaults": {"cuda_version": "13.0.2", "python_version": "3.12",
                         "tools": gpu_benchmark_catalog.DEFAULT_TOOLS, "name": "gpu-benchmark",
                         "repository": "localhost/gpu-benchmark", "tag": "1.0.0"}}

@router.post("/gpu-benchmark/resolve")
def gpu_benchmark_resolve(payload: GpuBenchmarkResolveIn):
    try:
        recipe = gpu_benchmark_catalog.resolve(payload.gpu_benchmark)
    except gpu_benchmark_catalog.RecipeError as exc:
        return {"ok": False, "error": str(exc)}
    from layersmith.services.builds import gpu_benchmark_storage

    return {"ok": True, "recipe": recipe,
            "getting_started": gpu_benchmark_render.getting_started(recipe, "localhost/gpu-benchmark:1.0.0"),
            "storage": gpu_benchmark_storage(recipe)}
