# LayerSmith design

LayerSmith is a self-hosted tool for building, scanning and handing over
container images, often to air-gapped hosts. The interface is an operations
tool: people scan it for state, act on what needs them, and dig into one
image or build. The design serves that.

It belongs to the same family as Ops Center (dark, neutral, dense, one accent)
while keeping its own identity: the cyan of the anvil mark. LayerSmith does
not depend on Ops Center; this file and `frontend/src/styles.css` are the
whole system.

## Where the values live

- `frontend/src/styles.css`: every token (colours, radii, shadows, sizes) as
  CSS variables at the top, and the shared classes below them.
- `frontend/src/components/ui.tsx`: shared components (`PageHeader`,
  `Card`, `Metric`, `StatusPill`, `SevInline`, `Banner`, `Empty`,
  `PageSkeleton`, `Split`, `useMedia`).
- `frontend/src/components/Icons.tsx`: the icon set (24 px grid, 1.6 px
  stroke). Add an icon there; do not use emoji or Unicode glyphs as icons.
- `client/layersmith_client/tui/theme.py`: the same palette for the terminal
  client.
- `brand/`: logo files and rules.

## Direction

- **Surfaces:** near-black canvas `--bg`, panels `--surface`, raised
  `--surface-2/3`, sunken `--sunken` for inputs, code and logs. Panels have a
  1 px border and no shadow; only floating things get `--shadow-popover`.
- **Accent:** LayerSmith cyan `--accent` for links, focus, the selected item
  and the one primary action of an area. Nothing decorative.
- **Status colours mean status**, always with a word or icon:
  green ok/ready, amber warning/queued, red failed/critical, blue
  running/info, grey unknown. Vulnerability severities use the same scale
  (high is orange). NVIDIA green marks GPU templates only.
- **Density:** body 14 px, page titles 20 px, section titles 15 px; card
  padding 12-16 px; tables with 7 px row padding. No hero areas, no big
  numbers as decoration, no cards inside cards.
- **Avoid:** gradients, glow, purple, glass as decoration, one-sided accent
  bars, eyebrow labels in capitals, uppercase table headers.
- **Data:** every figure comes from the server. A value the server does not
  know is "N/A" with the reason, never 0.

## Layout

- Shell: sidebar 224 px (56 px collapsed, remembered), 48 px top bar with
  the running/queued builds chip and New image. Under 900 px the sidebar is
  a drawer that closes on navigation and Escape.
- Content uses the full width. Prose is capped at 78 characters; grids
  add columns as the screen grows (dashboard 1-4 columns up to 2600 px+).
- **List beside detail** from 1280 px: Images and Builds show the selected
  item next to the list (`.master-detail`); narrower screens navigate.
- **Resizable panes** (`Split`): build page (image/downloads vs
  log/Containerfile) and image page (definition vs Containerfile editor).
  The divider is a keyboard-operable separator (arrows, Home/End,
  double-click resets); the width is remembered per page. The split reacts
  to its container's width, so it also works inside a detail pane.

## Phones and tablets

- Tested at 390 × 844 and 820 × 1180 with touch emulation, plus 1366, 1920
  and 2560 desktop widths. No page may scroll horizontally; wide content
  scrolls inside its own box.
- Tables turn into compact rows under 720 px: the first cell is the title,
  the rest wrap as label/value pairs (`data-label` on each `td`).
- Touch targets are at least 44 px and inputs 16 px on coarse pointers.
- Fixed and sticky elements respect `env(safe-area-inset-*)`.

## Accessibility

WCAG 2.2 AA: text contrast ≥ 4.5:1 on panels, visible focus outline on
everything focusable, status never by colour alone, one `h1` per page via
`PageHeader`, labelled icon buttons, `role="alert"`/`"status"` on banners,
`prefers-reduced-motion` honoured.

## Checking a change

1. `npm run build` in `frontend/` (type check and bundle).
2. Look at it: phone, tablet and desktop widths, before and after.
3. No horizontal overflow and no console errors on any page.
