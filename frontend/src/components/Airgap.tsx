import { useEffect, useState } from "react";
import {
  AirgapPolicy,
  AirgapReport,
  AirgapSelfcheck,
  AirgapStatus,
  AirgapTest,
  AirgapVerdict,
  AirgapView,
  api,
  Build,
  formatWhen,
} from "../api";
import { Banner, Card, useLoad } from "./ui";

// ------------------------------------------------------------------ shared

const STATUS_CLASS: Record<AirgapStatus, string> = {
  pass: "ready", fail: "failed", warn: "running", skipped: "queued", not_applicable: "queued",
};
const STATUS_TEXT: Record<AirgapStatus, string> = {
  pass: "pass", fail: "fail", warn: "warning", skipped: "not run", not_applicable: "n/a",
};

export function VerdictPill({ verdict }: { verdict: AirgapVerdict }) {
  const cls = verdict === "PASS" ? "ready" : verdict === "PASS_WITH_WARNINGS" ? "running" : verdict === "FAIL" ? "failed" : "queued";
  const text = {
    PASS: "approved", PASS_WITH_WARNINGS: "approved with warnings", FAIL: "failed",
    INCOMPLETE: "incomplete — not approved", NOT_STRICT: "strict mode off",
  }[verdict];
  return <span className={`pill ${cls}`}><span className="dot" />{text}</span>;
}

function TestTable({ tests }: { tests: AirgapTest[] }) {
  return (
    <table className="table">
      <thead><tr><th>Test</th><th>Result</th><th>Detail</th></tr></thead>
      <tbody>
        {tests.map((t) => (
          <tr key={t.id}>
            <td data-label="Test">{t.title}<div className="faint mono">{t.id}</div></td>
            <td data-label="Result"><span className={`pill ${STATUS_CLASS[t.status]}`}><span className="dot" />{STATUS_TEXT[t.status]}</span></td>
            <td data-label="Detail" className="faint" style={{ wordBreak: "break-word" }}>{t.detail}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

// ------------------------------------------------------- Settings card

type ListField = "internal_cidrs" | "client_cidrs" | "dns_servers" | "ntp_servers" | "api_endpoints" | "internal_domains";

const LIST_FIELDS: { field: ListField; label: string; hint: string }[] = [
  { field: "internal_cidrs", label: "Allowed internal CIDRs", hint: "Every internal network managed containers may reach, IPv4 and IPv6. Not assumed to be RFC 1918; 0.0.0.0/0 is refused." },
  { field: "client_cidrs", label: "Allowed client networks", hint: "Workstations and admin machines that may open published services. Empty: every internal network." },
  { field: "dns_servers", label: "Internal DNS servers", hint: "The only DNS servers containers may query (TCP/UDP 53). DNS-over-TLS/HTTPS to anything external is blocked like all other external traffic." },
  { field: "ntp_servers", label: "Internal NTP servers", hint: "Addresses; allowed in addition to the internal networks." },
  { field: "internal_domains", label: "Internal domains", hint: "Host names ending in these are internal (e.g. example.internal)." },
  { field: "api_endpoints", label: "Internal API endpoints", hint: "Internal services the stacks may call (URLs)." },
];

function toText(value: unknown): string {
  if (Array.isArray(value)) return value.join("\n");
  if (value && typeof value === "object") return Object.entries(value as Record<string, string>).map(([k, v]) => `${k}=${v}`).join("\n");
  return value === undefined || value === null ? "" : String(value);
}

export function AirgapSettings() {
  const { data, error, reload, setData } = useLoad(() => api.airgapSettings());
  const [form, setForm] = useState<Record<string, unknown>>({});
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [check, setCheck] = useState<AirgapSelfcheck | null>(null);
  const [checking, setChecking] = useState(false);

  useEffect(() => {
    if (!data) return;
    const p = data.policy;
    setForm({
      ...Object.fromEntries(LIST_FIELDS.map(({ field }) => [field, toText(p[field])])),
      strict: p.strict, allow_internal: p.allow_internal, validation: p.validation,
      registry: p.registry, registry_layout: p.registry_layout, repositories: toText(p.repositories),
      publish_address: p.publish_address, published_ports: toText(p.published_ports), host_egress: p.host_egress,
      internal_ca: p.internal_ca, observe_seconds: String(p.observe_seconds),
    });
  }, [data]);

  if (error) return <Card title="Network & Air-Gap Configuration"><Banner>{error}</Banner></Card>;
  if (!data) return null;
  const pinned = new Set(data.policy.pinned);
  // Every variable that sets the field: LAYERSMITH_... and, where the specification named one, the bare name.
  const envNames = (field: string) => (data.environment[field] || []).join(" / ");

  function changed(): Record<string, unknown> {
    const p = data!.policy as unknown as Record<string, unknown>;
    const out: Record<string, unknown> = {};
    for (const [key, value] of Object.entries(form)) {
      if (pinned.has(key)) continue;
      const before = typeof value === "boolean" ? p[key] : toText(p[key]);
      if (value !== before) out[key] = key === "repositories" ? String(value).split(/\s+/).filter(Boolean).join(" ") : value;
    }
    return out;
  }

  async function save() {
    setSaving(true);
    setSaveError(null);
    try {
      setData(await api.updateAirgap(changed()));
    } catch (exc) {
      setSaveError((exc as Error).message);
    } finally {
      setSaving(false);
    }
  }

  async function selfcheck() {
    setChecking(true);
    try {
      setCheck(await api.airgapSelfcheck());
    } catch (exc) {
      setSaveError((exc as Error).message);
    } finally {
      setChecking(false);
    }
  }

  const label = (field: string, text: string) => (
    <label htmlFor={`ag-${field}`}>
      {text} <span className="faint mono" style={{ overflowWrap: "anywhere" }}>{envNames(field)}</span>
      {pinned.has(field) && <span className="pill queued" style={{ marginLeft: 8 }}>from environment</span>}
    </label>
  );
  const toggle = (field: string, text: string, hint: string) => (
    <div className="field" key={field}>
      <label className="check">
        <input type="checkbox" checked={!!form[field]} disabled={pinned.has(field)}
               onChange={(e) => setForm({ ...form, [field]: e.target.checked })} />
        <strong>{text}</strong> <span className="faint mono" style={{ overflowWrap: "anywhere" }}>{envNames(field)}</span>
        {pinned.has(field) && <span className="pill queued">from environment</span>}
      </label>
      <div className="field-hint">{hint}</div>
    </div>
  );
  const text = (field: string, title: string, hint: string, placeholder = "") => (
    <div className="field" key={field}>
      {label(field, title)}
      <input id={`ag-${field}`} className="mono" value={String(form[field] ?? "")} placeholder={placeholder}
             disabled={pinned.has(field)} onChange={(e) => setForm({ ...form, [field]: e.target.value })} />
      <div className="field-hint">{hint}</div>
    </div>
  );
  const area = (field: string, title: string, hint: string, placeholder = "") => (
    <div className="field" key={field}>
      {label(field, title)}
      <textarea id={`ag-${field}`} className="mono" rows={3} style={{ minHeight: "4.6rem" }} value={String(form[field] ?? "")} placeholder={placeholder}
                disabled={pinned.has(field)} onChange={(e) => setForm({ ...form, [field]: e.target.value })} />
      <div className="field-hint">{hint}</div>
    </div>
  );
  const pending = Object.keys(changed()).length;

  return (
    <Card title="Network & Air-Gap Configuration">
      {data.policy.strict ? (
        <Banner kind="info">
          <strong>Strict Air-Gap Mode is on.</strong> Internal access and container-to-container traffic: allowed.
          Internet: denied — in builds, in LayerSmith itself and in every stack kit (offline settings, host firewall,
          NetworkPolicy, Air-Gap Validation). Nothing falls back to the internet.
        </Banner>
      ) : (
        <Banner kind="warn">Strict Air-Gap Mode is off: builds may pull and download from the internet.</Banner>
      )}
      {data.errors.map((e) => <Banner key={e}>{e}</Banner>)}
      {data.warnings.map((w) => <Banner key={w} kind="warn">{w}</Banner>)}
      {saveError && <Banner>{saveError}</Banner>}

      {toggle("strict", "Strict Air-Gap Mode", "Configure every component for offline operation and block external egress at the network level.")}
      {toggle("allow_internal", "Allow internal network access", "Off: containers reach only each other, the DNS and NTP servers.")}
      {LIST_FIELDS.map(({ field, label: title, hint }) => area(field, title, hint, field === "internal_cidrs" ? "10.20.0.0/16\nfd00:20::/48" : ""))}
      {text("registry", "Internal container registry", "Base images and the stack's images are pulled from here (or used from local storage). Never from a public registry.", "registry.example.internal:5000")}
      <div className="field">
        {label("registry_layout", "Registry layout")}
        <select id="ag-registry_layout" value={String(form.registry_layout ?? "host-path")} disabled={pinned.has("registry_layout")}
                onChange={(e) => setForm({ ...form, registry_layout: e.target.value })}>
          <option value="host-path">host-path: &lt;registry&gt;/docker.io/library/alpine</option>
          <option value="path">path: &lt;registry&gt;/library/alpine</option>
        </select>
      </div>
      {area("repositories", "Internal package repositories",
            `name=URL per line. Known names: ${Object.keys(data.known_repositories).join(", ")}; or an upstream URL prefix (https://github.com=https://nexus.example.internal/repository/github).`,
            "pypi=https://nexus.example.internal/repository/pypi/simple\ndebian=https://nexus.example.internal/repository/debian")}
      {text("publish_address", "Publish address", "The host's internal address published ports listen on, instead of every interface.", "10.20.30.5")}
      {text("published_ports", "Published service ports", "Ports of LayerSmith-managed services on this host, limited to the client networks by the host firewall.", "3000 8081")}
      <div className="field">
        {label("host_egress", "Host egress")}
        <select id="ag-host_egress" value={String(form.host_egress ?? "containers")} disabled={pinned.has("host_egress")}
                onChange={(e) => setForm({ ...form, host_egress: e.target.value })}>
          <option value="containers">containers: only managed containers are air-gapped</option>
          <option value="host">host: the whole host is air-gapped (dedicated host); internal administration keeps working</option>
        </select>
      </div>
      {text("internal_ca", "Internal CA file", "Absolute path of the internal CA bundle on the target host; mounted into the stack's containers.", "/etc/pki/ca-trust/source/anchors/internal-ca.pem")}
      {toggle("validation", "Enable Air-Gap Validation", "Ship bin/airgap-validate with every stack kit.")}
      {text("observe_seconds", "Validation observation period (seconds)", "How long airgap-validate watches traffic after start, to catch periodic update checks.")}

      <div className="row end">
        <button className="ghost" onClick={selfcheck} disabled={checking}>{checking ? "Checking…" : "Run self-check"}</button>
        <button className="ghost" onClick={reload}>Reload</button>
        <button className="primary" onClick={save} disabled={saving || pending === 0}>
          {saving ? "Saving…" : pending ? `Save ${pending} change${pending > 1 ? "s" : ""}` : "Save"}
        </button>
      </div>

      {check && (
        <>
          <h3>LayerSmith self-check <VerdictPill verdict={check.verdict} /></h3>
          <TestTable tests={check.tests} />
        </>
      )}

      <h3>Allowed internal connections</h3>
      {data.allowed.length ? (
        <table className="table">
          <thead><tr><th>What</th><th>Target</th><th>Detail</th></tr></thead>
          <tbody>
            {data.allowed.map((row, i) => (
              <tr key={i}>
                <td data-label="What">{row.what}</td>
                <td data-label="Target" className="mono">{row.target}</td>
                <td data-label="Detail" className="faint">{row.detail}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : <p className="faint">Nothing configured yet.</p>}
      {data.enforcement.length > 0 && (
        <ul className="faint">{data.enforcement.map((e) => <li key={e.what}><strong>{e.what}:</strong> {e.detail}</li>)}</ul>
      )}

      <h3>Host firewall and Kubernetes</h3>
      <p className="faint">
        nftables for this or any container host (its own table; Docker's and Podman's rules cannot open a hole in it):{" "}
        <a href="/api/airgap/firewall">containers mode</a> · <a href="/api/airgap/firewall?host_egress=host">host mode</a>.
        Load with <span className="mono">nft -f layersmith-airgap.nft</span> as root.{" "}
        <a href="/api/airgap/networkpolicy?namespace=default">NetworkPolicy</a> (namespace <span className="mono">default</span>;
        add <span className="mono">?namespace=</span>) — only where the network plugin enforces it, and together with the node firewall.
        Validation scripts: <a href="/api/airgap/files/airgap-validate">airgap-validate</a>, <a href="/api/airgap/files/airgap-probe.py">airgap-probe.py</a>.
      </p>

      <h3>Offline support per component</h3>
      <table className="table">
        <thead><tr><th>Component</th><th>Offline</th><th>Settings applied automatically</th><th>What remains external</th></tr></thead>
        <tbody>
          {data.components.map((c) => (
            <tr key={c.id}>
              <td data-label="Component">{c.label} <span className="faint">{c.version}</span><div className="faint">{c.source}</div></td>
              <td data-label="Offline">
                <span className={`pill ${c.offline === "full" ? "ready" : c.offline === "partial" ? "running" : c.offline === "none" ? "failed" : "queued"}`}>
                  <span className="dot" />{c.offline}
                </span>
              </td>
              <td data-label="Settings" className="mono faint" style={{ wordBreak: "break-all" }}>
                {[...Object.entries(c.env).map(([k, v]) => `${k}=${v}`), ...c.flags,
                  ...Object.entries(c.config).map(([k, v]) => `${k}: ${JSON.stringify(v)}`)].join(" ") || "—"}
              </td>
              <td data-label="Remaining" className="faint">{c.remaining.length ? c.remaining.join(" ") : "nothing"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </Card>
  );
}

// ------------------------------------------------------- build page

export function AirgapValidationPanel({ build, onChange }: { build: Build; onChange: (report: AirgapReport | null) => void }) {
  const report = build.airgap_validation ?? null;
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function upload(file: File) {
    setBusy(true);
    setError(null);
    try {
      onChange(await api.airgapReportUpload(build.id, JSON.parse(await file.text())));
    } catch (exc) {
      setError(exc instanceof SyntaxError ? "That file is not JSON: upload airgap/reports/<time>/report.json" : (exc as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function remove() {
    await api.airgapReportDelete(build.id);
    onChange(null);
  }

  const groups = ["internal", "external", "host", "components"];
  return (
    <Card title="Air-Gap Validation" actions={report && <VerdictPill verdict={report.verdict} />}>
      <p className="faint">
        On the GPU server (setup.sh has loaded the firewall unless <span className="mono">--no-firewall</span>):{" "}
        <span className="mono">sudo llmstack airgap-validate --upload {window.location.origin}</span> — or upload its{" "}
        <span className="mono">report.json</span> here. On a workstation, first{" "}
        <span className="mono">bash airgap-validate client http://&lt;server&gt;:3000/ &gt; client.json</span> and pass{" "}
        <span className="mono">--client-report client.json</span>. LayerSmith recomputes the result: a test that did not run
        means <strong>incomplete</strong>, never approved.
      </p>
      {error && <Banner>{error}</Banner>}
      <div className="row">
        <label className="ghost button">
          {busy ? "Uploading…" : report ? "Upload a newer report" : "Upload report.json"}
          <input type="file" accept="application/json,.json" style={{ display: "none" }}
                 onChange={(e) => e.target.files?.[0] && upload(e.target.files[0])} />
        </label>
        {report && <button className="ghost" onClick={remove}>Remove</button>}
      </div>
      {report && (
        <>
          <p className="faint">
            {report.host} · {report.runtime} · host egress {report.host_egress} · observed {report.observe_seconds}s ·
            uploaded {report.uploaded_at ? formatWhen(report.uploaded_at) : "—"}
            {report.claimed_verdict && report.claimed_verdict !== report.verdict && (
              <> · the file said <span className="mono">{report.claimed_verdict}</span></>
            )}
          </p>
          <p className="faint">
            {Object.entries(report.summary).filter(([, n]) => n).map(([status, n]) => `${n} ${STATUS_TEXT[status as AirgapStatus]}`).join(" · ")}
          </p>
          {groups.map((g) => {
            const tests = report.tests.filter((t) => t.group === g);
            return tests.length ? <div key={g}><h3 style={{ textTransform: "capitalize" }}>{g}</h3><TestTable tests={tests} /></div> : null;
          })}
          {report.attempts.length > 0 && (
            <>
              <h3>Blocked connection attempts</h3>
              <table className="table">
                <thead><tr><th>From</th><th>To</th><th>Count</th></tr></thead>
                <tbody>
                  {report.attempts.map((a, i) => (
                    <tr key={i}><td data-label="From">{a.source}</td><td data-label="To" className="mono">{a.destination} {a.proto} ({a.kind})</td><td data-label="Count">{a.count}</td></tr>
                  ))}
                </tbody>
              </table>
            </>
          )}
          {report.dns_queries.length > 0 && (
            <>
              <h3>External names asked for</h3>
              <table className="table">
                <thead><tr><th>From</th><th>Name</th><th>Kind</th><th>Count</th></tr></thead>
                <tbody>
                  {report.dns_queries.map((q, i) => (
                    <tr key={i}><td data-label="From">{q.source}</td><td data-label="Name" className="mono">{q.name}</td><td data-label="Kind">{q.category}</td><td data-label="Count">{q.count}</td></tr>
                  ))}
                </tbody>
              </table>
            </>
          )}
          {report.leaks.length > 0 && (
            <Banner>Traffic left the host: {report.leaks.map((l) => `${l.source} → ${l.destination} ×${l.count}`).join(", ")}</Banner>
          )}
        </>
      )}
    </Card>
  );
}

export type { AirgapPolicy, AirgapView };
