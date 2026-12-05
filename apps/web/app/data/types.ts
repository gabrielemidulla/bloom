/**
 * The shapes the dashboard works with. They mirror what core's OpenAPI schema
 * is expected to describe; once the client is generated these aliases point
 * at the generated types instead.
 */

export type Role = 'admin' | 'member';
export type Capability = 'chat' | 'embed' | 'stt' | 'tts' | 'image';

/** An RFC 9457 problem document with Bloom's stable `code`. */
export interface Problem {
  status: number;
  code: string;
  title: string;
  detail?: string;
}

export class ApiError extends Error {
  constructor(readonly problem: Problem) {
    super(problem.detail ?? problem.title);
    this.name = 'ApiError';
  }
}

export interface SetupStatus {
  needsSetup: boolean;
  tokenRequired: boolean;
}

export interface User {
  id: string;
  name: string;
  email: string;
  role: Role;
  createdAt: string;
}

export interface Invitation {
  id: string;
  email: string | null;
  role: Role;
  url: string;
  createdAt: string;
  expiresAt: string;
}

export interface InvitationLookup {
  email: string | null;
  invitedBy: string;
  instanceName: string;
}

export interface Device {
  id: string;
  name: string;
  platform: 'ios' | 'android';
  createdAt: string;
  lastSeenAt: string;
}

export interface Pairing {
  /** The JSON the QR code encodes: `{"v":1,"urls":[…],"code":…,"name":…}`. */
  payload: string;
  code: string;
  expiresAt: string;
}

export type ModuleState =
  | 'installing'
  | 'disabled'
  | 'idle'
  | 'starting'
  | 'running'
  | 'blocked'
  | 'failed';

export interface Module {
  id: string;
  name: string;
  description: string;
  version: string;
  /** A lucide icon name from the manifest. */
  icon: string;
  state: ModuleState;
  /** Why the module is blocked or failed, written for a person. */
  reason: string | null;
  source: string;
  permissions: string[];
  hasUi: boolean;
  idleTimeout: number;
}

export interface PlanSlot {
  slot: string;
  capability: Capability;
  required: boolean;
  /** `ready`: nothing to fetch. `download`: will run after a download. */
  status: 'ready' | 'download' | 'unsatisfied';
  model: string | null;
  variant: string | null;
  device: string | null;
  memoryBytes: number;
  downloadBytes: number;
  license: string | null;
  /** Other roles already bound to the same variant: the instance is shared. */
  sharedWith: string[];
  reason: string | null;
}

export interface ModelPlan {
  slots: PlanSlot[];
  downloadBytes: number;
  freeDiskBytes: number;
  /** False when a required slot cannot be satisfied on this machine. */
  canEnable: boolean;
}

export interface ModuleSettings {
  schema: JsonSchema;
  values: Record<string, unknown>;
}

/** The subset of JSON Schema that Pydantic settings models produce. */
export interface JsonSchema {
  type?: string;
  title?: string;
  description?: string;
  default?: unknown;
  enum?: Array<string | number>;
  minimum?: number;
  maximum?: number;
  format?: string;
  properties?: Record<string, JsonSchema>;
  required?: string[];
}

export interface LogLine {
  time: string;
  level: 'debug' | 'info' | 'warning' | 'error';
  message: string;
}

export interface Gpu {
  id: string;
  name: string;
  vramTotalBytes: number;
  vramUsedBytes: number;
}

export interface Hardware {
  cpu: {name: string; threads: number};
  ram: {totalBytes: number; usedBytes: number};
  gpus: Gpu[];
}

export interface CatalogVariant {
  id: string;
  label: string;
  sizeBytes: number;
  memoryBytes: number;
  /** Where the best fit is on this machine; `none` comes with a reason. */
  fit: 'gpu' | 'cpu' | 'none';
  fitReason: string | null;
  downloaded: boolean;
}

export interface CatalogModel {
  id: string;
  name: string;
  description: string;
  capability: Capability;
  license: string;
  features: string[];
  variants: CatalogVariant[];
}

export interface Download {
  id: string;
  variantId: string;
  receivedBytes: number;
  totalBytes: number;
}

export interface RoleBinding {
  role: string;
  capability: Capability;
  /** Null for a system role; otherwise the module that owns the slot. */
  moduleId: string | null;
  variantId: string | null;
}

export interface LoadedModel {
  id: string;
  variantId: string;
  name: string;
  device: string;
  memoryBytes: number;
  pinned: boolean;
  busy: boolean;
  roles: string[];
  lastUsedAt: string;
}

export interface Storage {
  usedBytes: number;
  freeDiskBytes: number;
  reclaimableBytes: number;
  items: Array<{
    variantId: string;
    name: string;
    sizeBytes: number;
    roles: string[];
  }>;
}

export interface SystemInfo {
  version: string;
  instanceName: string;
  urls: string[];
  os: string;
  startedAt: string;
  dataDir: string;
}

export type ServerEvent =
  | {type: 'download.progress'; download: Download}
  | {type: 'download.done'; id: string}
  | {type: 'module.state'; id: string};
