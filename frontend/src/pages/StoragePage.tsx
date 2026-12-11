import { FormEvent, useEffect, useMemo, useState } from "react";
import { Link } from "react-router";
import { api, Build, formatBytes, formatWhen, Stats, StorageThresholds } from "../api";
import { DeleteBuildButton } from "../components/DeleteBuild";
import { StorageBar, StorageHeadline, StorageLegend } from "../components/Overview";
import { Banner, Card, Empty, PageHeader, PageSkeleton, useLoad } from "../components/ui";

function Thresholds({ current, onSaved }: { current: StorageThresholds; onSaved: () => void }) {
  const [values, setValues] = useState(current);
  const [message, setMessage] = useState<{ error: boolean; text: string } | null>(null);
  const [saving, setSaving] = useState(false);
  useEffect(() => setValues(current), [current]);

  async function save(event: FormEvent) {
    event.preventDefault();
    setSaving(true);
    setMessage(null);
    try {
      await api.updateStorageThresholds(values);
      setMessage({ error: false, text: "Saved." });
      onSaved();
    } catch (exc) {
      setMessage({ error: true, text: (exc as Error).message });
    } finally {
      setSaving(false);
    }
  }

  return (
    <Card title="Warning thresholds">
      <p className="faint small-text" style={{ marginTop: 0 }}>
        Disk use, in percent of the data volume, at which the dashboard warns. Reaching one never deletes anything:
        archives, models and builds are only removed by you.
      </p>
      <form onSubmit={save} className="threshold-form">
        {(["warn", "high", "critical"] as const).map((key) => (
          <div className="field" key={key}>
            <label htmlFor={`t-${key}`}>{key === "warn" ? "Warning" : key === "high" ? "High" : "Critical"} (%)</label>
            <input id={`t-${key}`} type="number" min={1} max={99} value={values[key]} required
              onChange={(e) => setValues({ ...values, [key]: Number(e.target.value) })} />
          </div>
        ))}
        <button type="submit" className="primary" disabled={saving}>{saving ? "Saving…" : "Save"}</button>
      </form>
      {message && <p className={message.error ? "fail-text small-text" : "faint small-text"} role="status">{message.text}</p>}
    </Card>
  );
}

/** Where the space goes, and the archives that take it: largest first, each with its build and a delete action. */
export default function StoragePage({ stats, error, reload }: { stats: Stats | null; error: string | null; reload: () => void }) {
  const builds = useLoad(() => api.storedBuilds());
  const [message, setMessage] = useState<{ error: boolean; text: string } | null>(null);
  const archives = useMemo(() => (builds.data ?? [])
    .filter((b) => (b.export_size ?? 0) + (b.airgap_size ?? 0) > 0)
    .sort((a, b) => ((b.export_size ?? 0) + (b.airgap_size ?? 0)) - ((a.export_size ?? 0) + (a.airgap_size ?? 0))), [builds.data]);
  if (!stats) return error ? <Banner>Cannot reach the LayerSmith server: {error}</Banner> : <PageSkeleton />;
  const storage = stats.storage;
  const done = (result: { error: boolean; text: string }) => {
    setMessage(result);
    if (!result.error) { builds.reload(); reload(); }
  };

  return (
    <div className="page">
      <PageHeader title="Storage" lede="What LayerSmith keeps on its data volume, and the archives that use the most space." />
      {message && <Banner kind={message.error ? "error" : "info"}>{message.text}</Banner>}
      {!storage ? <Banner kind="warn">This server does not report storage by category yet.</Banner> : (
        <div className="grid storage-grid">
          <Card title="Data volume" actions={storage.disk && <span className="meta mono">{storage.disk.path}</span>}>
            <StorageHeadline storage={storage} />
            <StorageBar storage={storage} />
            <StorageLegend storage={storage} />
            {storage.other === null && storage.disk && (
              <p className="faint small-text">Not every category could be counted, so the bar shows total use only.</p>
            )}
          </Card>
          <Thresholds current={storage.thresholds} onSaved={reload} />
        </div>
      )}

      <Card title="Archives" actions={<span className="meta">{archives.length} builds with stored files</span>}>
        {builds.error ? <Banner>{builds.error}</Banner> : builds.loading && !builds.data ? <PageSkeleton /> : archives.length === 0 ? (
          <Empty icon="archive">No image archive or air-gap bundle is stored.</Empty>
        ) : (
          <div className="table-wrap" id="archives">
            <table className="table">
              <thead><tr><th>Build</th><th className="num">Archive</th><th className="num">Air-gap bundle</th><th>Built</th><th><span className="sr-only">Actions</span></th></tr></thead>
              <tbody>
                {archives.map((build: Build) => (
                  <tr key={build.id}>
                    <td data-label="Build"><Link to={`/builds/${build.id}`} className="cell-title">{build.project_name ?? "-"} <span className="mono dim">{build.version}</span></Link>
                      <span className="faint"> #{build.number}</span></td>
                    <td data-label="Archive" className="num">{build.export_size ? formatBytes(build.export_size) : "-"}</td>
                    <td data-label="Air-gap bundle" className="num">{build.airgap_size ? formatBytes(build.airgap_size) : "-"}</td>
                    <td data-label="Built" className="faint">{formatWhen(build.finished_at ?? build.created_at)}</td>
                    <td data-label="Actions" className="nowrap"><DeleteBuildButton build={build} onDone={done} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>
    </div>
  );
}
