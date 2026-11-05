import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api, AimlDetail, formatDecimalBytes, NetworkPolicy, StackKit } from "../api";
import { Banner, Card, usePoll } from "./ui";
import { FileTable } from "../pages/Models";
import { DownloadAllButton } from "./DownloadAll";

/**
 * The air-gap package of an LLM Inference Stack: everything the air-gapped server needs, in files
 * under 1 GB. Shown at the top of the build page - it is what the build is for.
 */
export function StackPackageCard({ buildId }: { buildId: string }) {
  const [kit, setKit] = useState<StackKit | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [showFiles, setShowFiles] = useState(false);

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

  const file = (name: string) => kit?.files.find((f) => f.name === name);
  const link = (name: string, label = name) => {
    const f = file(name);
    return f ? <a className="button" href={f.url}>{label}</a> : null;
  };
  const llms = kit?.models.filter((m) => m.kind === "llm").length ?? 0;
  const routerModels = kit ? kit.models.length - llms : 0;
  const images = kit ? kit.images.length + 1 : 0;
  const downloadable = kit?.files.filter((f) => f.size !== undefined) ?? [];

  return (
    <div style={{ marginBottom: "1rem" }} id="airgap-package">
      <Card title="Air-gap package: everything for the air-gapped environment">
        {error && <Banner>{error}</Banner>}
        <p style={{ marginTop: 0 }}>
          This is <strong>all</strong> you carry over: {images || "the"} container images (one per service:
          vLLM, router, Envoy, Open WebUI, Prometheus, Grafana, …), {llms} models{routerModels ? ` and ${routerModels} router models` : ""},
          the configuration and the scripts. Nothing else is needed on the other side, and nothing is downloaded there.
        </p>
        {!kit ? <p className="dim">Loading…</p> : (
          <>
            <p>
              <strong>Every file is under 1 GB</strong>
              {kit.largest_bytes ? <> (largest: {formatDecimalBytes(kit.largest_bytes)})</> : null}: everything is
              already split, so it fits a file server with a 1 GB upload limit.
              {" "}{downloadable.length} files, {formatDecimalBytes(kit.total_bytes)} in total.
            </p>

            {kit.ready ? (
              <div style={{ marginBottom: "0.8rem" }}>
                <DownloadAllButton files={downloadable} script={file("download-all.sh")}
                                   label={`Download all (${downloadable.length} files, ${formatDecimalBytes(kit.total_bytes)})`}
                                   nextStep="sudo bash setup.sh" host="air-gapped server" />
              </div>
            ) : (
              <p>
                {kit.build_ready
                  ? <button className="primary" onClick={prepare}>{busy ? "Preparing…" : "Prepare package"}</button>
                  : <button className="primary" disabled>Prepare package</button>}{" "}
                <span className="faint">
                  {kit.build_ready ? <>Pulls the pinned images, downloads the models (see the <Link to="/models">Models page</Link>) and
                    splits everything. It starts by itself after a build.</> : "Available once the build is ready."}
                </span>
              </p>
            )}

            <div className="row" style={{ gap: "0.5rem", flexWrap: "wrap" }}>
              {link("INSTALL.md", "INSTALL.md (read first)")}
              {link("join-all.sh")}
              {link("load-images.sh")}
              {link("setup.sh")}
              {kit.ready && link("download-all.sh")}
              <button className="ghost" onClick={() => setShowFiles(!showFiles)}>{showFiles ? "Hide contents" : "Contents"}</button>
            </div>

            {showFiles && (
              <div style={{ marginTop: "0.8rem" }}>
                <table className="table">
                  <thead><tr><th>Part of the package</th><th>State</th></tr></thead>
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
                <FileTable files={downloadable} />
              </div>
            )}

            <h3>On the air-gapped server</h3>
            <pre className="code">{`# copy the folder over, then in it:
sudo bash setup.sh            # all of it: join, check, load, install into /opt/llmstack, firewall, start

# or step by step:
bash join-all.sh              # put all parts back together, check every sha256
sudo bash load-images.sh      # load all images into podman
sudo bash setup.sh            # install and start (skips what is already done)

llmstack status               # what runs, which models are ready
# Open WebUI: http://<server>:3000 - admin login in /opt/llmstack/secrets/webui.env`}</pre>
            <p className="faint">
              One container per service, each running all the time and back after a reboot. Their settings are plain
              files in <span className="mono">/opt/llmstack</span>: one compose file per container
              in <span className="mono">compose/</span>, one Quadlet unit per container
              in <span className="mono">quadlet/</span>, configuration in <span className="mono">config/</span>. Edit, then
              {" "}<span className="mono">llmstack restart &lt;service&gt;</span>. INSTALL.md says which file belongs to which container.
            </p>
          </>
        )}
      </Card>
    </div>
  );
}

/**
 * The optional AIRGAP-STRICT profile of a stack: what the firewall allows and what only the server knows.
 * It is in the air-gap package (network-security/); this card shows it and hands it to a security review.
 */
export function NetworkPolicyCard({ buildId }: { buildId: string }) {
  const [policy, setPolicy] = useState<NetworkPolicy | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [showPolicy, setShowPolicy] = useState(false);

  useEffect(() => {
    api.networkPolicy(buildId).then(setPolicy, (exc: Error) => setError(exc.message));
  }, [buildId]);

  const list = (values: string[]) => values.join(", ") || "not set";

  return (
    <div style={{ marginBottom: "1rem" }} id="network-security">
      <Card title="Network security profile: AIRGAP-STRICT (optional)">
        {error && <Banner>{error}</Banner>}
        {!policy ? (!error && <p className="dim">Loading…</p>) : (
          <>
            <p style={{ marginTop: 0 }}>
              Default deny for everything leaving the server, an explicit allowlist, firewall logging and a test report
              for a security review. It is applied with Ansible and is an alternative to the firewall
              {" "}<span className="mono">setup.sh</span> loads. LayerSmith changes no firewall itself.
            </p>
            {policy.errors.length > 0 && (
              <Banner kind="warn">
                To complete on the server, in <span className="mono">/opt/llmstack/network-security/airgap-policy.yml</span>.
                The playbook refuses the policy until then:
                <ul style={{ margin: "0.4rem 0 0" }}>{policy.errors.map((e) => <li key={e}>{e}</li>)}</ul>
              </Banner>
            )}
            {policy.notes.length > 0 && (
              <>
                <h3>What to fill in</h3>
                <ul>{policy.notes.map((n) => <li key={n}>{n}</li>)}</ul>
              </>
            )}
            {policy.warnings.map((w) => <Banner key={w} kind="info">{w}</Banner>)}
            <h3>Allowlist</h3>
            <table className="table">
              <thead><tr><th>Rule</th><th>Direction</th><th>From</th><th>To</th><th>Port</th><th>Why</th></tr></thead>
              <tbody>
                {policy.egress.map((e) => (
                  <tr key={e.id}><td data-label="Rule" className="mono">{e.id}</td><td data-label="Direction">out</td><td data-label="From">{list(e.from)}</td>
                    <td data-label="To" className="mono">{list(e.destination)}</td><td data-label="Port" className="mono">{e.protocol} {e.ports.join(", ")}</td><td data-label="Why">{e.purpose}</td></tr>
                ))}
                {policy.ingress.map((e) => (
                  <tr key={e.id}><td data-label="Rule" className="mono">{e.id}</td><td data-label="Direction">in</td><td data-label="From" className="mono">{list(e.sources)}</td>
                    <td data-label="To" className="mono">{list(e.destination)}</td><td data-label="Port" className="mono">{e.protocol} {e.ports.join(", ")}</td><td data-label="Why">{e.purpose}</td></tr>
                ))}
              </tbody>
            </table>
            <p className="faint">Everything else is logged and dropped, IPv4 and IPv6.</p>
            <div className="row" style={{ gap: "0.5rem", flexWrap: "wrap" }}>
              <a className="button" href={`/api/builds/${buildId}/network-policy/network-security.tar`}>Download network-security.tar</a>
              <button className="ghost" onClick={() => setShowPolicy(!showPolicy)}>{showPolicy ? "Hide policy" : "Show policy"}</button>
            </div>
            {showPolicy && <pre className="code" style={{ marginTop: "0.8rem" }}>{policy.policy_yaml}</pre>}
            <h3>On the air-gapped server</h3>
            <pre className="code">{`cd /opt/llmstack/network-security
vi airgap-policy.yml                    # complete it
cp inventory.ini.example inventory.ini  # the hosts
ansible-playbook -i inventory.ini airgap-apply.yml --check --diff

# replaces the firewall setup.sh loaded. Run these two together: until the second has loaded
# its rules (about a minute) the containers have no host firewall
sudo llmstack firewall remove
ansible-playbook -i inventory.ini airgap-apply.yml -e layersmith_airgap_test_after_reboot=true

# later updates: sudo bash setup.sh --no-firewall`}</pre>
          </>
        )}
      </Card>
    </div>
  );
}

/** The LLM Inference Stack's self-test on the build server. */
export function LlmStackPanel({ aiml, buildReady }: { buildId: string; aiml: AimlDetail; buildReady: boolean }) {
  const test = aiml.stack_test;
  return (
    <div style={{ marginTop: "1rem" }} id="llm-stack">
      <Card title="LLM Inference Stack">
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
        <p className="faint">The models themselves can only be tested on the GPU server: <span className="mono">llmstack test</span>.
          The package to carry over is at the <a href="#airgap-package">top of this page</a>.</p>
      </Card>
    </div>
  );
}
