import { api, OpencodeRequest } from "../api";
import { Banner, Card, Field } from "../components/ui";
import { CodeBlock } from "../components/Training";
import {
  BuildActions, ElBaseFields, INVALID_IMAGE, NameFields, ProfileHeader, RecipeSummary, useBuildFlow, useCatalogRequest, useImageNames,
} from "../components/ImageWizard";

const DIAGRAM = `host                                shared container "opencode" (always running)
$ cd ~/projects/app
$ opencode  --sudo-->  opencode-enter  --exec as you-->  opencode
                                                         your uid and groups, in ~/projects/app
/home is shared at the same path; /etc/opencode holds the site settings (your LLM endpoint)`;

export default function OpencodeWizard({ onLeave }: { onLeave: () => void }) {
  const names = useImageNames({ name: "opencode", repository: "localhost/opencode" });
  const { name, repository, tag, description, imageRef, archive, validImage } = names;
  const flow = useBuildFlow();
  const { containerfile, error, busy, previewSpec, startBuild } = flow;
  const { catalog, request, setRequest, resolved } = useCatalogRequest(api.opencodeCatalog, (value): OpencodeRequest => ({
    base: value.default_base, opencode_version: value.default_version, cpu: value.default_cpu, optional: [...value.default_optional],
  }), api.opencodeResolve, flow);

  if (!catalog || !request) return error ? <Banner>{error}</Banner> : <p className="dim">Loading the opencode Shared Terminal…</p>;

  const update = (patch: Partial<OpencodeRequest>) => setRequest({ ...request, ...patch });
  const spec = { opencode: request };

  function toggle(id: string, on: boolean) {
    update({ optional: on ? [...request!.optional, id] : request!.optional.filter((value) => value !== id) });
  }

  const preview = () => previewSpec({ name: name || "opencode", description, template: catalog!.profile.name, spec });

  function build() {
    if (!resolved?.ok || !validImage) return;
    startBuild({ name, repository, template: catalog!.profile.name, spec, description: description || `${catalog!.profile.name}, opencode ${request!.opencode_version}` }, tag);
  }

  return (
    <div style={{ marginTop: "1rem" }}>
      <ProfileHeader profile={catalog.profile} onLeave={onLeave} />
      {error && <Banner>{error}</Banner>}

      <div className="grid two">
        <Card title="1. Base image and opencode">
          <ElBaseFields bases={catalog.bases} defaultBase={catalog.default_base} request={request} update={update}
            hint="Enterprise Linux 9 or 10; toolchains come from its own repositories." />
          <div className="grid two">
            <Field label="opencode version" hint={`GitHub release, pinned by sha256 on ${catalog.verified}. Never "latest".`}>
              <select value={request.opencode_version} onChange={(event) => update({ opencode_version: event.target.value })}>
                {catalog.versions.map((version) => (
                  <option key={version} value={version}>{version}{version === catalog.default_version ? " (default)" : ""}</option>
                ))}
              </select>
            </Field>
            <Field label="Target CPU" hint="The baseline build runs on any x86-64 CPU.">
              <select value={request.cpu} onChange={(event) => update({ cpu: event.target.value })}>
                {Object.entries(catalog.cpu_variants).map(([id, variant]) => (
                  <option key={id} value={id}>{variant.label}</option>
                ))}
              </select>
            </Field>
          </div>
        </Card>

        <Card title="2. How it runs">
          <pre className="code">{DIAGRAM}</pre>
          <dl className="kv">
            <dt>Container</dt><dd>one per host, always running (systemd unit <span className="mono">opencode-container</span>)</dd>
            <dt>Users</dt><dd>type <span className="mono">opencode</span> on the host; several at once, each as themselves</dd>
            <dt>Access</dt><dd>members of the <span className="mono">{catalog.host.group}</span> group (a sudo rule for one helper)</dd>
            <dt>Shared</dt><dd><span className="mono">{catalog.host.mounts}</span> at the same path (configurable)</dd>
            <dt>LLM endpoint</dt><dd>you write it in <span className="mono">/etc/opencode/opencode.json</span> on the host</dd>
            <dt>Privileges</dt><dd>none: no capabilities, no sudo inside, no-new-privileges</dd>
          </dl>
        </Card>
      </div>

      <div style={{ marginTop: "1rem" }}><Card title="3. Tools">
        <p className="faint" style={{ marginTop: 0 }}>
          The agent can only run what is in the image: add the toolchains your projects need to build and test.
        </p>
        <table className="table">
          <thead><tr><th>Include</th><th>Tool</th><th>Version</th><th>Purpose</th></tr></thead>
          <tbody>
            <tr>
              <td data-label="Include"><input type="checkbox" checked disabled aria-label="opencode (always)" /></td>
              <td data-label="Tool">opencode<span className="faint"> · always</span></td>
              <td data-label="Version" className="mono">{request.opencode_version}</td>
              <td data-label="Purpose" className="faint">The terminal coding agent (one self-contained binary)</td>
            </tr>
            <tr>
              <td data-label="Include"><input type="checkbox" checked disabled aria-label="ripgrep (always)" /></td>
              <td data-label="Tool">ripgrep (rg)<span className="faint"> · always</span></td>
              <td data-label="Version" className="mono">{catalog.ripgrep}</td>
              <td data-label="Purpose" className="faint">Code search; opencode would otherwise download it at first use</td>
            </tr>
            {catalog.optional.map((id) => {
              const group = catalog.package_groups[id];
              return (
                <tr key={id}>
                  <td data-label="Include">
                    <input type="checkbox" checked={request.optional.includes(id)} aria-label={`Include ${group.label}`}
                      onChange={(event) => toggle(id, event.target.checked)} />
                  </td>
                  <td data-label="Tool">{group.label}</td>
                  <td data-label="Version" className="faint">base repositories</td>
                  <td data-label="Purpose" className="faint">{group.purpose}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
        <p className="faint">
          Always included: bash, git, jq, vim, less, diff/patch, tar, gzip, xz, zip/unzip, file, tree and the ssh client.
          Set in the image so opencode never reaches for the internet:{" "}
          {Object.keys(catalog.environment).filter((key) => key.includes("DISABLE")).map((key) => (
            <span key={key} className="mono">{key} </span>
          ))}
        </p>
      </Card></div>

      <div className="grid two" style={{ marginTop: "1rem" }}>
        <Card title="4. Name and tag">
          <NameFields names={names} />
          <dl className="kv">
            <dt>Image</dt><dd className="mono">{imageRef}</dd>
            <dt>Archive</dt><dd className="mono">{archive}</dd>
          </dl>
          {!validImage && <p className="warning">{INVALID_IMAGE}</p>}
        </Card>

        <Card title="5. Validate">
          <RecipeSummary resolved={resolved} />
          <h4>On the host, after the build</h4>
          <CodeBlock code={`sudo bash install-host.sh --archive ${archive}\nsudo usermod -aG opencode alice\n\n# as alice, in a project:\nopencode`} />
        </Card>
      </div>

      <div style={{ marginTop: "1rem" }}><Card title="6. Build">
        <p className="faint">
          LayerSmith builds the image, runs two checks inside it with networking disabled (as root: nothing secret, the
          offline settings, ensure-user; as a non-root user: every tool, opencode's configuration, a local model entry and
          code search), and exports <span className="mono">{archive}</span> with its SHA-256. The build page has the archive,
          <span className="mono"> install-host.sh</span> and the README, with Download all.
        </p>
        <BuildActions containerfile={containerfile} ready={!!resolved?.ok} canBuild={validImage} busy={busy}
          label={`Build ${imageRef}`} onPreview={preview} onBuild={build} />
      </Card></div>
    </div>
  );
}
