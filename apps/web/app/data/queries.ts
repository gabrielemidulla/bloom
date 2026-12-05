/**
 * Everything the screens know about the API: one hook per operation, named
 * after it. Queries share cache keys so a change in one place shows up
 * everywhere; mutations say which keys they make stale.
 */

import {
  useMutation,
  useQuery,
  useQueryClient,
  type QueryKey,
} from '@tanstack/react-query';
import {useEffect} from 'react';

import * as api from './api';
import type {Download, User} from './types';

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
  useQuery({queryKey: ['setup'], queryFn: api.getSetupStatus});
export const useSetup = () =>
  useAction(api.setup, [['setup'], ['me']], {inlineError: true});
export const useMe = () =>
  useQuery({queryKey: ['me'], queryFn: api.getMe, retry: false});
export const useLogin = () =>
  useAction(api.login, [['me']], {inlineError: true});
export function useLogout() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: api.logout,
    onSuccess: () => client.resetQueries(),
  });
}
export const useUpdateMe = () => useAction(api.updateMe, [['me'], ['users']]);
export const useChangePassword = () =>
  useAction(api.changePassword, [], {inlineError: true});

// Users, invitations, devices

export const useUsers = () =>
  useQuery({queryKey: ['users'], queryFn: api.listUsers});
export const useUpdateUser = () =>
  useAction(
    ({id, role}: {id: string; role: 'admin' | 'member'}) =>
      api.updateUser(id, {role}),
    [['users']],
  );
export const useDeleteUser = () => useAction(api.deleteUser, [['users']]);
export const useInvitations = () =>
  useQuery({queryKey: ['invitations'], queryFn: api.listInvitations});
export const useCreateInvitation = () =>
  useAction(api.createInvitation, [['invitations']]);
export const useDeleteInvitation = () =>
  useAction(api.deleteInvitation, [['invitations']]);
export const useInvitationLookup = (token: string) =>
  useQuery({
    queryKey: ['invitation', token],
    queryFn: () => api.lookupInvitation(token),
    retry: false,
  });
export const useAcceptInvitation = () =>
  useAction(api.acceptInvitation, [['setup'], ['me']], {inlineError: true});
export const useDevices = () =>
  useQuery({queryKey: ['devices'], queryFn: api.listDevices});
export const useDeleteDevice = () => useAction(api.deleteDevice, [['devices']]);
export const useCreatePairing = () => useAction(api.createPairing, []);

// Modules

export const useModules = () =>
  useQuery({queryKey: ['modules'], queryFn: api.listModules});
export const useModule = (id: string) =>
  useQuery({queryKey: ['modules', id], queryFn: () => api.getModule(id)});
export const useInstallModule = () =>
  useAction(api.installModule, [['modules']], {inlineError: true});
export const useEnableModule = () => useAction(api.enableModule, [['modules']]);
export const useDisableModule = () =>
  useAction(api.disableModule, [['modules']]);
export const useUninstallModule = () =>
  useAction(api.uninstallModule, [['modules']]);
export const useModulePlan = (id: string | undefined) =>
  useQuery({
    queryKey: ['modules', id, 'plan'],
    queryFn: () => api.getModulePlan(id!),
    enabled: id !== undefined,
  });
export const useModuleSettings = (id: string) =>
  useQuery({
    queryKey: ['modules', id, 'settings'],
    queryFn: () => api.getModuleSettings(id),
  });
export const useUpdateModuleSettings = (id: string) =>
  useAction(
    (values: Record<string, unknown>) => api.updateModuleSettings(id, values),
    [['modules', id, 'settings']],
  );
export const useModuleLogs = (id: string) =>
  useQuery({
    queryKey: ['modules', id, 'logs'],
    queryFn: () => api.getModuleLogs(id),
  });

// Models

const MODELS: QueryKey[] = [['models']];

export const useHardware = () =>
  useQuery({queryKey: ['models', 'hardware'], queryFn: api.getHardware});
export const useCatalog = () =>
  useQuery({queryKey: ['models', 'catalog'], queryFn: api.getCatalog});
export const useDownloads = () =>
  useQuery({queryKey: ['downloads'], queryFn: api.listDownloads});
export const useStartDownload = () =>
  useAction(api.startDownload, [['downloads']]);
export const useCancelDownload = () =>
  useAction(api.cancelDownload, [['downloads']]);
export const useRoles = () =>
  useQuery({queryKey: ['models', 'roles'], queryFn: api.listRoles});
export const useBindRole = () =>
  useAction(
    async ({role, variantId}: {role: string; variantId: string | null}) => {
      await (variantId
        ? api.bindRole(role, {variantId})
        : api.unbindRole(role));
    },
    MODELS,
  );
export const useLoaded = () =>
  useQuery({queryKey: ['models', 'loaded'], queryFn: api.listLoaded});
export const useUnloadModel = () => useAction(api.unloadModel, MODELS);
export const usePinModel = () =>
  useAction(
    ({id, pinned}: {id: string; pinned: boolean}) => api.pinModel(id, {pinned}),
    MODELS,
  );
export const useStorage = () =>
  useQuery({queryKey: ['models', 'storage'], queryFn: api.getStorage});
export const useReclaimStorage = () => useAction(api.reclaimStorage, MODELS);

// System

export const useSystemInfo = () =>
  useQuery({queryKey: ['system'], queryFn: api.getSystemInfo});

/** Keeps the cache in step with `GET /events`. Mounted once, by the shell. */
export function useServerEvents() {
  const client = useQueryClient();
  useEffect(
    () =>
      api.subscribeEvents(event => {
        if (event.type === 'download.progress') {
          client.setQueryData<Download[]>(['downloads'], (current = []) =>
            current.map(download =>
              download.id === event.download.id ? event.download : download,
            ),
          );
        } else if (event.type === 'download.done') {
          void client.invalidateQueries({queryKey: ['downloads']});
          void client.invalidateQueries({queryKey: ['models']});
        } else {
          void client.invalidateQueries({queryKey: ['modules']});
        }
      }),
    [client],
  );
}

export {createModuleUiToken} from './api';

/** The signed-in user, inside the shell where one is guaranteed. */
export function useCurrentUser(): User {
  const {data} = useMe();
  if (!data) throw new Error('useCurrentUser needs a signed-in user.');
  return data;
}
