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
  ModuleItem as Item,
  ModuleItems as ItemPage,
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

// Problems whose detail is written for whoever runs the server, said for
// the person in front of the dashboard instead.
const MESSAGES: Record<string, string> = {
  sandbox_unavailable:
    'Bloom can’t sandbox modules here, so it runs only its own. To install ' +
    'others, start its container as root: remove `user:` from the core ' +
    'service.',
  sandbox_refused:
    'The module tried something its sandbox doesn’t allow, so Bloom ' +
    'stopped it. Its logs say what; it may need an update.',
};

/** An API error: the problem document core sent, or one made up for it. */
export class ApiError extends Error {
  constructor(readonly problem: Problem) {
    super(
      (problem.code && MESSAGES[problem.code]) ||
        problem.detail ||
        problem.title,
    );
    this.name = 'ApiError';
  }
}

export type {JsonSchema} from '@bloom/ui';

/** What `GET /events` pushes: `{type, data}`, named by `type`. */
export interface ServerEvent {
  type: string;
  data: Record<string, unknown>;
}

export type {
  AccessToken,
  AccessTokenCreate,
  AgentGrant,
  AgentGrants,
  AuditEntry,
  AuditPage,
  Connector,
  ConnectorCreate,
  ConnectorTool,
  ConnectorUpdate,
  Me,
  Permission,
  Role as UserRole,
  RoleCreate as UserRoleCreate,
  RoleUpdate as UserRoleUpdate,
  Tool,
  ToolCall,
} from '~/api/generated';
