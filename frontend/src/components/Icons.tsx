/** LayerSmith's icon set: one 24 px grid, 1.6 px stroke, round joins, drawn for this project.
 *  Icons inherit the text colour. Decorative by default; pass `label` when an icon is the only content. */

const PATHS = {
  network: "M12 4a2 2 0 1 0 0 4 2 2 0 0 0 0-4zM5 16a2 2 0 1 0 0 4 2 2 0 0 0 0-4zM19 16a2 2 0 1 0 0 4 2 2 0 0 0 0-4zM12 8v4M12 12l-5.6 4.5M12 12l5.6 4.5",
  helm: "M12 5a7 7 0 1 0 0 14 7 7 0 0 0 0-14zM12 9.5a2.5 2.5 0 1 0 0 5 2.5 2.5 0 0 0 0-5zM12 2v3M12 19v3M2 12h3M19 12h3M4.9 4.9l2.1 2.1M17 17l2.1 2.1M4.9 19.1 7 17M17 7l2.1-2.1",
  gauge: "M4 17a8 8 0 1 1 16 0M12 17l4-5M6.5 13.5l1 .5M12 9v1M17.5 13.5l-1 .5",
  trendUp: "M4 17l6-6 4 4 6-7M15 8h5v5",
  trendDown: "M4 7l6 6 4-4 6 7M15 16h5v-5",
  logs: "M5 5h14M5 9h14M5 13h9M5 17h11",
  dashboard: "M4 4h7v7H4zM13 4h7v4h-7zM13 10h7v10h-7zM4 13h7v7H4z",
  layers: "M12 3 3 7.5 12 12l9-4.5zM3 12l9 4.5 9-4.5M3 16.5 12 21l9-4.5",
  hammer: "M14.5 3.5 20 9l-2.5 2.5-5.5-5.5zM13.5 7.5 4 17l3 3 9.5-9.5",
  anvil: "M3 6h18v4H9zM10 12h8v4h-8zM7 18h14l1 3H6z",
  model: "M12 3 4 7.5v9L12 21l8-4.5v-9zM4 7.5l8 4.5 8-4.5M12 12v9",
  settings: "M12 8.5a3.5 3.5 0 1 0 0 7 3.5 3.5 0 0 0 0-7zM19.4 13.5l1.6 1.2-2 3.4-1.9-.7a7 7 0 0 1-2 1.2L14.8 21h-4l-.3-2.4a7 7 0 0 1-2-1.2l-1.9.7-2-3.4 1.6-1.2a7 7 0 0 1 0-2.4L4.6 9.9l2-3.4 1.9.7a7 7 0 0 1 2-1.2L10.8 3.6h4l.3 2.4a7 7 0 0 1 2 1.2l1.9-.7 2 3.4-1.6 1.2a7 7 0 0 1 0 2.4z",
  plus: "M12 5v14M5 12h14",
  menu: "M4 7h16M4 12h16M4 17h16",
  close: "M6 6l12 12M18 6 6 18",
  chevronLeft: "M15 6l-6 6 6 6",
  chevronRight: "M9 6l6 6-6 6",
  chevronsLeft: "M17 6l-6 6 6 6M11 6l-6 6 6 6",
  chevronsRight: "M7 6l6 6-6 6M13 6l6 6-6 6",
  search: "M10.5 4a6.5 6.5 0 1 0 0 13 6.5 6.5 0 0 0 0-13zM15.5 15.5 20 20",
  refresh: "M20 11a8 8 0 0 0-14.3-4.3L4 9M4 4v5h5M4 13a8 8 0 0 0 14.3 4.3L20 15M20 20v-5h-5",
  shield: "M12 3 5 6v5.5c0 4.3 3 8 7 9.5 4-1.5 7-5.2 7-9.5V6z",
  shieldCheck: "M12 3 5 6v5.5c0 4.3 3 8 7 9.5 4-1.5 7-5.2 7-9.5V6zM9 12l2 2 4-4",
  alert: "M12 4 2.8 19.5h18.4zM12 10v4M12 17v.01",
  info: "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM12 11v5M12 8v.01",
  check: "M5 12.5 10 17 19 7",
  checkCircle: "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM8 12.5l2.7 2.5L16 9.5",
  xCircle: "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM9 9l6 6M15 9l-6 6",
  download: "M12 4v11M7 10.5l5 5 5-5M5 20h14",
  upload: "M12 20V9M7 13.5l5-5 5 5M5 4h14",
  update: "M12 3a9 9 0 1 0 9 9M12 16V8M8.5 11.5 12 8l3.5 3.5M17 3h4v4",
  gpu: "M2.5 5h19v12h-19zM7 8h6v6H7zM15.5 8.5h3M15.5 11h3M15.5 13.5h3M5 17v2.5M8 17v2.5M11 17v2.5M14 17v2.5",
  terminal: "M3.5 5h17v14h-17zM7 9.5l3 2.5-3 2.5M12.5 15H17",
  clock: "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM12 7v5l3.5 2",
  disk: "M3 13 5.5 5h13L21 13v6H3zM3 13h18M7 16.5h.01M11 16.5h2",
  compare: "M8 4v16M16 4v16M4 8l4-4 4 4M12 16l4 4 4-4",
  play: "M7 5v14l11-7z",
  file: "M6 3h8l4 4v14H6zM14 3v4h4",
  code: "M9 8l-4 4 4 4M15 8l4 4-4 4",
  box: "M12 3 3.5 7.5v9L12 21l8.5-4.5v-9zM3.5 7.5 12 12l8.5-4.5M12 12v9M7.7 5.3l8.5 4.5",
  queue: "M4 6h12M4 12h12M4 18h8M18 15v6M15 18h6",
  activity: "M3 12h4l3-7 4 14 3-7h4",
  archive: "M3.5 4h17v4h-17zM5 8v12h14V8M10 12h4",
  external: "M14 4h6v6M20 4l-9 9M18 14v6H4V6h6",
  copy: "M8 8h12v12H8zM4 16V4h12",
  trash: "M4 7h16M10 11v6M14 11v6M6 7l1 13h10l1-13M9 7V4h6v3",
  sparkle: "M12 3 13.6 9.4 20 11l-6.4 1.6L12 19l-1.6-6.4L4 11l6.4-1.6z",
  openshift: "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM4.5 9.5l15 5M5.5 15l13-6",
  chat: "M4 5h16v11H9l-5 4z",
  training: "M3 19h18M6 16V10M10 16V6M14 16v-4M18 16V8",
  airgap: "M3.5 12h5M15.5 12h5M8.5 8v8M15.5 8v8",
} as const;

export type IconName = keyof typeof PATHS;

export function Icon({ name, size = 16, label, className }: {
  name: IconName; size?: number; label?: string; className?: string;
}) {
  return (
    <svg
      className={`icon${className ? ` ${className}` : ""}`}
      viewBox="0 0 24 24" width={size} height={size} fill="none" stroke="currentColor" strokeWidth={1.6}
      strokeLinecap="round" strokeLinejoin="round"
      role={label ? "img" : undefined} aria-label={label} aria-hidden={label ? undefined : true}
    >
      <path d={PATHS[name]} />
    </svg>
  );
}
