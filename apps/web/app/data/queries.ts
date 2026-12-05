/**
 * Everything the screens know about the API: one hook per operation, named
 * after it. Queries share cache keys so a change in one place shows up
 * everywhere; mutations say which keys they make stale.
 */

import {
  useMutation,
  useQuery,
  useQueryClient,
  type QueryClient,
  type QueryKey,
} from '@tanstack/react-query';
import {useEffect} from 'react';

import * as api from './api';
import type {
  Download,
  InvitationAccept,
  InvitationCreate,
  LoginRequest,
  Module,
  ModuleInstall,
  PasswordChange,
  ProfileUpdate,
  Role,
  ServerEvent,
  SetupRequest,
  User,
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
export const useChangePassword = () =>
  useAction(
    (passwordChange: PasswordChange) => api.changePassword({passwordChange}),
    [],
    {inlineError: true},
  );

// Users, invitations, devices

export const useUsers = () =>
  useQuery({queryKey: ['users'], queryFn: () => api.listUsers()});
export const useUpdateUser = () =>
  useAction(
    ({id, role}: {id: string; role: Role}) =>
      api.updateUser({user_id: id, userUpdate: {role}}),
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

// System

export const useSystemInfo = () =>
  useQuery({queryKey: ['system'], queryFn: () => api.getSystemInfo()});

// Events

const RETRY_MS = [1000, 3000, 10_000, 30_000];

function patchModule(client: QueryClient, data: ServerEvent['data']) {
  const id = String(data.id);
  const patch = (module: Module): Module =>
    module.id === id
      ? {
          ...module,
          status: data.status as Module['status'],
          status_reason: (data.status_reason as string | null) ?? null,
          download: (data.download as Module['download']) ?? null,
        }
      : module;
  client.setQueryData<Module[]>(['modules'], list => list?.map(patch));
  client.setQueryData<Module>(['modules', id], module =>
    module ? patch(module) : module,
  );
}

function patchDownload(client: QueryClient, download: Download) {
  client.setQueryData<Download[]>(['models', 'downloads'], (list = []) =>
    list.some(item => item.id === download.id)
      ? list.map(item => (item.id === download.id ? download : item))
      : [...list, download],
  );
}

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
export function useCurrentUser(): User {
  const {data} = useMe();
  if (!data) throw new Error('useCurrentUser needs a signed-in user.');
  return data;
}

export const useIsAdmin = () => useCurrentUser().role === 'admin';
