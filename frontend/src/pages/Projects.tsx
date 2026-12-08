import { useMemo, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router";
import { api, formatBytes, formatWhen, Project, UpdateResult } from "../api";
import { Icon } from "../components/Icons";
import {
  Banner, baseLabel, Card, Empty, Field, PageHeader, PageSkeleton, SevInline, StatusPill, useLoad, useMedia, usePoll,
} from "../components/ui";

type Filter = "all" | "updates" | "failed" | "unscanned" | "unbuilt";

const FILTERS: { id: Filter; label: string; test: (p: Project) => boolean }[] = [
  { id: "all", label: "All", test: () => true },
  { id: "updates", label: "Base updates", test: (p) => p.base_update_available },
  { id: "failed", label: "Last build failed", test: (p) => p.latest_build?.status === "failed" },
  { id: "unscanned", label: "Not scanned", test: (p) => Boolean(p.image) && p.scan?.state !== "completed" },
  { id: "unbuilt", label: "Never built", test: (p) => !p.image },
];

function ImportForm({ onClose }: { onClose: () => void }) {
  const navigate = useNavigate();
  const [name, setName] = useState("");
  const [text, setText] = useState("");
  const [error, setError] = useState<string | null>(null);

  async function runImport() {
    setError(null);
    try {
      const project = await api.importProject({ name, containerfile: text });
      navigate(`/projects/${project.id}`);
    } catch (exc) {
      setError((exc as Error).message);
    }
  }

  return (
    <Card title="Import an existing Dockerfile or Containerfile" actions={
      <button className="ghost icon-button" onClick={onClose} aria-label="Close import"><Icon name="close" /></button>
    }>
      {error && <Banner>{error}</Banner>}
      <div className="grid two" style={{ gap: "0 1rem" }}>
        <Field label="Image name" hint="Lowercase letters, digits and dashes.">
          <input value={name} onChange={(event) => setName(event.target.value)} placeholder="imported-image" />
        </Field>
        <Field label="Upload a file instead of pasting">
          <input type="file" onChange={async (event) => {
            const file = event.target.files?.[0];
            if (file) setText(await file.text());
          }} />
        </Field>
      </div>
      <Field label="Dockerfile or Containerfile"
        hint="The first FROM line becomes the base image; the image opens in Advanced mode.">
        <textarea value={text} onChange={(event) => setText(event.target.value)}
          placeholder={"FROM alpine:3.22\nRUN apk add --no-cache git"} />
      </Field>
      <div className="row end">
        <button className="primary" onClick={runImport} disabled={!name || !text.trim()}>Import</button>
      </div>
    </Card>
  );
}

/** The selected image beside the list on wide screens. */
function ImageSummary({ project, check, onBuilt }: {
  project: Project; check?: UpdateResult; onBuilt: () => void;
}) {
  const navigate = useNavigate();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const image = project.image;

  async function build() {
    setBusy(true);
    setError(null);
    try {
      const started = await api.startBuild(project.id);
      onBuilt();
      navigate(`/builds/${started.id}`);
    } catch (exc) {
      setError((exc as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card>
      <div className="card-head">
        <div style={{ minWidth: 0, marginRight: "auto" }}>
          <h2>{project.name}</h2>
          {project.description && <div className="faint">{project.description}</div>}
        </div>
        <Link className="button small" to={`/projects/${project.id}`}>Open</Link>
      </div>
      {error && <Banner>{error}</Banner>}
      <dl className="kv">
        <dt>Repository</dt><dd className="mono">{project.repository}</dd>
        <dt>Base image</dt><dd className="mono">{project.base_image ?? "-"}</dd>
        <dt>Mode</dt><dd>{project.mode === "gui" ? "GUI managed" : "Advanced (own Containerfile)"}</dd>
        <dt>In use</dt>
        <dd>{image ? <><span className="mono">{image.version}</span> · {image.architecture} · {formatBytes(image.image_size)}</> : "Not built yet"}</dd>
        {image && <><dt>Built</dt><dd>{formatWhen(image.finished_at ?? image.created_at)}</dd></>}
        {image?.image_digest && <><dt>Digest</dt><dd className="mono" style={{ fontSize: "0.74rem" }}>{image.image_digest}</dd></>}
        {image?.base_digest && <><dt>Base digest</dt><dd className="mono" style={{ fontSize: "0.74rem" }}>{image.base_digest}</dd></>}
        <dt>Security</dt>
        <dd>{image ? <SevInline severity={project.scan?.severity} state={project.scan?.state} /> : "-"}
          {project.scan?.sbom && <span className="faint"> · SBOM</span>}</dd>
        <dt>Base update</dt>
        <dd>
          {check ? check.detail
            : project.base_update_available ? "A newer base image is available"
            : project.base_checked_at ? `Current (checked ${formatWhen(project.base_checked_at)})` : "Not checked"}
        </dd>
        <dt>Builds</dt><dd>{project.build_count ?? 0}{project.latest_build && <> · last <StatusPill status={project.latest_build.status} /></>}</dd>
      </dl>
      <div className="row" style={{ marginTop: "0.9rem" }}>
        <button className="primary" onClick={build} disabled={busy}>
          <Icon name="hammer" />{busy ? "Starting…" : `Build ${project.next_version}`}
        </button>
        {image && <Link className="button" to={`/builds/${image.id}`}>Image details</Link>}
        {image && <Link className="button" to={`/builds/${image.id}#security`}><Icon name="shield" />Security</Link>}
        {(project.build_count ?? 0) > 1 && <Link className="button" to={`/projects/${project.id}#compare`}><Icon name="compare" />Compare</Link>}
      </div>
      {project.containerfile && (
        <details style={{ marginTop: "0.9rem" }}>
          <summary>Containerfile</summary>
          <pre className="code" style={{ maxHeight: "40vh" }}>{project.containerfile}</pre>
        </details>
      )}
    </Card>
  );
}

export default function Projects() {
  const navigate = useNavigate();
  const [params, setParams] = useSearchParams();
  const wide = useMedia("(min-width: 1280px)");
  const { data, error, loading, reload } = useLoad(() => api.projects());
  usePoll(reload, Boolean(data?.some((p) => p.latest_build && ["queued", "preparing", "pulling", "building", "testing", "exporting"].includes(p.latest_build.status))), 5000);
  const [importing, setImporting] = useState(params.get("import") === "1");
  const [filter, setFilter] = useState<Filter>(params.get("updates") === "1" ? "updates" : "all");
  const [query, setQuery] = useState("");
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [checks, setChecks] = useState<Record<string, UpdateResult>>({});
  const [working, setWorking] = useState<"check" | "rebuild" | null>(null);
  const [message, setMessage] = useState<{ error: boolean; text: string } | null>(null);
  const selectedId = params.get("selected");

  const shown = useMemo(() => {
    const test = FILTERS.find((f) => f.id === filter)!.test;
    const needle = query.trim().toLowerCase();
    return (data ?? []).filter((p) => test(p) && (!needle
      || `${p.name} ${p.description} ${p.base_image ?? ""} ${p.repository}`.toLowerCase().includes(needle)));
  }, [data, filter, query]);
  const selected = wide ? (data ?? []).find((p) => p.id === selectedId) ?? null : null;
  const pickedIds = [...picked].filter((id) => data?.some((p) => p.id === id));
  const allShownPicked = shown.length > 0 && shown.every((p) => picked.has(p.id));

  function open(project: Project) {
    if (wide) setParams((prev) => { const next = new URLSearchParams(prev); next.set("selected", project.id); return next; }, { replace: true });
    else navigate(`/projects/${project.id}`);
  }
  function toggle(id: string) {
    setPicked((prev) => { const next = new Set(prev); if (next.has(id)) next.delete(id); else next.add(id); return next; });
  }

  async function checkUpdates() {
    setWorking("check");
    setMessage(null);
    try {
      const result = await api.checkUpdates(pickedIds);
      setChecks(Object.fromEntries(result.results.map((row) => [row.project_id, row])));
      const failed = result.results.filter((row) => row.status === "error");
      setMessage({ error: false, text: `Checked ${result.results.length} images: ${result.updates} with a newer base image`
        + (failed.length ? `, ${failed.length} could not be checked (${failed[0].name}: ${failed[0].detail})` : "") + "." });
      if (result.updates) setPicked(new Set(result.results.filter((row) => row.update_available).map((row) => row.project_id)));
      reload();
    } catch (exc) {
      setMessage({ error: true, text: (exc as Error).message });
    } finally {
      setWorking(null);
    }
  }

  async function rebuild() {
    setWorking("rebuild");
    setMessage(null);
    try {
      const result = await api.rebuildImages(pickedIds);
      const refused = result.refused.map((row) => `${row.name ?? row.project_id}: ${row.error}`);
      const queued = result.queued.map((b) => `${b.project_name} ${b.version}`);
      setMessage({ error: queued.length === 0, text: (queued.length
        ? `Queued ${queued.length} new version${queued.length === 1 ? "" : "s"}: ${queued.join(", ")}. `
          + "Each build pulls the current base, runs its tests and is scanned when scanning is on."
        : "Nothing was queued.") + (refused.length ? ` Not queued: ${refused.join("; ")}.` : "") });
      setPicked(new Set());
      reload();
    } catch (exc) {
      setMessage({ error: true, text: (exc as Error).message });
    } finally {
      setWorking(null);
    }
  }

  if (loading && !data) return <PageSkeleton />;

  return (
    <div className="page">
      <PageHeader
        title="Images"
        lede="Each image keeps its definition, every version it was built as, and their scans."
        actions={<>
          <button onClick={() => setImporting((value) => !value)}><Icon name="upload" />Import Dockerfile</button>
          <Link className="button primary" to="/projects/new"><Icon name="plus" />New image</Link>
        </>}
      />

      {importing && <ImportForm onClose={() => setImporting(false)} />}
      {error && <Banner>{error}</Banner>}
      {message && (message.error ? <Banner>{message.text}</Banner> : <Banner kind="info">{message.text}</Banner>)}

      {data && data.length === 0 ? (
        <Card><Empty icon="layers">No images yet. <Link to="/projects/new">Create your first image</Link> or import a Dockerfile.</Empty></Card>
      ) : data && (
        <div className={`master-detail${selected ? " has-detail" : ""}`}>
          <Card>
            <div className="toolbar" style={{ marginBottom: "0.7rem" }}>
              <label className="search">
                <span className="sr-only">Search images</span>
                <Icon name="search" />
                <input type="search" value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Search name, base, repository" />
              </label>
              <label className="sr-only" htmlFor="image-filter">Show</label>
              <select id="image-filter" value={filter} onChange={(event) => setFilter(event.target.value as Filter)} style={{ width: "auto" }}>
                {FILTERS.map((f) => <option key={f.id} value={f.id}>{f.label} ({(data ?? []).filter(f.test).length})</option>)}
              </select>
              <span className="spacer" />
              <button onClick={checkUpdates} disabled={working !== null}
                title={pickedIds.length ? "Check the selected images" : "Check every image"}>
                <Icon name="refresh" />{working === "check" ? "Checking…" : pickedIds.length ? `Check ${pickedIds.length} for updates` : "Check for updates"}
              </button>
            </div>

            {pickedIds.length > 0 && (
              <div className="selection-bar" style={{ marginBottom: "0.7rem" }}>
                <strong>{pickedIds.length} selected</strong>
                <span className="spacer" />
                <button className="primary small" onClick={rebuild} disabled={working !== null}>
                  <Icon name="hammer" size={14} />{working === "rebuild" ? "Queueing…" : "Rebuild selected"}
                </button>
                <button className="ghost small" onClick={() => setPicked(new Set())}>Clear</button>
              </div>
            )}

            {shown.length === 0 ? <Empty icon="search">No image matches.</Empty> : (
              <div className="table-wrap">
                <table className="table">
                  <thead>
                    <tr>
                      <th className="check-cell">
                        <input type="checkbox" aria-label="Select all shown images" checked={allShownPicked}
                          onChange={() => setPicked(allShownPicked ? new Set() : new Set(shown.map((p) => p.id)))} />
                      </th>
                      <th>Image</th>
                      <th>Base</th>
                      <th>Version</th>
                      {!selected && <th>Arch</th>}
                      {!selected && <th className="num">Size</th>}
                      <th>Built</th>
                      <th>Security</th>
                      <th>Status</th>
                    </tr>
                  </thead>
                  <tbody>
                    {shown.map((project) => {
                      const check = checks[project.id];
                      const update = check ? check.update_available : project.base_update_available;
                      return (
                        <tr key={project.id} className={`clickable${project.id === selectedId && selected ? " selected" : ""}`}
                          onClick={() => open(project)}>
                          <td className="check-cell" onClick={(event) => event.stopPropagation()}>
                            <input type="checkbox" aria-label={`Select ${project.name}`} checked={picked.has(project.id)}
                              onChange={() => toggle(project.id)} />
                          </td>
                          <td data-label="Image" className="primary-cell">
                            <Link to={`/projects/${project.id}`} className="cell-title" style={{ color: "inherit" }}
                              onClick={(event) => { if (wide) { event.preventDefault(); open(project); } }}>
                              {project.name}
                            </Link>
                            {project.description && <div className="cell-sub">{project.description}</div>}
                          </td>
                          <td data-label="Base" className="dim nowrap">{baseLabel(project)}</td>
                          <td data-label="Version" className="mono">{project.image?.version ?? "-"}</td>
                          {!selected && <td data-label="Arch" className="dim">{project.image?.architecture ?? project.spec?.architecture ?? "-"}</td>}
                          {!selected && <td data-label="Size" className="num nowrap">{formatBytes(project.image?.image_size)}</td>}
                          <td data-label="Built" className="dim nowrap">{project.image ? formatWhen(project.image.finished_at ?? project.image.created_at) : "Never"}</td>
                          <td data-label="Security">{project.image ? <SevInline severity={project.scan?.severity} state={project.scan?.state} /> : <span className="faint">-</span>}</td>
                          <td data-label="Status">
                            <span className="row" style={{ gap: "0.3rem", flexWrap: "nowrap" }}>
                              {project.latest_build && project.latest_build.status !== "ready" && <StatusPill status={project.latest_build.status} />}
                              {update && <span className="pill info" title={project.base_image ?? ""}><Icon name="update" size={12} />update</span>}
                              {check?.status === "error" && <span className="pill unknown" title={check.detail}>check failed</span>}
                              {project.latest_build?.status === "ready" && !update && check?.status !== "error" && (
                                (check?.status === "current" || (!check && project.base_checked_at))
                                  ? <span className="pill ok" title="Base image checked: no newer one"><span className="dot" />current</span>
                                  : <StatusPill status="ready" />)}
                              {!project.latest_build && <span className="faint">-</span>}
                            </span>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </Card>
          {selected && (
            <div className="detail-pane">
              <ImageSummary project={selected} check={checks[selected.id]} onBuilt={reload} />
            </div>
          )}
        </div>
      )}
    </div>
  );
}
