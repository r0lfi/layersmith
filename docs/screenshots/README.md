# Screenshots

Used by the project README.

| File | Shows |
| --- | --- |
| `dashboard.png` | Dashboard: key figures, quick build, build overview, image security, updates, activity, storage |
| `security-overview.png` | Security page: images needing attention, fixable findings, trend, awaiting a scan |
| `storage.png` | Storage page: data volume by category, warning thresholds, stored archives |
| `create-image.png` | New image wizard, review step with the generated Containerfile |
| `build.png` | A build page: identity and downloads beside the log/Containerfile |
| `image-details.png` | An image: definition beside the Containerfile editor, versions |
| `images.png` | Images list with the selected image beside it |
| `compare.png` | Compare versions: digests, packages and Containerfile diff |
| `mobile-dashboard.png`, `mobile-build.png` | The same pages at 390 px on a phone |
| `security.png` | The Security panel on a build: severity counts, filters and findings |
| `training-purpose.png` | LLM Training: purpose questions, recommendation and profile cards |
| `training-software.png` | LLM Training: pinned base image and the tools included, with versions |
| `training-review.png` | LLM Training: review step with versions and the generated Containerfile |
| `training-build.png` | A training image build: the checks run inside the image |
| `training-getting-started.png` | Getting started for the exact image: host directories and run commands |
| `settings-security.png` | Settings -> Security: which scanner is in use and how old its data is |
| `tui-projects.png` | Terminal client: Projects with the selected project's details and build log |
| `tui-dashboard.png` | Terminal client: Dashboard with key figures, recent builds, server health and what needs attention |

Guidelines:

- Crop to the LayerSmith window. No browser chrome, bookmarks, tabs or URL bar.
- Use demo data. No internal hostnames, project names, IP addresses or paths
  (the Storage page shows the data directory: show `/var/lib/layersmith`).
- Keep the dark theme, at a width around 1280–1600 px (phones: 390 px).
- `training-build.png` and `training-getting-started.png` still show the
  0.8 design; retake them with a real training build.
- Terminal client images come from `client/scripts/tui_screenshots.py`, which
  runs the real TUI against a throwaway server with demo data and the
  address `https://layersmith.example.org`
  (`--sizes 160x48 --views projects,dashboard --select net-tools`), turned
  into PNG on a fixed character grid by `client/scripts/svg_grid_png.py`.
