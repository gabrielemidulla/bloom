/**
 * The `bloom/1` bridge protocol between a module's UI (in a sandboxed iframe
 * or a mobile WebView) and its host (the dashboard or the mobile app).
 *
 * Every message is a plain object with `protocol: 'bloom/1'` and a `type`.
 * Requests carry a numeric `id`; the host answers each with one `reply`.
 * On the web the transport is `window.postMessage`; in a React Native
 * WebView it is `ReactNativeWebView.postMessage` with JSON strings, so
 * binary results travel as an `EncodedBlob`.
 *
 * This file is the one definition both sides import.
 */

export const PROTOCOL = 'bloom/1';

export type Theme = 'light' | 'dark';
export type Platform = 'web' | 'ios' | 'android';
export type ToastKind = 'info' | 'success' | 'error';

/** What a host can do beyond the basics; it lists them in `InitState`. */
export type HostFeature = 'recordAudio' | 'approveToolCall';

/** How a person answered a tool call that needed their approval. */
export type ToolCallDecision = 'approved' | 'denied' | 'expired';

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
 * optionally with `?tab=<name>`. The host ignores anything else.
 */
export const HOST_ROUTE =
  /^\/(models|modules(\/[a-z][a-z0-9-]*)?|settings)?(\?tab=[a-z]+)?$/;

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
 * A `Blob` where the transport is JSON: its media type and its bytes in
 * base64. The SDK turns it back into a `Blob` before the page sees it.
 */
export interface EncodedBlob {
  type: string;
  base64: string;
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
  /**
   * The recording, in whatever container the host makes: webm or mp4 from
   * a browser, mp4 (AAC) from the mobile app, which sends it encoded.
   */
  recordAudio: Blob | EncodedBlob;
  approveToolCall: ToolCallDecision;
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
  | {type: 'approveToolCall'; id: number; callId: string};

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
  | {type: 'toast'; message: string; kind?: ToastKind};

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
    /** The host's location changed (back, forward, a link). */
    | {type: 'route'; path: string}
  );
