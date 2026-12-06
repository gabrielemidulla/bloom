/**
 * The Bloom bridge for a module's UI. React pages get it from
 * `<BloomProvider>` (`@bloom/ui/react`); anything else imports it:
 *
 *     import {connect} from '@bloom/ui/bridge';
 *     const bloom = await connect();
 *     const notes = await bloom.api.get('/notes');
 *
 * Core also serves it, built, at `/sdk/v1/bloom.js`.
 */

import {
  PROTOCOL,
  type BridgeErrorCode,
  type BridgeToken,
  type BridgeUser,
  type Compose,
  type ConfirmOptions,
  type HostMessage,
  type InitState,
  type Mode,
  type ModuleEvent,
  type ModuleMessage,
  type ModuleRequest,
  type PageStatus,
  type Platform,
  type RequestResults,
  type SlotModels,
  type Theme,
  type ToastKind,
  type ToolCallDecision,
} from './protocol';

export type {
  BridgeErrorCode,
  BridgeUser,
  Compose,
  ConfirmOptions,
  Mode,
  Platform,
  PageStatus,
  SlotModel,
  SlotModels,
  Theme,
  ToastKind,
  ToolCallDecision,
} from './protocol';

declare global {
  interface Window {
    ReactNativeWebView?: {postMessage(message: string): void};
  }
}

type Unsubscribe = () => void;

/** Thrown by `bloom.api.*` when the module's backend answers with an error. */
export class BloomApiError extends Error {
  constructor(
    readonly status: number,
    /** The RFC 9457 problem document, when the response had one. */
    readonly problem: unknown,
  ) {
    super(`Request failed with status ${status}`);
    this.name = 'BloomApiError';
  }
}

/**
 * Thrown when the host turns a request down. `code` says why, when the
 * module can do something about it; see `BridgeErrorCode`.
 */
export class BloomBridgeError extends Error {
  constructor(
    message: string,
    readonly code?: BridgeErrorCode,
  ) {
    super(message);
    this.name = 'BloomBridgeError';
  }
}

export interface BloomApi {
  get<T = unknown>(path: string): Promise<T>;
  post<T = unknown>(path: string, body?: unknown): Promise<T>;
  put<T = unknown>(path: string, body?: unknown): Promise<T>;
  patch<T = unknown>(path: string, body?: unknown): Promise<T>;
  delete<T = unknown>(path: string): Promise<T>;
}

export interface Bloom {
  readonly user: BridgeUser;
  readonly theme: Theme;
  /**
   * `simple` or `advanced`, kept current; `simple` from hosts that do not
   * say. React pages use `<Advanced>` and `useAdvanced()` instead.
   */
  readonly mode: Mode;
  readonly locale: string;
  readonly platform: Platform;
  /** The module's current route, starting with `/`. */
  readonly route: string;
  /**
   * `fetch` for the module's own backend: `path` is relative to
   * `/api/modules/{id}` and the module token is attached and refreshed.
   */
  fetch(path: string, init?: RequestInit): Promise<Response>;
  /** JSON helpers over `fetch`; they throw `BloomApiError` on failure. */
  readonly api: BloomApi;
  /**
   * Goes to one of the module's routes, or with `host: true` to a dashboard
   * page such as `/models` (see `HOST_ROUTE` for the ones allowed).
   */
  navigate(path: string, options?: {replace?: boolean; host?: boolean}): void;
  onRouteChange(listener: (route: string) => void): Unsubscribe;
  onThemeChange(listener: (theme: Theme) => void): Unsubscribe;
  onModeChange(listener: (mode: Mode) => void): Unsubscribe;
  toast(message: string, kind?: ToastKind): void;
  confirm(options: ConfirmOptions): Promise<boolean>;
  /**
   * Names what the page shows, such as an open document. The host shows it
   * after the module's name, so it should not repeat it.
   */
  setTitle(title: string): void;
  /**
   * Says what the page's work is doing (see `PageStatus`), which the host
   * may show next to the title; null when there is none.
   */
  setStatus(status: PageStatus | null): void;
  /**
   * Called with a first message the host hands over (see `Compose`); the
   * page shows it, sends it, then calls `composed`, or `composeFailed`.
   */
  onCompose(listener: (compose: Compose) => void): Unsubscribe;
  /**
   * Says a composed message is shown and sent, at the page's new `path`.
   * The host then shows that route without telling the page again.
   */
  composed(path: string): void;
  /**
   * Says a composed message could not be sent. `message` is only why, in
   * a sentence for the person, or empty when there is no reason to give:
   * the host already says that it was not sent and that the message is
   * still in its composer. The host keeps the message, so trying again
   * must not start a second chat.
   */
  composeFailed(message: string): void;
  /** Called when the host asks the page to focus its composer. */
  onFocusComposer(listener: () => void): Unsubscribe;
  /**
   * Records from the microphone through the host, which shows its own
   * recorder: a sandboxed page may not use the microphone itself. Resolves
   * with the recording; rejects with a `BloomBridgeError` whose code is
   * `cancelled`, `denied` or `unavailable`. Absent when the host cannot
   * record (an older host, or a page not served over HTTPS or localhost).
   */
  readonly recordAudio?: () => Promise<Blob>;
  /**
   * Asks the person to approve a pending tool call. The host shows what core
   * knows about the call, not what the page says, and tells core the answer.
   * Resolves with it; rejects with a `BloomBridgeError` (`unavailable`) when
   * the call cannot be found. Absent from hosts that cannot.
   */
  readonly approveToolCall?: (id: string) => Promise<ToolCallDecision>;
  /**
   * The model behind one of the module's slots (its manifest's `slot`), as
   * the person may see it, with the models they may switch it to. Absent
   * from hosts that cannot.
   */
  readonly slotModels?: (slot: string) => Promise<SlotModels>;
  /**
   * Assigns a catalog variant (one of `slotModels().choices`) to the slot,
   * for everyone. Rejects with a `BloomBridgeError` (`denied`) without
   * `models:manage`. Resolves with the slot as it is now.
   */
  readonly setSlotModel?: (
    slot: string,
    variant: string,
  ) => Promise<SlotModels>;
}

/** Refresh this long before the token expires. */
const TOKEN_MARGIN_MS = 30_000;

function createTransport(onMessage: (message: HostMessage) => void) {
  const native = window.ReactNativeWebView;
  const receive = (event: Event) => {
    const {data, source, origin} = event as MessageEvent;
    if (!native && (source !== window.parent || origin !== location.origin)) {
      return;
    }
    let message: unknown = data;
    if (typeof data === 'string') {
      try {
        message = JSON.parse(data);
      } catch {
        return;
      }
    }
    if ((message as HostMessage | null)?.protocol === PROTOCOL) {
      onMessage(message as HostMessage);
    }
  };
  window.addEventListener('message', receive);
  // React Native on Android dispatches injected messages on `document`.
  if (native) document.addEventListener('message', receive);

  return (message: ModuleMessage) => {
    if (native) {
      native.postMessage(JSON.stringify(message));
    } else {
      window.parent.postMessage(message, location.origin);
    }
  };
}

function applyTheme(theme: Theme) {
  const root = document.documentElement;
  root.classList.toggle('dark', theme === 'dark');
  root.style.colorScheme = theme;
}

function listeners<T>() {
  const set = new Set<(value: T) => void>();
  return {
    add(listener: (value: T) => void): Unsubscribe {
      set.add(listener);
      return () => set.delete(listener);
    },
    emit(value: T) {
      set.forEach(listener => listener(value));
    },
  };
}

let connection: Promise<Bloom> | undefined;

/** Connects to the host. Safe to call more than once. */
export function connect(): Promise<Bloom> {
  connection ??= open();
  return connection;
}

async function open(): Promise<Bloom> {
  const pending = new Map<
    number,
    {resolve(value: unknown): void; reject(reason: BloomBridgeError): void}
  >();
  const routeListeners = listeners<string>();
  const themeListeners = listeners<Theme>();
  const modeListeners = listeners<Mode>();
  const composeListeners = listeners<Compose>();
  const focusListeners = listeners<void>();
  let nextId = 1;

  const post = createTransport(message => {
    if (message.type === 'reply') {
      const request = pending.get(message.id);
      pending.delete(message.id);
      if (message.ok) request?.resolve(message.result);
      else request?.reject(new BloomBridgeError(message.error, message.code));
    } else if (message.type === 'theme') {
      state.theme = message.theme;
      applyTheme(message.theme);
      themeListeners.emit(message.theme);
    } else if (message.type === 'mode') {
      state.mode = message.mode;
      modeListeners.emit(message.mode);
    } else if (message.type === 'route') {
      state.route = message.path;
      routeListeners.emit(message.path);
    } else if (message.type === 'compose') {
      const {text, attachmentIds, agentId, thinking} = message;
      composeListeners.emit({text, attachmentIds, agentId, thinking});
    } else if (message.type === 'focusComposer') {
      focusListeners.emit();
    }
  });

  const send = (event: ModuleEvent) => post({protocol: PROTOCOL, ...event});

  function request<K extends ModuleRequest['type']>(
    message: Omit<Extract<ModuleRequest, {type: K}>, 'id'>,
  ): Promise<RequestResults[K]> {
    const id = nextId++;
    return new Promise((resolve, reject) => {
      pending.set(id, {
        resolve: resolve as (value: unknown) => void,
        reject,
      });
      post({protocol: PROTOCOL, ...message, id} as ModuleMessage);
    });
  }

  // The host sends nothing before it has answered `connect`, so the handlers
  // above never see `state` uninitialised.
  const state: InitState = await request<'connect'>({type: 'connect'});
  applyTheme(state.theme);
  document.documentElement.lang = state.locale;

  let refreshing: Promise<BridgeToken> | undefined;
  async function token(force = false): Promise<string> {
    if (force || state.token.expiresAt - Date.now() < TOKEN_MARGIN_MS) {
      refreshing ??= request<'token'>({type: 'token'}).finally(() => {
        refreshing = undefined;
      });
      state.token = await refreshing;
    }
    return state.token.value;
  }

  async function bloomFetch(path: string, init?: RequestInit) {
    const url = `/api/modules/${state.moduleId}${path}`;
    const attempt = async (force: boolean) => {
      const headers = new Headers(init?.headers);
      headers.set('Authorization', `Bearer ${await token(force)}`);
      return fetch(url, {...init, headers});
    };
    const response = await attempt(false);
    return response.status === 401 ? attempt(true) : response;
  }

  async function json<T>(method: string, path: string, body?: unknown) {
    const response = await bloomFetch(path, {
      method,
      headers: body === undefined ? {} : {'Content-Type': 'application/json'},
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    const text = await response.text();
    const data: unknown = text ? JSON.parse(text) : undefined;
    if (!response.ok) throw new BloomApiError(response.status, data);
    return data as T;
  }

  const bloom: Bloom = {
    get user() {
      return state.user;
    },
    get theme() {
      return state.theme;
    },
    get mode() {
      return state.mode ?? 'simple';
    },
    get locale() {
      return state.locale;
    },
    get platform() {
      return state.platform;
    },
    get route() {
      return state.route;
    },
    fetch: bloomFetch,
    api: {
      get: path => json('GET', path),
      post: (path, body) => json('POST', path, body),
      put: (path, body) => json('PUT', path, body),
      patch: (path, body) => json('PATCH', path, body),
      delete: path => json('DELETE', path),
    },
    navigate(path, options) {
      if (options?.host) {
        send({type: 'navigate', path, host: true});
        return;
      }
      if (path === state.route) return;
      state.route = path;
      send({type: 'navigate', path, replace: options?.replace});
      routeListeners.emit(path);
    },
    onRouteChange: routeListeners.add,
    onThemeChange: themeListeners.add,
    onModeChange: modeListeners.add,
    toast: (message, kind) => send({type: 'toast', message, kind}),
    confirm: options => request<'confirm'>({type: 'confirm', options}),
    setTitle: title => send({type: 'setTitle', title}),
    setStatus: status => send({type: 'setStatus', status}),
    onCompose: composeListeners.add,
    composed(path) {
      state.route = path;
      routeListeners.emit(path);
      send({type: 'composed', path});
    },
    composeFailed: message => send({type: 'composeFailed', message}),
    onFocusComposer: focusListeners.add,
    recordAudio: state.features?.includes('recordAudio')
      ? () => request<'recordAudio'>({type: 'recordAudio'})
      : undefined,
    approveToolCall: state.features?.includes('approveToolCall')
      ? callId => request<'approveToolCall'>({type: 'approveToolCall', callId})
      : undefined,
    slotModels: state.features?.includes('models')
      ? slot => request<'slotModels'>({type: 'slotModels', slot})
      : undefined,
    setSlotModel: state.features?.includes('models')
      ? (slot, variant) =>
          request<'setSlotModel'>({type: 'setSlotModel', slot, variant})
      : undefined,
  };

  send({type: 'ready'});
  return bloom;
}
