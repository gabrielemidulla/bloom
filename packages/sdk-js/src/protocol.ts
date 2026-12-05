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
export type Platform = 'web' | 'ios' | 'android';
export type ToastKind = 'info' | 'success' | 'error';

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
}

export type ModuleRequest =
  | {type: 'connect'; id: number}
  | {type: 'token'; id: number}
  | {type: 'confirm'; id: number; options: ConfirmOptions};

/** Notifications from the module; no reply. */
export type ModuleEvent =
  /** The page has applied the theme and can be shown. */
  | {type: 'ready'}
  | {type: 'navigate'; path: string; replace?: boolean}
  | {type: 'setTitle'; title: string}
  | {type: 'toast'; message: string; kind?: ToastKind};

export type ModuleMessage = Envelope & (ModuleRequest | ModuleEvent);

export type HostMessage = Envelope &
  (
    | {type: 'reply'; id: number; ok: true; result: unknown}
    | {type: 'reply'; id: number; ok: false; error: string}
    | {type: 'theme'; theme: Theme}
    /** The host's location changed (back, forward, a link). */
    | {type: 'route'; path: string}
  );
