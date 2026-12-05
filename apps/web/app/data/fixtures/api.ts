/**
 * An in-memory stand-in for core, used until its OpenAPI schema exists. Each
 * function is named after the operation it stands for and resolves to that
 * operation's response body. Nothing outside `app/data` imports this file.
 */

import {
  ApiError,
  type CatalogModel,
  type Device,
  type Download,
  type Hardware,
  type Invitation,
  type InvitationLookup,
  type LoadedModel,
  type LogLine,
  type ModelPlan,
  type Module,
  type ModuleSettings,
  type Pairing,
  type Role,
  type RoleBinding,
  type ServerEvent,
  type SetupStatus,
  type Storage,
  type SystemInfo,
  type User,
} from '../types';
import * as data from './data';

/** Dev switch (see /design): how the fixtures answer list requests. */
export type Scenario = 'ok' | 'empty' | 'error' | 'loading';
const SCENARIO_KEY = 'bloom.fixture.scenario';
const SESSION_KEY = 'bloom.fixture.session';

export function getScenario(): Scenario {
  return (localStorage.getItem(SCENARIO_KEY) as Scenario | null) ?? 'ok';
}

export function setScenario(scenario: Scenario) {
  localStorage.setItem(SCENARIO_KEY, scenario);
}

interface Session {
  setupDone: boolean;
  signedIn: boolean;
}

function session(): Session {
  const stored = localStorage.getItem(SESSION_KEY);
  return stored ? JSON.parse(stored) : {setupDone: false, signedIn: false};
}

function saveSession(next: Session) {
  localStorage.setItem(SESSION_KEY, JSON.stringify(next));
}

function problem(status: number, code: string, title: string, detail?: string) {
  return new ApiError({status, code, title, detail});
}

/** Answers like a server would: a little later, with a copy. */
function respond<T>(value: T, ms = 250): Promise<T> {
  return new Promise(resolve =>
    setTimeout(() => resolve(structuredClone(value)), ms),
  );
}

/** A list read, subject to the scenario switch. */
function list<T>(items: T[]): Promise<T[]> {
  const scenario = getScenario();
  if (scenario === 'loading') return new Promise(() => {});
  if (scenario === 'error') {
    return respond(null, 400).then(() => {
      throw problem(
        503,
        'models_unreachable',
        'Bloom could not reach the model manager',
        'It may still be starting. Try again in a moment.',
      );
    });
  }
  return respond(scenario === 'empty' ? [] : items);
}

function find<T extends {id: string}>(items: T[], id: string): T {
  const item = items.find(candidate => candidate.id === id);
  if (!item) {
    throw problem(
      404,
      'not_found',
      'Not found',
      `Nothing here is called ${id}.`,
    );
  }
  return item;
}

function remove<T extends {id: string}>(items: T[], id: string) {
  items.splice(items.indexOf(find(items, id)), 1);
}

const listeners = new Set<(event: ServerEvent) => void>();
function emit(event: ServerEvent) {
  listeners.forEach(listener => listener(event));
}

let me = data.users[0];
const downloads: Download[] = [];
const timers = new Map<string, ReturnType<typeof setInterval>>();

function variantOf(id: string) {
  for (const model of data.catalog) {
    const variant = model.variants.find(candidate => candidate.id === id);
    if (variant) return {model, variant};
  }
  throw problem(404, 'not_found', 'Not found', `No variant is called ${id}.`);
}

function setModuleState(module: Module, state: Module['state']) {
  module.state = state;
  if (state !== 'blocked' && state !== 'failed') module.reason = null;
  emit({type: 'module.state', id: module.id});
}

// --- setup, auth -----------------------------------------------------------

/** GET /setup/status */
export function getSetupStatus(): Promise<SetupStatus> {
  return respond({needsSetup: !session().setupDone, tokenRequired: false});
}

/** POST /setup */
export function setup(body: {
  name: string;
  email: string;
  password: string;
}): Promise<User> {
  me = {...me, name: body.name, email: body.email};
  data.users[0] = me;
  saveSession({setupDone: true, signedIn: true});
  return respond(me, 600);
}

/** POST /auth/login */
export async function login(body: {
  email: string;
  password: string;
}): Promise<User> {
  await respond(null, 500);
  if (body.password.length < 8) {
    throw problem(
      401,
      'invalid_credentials',
      'That email and password don’t match',
      'Check both and try again.',
    );
  }
  saveSession({setupDone: true, signedIn: true});
  return me;
}

/** POST /auth/logout */
export function logout(): Promise<void> {
  saveSession({setupDone: true, signedIn: false});
  return respond(undefined);
}

/** GET /auth/me */
export async function getMe(): Promise<User> {
  await respond(null, 150);
  if (!session().signedIn) {
    throw problem(401, 'unauthenticated', 'You are signed out');
  }
  return structuredClone(me);
}

/** PATCH /auth/me */
export function updateMe(body: {name: string; email: string}): Promise<User> {
  Object.assign(me, body);
  return respond(me, 400);
}

/** POST /auth/password */
export async function changePassword(body: {
  currentPassword: string;
  newPassword: string;
}): Promise<void> {
  await respond(null, 400);
  if (body.currentPassword.length < 8) {
    throw problem(
      400,
      'wrong_password',
      'The current password is not right',
      'Type it again, or sign out and ask an admin for a new invitation.',
    );
  }
}

// --- users, invitations, devices -------------------------------------------

/** GET /users */
export function listUsers(): Promise<User[]> {
  return respond(data.users);
}

/** PATCH /users/{id} */
export function updateUser(id: string, body: {role: Role}): Promise<User> {
  return respond(Object.assign(find(data.users, id), body));
}

/** DELETE /users/{id} */
export function deleteUser(id: string): Promise<void> {
  remove(data.users, id);
  return respond(undefined);
}

/** GET /invitations */
export function listInvitations(): Promise<Invitation[]> {
  return list(data.invitations);
}

/** POST /invitations */
export function createInvitation(body: {
  email: string | null;
  role: Role;
}): Promise<Invitation> {
  const token = Math.random().toString(36).slice(2, 12);
  const invitation: Invitation = {
    id: token,
    ...body,
    url: `${location.origin}/invite/${token}`,
    createdAt: data.ago(0),
    expiresAt: data.ago(-60 * 24 * 7),
  };
  data.invitations.unshift(invitation);
  return respond(invitation, 400);
}

/** DELETE /invitations/{id} */
export function deleteInvitation(id: string): Promise<void> {
  remove(data.invitations, id);
  return respond(undefined);
}

/** GET /invitations/lookup/{token} */
export async function lookupInvitation(
  token: string,
): Promise<InvitationLookup> {
  await respond(null, 400);
  if (token === 'expired') {
    throw problem(
      410,
      'invitation_expired',
      'This invitation is no longer valid',
      'Invitations work once and expire after a week. Ask for a new one.',
    );
  }
  return {
    email: 'noor@example.com',
    invitedBy: data.users[0].name,
    instanceName: data.system.instanceName,
  };
}

/** POST /invitations/accept */
export function acceptInvitation(body: {
  token: string;
  name: string;
  email: string;
  password: string;
}): Promise<User> {
  me = {
    id: 'u9',
    name: body.name,
    email: body.email,
    role: 'member',
    createdAt: data.ago(0),
  };
  data.users.push(me);
  saveSession({setupDone: true, signedIn: true});
  return respond(me, 600);
}

/** GET /devices */
export function listDevices(): Promise<Device[]> {
  return list(data.devices);
}

/** DELETE /devices/{id} */
export function deleteDevice(id: string): Promise<void> {
  remove(data.devices, id);
  return respond(undefined);
}

/** POST /devices/pairings */
export function createPairing(): Promise<Pairing> {
  const code = Math.random().toString(36).slice(2, 10).toUpperCase();
  const payload = JSON.stringify({
    v: 1,
    urls: data.system.urls,
    code,
    name: data.system.instanceName,
  });
  return respond({payload, code, expiresAt: data.ago(-10)}, 400);
}

// --- modules ---------------------------------------------------------------

/** GET /modules */
export function listModules(): Promise<Module[]> {
  return list(data.modules);
}

/** GET /modules/{id} */
export async function getModule(id: string): Promise<Module> {
  await respond(null);
  return structuredClone(find(data.modules, id));
}

/** POST /modules */
export async function installModule(body: {source: string}): Promise<Module> {
  await respond(null, 1800);
  if (!/^(https?:\/\/|git@|\/|\.|~)/.test(body.source)) {
    throw problem(
      422,
      'invalid_source',
      'Bloom could not read that source',
      'Use a git URL, optionally with @ref, or a path on this machine.',
    );
  }
  if (!data.modules.some(module => module.id === data.installable.id)) {
    data.modules.push({...data.installable, source: body.source});
  }
  return structuredClone(find(data.modules, data.installable.id));
}

/** POST /modules/{id}/enable */
export function enableModule(id: string): Promise<Module> {
  const module = find(data.modules, id);
  setModuleState(module, 'starting');
  setTimeout(() => setModuleState(module, 'idle'), 1500);
  return respond(module, 500);
}

/** POST /modules/{id}/disable */
export function disableModule(id: string): Promise<Module> {
  const module = find(data.modules, id);
  setModuleState(module, 'disabled');
  return respond(module, 400);
}

/** DELETE /modules/{id} */
export function uninstallModule(id: string): Promise<void> {
  remove(data.modules, id);
  return respond(undefined, 500);
}

/** GET /modules/{id}/plan */
export function getModulePlan(id: string): Promise<ModelPlan> {
  return respond(data.plans[id] ?? data.fallbackPlan, 700);
}

/** GET /modules/{id}/settings */
export function getModuleSettings(id: string): Promise<ModuleSettings> {
  find(data.modules, id);
  return respond(data.settings);
}

/** PUT /modules/{id}/settings */
export function updateModuleSettings(
  id: string,
  values: Record<string, unknown>,
): Promise<ModuleSettings> {
  find(data.modules, id);
  data.settings.values = values;
  return respond(data.settings, 500);
}

/** GET /modules/{id}/logs */
export function getModuleLogs(id: string): Promise<LogLine[]> {
  const state = find(data.modules, id).state;
  return respond(state === 'disabled' ? [] : data.logs);
}

/** POST /modules/{id}/ui-token */
export function createModuleUiToken(
  id: string,
): Promise<{token: string; expiresAt: string}> {
  return respond(
    {token: `fixture-${id}-${Date.now()}`, expiresAt: data.ago(-10)},
    100,
  );
}

// --- models ----------------------------------------------------------------

/** GET /models/hardware */
export async function getHardware(): Promise<Hardware> {
  await list([]);
  return structuredClone(data.hardware);
}

/** GET /models/catalog */
export function getCatalog(): Promise<CatalogModel[]> {
  return list(data.catalog);
}

/** GET /models/downloads */
export function listDownloads(): Promise<Download[]> {
  return respond(downloads, 100);
}

/** POST /models/downloads */
export function startDownload(body: {variantId: string}): Promise<Download> {
  const {variant} = variantOf(body.variantId);
  const download: Download = {
    id: body.variantId,
    variantId: body.variantId,
    receivedBytes: 0,
    totalBytes: variant.sizeBytes,
  };
  downloads.push(download);
  timers.set(
    download.id,
    setInterval(() => {
      download.receivedBytes += download.totalBytes / 40;
      if (download.receivedBytes < download.totalBytes) {
        emit({type: 'download.progress', download: {...download}});
        return;
      }
      variant.downloaded = true;
      stopDownload(download.id);
      emit({type: 'download.done', id: download.id});
    }, 200),
  );
  return respond(download, 100);
}

function stopDownload(id: string) {
  clearInterval(timers.get(id));
  timers.delete(id);
  remove(downloads, id);
}

/** DELETE /models/downloads/{id} */
export function cancelDownload(id: string): Promise<void> {
  stopDownload(id);
  return respond(undefined, 100);
}

/** GET /models/roles */
export function listRoles(): Promise<RoleBinding[]> {
  return list(data.roles);
}

/** PUT /models/roles/{role} */
export function bindRole(
  role: string,
  body: {variantId: string},
): Promise<RoleBinding> {
  const binding = data.roles.find(candidate => candidate.role === role)!;
  binding.variantId = body.variantId;
  return respond(binding, 400);
}

/** DELETE /models/roles/{role} */
export function unbindRole(role: string): Promise<void> {
  data.roles.find(candidate => candidate.role === role)!.variantId = null;
  return respond(undefined, 400);
}

/** GET /models/loaded */
export function listLoaded(): Promise<LoadedModel[]> {
  return list(data.loaded);
}

/** POST /models/loaded/{id}/unload */
export function unloadModel(id: string): Promise<void> {
  const model = find(data.loaded, id);
  data.hardware.gpus[0].vramUsedBytes -= model.memoryBytes;
  remove(data.loaded, id);
  return respond(undefined, 500);
}

/** POST /models/loaded/{id}/pin */
export function pinModel(
  id: string,
  body: {pinned: boolean},
): Promise<LoadedModel> {
  return respond(Object.assign(find(data.loaded, id), body), 200);
}

function storageItems() {
  return data.catalog.flatMap(model =>
    model.variants
      .filter(variant => variant.downloaded)
      .map(variant => ({
        variantId: variant.id,
        name: `${model.name} · ${variant.label}`,
        sizeBytes: variant.sizeBytes,
        roles: data.roles
          .filter(binding => binding.variantId === variant.id)
          .map(binding => binding.role),
      })),
  );
}

/** GET /models/storage */
export async function getStorage(): Promise<Storage> {
  await list([]);
  const items = getScenario() === 'empty' ? [] : storageItems();
  const sum = (rows: typeof items) =>
    rows.reduce((total, item) => total + item.sizeBytes, 0);
  return {
    usedBytes: sum(items),
    freeDiskBytes: data.freeDiskBytes,
    reclaimableBytes: sum(items.filter(item => item.roles.length === 0)),
    items,
  };
}

/** POST /models/storage/reclaim */
export function reclaimStorage(): Promise<void> {
  for (const item of storageItems()) {
    if (item.roles.length === 0) {
      variantOf(item.variantId).variant.downloaded = false;
    }
  }
  return respond(undefined, 800);
}

// --- system ----------------------------------------------------------------

/** GET /system/info */
export function getSystemInfo(): Promise<SystemInfo> {
  return respond(data.system);
}

/** GET /events (SSE). Returns a function that closes the stream. */
export function subscribeEvents(
  listener: (event: ServerEvent) => void,
): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}
