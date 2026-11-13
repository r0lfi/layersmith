# LayerSmith agent rules

Public open-source project (GitHub origin). Follow CONTRIBUTING.md for setup,
tests and local builds; CI runs backend `pytest` and frontend `npm run build`.

- Code: backend in `backend/` (FastAPI, `layersmith` package, tests in
  `backend/tests`), frontend in `frontend/` (built assets are copied to
  `backend/static`). Do not hand-edit `frontend/dist` or `backend/static`.
- HTTP API: `backend/layersmith/api/`, one module per area with its own
  `router`; shared helpers in `common.py`, `create_app` and `ROUTERS` in
  `__init__.py`. A new area gets its own module and an entry in `ROUTERS`.
- Run `.venv/bin/pytest` in `backend/` and `npm run build` in `frontend/`
  before committing.
- Commit as `r0lfi <rolf@linux.com>` (author and committer). No
  `Co-Authored-By` trailers.
- Releases: push a `vX.Y.Z` tag; GitHub Actions builds and publishes the
  container images. Pushing tags or commits needs explicit owner approval.
- Publication: no real users, credentials, internal hostnames, LAN addresses,
  private logs or screenshots. Use synthetic examples.

## Development standard (permanent, applies to every change)

Less code, fewer dependencies, less complexity, smaller attack surface.
When goals conflict: 1) security and correct behaviour, 2) simplicity and
maintainability, 3) performance and resource use, 4) least code and
dependencies. Fewer lines never justify code that is harder to read, test or
secure; more code is right when it makes things faster, more efficient or
clearer. "Less code" means: no more advanced than the need, not a line target.
CONTRIBUTING.md "What the code expects" also applies.

- Write the least code that solves the actual need. No speculative features,
  extra layers, wrappers or patterns "for later". Prefer the standard library
  and built-ins to own code. Remove duplicated logic, dead code and unused
  imports in the area you touch; reuse existing helpers before adding one.
- Dependencies: add one only when it clearly beats a few lines of own code;
  prefer mature, maintained libraries; never replace a proven security
  library with own code. Today's runtime set is the budget: fastapi, uvicorn
  (plain, with websockets), sqlalchemy, python-multipart, jinja2 (client:
  httpx, textual).
- Languages: Python (backend, client, in-image checks), TypeScript/React
  (GUI), Bash (simple Linux automation and generated host scripts). Rust only
  where it gives a measured gain Python cannot (performance, memory safety,
  a static binary for hosts without Python); never rewrite a working
  component just to use Rust. No other new languages.
- Secure and offline by default: every outbound request goes through
  `airgap.guard.check_outbound`; no telemetry, no automatic downloads, no
  hard-coded secrets; argv lists, never shell strings; validate input against
  explicit patterns. Prefer Linux, Podman and firewall features to own
  security mechanisms.
- Architecture: one backend process, one container. No new services, API
  layers, background threads, caching or async without a concrete need; a
  feature should not require edits across many files.
- Performance: optimise only a measured problem (benchmark or profile).
- Keep GUI, CLI/TUI, API and user experience unchanged unless the owner
  approves. Before removing anything, trace its callers (backend, frontend
  `api.ts`, client, generated scripts, tests).
- Small, controlled steps; run the tests before and after; keep needed error
  handling, validation and logging. Describe larger architecture changes and
  get approval before implementing them.
