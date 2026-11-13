import { ReactNode, useState } from "react";
import { useNavigate } from "react-router-dom";
import { api } from "../api";
import { Field } from "./ui";

/** Name, repository, tag and description of the image a wizard builds, with what follows from them. */
export function useImageNames(initial: { name?: string; repository?: string; description?: string } = {}) {
  const [name, setName] = useState(initial.name ?? "");
  const [repository, setRepository] = useState(initial.repository ?? "");
  const [tag, setTag] = useState("1.0.0");
  const [description, setDescription] = useState(initial.description ?? "");
  const base = repository || name;
  return {
    name, setName, repository, setRepository, tag, setTag, description, setDescription,
    imageRef: `${base}:${tag}`,
    archive: `${base.replace(/^localhost\//, "").replace(/\//g, "-")}-${tag}.tar`,
    validImage: /^[a-z0-9][a-z0-9-]*$/.test(name)
      && /^[a-z0-9]+(?:[._-][a-z0-9]+)*(?:\/[a-z0-9]+(?:[._-][a-z0-9]+)*){0,3}$/.test(repository)
      && /^\d+\.\d+\.\d+$/.test(tag),
  };
}

export type ImageNames = ReturnType<typeof useImageNames>;

/** Error, busy and Containerfile state, the preview call and the create-project-then-build step of every wizard. */
export function useBuildFlow() {
  const navigate = useNavigate();
  const [containerfile, setContainerfile] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function previewSpec(body: { name: string; description: string; template: string; spec: unknown }) {
    setError(null);
    try {
      setContainerfile((await api.preview(body)).containerfile);
    } catch (exc) {
      setError((exc as Error).message);
    }
  }

  /** Creates the project, starts its build and opens the build page; `before` runs first (e.g. model downloads). */
  async function startBuild(project: Record<string, unknown>, version: string, before?: () => Promise<void>) {
    setBusy(true);
    setError(null);
    try {
      await before?.();
      const created = await api.createProject({ ...project, mode: "gui" });
      const build = await api.startBuild(created.id, version);
      navigate(`/builds/${build.id}`);
    } catch (exc) {
      setError((exc as Error).message);
      setBusy(false);
    }
  }

  return { containerfile, setContainerfile, error, setError, busy, previewSpec, startBuild };
}

export const INVALID_IMAGE = "Use a lowercase name, a valid repository path and a version tag such as 1.0.0.";

/** Title row of a category wizard: its own heading on the left, the way back on the right. */
export function WizardHeader({ onLeave, children }: { onLeave: () => void; children: ReactNode }) {
  return (
    <div className="row" style={{ marginBottom: "1rem" }}>
      <div>{children}</div>
      <span className="spacer" />
      <button onClick={onLeave}>Back to general images</button>
    </div>
  );
}

/** The name, tag, repository and description inputs. onEdit is told when the user changes name or repository. */
export function NameFields({ names, tagLabel = "Tag (version)", onEdit }: {
  names: ImageNames; tagLabel?: string; onEdit?: () => void;
}) {
  const edited = (set: (value: string) => void) => (event: { target: { value: string } }) => {
    onEdit?.();
    set(event.target.value);
  };
  return (
    <>
      <div className="grid two">
        <Field label="Image name (project)"><input value={names.name} onChange={edited(names.setName)} /></Field>
        <Field label={tagLabel}><input value={names.tag} onChange={(event) => names.setTag(event.target.value)} /></Field>
      </div>
      <Field label="Repository" hint="localhost/… keeps the name Podman shows after podman load.">
        <input value={names.repository} onChange={edited(names.setRepository)} />
      </Field>
      <Field label="Description">
        <input value={names.description} onChange={(event) => names.setDescription(event.target.value)} />
      </Field>
    </>
  );
}

/** Name step of the general and training wizards; `example` is the placeholder image name. */
export function DraftNameFields({ draft, update, example }: {
  draft: { name: string; repository: string; imageVersion: string; description: string };
  update: (patch: { name?: string; repository?: string; imageVersion?: string; description?: string }) => void;
  example: string;
}) {
  return (
    <>
      <Field label="Image name" hint="Lowercase letters, digits and dashes.">
        <input value={draft.name} onChange={(event) => update({ name: event.target.value })} placeholder={example} />
      </Field>
      <Field label="Repository" hint="Defaults to the configured namespace plus the image name.">
        <input value={draft.repository} onChange={(event) => update({ repository: event.target.value })}
               placeholder={`layersmith/${example}`} />
      </Field>
      <Field label="Version" hint="Versions are immutable: a version is built once.">
        <input value={draft.imageVersion} onChange={(event) => update({ imageVersion: event.target.value })} />
      </Field>
      <Field label="Description">
        <input value={draft.description} onChange={(event) => update({ description: event.target.value })} />
      </Field>
    </>
  );
}

/** Enterprise Linux base choice shared by the OpenShift and opencode wizards. */
export function ElBaseFields<R extends { base: string; base_reference?: string; base_el?: string }>({
  bases, defaultBase, request, update, hint,
}: {
  bases: Record<string, { source: string }>; defaultBase: string; request: R;
  update: (patch: Partial<R>) => void; hint: string;
}) {
  return (
    <>
      <Field label="Base image" hint={hint}>
        <select value={request.base} onChange={(event) => update({ base: event.target.value } as Partial<R>)}>
          {Object.keys(bases).map((key) => (
            <option key={key} value={key}>{key}{key === defaultBase ? " (default)" : ""}</option>
          ))}
          <option value="custom">Custom EL-compatible base (e.g. an internal mirror)</option>
        </select>
      </Field>
      {request.base === "custom" ? (
        <div className="grid two">
          <Field label="Base reference" hint="With a tag or digest.">
            <input value={request.base_reference ?? ""} placeholder="registry.example.com/almalinux:10"
              onChange={(event) => update({ base_reference: event.target.value } as Partial<R>)} />
          </Field>
          <Field label="Enterprise Linux major">
            <select value={request.base_el ?? ""} onChange={(event) => update({ base_el: event.target.value } as Partial<R>)}>
              <option value="">choose</option><option value="10">10</option><option value="9">9</option>
            </select>
          </Field>
        </div>
      ) : (
        <p className="faint mono" style={{ marginTop: 0 }}>{bases[request.base]?.source} · linux/amd64</p>
      )}
    </>
  );
}

/** Containerfile preview and the build button at the end of every wizard. */
export function BuildActions({ containerfile, ready, canBuild, busy, label, onPreview, onBuild }: {
  containerfile: string; ready: boolean; canBuild: boolean; busy: boolean; label: string;
  onPreview: () => void; onBuild: () => void;
}) {
  return (
    <>
      {containerfile ? <pre className="code">{containerfile}</pre> : <p className="dim">Preview the generated Containerfile before building.</p>}
      <div className="row" style={{ marginTop: "1rem" }}>
        <button onClick={onPreview} disabled={!ready}>Preview Containerfile</button>
        <span className="spacer" />
        <button className="primary" onClick={onBuild} disabled={busy || !ready || !canBuild}>
          {busy ? "Creating build…" : label}
        </button>
      </div>
    </>
  );
}
