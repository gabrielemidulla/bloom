/**
 * The shapes the dashboard works with: core's generated types, under the
 * names the screens use.
 */

import type {
  Model,
  ModuleStatus,
  ProblemDetails,
  Variant,
} from '~/api/generated';

export type {
  CatalogOut as Catalog,
  CreatedInvitation,
  Device,
  Download,
  Hardware,
  Invitation,
  InvitationAccept,
  InvitationCreate,
  InvitationLookup,
  LoginRequest,
  Loaded as LoadedModel,
  ModulePlan as ModelPlan,
  ModuleSlotPlan as PlanSlot,
  Module,
  ModuleInstall,
  ModuleSettings,
  Pairing,
  PasswordChange,
  ProfileUpdate,
  Role,
  RoleOut as RoleBinding,
  SetupRequest,
  SetupStatus,
  StorageOut as Storage,
  SystemInfo,
  User,
} from '~/api/generated';

export type CatalogModel = Model;
export type CatalogVariant = Variant;
export type ModuleState = ModuleStatus;
export type Capability = 'chat' | 'embed' | 'stt' | 'tts' | 'image';
export type Problem = ProblemDetails;

/** An API error: the problem document core sent, or one made up for it. */
export class ApiError extends Error {
  constructor(readonly problem: Problem) {
    super(problem.detail || problem.title);
    this.name = 'ApiError';
  }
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

/** What `GET /events` pushes: `{type, data}`, named by `type`. */
export interface ServerEvent {
  type: string;
  data: Record<string, unknown>;
}
