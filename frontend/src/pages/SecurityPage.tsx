import { useState } from "react";
import { Link, useNavigate } from "react-router";
import { formatWhen, Stats } from "../api";
import { Icon } from "../components/Icons";
import { Coverage, SecurityActions, SeverityBar, Trend } from "../components/Overview";
import { Banner, Card, Empty, Metric, PageHeader, PageSkeleton } from "../components/ui";

/** Every image in use and what its newest scan found; unscanned images are listed as such, never as clean. */
export default function SecurityPage({ stats, error }: { stats: Stats | null; error: string | null }) {
  const navigate = useNavigate();
  const [note, setNote] = useState<{ text: string; error: boolean } | null>(null);
  if (!stats) return error ? <Banner>Cannot reach the LayerSmith server: {error}</Banner> : <PageSkeleton />;
  const s = stats.security;
  const max = Math.max(1, ...s.images.map((row) => row.critical + row.high));
  const done = (text: string, isError: boolean) => setNote({ text, error: isError });

  return (
    <div className="page">
      <PageHeader title="Security" lede="The newest scan of the version of each image that is in use. Scanning is set up in Settings." />

      <section className="metrics" aria-label="Security figures">
        <Metric icon="shield" label="Critical" value={s.scanned ? s.critical : "N/A"}
          sub={s.fixable ? `${s.fixable.critical} with a fix` : undefined} tone={s.scanned ? (s.critical ? "fail" : "ok") : undefined} />
        <Metric icon="alert" label="High" value={s.scanned ? s.high : "N/A"}
          sub={s.fixable ? `${s.fixable.high} with a fix` : undefined} tone={s.scanned ? (s.high ? "fail" : "ok") : undefined} />
        <Metric icon="shieldCheck" label="Scanned" value={`${s.scanned} / ${s.in_use ?? s.scanned + s.unscanned}`}
          sub={s.unscanned ? `${s.unscanned} awaiting a scan` : "every image in use"} tone={s.unscanned ? "warn" : s.scanned ? "ok" : undefined} />
        <Metric icon="clock" label="Last scan" value={s.last_scan_at ? formatWhen(s.last_scan_at) : "N/A"}
          sub={s.last_scan_at ? "newest completed scan" : "no completed scan"} />
      </section>

      {note && <Banner kind={note.error ? "error" : "info"}>{note.text}</Banner>}

      <Card title="Needs attention" actions={<span className="meta">critical and high findings, worst first</span>}>
        {s.images.length === 0 ? (
          <Empty icon="shieldCheck">{s.scanned ? "No scanned image has critical or high findings." : "No image has a completed scan yet."}</Empty>
        ) : (
          <div className="table-wrap">
            <table className="table sec-table">
              <thead><tr><th>Image</th><th>Findings</th><th className="num">Critical</th><th className="num">High</th>
                <th className="num">With a fix</th><th>Trend</th><th>Scanned</th><th><span className="sr-only">Actions</span></th></tr></thead>
              <tbody>
                {s.images.map((row) => (
                  <tr key={row.build_id} className="clickable" onClick={() => navigate(`/builds/${row.build_id}#security`)}>
                    <td data-label="Image"><Link to={`/builds/${row.build_id}#security`} onClick={(e) => e.stopPropagation()} className="cell-title">
                      {row.name} <span className="mono dim">{row.version}</span></Link></td>
                    <td data-label="Findings" className="bar-cell"><SeverityBar image={row} max={max} /></td>
                    <td data-label="Critical" className={`num${row.critical ? " fail-text" : ""}`}>{row.critical}</td>
                    <td data-label="High" className={`num${row.high ? " sev-h-text" : ""}`}>{row.high}</td>
                    <td data-label="With a fix" className="num">{row.fixable_critical + row.fixable_high}</td>
                    <td data-label="Trend">{row.previous ? <Trend image={row} /> : <span className="faint">-</span>}</td>
                    <td data-label="Scanned" className="faint">{formatWhen(row.finished_at)}</td>
                    <td data-label="Actions"><SecurityActions image={row} onDone={done} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      <div className="grid two">
        <Card title="Awaiting a scan">
          <Coverage security={s} />
          {(s.awaiting?.length ?? 0) === 0 ? <p className="faint small-text">Every image in use has a completed scan.</p> : (
            <ul className="list">
              {s.awaiting!.map((row) => (
                <li key={row.build_id}>
                  <Icon name="clock" size={15} className="warn-text" />
                  <div className="grow">
                    <Link to={`/builds/${row.build_id}#security`} className="cell-title">{row.name} <span className="mono dim">{row.version}</span></Link>
                    <div className="cell-sub">{row.state}</div>
                  </div>
                  <SecurityActions image={row} onDone={done} />
                </li>
              ))}
            </ul>
          )}
        </Card>
        <Card title="No critical or high findings">
          {(s.clean?.length ?? 0) === 0 ? <p className="faint small-text">None yet.</p> : (
            <ul className="list">
              {s.clean!.map((row) => (
                <li key={row.build_id}>
                  <Icon name="shieldCheck" size={15} className="ok-text" />
                  <div className="grow">
                    <Link to={`/builds/${row.build_id}#security`} className="cell-title">{row.name} <span className="mono dim">{row.version}</span></Link>
                    <div className="cell-sub">{row.medium} medium, {row.low} low · scanned {formatWhen(row.finished_at)}</div>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </Card>
      </div>
    </div>
  );
}
