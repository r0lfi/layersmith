import { useEffect, useRef, useState } from "react";
import { Link, useParams } from "react-router";
import { api, Build, buildLogSocket, formatBytes, formatDecimalBytes, formatDuration, formatWhen } from "../api";
import { Banner, Card, PageHeader, PageSkeleton, Split, StatusPill, isActive, useLoad } from "../components/ui";
import { Icon } from "../components/Icons";
import { SecurityPanel } from "../components/Security";
import { TrainingPanel } from "../components/Training";
import { SplitControls, SplitFiles, useSplit } from "../components/SplitArchive";
import { GpuKit } from "../components/GpuKit";
import { AiMlPanel } from "../components/AiMl";
import { OpenShiftPanel } from "../components/OpenShift";
import { OpencodePanel } from "../components/Opencode";
import { LlmStackPanel, NetworkPolicyCard, StackPackageCard } from "../components/LlmStack";
import { AirgapValidationPanel } from "../components/Airgap";
import { BuildDownloadLinks, CopyLink } from "../components/DownloadLinks";

function LogLine({ line }: { line: string }) {
  const className = /^STEP |^--> /.test(line)
    ? "step"
    : /^ERROR|^error|failed/i.test(line)
    ? "err"
    : /^WARNING/i.test(line)
    ? "warnline"
    : line.startsWith("$ ")
    ? "cmd"
    : undefined;
  return <div className={className}>{line || " "}</div>;
}

function GpuBenchmarkPanel({ build }: { build: Build }) {
  const detail = build.gpu_benchmark!;
  const started = detail.getting_started;
  const exported = detail.export;
  const [name, tag] = splitRef(build.image_ref ?? started.image);
  return (
    <div>
      <Card title="NVIDIA GPU & LLM Benchmark">
        <p className="faint" style={{ marginTop: 0 }}>{started.summary}</p>
        <div className="grid two">
          <div>
            <dl className="kv">
              <dt>Image name</dt><dd className="mono">{name}</dd>
              <dt>Image tag</dt><dd className="mono">{tag}</dd>
              <dt>Image ID</dt><dd className="mono truncate" title={build.image_id ?? ""}>{build.image_id ?? "—"}</dd>
              <dt>Digest</dt><dd className="mono truncate" title={build.image_digest ?? ""}>{build.image_digest ?? "— (local image, not pushed)"}</dd>
              <dt>File</dt><dd className="mono">{exported.archive}</dd>
              <dt>File size</dt><dd>{formatBytes(exported.size)}</dd>
              <dt>SHA-256</dt><dd className="mono" style={{ wordBreak: "break-all" }}>{exported.sha256 ?? "—"}</dd>
              <dt>Format</dt><dd>{exported.format}</dd>
              <dt>Export status</dt><dd>{exported.status}</dd>
              <dt>Versions</dt><dd className="faint">
                CUDA {detail.recipe.cuda_version} · Python {detail.recipe.python_full_version} · PyTorch {detail.recipe.torch}
                {detail.recipe.vllm ? ` · vLLM ${detail.recipe.vllm}` : " · no vLLM"} · driver ≥ {detail.recipe.driver_minimum}
              </dd>
            </dl>
            <div className="row" style={{ marginTop: "1rem", gap: "0.5rem", flexWrap: "wrap" }}>
              {exported.available ? (
                <>
                  <a className="button primary" href={api.downloadUrl(build.id, "export")}>
                    Download Podman Image (.tar) · {formatBytes(exported.size)}
                  </a>
                  <a className="button" href={api.downloadUrl(build.id, "export.sha256")}>SHA-256 file</a>
                  <CopyLink url={api.downloadUrl(build.id, "export")} name={exported.archive} />
                  <span className="faint" style={{ flexBasis: "100%", fontSize: "0.85rem" }}>
                    Can only move files under 1 GB, or want the models and a one-command setup too? Use the{" "}
                    <a href="#gpu-kit">GPU kit</a> below.
                  </span>
                </>
              ) : (
                <span className="faint">
                  {build.status === "ready" ? "The exported archive is no longer on disk." : "Available when the build is ready."}
                </span>
              )}
            </div>
          </div>
          <div>
            <h3 style={{ marginTop: 0 }}>1. Check the GPU server</h3>
            <pre className="code">{started.check_host}</pre>
            <h3>2. Verify and load (works offline)</h3>
            <pre className="code">{`${started.verify}\n${started.load}`}</pre>
            <h3>3. Start the benchmark dashboard</h3>
            <pre className="code">{started.podman}</pre>
          </div>
        </div>
        <h3>Scripted runs (CLI, Slurm)</h3>
        <pre className="code">{started.batch_example}</pre>
        <pre className="code">{started.commands.join("\n")}</pre>
        <ul className="faint">{started.notes.map((note) => <li key={note}>{note}</li>)}</ul>
      </Card>
    </div>
  );
}

function splitRef(reference: string): [string, string] {
  const index = reference.lastIndexOf(":");
  return index > 0 ? [reference.slice(0, index), reference.slice(index + 1)] : [reference, "latest"];
}

/** One build: identity and downloads beside its log and Containerfile, then the panels of its kind.
 *  `id` embeds it (the Builds page shows it beside the list); otherwise the route's id is used. */
export default function BuildDetail({ id: embeddedId }: { id?: string } = {}) {
  const params = useParams();
  const id = embeddedId ?? params.id ?? "";
  const embedded = Boolean(embeddedId);
  const { data: build, error, reload, setData } = useLoad(() => api.build(id), [id]);
  const { data: settings } = useLoad(() => api.settings(), []);
  const [lines, setLines] = useState<string[]>([]);
  const [live, setLive] = useState(false);
  const [follow, setFollow] = useState(true);
  const [wrap, setWrap] = useState(false);
  const [tab, setTab] = useState<"log" | "containerfile" | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const logRef = useRef<HTMLDivElement>(null);
  const split = useSplit(id, !!build && build.status === "ready" && build.has_export);

  // One socket per build: it replays the log from the start, then streams.
  useEffect(() => {
    if (!id) return;
    setLines([]);
    setTab(null);
    const socket = buildLogSocket(id);
    socket.onopen = () => setLive(true);
    socket.onclose = () => setLive(false);
    socket.onmessage = (event) => {
      const message = JSON.parse(event.data);
      if (message.type === "log") setLines((current) => [...current, message.line]);
      if (message.type === "done" || message.type === "status") reload();
    };
    return () => socket.close();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [id]);

  useEffect(() => {
    if (follow && logRef.current) logRef.current.scrollTop = logRef.current.scrollHeight;
  }, [lines, follow, tab]);

  // Links such as /builds/<id>#security land on the panel once it has rendered.
  useEffect(() => {
    if (!build || embedded || !window.location.hash) return;
    document.getElementById(window.location.hash.slice(1))?.scrollIntoView({ block: "start" });
  }, [build?.id, embedded]); // eslint-disable-line react-hooks/exhaustive-deps

  if (error) return <Banner>{error}</Banner>;
  if (!build) return <PageSkeleton />;
  const isStack = Boolean(build.aiml?.recipe?.stack);

  const running = isActive(build.status);
  const shown = lines.length ? lines : (build.log ?? "").split("\n");
  // The log first while it is still being written or when the build failed; otherwise what was built.
  const view = tab ?? (running || build.status === "failed" ? "log" : "containerfile");

  async function makeBundle() {
    setBusy(true);
    setActionError(null);
    try {
      await api.airgap(build!.id);
      reload();
    } catch (exc) {
      setActionError((exc as Error).message);
    } finally {
      setBusy(false);
    }
  }

  const identity = (
    <Card title="Image">
      <dl className="kv">
        <dt>Image</dt><dd className="mono">{build.image_ref ?? "-"}</dd>
        <dt>Base</dt><dd className="mono">{build.base_image ?? "-"}</dd>
        <dt>Base digest</dt><dd className="mono" style={{ fontSize: "0.74rem" }}>{build.base_digest ?? "-"}</dd>
        <dt>Image digest</dt><dd className="mono" style={{ fontSize: "0.74rem" }}>{build.image_digest ?? "-"}</dd>
        <dt>Architecture</dt><dd className="mono">{build.architecture}</dd>
        <dt>Image size</dt><dd>{formatBytes(build.image_size)}</dd>
        <dt>Started</dt><dd>{formatWhen(build.started_at)}{build.reason !== "build" ? ` · ${build.reason.replace("_", " ")}` : ""}</dd>
        <dt>Duration</dt><dd>{formatDuration(build.duration_seconds)}</dd>
        {build.export_sha256 && <><dt>Archive SHA-256</dt><dd className="mono" style={{ fontSize: "0.74rem" }}>{build.export_sha256}</dd></>}
      </dl>

      {build.status === "ready" && isStack && (
        <p className="faint" style={{ marginTop: "1rem" }}>
          This image is part of the <a href="#airgap-package">air-gap package</a> at the top, already split
          into files under 1 GB, together with every other image and model of the stack.
        </p>
      )}
      {build.status === "ready" && !isStack && (
        <div className="grid two" style={{ marginTop: "1rem", gap: "1rem" }}>
          <div id="image-archive">
            <h3>Image archive{build.has_export ? ` · ${formatDecimalBytes(build.export_size)}` : ""}</h3>
            <p className="faint" style={{ marginTop: "0.2rem" }}>
              The image on its own, as <code>podman save</code> / <code>docker save</code> writes it. Load it
              with <code>load -i</code>.
            </p>
            {build.has_export && (
              <>
                <div className="row">
                  <a className="button" href={api.downloadUrl(build.id, "export")}>
                    <Icon name="download" />Download TAR
                  </a>
                  <CopyLink url={api.downloadUrl(build.id, "export")} name={build.export_name ?? undefined} />
                </div>
                <SplitControls split={split} />
              </>
            )}
          </div>
          <div>
            <h3>Air-gap bundle</h3>
            <p className="faint" style={{ marginTop: "0.2rem" }}>
              The image plus what an offline host needs to verify it: manifest (base, digest, packages,
              checksums), Containerfile, <code>SHA256SUMS</code> and <code>INSTALL.txt</code>.
            </p>
            {build.has_airgap ? (
              <div className="row">
                <a className="button primary" href={api.downloadUrl(build.id, "airgap")}>
                  <Icon name="download" />Air-gap bundle ({formatBytes(build.airgap_size)})
                </a>
                <CopyLink url={api.downloadUrl(build.id, "airgap")} name={build.airgap_name ?? undefined} />
              </div>
            ) : (
              <button className="primary" onClick={makeBundle} disabled={busy}>
                <Icon name="archive" />{busy ? "Bundling…" : "Create air-gap bundle"}
              </button>
            )}
          </div>
        </div>
      )}
      {build.status === "ready" && build.has_export && !isStack && <SplitFiles buildId={build.id} split={split} />}
      {build.packages.length > 0 && (
        <details style={{ marginTop: "0.9rem" }}>
          <summary>Packages ({build.packages.length})</summary>
          <p className="mono faint" style={{ wordBreak: "break-word", fontSize: "0.76rem" }}>{build.packages.join(" ")}</p>
        </details>
      )}
    </Card>
  );

  const output = (
    <Card>
      <div className="card-head" style={{ marginBottom: "0.5rem" }}>
        <div className="tabs" role="tablist" style={{ border: 0, marginRight: "auto" }}>
          <button role="tab" aria-selected={view === "log"} className={`tab${view === "log" ? " active" : ""}`} onClick={() => setTab("log")}>
            <Icon name="terminal" size={14} />Build log
          </button>
          <button role="tab" aria-selected={view === "containerfile"} className={`tab${view === "containerfile" ? " active" : ""}`}
            onClick={() => setTab("containerfile")}>
            <Icon name="file" size={14} />Containerfile
          </button>
        </div>
        {view === "log" && (
          <div className="row" style={{ gap: "0.75rem" }}>
            {running && <span className="faint" style={{ fontSize: "0.78rem" }} role="status">{live ? "Streaming" : "Reconnecting…"}</span>}
            <label className="check"><input type="checkbox" checked={follow} onChange={(event) => setFollow(event.target.checked)} /><span>Follow</span></label>
            <label className="check"><input type="checkbox" checked={wrap} onChange={(event) => setWrap(event.target.checked)} /><span>Wrap</span></label>
          </div>
        )}
      </div>
      {view === "log" ? (
        <div className={`log${wrap ? " wrap" : ""}`} ref={logRef} role="log" aria-live={running ? "polite" : "off"} style={{ maxHeight: "70vh" }}>
          {shown.map((line, index) => <LogLine key={index} line={line} />)}
        </div>
      ) : (
        <pre className="code" style={{ maxHeight: "70vh" }}>{build.containerfile || "-"}</pre>
      )}
    </Card>
  );

  return (
    <div className="page">
      <PageHeader
        title={<>{build.project_name ?? "Build"} <span className="mono dim" style={{ fontWeight: 500 }}>{build.version}</span></>}
        lede={<>Build #{build.number} of <Link to={`/projects/${build.project_id}`}>{build.project_name ?? "project"}</Link>
          {build.project_deleted ? " (deleted image)" : ""}</>}
        actions={<>
          <StatusPill status={build.status} />
          {embedded && <Link className="button small" to={`/builds/${build.id}`}>Open full page</Link>}
          {build.status === "ready" && <a className="button small" href="#security"><Icon name="shield" size={14} />Security</a>}
        </>}
      />

      {build.error && <Banner>{build.error}</Banner>}
      {actionError && <Banner>{actionError}</Banner>}

      {isStack && <StackPackageCard buildId={build.id} />}
      {isStack && <NetworkPolicyCard buildId={build.id} />}

      <Split id="build" left={identity} right={output} initial={48} />

      {build.training && (
        <TrainingPanel
          buildId={build.id}
          detail={build.training}
          ready={build.status === "ready"}
          onChange={(training) => setData({ ...build, training })}
        />
      )}

      {build.gpu_benchmark && <GpuBenchmarkPanel build={build} />}
      {build.openshift && <OpenShiftPanel build={build} />}
      {build.opencode && <OpencodePanel build={build} />}
      {build.aiml && <AiMlPanel build={build} onChange={(aiml) => setData({ ...build, aiml })} reload={reload} />}
      {build.aiml?.recipe?.stack && <LlmStackPanel buildId={build.id} aiml={build.aiml} buildReady={build.status === "ready"} />}
      {build.aiml?.recipe?.stack && build.status === "ready" && (
        <AirgapValidationPanel build={build} onChange={(airgap_validation) => setData({ ...build, airgap_validation })} />
      )}
      {build.gpu_benchmark && build.status === "ready" && build.has_export && <GpuKit buildId={build.id} />}

      {build.status === "ready" && (
        <div id="security" style={{ scrollMarginTop: "calc(var(--topbar-h) + 1rem)" }}>
          <SecurityPanel
            buildId={build.id}
            scannerAvailable={!!settings?.scanner?.available}
            scannerDetail={settings?.scanner?.detail ?? ""}
          />
        </div>
      )}

      {build.status === "ready" && (
        <BuildDownloadLinks buildId={build.id} version={[build.has_export, build.has_airgap, split.status?.state,
          JSON.stringify(build.aiml?.exports ?? null)].join("|")} />
      )}
    </div>
  );
}
