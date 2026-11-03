import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api, AimlDetail, formatDecimalBytes, StackKit } from "../api";
import { Banner, Card, usePoll } from "./ui";
import { FileTable } from "../pages/Models";
import { DownloadAllButton } from "./DownloadAll";

/** The LLM Inference Stack on a build page: its self-test and the kit for the air-gapped GPU server. */
export function LlmStackPanel({ buildId, aiml, buildReady }: { buildId: string; aiml: AimlDetail; buildReady: boolean }) {
  const [kit, setKit] = useState<StackKit | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [showFiles, setShowFiles] = useState(false);
  const test = aiml.stack_test;

  const load = useCallback(() => {
    api.stackKit(buildId).then(setKit, (exc: Error) => setError(exc.message));
  }, [buildId]);
  useEffect(load, [load]);
  const busy = Boolean(kit && !kit.ready && (kit.image_split === "running"
    || kit.images.some((i) => i.state === "running" || i.state === "queued")
    || kit.models.some((m) => ["queued", "downloading", "verifying"].includes(m.status))));
  usePoll(load, busy, 4000);

  async function prepare() {
    setError(null);
    try {
      setKit(await api.stackPrepare(buildId));
    } catch (exc) {
      setError((exc as Error).message);
    }
  }

  const script = (name: string) => kit?.files.find((file) => file.name === name);
  return (
    <div style={{ marginTop: "1rem" }} id="llm-stack">
      <Card title="LLM Inference Stack">
        {error && <Banner>{error}</Banner>}
        <h3 style={{ marginTop: 0 }}>Stack self-test (build server, no GPU)</h3>
        {!test ? <p className="faint">{buildReady ? "Not run for this build." : "Runs after the build."}</p> : (
          <table className="table">
            <tbody>
              {test.steps.map((s) => (
                <tr key={s.name}><td>{s.status === "passed" ? "✔" : "✘"} {s.name}</td><td className="faint">{s.detail}</td></tr>
              ))}
            </tbody>
          </table>
        )}
        <p className="faint">The models themselves can only be tested on the GPU server: <span className="mono">llmstack test</span>.</p>

        <h3>Stack kit — everything for the GPU server, in parts under 1 GB</h3>
        {!kit ? <p className="dim">Loading…</p> : (
          <>
            <table className="table">
              <thead><tr><th>Part</th><th>State</th></tr></thead>
              <tbody>
                <tr><td>vLLM image <span className="mono">{kit.image}</span></td>
                  <td>{kit.image_split === "ready" ? "ready" : kit.image_split === "running" ? "computing checksums…" : kit.build_ready ? "not prepared" : "after the build"}</td></tr>
                {kit.images.map((i) => (
                  <tr key={i.id}><td>{i.label} <span className="mono faint">{i.reference}</span></td>
                    <td>{i.state === "ready" ? `ready (${formatDecimalBytes(i.size ?? 0)})` : i.state === "failed" ? `failed: ${i.error}` : i.step ?? i.state}</td></tr>
                ))}
                {kit.models.map((m) => (
                  <tr key={m.alias}><td>{m.kind === "router" ? "Router model" : "Model"} <span className="mono">{m.repo_id}</span>
                    {m.kind === "llm" && <span className="faint"> ({m.alias})</span>}</td>
                    <td>{m.status}{m.progress && m.bytes ? ` ${Math.round((m.progress / m.bytes) * 100)}%` : ""}</td></tr>
                ))}
              </tbody>
            </table>
            {!kit.ready && kit.build_ready && (
              <p><button onClick={prepare}>{busy ? "Preparing…" : "Prepare kit"}</button>{" "}
                <span className="faint">Pulls the pinned images, downloads the models (see the <Link to="/models">Models page</Link>) and splits everything. It starts by itself after a build.</span></p>
            )}
            <p className="faint">{kit.files.length} files, {formatDecimalBytes(kit.total_bytes)}.</p>
            {kit.ready && (
              <div style={{ marginBottom: "0.8rem" }}>
                <DownloadAllButton files={kit.files.filter((file) => file.size !== undefined)}
                                   script={script("download-all.sh")} nextStep="sudo bash setup.sh" host="GPU server" />
              </div>
            )}
            <div className="row" style={{ gap: "0.5rem", flexWrap: "wrap" }}>
              {kit.ready && script("download-all.sh") ? <a className="button" href={script("download-all.sh")!.url}>download-all.sh</a>
                : <button className="primary" disabled title="Wait until every part is ready">download-all.sh</button>}
              {script("setup.sh") && <a className="button" href={script("setup.sh")!.url}>setup.sh</a>}
              {script("llmstack-files.tar") && <a className="button" href={script("llmstack-files.tar")!.url}>Stack files (.tar)</a>}
              <button className="ghost" onClick={() => setShowFiles(!showFiles)}>{showFiles ? "Hide all files" : "All files"}</button>
            </div>
            {showFiles && <div style={{ marginTop: "0.6rem" }}><FileTable files={kit.files.filter((f) => f.size !== undefined)} /></div>}
            <h3>On the GPU server</h3>
            <pre className="code">{`# copy the kit folder over, then:
sudo bash setup.sh            # checks, loads images, installs models, installs and starts the stack
llmstack status               # ready models and where each route goes
llmstack route "Skriv et Python-skript som teller ord"   # which model would answer, and why
llmstack test                 # /v1/models + /v1/chat/completions per model and through the router
# Open WebUI: http://<server>:3000 - admin login in secrets/webui.env; vllm-sr/auto is preselected`}</pre>
          </>
        )}
      </Card>
    </div>
  );
}
