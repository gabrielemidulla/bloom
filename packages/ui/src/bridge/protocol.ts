/**
 * The `bloom/1` bridge protocol between a module's UI (in a sandboxed iframe
 * or a mobile WebView) and its host (the dashboard or the mobile app).
 *
 * Every message is a plain object with `protocol: 'bloom/1'` and a `type`.
 * Requests carry a numeric `id`; the host answers each with one `reply`.
 * On the web the transport is `window.postMessage`; in a React Native
 * WebView it is `ReactNativeWebView.postMessage` with JSON strings.
 *
 * This file is the one definition both sides import.
 */

export const PROTOCOL = 'bloom/1';

export type Theme = 'light' | 'dark';
/**
 * What the person chose to see: `simple` shows outcomes, `advanced` adds
 * models, parameters, ids and raw details. It never changes what they may
 * do. Read it with `<Advanced>` or `useAdvanced()` from `@bloom/ui`.
 */
export type Mode = 'simple' | 'advanced';
export type Platform = 'web' | 'ios' | 'android';
export type ToastKind = 'info' | 'success' | 'error';

/** What a host can do beyond the basics; it lists them in `InitState`. */
export type HostFeature = 'recordAudio' | 'approveToolCall' | 'models';

/** How a person answered a tool call that needed their approval. */
export type ToolCallDecision = 'approved' | 'denied' | 'expired';

/**
 * What the page's work is doing, for the host's top bar: `working` since
 * `since` (an ISO time), `queued` for a turn, `stopping`, waiting on the
 * person (`needs_you`), or just `done` or `stopped`.
 */
export interface PageStatus {
  state: 'working' | 'queued' | 'stopping' | 'needs_you' | 'done' | 'stopped';
  since?: string;
}

/** A catalog model as a model chip shows it. */
export interface SlotModel {
  /** The catalog variant, which `setSlotModel` takes. */
  variant: string;
  /**
   * The model's id, as what it made records it (a catalog model's, or the
   * provider's for a cloud one). Absent from hosts older than this field.
   */
  model?: string;
  name: string;
  /** The mark `ModelMark` shows: the family's or maker's, `huggingface`
   * for an open-weight model whose maker has none, else a letter. */
  logo: string;
  maker: {name: string} | null;
  /** E.g. `tools`, `reasoning`. */
  features: string[];
  /**
   * The cloud provider that answers, when the model is not on this
   * machine: what the module sends it leaves this machine, which its UI
   * must say, in either mode. Absent from hosts older than this field.
   */
  remote?: {provider: string; host: string} | null;
}

/** The model behind one of the module's slots, and what it could be. */
export interface SlotModels {
  /** What answers now; null when nothing fits. */
  current: SlotModel | null;
  /**
   * Downloaded models that fit and serve the slot, and cloud models an
   * admin offered; empty without leave.
   */
  choices: SlotModel[];
  /** Whether the person may change it (`models:manage`). */
  canChange: boolean;
}

/**
 * Why a request failed, when the module can act on it:
 * - `cancelled`: the person said no (closed the recorder, for one).
 * - `denied`: the browser or the person refused a permission.
 * - `unavailable`: this host or device cannot do it right now.
 */
export type BridgeErrorCode = 'cancelled' | 'denied' | 'unavailable';

/**
 * Dashboard pages a module may send people to with `navigate` and
 * `host: true`: `/`, `/models`, `/modules`, `/modules/{id}` and `/settings`,
 * optionally with `?tab=<name>`, and a module's own pages, `/m/{id}/...`
 * (e.g. a picture the Assistant shows, in the module that made it). The
 * host ignores anything else.
 */
export const HOST_ROUTE =
  /^\/(models|modules(\/[a-z][a-z0-9-]*)?|settings|m\/[a-z][a-z0-9-]*(\/[\w~-][\w.~-]*)*)?(\?tab=[a-z]+)?$/;

export interface BridgeUser {
  id: string;
  name: string;
  email: string;
  role: 'admin' | 'member';
}

/** A module-scoped token from `POST /modules/{id}/ui-token`. */
export interface BridgeToken {
  value: string;
  /** Milliseconds since the epoch. */
  expiresAt: number;
}

/** Everything a page has after `connect()`. */
export interface InitState {
  moduleId: string;
  user: BridgeUser;
  theme: Theme;
  /** Absent from hosts older than modes: treat as `simple`. */
  mode?: Mode;
  /** BCP 47 tag, e.g. `en-GB`. */
  locale: string;
  platform: Platform;
  /** The module's own route, starting with `/`. */
  route: string;
  token: BridgeToken;
  /** Absent from hosts older than the features it lists. */
  features?: HostFeature[];
}

/**
 * A first message the host hands to the page, as Home does to the chat's
 * page waiting hidden at `/new?handoff=1`.
 */
export interface Compose {
  text: string;
  attachmentIds: string[];
  /** Who answers; null for Bloom. */
  agentId: string | null;
  /** Think longer, with a model that reasons. */
  thinking: boolean;
}

export interface ConfirmOptions {
  title: string;
  message?: string;
  confirmLabel?: string;
  cancelLabel?: string;
  destructive?: boolean;
}

interface Envelope {
  protocol: typeof PROTOCOL;
}

/** Requests: the host answers each with a `reply` carrying the same `id`. */
export interface RequestResults {
  connect: InitState;
  token: BridgeToken;
  confirm: boolean;
  /** The recording, in whatever container the browser makes (webm, mp4). */
  recordAudio: Blob;
  approveToolCall: ToolCallDecision;
  slotModels: SlotModels;
  setSlotModel: SlotModels;
}

export type ModuleRequest =
  | {type: 'connect'; id: number}
  | {type: 'token'; id: number}
  | {type: 'confirm'; id: number; options: ConfirmOptions}
  /** The host records from the microphone, which a sandboxed page may not. */
  | {type: 'recordAudio'; id: number}
  /**
   * The host asks the person about a pending tool call, showing what core
   * says about it (never what the module says), and answers core itself.
   */
  | {type: 'approveToolCall'; id: number; callId: string}
  /** The model behind one of the module's own slots, read as the person. */
  | {type: 'slotModels'; id: number; slot: string}
  /**
   * Has the host assign a model to one of the module's own slots, for
   * everyone, as the person; refused without `models:manage`.
   */
  | {type: 'setSlotModel'; id: number; slot: string; variant: string};

/** Notifications from the module; no reply. */
export type ModuleEvent =
  /** The page has applied the theme and can be shown. */
  | {type: 'ready'}
  /**
   * `path` is the module's own route, or with `host` a dashboard page that
   * matches `HOST_ROUTE`.
   */
  | {type: 'navigate'; path: string; replace?: boolean; host?: boolean}
  | {type: 'setTitle'; title: string}
  /** What the page's work is doing; null when it has none. */
  | {type: 'setStatus'; status: PageStatus | null}
  | {type: 'toast'; message: string; kind?: ToastKind}
  /**
   * The page has shown a message handed over with `compose`, and sent it,
   * and is now at `path`, its own route: the host may take its composer
   * away.
   */
  | {type: 'composed'; path: string}
  /**
   * The page could not start with a message handed over with `compose`
   * (the chat was not made, or the message was refused); `message` is
   * only why, for the person, or empty: the host says that it failed. The
   * host keeps its composer and the message.
   */
  | {type: 'composeFailed'; message: string};

export type ModuleMessage = Envelope & (ModuleRequest | ModuleEvent);

export type HostMessage = Envelope &
  (
    | {type: 'reply'; id: number; ok: true; result: unknown}
    | {
        type: 'reply';
        id: number;
        ok: false;
        error: string;
        code?: BridgeErrorCode;
      }
    | {type: 'theme'; theme: Theme}
    /** The person switched between Simple and Advanced. */
    | {type: 'mode'; mode: Mode}
    /** The host's location changed (back, forward, a link). */
    | {type: 'route'; path: string}
    /**
     * Send this as the first message; answer with `composed`, or with
     * `composeFailed`.
     */
    | ({type: 'compose'} & Compose)
    /** The host's composer is gone: focus the page's own. */
    | {type: 'focusComposer'}
  );
