import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
} from 'react';
import {flushSync} from 'react-dom';
import {useLocation} from 'react-router';
import {toast} from 'sonner';

import {cn} from '@bloom/ui';
import {usePhoneWidth} from '@bloom/ui/chat';
import type {Compose, PageStatus} from '@bloom/ui/protocol';
import {
  ModuleFrame,
  type FrameHandle,
  type FrameStatus,
} from '~/bridge/module-frame';
import {CHAT} from '~/components/chats';
import {isUsable} from '~/components/module-bits';
import {openableModules} from '~/components/shell/sidebar';
import {useCurrentUser, useModules} from '~/data/queries';

interface Waiter<T> {
  resolve(value: T): void;
  reject(reason: Error): void;
}

/** Where the chat's page waits on Home for the first message. */
const HANDOFF_ROUTE = '/new?handoff=1';

/** Set once the person was told that a chat they left keeps working. */
const TOLD_KEY = 'bloom.chat.keepsWorking';

/** Tells the person, the first time ever, that a chat they left goes on. */
function tellKeepsWorking() {
  try {
    if (localStorage.getItem(TOLD_KEY)) return;
    localStorage.setItem(TOLD_KEY, '1');
  } catch {
    return;
  }
  toast("Bloom keeps working. You'll find it under Recents.");
}

/**
 * The chat's page, kept across Home and the chat it starts: Home hands it
 * the first message and it takes over in place, with no reload.
 */
export interface ChatStage {
  /** The page is there and has said `ready`. */
  ready: boolean;
  /** The content area is as narrow as a phone. */
  phone: boolean;
  /** The content area, which the composer docks in. */
  area: HTMLElement | null;
  /** What the page calls the chat it shows. */
  title: string;
  /** What the assistant is doing in it, as the page says. */
  status: PageStatus | null;
  /**
   * Resolves once the page is ready, loading it again if it had failed;
   * rejects, saying so, if it fails (again).
   */
  started(): Promise<void>;
  /**
   * Shows the page over Home, fading in. It is in the DOM and can take the
   * focus once this returns.
   */
  reveal(): void;
  /**
   * Hands the page a first message. Resolves with its route once it is
   * shown and sent; rejects with why, for the person, when the page could
   * not start the chat or failed.
   */
  compose(compose: Compose): Promise<string>;
  /** Hands the page the focus, once the host's composer is gone. */
  focusComposer(): void;
}

const ChatStageContext = createContext<ChatStage | null>(null);

/** The chat's page, on Home and in a chat; null where it is not mounted. */
export const useChatStage = () => useContext(ChatStageContext);

/**
 * Mounts the chat's page over the content area on Home (hidden, waiting)
 * and in a chat (shown). `children` is the content area's own content.
 */
export function ChatStageProvider({
  area,
  children,
}: {
  area: HTMLElement | null;
  children: React.ReactNode;
}) {
  const me = useCurrentUser();
  const modules = useModules().data;
  const {pathname} = useLocation();
  const chat = openableModules(me, modules, true)?.find(
    module => module.id === CHAT,
  );
  const inChat = pathname.startsWith(`/m/${CHAT}/`);
  const mounted =
    chat !== undefined && isUsable(chat) && (pathname === '/' || inChat);
  const [status, setStatus] = useState<FrameStatus>('loading');
  const [revealed, setRevealed] = useState(false);
  const [title, setTitle] = useState('');
  const [pageStatus, setPageStatus] = useState<PageStatus | null>(null);
  // The chat on screen and what it was doing, to tell when it is left.
  const shown = useRef<{path: string; status: PageStatus | null}>({
    path: pathname,
    status: null,
  });
  useEffect(() => {
    const left = shown.current;
    if (left.path !== pathname && left.path.startsWith(`/m/${CHAT}/c/`)) {
      const state = left.status?.state;
      if (state === 'working' || state === 'queued') tellKeepsWorking();
      setPageStatus(null);
    }
    shown.current = {path: pathname, status: shown.current.status};
  }, [pathname]);
  useEffect(() => {
    shown.current = {...shown.current, status: pageStatus};
  }, [pageStatus]);
  const frame = useRef<FrameHandle>(null);
  const phone = usePhoneWidth(area);
  // Anywhere but a chat, the page waits hidden for the next first message.
  useEffect(() => {
    if (!pathname.startsWith(`/m/${CHAT}/`)) setRevealed(false);
  }, [pathname]);

  // Who waits on the page: to be ready, and for a composed message.
  const loaded = useRef<Waiter<void>[]>([]);
  const composing = useRef<Waiter<string>>(undefined);
  const latestStatus = useRef(status);
  latestStatus.current = status;
  useEffect(() => {
    if (status === 'ready') {
      for (const waiter of loaded.current.splice(0)) waiter.resolve();
    } else if (status !== 'loading') {
      const failed = new Error(
        'Its page did not answer. It may still be starting: try again.',
      );
      for (const waiter of loaded.current.splice(0)) waiter.reject(failed);
      composing.current?.reject(failed);
      composing.current = undefined;
      setRevealed(false);
    }
  }, [status]);

  const onComposed = useCallback((path: string) => {
    composing.current?.resolve(path);
    composing.current = undefined;
  }, []);
  const onComposeFailed = useCallback((message: string) => {
    composing.current?.reject(new Error(message));
    composing.current = undefined;
  }, []);

  const stage: ChatStage | null = mounted
    ? {
        ready: status === 'ready',
        phone,
        area,
        title,
        status: pageStatus,
        started: () =>
          new Promise((resolve, reject) => {
            if (latestStatus.current === 'ready') return resolve();
            loaded.current.push({resolve, reject});
            if (latestStatus.current !== 'loading') frame.current?.retry();
          }),
        // Committed at once: `focusComposer` follows in the same task.
        reveal: () => flushSync(() => setRevealed(true)),
        compose: compose =>
          new Promise((resolve, reject) => {
            composing.current = {resolve, reject};
            frame.current?.post({type: 'compose', ...compose});
          }),
        focusComposer: () => {
          frame.current?.focus();
          frame.current?.post({type: 'focusComposer'});
        },
      }
    : null;

  return (
    <ChatStageContext value={stage}>
      {children}
      {mounted && (
        <div
          inert={!inChat && !revealed}
          className={cn(
            'absolute inset-0 z-10 flex flex-col bg-background transition-opacity duration-(--duration-fast) ease-out',
            // Never `invisible`: Chrome stops painting a hidden frame of
            // another origin, and the page waits for a paint of the
            // message before it says the message is on screen.
            !inChat && !revealed && 'pointer-events-none opacity-0',
          )}
        >
          <ModuleFrame
            moduleId={CHAT}
            moduleName={chat.name}
            route={inChat ? undefined : HANDOFF_ROUTE}
            onTitle={setTitle}
            onStatus={setStatus}
            onPageStatus={setPageStatus}
            onComposed={onComposed}
            onComposeFailed={onComposeFailed}
            handle={frame}
          />
        </div>
      )}
    </ChatStageContext>
  );
}
