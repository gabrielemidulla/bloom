/**
 * Everything the screens know about the API: one hook per operation, named
 * after it. Queries share cache keys so a change in one place shows up
 * everywhere.
 */

import {useMutation, useQuery} from '@tanstack/react-query';
import * as Device from 'expo-device';

import type {Module} from '~/api/generated';

import * as api from './api';
import {useSession, type Server} from './session';

export type {Module};

/** How long one address gets to answer before the next is tried. */
const PAIR_TIMEOUT_MS = 8000;

/**
 * Redeems a pairing code at the first address that answers. Only an address
 * that stays silent is worth another: a Bloom that turns the code down would
 * do so at every address.
 */
async function pair(urls: string[], code: string): Promise<Server> {
  let unreachable: unknown;
  for (const url of urls) {
    const timeout = new AbortController();
    const timer = setTimeout(() => timeout.abort(), PAIR_TIMEOUT_MS);
    try {
      const paired = await api.pairDevice(
        {pairRequest: {code, name: Device.deviceName ?? 'Phone'}},
        {baseUrl: url, signal: timeout.signal},
      );
      return {url, token: paired.token, deviceId: paired.device.id};
    } catch (error) {
      if (
        !(error instanceof api.ApiError) ||
        error.problem.code !== 'unreachable'
      ) {
        throw error;
      }
      unreachable = error;
    } finally {
      clearTimeout(timer);
    }
  }
  throw unreachable;
}

export function usePair() {
  const {remember} = useSession();
  return useMutation({
    mutationFn: async (input: {urls: string[]; code: string}) =>
      remember(await pair(input.urls, input.code)),
  });
}

/**
 * Unpairs this phone: revokes its token in Bloom, then forgets the server.
 * A Bloom that cannot be reached keeps the device listed; it can be revoked
 * from the dashboard.
 */
export function useForget() {
  const {server, forget} = useSession();
  return useMutation({
    mutationFn: async () => {
      if (server) {
        await api.revokeDevice({device_id: server.deviceId}).catch(() => {});
      }
      await forget();
    },
  });
}

export const useMe = () =>
  useQuery({queryKey: ['me'], queryFn: () => api.getMe()});

/** Whether the user's role allows something; not before core has said. */
export const useCan = (permission: string) =>
  useMe().data?.permissions.includes(permission) ?? false;

// What a role does not allow is not asked for: core would refuse it.
export const useSystemInfo = () =>
  useQuery({
    queryKey: ['system'],
    queryFn: () => api.getSystemInfo(),
    enabled: useCan('settings:read'),
  });

const BUSY: Array<Module['status']> = ['installing', 'downloading', 'starting'];

export const useModules = () =>
  useQuery({
    queryKey: ['modules'],
    queryFn: () => api.listModules(),
    // The app has no event stream; a module on its way up is watched instead.
    refetchInterval: query =>
      query.state.data?.some(module => BUSY.includes(module.status))
        ? 3000
        : false,
  });

export const useHardware = () =>
  useQuery({
    queryKey: ['models', 'hardware'],
    queryFn: () => api.modelsGetHardware(),
    enabled: useCan('models:read'),
  });
export const useLoaded = () =>
  useQuery({
    queryKey: ['models', 'loaded'],
    queryFn: () => api.modelsListLoaded(),
    enabled: useCan('models:read'),
  });
export const useStorage = () =>
  useQuery({
    queryKey: ['models', 'storage'],
    queryFn: () => api.modelsGetStorage(),
    enabled: useCan('models:read'),
  });

/** Mints the short-lived token a module's page calls its backend with. */
export const createUiToken = (moduleId: string) =>
  api.createUiToken({module_id: moduleId});

export const getToolCall = (id: string) => api.getToolCall({call_id: id});
export const approveToolCall = (id: string) =>
  api.approveToolCall({call_id: id});
export const denyToolCall = (id: string) => api.denyToolCall({call_id: id});
