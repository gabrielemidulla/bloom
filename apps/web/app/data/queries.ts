/**
 * Everything the screens know about the API: one hook per operation, named
 * after it. Queries share cache keys so a change in one place shows up
 * everywhere; mutations say which keys they make stale.
 */

import {
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
  type QueryClient,
  type QueryKey,
} from '@tanstack/react-query';
import {useEffect, useRef} from 'react';

import * as api from './api';
import {patchDownload, patchModule} from './patches';
import type {
  AccessTokenCreate,
  AgentGrant,
  AuditEntry,
  ConnectorCreate,
  ConnectorUpdate,
  Download,
  InvitationAccept,
  InvitationCreate,
  LibraryCard,
  LibraryImportIn,
  LibrarySettingsIn,
  LoginRequest,
  Me,
  ModelsGetLibraryThumbnailData,
  ModuleInstall,
  PasswordChange,
  ProfileUpdate,
  ProviderIn,
  ProviderUpdate,
  RemoteModelIn,
  ServerEvent,
  SetupRequest,
  UserRoleCreate,
  UserRoleUpdate,
} from './types';

function useAction<TInput, TResult>(
  action: (input: TInput) => Promise<TResult>,
  stale: QueryKey[],
  options?: {inlineError?: boolean},
) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: action,
    // Forms show their own errors; everything else gets a toast (see root).
    meta: {inlineError: options?.inlineError},
    onSuccess: () =>
      Promise.all(stale.map(queryKey => client.invalidateQueries({queryKey}))),
  });
}

// Setup and identity

export const useSetupStatus = () =>
  useQuery({queryKey: ['setup'], queryFn: () => api.getSetupStatus()});
export const useSetup = () =>
  useAction(
    (setupRequest: SetupRequest) => api.setUp({setupRequest}),
    [['setup'], ['me']],
    {inlineError: true},
  );
export const useMe = () =>
  useQuery({queryKey: ['me'], queryFn: () => api.getMe(), retry: false});
export const useLogin = () =>
  useAction(
    (loginRequest: LoginRequest) => api.logIn({loginRequest}),
    [['me']],
    {inlineError: true},
  );
export function useLogout() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: () => api.logOut(),
    onSuccess: () => client.resetQueries(),
  });
}
export const useUpdateMe = () =>
  useAction(
    (profileUpdate: ProfileUpdate) => api.updateMe({profileUpdate}),
    [['me'], ['users']],
  );
/**
 * Switches the person between Simple and Advanced. The dashboard follows at
 * once and goes back if saving fails; the caller says so.
 */
export function useUpdateMode() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (mode: Me['mode']) => api.updateMe({profileUpdate: {mode}}),
    meta: {inlineError: true},
    onMutate: mode => {
      const before = client.getQueryData<Me>(['me']);
      client.setQueryData<Me>(['me'], me => me && {...me, mode});
      return before;
    },
    onError: (_error, _mode, before) => client.setQueryData(['me'], before),
  });
}
export const useChangePassword = () =>
  useAction(
    (passwordChange: PasswordChange) => api.changePassword({passwordChange}),
    [],
    {inlineError: true},
  );

// Users, invitations, devices

export const useUsers = (enabled = true) =>
  useQuery({queryKey: ['users'], queryFn: () => api.listUsers(), enabled});
export const useUpdateUser = () =>
  useAction(
    ({id, roleId}: {id: string; roleId: string}) =>
      api.updateUser({user_id: id, userUpdate: {role_id: roleId}}),
    [['users']],
  );
export const useDeleteUser = () =>
  useAction((id: string) => api.deleteUser({user_id: id}), [['users']]);
export const useInvitations = () =>
  useQuery({queryKey: ['invitations'], queryFn: () => api.listInvitations()});
export const useCreateInvitation = () =>
  useAction(
    (invitationCreate: InvitationCreate) =>
      api.createInvitation({invitationCreate}),
    [['invitations']],
  );
export const useDeleteInvitation = () =>
  useAction(
    (id: string) => api.deleteInvitation({invitation_id: id}),
    [['invitations']],
  );
export const useInvitationLookup = (token: string) =>
  useQuery({
    queryKey: ['invitation', token],
    queryFn: () => api.lookUpInvitation({token}),
    retry: false,
  });
export const useAcceptInvitation = () =>
  useAction(
    (invitationAccept: InvitationAccept) =>
      api.acceptInvitation({invitationAccept}),
    [['setup'], ['me']],
    {inlineError: true},
  );
export const useDevices = () =>
  useQuery({queryKey: ['devices'], queryFn: () => api.listDevices()});
export const useRevokeDevice = () =>
  useAction((id: string) => api.revokeDevice({device_id: id}), [['devices']]);
export const useCreatePairing = () => useAction(() => api.createPairing(), []);

// Modules

export const useModules = () =>
  useQuery({queryKey: ['modules'], queryFn: () => api.listModules()});
export const useModule = (id: string) =>
  useQuery({
    queryKey: ['modules', id],
    queryFn: () => api.getModule({module_id: id}),
  });
export const useInstallModule = () =>
  useAction(
    (moduleInstall: ModuleInstall) => api.installModule({moduleInstall}),
    [['modules']],
    {inlineError: true},
  );
export const useEnableModule = () =>
  useAction(
    (id: string) => api.enableModule({module_id: id}),
    [['modules'], ['models']],
  );
export const useDisableModule = () =>
  useAction((id: string) => api.disableModule({module_id: id}), [['modules']]);
export function useUninstallModule() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => api.uninstallModule({module_id: id}),
    // Only marked stale: refetching now would turn the page still showing
    // the module into a "not found" before it navigates away.
    onSuccess: () =>
      client.invalidateQueries({queryKey: ['modules'], refetchType: 'none'}),
  });
}
export const useModulePlan = (id: string, enabled = true) =>
  useQuery({
    queryKey: ['modules', id, 'plan'],
    queryFn: () => api.getModulePlan({module_id: id}),
    enabled,
  });
export const useModuleSettings = (id: string) =>
  useQuery({
    queryKey: ['modules', id, 'settings'],
    queryFn: () => api.getModuleSettings({module_id: id}),
    // A module that never ran since it was enabled answers with a problem.
    retry: false,
  });
export const useUpdateModuleSettings = (id: string) =>
  useAction(
    (body: Record<string, unknown>) =>
      api.updateModuleSettings({module_id: id, body}),
    [['modules', id, 'settings']],
    {inlineError: true},
  );
export const useModuleLogs = (id: string) =>
  useQuery({
    queryKey: ['modules', id, 'logs'],
    queryFn: () => api.getModuleLogs({module_id: id}),
    // A running module keeps printing; the tab follows along.
    refetchInterval: 5000,
  });

export const createUiToken = (id: string) => api.createUiToken({module_id: id});

// A module's items (the Assistant's chats), listed outside its page.

const itemsKey = (moduleId: string) => ['modules', moduleId, 'items'];

/** A module's items matching `q`, newest first; none while `enabled` is off. */
export const useModuleItems = (
  moduleId: string,
  {
    q = '',
    limit = 20,
    enabled = true,
  }: {q?: string; limit?: number; enabled?: boolean} = {},
) =>
  useQuery({
    queryKey: [...itemsKey(moduleId), {q, limit}],
    queryFn: () => api.listModuleItems({module_id: moduleId, q, limit}),
    enabled,
    // Last results stay while a search types on.
    placeholderData: previous => previous,
  });
export const useRenameModuleItem = (moduleId: string) =>
  useAction(
    ({id, title}: {id: string; title: string}) =>
      api.renameModuleItem({
        module_id: moduleId,
        item_id: id,
        moduleItemIn: {title},
      }),
    [itemsKey(moduleId)],
  );
export const useDeleteModuleItem = (moduleId: string) =>
  useAction(
    (id: string) => api.deleteModuleItem({module_id: moduleId, item_id: id}),
    [itemsKey(moduleId)],
  );

// Tool calls a module's assistant asks the user to approve, over the bridge.

export const getToolCall = (id: string) => api.getToolCall({call_id: id});
export const approveToolCall = (id: string) =>
  api.approveToolCall({call_id: id});
export const denyToolCall = (id: string) => api.denyToolCall({call_id: id});

// Models

const MODELS: QueryKey[] = [['models']];

export const useHardware = () =>
  useQuery({
    queryKey: ['models', 'hardware'],
    queryFn: () => api.modelsGetHardware(),
  });
export const useCatalog = () =>
  useQuery({
    queryKey: ['models', 'catalog'],
    queryFn: () => api.modelsGetCatalog(),
  });
export const useDownloads = () =>
  useQuery({
    queryKey: ['models', 'downloads'],
    queryFn: () => api.modelsListDownloads(),
  });
export const useStartDownload = () =>
  useAction(
    (variant: string) => api.modelsCreateDownload({downloadIn: {variant}}),
    [['models', 'downloads']],
  );
export const useCancelDownload = () =>
  useAction(
    (id: string) => api.modelsCancelDownload({download_id: id}),
    [['models', 'downloads']],
  );
export const useRoles = () =>
  useQuery({
    queryKey: ['models', 'roles'],
    queryFn: () => api.modelsListRoles(),
  });
export const useBindRole = () =>
  useAction(
    async ({
      role,
      variant,
      acknowledgeReindex = false,
    }: {
      role: string;
      variant: string | null;
      acknowledgeReindex?: boolean;
    }) => {
      await (variant
        ? api.modelsPutRole({
            role,
            roleIn: {variant, acknowledge_reindex: acknowledgeReindex},
          })
        : api.modelsDeleteRole({role}));
    },
    [...MODELS, ['modules']],
  );
export const useLoaded = () =>
  useQuery({
    queryKey: ['models', 'loaded'],
    queryFn: () => api.modelsListLoaded(),
  });
export const useUnloadModel = () =>
  useAction(
    (id: string) => api.modelsUnloadInstance({instance_id: id}),
    MODELS,
  );
export const usePinModel = () =>
  useAction(
    ({id, pinned}: {id: string; pinned: boolean}) =>
      api.modelsPinInstance({instance_id: id, pinIn: {pinned}}),
    MODELS,
  );
/** Catalog names by model id, for lists that only carry ids. */
export function useModelNames() {
  const models = useCatalog().data?.models ?? [];
  return (id: string | null) =>
    models.find(model => model.id === id)?.name ?? id ?? '';
}
export const useStorage = () =>
  useQuery({
    queryKey: ['models', 'storage'],
    queryFn: () => api.modelsGetStorage(),
  });
export const useReclaimStorage = () =>
  useAction(() => api.modelsReclaimStorage(), MODELS);
export const useDeleteStoredVariant = () =>
  useAction(
    (variant: string) => api.modelsDeleteStoredVariant({variant_id: variant}),
    MODELS,
  );
export const useProviders = () =>
  useQuery({
    queryKey: ['models', 'providers'],
    queryFn: () => api.modelsListProviders(),
  });
export const useCreateProvider = () =>
  useAction(
    (providerIn: ProviderIn) => api.modelsCreateProvider({providerIn}),
    [['models', 'providers']],
    {inlineError: true},
  );
export const useUpdateProvider = () =>
  useAction(
    ({id, update}: {id: string; update: ProviderUpdate}) =>
      api.modelsUpdateProvider({provider_id: id, providerUpdate: update}),
    [['models', 'providers']],
    {inlineError: true},
  );
export const useTestProvider = () =>
  useAction(
    (id: string) => api.modelsTestProvider({provider_id: id}),
    [['models', 'providers']],
    {inlineError: true},
  );
export const useSetProviderModels = () =>
  useAction(
    ({id, models}: {id: string; models: RemoteModelIn[]}) =>
      api.modelsSetProviderModels({
        provider_id: id,
        providerModelsIn: {models},
      }),
    MODELS,
  );
export const useDeleteProvider = () =>
  useAction(
    (id: string) => api.modelsDeleteProvider({provider_id: id}),
    [...MODELS, ['modules']],
  );

// The library of LoRAs and checkpoints: found on Civitai or Hugging Face,
// added by an admin.

const LIBRARY: QueryKey = ['models', 'library'];

/** A search of the library: what is unset is left to the source. */
export type LibraryFilters = Omit<
  NonNullable<Parameters<typeof api.modelsSearchLibrary>[0]>,
  'cursor'
>;

export const useLibrarySearch = (filters: LibraryFilters) =>
  useInfiniteQuery({
    queryKey: [...LIBRARY, 'search', filters],
    queryFn: ({pageParam}) =>
      api.modelsSearchLibrary({...filters, cursor: pageParam}),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: page => page.next ?? undefined,
    // The last results stay while a search types on.
    placeholderData: previous => previous,
    // A busy source says so at once; asking again only adds to its load.
    retry: false,
  });
export const useLibraryOffer = (card?: Pick<LibraryCard, 'source' | 'id'>) =>
  useQuery({
    queryKey: [...LIBRARY, 'offer', card?.source, card?.id],
    queryFn: () =>
      api.modelsGetLibraryVersion({source: card!.source, version_id: card!.id}),
    enabled: card !== undefined,
    retry: false,
  });
/**
 * The library's imports, asked again every second while one runs (the
 * model manager sends no events for them). One that ends changes the
 * entries, and what the search and offers say is added; a checkpoint
 * also changes the catalog, and what roles may be assigned.
 */
export function useLibraryImports() {
  const client = useQueryClient();
  const imports = useQuery({
    queryKey: [...LIBRARY, 'imports'],
    queryFn: () => api.modelsListLibraryImports(),
    refetchInterval: query =>
      query.state.data?.some(found => found.status === 'running')
        ? 1000
        : false,
  });
  const running =
    imports.data?.filter(found => found.status === 'running').length ?? 0;
  const before = useRef(running);
  useEffect(() => {
    if (running < before.current) {
      void client.invalidateQueries({
        queryKey: ['models'],
        predicate: query => query.queryKey[2] !== 'imports',
      });
    }
    before.current = running;
  }, [client, running]);
  return imports;
}
export const useAddLora = () =>
  useAction(
    (libraryImportIn: LibraryImportIn) =>
      api.modelsCreateLibraryImport({libraryImportIn}),
    [[...LIBRARY, 'imports']],
    {inlineError: true},
  );
export const useLibraryEntries = () =>
  useQuery({
    queryKey: [...LIBRARY, 'entries'],
    queryFn: () => api.modelsListLibraryEntries(),
  });
export const useDeleteLora = () =>
  useAction(
    (id: string) => api.modelsDeleteLibraryEntry({entry_id: id}),
    // A checkpoint is a catalog model too.
    MODELS,
  );
export const useLibrarySettings = () =>
  useQuery({
    queryKey: [...LIBRARY, 'settings'],
    queryFn: () => api.modelsGetLibrarySettings(),
  });
export const useUpdateLibrarySettings = () =>
  useAction(
    (librarySettingsIn: LibrarySettingsIn) =>
      api.modelsUpdateLibrarySettings({librarySettingsIn}),
    // The ceiling changes what a search lists.
    [LIBRARY],
    {inlineError: true},
  );
/**
 * Where a search result's picture is served, for an `<img>`; past PG it
 * comes blurred unless `reveal`.
 */
export const libraryThumbnail = (id: string, reveal = false) =>
  api.client.buildUrl<ModelsGetLibraryThumbnailData>({
    url: '/api/v1/models/library/thumbnails/{thumbnail_id}',
    path: {thumbnail_id: id},
    query: reveal ? {reveal} : undefined,
  });

/**
 * The catalog, roles and modules for code outside a render (the bridge),
 * from the cache while fresh.
 */
export function useFetchModels() {
  const client = useQueryClient();
  return () =>
    Promise.all([
      client.fetchQuery({
        queryKey: ['models', 'catalog'],
        queryFn: () => api.modelsGetCatalog(),
      }),
      client.fetchQuery({
        queryKey: ['models', 'roles'],
        queryFn: () => api.modelsListRoles(),
      }),
      client.fetchQuery({
        queryKey: ['modules'],
        queryFn: () => api.listModules(),
      }),
      client.fetchQuery({
        queryKey: ['models', 'providers'],
        queryFn: () => api.modelsListProviders(),
      }),
    ]);
}

// System

export const useSystemInfo = (enabled = true) =>
  useQuery({
    queryKey: ['system'],
    queryFn: () => api.getSystemInfo(),
    enabled,
  });

// Events

const RETRY_MS = [1000, 3000, 10_000, 30_000];

function apply(client: QueryClient, {type, data}: ServerEvent) {
  const stale = (...keys: QueryKey[]) =>
    keys.forEach(queryKey => void client.invalidateQueries({queryKey}));
  if (type === 'module.state') {
    patchModule(client, data);
    // A module that leaves `downloading` has its models: its plan changed.
    stale(['modules', String(data.id), 'plan']);
  } else if (type === 'download.progress') {
    patchDownload(client, data as unknown as Download);
  } else if (type.startsWith('download.')) {
    patchDownload(client, data as unknown as Download);
    stale(['models'], ['modules']);
  } else if (type.startsWith('instance.')) {
    stale(['models', 'loaded'], ['models', 'hardware']);
  } else if (type.startsWith('role.')) {
    stale(['models', 'roles'], ['models', 'storage'], ['modules']);
  } else if (type.startsWith('tool.approval_')) {
    stale(['audit']);
  } else if (type === 'module.items_changed') {
    stale(itemsKey(String(data.module)));
  }
}

/**
 * Keeps the cache in step with `GET /events`. Mounted once, by the shell.
 * The stream can end (core restarts, or drops a listener that fell behind):
 * it reconnects and, once back, refetches everything, since events were
 * missed.
 */
export function useServerEvents() {
  const client = useQueryClient();
  useEffect(() => {
    const abort = new AbortController();
    let missed = false;
    let failures = 0;
    // Tells a stream that connected from one that never did.
    const fetchStream: typeof fetch = async (input, init) => {
      const response = await fetch(input, init);
      if (response.ok) {
        failures = 0;
        if (missed) void client.invalidateQueries();
      }
      return response;
    };
    void (async () => {
      while (!abort.signal.aborted) {
        const {stream} = await api.streamEvents({
          signal: abort.signal,
          sseMaxRetryAttempts: 1,
          fetch: fetchStream,
        });
        try {
          for await (const event of stream) {
            if (event) apply(client, event as ServerEvent);
          }
        } catch {
          // Reconnect below.
        }
        missed = true;
        const delay = RETRY_MS[Math.min(failures++, RETRY_MS.length - 1)];
        await new Promise(resolve => setTimeout(resolve, delay));
      }
    })();
    return () => abort.abort();
  }, [client]);
}

/** The signed-in user, inside the shell where one is guaranteed. */
export function useCurrentUser(): Me {
  const {data} = useMe();
  if (!data) throw new Error('useCurrentUser needs a signed-in user.');
  return data;
}

export const useIsAdmin = () => useCurrentUser().role === 'admin';

// Permissions and roles of people (not the model manager's roles)

/** Whether the signed-in user's role has a permission. */
export const useCan = (permission: string) =>
  useCurrentUser().permissions.includes(permission);

export const usePermissions = () =>
  useQuery({
    queryKey: ['permissions'],
    queryFn: () => api.listPermissions(),
    staleTime: Infinity,
  });
export const useUserRoles = () =>
  useQuery({queryKey: ['user-roles'], queryFn: () => api.listRoles()});
export const useCreateUserRole = () =>
  useAction(
    (roleCreate: UserRoleCreate) => api.createRole({roleCreate}),
    [['user-roles']],
    {inlineError: true},
  );
export const useUpdateUserRole = () =>
  useAction(
    ({id, update}: {id: string; update: UserRoleUpdate}) =>
      api.updateRole({role_id: id, roleUpdate: update}),
    [['user-roles'], ['users'], ['me']],
    {inlineError: true},
  );
export const useDeleteUserRole = () =>
  useAction((id: string) => api.deleteRole({role_id: id}), [['user-roles']], {
    inlineError: true,
  });

// The assistant: what it may do for you, with which tools

export const useTools = () =>
  useQuery({queryKey: ['tools'], queryFn: () => api.listTools({limit: 500})});
export const useAgentGrants = () =>
  useQuery({queryKey: ['agent-grants'], queryFn: () => api.getAgentGrants()});
export function useUpdateAgentGrants() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: AgentGrant[]) => api.updateAgentGrants({body}),
    onSuccess: grants => client.setQueryData(['agent-grants'], grants),
  });
}

// Connectors

export const useConnectors = () =>
  useQuery({queryKey: ['connectors'], queryFn: () => api.listConnectors()});
export const useCreateConnector = () =>
  useAction(
    (connectorCreate: ConnectorCreate) =>
      api.createConnector({connectorCreate}),
    [['connectors'], ['tools']],
    {inlineError: true},
  );
export const useUpdateConnector = (options?: {inlineError?: boolean}) =>
  useAction(
    ({id, update}: {id: string; update: ConnectorUpdate}) =>
      api.updateConnector({connector_id: id, connectorUpdate: update}),
    [['connectors'], ['tools']],
    options,
  );
export const useRefreshConnector = () =>
  useAction(
    (id: string) => api.refreshConnector({connector_id: id}),
    [['connectors'], ['tools']],
  );
export const useDeleteConnector = () =>
  useAction(
    (id: string) => api.deleteConnector({connector_id: id}),
    [['connectors'], ['tools']],
  );

// Activity: the audit log of tool calls

export interface AuditFilters {
  user_id?: string;
  tool?: string;
  outcome?: AuditEntry['outcome'];
}

export const useAudit = (filters: AuditFilters) =>
  useInfiniteQuery({
    queryKey: ['audit', filters],
    queryFn: ({pageParam}) =>
      api.listAudit({...filters, before: pageParam, limit: 50}),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: page => page.next_before ?? undefined,
  });
/** Calls waiting for someone's approval: the newest 50. */
export const usePendingCalls = () =>
  useQuery({
    queryKey: ['audit', 'pending'],
    queryFn: () => api.listAudit({outcome: 'awaiting_approval', limit: 50}),
    // A wait ends after ten minutes without an event saying so.
    refetchInterval: 30_000,
  });
export const useApproveToolCall = () =>
  useAction((id: string) => api.approveToolCall({call_id: id}), [['audit']]);
export const useDenyToolCall = () =>
  useAction((id: string) => api.denyToolCall({call_id: id}), [['audit']]);
export const useToolCall = (id: string, enabled: boolean) =>
  useQuery({
    queryKey: ['audit', 'call', id],
    queryFn: () => api.getToolCall({call_id: id}),
    enabled,
    retry: false,
  });

// Personal access tokens, for MCP clients and scripts

export const useTokens = (poll = false) =>
  useQuery({
    queryKey: ['tokens'],
    queryFn: () => api.listTokens(),
    // While a client is being set up, notice the moment it first calls in.
    refetchInterval: poll ? 3000 : false,
  });
export const useCreateToken = () =>
  useAction(
    (accessTokenCreate: AccessTokenCreate) =>
      api.createToken({accessTokenCreate}),
    [['tokens']],
    {inlineError: true},
  );
export const useRevokeToken = () =>
  useAction((id: string) => api.revokeToken({token_id: id}), [['tokens']]);
