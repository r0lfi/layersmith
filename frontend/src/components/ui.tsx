import { CSSProperties, KeyboardEvent, PointerEvent, ReactNode, useEffect, useRef, useState } from "react";
import { Link } from "react-router";
import { ACTIVE, BuildStatus } from "../api";
import { Icon, IconName } from "./Icons";

export function Card({ title, actions, children }: { title?: ReactNode; actions?: ReactNode; children: ReactNode }) {
  return (
    <section className="card">
      {(title || actions) && (
        <div className="card-head">
          {typeof title === "string" ? <h2>{title}</h2> : title}
          {actions}
        </div>
      )}
      {children}
    </section>
  );
}

export function Stat({ value, label }: { value: ReactNode; label: string }) {
  return (
    <div className="stat">
      <div className="stat-value">{value}</div>
      <div className="stat-label">{label}</div>
    </div>
  );
}

export function StatusPill({ status }: { status: BuildStatus }) {
  const group = status === "ready" ? "ready"
    : status === "failed" || status === "cancelled" ? "failed"
    : status === "queued" ? "queued"
    : "running";
  return (
    <span className={`pill ${group}`}>
      <span className="dot" aria-hidden="true" />
      {status}
    </span>
  );
}

export function isActive(status: BuildStatus): boolean {
  return ACTIVE.includes(status);
}

const BANNER_ICON: Record<string, IconName> = { error: "xCircle", warn: "alert", info: "info" };

export function Banner({ kind = "error", children }: { kind?: "error" | "warn" | "info"; children: ReactNode }) {
  return (
    <div className={`banner ${kind}`} role={kind === "error" ? "alert" : "status"}>
      <Icon name={BANNER_ICON[kind]} />
      <div>{children}</div>
    </div>
  );
}

export function Empty({ children, icon }: { children: ReactNode; icon?: IconName }) {
  return <div className="empty">{icon && <Icon name={icon} size={22} />}{children}</div>;
}

/** Every page starts with this: one h1, an optional line on what the page is for, and its main actions. */
export function PageHeader({ title, lede, actions }: { title: ReactNode; lede?: ReactNode; actions?: ReactNode }) {
  return (
    <div className="page-head">
      <div>
        <h1>{title}</h1>
        {lede && <p className="lede">{lede}</p>}
      </div>
      {actions && <div className="actions">{actions}</div>}
    </div>
  );
}

/** A key figure. `tone` only when the value is a status; a value the server does not know is shown as N/A. */
export function Metric({ label, value, sub, icon, tone, to }: {
  label: string; value: ReactNode; sub?: ReactNode; icon?: IconName;
  tone?: "ok" | "warn" | "fail" | "info"; to?: string;
}) {
  const body = (
    <>
      <span className="metric-label">{icon && <Icon name={icon} size={14} />}{label}</span>
      <span className="metric-value">{value ?? "N/A"}</span>
      {sub && <span className="metric-sub">{sub}</span>}
    </>
  );
  const className = `metric${tone ? ` tone-${tone}` : ""}`;
  return to ? <Link className={className} to={to}>{body}</Link> : <div className={className}>{body}</div>;
}

export function Skeleton({ height = 16, width }: { height?: number; width?: number | string }) {
  return <div className="skeleton" style={{ height, width }} aria-hidden="true" />;
}

/** Loading placeholder for a page: header line and a few panels, not a spinner on an empty page. */
export function PageSkeleton() {
  return (
    <div className="page" aria-busy="true" aria-label="Loading">
      <Skeleton height={26} width="16rem" />
      <div className="metrics">{[0, 1, 2, 3].map((i) => <Skeleton key={i} height={62} />)}</div>
      <Skeleton height={220} />
    </div>
  );
}

/** Critical/high/medium counts of a scan, compactly; "not scanned" when there is no completed scan. */
export function SevInline({ severity, state }: { severity?: Record<string, number> | null; state?: string | null }) {
  if (!severity || state !== "completed") {
    return <span className="faint">{state && state !== "completed" ? state.replace("_", " ") : "Not scanned"}</span>;
  }
  const parts: [string, string, number][] = [["c", "Critical", severity.critical ?? 0], ["h", "High", severity.high ?? 0],
    ["m", "Medium", severity.medium ?? 0]];
  if (parts.every(([, , n]) => n === 0)) {
    return <span className="sev-inline" style={{ color: "var(--ok)" }}><Icon name="shieldCheck" size={14} />No C/H/M</span>;
  }
  return (
    <span className="sev-inline">
      {parts.map(([cls, name, n]) => (
        <span key={cls} className={n ? cls : "zero"} title={`${n} ${name.toLowerCase()}`}>
          <b>{n}</b> {name[0]}
        </span>
      ))}
    </span>
  );
}

/** Two panes with a draggable, keyboard-operable divider on wide screens; stacked on narrow ones.
 *  The width is remembered per `id`. */
export function Split({ id, left, right, initial = 50, min = 25, max = 75 }: {
  id: string; left: ReactNode; right: ReactNode; initial?: number; min?: number; max?: number;
}) {
  const key = `layersmith.split.${id}`;
  const [pct, setPct] = useState(() => {
    const stored = Number(localStorage.getItem(key));
    return stored >= min && stored <= max ? stored : initial;
  });
  const [dragging, setDragging] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  const clamp = (value: number) => Math.min(max, Math.max(min, value));
  useEffect(() => localStorage.setItem(key, String(pct)), [key, pct]);

  function move(event: PointerEvent) {
    if (!dragging || !box.current) return;
    const rect = box.current.getBoundingClientRect();
    setPct(clamp(((event.clientX - rect.left) / rect.width) * 100));
  }
  function keys(event: KeyboardEvent) {
    const step = event.shiftKey ? 10 : 2;
    if (event.key === "ArrowLeft") setPct((value) => clamp(value - step));
    else if (event.key === "ArrowRight") setPct((value) => clamp(value + step));
    else if (event.key === "Home") setPct(min);
    else if (event.key === "End") setPct(max);
    else return;
    event.preventDefault();
  }
  return (
    <div className="split-host">
    <div ref={box} className={`split${dragging ? " dragging" : ""}`} style={{ "--split": `${pct}%` } as CSSProperties}
      onPointerMove={move} onPointerUp={() => setDragging(false)} onPointerCancel={() => setDragging(false)}>
      <div className="split-pane">{left}</div>
      <button
        type="button" className="split-handle" role="separator" aria-orientation="vertical"
        aria-valuenow={Math.round(pct)} aria-valuemin={min} aria-valuemax={max} aria-label="Resize panels"
        onPointerDown={(event) => { (event.target as HTMLElement).setPointerCapture(event.pointerId); setDragging(true); }}
        onDoubleClick={() => setPct(initial)} onKeyDown={keys}
      />
      <div className="split-pane">{right}</div>
    </div>
    </div>
  );
}

/** Fetch-on-mount with loading and error state, and a manual reload. */
export function useLoad<T>(loader: () => Promise<T>, deps: unknown[] = []) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [tick, setTick] = useState(0);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    loader()
      .then((result) => {
        if (!cancelled) {
          setData(result);
          setError(null);
        }
      })
      .catch((exc: Error) => !cancelled && setError(exc.message))
      .finally(() => !cancelled && setLoading(false));
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, tick]);

  return { data, error, loading, reload: () => setTick((value) => value + 1), setData };
}

/** Poll while `active` is true; used for lists that contain running builds. */
export function usePoll(callback: () => void, active: boolean, intervalMs = 3000) {
  useEffect(() => {
    if (!active) return;
    const timer = setInterval(callback, intervalMs);
    return () => clearInterval(timer);
  }, [callback, active, intervalMs]);
}

export function Field({
  label, hint, children,
}: { label: string; hint?: ReactNode; children: ReactNode }) {
  return (
    <div className="field">
      <label>{label}</label>
      {children}
      {hint && <div className="field-hint">{hint}</div>}
    </div>
  );
}

/** Whether a CSS media query matches, kept current as the window changes. */
export function useMedia(query: string): boolean {
  const [matches, setMatches] = useState(() => window.matchMedia(query).matches);
  useEffect(() => {
    const list = window.matchMedia(query);
    const update = () => setMatches(list.matches);
    update();
    list.addEventListener("change", update);
    return () => list.removeEventListener("change", update);
  }, [query]);
  return matches;
}

/** The distribution and version a project's spec names, or the image reference of an imported one. */
export function baseLabel(project: { spec?: { base?: { distribution?: string; version?: string } }; base_image?: string | null }): string {
  const base = project.spec?.base;
  if (base?.distribution) return `${base.distribution}${base.version ? ` ${base.version}` : ""}`;
  return project.base_image?.replace(/^docker\.io\/(library\/)?/, "") ?? "-";
}
