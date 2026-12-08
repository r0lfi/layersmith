import { useState } from "react";
import { Link, useNavigate } from "react-router";
import { api, Build, formatBytes, formatDuration, formatWhen, Stats } from "../api";
import { Icon, IconName } from "../components/Icons";
import { Banner, Card, Empty, Metric, PageHeader, PageSkeleton, StatusPill } from "../components/ui";

const QUICK: { label: string; hint: string; icon: IconName; to: string; gpu?: boolean }[] = [
  { label: "Developer", hint: "Compilers, git and editors", icon: "code", to: "/projects/new?template=Developer" },
  { label: "Linux Admin", hint: "Inspection and troubleshooting", icon: "terminal", to: "/projects/new?template=Linux%20Admin" },
  { label: "Network Tools", hint: "Capture, DNS and connectivity", icon: "activity", to: "/projects/new?template=Network%20Tools" },
  { label: "Ansible", hint: "Execution environment", icon: "box", to: "/projects/new?template=Ansible" },
  { label: "Kubernetes", hint: "kubectl, helm and friends", icon: "layers", to: "/projects/new?template=Kubernetes" },
  { label: "Minimal", hint: "A base with nothing extra", icon: "file", to: "/projects/new?template=Minimal" },
  { label: "OpenShift Admin Toolkit", hint: "oc, Helm, k9s, oc-mirror, OpenShift AI", icon: "openshift", to: "/projects/new?category=openshift" },
  { label: "opencode Shared Terminal", hint: "One shared coding-agent container", icon: "chat", to: "/projects/new?category=opencode" },
  { label: "AI / ML / GPU", hint: "PyTorch, CUDA, vLLM, TensorFlow, Slurm", icon: "gpu", to: "/projects/new?category=ai-ml", gpu: true },
  { label: "GPU & LLM Benchmark", hint: "Token speed, latency, bandwidth", icon: "gpu", to: "/projects/new?category=gpu-benchmark", gpu: true },
  { label: "AI POC", hint: "Open WebUI, router and vLLM models", icon: "gpu", to: "/projects/new?category=llm-stack", gpu: true },
  { label: "LLM Training", hint: "LoRA/QLoRA, LLaMA-Factory", icon: "training", to: "/projects/new?category=llm-training", gpu: true },
  { label: "Import Dockerfile", hint: "Build a file you already have", icon: "upload", to: "/projects?import=1" },
];

function BuildRow({ build, meta }: { build: Build; meta?: string }) {
  const navigate = useNavigate();
  return (
    <li className="clickable" onClick={() => navigate(`/builds/${build.id}`)}>
      <div className="grow">
        <Link to={`/builds/${build.id}`} className="cell-title" style={{ color: "inherit" }}>
          {build.project_name ?? "-"} <span className="mono dim">{build.version}</span>
        </Link>
        <div className="cell-sub">#{build.number} · {meta ?? formatWhen(build.started_at ?? build.created_at)}</div>
      </div>
      <StatusPill status={build.status} />
    </li>
  );
}

function Updates({ stats }: { stats: Stats }) {
  const navigate = useNavigate();
  const [checking, setChecking] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [updates, setUpdates] = useState(stats.updates.available);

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
    <Card title="Available updates" actions={
      <button className="small" onClick={check} disabled={checking}>
        <Icon name="refresh" size={14} />{checking ? "Checking…" : "Check now"}
      </button>
    }>
      {message && <p className="faint" role="status" style={{ marginTop: 0 }}>{message}</p>}
      {updates.length === 0 ? (
        <Empty icon="checkCircle">
          {stats.updates.checked_at || message
            ? "Every checked base image is current."
            : "Base images have not been checked yet."}
          {stats.updates.checked_at && <div className="faint">Last check {formatWhen(stats.updates.checked_at)}</div>}
        </Empty>
      ) : (
        <>
          <ul className="list">
            {updates.map((row) => (
              <li key={row.project_id} className="clickable" onClick={() => navigate(`/projects/${row.project_id}`)}>
                <Icon name="update" />
                <div className="grow">
                  <div className="cell-title">{row.name}</div>
                  <div className="cell-sub mono">{row.base_image}</div>
                </div>
                <span className="pill info">base update</span>
              </li>
            ))}
          </ul>
          <div className="row end" style={{ marginTop: "0.6rem" }}>
            <Link className="button small" to="/projects?updates=1">Review and rebuild</Link>
          </div>
        </>
      )}
    </Card>
  );
}

export default function Dashboard({ activity, error }: { activity: Stats | null; error: string | null }) {
  const navigate = useNavigate();
  if (!activity) return error ? <Banner>Cannot reach the LayerSmith server: {error}</Banner> : <PageSkeleton />;
  const stats = activity;
  const failedTotal = stats.by_status.failed ?? 0;
  const severe = stats.security.critical + stats.security.high;
  const diskUse = stats.disk ? stats.disk.used / stats.disk.total : null;

  return (
    <div className="page">
      <PageHeader title="Dashboard" lede="What is building, what needs attention, and what is in use." />

      <section className="metrics" aria-label="Key figures">
        <Metric icon="layers" label="Images" value={stats.projects} sub={`${stats.images} built versions`} to="/projects" />
        <Metric icon="hammer" label="Active builds" value={stats.running}
          sub={stats.queued ? `${stats.queued} queued` : "Queue empty"} tone={stats.running ? "info" : undefined} to="/builds" />
        <Metric icon="xCircle" label="Failed builds" value={failedTotal} sub={`of ${stats.builds} builds`}
          tone={failedTotal ? "fail" : undefined} to="/builds" />
        <Metric icon="shield" label="Critical + high" value={stats.security.scanned ? severe : "N/A"}
          sub={stats.security.scanned
            ? `${stats.security.scanned} scanned, ${stats.security.unscanned} not`
            : "No image has been scanned"}
          tone={stats.security.scanned ? (severe ? "fail" : "ok") : undefined} />
        <Metric icon="update" label="Base updates" value={stats.updates.checked ? stats.updates.available.length : "N/A"}
          sub={stats.updates.checked_at ? `checked ${formatWhen(stats.updates.checked_at)}` : "Not checked yet"}
          tone={stats.updates.available.length ? "info" : undefined} to="/projects?updates=1" />
        <Metric icon="archive" label="Archives" value={formatBytes(stats.storage_bytes)}
          sub={stats.airgap_bytes ? `+ ${formatBytes(stats.airgap_bytes)} air-gap bundles` : "image exports"} />
        <Metric icon="disk" label="Disk free" value={stats.disk ? formatBytes(stats.disk.free) : "N/A"}
          sub={stats.disk ? `of ${formatBytes(stats.disk.total)} at ${stats.disk.path}` : "Not measurable"}
          tone={diskUse !== null && diskUse > 0.9 ? "fail" : diskUse !== null && diskUse > 0.8 ? "warn" : undefined} />
        <Metric icon="model" label="Models" value={stats.models.count}
          sub={stats.models.count ? formatBytes(stats.models.bytes) : "None downloaded"} to="/models" />
      </section>

      <div className="dash">
        <Card title="Build queue" actions={<Link className="button small ghost" to="/builds">All builds</Link>}>
          {stats.active.length === 0
            ? <Empty icon="hammer">Nothing is building. <Link to="/projects/new">Start a new image</Link>.</Empty>
            : <ul className="list">{stats.active.map((build) => <BuildRow key={build.id} build={build} />)}</ul>}
        </Card>

        <Card title="Failed builds">
          {stats.failed.length === 0
            ? <Empty icon="checkCircle">No failed builds.</Empty>
            : (
              <ul className="list">
                {stats.failed.map((build) => (
                  <BuildRow key={build.id} build={build}
                    meta={`${formatWhen(build.finished_at ?? build.created_at)}${build.error ? ` · ${build.error}` : ""}`} />
                ))}
              </ul>
            )}
        </Card>

        <Card title="Image security">
          {stats.security.scanned === 0 ? (
            <Empty icon="shield">
              No image in use has a completed scan. Scanning is set up under <Link to="/settings">Settings</Link>.
            </Empty>
          ) : stats.security.images.length === 0 ? (
            <Empty icon="shieldCheck">
              No critical or high findings in the {stats.security.scanned} scanned images.
              {stats.security.unscanned > 0 && <div className="faint">{stats.security.unscanned} images are not scanned.</div>}
            </Empty>
          ) : (
            <ul className="list">
              {stats.security.images.slice(0, 6).map((row) => (
                <li key={row.build_id} className="clickable" onClick={() => navigate(`/builds/${row.build_id}#security`)}>
                  <div className="grow">
                    <div className="cell-title">{row.name} <span className="mono dim">{row.version}</span></div>
                  </div>
                  <span className="sev-inline">
                    <span className={row.critical ? "c" : "zero"}><b>{row.critical}</b> critical</span>
                    <span className={row.high ? "h" : "zero"}><b>{row.high}</b> high</span>
                  </span>
                </li>
              ))}
            </ul>
          )}
        </Card>

        <Updates stats={stats} />

        <Card title="Recent releases" actions={<Link className="button small ghost" to="/projects">All images</Link>}>
          {stats.releases.length === 0
            ? <Empty icon="layers">No image has been built yet.</Empty>
            : (
              <ul className="list">
                {stats.releases.map((build) => (
                  <BuildRow key={build.id} build={build}
                    meta={`${formatWhen(build.finished_at)} · ${formatBytes(build.image_size)} · ${build.architecture}`} />
                ))}
              </ul>
            )}
        </Card>

        <Card title="Recent activity">
          {stats.recent.length === 0
            ? <Empty icon="activity">No builds yet. <Link to="/projects/new">Create your first image</Link>.</Empty>
            : (
              <ul className="list">
                {stats.recent.map((build) => (
                  <BuildRow key={build.id} build={build}
                    meta={`${formatWhen(build.started_at ?? build.created_at)}${build.duration_seconds ? ` · ${formatDuration(build.duration_seconds)}` : ""}${build.reason !== "build" ? ` · ${build.reason.replace("_", " ")}` : ""}`} />
                ))}
              </ul>
            )}
        </Card>

        <Card title="Storage">
          <dl className="kv">
            <dt>Image archives</dt><dd>{formatBytes(stats.storage_bytes)}</dd>
            <dt>Air-gap bundles</dt><dd>{formatBytes(stats.airgap_bytes)}</dd>
            <dt>Models</dt><dd>{formatBytes(stats.models.bytes)}</dd>
            {stats.disk && <><dt>Data volume</dt><dd className="mono">{stats.disk.path}</dd></>}
          </dl>
          {stats.disk && diskUse !== null && (
            <>
              <div className={`meter${diskUse > 0.9 ? " fail" : diskUse > 0.8 ? " warn" : ""}`} style={{ marginTop: "0.8rem" }}
                role="meter" aria-valuenow={Math.round(diskUse * 100)} aria-valuemin={0} aria-valuemax={100} aria-label="Disk used">
                <span style={{ width: `${Math.round(diskUse * 100)}%` }} />
              </div>
              <div className="faint" style={{ fontSize: "0.78rem" }}>
                {Math.round(diskUse * 100)} % used · {formatBytes(stats.disk.free)} free of {formatBytes(stats.disk.total)}
              </div>
            </>
          )}
        </Card>

        <div className="span-2"><Card title="Quick build">
          <div className="quick-grid">
            {QUICK.map((item) => (
              <button key={item.label} className={`quick${item.gpu ? " gpu" : ""}`} onClick={() => navigate(item.to)}>
                <Icon name={item.icon} size={18} />
                <div><strong>{item.label}</strong><span>{item.hint}</span></div>
              </button>
            ))}
          </div>
        </Card></div>
      </div>
    </div>
  );
}
