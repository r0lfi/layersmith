import { useEffect, useState } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { api, Build, formatBytes, formatDuration, formatWhen, Project } from "../api";
import { Icon } from "../components/Icons";
import { Banner, Card, Empty, Field, PageHeader, PageSkeleton, Split, StatusPill, useLoad } from "../components/ui";

/** Line diff by longest common subsequence; Containerfiles are short, so the quadratic table is fine. */
function lineDiff(before: string, after: string): { kind: "same" | "add" | "del"; text: string }[] {
  const a = before.split("\n").slice(0, 3000);
  const b = after.split("\n").slice(0, 3000);
  const table = Array.from({ length: a.length + 1 }, () => new Uint16Array(b.length + 1));
  for (let i = a.length - 1; i >= 0; i--)
    for (let j = b.length - 1; j >= 0; j--)
      table[i][j] = a[i] === b[j] ? table[i + 1][j + 1] + 1 : Math.max(table[i + 1][j], table[i][j + 1]);
  const out: { kind: "same" | "add" | "del"; text: string }[] = [];
  let i = 0;
  let j = 0;
  while (i < a.length && j < b.length) {
    if (a[i] === b[j]) { out.push({ kind: "same", text: a[i] }); i++; j++; }
    else if (table[i + 1][j] >= table[i][j + 1]) out.push({ kind: "del", text: a[i++] });
    else out.push({ kind: "add", text: b[j++] });
  }
  while (i < a.length) out.push({ kind: "del", text: a[i++] });
  while (j < b.length) out.push({ kind: "add", text: b[j++] });
  return out;
}

/** Two versions of one image side by side: base, size, packages and Containerfile. */
function Compare({ builds }: { builds: Build[] }) {
  const ready = builds.filter((b) => b.status === "ready" || b.status === "failed");
  const [leftId, setLeftId] = useState(ready[1]?.id ?? "");
  const [rightId, setRightId] = useState(ready[0]?.id ?? "");
  const [pair, setPair] = useState<[Build, Build] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [onlyChanges, setOnlyChanges] = useState(true);

  useEffect(() => {
    if (!leftId || !rightId) return;
    let cancelled = false;
    Promise.all([api.build(leftId), api.build(rightId)])
      .then(([left, right]) => !cancelled && setPair([left, right]))
      .catch((exc: Error) => !cancelled && setError(exc.message));
    return () => { cancelled = true; };
  }, [leftId, rightId]);

  if (ready.length < 2) return <Empty icon="compare">Two builds are needed to compare versions.</Empty>;
  const [left, right] = pair ?? [null, null];
  const added = left && right ? right.packages.filter((p) => !left.packages.includes(p)) : [];
  const removed = left && right ? left.packages.filter((p) => !right.packages.includes(p)) : [];
  const diff = left && right ? lineDiff(left.containerfile ?? "", right.containerfile ?? "") : [];
  const changed = diff.filter((line) => line.kind !== "same").length;
  const option = (b: Build) => <option key={b.id} value={b.id}>{b.version} (#{b.number}, {b.status})</option>;

  return (
    <>
      {error && <Banner>{error}</Banner>}
      <div className="row" style={{ marginBottom: "0.8rem" }}>
        <label className="sr-only" htmlFor="cmp-left">Older version</label>
        <select id="cmp-left" value={leftId} onChange={(event) => setLeftId(event.target.value)} style={{ width: "auto" }}>
          {ready.map(option)}
        </select>
        <Icon name="chevronRight" />
        <label className="sr-only" htmlFor="cmp-right">Newer version</label>
        <select id="cmp-right" value={rightId} onChange={(event) => setRightId(event.target.value)} style={{ width: "auto" }}>
          {ready.map(option)}
        </select>
      </div>
      {left && right && (
        <div className="stack">
          <div className="table-wrap">
            <table className="table">
              <thead><tr><th></th><th>{left.version}</th><th>{right.version}</th></tr></thead>
              <tbody>
                {([
                  ["Base", left.base_image, right.base_image],
                  ["Base digest", left.base_digest, right.base_digest],
                  ["Image digest", left.image_digest, right.image_digest],
                  ["Size", formatBytes(left.image_size), formatBytes(right.image_size)],
                  ["Architecture", left.architecture, right.architecture],
                  ["Built", formatWhen(left.finished_at), formatWhen(right.finished_at)],
                  ["Duration", formatDuration(left.duration_seconds), formatDuration(right.duration_seconds)],
                  ["Packages", String(left.packages.length), String(right.packages.length)],
                ] as [string, string | null | undefined, string | null | undefined][]).map(([label, a, b]) => (
                  <tr key={label}>
                    <td data-label="" className="dim nowrap">{label}</td>
                    <td data-label={left.version} className={label.includes("digest") || label === "Base" ? "mono" : ""}
                      style={label.includes("digest") ? { fontSize: "0.72rem" } : undefined}>{a ?? "-"}</td>
                    <td data-label={right.version} className={label.includes("digest") || label === "Base" ? "mono" : ""}
                      style={{ ...(label.includes("digest") ? { fontSize: "0.72rem" } : {}), ...(a !== b ? { color: "var(--accent)" } : {}) }}>
                      {b ?? "-"}{a !== b && <span className="sr-only"> (changed)</span>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="pkg-diff">
            <div><h3>Packages added ({added.length})</h3>{added.length ? <ul>{added.map((p) => <li key={p}>{p}</li>)}</ul> : <p className="faint">None</p>}</div>
            <div><h3>Packages removed ({removed.length})</h3>{removed.length ? <ul>{removed.map((p) => <li key={p}>{p}</li>)}</ul> : <p className="faint">None</p>}</div>
          </div>
          <div>
            <div className="row" style={{ marginBottom: "0.4rem" }}>
              <h3 style={{ marginRight: "auto" }}>Containerfile ({changed} changed lines)</h3>
              <label className="check"><input type="checkbox" checked={onlyChanges} onChange={(event) => setOnlyChanges(event.target.checked)} /><span>Changes only</span></label>
            </div>
            {changed === 0 ? <p className="faint">The Containerfiles are identical.</p> : (
              <div className="diff" role="region" aria-label="Containerfile difference" tabIndex={0}>
                {diff.filter((line) => !onlyChanges || line.kind !== "same").map((line, index) => (
                  <div key={index} className={line.kind}>{line.text || " "}</div>
                ))}
              </div>
            )}
          </div>
        </div>
      )}
    </>
  );
}

export default function ProjectDetail() {
  const { id = "" } = useParams();
  const navigate = useNavigate();
  const { data: project, error, loading, reload } = useLoad(() => api.project(id), [id]);
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [version, setVersion] = useState("");
  const [editing, setEditing] = useState(false);
  const [containerfile, setContainerfile] = useState("");

  useEffect(() => {
    if (project && window.location.hash === "#compare") document.getElementById("compare")?.scrollIntoView();
  }, [project?.id]); // eslint-disable-line react-hooks/exhaustive-deps

  if (error) return <Banner>{error}</Banner>;
  if (loading && !project) return <PageSkeleton />;
  if (!project) return null;
  const p: Project = project;

  async function act(action: () => Promise<unknown>) {
    setBusy(true);
    setActionError(null);
    try {
      await action();
      reload();
    } catch (exc) {
      setActionError((exc as Error).message);
    } finally {
      setBusy(false);
    }
  }

  const definition = (
    <Card title="Definition">
      <dl className="kv">
        <dt>Template</dt><dd>{p.template}</dd>
        {p.training && <>
          <dt>Stack</dt><dd>{p.training.stack_name}</dd>
          <dt>Add-ons</dt><dd>{p.training.addons.join(", ") || "none"}</dd>
        </>}
        <dt>Mode</dt><dd>{p.mode === "gui" ? "GUI managed" : "Advanced"}</dd>
        <dt>Base</dt><dd className="mono">{p.base_image ?? "-"}</dd>
        <dt>Base update</dt>
        <dd>{p.base_update_available ? "A newer base image is available"
          : p.base_checked_at ? `Current (checked ${formatWhen(p.base_checked_at)})` : "Not checked"}</dd>
        <dt>Architecture</dt><dd className="mono">{p.spec?.architecture ?? "amd64"}</dd>
        <dt>Next version</dt><dd className="mono">{p.next_version}</dd>
      </dl>
      <div style={{ marginTop: "0.9rem" }}>
        <Field label="Build a specific version" hint="Leave empty to use the next version. A version is built once and never overwritten.">
          <input value={version} onChange={(event) => setVersion(event.target.value)} placeholder={p.next_version} />
        </Field>
      </div>
      {p.packages && p.packages.length > 0 && (
        <details>
          <summary>Resolved packages ({p.packages.length})</summary>
          <p className="mono faint" style={{ wordBreak: "break-word", fontSize: "0.76rem" }}>{p.packages.join(" ")}</p>
        </details>
      )}
    </Card>
  );

  const editor = (
    <Card
      title="Containerfile"
      actions={
        p.mode === "advanced" ? (
          editing ? (
            <div className="row">
              <button className="ghost small" onClick={() => setEditing(false)}>Cancel</button>
              <button className="primary small" onClick={() => act(async () => {
                await api.updateProject(p.id, {
                  name: p.name, description: p.description, repository: p.repository, template: p.template,
                  mode: "advanced", containerfile,
                });
                setEditing(false);
              })}>Save</button>
            </div>
          ) : (
            <button className="small" onClick={() => { setContainerfile(p.containerfile); setEditing(true); }}>
              <Icon name="code" size={14} />Edit
            </button>
          )
        ) : <span className="faint" style={{ fontSize: "0.78rem" }}>Generated from the definition</span>
      }
    >
      {editing ? (
        <textarea value={containerfile} onChange={(event) => setContainerfile(event.target.value)}
          aria-label="Containerfile" spellCheck={false} style={{ minHeight: "55vh" }} />
      ) : (
        <pre className="code">{p.containerfile || "No Containerfile yet."}</pre>
      )}
    </Card>
  );

  return (
    <div className="page">
      <PageHeader
        title={p.name}
        lede={<>{p.description ? `${p.description} · ` : ""}<span className="mono">{p.repository}</span></>}
        actions={<>
          <button disabled={busy} onClick={() => act(async () => {
            const name = prompt("Name for the clone", `${p.name}-custom`);
            if (name) {
              const clone = await api.cloneProject(p.id, name);
              navigate(`/projects/${clone.id}`);
            }
          })}>
            <Icon name="copy" />Clone
          </button>
          <button className="primary" disabled={busy} onClick={() => act(async () => {
            const build = await api.startBuild(p.id, version || undefined);
            navigate(`/builds/${build.id}`);
          })}>
            <Icon name="hammer" />Build {version || p.next_version}
          </button>
        </>}
      />

      {actionError && <Banner>{actionError}</Banner>}
      {p.base_update_available && (
        <Banner kind="info">
          A newer base image is available. Building a new version picks it up; existing versions are left alone.
        </Banner>
      )}
      {p.warnings?.map((warning) => <Banner kind="warn" key={warning}>{warning}</Banner>)}

      <Split id="project" left={definition} right={editor} initial={40} />

      <Card title="Versions" actions={<span className="meta">{p.builds?.length ?? 0} builds</span>}>
        {!p.builds || p.builds.length === 0 ? (
          <Empty icon="hammer">No builds yet.</Empty>
        ) : (
          <div className="table-wrap">
            <table className="table">
              <thead>
                <tr><th>Version</th><th>Build</th><th>Status</th><th>Started</th><th>Duration</th><th className="num">Size</th><th>Reason</th></tr>
              </thead>
              <tbody>
                {p.builds.map((build) => (
                  <tr key={build.id} className="clickable" onClick={() => navigate(`/builds/${build.id}`)}>
                    <td data-label="Version" className="primary-cell">
                      <Link to={`/builds/${build.id}`} className="cell-title mono">{build.version}</Link>
                    </td>
                    <td data-label="Build" className="mono dim">#{build.number}</td>
                    <td data-label="Status"><StatusPill status={build.status} /></td>
                    <td data-label="Started" className="dim nowrap">{formatWhen(build.started_at ?? build.created_at)}</td>
                    <td data-label="Duration">{formatDuration(build.duration_seconds)}</td>
                    <td data-label="Size" className="num nowrap">{formatBytes(build.image_size)}</td>
                    <td data-label="Reason" className="dim">{build.reason.replace("_", " ")}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      <div id="compare" style={{ scrollMarginTop: "calc(var(--topbar-h) + 1rem)" }}>
        <Card title="Compare versions">
          <Compare builds={p.builds ?? []} />
        </Card>
      </div>

      <div className="row end">
        <button className="danger" disabled={busy} onClick={() => act(async () => {
          if (confirm(`Delete image ${p.name}? Built versions and archives are kept.`)) {
            await api.deleteProject(p.id);
            navigate("/projects");
          }
        })}>
          <Icon name="trash" />Delete image
        </button>
      </div>
    </div>
  );
}
