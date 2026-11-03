import { useCallback } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api, formatBytes, formatWhen } from "../api";
import { Banner, Card, Empty, Stat, StatusPill, isActive, useLoad, usePoll } from "../components/ui";

/** A GPU board: die, memory and edge connector. Inherits the text colour. */
function GpuIcon() {
  return (
    <svg className="tile-icon" viewBox="0 0 24 24" width="18" height="18" aria-hidden="true" fill="none"
      stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round">
      <rect x="2.5" y="5" width="19" height="12" rx="2" />
      <rect x="7" y="8" width="6" height="6" rx="1" />
      <path d="M15.5 8.5h3M15.5 11h3M15.5 13.5h3M5 17v2.5M8 17v2.5M11 17v2.5M14 17v2.5" />
    </svg>
  );
}

const QUICK_BUILD = ["Developer", "Linux Admin", "Network Tools", "Ansible", "Kubernetes", "Minimal"];

export default function Dashboard() {
  const navigate = useNavigate();
  const { data, error, loading, reload } = useLoad(() => api.stats());
  const refresh = useCallback(() => reload(), [reload]);
  usePoll(refresh, Boolean(data?.recent.some((build) => isActive(build.status))));

  if (loading && !data) return <p className="dim">Loading…</p>;
  if (error) return <Banner>{error}</Banner>;
  if (!data) return null;

  return (
    <>
      <h1>LayerSmith</h1>
      <p className="dim">Build container images with purpose.</p>

      <div className="grid stats" style={{ marginTop: "1.25rem" }}>
        <Stat value={data.images} label="Images" />
        <Stat value={data.projects} label="Projects" />
        <Stat value={data.builds} label="Builds" />
        <Stat value={formatBytes(data.storage_bytes)} label="Storage" />
      </div>

      <div style={{ height: "1rem" }} />

      <Card title="Quick build">
        <p className="faint" style={{ marginTop: 0 }}>
          Start from a template and choose the base image and tools next, or import a Dockerfile you
          already have and build that instead.
        </p>
        <div className="grid cards">
          {QUICK_BUILD.map((template) => (
            <button
              key={template}
              className="tile"
              onClick={() => navigate(`/projects/new?template=${encodeURIComponent(template)}`)}
            >
              <div className="tile-title">{template}</div>
              <div className="tile-sub">Start from this template</div>
            </button>
          ))}
          <button className="tile tile-gpu" onClick={() => navigate("/projects/new?category=gpu-benchmark")}>
            <div className="tile-title tile-title-icon"><GpuIcon /> NVIDIA GPU &amp; LLM Benchmark</div>
            <div className="tile-sub">
              Benchmark NVIDIA GPUs and AI models. Measure token speed, inference latency, GPU compute,
              memory bandwidth and multi-GPU performance.
            </div>
          </button>
          <button className="tile tile-gpu" onClick={() => navigate("/projects/new?category=ai-ml")}>
            <div className="tile-title tile-title-icon"><GpuIcon /> AI / ML / GPU</div>
            <div className="tile-sub">
              NVIDIA PyTorch, CUDA, vLLM or TensorFlow: import or customise, test, export for an offline GPU
              cluster and generate Slurm batch scripts.
            </div>
          </button>
          <button className="tile tile-gpu" onClick={() => navigate("/projects/new?category=llm-stack")}>
            <div className="tile-title tile-title-icon"><GpuIcon /> LLM Inference Stack</div>
            <div className="tile-sub">
              Open WebUI, vLLM Semantic Router and several vLLM models: pick models, build, export, and chat with
              automatic model selection on an air-gapped GPU server.
            </div>
          </button>
          <button className="tile" onClick={() => navigate("/projects/new?category=openshift")}>
            <div className="tile-title">OpenShift Admin Toolkit</div>
            <div className="tile-sub">
              oc, kubectl, Helm, k9s, oc-mirror and OpenShift AI / GPU commands for Podman and Distrobox
            </div>
          </button>
          <button className="tile" onClick={() => navigate("/projects/new?category=opencode")}>
            <div className="tile-title">opencode Shared Terminal</div>
            <div className="tile-sub">
              The opencode coding agent for an air-gapped host: one always-running container, several users, each
              just types opencode
            </div>
          </button>
          <button className="tile" onClick={() => navigate("/projects/new?category=llm-training")}>
            <div className="tile-title">LLM Training &amp; Fine-tuning</div>
            <div className="tile-sub">LoRA/QLoRA, full fine-tuning, LLaMA-Factory, data preparation</div>
          </button>
          <button className="tile" onClick={() => navigate("/projects?import=1")}>
            <div className="tile-title">Import Dockerfile</div>
            <div className="tile-sub">Paste or upload an existing Dockerfile/Containerfile</div>
          </button>
        </div>
      </Card>

      <Card
        title="Recent builds"
        actions={<Link className="button" to="/builds">All builds</Link>}
      >
        {data.recent.length === 0 ? (
          <Empty>
            No builds yet. <Link to="/projects/new">Create your first image</Link>.
          </Empty>
        ) : (
          <table className="table">
            <thead>
              <tr>
                <th>Build</th>
                <th>Project</th>
                <th>Version</th>
                <th>Started</th>
                <th>Status</th>
              </tr>
            </thead>
            <tbody>
              {data.recent.map((build) => (
                <tr key={build.id} onClick={() => navigate(`/builds/${build.id}`)} style={{ cursor: "pointer" }}>
                  <td data-label="Build" className="mono">#{build.number}</td>
                  <td data-label="Project">{build.project_name ?? "-"}</td>
                  <td data-label="Version" className="mono">{build.version}</td>
                  <td data-label="Started" className="dim">{formatWhen(build.started_at ?? build.created_at)}</td>
                  <td data-label="Status"><StatusPill status={build.status} /></td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Card>
    </>
  );
}
