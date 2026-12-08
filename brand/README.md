# LayerSmith brand

The mark is three container-image layers stacked into an anvil, with a spark
above it: the layers are what LayerSmith builds, the anvil and spark are the
smith. It is flat and geometric so it holds at 16 px.

| File | Use |
| --- | --- |
| `logo.svg` | Primary logo with name, on dark backgrounds |
| `logo-light.svg` | Primary logo on light backgrounds |
| `logo-mono.svg` | One colour (`currentColor`), for print, embossing, single-colour UIs |
| `logo-mark.svg` | Symbol only, dark mode (the web UI uses this) |
| `logo-mark-light.svg` | Symbol only, light mode |
| `logo-mark-mono.svg` | Symbol only, one colour (`currentColor`, layers told apart by opacity) |
| `favicon.svg` | Browser tab icon: the mark on a near-black rounded square |
| `png/` | PNG renders of the above (16 to 512 px marks, favicons, apple-touch-icon, 912 px logos) |
| `ascii-logo.txt` | Terminal logo: Unicode and an ASCII fallback |
| `render_png.py` | Re-renders `png/` from the SVGs (needs Playwright with Chromium) |

## Colours

| Role | Dark mode | Light mode |
| --- | --- | --- |
| Top layer (anvil face) | `#67E3F0` | `#0B7C8E` |
| Middle layer, accent, "Smith" | `#14C2DA` | `#0A6676` |
| Base layer | `#0E8FA3` | `#07505D` |
| Spark | `#F59E0B` | `#D97706` |
| Background | `#0A0A0A` | `#FFFFFF` |

The spark is the only warm colour and appears only in the logo; the interface
keeps amber for warnings.

## Rules

- Keep clear space of at least half the mark's height around it.
- Do not recolour the layers individually, add gradients, outlines, shadows
  or glow, rotate the mark, or set the name in another typeface weight.
- At 16-24 px use `favicon.svg` or `logo-mark.svg` without the name.
- Wordmark: "Layer" in the foreground colour, "Smith" in the accent, one word,
  capital L and S.
