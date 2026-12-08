"""HTTP API. The web UI is one client of it; nothing is UI-only.

Routes are deliberately thin: they validate input through core.spec, then
call the build service. Anything that touches the filesystem resolves the
path against the configured directory and refuses to leave it.
"""

import asyncio
import json
import queue
from pathlib import Path

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from layersmith import config, scanners
from layersmith.aiml import catalog as aiml_catalog
from layersmith.airgap import policy as airgap_policy
from layersmith.airgap.images import GuardedBackend
from layersmith.api import (
    aiml, airgap, builds, gpu_benchmark, llm, opencode, openshift, projects, scans, stack, system, training,
    updates,
)
from layersmith.api.builds import LOG_REPLAY_LINES
from layersmith.api.stack import _prepare_stack
from layersmith.backends import make_backend
from layersmith.llmstack import kit as stack_kit
from layersmith.models import Build, create_all, make_engine, make_session_factory
from layersmith.services import llm_models, splitting, storage
from layersmith.services.builds import BuildService, aiml_recipe, gpu_benchmark_recipe
from layersmith.services.scanning import ScanService, sweep_temporary_exports

#: Every area's routes. No two routes overlap, so the order does not decide which one answers.
ROUTERS = (system, scans, projects, builds, updates, airgap, training, gpu_benchmark, aiml, openshift, opencode, llm,
           stack)


def create_app(settings=None) -> FastAPI:
    settings = settings or config.settings()
    # The data directory must exist before the database in it can be opened;
    # the rest may have been moved by an administrator, so read those first.
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    engine = make_engine(settings.database_url)
    create_all(engine)
    session_factory = make_session_factory(engine)
    with session_factory() as session:
        settings.apply_overrides(storage.load(session))
        # Strict Air-Gap Mode: environment first, Settings page second, before anything can pull or download.
        airgap_policy.reload(session)
    settings.prepare()
    # Every pull goes through the air-gap policy (internal registry or local images in strict mode).
    backend = GuardedBackend(make_backend(settings))
    service = BuildService(session_factory, backend, settings=settings)
    # Before any worker starts: a build that was running when the process
    # stopped can never finish, and must not show as running forever.
    service.recover_interrupted()
    model_service = llm_models.ModelService(session_factory, settings=settings)
    scanner = scanners.make_scanner(settings)
    scan_service = ScanService(session_factory, backend, scanner, settings=settings, log_bus=service.logs)
    # Scanning is bolted on here rather than inside the build pipeline, so a
    # build neither waits for a scan nor knows a scanner exists.
    split_service = splitting.SplitService(session_factory, settings=settings)
    stack_images = stack_kit.StackImages(backend, settings=settings)

    def after_build(build_id: str) -> None:
        scan_service.after_build(build_id)
        # A GPU benchmark image is meant for the GPU kit: split it right away,
        # so the kit is complete when the build is.
        with session_factory() as session:
            build = session.get(Build, build_id)
            gpu = build is not None and gpu_benchmark_recipe(build.spec) is not None
            try:
                stack = build is not None and bool((aiml_recipe(build.spec) or {}).get("stack"))
            except aiml_catalog.AimlError:
                stack = False
        if stack:
            # Everything the kit needs starts at once: image parts, companion images, models.
            try:
                _prepare_stack(build_id, app.state.layersmith)
            except Exception:  # the build page offers "Prepare kit" again
                pass
        if gpu:
            try:
                split_service.start(build_id)
            except splitting.SplitError:
                pass  # the kit offers "Prepare image parts" instead

    service.on_built = after_build
    service.security_artifacts = scan_service.write_artifacts
    # Temporary scan exports are removed as each scan ends; this clears any
    # left behind by a crash or a kill.
    sweep_temporary_exports(settings)
    scan_service.recover_interrupted()

    app = FastAPI(title=config.APP_NAME, version=config.VERSION,
                  description=f"{config.TAGLINE} by xnett.org")
    app.state.layersmith = {"session_factory": session_factory, "build_service": service,
                            "scan_service": scan_service, "settings": settings,
                            "split_service": split_service,
                            "model_service": model_service, "stack_images": stack_images}
    # Unfinished model downloads continue where they stopped.
    model_service.recover()
    for module in ROUTERS:
        app.include_router(module.router)

    # The built web UI, when it has been compiled into ./static (see the
    # Containerfile). A client-side router means unknown paths must return
    # index.html rather than 404, but /api must never be swallowed by it.
    static_dir = settings.static_dir or Path(__file__).resolve().parent.parent.parent / "static"
    if static_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=static_dir / "assets"), name="assets")

        root = static_dir.resolve()

        @app.get("/{full_path:path}", include_in_schema=False)
        def spa(full_path: str):
            # An unknown API path must answer as the API, not as the web app:
            # otherwise a typo (or a client that collapsed "../.." before
            # sending) gets index.html with 200 instead of a JSON 404.
            if full_path == "api" or full_path.startswith("api/"):
                raise HTTPException(404, "Not found")
            candidate = (root / full_path).resolve()
            # is_relative_to, not startswith: "/srv/static" must not match a
            # sibling "/srv/static-private".
            if full_path and candidate.is_file() and candidate.is_relative_to(root):
                return FileResponse(candidate)
            # index.html names the hashed bundles of this release, so the
            # browser must ask again each time; otherwise a tab or cache from
            # before an upgrade keeps showing the old UI.
            return FileResponse(root / "index.html", headers={"Cache-Control": "no-cache"})

    @app.websocket("/api/builds/{build_id}/logs")
    async def build_logs(websocket: WebSocket, build_id: str):
        """Replay the log so far, then stream new lines until the build ends.

        Subscribing before the replay means a line produced during the replay
        is queued rather than lost; the browser may see it twice at worst.
        """
        await websocket.accept()
        channel = service.logs.subscribe(build_id)
        try:
            log_file = service.log_path(build_id)
            if log_file.is_file():
                lines = log_file.read_text(encoding="utf-8").splitlines()
                if len(lines) > LOG_REPLAY_LINES:
                    await websocket.send_text(json.dumps(
                        {"type": "log", "line": f"[showing the last {LOG_REPLAY_LINES} of {len(lines)} lines]"}))
                    lines = lines[-LOG_REPLAY_LINES:]
                for line in lines:
                    await websocket.send_text(json.dumps({"type": "log", "line": line}))
            with session_factory() as session:
                build = session.get(Build, build_id)
                finished = build.status if build and build.status in ("ready", "failed", "cancelled") else None
            if finished:
                await websocket.send_text(json.dumps({"type": "done", "status": finished}))
                return
            while True:
                try:
                    message = await asyncio.to_thread(channel.get, True, 30)
                except queue.Empty:
                    await websocket.send_text(json.dumps({"type": "ping"}))
                    continue
                await websocket.send_text(json.dumps(message, default=str))
                if message.get("type") == "done":
                    return
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            service.logs.unsubscribe(build_id, channel)

    return app
