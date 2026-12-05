import {useEffect, useImperativeHandle, useRef, useState} from 'react';
import {useLocation, useNavigate} from 'react-router';
import {toast} from 'sonner';

import {
  BridgeRefusal,
  canRecordAudio,
  useAudioRecorder,
} from '~/bridge/audio-recorder';
import {
  HOST_ROUTE,
  type HostMessage,
  type InitState,
  type ModuleMessage,
  type PageStatus,
  PROTOCOL,
} from '@bloom/ui/protocol';
import {cn, Spinner, useAdvanced, useConfirm} from '@bloom/ui';
import {ErrorState} from '@bloom/ui/page';
import {useToolCallReview} from '~/bridge/tool-call-review';
import {useSlotModelsHost} from '~/components/slot-models';
import {useTheme} from '~/components/theme';
import {createUiToken, useCurrentUser} from '~/data/queries';

/** How long a module's page gets to say `ready` before we call it stuck. */
const READY_TIMEOUT_MS = 10_000;

export type HostEvent = HostMessage extends infer M
  ? M extends {protocol: string}
    ? Omit<M, 'protocol'>
    : never
  : never;

/** Where a module's page is: loading, ready, or failed one way or another. */
export type FrameStatus = 'loading' | 'ready' | 'stuck' | 'left';

/** What a frame's owner can send the page beyond what the frame does. */
export interface FrameHandle {
  post(message: HostEvent): void;
  /**
   * Moves the focus into the page. A page may not take it by itself without
   * a gesture of its own, and the person's was on the host.
   */
  focus(): void;
  /** Loads the page again, after it failed to. */
  retry(): void;
}

/**
 * The host side of the `bloom/1` bridge: a sandboxed iframe showing a
 * module's UI, and the answers to everything it asks over `postMessage`.
 */
function ModuleFrame({
  moduleId,
  moduleName,
  route: shownRoute,
  onTitle,
  onStatus,
  onPageStatus,
  onComposed,
  onComposeFailed,
  handle,
}: {
  moduleId: string;
  moduleName: string;
  /** The module's route, when the dashboard's location does not say it. */
  route?: string;
  onTitle: (title: string) => void;
  onStatus?: (status: FrameStatus) => void;
  /** What the page says its work is doing. */
  onPageStatus?: (status: PageStatus | null) => void;
  /** The page showed a composed message and is now at `path`. */
  onComposed?: (path: string) => void;
  /** The page could not start with a composed message, for this reason. */
  onComposeFailed?: (message: string) => void;
  handle?: React.Ref<FrameHandle>;
}) {
  const frame = useRef<HTMLIFrameElement>(null);
  const [status, setStatus] = useState<FrameStatus>('loading');
  const [attempt, setAttempt] = useState(0);
  const user = useCurrentUser();
  const {resolved: theme} = useTheme();
  const advanced = useAdvanced();
  const confirm = useConfirm();
  const recorder = useAudioRecorder(moduleName);
  const review = useToolCallReview(moduleName);
  const navigate = useNavigate();
  const location = useLocation();

  const base = `/m/${moduleId}`;
  const route =
    shownRoute ??
    (location.pathname.slice(base.length) || '/') +
      location.search +
      location.hash;

  // The message handler outlives renders; it reads the latest values here.
  const latest = useRef({
    user,
    theme,
    advanced,
    route,
    confirm,
    navigate,
    onTitle,
    onPageStatus,
    onComposed,
    onComposeFailed,
  });
  latest.current = {
    user,
    theme,
    advanced,
    route,
    confirm,
    navigate,
    onTitle,
    onPageStatus,
    onComposed,
    onComposeFailed,
  };
  const record = useRef(recorder.record);
  record.current = recorder.record;
  const showCall = useRef(review.show);
  showCall.current = review.show;
  const slotHost = useSlotModelsHost(moduleId);
  const slotModels = useRef(slotHost);
  slotModels.current = slotHost;
  // The route the module's page is showing, to tell its own navigation from
  // the host's (back, forward, a sidebar link).
  const moduleRoute = useRef<string>(undefined);
  // Frame loads in this attempt. The module's page is a single document; a
  // second load means it navigated (or was navigated) to something else,
  // which must not inherit the bridge, its user and its token.
  const loads = useRef(0);

  function post(message: HostEvent) {
    // The page's origin is opaque (CSP sandbox), so no target origin can
    // match it; the window reference is what scopes the message.
    frame.current?.contentWindow?.postMessage(
      {protocol: PROTOCOL, ...message},
      '*',
    );
  }

  useEffect(() => {
    setStatus('loading');
    moduleRoute.current = undefined;
    loads.current = 0;
    const timer = setTimeout(
      () => setStatus(current => (current === 'loading' ? 'stuck' : current)),
      READY_TIMEOUT_MS,
    );

    async function token() {
      const {token, expires_at} = await createUiToken(moduleId);
      return {value: token, expiresAt: new Date(expires_at).getTime()};
    }

    async function answer(message: ModuleMessage) {
      const now = latest.current;
      switch (message.type) {
        case 'connect': {
          moduleRoute.current = now.route;
          const state: InitState = {
            moduleId,
            // Bridge users stay `admin` or `member`; custom roles are members.
            user: {
              ...now.user,
              role: now.user.role === 'admin' ? 'admin' : 'member',
            },
            theme: now.theme,
            mode: now.advanced ? 'advanced' : 'simple',
            locale: navigator.language,
            platform: 'web',
            route: now.route,
            token: await token(),
            features: canRecordAudio()
              ? ['recordAudio', 'approveToolCall', 'models']
              : ['approveToolCall', 'models'],
          };
          return state;
        }
        case 'token':
          return token();
        case 'confirm':
          return now.confirm(message.options);
        case 'recordAudio':
          return record.current();
        case 'approveToolCall':
          return showCall.current(message.callId);
        case 'slotModels':
          return slotModels.current.get(message.slot);
        case 'setSlotModel':
          return slotModels.current.set(message.slot, message.variant);
        case 'ready':
          return setStatus('ready');
        case 'navigate':
          if (message.host) {
            if (HOST_ROUTE.test(message.path)) {
              return now.navigate(message.path, {viewTransition: true});
            }
            // Only the module's author sees this; the page stays put.
            return console.warn(
              `Bloom: ${message.path} is not a dashboard page a module may open.`,
            );
          }
          moduleRoute.current = message.path;
          return now.navigate(base + message.path, {replace: message.replace});
        case 'setTitle':
          return now.onTitle(message.title);
        case 'setStatus':
          return now.onPageStatus?.(message.status);
        case 'composed':
          // Only a host that composed follows; it does without telling
          // the page, which is there already.
          if (!now.onComposed) return;
          moduleRoute.current = message.path;
          return now.onComposed(message.path);
        case 'composeFailed':
          return now.onComposeFailed?.(message.message);
        case 'toast':
          return message.kind === 'success' || message.kind === 'error'
            ? toast[message.kind](message.message)
            : toast(message.message);
      }
    }

    async function receive(event: MessageEvent) {
      const message: ModuleMessage | null = event.data;
      if (
        event.source !== frame.current?.contentWindow ||
        message?.protocol !== PROTOCOL ||
        loads.current > 1
      ) {
        return;
      }
      if (!('id' in message)) return answer(message);
      try {
        post({
          type: 'reply',
          id: message.id,
          ok: true,
          result: await answer(message),
        });
      } catch (error) {
        post({
          type: 'reply',
          id: message.id,
          ok: false,
          error: error instanceof Error ? error.message : String(error),
          code: error instanceof BridgeRefusal ? error.code : undefined,
        });
      }
    }

    window.addEventListener('message', receive);
    return () => {
      clearTimeout(timer);
      window.removeEventListener('message', receive);
    };
  }, [moduleId, attempt, base]);

  function onLoad() {
    loads.current += 1;
    if (loads.current > 1) {
      moduleRoute.current = undefined;
      setStatus('left');
    }
  }

  useImperativeHandle(handle, () => ({
    post,
    focus: () => frame.current?.focus(),
    retry: () => setAttempt(count => count + 1),
  }));

  useEffect(() => onStatus?.(status), [onStatus, status]);

  useEffect(() => {
    if (moduleRoute.current !== undefined) post({type: 'theme', theme});
  }, [theme]);

  useEffect(() => {
    if (moduleRoute.current === undefined) return;
    post({type: 'mode', mode: advanced ? 'advanced' : 'simple'});
  }, [advanced]);

  useEffect(() => {
    if (moduleRoute.current !== undefined && moduleRoute.current !== route) {
      moduleRoute.current = route;
      post({type: 'route', path: route});
    }
  }, [route]);

  const failed = status === 'stuck' || status === 'left';
  return (
    <div className="relative min-h-0 flex-1">
      {/* Gone once it fails: nothing keeps running unseen behind the notice. */}
      {!failed && (
        <iframe
          key={attempt}
          ref={frame}
          src={`/modules/${moduleId}/ui/`}
          title="Module"
          onLoad={onLoad}
          // The response's CSP sandboxes the page too and wins, so keep this
          // in sync with `_UI_HEADERS` in apps/core/app/api/module_proxy.py;
          // this covers a server that forgets the header. Popups let links
          // with target=_blank open in a normal tab.
          sandbox="allow-scripts allow-forms allow-downloads allow-popups allow-popups-to-escape-sandbox"
          // Copy buttons; the microphone goes through `recordAudio` instead,
          // as an opaque origin may not have it even when allowed.
          allow="clipboard-write"
          className={cn(
            'absolute inset-0 size-full transition-opacity duration-(--duration-slow)',
            status === 'ready' ? 'opacity-100' : 'opacity-0',
          )}
        />
      )}
      {status === 'loading' && (
        <div className="absolute inset-0 flex items-center justify-center text-muted-foreground motion-enter delay-300 fill-mode-backwards">
          <Spinner className="size-5" />
        </div>
      )}
      {failed && (
        <div className="absolute inset-0 flex items-center justify-center p-(--space-page) motion-enter">
          <ErrorState
            className="w-full max-w-md"
            error={
              new Error(
                status === 'left'
                  ? 'The module’s page navigated away, so Bloom stopped serving it. Reload it to carry on.'
                  : 'The module’s page did not answer. It may still be starting, or its interface failed to load.',
              )
            }
            onRetry={() => setAttempt(count => count + 1)}
          />
        </div>
      )}
      {recorder.sheet}
      {review.dialog}
    </div>
  );
}

export {ModuleFrame};
