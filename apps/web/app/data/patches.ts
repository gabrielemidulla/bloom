/** What a server event changes in the cache, in place, without a refetch. */

import type {QueryClient} from '@tanstack/react-query';

import type {Download, Module, ServerEvent} from './types';

/** Puts a module's new status into the module list and its own entry. */
export function patchModule(client: QueryClient, data: ServerEvent['data']) {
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

/** Puts a download's progress into the list of downloads, if it is read. */
export function patchDownload(client: QueryClient, download: Download) {
  // Without the list, one download is not the list: it would hide that the
  // list could not be read, and every other download.
  client.setQueryData<Download[]>(['models', 'downloads'], list =>
    !list
      ? list
      : list.some(item => item.id === download.id)
        ? list.map(item => (item.id === download.id ? download : item))
        : [...list, download],
  );
}
