/** Pieces the dashboard shares with the Security and Storage pages: one way to draw a figure, everywhere. */
import { useState } from "react";
import { Link } from "react-router";
import { api, formatBytes, formatWhen, SecurityImage, Stats, StorageSummary } from "../api";
import { Icon } from "./Icons";

const SEGMENT_CLASS: Record<string, string> = { archives: "seg-archives", airgap: "seg-airgap", models: "seg-models", cache: "seg-cache" };
const LEVEL_TEXT: Record<string, string> = { ok: "OK", warn: "Warning", high: "High", critical: "Critical" };

/** Disk use on the data volume: one bar split by category when the categories are parts of that volume. */
export function StorageBar({ storage }: { storage: StorageSummary }) {
  const { disk, thresholds } = storage;
  if (!disk || !disk.total) return <p className="faint">Disk use is not measurable on this host.</p>;
  const pct = (bytes: number) => `${Math.max(0, Math.min(100, (bytes / disk.total) * 100))}%`;
  const segments = storage.categories.filter((c) => c.on_volume && c.bytes);
  const exclusive = storage.other !== null;
  return (
    <div className="storage-bar-wrap">
      <div className={`storage-bar level-${storage.level ?? "ok"}`} role="meter" aria-label="Disk used"
        aria-valuenow={storage.percent ?? 0} aria-valuemin={0} aria-valuemax={100}>
        {exclusive ? (
          <>
            {segments.map((c) => <span key={c.id} className={SEGMENT_CLASS[c.id]} style={{ width: pct(c.bytes!) }} title={`${c.label}: ${formatBytes(c.bytes)}`} />)}
            <span className="seg-other" style={{ width: pct(storage.other!) }} title={`Other: ${formatBytes(storage.other)}`} />
          </>
        ) : <span className="seg-used" style={{ width: pct(disk.used) }} />}
        {(["warn", "high", "critical"] as const).map((key) => (
          <i key={key} className={`tick tick-${key}`} style={{ left: `${thresholds[key]}%` }} title={`${LEVEL_TEXT[key]} at ${thresholds[key]} %`} />
        ))}
      </div>
    </div>
  );
}

export function StorageLegend({ storage, compact }: { storage: StorageSummary; compact?: boolean }) {
  const rows = storage.categories.filter((c) => !compact || c.bytes);
  return (
    <ul className="legend">
      {rows.map((c) => (
        <li key={c.id}>
          <span className={`swatch ${c.on_volume ? SEGMENT_CLASS[c.id] : "seg-off"}`} aria-hidden="true" />
          {c.link ? <Link to={c.link}>{c.label}</Link> : <span>{c.label}</span>}
          {!c.on_volume && <span className="faint" title={c.path}> (other mount)</span>}
          <span className="legend-value">{c.bytes === null ? "too many files to count" : formatBytes(c.bytes)}</span>
        </li>
      ))}
      {storage.other !== null && (
        <li><span className="swatch seg-other" aria-hidden="true" /><span>Other use of the volume</span>
          <span className="legend-value">{formatBytes(storage.other)}</span></li>
      )}
      {storage.disk && (
        <li><span className="swatch seg-free" aria-hidden="true" /><span>Free</span>
          <span className="legend-value">{formatBytes(storage.disk.free)} of {formatBytes(storage.disk.total)}</span></li>
      )}
    </ul>
  );
}

export function StorageHeadline({ storage }: { storage: StorageSummary }) {
  if (storage.percent === null || !storage.disk) return null;
  return (
    <div className="storage-head">
      <strong className={`level-text level-${storage.level}`}>{Math.round(storage.percent)} % used</strong>
      <span className="faint">{formatBytes(storage.disk.free)} free</span>
      {storage.level && storage.level !== "ok" && (
        <span className={`pill ${storage.level === "warn" ? "queued" : "failed"}`}>{LEVEL_TEXT[storage.level]}: over {storage.thresholds[storage.level]} %</span>
      )}
    </div>
  );
}

/** Critical and high findings of one image as a horizontal bar, scaled to the worst image shown. */
export function SeverityBar({ image, max }: { image: { critical: number; high: number }; max: number }) {
  const width = (n: number) => `${max ? (n / max) * 100 : 0}%`;
  return (
    <div className="sev-meter" aria-hidden="true">
      <span className="c" style={{ width: width(image.critical) }} />
      <span className="h" style={{ width: width(image.high) }} />
    </div>
  );
}

export function Trend({ image }: { image: SecurityImage }) {
  if (!image.previous) return null;
  const now = image.critical + image.high;
  const delta = now - image.previous.severe;
  if (delta === 0) return <span className="trend flat" title={`Same as ${image.previous.version}`}>±0</span>;
  return (
    <span className={`trend ${delta > 0 ? "up" : "down"}`} title={`${image.previous.severe} in ${image.previous.version}`}>
      <Icon name={delta > 0 ? "trendUp" : "trendDown"} size={13} />{delta > 0 ? `+${delta}` : delta}
    </span>
  );
}

/** Rescan or rebuild one image from where its findings are shown; the outcome is reported in place. */
export function SecurityActions({ image, onDone }: { image: { project_id: string; build_id: string; name: string }; onDone?: (text: string, error: boolean) => void }) {
  const [busy, setBusy] = useState<"scan" | "rebuild" | null>(null);
  async function run(kind: "scan" | "rebuild") {
    setBusy(kind);
    try {
      if (kind === "scan") {
        await api.startScan(image.build_id);
        onDone?.(`${image.name}: scan started.`, false);
      } else {
        const result = await api.rebuildImages([image.project_id], "security");
        onDone?.(result.queued.length ? `${image.name}: new version ${result.queued[0].version} queued.`
          : `${image.name}: ${result.refused[0]?.error ?? "not queued"}`, !result.queued.length);
      }
    } catch (exc) {
      onDone?.(`${image.name}: ${(exc as Error).message}`, true);
    } finally {
      setBusy(null);
    }
  }
  return (
    <span className="row-actions">
      <button type="button" className="small ghost" disabled={busy !== null} onClick={(e) => { e.stopPropagation(); run("scan"); }}
        title="Scan this version again with the current vulnerability database">
        <Icon name="refresh" size={13} />{busy === "scan" ? "Starting…" : "Rescan"}
      </button>
      <button type="button" className="small ghost" disabled={busy !== null} onClick={(e) => { e.stopPropagation(); run("rebuild"); }}
        title="Build a new version with the current base image and packages">
        <Icon name="hammer" size={13} />{busy === "rebuild" ? "Queuing…" : "Rebuild"}
      </button>
    </span>
  );
}

/** Scan coverage as one line and one bar: unscanned images are counted, never read as clean. */
export function Coverage({ security }: { security: Stats["security"] }) {
  const total = security.in_use ?? security.scanned + security.unscanned;
  if (!total) return null;
  const pct = Math.round((security.scanned / total) * 100);
  return (
    <div className="coverage">
      <div className="coverage-line">
        <span>Scan coverage</span>
        <span className={security.unscanned ? "warn-text" : "ok-text"}>{security.scanned} of {total} images</span>
      </div>
      <div className={`meter${security.unscanned ? " warn" : " ok"}`} role="meter" aria-label="Scan coverage"
        aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100}><span style={{ width: `${pct}%` }} /></div>
      {security.last_scan_at && <div className="faint small-text">Last completed scan {formatWhen(security.last_scan_at)}</div>}
    </div>
  );
}
