import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import {
  api, StackCatalog, StackModelRequest, StackRequest, StackResolve, StackRole, StackRoute,
} from "../api";
import { Banner, Card, Field } from "../components/ui";
import { CodeBlock } from "../components/Training";

const STEPS = ["Hardware and runtime", "Models", "Roles and routing", "Optional components", "Review", "Build"];
const ROLES: StackRole[] = ["general", "coding", "reasoning", "math", "fast"];

const DIAGRAM = `browser -> Open WebUI -> envoy:8899 --ExtProc--> vLLM Semantic Router v0.4 (chooses the model)
                             \\-> vllm-<alias>:8000   one vLLM container per model
llmstack-sync: /health of every model -> router configuration with ready models only`;

const lines = (text: string) => text.split("\n").map((line) => line.trim()).filter(Boolean);
const numberOr = (value: string, fallback: number | null) => (value.trim() === "" ? fallback : Number(value));

export default function LlmStackWizard({ onLeave }: { onLeave: () => void }) {
  const navigate = useNavigate();
  const [catalog, setCatalog] = useState<StackCatalog | null>(null);
  const [request, setRequest] = useState<StackRequest | null>(null);
  const [resolved, setResolved] = useState<StackResolve | null>(null);
  const [step, setStep] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [tag, setTag] = useState("1.0.0");
  const [containerfile, setContainerfile] = useState("");
  const [showConfig, setShowConfig] = useState(false);
  const [facts, setFacts] = useState<Record<number, string>>({});

  useEffect(() => {
    api.stackCatalog().then((value) => {
      setCatalog(value);
      setRequest(structuredClone(value.defaults.h200 ?? Object.values(value.defaults)[0]));
    }, (exc: Error) => setError(exc.message));
  }, []);

  useEffect(() => {
    if (!request) return;
    let cancelled = false;
    setContainerfile("");
    const timer = setTimeout(() => {
      api.stackResolve(request).then((value) => !cancelled && setResolved(value),
        (exc: Error) => !cancelled && setError(exc.message));
    }, 300);
    return () => { cancelled = true; clearTimeout(timer); };
  }, [request]);

  if (!catalog || !request) return error ? <Banner>{error}</Banner> : <p className="dim">Loading the AI POC…</p>;

  const recipe = resolved?.recipe;
  const update = (patch: Partial<StackRequest>) => setRequest({ ...request, ...patch });
  const setModel = (index: number, patch: Partial<StackModelRequest>) =>
    update({ models: request.models.map((model, i) => (i === index ? { ...model, ...patch } : model)) });
  const setRoute = (index: number, patch: Partial<StackRoute>) =>
    update({ policy: { ...request.policy, routes: request.policy.routes.map((r, i) => (i === index ? { ...r, ...patch } : r)) } });
  const spec = { aiml: { template: catalog.aiml.template, version: catalog.aiml.version, mode: "custom", stack: request } };
  const repository = `localhost/${request.name}-vllm`;
  const problems = resolved && !resolved.ok ? (resolved.error ? [resolved.error] : resolved.errors ?? []) : [];

  function chooseProfile(profile: string) {
    const defaults = structuredClone(catalog!.defaults[profile]);
    setRequest({ ...defaults, runtime: request!.runtime, name: request!.name });
  }

  function addModel() {
    update({ models: [...request!.models, {
      alias: `model${request!.models.length + 1}`, roles: ["general"], source: "catalog",
      catalog_key: "qwen2.5-0.5b-instruct", autostart: false, gpus: [0], gpu_memory_gib: 4,
      max_model_len: 8192, max_num_seqs: 32,
    }] });
  }

  async function readFacts(index: number) {
    const model = request!.models[index];
    setFacts({ ...facts, [index]: "Reading config.json from Hugging Face…" });
    try {
      const value = await api.stackModelFacts(model.repo_id ?? "", model.revision ?? "main");
      if (!value.ok) { setFacts({ ...facts, [index]: value.error ?? "failed" }); return; }
      setModel(index, { facts: value.facts });
      setFacts({ ...facts, [index]: `Read: ${value.facts?.weights_gb} GB weights, ${value.facts?.layers} layers, context ${value.facts?.context}, licence ${value.facts?.licence}` });
    } catch (exc) {
      setFacts({ ...facts, [index]: (exc as Error).message });
    }
  }

  async function preview() {
    try {
      const value = await api.preview({ name: request!.name, description: "", template: catalog!.profile.name, spec });
      setContainerfile(value.containerfile);
    } catch (exc) {
      setError((exc as Error).message);
    }
  }

  async function build() {
    if (!resolved?.ok) return;
    setBusy(true);
    setError(null);
    try {
      const project = await api.createProject({
        name: request!.name, repository, template: catalog!.profile.name, mode: "gui", spec,
        description: `${catalog!.profile.name}: ${request!.models.map((m) => m.alias).join(", ")}`,
      });
      const result = await api.startBuild(project.id, tag);
      navigate(`/builds/${result.id}`);
    } catch (exc) {
      setError((exc as Error).message);
      setBusy(false);
    }
  }

  return (
    <div style={{ marginTop: "1rem" }}>
      <div className="row" style={{ marginBottom: "1rem" }}>
        <div>
          <h2 style={{ margin: 0 }}>{catalog.profile.name}</h2>
          <p className="dim" style={{ marginBottom: 0 }}>{catalog.profile.description}</p>
          <p className="faint" style={{ marginTop: "0.2rem" }}>
            vLLM {catalog.aiml.version} (AI/ML template) · Semantic Router {catalog.images.router.version} ·
            Open WebUI {catalog.images["open-webui"].version} · verified {catalog.verified}
          </p>
        </div>
        <span className="spacer" />
        <button onClick={onLeave}>Back to general images</button>
      </div>
      {error && <Banner>{error}</Banner>}

      <div className="row" style={{ gap: "0.4rem", flexWrap: "wrap", marginBottom: "1rem" }}>
        {STEPS.map((label, index) => (
          <button key={label} className={index === step ? "primary" : "ghost"} onClick={() => setStep(index)}>
            {index + 1}. {label}
          </button>
        ))}
      </div>

      {step === 0 && (
        <Card title="1. Hardware profile and container runtime">
          <pre className="code">{DIAGRAM}</pre>
          <div className="grid two">
            {Object.entries(catalog.profiles).map(([key, profile]) => (
              <button key={key} className={`tile ${request.profile === key ? "selected" : ""}`} onClick={() => chooseProfile(key)}>
                <div className="tile-title">{profile.label}</div>
                <div className="tile-sub">{profile.description}</div>
              </button>
            ))}
          </div>
          <div className="grid two" style={{ marginTop: "1rem" }}>
            <Field label="GPUs in the server">
              <input type="number" min={1} max={8} value={request.gpu_count}
                onChange={(e) => update({ gpu_count: Number(e.target.value) })} />
            </Field>
            <Field label="Memory per GPU (GiB, as nvidia-smi reports it)" hint="H200 NVL: 140.4 · a 16 GB card: about 15.6">
              <input type="number" step="0.1" value={request.gpu_memory_gib}
                onChange={(e) => update({ gpu_memory_gib: Number(e.target.value) })} />
            </Field>
            <Field label="Container runtime on the GPU server">
              <select value={request.runtime} onChange={(e) => update({ runtime: e.target.value as "podman" | "docker" })}>
                {Object.entries(catalog.runtimes).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
              </select>
            </Field>
            <Field label="Stack name" hint="Prefix of container names; also the project name here.">
              <input value={request.name} onChange={(e) => update({ name: e.target.value })} />
            </Field>
          </div>
        </Card>
      )}

      {step === 1 && (
        <Card title="2. Models" actions={<button onClick={addModel}>Add model</button>}>
          <p className="faint" style={{ marginTop: 0 }}>
            Configured is not the same as running: every model here is in the stack, but only those that start
            automatically take GPU memory at start. Others start with <span className="mono">llmstack model start</span>.
            Weights are stored on the GPU server's disk, never in the image.
          </p>
          {request.models.map((model, index) => {
            const est = recipe?.models.find((m) => m.alias === model.alias)?.estimate;
            return (
              <div key={index} className="card" style={{ marginBottom: "0.8rem" }}>
                <div className="grid two">
                  <Field label="Alias (the model name in Open WebUI)">
                    <input value={model.alias} onChange={(e) => setModel(index, { alias: e.target.value })} />
                  </Field>
                  <Field label="Source">
                    <select value={model.source === "catalog" ? `catalog:${model.catalog_key}` : model.source}
                      onChange={(e) => {
                        const value = e.target.value;
                        if (value.startsWith("catalog:")) {
                          const key = value.slice(8);
                          const entry = catalog.models[key];
                          setModel(index, { source: "catalog", catalog_key: key, repo_id: null, local_path: null, facts: undefined,
                                            tool_parser: entry.tool_parser, reasoning_parser: entry.reasoning_parser });
                        } else {
                          setModel(index, { source: value as "hf" | "local", catalog_key: null, facts: model.facts ?? {} });
                        }
                      }}>
                      {Object.entries(catalog.models).map(([key, entry]) => (
                        <option key={key} value={`catalog:${key}`}>
                          {entry.repo_id} ({entry.params}, {entry.weights_gb} GB{entry.quant ? `, ${entry.quant}` : ""}, {entry.licence})
                          {entry.local?.status === "ready" ? " — downloaded" : ""}
                        </option>
                      ))}
                      <option value="hf">Any Hugging Face model (or one from the Models page)…</option>
                      <option value="local">A model folder already on the GPU server…</option>
                    </select>
                  </Field>
                </div>
                {model.source === "hf" && (
                  <div className="row" style={{ gap: "0.5rem", alignItems: "flex-end" }}>
                    <Field label="Hugging Face id">
                      <input list="llm-catalog" value={model.repo_id ?? ""} placeholder="Qwen/Qwen3-14B"
                        onChange={(e) => setModel(index, { repo_id: e.target.value })} />
                    </Field>
                    <datalist id="llm-catalog">
                      {catalog.llm_catalog.map((entry) => <option key={entry.key} value={entry.repo_id} />)}
                    </datalist>
                    <button onClick={() => readFacts(index)}>Read size and architecture</button>
                    {facts[index] && <span className="faint">{facts[index]}</span>}
                  </div>
                )}
                {model.source === "local" && (
                  <div className="grid two">
                    <Field label="Path on the GPU server"><input value={model.local_path ?? ""} placeholder="/data/models/my-model"
                      onChange={(e) => setModel(index, { local_path: e.target.value })} /></Field>
                    <Field label="Weights (GB), layers, KV heads, head size, context" hint="For the memory estimate; from the model's config.json.">
                      <div className="row" style={{ gap: "0.3rem" }}>
                        {(["weights_gb", "layers", "kv_heads", "head_dim", "context"] as const).map((key) => (
                          <input key={key} style={{ width: "6rem" }} placeholder={key} value={model.facts?.[key] ?? ""}
                            onChange={(e) => setModel(index, { facts: { ...model.facts, [key]: numberOr(e.target.value, null) } })} />
                        ))}
                      </div>
                    </Field>
                  </div>
                )}
                <div className="row" style={{ gap: "0.4rem 1rem", flexWrap: "wrap", margin: "0.4rem 0" }}>
                  <span className="faint">Roles:</span>
                  {ROLES.map((role) => (
                    <label key={role} className="check">
                      <input type="checkbox" checked={model.roles.includes(role)}
                        onChange={(e) => setModel(index, { roles: e.target.checked ? [...model.roles, role] : model.roles.filter((r) => r !== role) })} />
                      <span>{catalog.roles[role].label}</span>
                    </label>
                  ))}
                  <label className="check">
                    <input type="checkbox" checked={model.autostart} onChange={(e) => setModel(index, { autostart: e.target.checked })} />
                    <span><strong>Starts automatically</strong></span>
                  </label>
                </div>
                <div className="grid two">
                  <Field label="GPUs (comma separated; more than one = tensor parallel)">
                    <input value={model.gpus.join(",")}
                      onChange={(e) => {
                        const gpus = e.target.value.split(",").map((v) => v.trim()).filter(Boolean).map(Number);
                        setModel(index, { gpus, tensor_parallel_size: gpus.length || 1 });
                      }} />
                  </Field>
                  <Field label="GPU memory budget (GiB per GPU)" hint={est ? `weights ${est.weights_gib ?? "?"} GiB · KV cache ${est.kv_gib ?? "?"} GiB · ${est.full_sequences ?? "?"} full-length sequences` : undefined}>
                    <input type="number" step="0.5" value={model.gpu_memory_gib}
                      onChange={(e) => setModel(index, { gpu_memory_gib: Number(e.target.value) })} />
                  </Field>
                  <Field label="Maximum context (tokens)">
                    <input type="number" value={model.max_model_len ?? ""} onChange={(e) => setModel(index, { max_model_len: Number(e.target.value) })} />
                  </Field>
                  <Field label="Maximum concurrent sequences">
                    <input type="number" value={model.max_num_seqs ?? ""} onChange={(e) => setModel(index, { max_num_seqs: Number(e.target.value) })} />
                  </Field>
                </div>
                <details>
                  <summary className="faint">Advanced: dtype, quantisation, parsers, batching, port</summary>
                  <div className="grid two" style={{ marginTop: "0.5rem" }}>
                    <Field label="dtype"><select value={model.dtype ?? "auto"} onChange={(e) => setModel(index, { dtype: e.target.value })}>
                      {catalog.dtypes.map((d) => <option key={d}>{d}</option>)}</select></Field>
                    <Field label="Quantisation" hint="Empty: read from the model (AWQ, FP8 … are detected)">
                      <select value={model.quantization ?? ""} onChange={(e) => setModel(index, { quantization: e.target.value || null })}>
                        <option value="">from the model</option>{catalog.quantizations.map((q) => <option key={q}>{q}</option>)}</select></Field>
                    <Field label="KV cache dtype"><select value={model.kv_cache_dtype ?? "auto"} onChange={(e) => setModel(index, { kv_cache_dtype: e.target.value })}>
                      <option>auto</option><option>fp8</option></select></Field>
                    <Field label="Max batched tokens (empty: vLLM default)">
                      <input value={model.max_num_batched_tokens ?? ""} onChange={(e) => setModel(index, { max_num_batched_tokens: numberOr(e.target.value, null) })} /></Field>
                    <Field label="Tool-call parser"><select value={model.tool_parser ?? ""} onChange={(e) => setModel(index, { tool_parser: e.target.value || null })}>
                      <option value="">none</option>{catalog.tool_parsers.map((p) => <option key={p}>{p}</option>)}</select></Field>
                    <Field label="Reasoning parser"><select value={model.reasoning_parser ?? ""} onChange={(e) => setModel(index, { reasoning_parser: e.target.value || null })}>
                      <option value="">none</option>{catalog.reasoning_parsers.map((p) => <option key={p}>{p}</option>)}</select></Field>
                    <Field label="Publish API on 127.0.0.1 (port, empty: internal only)">
                      <input value={model.publish_port ?? ""} onChange={(e) => setModel(index, { publish_port: numberOr(e.target.value, null) })} /></Field>
                    <label className="check"><input type="checkbox" checked={Boolean(model.trust_remote_code)}
                      onChange={(e) => setModel(index, { trust_remote_code: e.target.checked })} />
                      <span>--trust-remote-code <span className="faint">(runs Python from the model folder; only for reviewed models)</span></span></label>
                  </div>
                </details>
                <div className="row" style={{ marginTop: "0.4rem" }}>
                  {catalog.models[model.catalog_key ?? ""]?.note && <span className="faint">{catalog.models[model.catalog_key!].note}</span>}
                  <span className="spacer" />
                  <button className="ghost" disabled={request.models.length === 1}
                    onClick={() => update({ models: request.models.filter((_, i) => i !== index) })}>Remove</button>
                </div>
              </div>
            );
          })}
        </Card>
      )}

      {step === 2 && (
        <Card title="3. Roles and routing policy">
          <p className="faint" style={{ marginTop: 0 }}>
            Open WebUI shows <span className="mono">{request.policy.auto_model ?? "vllm-sr/auto"}</span>: Semantic Router
            chooses a route from the request — the Vela domain classifier, semantic similarity to the examples
            (multilingual), a complexity signal and keywords — and sends it to the first ready model with that role,
            then the fallback roles. The highest priority that matches wins.
          </p>
          <div className="grid two">
            <Field label="Default role (everything no route takes)">
              <select value={request.policy.default_role ?? "general"}
                onChange={(e) => update({ policy: { ...request.policy, default_role: e.target.value as StackRole } })}>
                {ROLES.map((r) => <option key={r} value={r}>{catalog.roles[r].label}</option>)}
              </select>
            </Field>
            <Field label="Name of the automatic model">
              <input value={request.policy.auto_model ?? "vllm-sr/auto"}
                onChange={(e) => update({ policy: { ...request.policy, auto_model: e.target.value } })} />
            </Field>
          </div>
          {request.policy.routes.map((route, index) => (
            <details key={route.name} className="card" style={{ marginBottom: "0.6rem" }} open={index === 0}>
              <summary>
                <strong>{route.name}</strong> → {catalog.roles[route.role].label} · priority {route.priority}
                {route.enabled === false ? " · off" : ""}
                {recipe && <span className="faint"> · now: {recipe.routes.find((r) => r.route === route.name)?.models.join(" → ") || "(no ready model)"}</span>}
              </summary>
              <div className="grid two" style={{ marginTop: "0.5rem" }}>
                <label className="check"><input type="checkbox" checked={route.enabled !== false}
                  onChange={(e) => setRoute(index, { enabled: e.target.checked })} /><span>Route enabled</span></label>
                <Field label="Role"><select value={route.role} onChange={(e) => setRoute(index, { role: e.target.value as StackRole })}>
                  {ROLES.map((r) => <option key={r} value={r}>{catalog.roles[r].label}</option>)}</select></Field>
                <Field label="Priority (1-1000)"><input type="number" value={route.priority}
                  onChange={(e) => setRoute(index, { priority: Number(e.target.value) })} /></Field>
                <Field label="Example similarity threshold (0-1)"><input type="number" step="0.01" value={route.example_threshold ?? 0.6}
                  onChange={(e) => setRoute(index, { example_threshold: Number(e.target.value) })} /></Field>
                <Field label="Example requests (one per line; Norwegian and English)">
                  <textarea rows={6} value={(route.examples ?? []).join("\n")} onChange={(e) => setRoute(index, { examples: lines(e.target.value) })} />
                </Field>
                <Field label="Keywords (one per line; names a classifier cannot know)">
                  <textarea rows={6} value={(route.keywords ?? []).join("\n")} onChange={(e) => setRoute(index, { keywords: lines(e.target.value) })} />
                </Field>
              </div>
              <div className="row" style={{ gap: "0.3rem 0.9rem", flexWrap: "wrap" }}>
                <span className="faint">Domains:</span>
                {catalog.domains.map((domain) => (
                  <label key={domain} className="check"><input type="checkbox" checked={(route.domains ?? []).includes(domain)}
                    onChange={(e) => setRoute(index, { domains: e.target.checked ? [...(route.domains ?? []), domain] : (route.domains ?? []).filter((d) => d !== domain) })} />
                    <span>{domain}</span></label>
                ))}
              </div>
              <div className="row" style={{ gap: "0.3rem 0.9rem", flexWrap: "wrap", marginTop: "0.4rem" }}>
                <span className="faint">Fallback roles, in order:</span>
                {ROLES.filter((r) => r !== route.role).map((role) => (
                  <label key={role} className="check"><input type="checkbox" checked={(route.fallback_roles ?? []).includes(role)}
                    onChange={(e) => setRoute(index, { fallback_roles: e.target.checked ? [...(route.fallback_roles ?? []), role] : (route.fallback_roles ?? []).filter((r) => r !== role) })} />
                    <span>{catalog.roles[role].label}</span></label>
                ))}
              </div>
            </details>
          ))}
          <p className="faint">The same policy is written to <span className="mono">routing-policy.yaml</span> on the server;
            change it there later and run <span className="mono">llmstack apply</span>, or test a question with
            <span className="mono"> llmstack route "…"</span>.</p>
        </Card>
      )}

      {step === 3 && (
        <Card title="4. Optional components">
          {Object.entries(catalog.components).map(([key, label]) => (
            <label key={key} className="check" style={{ display: "block" }}>
              <input type="checkbox" checked={request.components.includes(key)}
                onChange={(e) => update({ components: e.target.checked ? [...request.components, key] : request.components.filter((c) => c !== key) })} />
              <span>{label}</span>
            </label>
          ))}
          <label className="check" style={{ display: "block", marginTop: "0.6rem" }}>
            <input type="checkbox" checked={request.admin_ports} onChange={(e) => update({ admin_ports: e.target.checked })} />
            <span>Publish admin ports on 127.0.0.1 (router API 8080, Prometheus 9090, Grafana 3001), for an SSH tunnel. You can change this later in .env on the server</span>
          </label>
          <Field label="Open WebUI port on the host (the only service published by default)">
            <input type="number" value={request.webui_port} onChange={(e) => update({ webui_port: Number(e.target.value) })} />
          </Field>
          <p className="faint">Prompts are not logged by default: vLLM runs without request logging and Envoy logs only
            method, path, status, chosen model and timing.</p>
        </Card>
      )}

      {step === 4 && (
        <Card title="5. Review">
          {problems.map((problem) => <Banner key={problem}>{problem}</Banner>)}
          {recipe && (
            <>
              <p className="faint">{recipe.plan.summary}</p>
              <table className="table">
                <thead><tr><th>Model</th><th>Roles</th><th>Starts</th><th>GPUs</th><th>Budget</th><th>Weights</th><th>KV cache</th><th>Full sequences</th><th>Licence</th></tr></thead>
                <tbody>
                  {recipe.models.map((m) => (
                    <tr key={m.alias}>
                      <td><span className="mono">{m.alias}</span><div className="faint">{m.repo_id ?? m.local_path}</div></td>
                      <td>{m.roles.join(", ")}</td><td>{m.autostart ? "auto" : "on demand"}</td><td>{m.gpus.join(",")}</td>
                      <td>{m.gpu_memory_gib} GiB ({(m.fraction * 100).toFixed(1)}%)</td>
                      <td>{m.estimate.weights_gib ?? "?"} GiB</td><td>{m.estimate.kv_gib ?? "?"} GiB</td>
                      <td>{m.estimate.full_sequences ?? "?"} × {m.max_model_len}</td><td>{m.facts.licence ?? "?"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              {recipe.plan.per_gpu.map((gpu) => (
                <div key={gpu.index} style={{ margin: "0.5rem 0" }}>
                  <div className="faint">GPU {gpu.index}: {gpu.autostart_gib} of {gpu.memory_gib} GiB reserved at start
                    ({Math.round(gpu.autostart_fraction * 100)}%) by {gpu.autostart.join(", ") || "nothing"}; configured: {gpu.configured.join(", ")}</div>
                  <div className="progress"><span style={{ width: `${Math.min(100, gpu.autostart_fraction * 100)}%` }} /></div>
                </div>
              ))}
              <p className="faint">Estimates from published model facts: weights + runtime overhead + KV cache. The real
                numbers are in each model's log on the GPU server.</p>
              {recipe.warnings.map((w) => <Banner key={w} kind="warn">{w}</Banner>)}
              <h3>Images (pinned by digest)</h3>
              <table className="table">
                <thead><tr><th>Component</th><th>Image</th><th>Licence</th></tr></thead>
                <tbody>
                  <tr><td>vLLM (built here)</td><td className="mono">vllm/vllm-openai:{catalog.aiml.version} + llmstack-serve</td><td>Apache-2.0</td></tr>
                  {recipe.images.map((i) => (
                    <tr key={i.id}><td>{i.label}</td><td className="mono">{i.image}:{i.tag}@{i.digest.slice(0, 19)}…</td><td>{i.licence}</td></tr>
                  ))}
                </tbody>
              </table>
              <p className="faint">To carry over: models {recipe.download_gb.models} GB, router models {recipe.download_gb.router_models} GB,
                images about {recipe.download_gb.images} GB compressed plus the vLLM image (about 9 GB).</p>
              <div className="row" style={{ gap: "0.5rem" }}>
                <button className="ghost" onClick={() => setShowConfig(!showConfig)}>{showConfig ? "Hide" : "Show"} router configuration</button>
                <button className="ghost" onClick={preview}>Preview Containerfile</button>
              </div>
              {showConfig && resolved?.router_config && <CodeBlock code={resolved.router_config} />}
              {containerfile && <CodeBlock code={containerfile} />}
            </>
          )}
        </Card>
      )}

      {step === 5 && (
        <Card title="6. Build and export">
          {problems.map((problem) => <Banner key={problem}>{problem}</Banner>)}
          <p className="faint" style={{ marginTop: 0 }}>
            Builds <span className="mono">{repository}:{tag}</span> on the verified vLLM image. When it is ready, the build
            page prepares the <strong>Stack kit</strong> by itself: the image in parts under 1 GB, the router, Envoy and Open
            WebUI images, the models and the router's classifier models, the stack's files and <span className="mono">setup.sh</span>.
          </p>
          <Field label="Version"><input value={tag} onChange={(e) => setTag(e.target.value)} /></Field>
          <button className="primary" disabled={busy || !resolved?.ok || !/^\d+\.\d+\.\d+$/.test(tag)} onClick={build}>
            {busy ? "Starting…" : "Build"}
          </button>
        </Card>
      )}

      <div className="row" style={{ marginTop: "1rem" }}>
        <button disabled={step === 0} onClick={() => setStep(step - 1)}>Back</button>
        <span className="spacer" />
        {problems.length > 0 && step < 4 && <span className="faint" style={{ marginRight: "0.6rem" }}>{problems[0].slice(0, 140)}</span>}
        {step < STEPS.length - 1 && <button className="primary" onClick={() => setStep(step + 1)}>Next</button>}
      </div>
    </div>
  );
}
