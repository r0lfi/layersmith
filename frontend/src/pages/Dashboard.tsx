import { ReactNode, useEffect, useMemo, useState } from "react";
import { Link, useNavigate } from "react-router";
import { ActivityEvent, api, Build, BuildProgress, formatBytes, formatDuration, formatWhen, Stats } from "../api";
import { Icon, IconName } from "../components/Icons";
import { Coverage, SecurityActions, SeverityBar, StorageBar, StorageHeadline, StorageLegend, Trend } from "../components/Overview";
import { Banner, Card, Metric, PageHeader, PageSkeleton, StatusPill, useMedia } from "../components/ui";

export const QUICK: { label: string; hint: string; icon: IconName; to: string; gpu?: boolean; import?: boolean }[] = [
  { label: "Developer", hint: "Compilers, git and editors", icon: "code", to: "/projects/new?template=Developer" },
  { label: "Linux Admin", hint: "Inspection and troubleshooting", icon: "terminal", to: "/projects/new?template=Linux%20Admin" },
  { label: "Network Tools", hint: "Capture, DNS and connectivity", icon: "network", to: "/projects/new?template=Network%20Tools" },
  { label: "Ansible", hint: "Execution environment", icon: "box", to: "/projects/new?template=Ansible" },
  { label: "Kubernetes", hint: "kubectl, helm and friends", icon: "helm", to: "/projects/new?template=Kubernetes" },
  { label: "Minimal", hint: "A base with nothing extra", icon: "file", to: "/projects/new?template=Minimal" },
  { label: "OpenShift Admin Toolkit", hint: "oc, Helm, k9s, oc-mirror", icon: "openshift", to: "/projects/new?category=openshift" },
  { label: "opencode Shared Terminal", hint: "One shared coding-agent container", icon: "chat", to: "/projects/new?category=opencode" },
  { label: "AI / ML / GPU", hint: "PyTorch, CUDA, vLLM, TensorFlow", icon: "gpu", to: "/projects/new?category=ai-ml", gpu: true },
  { label: "GPU & LLM Benchmark", hint: "Token speed, latency, bandwidth", icon: "gauge", to: "/projects/new?category=gpu-benchmark", gpu: true },
  { label: "AI POC", hint: "Open WebUI, router and vLLM", icon: "sparkle", to: "/projects/new?category=llm-stack", gpu: true },
  { label: "LLM Training", hint: "LoRA/QLoRA, LLaMA-Factory", icon: "training", to: "/projects/new?category=llm-training", gpu: true },
  { label: "Import Dockerfile", hint: "Build a file you already have", icon: "upload", to: "/projects?import=1", import: true },
];

/** Seconds since a server time, refreshed every second while shown: elapsed time of a running build. */
function useElapsed(since?: string | null): number | null {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!since) return;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [since]);
  if (!since) return null;
  const start = new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(since) ? since : `${since}Z`).getTime();
  return Math.max(0, (now - start) / 1000);
}

function RunningBuild({ build }: { build: Build & { progress?: BuildProgress } }) {
  const elapsed = useElapsed(build.status === "queued" ? null : build.started_at);
  const p = build.progress;
  const pct = p?.step && p.steps ? Math.round((p.step / p.steps) * 100) : null;
  return (
    <li className="run">
      <div className="run-head">
        <Link to={`/builds/${build.id}`} className="cell-title">{build.project_name ?? "-"} <span className="mono dim">{build.version}</span></Link>
        <StatusPill status={build.status} />
      </div>
      {build.status !== "queued" && (
        <div className={`meter run-meter${pct === null ? " indeterminate" : ""}`} role="progressbar"
          aria-label={`${build.project_name} progress`} aria-valuenow={pct ?? undefined} aria-valuemin={0} aria-valuemax={100}>
          <span style={{ width: pct === null ? undefined : `${pct}%` }} />
        </div>
      )}
      <div className="run-meta">
        <span>{p?.stage ?? build.status}{p?.step && p.steps ? ` · step ${p.step} of ${p.steps}` : ""}</span>
        {elapsed !== null && <span className="mono">{formatDuration(elapsed)}</span>}
        <Link to={`/builds/${build.id}#log`} className="run-log"><Icon name="logs" size={13} />Live log</Link>
      </div>
    </li>
  );
}

function BuildOverview({ stats }: { stats: Stats }) {
  const failedTotal = stats.by_status.failed ?? 0;
  const last = stats.recent[0];
  return (
    <Card title="Build overview" actions={<Link className="button small ghost" to="/builds">All builds</Link>}>
      {stats.active.length === 0 ? (
        <div className="quiet-line"><Icon name="checkCircle" size={15} className="ok-text" />
          <span>Nothing building or queued{last ? `; last build ${formatWhen(last.finished_at ?? last.created_at)}` : ""}.</span>
        </div>
      ) : (
        <ul className="runs">{stats.active.map((build) => <RunningBuild key={build.id} build={build} />)}</ul>
      )}
      <div className="sub-head">
        <h3>Needs attention</h3>
        {failedTotal > 0 && <Link to="/builds?filter=failed" className="small-text">{failedTotal} failed</Link>}
      </div>
      {stats.failed.length === 0 ? (
        <div className="quiet-line"><Icon name="checkCircle" size={15} className="ok-text" /><span>No failed builds.</span></div>
      ) : (
        <ul className="list">
          {stats.failed.slice(0, 4).map((build) => (
            <li key={build.id}>
              <Icon name="xCircle" size={15} className="fail-text" />
              <div className="grow">
                <Link to={`/builds/${build.id}`} className="cell-title">{build.project_name ?? "-"} <span className="mono dim">{build.version}</span></Link>
                <div className="cell-sub">{formatWhen(build.finished_at ?? build.created_at)}{build.error ? ` · ${build.error}` : ""}</div>
              </div>
              <Link to={`/builds/${build.id}#log`} className="button small ghost">Log</Link>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

function SecurityCard({ stats }: { stats: Stats }) {
  const navigate = useNavigate();
  const [note, setNote] = useState<{ text: string; error: boolean } | null>(null);
  const s = stats.security;
  const shown = s.images.slice(0, 5);
  const max = Math.max(1, ...shown.map((row) => row.critical + row.high));
  return (
    <Card title="Image security" actions={<Link className="button small ghost" to="/security">Security</Link>}>
      {s.scanned === 0 && s.unscanned === 0 ? (
        <div className="quiet-line"><Icon name="shield" size={15} /><span>No image has been built yet.</span></div>
      ) : (
        <>
          <div className="sev-totals">
            <div><span className="sev-num c">{s.critical}</span><span>critical</span>
              {s.fixable && <span className="faint">{s.fixable.critical} fixable</span>}</div>
            <div><span className="sev-num h">{s.high}</span><span>high</span>
              {s.fixable && <span className="faint">{s.fixable.high} fixable</span>}</div>
          </div>
          <Coverage security={s} />
          {note && <p className={note.error ? "fail-text small-text" : "faint small-text"} role="status">{note.text}</p>}
          {shown.length === 0 ? (
            s.scanned > 0 && <div className="quiet-line"><Icon name="shieldCheck" size={15} className="ok-text" />
              <span>No critical or high findings in the {s.scanned} scanned images.</span></div>
          ) : (
            <ul className="list sev-list">
              {shown.map((row) => (
                <li key={row.build_id} className="clickable" onClick={() => navigate(`/builds/${row.build_id}#security`)}>
                  <div className="grow">
                    <div className="sev-row-head">
                      <Link to={`/builds/${row.build_id}#security`} className="cell-title" onClick={(e) => e.stopPropagation()}>
                        {row.name} <span className="mono dim">{row.version}</span>
                      </Link>
                      <Trend image={row} />
                      <span className="sev-inline">
                        <span className={row.critical ? "c" : "zero"}><b>{row.critical}</b> C</span>
                        <span className={row.high ? "h" : "zero"}><b>{row.high}</b> H</span>
                      </span>
                    </div>
                    <SeverityBar image={row} max={max} />
                    <div className="cell-sub">
                      {row.fixable_critical + row.fixable_high} of {row.critical + row.high} have a fix
                      <SecurityActions image={row} onDone={(text, error) => setNote({ text, error })} />
                    </div>
                  </div>
                </li>
              ))}
            </ul>
          )}
          {(s.awaiting?.length ?? 0) > 0 && (
            <div className="awaiting">
              <span className="warn-text"><Icon name="clock" size={13} /> Awaiting scan:</span>{" "}
              {s.awaiting!.slice(0, 4).map((row, index) => (
                <span key={row.build_id}>{index > 0 && ", "}<Link to={`/builds/${row.build_id}#security`}>{row.name}</Link></span>
              ))}
              {s.awaiting!.length > 4 && <Link to="/security"> and {s.awaiting!.length - 4} more</Link>}
            </div>
          )}
        </>
      )}
    </Card>
  );
}

function Updates({ stats }: { stats: Stats }) {
  const [checking, setChecking] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [updates, setUpdates] = useState(stats.updates.available);
  useEffect(() => setUpdates(stats.updates.available), [stats.updates.available]);

  async function check() {
    setChecking(true);
    setMessage(null);
    try {
      const result = await api.checkUpdates();
      const errors = result.results.filter((row) => row.status === "error").length;
      setUpdates(result.results.filter((row) => row.update_available)
        .map((row) => ({ project_id: row.project_id, name: row.name, base_image: row.base_image, checked_at: null })));
      setMessage(`${result.results.length} checked, ${result.updates} with a newer base`
        + (errors ? `, ${errors} could not be checked` : ""));
    } catch (exc) {
      setMessage((exc as Error).message);
    } finally {
      setChecking(false);
    }
  }

  return (
    <Card title="Base image updates" actions={
      <button className="small" onClick={check} disabled={checking}>
        <Icon name="refresh" size={14} />{checking ? "Checking…" : "Check now"}
      </button>
    }>
      {message && <p className="faint small-text" role="status" style={{ marginTop: 0 }}>{message}</p>}
      {updates.length === 0 ? (
        <div className="quiet-line">
          <Icon name={stats.updates.checked_at || message ? "checkCircle" : "info"} size={15}
            className={stats.updates.checked_at || message ? "ok-text" : undefined} />
          <span>{stats.updates.checked_at || message ? "Every checked base image is current" : "Base images have not been checked yet"}
            {stats.updates.checked_at && <span className="faint"> · checked {formatWhen(stats.updates.checked_at)}</span>}</span>
        </div>
      ) : (
        <>
          <ul className="list">
            {updates.slice(0, 5).map((row) => (
              <li key={row.project_id}>
                <Icon name="update" size={15} className="info-text" />
                <div className="grow">
                  <Link to={`/projects/${row.project_id}`} className="cell-title">{row.name}</Link>
                  <div className="cell-sub mono">{row.base_image}</div>
                </div>
              </li>
            ))}
          </ul>
          <div className="row end" style={{ marginTop: "0.5rem" }}>
            <Link className="button small" to="/projects?updates=1">Review and rebuild {updates.length}</Link>
          </div>
        </>
      )}
    </Card>
  );
}

const FILTERS: { id: "all" | ActivityEvent["kind"]; label: string }[] = [
  { id: "all", label: "All" }, { id: "build", label: "Builds" }, { id: "release", label: "Releases" },
  { id: "failed", label: "Failed" }, { id: "security", label: "Security" }, { id: "update", label: "Updates" },
];
const KIND_ICON: Record<ActivityEvent["kind"], IconName> = {
  build: "hammer", release: "layers", failed: "xCircle", security: "shield", update: "update",
};

function eventMeta(event: ActivityEvent): ReactNode {
  switch (event.kind) {
    case "release":
      return <>#{event.number} ready{event.image_size ? ` · ${formatBytes(event.image_size)}` : ""}{event.duration_seconds ? ` · ${formatDuration(event.duration_seconds)}` : ""}{event.reason && event.reason !== "build" ? ` · ${event.reason.replace("_", " ")}` : ""}</>;
    case "failed":
      return <>#{event.number} {event.status}{event.error ? ` · ${event.error}` : ""}</>;
    case "security":
      return event.status === "failed" ? <>scan failed{event.error ? ` · ${event.error}` : ""}</>
        : <>scanned · <span className={event.critical ? "fail-text" : undefined}>{event.critical} critical</span>, <span className={event.high ? "sev-h-text" : undefined}>{event.high} high</span></>;
    case "update":
      return event.status === "update" ? <>newer base available · <span className="mono">{event.base_image}</span></> : <>base image current</>;
    default:
      return <>#{event.number} {event.status}</>;
  }
}

function Activity({ stats }: { stats: Stats }) {
  const [filter, setFilter] = useState<(typeof FILTERS)[number]["id"]>("all");
  const events = useMemo(() => (stats.activity ?? []).filter((e) => filter === "all" || e.kind === filter).slice(0, 8),
    [stats.activity, filter]);
  return (
    <Card title="Activity" actions={
      <div className="seg seg-small" role="group" aria-label="Show">
        {FILTERS.map((f) => (
          <button key={f.id} type="button" className={filter === f.id ? "on" : ""} aria-pressed={filter === f.id}
            onClick={() => setFilter(f.id)}>{f.label}</button>
        ))}
      </div>
    }>
      {events.length === 0 ? (
        <div className="quiet-line"><Icon name="activity" size={15} /><span>Nothing to show{filter !== "all" ? " for this filter" : " yet"}.</span></div>
      ) : (
        <ul className="list activity">
          {events.map((event, index) => (
            <li key={`${event.kind}-${event.link}-${index}`}>
              <span className={`kind kind-${event.kind}${event.kind === "security" && (event.critical ?? 0) > 0 ? " bad" : ""}${event.kind === "update" && event.status === "update" ? " info" : ""}`}>
                <Icon name={KIND_ICON[event.kind]} size={14} />
              </span>
              <div className="grow">
                <Link to={event.link} className="cell-title">{event.title}</Link>
                <div className="cell-sub">{eventMeta(event)}</div>
              </div>
              <time className="faint small-text" dateTime={event.at}>{formatWhen(event.at)}</time>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

function StorageCard({ stats }: { stats: Stats }) {
  const storage = stats.storage;
  return (
    <Card title="Storage" actions={<Link className="button small ghost" to="/storage">Manage</Link>}>
      {!storage ? <p className="faint">Storage figures need a newer server.</p> : (
        <>
          <StorageHeadline storage={storage} />
          <StorageBar storage={storage} />
          <StorageLegend storage={storage} compact />
        </>
      )}
    </Card>
  );
}

/** The columns the lower panels are stacked in, by width. Each column is its own stack, so a short
 *  panel never leaves a hole beside a tall one; panels only move when the window is resized. */
function useColumns(): ("overview" | "security" | "updates" | "activity" | "storage")[][] {
  const ultra = useMedia("(min-width: 2400px)");
  const wide = useMedia("(min-width: 1280px)");
  const medium = useMedia("(min-width: 900px)");
  if (ultra) return [["overview", "updates"], ["security"], ["activity"], ["storage"]];
  if (wide) return [["overview", "updates"], ["security", "storage"], ["activity"]];
  if (medium) return [["overview", "updates", "storage"], ["security", "activity"]];
  return [["overview", "security", "updates", "activity", "storage"]];
}

export default function Dashboard({ activity, error }: { activity: Stats | null; error: string | null }) {
  const navigate = useNavigate();
  const columns = useColumns();
  if (!activity) return error ? <Banner>Cannot reach the LayerSmith server: {error}</Banner> : <PageSkeleton />;
  const stats = activity;
  const failedTotal = stats.by_status.failed ?? 0;
  const severe = stats.security.critical + stats.security.high;
  const level = stats.storage?.level;
  const panels = {
    overview: <BuildOverview stats={stats} />, security: <SecurityCard stats={stats} />, updates: <Updates stats={stats} />,
    activity: <Activity stats={stats} />, storage: <StorageCard stats={stats} />,
  };

  return (
    <div className="page dashboard">
      <PageHeader title="Dashboard" lede="What is building, what needs attention, and what is in use." />

      <section className="metrics" aria-label="Key figures">
        <Metric icon="layers" label="Images" value={stats.projects} sub={`${stats.images} built versions`} to="/projects" />
        <Metric icon="hammer" label="Active builds" value={stats.running}
          sub={stats.queued ? `${stats.queued} queued` : "Queue empty"} tone={stats.running ? "info" : undefined} to="/builds?filter=active" />
        <Metric icon="xCircle" label="Failed builds" value={failedTotal} sub={`of ${stats.builds} builds`}
          tone={failedTotal ? "fail" : undefined} to="/builds?filter=failed" />
        <Metric icon="shield" label="Critical + high" value={stats.security.scanned ? severe : "N/A"}
          sub={stats.security.scanned
            ? (stats.security.unscanned ? `${stats.security.unscanned} images not scanned` : `all ${stats.security.scanned} scanned`)
            : "No image has been scanned"}
          // Clean only when every image in use was scanned: an unscanned image is unknown, not healthy.
          tone={!stats.security.scanned ? undefined : severe ? "fail" : stats.security.unscanned ? "warn" : "ok"} to="/security" />
        <Metric icon="update" label="Base updates" value={stats.updates.checked ? stats.updates.available.length : "N/A"}
          sub={stats.updates.checked_at ? `checked ${formatWhen(stats.updates.checked_at)}` : "Not checked yet"}
          tone={stats.updates.available.length ? "warn" : undefined} to="/projects?updates=1" />
        <Metric icon="archive" label="Archives" value={formatBytes(stats.storage_bytes)}
          sub={stats.airgap_bytes ? `+ ${formatBytes(stats.airgap_bytes)} air-gap bundles` : "image exports"} to="/storage" />
        <Metric icon="disk" label="Disk free" value={stats.disk ? formatBytes(stats.disk.free) : "N/A"}
          sub={stats.disk ? `of ${formatBytes(stats.disk.total)}${stats.storage?.percent != null ? `, ${Math.round(stats.storage.percent)} % used` : ""}` : "Not measurable"}
          tone={level === "critical" || level === "high" ? "fail" : level === "warn" ? "warn" : undefined} to="/storage" />
        <Metric icon="model" label="Models" value={stats.models.count}
          sub={stats.models.count ? formatBytes(stats.models.bytes) : "None downloaded"} to="/models" />
      </section>

      <section className="card quick-card" aria-labelledby="quick-title">
        <div className="card-head">
          <h2 id="quick-title">Quick build</h2>
          <Link className="button small ghost" to="/projects/new">All options</Link>
        </div>
        <div className="quick-grid">
          {QUICK.map((item) => (
            <button key={item.label} type="button" className={`quick${item.gpu ? " gpu" : ""}${item.import ? " import" : ""}`}
              onClick={() => navigate(item.to)} title={`${item.label}: ${item.hint}`}>
              <Icon name={item.icon} size={18} />
              <span className="quick-text"><strong>{item.label}</strong><span>{item.hint}</span></span>
            </button>
          ))}
        </div>
      </section>

      <div className="dash-cols" style={{ gridTemplateColumns: `repeat(${columns.length}, minmax(0, 1fr))` }}>
        {columns.map((column, index) => (
          <div className="dash-col" key={index}>{column.map((id) => <div key={id} className="dash-slot">{panels[id]}</div>)}</div>
        ))}
      </div>
    </div>
  );
}
