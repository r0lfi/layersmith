import { useCallback, useMemo, useState } from "react";
import { useNavigate, useSearchParams } from "react-router";
import { api, Build, formatBytes, formatDuration, formatWhen } from "../api";
import { DeleteBuildButton } from "../components/DeleteBuild";
import { Icon } from "../components/Icons";
import { Banner, Card, Empty, PageHeader, PageSkeleton, StatusPill, isActive, useLoad, useMedia, usePoll } from "../components/ui";
import BuildDetail from "./BuildDetail";

type Filter = "all" | "active" | "failed" | "ready";
const FILTERS: { id: Filter; label: string; test: (b: Build) => boolean }[] = [
  { id: "all", label: "All", test: () => true },
  { id: "active", label: "Running and queued", test: (b) => isActive(b.status) },
  { id: "failed", label: "Failed", test: (b) => b.status === "failed" || b.status === "cancelled" },
  { id: "ready", label: "Ready", test: (b) => b.status === "ready" },
];

export default function Builds() {
  const navigate = useNavigate();
  const [params, setParams] = useSearchParams();
  const wide = useMedia("(min-width: 1280px)");
  const { data, error, loading, reload } = useLoad(() => api.builds(200));
  const refresh = useCallback(() => reload(), [reload]);
  usePoll(refresh, Boolean(data?.some((build) => isActive(build.status))));
  const [message, setMessage] = useState<{ error: boolean; text: string } | null>(null);
  // The dashboard links here with ?filter=failed or ?filter=active.
  const [filter, setFilter] = useState<Filter>(() => FILTERS.some((f) => f.id === params.get("filter")) ? params.get("filter") as Filter : "all");
  const [query, setQuery] = useState("");
  const selectedId = wide ? params.get("selected") : null;
  const done = (result: { error: boolean; text: string }) => {
    setMessage(result);
    if (!result.error) reload();
  };

  const shown = useMemo(() => {
    const test = FILTERS.find((f) => f.id === filter)!.test;
    const needle = query.trim().toLowerCase();
    return (data ?? []).filter((b) => test(b)
      && (!needle || `${b.project_name ?? ""} ${b.version} #${b.number}`.toLowerCase().includes(needle)));
  }, [data, filter, query]);

  function open(build: Build) {
    if (wide) setParams({ selected: build.id }, { replace: true });
    else navigate(`/builds/${build.id}`);
  }

  if (error) return <Banner>{error}</Banner>;
  if (loading && !data) return <PageSkeleton />;

  return (
    <div className="page">
      <PageHeader title="Builds" lede="Every build is an immutable version: what was built, from which base, and how it went."
        actions={<button className="ghost" onClick={refresh}><Icon name="refresh" />Refresh</button>} />

      {message && (message.error ? <Banner>{message.text}</Banner> : <Banner kind="info">{message.text}</Banner>)}

      {data && data.length === 0 ? (
        <Card><Empty icon="hammer">No builds yet.</Empty></Card>
      ) : (
        <div className={`master-detail${selectedId ? " has-detail" : ""}`} style={{ ["--list-w" as string]: "40%" }}>
          <Card>
            <div className="toolbar" style={{ marginBottom: "0.7rem" }}>
              <label className="search">
                <span className="sr-only">Search builds</span>
                <Icon name="search" />
                <input type="search" value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Image, version or #number" />
              </label>
              <div className="seg" role="group" aria-label="Show">
                {FILTERS.map((f) => (
                  <button key={f.id} className={filter === f.id ? "on" : ""} aria-pressed={filter === f.id} onClick={() => setFilter(f.id)}>
                    {f.id === "active" ? "Active" : f.label} <span className="faint">{(data ?? []).filter(f.test).length}</span>
                  </button>
                ))}
              </div>
            </div>
            {shown.length === 0 ? <Empty icon="search">No build matches.</Empty> : (
              <div className="table-wrap">
                <table className="table">
                  <thead>
                    <tr>
                      <th>Image</th>
                      <th>Build</th>
                      <th>Status</th>
                      <th>Started</th>
                      {!selectedId && <th>Duration</th>}
                      {!selectedId && <th className="num">Size</th>}
                      {!selectedId && <th aria-label="Actions"></th>}
                    </tr>
                  </thead>
                  <tbody>
                    {shown.map((build) => (
                      <tr key={build.id} className={`clickable${build.id === selectedId ? " selected" : ""}`} onClick={() => open(build)}>
                        <td data-label="Image" className="primary-cell">
                          <span className="cell-title">{build.project_name ?? "-"}</span>{" "}
                          <span className="mono dim">{build.version}</span>
                          {build.project_deleted && <div className="cell-sub">deleted image</div>}
                        </td>
                        <td data-label="Build" className="mono dim">#{build.number}</td>
                        <td data-label="Status"><StatusPill status={build.status} /></td>
                        <td data-label="Started" className="dim nowrap">{formatWhen(build.started_at ?? build.created_at)}</td>
                        {!selectedId && <td data-label="Duration" className="nowrap">{formatDuration(build.duration_seconds)}</td>}
                        {!selectedId && <td data-label="Size" className="num nowrap">{formatBytes(build.image_size)}</td>}
                        {!selectedId && (
                          <td className="actions-cell" onClick={(event) => event.stopPropagation()}>
                            <DeleteBuildButton build={build} onDone={done} />
                          </td>
                        )}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Card>
          {selectedId && (
            <div className="detail-pane">
              <div className="row end" style={{ marginBottom: "0.5rem" }}>
                <button className="ghost small" onClick={() => setParams({}, { replace: true })}>
                  <Icon name="close" size={14} />Close
                </button>
              </div>
              <BuildDetail id={selectedId} />
            </div>
          )}
        </div>
      )}
    </div>
  );
}
