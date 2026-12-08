"""Every general template on the newest version of every distribution, built for real.

Skipped unless LAYERSMITH_SMOKE_MATRIX=1 (and Podman is installed). It pulls
seven base images and runs about thirty builds, so it is for checking a new
distribution version or a catalog change, not for every test run:

    LAYERSMITH_SMOKE_MATRIX=1 pytest tests/test_template_matrix_smoke.py -v

A build is ready only if its packages resolved and installed and the
template's own tests (`tests` in the template) passed inside the image.
"""

import os
import shutil
import subprocess

import pytest

from layersmith import config
from layersmith.backends.podman import PodmanBackend
from layersmith.core.catalog import DISTROS, TEMPLATES_BY_NAME
from layersmith.core.spec import validate_spec
from layersmith.models import Build, Project, create_all, make_engine, make_session_factory, next_build_number
from layersmith.services.builds import BuildService

pytestmark = [
    pytest.mark.skipif(not os.environ.get("LAYERSMITH_SMOKE_MATRIX"), reason="needs LAYERSMITH_SMOKE_MATRIX=1"),
    pytest.mark.skipif(not shutil.which("podman"), reason="podman is not installed"),
]

TEMPLATES = ("Minimal", "Developer", "Linux Admin", "Network Tools", "Ansible")
#: The first (newest) version the catalog offers for each distribution.
NEWEST = [(name, next(iter(entry["versions"]))) for name, entry in DISTROS.items()]


@pytest.mark.parametrize("template", TEMPLATES)
@pytest.mark.parametrize("distribution,version", NEWEST)
def test_template_builds(distribution, version, template, tmp_path):
    settings = config.reset_for_tests(
        data_dir=tmp_path, image_dir=tmp_path / "images", build_dir=tmp_path / "builds",
        upload_dir=tmp_path / "uploads", log_dir=tmp_path / "logs", tmp_dir=tmp_path / "tmp",
        database_url=f"sqlite:///{tmp_path}/matrix.db",
    )
    settings.prepare()
    engine = make_engine(settings.database_url)
    create_all(engine)
    factory = make_session_factory(engine)
    backend = PodmanBackend()
    service = BuildService(factory, backend, settings=settings)
    spec = validate_spec({"base": {"distribution": distribution, "version": version},
                          **TEMPLATES_BY_NAME[template]["spec"]})
    slug = f"{distribution}-{version}-{template}".lower().replace(" ", "-").replace(".", "-")
    repository = f"layersmith-matrix/{slug}"
    with factory() as session:
        project = Project(name=slug, repository=repository, spec=spec, mode="gui", base_image=spec["base"]["source"])
        session.add(project)
        session.flush()
        build = Build(project_id=project.id, number=next_build_number(session), version="1.0.0", mode="gui",
                      spec=spec, base_image=spec["base"]["source"], architecture="amd64",
                      image_ref=f"{repository}:1.0.0")
        session.add(build)
        session.commit()
        build_id = build.id
    try:
        service.run(build_id)
        with factory() as session:
            built = session.get(Build, build_id)
            assert built.status == "ready", f"{built.error}\n{(built.log or '')[-3000:]}"
    finally:
        subprocess.run([backend.binary, "rmi", "-f", f"{repository}:1.0.0"], capture_output=True)
