/** Thin client for the LayerSmith HTTP API. */

export type BuildStatus =
  | "queued" | "preparing" | "pulling" | "building" | "testing" | "exporting"
  | "ready" | "failed" | "cancelled";

export const ACTIVE: BuildStatus[] = ["queued", "preparing", "pulling", "building", "testing", "exporting"];

export interface Build {
  id: string;
  number: number;
  project_id: string;
  project_name?: string | null;
  project_deleted?: boolean;
  version: string;
  status: BuildStatus;
  reason: string;
  error?: string | null;
  mode: string;
  architecture: string;
  base_image?: string | null;
  base_digest?: string | null;
  packages: string[];
  image_ref?: string | null;
  image_id?: string | null;
  image_digest?: string | null;
  image_size?: number | null;
  export_size?: number | null;
  export_sha256?: string | null;
  has_export: boolean;
  has_airgap: boolean;
  /** File names of the export and the air-gap bundle, for wget -O. */
  export_name?: string | null;
  airgap_name?: string | null;
  airgap_size?: number | null;
  airgap_sha256?: string | null;
  started_at?: string | null;
  finished_at?: string | null;
  created_at: string;
  duration_seconds?: number | null;
  containerfile?: string;
  log?: string;
  manifest?: Record<string, unknown>;
  training_profile?: string | null;
  training?: TrainingDetail | null;
  gpu_benchmark?: GpuBenchmarkDetail | null;
  aiml_template?: string | null;
  aiml?: AimlDetail | null;
  airgap_validation?: AirgapReport | null;
  openshift_ocp?: string | null;
  openshift?: OpenShiftDetail | null;
  opencode_version?: string | null;
  opencode?: OpencodeDetail | null;
}

/** Split download of an image archive: parts are byte ranges of the export. */
export interface SplitFile {
  name: string;
  kind: "part" | "script" | "checksum";
  size: number;
  sha256?: string;
}

/** One downloadable file of a build (GET /api/builds/{id}/files). */
export interface BuildFile extends Omit<DownloadFile, "kind"> {
  group: string;
  kind: "part" | "script" | "checksum" | "file";
}

export interface SplitStatus {
  state: "none" | "running" | "ready" | "failed";
  available: boolean;
  archive?: string | null;
  archive_size: number;
  archive_sha256?: string | null;
  part_size: number;
  planned_parts: number;
  progress?: { done: number; total: number } | null;
  error?: string | null;
  files: SplitFile[];
  script: string;
  /** "openshift-admin" or "opencode" when assemble-image.sh --install can set up the host. */
  host_install?: string | null;
  created_at?: string;
}

/* ------------------------------------------------------------ LLM models */

export interface LlmModel {
  id: string;
  name: string;
  repo_id: string;
  revision?: string | null;
  requested_revision: string;
  catalog_key?: string | null;
  status: "queued" | "downloading" | "verifying" | "ready" | "failed";
  error?: string | null;
  license?: string | null;
  total_bytes: number;
  done_bytes: number;
  file_count: number;
  part_count: number;
  created_at: string;
  finished_at?: string | null;
}

export interface CatalogModel {
  key: string;
  repo_id: string;
  purpose: string;
  params: string;
  precision: string;
  size_gb: number;
  gpus: number;
  license: string;
  why: string;
  local: LlmModel | null;
}

export interface ModelCatalog {
  purposes: Record<string, string>;
  models: CatalogModel[];
  gpu: string;
  model_dir: string;
  free_bytes: number | null;
}

export interface DownloadFile {
  name: string;
  kind: "part" | "script" | "checksum" | "archive";
  size?: number;
  sha256?: string;
  url: string;
}

export interface GpuKit {
  build_id: string;
  image: string;
  image_split: SplitStatus["state"];
  image_split_progress?: { done: number; total: number } | null;
  models: string[];
  problems: string[];
  files: DownloadFile[];
  query: string;
  total_bytes: number;
  gpu_host_needs_bytes: number;
  ready: boolean;
  suggested: string[];
  pending: { key: string; name: string; status: string }[];
}

/* ------------------------------------------------- LLM training profiles */

export interface TrainingRequest {
  profile?: string;
  target?: string;
  stack?: string;
  addons?: string[];
  intent?: Record<string, string>;
  extra_python?: string[];
}

export interface TrainingTool {
  id: string;
  name: string;
  package: string;
  what: string;
  used_for: string;
  when: string;
  pulls_in: string;
  limitations: string;
  docs: string;
  version?: string | null;
  required: boolean;
  why: string;
  addon?: string | null;
}

export interface TrainingRecipe {
  profile: string;
  profile_name: string;
  profile_version: string;
  target: string;
  target_name: string;
  gpu: boolean;
  architecture: string;
  stack: string;
  stack_name: string;
  stack_summary: string;
  addons: string[];
  intent: Record<string, string>;
  base: { image: string; tag: string; digest: string; reference: string; display: string; reason: string };
  python: string;
  torch: string | null;
  cuda: string | null;
  driver: string | null;
  gpu_support: string | null;
  host_requirements: string[];
  versions: Record<string, string>;
  lock_digest: string;
  compiled: string[];
  tools: TrainingTool[];
  system_packages: string[];
  system_why: string;
  extra_python: string[];
  ports: { port: number; name: string }[];
  notes: string[];
  reference?: {
    date: string; host: string; image_bytes: number; archive_bytes: number; build_seconds: number;
    checks: string[]; addons: string[]; exact: boolean; also?: string;
  } | null;
}

export interface TrainingProfile {
  id: string;
  name: string;
  recommended: boolean;
  summary: string;
  description: string;
  best_for: string[];
  targets: string[];
  stacks: string[];
  addons: string[];
  default_addons: string[];
  intent: Record<string, string>;
  fits: Record<string, string[]>;
}

export interface TrainingCatalog {
  category: { id: string; name: string; intro: string; before_build: string };
  concepts: { id: string; term: string; text: string }[];
  intents: Record<string, { label: string; hint: string; options: { id: string; label: string }[] }>;
  targets: Record<string, { name: string; architecture: string; gpu: boolean; summary: string; host_requirements: string[] }>;
  stacks: Record<string, { name: string; summary: string; target: string; python: string; torch: string | null;
    cuda: string | null; driver: string | null; gpu_support: string | null; versions: Record<string, string> }>;
  addons: Record<string, { name: string; tools: string[]; summary: string; stacks?: string[]; needs_devel_base?: boolean }>;
  tools: Record<string, Omit<TrainingTool, "id" | "version" | "required" | "why" | "addon">>;
  profiles: TrainingProfile[];
  directories: { path: string; host: string; mode: string; purpose: string }[];
}

export interface ExportContents {
  summary: string;
  included: string[];
  external: string[];
}

export interface GuideStep {
  title: string;
  text?: string;
  code?: string;
  docker?: string;
  podman?: string;
}

export interface GuideSection extends GuideStep {
  id: string;
  note?: string;
  link?: string;
  steps?: GuideStep[];
  table?: { path: string; host: string; mode: string; purpose: string }[];
}

export interface TrainingResolve {
  ok: boolean;
  error?: string;
  alternative?: TrainingRequest & { architecture?: string } | null;
  label?: string | null;
  recipe?: TrainingRecipe;
  recommendation?: { profile: string; reason: string };
  export_contents?: ExportContents;
  before_build?: string;
}

export type CheckStatus = "passed" | "failed" | "not_run";

export interface CheckRow {
  id: "image" | "deps" | "cpu" | "gpu" | "offline";
  status: CheckStatus;
  label: string;
  meaning: string;
  summary: string;
  steps?: { name: string; status: string; detail: string; seconds?: number }[];
  info?: Record<string, unknown>;
  finished?: string | null;
  command?: { docker: string; podman: string } | null;
  applies_to: string;
}

export interface TrainingDetail {
  recipe: TrainingRecipe;
  customized: boolean;
  checks: CheckRow[];
  getting_started: { image: string; sections: GuideSection[] };
  export_contents: ExportContents;
  before_build: string;
}

export type ScanState = "queued" | "exporting" | "scanning" | "completed" | "failed";
export type Severity = "critical" | "high" | "medium" | "low" | "unknown";

export const SEVERITIES: Severity[] = ["critical", "high", "medium", "low", "unknown"];
export const SCAN_ACTIVE: ScanState[] = ["queued", "exporting", "scanning"];

export interface Scan {
  id: string;
  build_id: string;
  image_digest?: string | null;
  state: ScanState;
  reason: string;
  error?: string | null;
  kinds: string[];
  scanner: string;
  scanner_version: string;
  database: { version?: string | null; updated_at?: string | null; offline: boolean };
  /** Whether the scan reused the stored export or made a temporary one. */
  archive_source?: string | null;
  /** Set when the scanner named an image identity LayerSmith did not expect. */
  identity_note?: string | null;
  counts: Record<string, Record<string, number>>;
  severity: Record<Severity, number>;
  total: number;
  sbom?: { format: string; components: number | null; sha256: string | null } | null;
  started_at?: string | null;
  finished_at?: string | null;
  duration_seconds?: number | null;
  created_at?: string | null;
  findings?: Finding[];
  /** How many findings matched, before the response was capped. */
  finding_total?: number;
  finding_limit?: number;
}

export interface Finding {
  id: string;
  kind: "vulnerability" | "secret" | "misconfiguration";
  severity: Severity;
  identifier: string;
  title: string;
  target: string;
  package_name?: string | null;
  installed_version?: string | null;
  fixed_version?: string | null;
  url?: string | null;
  /** A description of a secret match. Never the secret itself. */
  masked_match?: string | null;
}

export interface Project {
  id: string;
  name: string;
  description: string;
  repository: string;
  template: string;
  mode: "gui" | "advanced";
  spec: Spec;
  containerfile: string;
  next_version: string;
  base_image?: string | null;
  base_digest?: string | null;
  base_update_available: boolean;
  base_checked_at?: string | null;
  build_count?: number;
  /** Newest build, and the newest ready build (the image in use) with its newest scan: list only. */
  latest_build?: BuildBrief | null;
  image?: BuildBrief | null;
  scan?: ScanBrief | null;
  created_at?: string;
  updated_at?: string;
  builds?: Build[];
  packages?: string[];
  warnings?: string[];
  training?: TrainingRecipe | null;
}

export interface Spec {
  base?: { distribution?: string; version?: string; source?: string; family?: string };
  architecture?: string;
  presets?: string[];
  packages?: string[];
  extra_packages?: string[];
  files?: { sha256: string; destination: string; mode?: string; filename?: string }[];
  scripts?: Record<string, string>;
  env?: { name: string; value: string }[];
  tests?: string[];
  enable_epel?: boolean;
  workdir?: string;
  tag_latest?: boolean;
  training?: TrainingRequest;
  gpu_benchmark?: GpuBenchmarkRequest;
}

export type GpuBenchmarkMirrorKey = "apt_main" | "apt_security" | "pypi_index" | "torch_index" | "python_mirror"
  | "nccl_tests_repository" | "nvbandwidth_repository";

export interface GpuBenchmarkRequest {
  cuda_version: string;
  python_version: string;
  tools: string[];
  mirrors?: Partial<Record<GpuBenchmarkMirrorKey, string>>;
  /** LLM catalogue keys to bring along in the GPU kit; not part of the image. */
  models?: string[];
}

export interface GpuBenchmarkRecipe extends GpuBenchmarkRequest {
  base: string;
  python_full_version: string;
  torch: string;
  vllm?: string | null;
  transformers?: string | null;
  tokenizers?: string | null;
  textual: string;
  nccl_tests: string;
  nvbandwidth: string;
  driver_minimum: string;
  gpu_architectures: number[];
  estimated_size_gb: number;
  mirrors: Record<string, string>;
}

export interface GpuBenchmarkStorage {
  estimated_image_gb: number;
  required_free_gb: number;
  free_gb: number | null;
  path: string;
  enough: boolean | null;
}

export interface GpuBenchmarkCatalog {
  category: { id: string; name: string; intro: string; template: string; description: string };
  cuda_variants: Record<string, { base: string; torch: string; vllm?: string | null; driver_minimum: string; label: string }>;
  python_versions: Record<string, string>;
  tool_groups: Record<string, string>;
  core_components: Record<string, string>;
  compatibility: { cuda_version: string; base: string; driver_minimum: string; torch: string; vllm: string | null;
    label: string; gpu_architectures: string[] }[];
  pins: Record<string, string>;
  storage: GpuBenchmarkStorage;
  defaults: GpuBenchmarkRequest & { name: string; repository: string; tag: string };
}

export interface GpuBenchmarkGettingStarted {
  title: string;
  summary: string;
  image: string;
  archive: string;
  cuda: string;
  python: string;
  tools: string[];
  driver_minimum: string;
  check_host: string;
  load: string;
  verify: string;
  podman: string;
  batch_example: string;
  commands: string[];
  notes: string[];
}

export interface GpuBenchmarkDetail {
  recipe: GpuBenchmarkRecipe;
  getting_started: GpuBenchmarkGettingStarted;
  readme: string;
  export: { archive: string; format: string; built_with: string; size: number | null; sha256: string | null;
    available: boolean; status: string };
}

export interface GpuBenchmarkResolve {
  ok: boolean;
  error?: string;
  recipe?: GpuBenchmarkRecipe;
  getting_started?: GpuBenchmarkGettingStarted;
  storage?: GpuBenchmarkStorage;
}

export interface Catalog {
  distributions: { name: string; family: string; el: boolean; versions: string[]; sources: Record<string, string> }[];
  families: Record<string, string>;
  architectures: string[];
  templates: { name: string; description: string; spec: Spec }[];
  presets: { name: string; description: string; packages: string[]; tools?: string[] }[];
  categories: { name: string; packages: string[] }[];
  tools: Record<string, { install_path: string; default_version: string }>;
}

export interface Settings {
  app_name: string;
  version: string;
  revision: string;
  tagline: string;
  source_url: string;
  license: string;
  default_architecture: string;
  default_namespace: string;
  build_backend: {
    name: string;
    selection: string;
    available: boolean;
    detail: string;
    archive_format: string;
    runtimes: { name: string; available: boolean; detail: string }[];
  };
  scanner: {
    name: string;
    selection: string;
    available: boolean;
    detail: string;
    version: string;
    supported_kinds: string[];
    supports_sbom: boolean;
    scan_after_build: boolean;
    /** The server is still checking the scanner in the background; ask again shortly. */
    checking?: boolean;
    database: { version: string | null; updated_at: string | null; offline: boolean; detail: string };
    scanners: { name: string; available: boolean; detail: string }[];
  };
  paths: {
    field: string;
    label: string;
    path: string;
    variable: string;
    editable: boolean;
    source: "default" | "environment" | "setting";
    note: string;
  }[];
  storage: { total: number; used: number; free: number };
}

export interface BuildProgress { stage: string; step: number | null; steps: number | null; last_line: string | null }

export interface SecurityImage {
  project_id: string; name: string; build_id: string; version: string; scan_id: string; finished_at: string | null;
  critical: number; high: number; medium: number; low: number; unknown: number;
  fixable_critical: number; fixable_high: number;
  /** The previous release's critical + high, when it was scanned too. */
  previous: { version: string; severe: number } | null;
}

export interface ActivityEvent {
  kind: "build" | "release" | "failed" | "security" | "update";
  at: string; title: string; status: string; link: string; build_id?: string;
  number?: number; image_size?: number | null; reason?: string; error?: string | null;
  duration_seconds?: number | null; critical?: number; high?: number; base_image?: string | null;
}

export interface StorageThresholds { warn: number; high: number; critical: number }

export interface StorageCategory {
  id: "archives" | "airgap" | "models" | "cache"; label: string;
  /** null: too large to count on every refresh. */
  bytes: number | null; path: string; on_volume: boolean; link: string | null;
}

export interface StorageSummary {
  disk: { path: string; total: number; used: number; free: number } | null;
  categories: StorageCategory[];
  /** Used on the volume by anything else; null when a category could not be measured. */
  other: number | null;
  percent: number | null;
  thresholds: StorageThresholds;
  level: "ok" | "warn" | "high" | "critical" | null;
}

export interface Stats {
  projects: number;
  builds: number;
  images: number;
  storage_bytes: number;
  airgap_bytes: number;
  by_status: Partial<Record<BuildStatus, number>>;
  queued: number;
  running: number;
  active: (Build & { progress?: BuildProgress })[];
  failed: Build[];
  recent: Build[];
  /** The newest ready build of each image: what is in use. */
  releases: Build[];
  security: {
    scanned: number; unscanned: number; in_use?: number; critical: number; high: number;
    fixable?: { critical: number; high: number }; last_scan_at?: string | null;
    images: SecurityImage[];
    awaiting?: { project_id: string; name: string; build_id: string; version: string; state: string }[];
    clean?: { project_id: string; name: string; build_id: string; version: string; finished_at: string | null;
      critical: number; high: number; medium: number; low: number; unknown: number }[];
  };
  updates: { available: { project_id: string; name: string; base_image: string | null; checked_at: string | null }[];
    checked_at: string | null; checked: number };
  models: { count: number; bytes: number };
  disk: { path: string; total: number; used: number; free: number } | null;
  storage?: StorageSummary;
  activity?: ActivityEvent[];
}

/** A build in short, as the project list shows it. */
export interface BuildBrief {
  id: string; number: number; version: string; status: BuildStatus; architecture: string;
  image_size?: number | null; image_digest?: string | null; base_digest?: string | null;
  finished_at?: string | null; created_at: string;
}

export interface ScanBrief {
  id: string; state: ScanState; total: number; severity: Record<Severity, number>; sbom: boolean;
  finished_at?: string | null;
}

export interface UpdateResult {
  project_id: string; name: string; base_image: string; built_digest: string | null;
  upstream_digest: string | null; update_available: boolean;
  status: "update" | "current" | "pinned" | "error" | "unknown"; detail: string;
}

export class ApiError extends Error {}

// ------------------------------------------------------------ AI / ML / GPU

export interface AimlVersion {
  image: string;
  tag: string;
  digest: string;
  reference: string;
  cuda: string | null;
  framework_version: string | null;
  python: string | null;
  os: string | null;
  torch?: string;
  components: Record<string, string>;
  compressed_gb: number | null;
  min_capability?: string;
  max_native_capability?: string;
  sources: string[];
  included: Record<string, string>;
  package_count: number;
}

export interface AimlTemplate {
  name: string;
  template_version: number;
  purpose: string;
  description: string;
  framework: string;
  python: boolean;
  status: "supported" | "limited";
  default_version: string | null;
  versions: Record<string, AimlVersion>;
}

export interface AimlTool {
  id: string;
  pip: string;
  label: string;
  group: string;
  frameworks?: string[];
  note?: string;
}

export interface AimlTest { label: string; where: string; what: string }

export interface AimlCatalog {
  category: { id: string; name: string; intro: string };
  templates: Record<string, AimlTemplate>;
  tools: AimlTool[];
  gpus: Record<string, { name: string; architecture: string; capability: string; memory_gb: number }>;
  target: Record<string, string | string[]>;
  verified: string;
  tests: Record<string, AimlTest>;
  sources: Record<string, string>;
  slurm_defaults: SlurmParams;
}

export interface AimlRequest {
  template: string;
  version?: string;
  mode: "import" | "custom";
  tools: string[];
  pip: string[];
  base?: string;
  family?: string;
  pip_index_url?: string;
}

export interface AimlRecipe {
  template: string;
  template_name: string;
  template_version: number;
  stack?: StackRecipe | null;
  framework: string;
  version: string;
  mode: "import" | "custom";
  base: { reference: string; display: string; digest: string | null; verified: boolean; image: string; tag: string | null };
  cuda: string | null;
  framework_version: string | null;
  python: string | null;
  os: string | null;
  components: Record<string, string>;
  tools: (AimlTool & { status: "included" | "install"; version: string | null })[];
  pip: string[];
  install: string[];
  included_packages_known: boolean;
  included: Record<string, string>;
  warnings: string[];
  estimated_size_gb: number | null;
  verified: string | null;
}

export interface CompatRow {
  id: string;
  label: string;
  status: "pass" | "warn" | "fail" | "unknown";
  detail: string;
  evidence: "documented" | "image" | "hardware";
  source?: string | null;
}

export interface AimlResolve {
  ok: boolean;
  error?: string;
  recipe?: AimlRecipe;
  compatibility?: CompatRow[];
  names?: { name: string; repository: string; tag: string };
  storage?: GpuBenchmarkCatalog["storage"] | null;
}

export interface AimlTestRow extends AimlTest {
  id: "basic" | "gpu" | "slurm";
  status: "passed" | "failed" | "not_run";
  summary: string;
  steps: { name: string; status: string; detail: string; seconds?: number | null }[];
  info: Record<string, unknown>;
  nodes?: { host: string; status: string }[] | null;
  exit_code?: number | null;
}

export interface AimlExport {
  format?: string;
  archive: string;
  size?: number | null;
  sha256?: string | null;
  status?: string;
  error?: string;
  available: boolean;
}

export interface SlurmParams {
  job_name: string;
  partition: string;
  account: string;
  nodes: number;
  gpus_per_node: number;
  gpu_type: string;
  cpus_per_task: number;
  mem: string;
  time: string;
  command: string;
  mounts: { source: string; target: string; mode: "ro" | "rw" }[];
  workdir: string;
  output: string;
  error: string;
  network: "none" | "host";
  shm_size: string;
  selinux: "container_use_devices" | "label_disable";
  kind: "job" | "test";
}

export interface AimlDetail {
  error?: string;
  recipe: AimlRecipe;
  metadata: {
    base: string; base_digest: string | null; base_verified: boolean; cuda: string | null; framework: string;
    torch?: string | null; torch_cuda?: string | null; tensorflow?: string | null; python?: string | null;
    os?: string | null; cudnn?: string | null; nccl?: string | null; compiled_archs?: string[] | null;
    image_size?: number | null; image_digest?: string | null; package_count: number; requested: string[];
    status: string;
  };
  compatibility: CompatRow[];
  tests: AimlTestRow[];
  exports: Record<string, AimlExport>;
  offline: { verify: string; load: string; list: string; run: { podman: string; note: string }; gpu_test: string };
  slurm_defaults: SlurmParams;
  target: Record<string, string | string[]>;
  stack_test?: { status: string; steps: { name: string; status: string; detail: string }[] } | null;
}

export interface OpenShiftTool {
  label: string;
  purpose: string;
  group: string;
  required?: boolean;
  follows_ocp?: boolean;
  verify: string;
  default_version?: string;
  versions: string[];
}

export interface OpenShiftCatalog {
  profile: { id: string; name: string; version: number; category: string; description: string };
  category: { id: string; name: string; intro: string };
  bases: Record<string, { distribution: string; version: string; el: string; source: string }>;
  default_base: string;
  ocp_releases: Record<string, { channel: string; kubernetes: string }>;
  default_ocp: string;
  tools: Record<string, OpenShiftTool>;
  package_groups: Record<string, { label: string; group: string; purpose: string; packages: string[] }>;
  optional: string[];
  helpers: { name: string; what: string }[];
  aliases: Record<string, string>;
  defaults: { timezone: string; locale: string; prod_pattern: string };
  tests: Record<string, { label: string; runs_as: string; what: string }>;
  verified: string;
}

export interface OpenShiftRequest {
  base: string;
  base_reference?: string;
  base_el?: string;
  ocp_version: string;
  versions: Record<string, string>;
  optional: string[];
  timezone: string;
  prod_pattern: string;
}

export interface OpenShiftRecipeTool {
  id: string;
  label: string;
  purpose: string;
  group: string;
  required: boolean;
  enabled: boolean;
  version: string;
  versions: string[];
  verify: string;
  follows_ocp: boolean;
  kind: "download" | "packages";
  packages?: string[];
}

export interface OpenShiftRecipe {
  profile: string;
  profile_name: string;
  profile_version: number;
  base: { key: string; display: string; reference: string; el: string; verified: boolean };
  ocp: { version: string; minor: string; channel: string; kubernetes: string };
  tools: OpenShiftRecipeTool[];
  optional: string[];
  packages: string[];
  timezone: string;
  locale: string;
  prod_pattern: string;
  helpers: { name: string; what: string }[];
  aliases: Record<string, string>;
  compatibility: { client: string; kubernetes: string; recommended_cluster: string; supported_clusters: string[]; note: string };
  warnings: string[];
  estimated_size_gb: number;
  verified: string;
}

export interface OpenShiftCommands {
  verify: string;
  load: string;
  tag: string;
  skopeo_import: string;
  inspect_archive: string;
  oci_export: string;
  distrobox_create: string;
  distrobox_create_own_network: string;
  distrobox_enter: string;
  distrobox_assemble: string;
  distrobox_remove: string;
  podman_run: string;
  install: string;
  assemble_install: string;
  install_personal: string;
  add_user: string;
  status: string;
  restart: string;
  enter: string;
  run_one: string;
  versions: string;
  image: string;
  alias: string;
}

export interface OpenShiftResolve {
  ok: boolean;
  error?: string;
  recipe?: OpenShiftRecipe;
  names?: { name: string; repository: string; tag: string; alias: string };
  commands?: OpenShiftCommands;
}

export interface OpenShiftTestRow {
  id: string;
  label: string;
  runs_as: string;
  what: string;
  status: "passed" | "failed" | "not_run";
  summary: string;
  steps: { name: string; status: string; detail?: string }[];
}

export interface OpenShiftInstalledTool {
  tool: string;
  binary: string;
  version: string;
  status: "ok" | "missing" | "mismatch" | "error";
  expected: string;
  path: string;
}

export interface OpencodeCatalog {
  profile: { id: string; name: string; version: number; category: string; description: string };
  bases: Record<string, { distribution: string; version: string; el: string; source: string }>;
  default_base: string;
  versions: string[];
  default_version: string;
  cpu_variants: Record<string, { label: string; asset: string }>;
  default_cpu: string;
  ripgrep: string;
  package_groups: Record<string, { label: string; purpose: string; packages: string[] }>;
  optional: string[];
  default_optional: string[];
  environment: Record<string, string>;
  host: { container: string; group: string; mounts: string };
  tests: Record<string, { label: string; runs_as: string; what: string }>;
  verified: string;
}

export interface OpencodeRequest {
  base: string;
  base_reference?: string;
  base_el?: string;
  opencode_version: string;
  cpu: string;
  optional: string[];
}

export interface OpencodeRecipe {
  profile: string;
  profile_name: string;
  profile_version: number;
  base: { key: string; display: string; reference: string; el: string; verified: boolean };
  opencode: { version: string; cpu: string; asset: string };
  tools: { id: string; label: string; version: string; enabled: boolean; kind: string; purpose: string; verify: string }[];
  optional: string[];
  packages: string[];
  environment: Record<string, string>;
  warnings: string[];
  estimated_size_gb: number;
  verified: string;
}

export interface OpencodeCommands {
  verify: string;
  install: string;
  install_users: string;
  update: string;
  assemble_install: string;
  extract_installer: string;
  load: string;
  add_user: string;
  config: string;
  status: string;
  restart: string;
  uninstall: string;
  use: string;
  shell: string;
  image: string;
}

export interface OpencodeResolve {
  ok: boolean;
  error?: string;
  recipe?: OpencodeRecipe;
  names?: { name: string; repository: string; tag: string };
  commands?: OpencodeCommands;
}

export interface OpencodeDetail {
  error?: string;
  recipe: OpencodeRecipe;
  tests: OpenShiftTestRow[];
  tools_installed: OpenShiftInstalledTool[];
  archive: string;
  archive_format: string;
  commands: OpencodeCommands;
  site_config: string;
  downloads: DownloadFile[];
}

export interface OpenShiftDetail {
  error?: string;
  recipe: OpenShiftRecipe;
  tests: OpenShiftTestRow[];
  tools_installed: OpenShiftInstalledTool[];
  archive: string;
  archive_format: string;
  commands: OpenShiftCommands;
  distrobox_ini: string;
  downloads: DownloadFile[];
}


// ---------------------------------------------------------------- air gap

export interface AirgapPolicy {
  strict: boolean;
  allow_internal: boolean;
  internal_cidrs: string[];
  client_cidrs: string[];
  dns_servers: string[];
  ntp_servers: string[];
  registry: string;
  registry_layout: "host-path" | "path";
  repositories: Record<string, string>;
  api_endpoints: string[];
  internal_domains: string[];
  publish_address: string;
  published_ports: number[];
  host_egress: "containers" | "host";
  internal_ca: string;
  validation: boolean;
  observe_seconds: number;
  pinned: string[];
}

export interface AirgapComponent {
  id: string;
  label: string;
  version: string;
  offline: "full" | "partial" | "none" | "n/a";
  source: string;
  env: Record<string, string>;
  flags: string[];
  config: Record<string, unknown>;
  disabled: string[];
  remaining: string[];
  notes: string[];
}

export interface AirgapView {
  policy: AirgapPolicy;
  environment: Record<string, string[]>;
  known_repositories: Record<string, { kind: string; upstreams: string[] }>;
  errors: string[];
  warnings: string[];
  allowed: { what: string; target: string; detail: string }[];
  components: AirgapComponent[];
  not_fully_offline: { id: string; label: string; offline: string; remaining: string[] }[];
  enforcement: { what: string; detail: string }[];
}

export type AirgapStatus = "pass" | "fail" | "warn" | "skipped" | "not_applicable";

export interface AirgapTest {
  id: string;
  group: string;
  title: string;
  status: AirgapStatus;
  detail: string;
}

export type AirgapVerdict = "PASS" | "PASS_WITH_WARNINGS" | "FAIL" | "INCOMPLETE" | "NOT_STRICT";

export interface AirgapReport {
  stack: string;
  host: string;
  runtime: string;
  host_egress: string;
  started: string;
  finished: string;
  observe_seconds: number;
  tests: AirgapTest[];
  attempts: { kind: string; source: string; destination: string; proto: string; count: number; blocked: boolean }[];
  dns_queries: { source: string; name: string; category: string; count: number }[];
  leaks: { source: string; destination: string; count: number }[];
  not_fully_offline: { id: string; label: string; offline: string }[];
  summary: Record<AirgapStatus, number>;
  claimed_verdict: string;
  verdict: AirgapVerdict;
  uploaded_at?: string;
}

export interface AirgapSelfcheck {
  tests: AirgapTest[];
  verdict: AirgapVerdict;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`/api${path}`, {
    ...init,
    headers: init?.body instanceof FormData ? init?.headers : { "Content-Type": "application/json", ...init?.headers },
  });
  if (!response.ok) {
    let detail = `${response.status} ${response.statusText}`;
    try {
      const body = await response.json();
      if (typeof body.detail === "string") detail = body.detail;
      else if (Array.isArray(body.detail)) detail = body.detail.map((d: any) => d.msg).join("; ");
    } catch {
      /* keep the status line */
    }
    throw new ApiError(detail);
  }
  return response.status === 204 ? (undefined as T) : ((await response.json()) as T);
}

export const api = {
  catalog: () => request<Catalog>("/catalog"),
  settings: () => request<Settings>("/settings"),
  updateStorage: (paths: Record<string, string>) =>
    request<{ paths: Settings["paths"] }>("/settings/storage", { method: "PUT", body: JSON.stringify({ paths }) }),
  airgapSettings: () => request<AirgapView>("/airgap"),
  updateAirgap: (settings: Record<string, unknown>) =>
    request<AirgapView>("/airgap", { method: "PUT", body: JSON.stringify({ settings }) }),
  airgapSelfcheck: () => request<AirgapSelfcheck>("/airgap/selfcheck", { method: "POST" }),
  airgapReportUpload: (buildId: string, report: unknown) =>
    request<AirgapReport>(`/builds/${buildId}/airgap-report`, { method: "POST", body: JSON.stringify(report) }),
  airgapReportDelete: (buildId: string) => request<{ deleted: boolean }>(`/builds/${buildId}/airgap-report`, { method: "DELETE" }),
  stats: () => request<Stats>("/stats"),
  checkUpdates: (projectIds: string[] = []) =>
    request<{ results: UpdateResult[]; updates: number }>("/updates/check",
      { method: "POST", body: JSON.stringify({ project_ids: projectIds }) }),
  rebuildImages: (projectIds: string[], reason: "base_update" | "security" = "base_update") =>
    request<{ queued: Build[]; refused: { project_id: string; name?: string; error: string }[] }>("/updates/rebuild",
      { method: "POST", body: JSON.stringify({ project_ids: projectIds, reason }) }),
  storageThresholds: () => request<StorageThresholds>("/settings/storage-thresholds"),
  updateStorageThresholds: (values: StorageThresholds) =>
    request<StorageThresholds>("/settings/storage-thresholds", { method: "PUT", body: JSON.stringify(values) }),

  projects: () => request<Project[]>("/projects"),
  project: (id: string) => request<Project>(`/projects/${id}`),
  createProject: (body: unknown) => request<Project>("/projects", { method: "POST", body: JSON.stringify(body) }),
  importProject: (body: unknown) =>
    request<Project>("/projects/import", { method: "POST", body: JSON.stringify(body) }),
  updateProject: (id: string, body: unknown) =>
    request<Project>(`/projects/${id}`, { method: "PUT", body: JSON.stringify(body) }),
  cloneProject: (id: string, name: string) =>
    request<Project>(`/projects/${id}/clone`, { method: "POST", body: JSON.stringify({ name }) }),
  deleteProject: (id: string) => request<void>(`/projects/${id}`, { method: "DELETE" }),

  preview: (body: unknown) =>
    request<{ containerfile: string; packages: string[]; warnings: string[] }>("/preview", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  builds: (limit = 50) => request<Build[]>(`/builds?limit=${limit}`),
  storedBuilds: () => request<Build[]>("/builds?stored=true&limit=2000"),
  build: (id: string) => request<Build>(`/builds/${id}`),
  startBuild: (projectId: string, version?: string) =>
    request<Build>(`/projects/${projectId}/builds`, {
      method: "POST",
      body: JSON.stringify(version ? { version } : {}),
    }),
  deleteBuild: (buildId: string, removeImage = true) =>
    request<{ deleted: string; number: number; freed_bytes: number; image_removed: boolean; notes: string[] }>(
      `/builds/${buildId}?remove_image=${removeImage}`, { method: "DELETE" }),
  airgap: (buildId: string) =>
    request<{ filename: string; size: number; sha256: string }>(`/builds/${buildId}/airgap`, { method: "POST" }),
  downloadUrl: (buildId: string, kind: "export" | "airgap" | "export.sha256") => `/api/builds/${buildId}/download/${kind}`,
  split: (buildId: string) => request<SplitStatus>(`/builds/${buildId}/split`),
  startSplit: (buildId: string) => request<SplitStatus>(`/builds/${buildId}/split`, { method: "POST" }),
  buildFiles: (buildId: string) => request<{ build_id: string; files: BuildFile[] }>(`/builds/${buildId}/files`),
  splitFileUrl: (buildId: string, name: string) =>
    `/api/builds/${buildId}/split/${encodeURIComponent(name)}`,

  llmCatalog: () => request<ModelCatalog>("/llm-models/catalog"),
  llmModels: () => request<LlmModel[]>("/llm-models"),
  requestModel: (body: { repo_id: string; revision?: string; catalog_key?: string }) =>
    request<LlmModel>("/llm-models", { method: "POST", body: JSON.stringify(body) }),
  retryModel: (id: string) => request<LlmModel>(`/llm-models/${id}/retry`, { method: "POST" }),
  deleteModel: (id: string) =>
    request<{ deleted: string; freed_bytes: number }>(`/llm-models/${id}`, { method: "DELETE" }),
  modelFiles: (id: string) =>
    request<{ model: LlmModel; files: DownloadFile[]; install: string }>(`/llm-models/${id}/files`),
  gpuKit: (buildId: string, models: string[]) =>
    request<GpuKit>(`/builds/${buildId}/kit?models=${models.map(encodeURIComponent).join(",")}`),

  scans: (buildId: string) => request<Scan[]>(`/builds/${buildId}/scans`),
  startScan: (buildId: string) => request<Scan>(`/builds/${buildId}/scan`, { method: "POST", body: "{}" }),
  scan: (scanId: string, filters: { kind?: string; severity?: string } = {}) => {
    const query = new URLSearchParams();
    if (filters.kind) query.set("kind", filters.kind);
    if (filters.severity) query.set("severity", filters.severity);
    const suffix = query.toString();
    return request<Scan>(`/scans/${scanId}${suffix ? `?${suffix}` : ""}`);
  },
  sbomUrl: (scanId: string) => `/api/scans/${scanId}/sbom`,

  trainingCatalog: () => request<TrainingCatalog>("/training/catalog"),
  trainingResolve: (training: TrainingRequest, architecture?: string) =>
    request<TrainingResolve>("/training/resolve", { method: "POST", body: JSON.stringify({ training, architecture }) }),
  gpuBenchmarkCatalog: () => request<GpuBenchmarkCatalog>("/gpu-benchmark/catalog"),
  gpuBenchmarkResolve: (gpu_benchmark: GpuBenchmarkRequest) =>
    request<GpuBenchmarkResolve>("/gpu-benchmark/resolve", {
      method: "POST", body: JSON.stringify({ gpu_benchmark }),
    }),
  aimlCatalog: () => request<AimlCatalog>("/aiml/catalog"),
  aimlResolve: (aiml: AimlRequest, driver?: string, gpus?: string[]) =>
    request<AimlResolve>("/aiml/resolve", { method: "POST", body: JSON.stringify({ aiml, driver, gpus }) }),
  aimlUpstream: (template: string) =>
    request<{ verified: string[]; upstream: { tag: string; reference: string; verified: boolean }[]; error: string | null }>(
      `/aiml/upstream/${encodeURIComponent(template)}`),
  aimlSlurm: (buildId: string, params: Partial<SlurmParams>) =>
    request<{ script: string; filename: string; warnings: string[] }>(`/builds/${buildId}/aiml/slurm`, {
      method: "POST", body: JSON.stringify({ params }),
    }),
  aimlReport: (buildId: string, report: string) =>
    request<AimlDetail>(`/builds/${buildId}/aiml/report`, { method: "POST", body: JSON.stringify({ report }) }),
  aimlExport: (buildId: string, format: string) =>
    request<{ status: string }>(`/builds/${buildId}/aiml/export`, { method: "POST", body: JSON.stringify({ format }) }),
  aimlFileUrl: (buildId: string, name: string) => `/api/builds/${buildId}/aiml/files/${name}`,
  openshiftCatalog: () => request<OpenShiftCatalog>("/openshift/catalog"),
  openshiftResolve: (openshift: OpenShiftRequest) =>
    request<OpenShiftResolve>("/openshift/resolve", { method: "POST", body: JSON.stringify({ openshift }) }),
  openshiftFileUrl: (buildId: string, name: string) => `/api/builds/${buildId}/openshift/files/${name}`,
  stackCatalog: () => request<StackCatalog>("/llm-stack/catalog"),
  stackResolve: (stack: StackRequest) =>
    request<StackResolve>("/llm-stack/resolve", { method: "POST", body: JSON.stringify({ stack }) }),
  stackModelFacts: (repoId: string, revision = "main") =>
    request<{ ok: boolean; error?: string; revision?: string; facts?: StackFacts }>(
      `/llm-stack/model-facts?repo_id=${encodeURIComponent(repoId)}&revision=${encodeURIComponent(revision)}`),
  stackKit: (buildId: string) => request<StackKit>(`/builds/${buildId}/stack`),
  stackPrepare: (buildId: string) => request<StackKit>(`/builds/${buildId}/stack/prepare`, { method: "POST" }),
  networkPolicy: (buildId: string) => request<NetworkPolicy>(`/builds/${buildId}/network-policy`),
  opencodeCatalog: () => request<OpencodeCatalog>("/opencode/catalog"),
  opencodeResolve: (opencode: OpencodeRequest) =>
    request<OpencodeResolve>("/opencode/resolve", { method: "POST", body: JSON.stringify({ opencode }) }),
  opencodeFileUrl: (buildId: string, name: string) => `/api/builds/${buildId}/opencode/files/${name}`,
  gpuReport: (buildId: string, report: string) =>
    request<TrainingDetail>(`/builds/${buildId}/gpu-report`, { method: "POST", body: JSON.stringify({ report }) }),

  upload: async (file: File) => {
    const form = new FormData();
    form.append("file", file);
    return request<{ sha256: string; filename: string; size: number }>("/uploads", { method: "POST", body: form });
  },
};

export function buildLogSocket(buildId: string): WebSocket {
  const protocol = location.protocol === "https:" ? "wss:" : "ws:";
  return new WebSocket(`${protocol}//${location.host}/api/builds/${buildId}/logs`);
}

/** Decimal units (1 MB = 10^6 bytes), for sizes that must stay under a stated limit. */
export function formatDecimalBytes(bytes?: number | null): string {
  if (!bytes && bytes !== 0) return "-";
  const units = ["B", "kB", "MB", "GB", "TB"];
  let value = bytes;
  let unit = 0;
  while (value >= 1000 && unit < units.length - 1) {
    value /= 1000;
    unit += 1;
  }
  return `${value.toFixed(unit === 0 ? 0 : value >= 100 ? 0 : value >= 10 ? 1 : 2)} ${units[unit]}`;
}

export function formatBytes(bytes?: number | null): string {
  if (!bytes && bytes !== 0) return "-";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let value = bytes;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  return `${value.toFixed(value >= 10 || unit === 0 ? 0 : 1)} ${units[unit]}`;
}

export function formatDuration(seconds?: number | null): string {
  if (seconds === null || seconds === undefined) return "-";
  if (seconds < 60) return `${seconds.toFixed(0)}s`;
  const minutes = Math.floor(seconds / 60);
  return `${minutes}m ${Math.round(seconds - minutes * 60)}s`;
}

export function formatWhen(value?: string | null): string {
  if (!value) return "-";
  // The server stores UTC; SQLite returns it without an offset, and a bare
  // ISO time would be read as local time ("2 h ago" for a fresh build at UTC+2).
  const date = new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(value) ? value : `${value}Z`);
  const diff = (Date.now() - date.getTime()) / 1000;
  if (diff < 60) return "just now";
  if (diff < 3600) return `${Math.floor(diff / 60)} min ago`;
  if (diff < 86400) return `${Math.floor(diff / 3600)} h ago`;
  return date.toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" });
}

/* ------------------------------------------------- AI POC */

export type StackRole = "general" | "coding" | "reasoning" | "math" | "fast";

export interface StackFacts {
  weights_gb?: number | null;
  layers?: number | null;
  kv_heads?: number | null;
  head_dim?: number | null;
  context?: number | null;
  licence?: string | null;
  dtype?: string | null;
  quant?: string | null;
  params?: string | null;
}

export interface StackModelRequest {
  alias: string;
  roles: StackRole[];
  source: "catalog" | "hf" | "local";
  catalog_key?: string | null;
  repo_id?: string | null;
  revision?: string | null;
  local_path?: string | null;
  facts?: StackFacts;
  autostart: boolean;
  gpus: number[];
  gpu_memory_gib: number;
  dtype?: string;
  quantization?: string | null;
  kv_cache_dtype?: string;
  max_model_len?: number;
  max_num_seqs?: number;
  max_num_batched_tokens?: number | null;
  tensor_parallel_size?: number;
  publish_port?: number | null;
  tool_parser?: string | null;
  reasoning_parser?: string | null;
  trust_remote_code?: boolean;
}

export interface StackRoute {
  name: string;
  role: StackRole;
  priority: number;
  description?: string;
  enabled?: boolean;
  domains?: string[];
  keywords?: string[];
  examples?: string[];
  example_threshold?: number;
  complexity?: { hard: string[]; easy: string[]; threshold?: number } | null;
  max_input_tokens?: number | null;
  fallback_roles?: StackRole[];
  use_reasoning?: boolean;
}

export interface StackPolicy {
  version?: number;
  auto_model?: string;
  default_role?: StackRole;
  fallback_roles?: StackRole[];
  no_model_message?: string;
  routes: StackRoute[];
}

export interface StackRequest {
  profile: string;
  runtime: "podman" | "docker";
  name: string;
  gpu_count: number;
  gpu_memory_gib: number;
  models: StackModelRequest[];
  policy: StackPolicy;
  components: string[];
  admin_ports: boolean;
  webui_port: number;
}

export interface StackImage {
  label: string; version: string; required: boolean; image: string; tag: string; digest: string;
  compressed_gb: number; licence: string; purpose: string;
}

export interface StackCatalogModel extends StackFacts {
  repo_id: string; role: StackRole; note: string; reasoning_parser: string | null; tool_parser: string | null;
  local?: { id: string; status: string } | null;
}

export interface StackCatalog {
  profile: { id: string; name: string; version: number; description: string };
  profiles: Record<string, { label: string; gpu: string; gpu_count: number; memory_gib: number; description: string }>;
  roles: Record<StackRole, { label: string; purpose: string }>;
  models: Record<string, StackCatalogModel>;
  images: Record<string, StackImage>;
  router_models: Record<string, { repo_id: string; revision: string; size_gb: number; purpose: string }>;
  components: Record<string, string>;
  default_components: string[];
  runtimes: Record<string, string>;
  domains: string[];
  dtypes: string[];
  quantizations: string[];
  tool_parsers: string[];
  reasoning_parsers: string[];
  defaults: Record<string, StackRequest>;
  llm_catalog: { key: string; repo_id: string; params: string; precision: string; size_gb: number; license: string }[];
  aiml: { template: string; version: string };
  verified: string;
}

export interface StackEstimate {
  weights_gib: number | null; overhead_gib: number; budget_gib: number; fraction: number; kv_gib: number | null;
  kv_per_token_kib: number | null; sequence_gib: number | null; full_sequences: number | null;
  kv_tokens: number | null; status: "ok" | "no_room" | "too_small" | "unknown";
}

export interface StackRecipeModel extends StackModelRequest {
  facts: StackFacts & { note?: string };
  facts_origin: string;
  estimate: StackEstimate;
  fraction: number;
  service: string;
}

export interface StackRecipe {
  profile: string; profile_label: string; runtime: string; runtime_label: string; name: string;
  gpu_count: number; gpu_memory_gib: number; models: StackRecipeModel[]; autostart: string[];
  plan: { per_gpu: { index: number; memory_gib: number; autostart_gib: number; autostart_fraction: number;
                     configured: string[]; autostart: string[]; free_gib: number }[];
          configured: number; autostart: number; summary: string };
  routes: { route: string; role: StackRole; priority: number; enabled: boolean; models: string[] }[];
  components: string[]; images: (StackImage & { id: string })[];
  download_gb: { models: number; router_models: number; images: number };
  warnings: string[]; errors: string[]; verified: string;
}

export interface StackResolve {
  ok: boolean;
  error?: string;
  errors?: string[];
  recipe?: StackRecipe;
  router_config?: string;
  names?: { name: string; repository: string; tag: string };
}

export interface NetworkPolicy {
  profile: string;
  deployment: string;
  backend: string;
  errors: string[];
  warnings: string[];
  notes: string[];
  egress: { id: string; from: string[]; destination: string[]; protocol: string; ports: string[]; purpose: string }[];
  ingress: { id: string; sources: string[]; destination: string[]; protocol: string; ports: string[]; purpose: string }[];
  files: string[];
  policy_yaml: string;
}

export interface StackKit {
  build_id: string;
  image: string;
  image_split: string;
  image_split_progress?: { done: number; total: number } | null;
  images: { id: string; label: string; reference: string; state: string; step?: string | null; error?: string | null;
            archive: string; compressed_gb: number; size?: number | null }[];
  models: { alias: string; repo_id: string; kind: "llm" | "router"; status: string; name?: string | null;
            progress?: number | null; bytes?: number | null }[];
  files: DownloadFile[];
  ready: boolean;
  build_ready: boolean;
  total_bytes: number;
  /** The largest single file: every file must fit a file server's upload limit. */
  largest_bytes: number;
  next_step: string;
}
