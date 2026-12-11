# Changelog

All notable changes to LayerSmith. Versions follow semantic versioning; the
version of a build comes from its tag (docs/RELEASING.md).

## 0.9.0 (2026-12-11)

Full notes: [docs/releases/0.9.0.md](docs/releases/0.9.0.md).

### Added
- New design and identity: an Ops Center-family dark design system
  (DESIGN.md), a new logo (layers stacked into an anvil) with dark, light,
  mono, favicon, PNG and terminal variants (`brand/`).
- Collapsible sidebar, mobile menu, list beside detail on wide screens,
  resizable panes for the build log, Containerfile editor and image details.
- Dashboard with real figures only: build queue, failed builds, image
  security, base image updates, recent releases, activity, storage and disk,
  models, quick build.
- Base image update check (registry digest, anonymous, through the outbound
  guard) and bulk rebuild of selected images: `POST /api/updates/check`,
  `POST /api/updates/rebuild`, Images → Check for updates / Rebuild selected,
  `layersmith updates check|rebuild`, TUI key `u`.
- Compare two versions of an image: digests, sizes, packages added and
  removed, Containerfile diff.
- Distribution versions: Ubuntu 26.04, Alpine 3.23, 3.24 and 3.25, Fedora 45.
- Opt-in template × distribution build matrix (`LAYERSMITH_SMOKE_MATRIX=1`).
- LLM Inference Stack (AI POC), AIRGAP-STRICT network profile, OpenShift
  Admin Toolkit and opencode Shared Terminal improvements since 0.8.6.

### Changed
- TUI: opstui palette, new logo with ASCII fallback, dashboard with queue,
  security, updates and models.
- `/api/stats` and `/api/projects` carry queue, failures, security, updates,
  disk, latest build, image and scan summaries.
- Frontend: React 19, Vite 8, TypeScript 6; wizards, Models and Settings
  load on demand. Server image: Python 3.14, Node 24 for the UI build.
- Trivy 0.77.0 (was 0.74.0). Backend dependency floors raised (FastAPI
  0.120, Jinja2 3.1.6, python-multipart 0.0.20, uvicorn 0.34,
  websockets 13).

### Fixed
- Build lists and polls no longer load every build log (the log column is
  loaded only when asked for).
- The Security panel said an image had not been scanned when it had, if no
  scanner was available now.
- No horizontal scrolling on phones and tablets (Settings, AI/ML wizard).
- npm audit: 3 vulnerabilities in the frontend toolchain (0 now).
- Strict Air-Gap Mode: redirect targets pass the outbound guard too.
- Settings no longer takes ~20 s with Trivy in container mode.
- The web page is revalidated on every load (`Cache-Control: no-cache`), so
  an upgrade shows without a hard reload.

## 0.8.6 and earlier

See the GitHub releases.
